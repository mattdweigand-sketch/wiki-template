#!/usr/bin/env python3
"""Public-behavior checks for exact capture proposal preview and application."""

from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import stat
import tempfile
from copy import deepcopy
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest.mock import patch
import unittest

from eval_lib import EvalTestCase, active_results

import _durable_files as durable
import capture_gate
from _durable_files import DurableFileError
from _repo_paths import RepoPathError
from capture_gate import (
    CaptureProposalError,
    apply_capture_proposal,
    canonical_json_bytes,
    create_capture_proposal,
    prepare_capture_proposal,
)
from capture_ledger import (
    CapturePolicyError,
    FROZEN_LEGACY_PREFIX,
    append_application_to_ledger,
    capture_application_record,
    legacy_prefix_errors,
    load_capture_policy,
    validate_capture_application,
    validate_capture_ledger,
    validate_capture_ledger_text,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
# Fixture ledgers start from the real frozen legacy prefix, pinned by the
# validator's own constants, so every case runs under the freeze.
FROZEN_PREFIX_BYTES = (REPO_ROOT / "wiki/_state/capture-runs.jsonl").read_bytes()[
    : FROZEN_LEGACY_PREFIX.size
]

results = active_results


class ApplicationTests(EvalTestCase):
    def test_suite(self) -> None:
        if legacy_prefix_errors(FROZEN_PREFIX_BYTES, FROZEN_LEGACY_PREFIX):
            self.fail("live ledger does not begin with the frozen legacy prefix")
        LEGACY_APPROVALS = FROZEN_LEGACY_PREFIX.lines - 1


        def sha256(value: bytes) -> str:
            return hashlib.sha256(value).hexdigest()


        @contextmanager
        def working_directory(path: Path):
            previous = Path.cwd()
            os.chdir(path)
            try:
                yield
            finally:
                os.chdir(previous)


        def qualification(boundary: str) -> dict[str, object]:
            return {
                "synthesized_pages": 3 if boundary == "analysis-capture" else 0,
                "life_context": boundary == "analysis-capture",
                "triggers": ["reusable_distinction"] if boundary == "artifact-promotion" else [],
                "reviewed_synthesis": boundary == "synthesis-promotion",
            }


        def make_repo(
            root: Path,
            *,
            boundary: str = "artifact-promotion",
            existing: bool = False,
            slug: str = "exact",
        ) -> None:
            destination_folder = "analyses" if boundary == "analysis-capture" else "concepts"
            for directory in ("_meta", "tmp", "wiki/_state", f"wiki/{destination_folder}"):
                (root / directory).mkdir(parents=True, exist_ok=True)
            (root / "_meta/capture-policy.json").write_bytes(
                (REPO_ROOT / "_meta/capture-policy.json").read_bytes()
            )
            ledger = root / "wiki/_state/capture-runs.jsonl"
            if not ledger.exists():
                ledger.write_bytes(FROZEN_PREFIX_BYTES)
            destination = f"wiki/{destination_folder}/{slug}.md"
            preimage = b"old\n" if existing else None
            if preimage is not None:
                (root / destination).write_bytes(preimage)
            postimage = (
                ("word " * 301).encode() + b"\n"
                if boundary == "analysis-capture"
                else f"new {slug} bytes\n".encode()
            )
            staged = f"tmp/{slug}.md"
            (root / staged).write_bytes(postimage)
            descriptor = {
                "schema_version": 2,
                "capture_boundary": boundary,
                "purpose": f"Apply {slug}",
                "qualification": qualification(boundary),
                "primary_destination": destination,
                "editable_scope": [destination],
                "targets": [
                    {
                        "destination": destination,
                        "expected_preimage": "ABSENT" if preimage is None else sha256(preimage),
                        "expected_preimage_mode": None if preimage is None else 0o644,
                        "staged_path": staged,
                        "postimage_sha256": sha256(postimage),
                        "postimage_mode": 0o644,
                    }
                ],
            }
            (root / f"tmp/{slug}.json").write_bytes(canonical_json_bytes(descriptor))


        def rejects_proposal_without_writes(root: Path, descriptor: object) -> bool:
            path = root / "tmp/exact.json"
            path.write_bytes(canonical_json_bytes(descriptor))
            before = {
                item.relative_to(root): item.read_bytes()
                for item in root.rglob("*") if item.is_file()
            }
            try:
                prepare_capture_proposal(root, "tmp/exact.json")
            except CaptureProposalError:
                rejected = True
            except Exception as exc:
                results.record("malformed-proposal-has-no-traceback", False, repr(exc))
                rejected = False
            else:
                rejected = False
            after = {
                item.relative_to(root): item.read_bytes()
                for item in root.rglob("*") if item.is_file()
            }
            return rejected and before == after and not (root / ".wiki-transactions").exists()


        def preparation_input(descriptor: dict[str, object]) -> dict[str, object]:
            choices = {key: value for key, value in descriptor.items() if key != "editable_scope"}
            choices["schema_version"] = 1
            choices["targets"] = [
                {"destination": target["destination"], "staged_path": target["staged_path"]}
                for target in reversed(descriptor["targets"])
            ]
            return choices


        def preparation_rejected(root: Path, choices: object, output: str = "tmp/generated.json") -> bool:
            (root / "tmp/input.json").write_text(json.dumps(choices))
            try:
                create_capture_proposal(root, "tmp/input.json", output)
            except (CaptureProposalError, CapturePolicyError, RepoPathError, DurableFileError, OSError):
                return True
            return False


        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            ledger_before = (root / "wiki/_state/capture-runs.jsonl").read_bytes()
            with working_directory(root):
                prepared = prepare_capture_proposal(root, "tmp/exact.json")
            results.record(
                "preview-writes-nothing",
                not (root / "wiki/concepts/exact.md").exists()
                and (root / "wiki/_state/capture-runs.jsonl").read_bytes() == ledger_before
                and not (root / ".wiki-transactions").exists(),
            )
            preview = prepared["preview"]
            results.record(
                "preview-shows-content-scope-qualification-and-digest",
                preview["targets"][0]["content_utf8"] == "new exact bytes\n"
                and preview["editable_scope"] == ["wiki/concepts/exact.md"]
                and preview["qualification"]["triggers"] == ["reusable_distinction"]
                and preview["targets"][0]["expected_preimage_mode"] is None
                and preview["targets"][0]["postimage_mode"] == 0o644
                and preview["authorization_digest"] == prepared["authorization_digest"],
            )
            descriptor = json.loads((root / "tmp/exact.json").read_text())
            descriptor["qualification"]["triggers"] = ["ranking_or_framework"]
            (root / "tmp/exact.json").write_bytes(canonical_json_bytes(descriptor))
            with working_directory(root):
                changed = prepare_capture_proposal(root, "tmp/exact.json")
            results.record(
                "qualification-change-invalidates-approval",
                changed["authorization_digest"] != prepared["authorization_digest"],
            )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, existing=True)
            with working_directory(root):
                digest = prepare_capture_proposal(root, "tmp/exact.json")["authorization_digest"]
            (root / "wiki/concepts/exact.md").write_bytes(b"third party\n")
            ledger_before = (root / "wiki/_state/capture-runs.jsonl").read_bytes()
            try:
                with working_directory(root):
                    apply_capture_proposal(root, "tmp/exact.json", digest)
            except CaptureProposalError as exc:
                rejected = "preimage changed" in str(exc)
            else:
                rejected = False
            results.record(
                "stale-preimage-preserves-all-files",
                rejected
                and (root / "wiki/concepts/exact.md").read_bytes() == b"third party\n"
                and (root / "wiki/_state/capture-runs.jsonl").read_bytes() == ledger_before,
            )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, existing=True)
            with working_directory(root):
                digest = prepare_capture_proposal(root, "tmp/exact.json")["authorization_digest"]
            (root / "wiki/concepts/exact.md").chmod(0o600)
            ledger_before = (root / "wiki/_state/capture-runs.jsonl").read_bytes()
            try:
                with working_directory(root):
                    apply_capture_proposal(root, "tmp/exact.json", digest)
            except CaptureProposalError as exc:
                rejected = "preimage mode changed" in str(exc)
            else:
                rejected = False
            results.record(
                "stale-preimage-mode-preserves-all-files",
                rejected
                and (root / "wiki/concepts/exact.md").read_bytes() == b"old\n"
                and (root / "wiki/_state/capture-runs.jsonl").read_bytes() == ledger_before,
            )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, existing=True)
            descriptor_path = root / "tmp/exact.json"
            descriptor = json.loads(descriptor_path.read_text())
            descriptor["targets"][0]["postimage_mode"] = 0o600
            descriptor_path.write_bytes(canonical_json_bytes(descriptor))
            (root / "tmp/exact.md").chmod(0o600)
            with working_directory(root):
                prepared = prepare_capture_proposal(root, "tmp/exact.json")
                applied = apply_capture_proposal(
                    root, "tmp/exact.json", prepared["authorization_digest"]
                )
            results.record(
                "approved-postimage-mode-is-applied",
                applied["result_code"] == "APPLIED"
                and ((root / "wiki/concepts/exact.md").stat().st_mode & 0o7777) == 0o600,
            )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            with working_directory(root):
                prepared = prepare_capture_proposal(root, "tmp/exact.json")
                first = apply_capture_proposal(root, "tmp/exact.json", prepared["authorization_digest"])
                target_first = (root / "wiki/concepts/exact.md").read_bytes()
                ledger_first = (root / "wiki/_state/capture-runs.jsonl").read_bytes()
                retry = apply_capture_proposal(root, "tmp/exact.json", prepared["authorization_digest"])
                errors, count = validate_capture_ledger(root / "wiki/_state/capture-runs.jsonl")
            results.record(
                "valid-apply-binds-target-and-ledger",
                first["result_code"] == "APPLIED" and not errors and count == LEGACY_APPROVALS + 1,
            )
            results.record(
                "exact-retry-is-byte-no-op",
                retry["result_code"] == "ALREADY_APPLIED"
                and (root / "wiki/concepts/exact.md").read_bytes() == target_first
                and (root / "wiki/_state/capture-runs.jsonl").read_bytes() == ledger_first,
            )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            with working_directory(root):
                digest = prepare_capture_proposal(root, "tmp/exact.json")["authorization_digest"]
                real_os_replace = os.replace
                calls = [0]

                def fail_on_second(src, dst, *args, **kwargs):
                    calls[0] += 1
                    if calls[0] == 2:
                        raise OSError("injected second replace failure")
                    return real_os_replace(src, dst, *args, **kwargs)

                with patch.object(os, "replace", side_effect=fail_on_second):
                    try:
                        apply_capture_proposal(root, "tmp/exact.json", digest)
                    except (CaptureProposalError, DurableFileError, OSError):
                        interrupted = not (root / "wiki/concepts/exact.md").exists()
                    else:
                        interrupted = False
                recovered = apply_capture_proposal(root, "tmp/exact.json", digest)
                errors, count = validate_capture_ledger(root / "wiki/_state/capture-runs.jsonl")
            results.record(
                "interrupted-apply-rolls-back-and-retry-applies-one-valid-generation",
                interrupted
                and recovered["result_code"] == "APPLIED"
                and not errors
                and count == LEGACY_APPROVALS + 1,
            )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, boundary="analysis-capture")
            with working_directory(root):
                valid_analysis = prepare_capture_proposal(root, "tmp/exact.json")
            descriptor_path = root / "tmp/exact.json"
            descriptor = json.loads(descriptor_path.read_text())
            descriptor["qualification"]["synthesized_pages"] = 2
            descriptor_path.write_bytes(canonical_json_bytes(descriptor))
            try:
                with working_directory(root):
                    prepare_capture_proposal(root, "tmp/exact.json")
            except CaptureProposalError:
                two_pages_rejected = True
            else:
                two_pages_rejected = False
            results.record("personal-analysis-qualification-is-preserved", bool(valid_analysis) and two_pages_rejected)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, boundary="synthesis-promotion", existing=False)
            descriptor = json.loads((root / "tmp/exact.json").read_text())
            descriptor["primary_destination"] = "wiki/analyses/exact.md"
            descriptor["editable_scope"] = ["wiki/analyses/exact.md"]
            descriptor["targets"][0]["destination"] = "wiki/analyses/exact.md"
            (root / "wiki/analyses").mkdir(parents=True)
            (root / "tmp/exact.json").write_bytes(canonical_json_bytes(descriptor))
            try:
                with working_directory(root):
                    prepare_capture_proposal(root, "tmp/exact.json")
            except CaptureProposalError as exc:
                synthesis_rejected = "existing analysis" in str(exc)
            else:
                synthesis_rejected = False
            results.record("synthesis-cannot-create-analysis", synthesis_rejected)

        for case in ("promotion-primary", "promotion-secondary", "two-new", "existing-primary"):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                boundary = "artifact-promotion" if case.startswith("promotion") else "analysis-capture"
                make_repo(root, boundary=boundary, existing=case == "existing-primary")
                (root / "wiki/analyses").mkdir(exist_ok=True)
                descriptor = json.loads((root / "tmp/exact.json").read_text())
                extra = deepcopy(descriptor["targets"][0])
                extra.update(destination="wiki/analyses/extra.md", expected_preimage="ABSENT", expected_preimage_mode=None)
                if case == "promotion-primary":
                    descriptor["primary_destination"] = extra["destination"]
                    descriptor["targets"] = [extra]
                else:
                    descriptor["targets"].append(extra)
                descriptor["targets"].sort(key=lambda item: item["destination"])
                descriptor["editable_scope"] = [item["destination"] for item in descriptor["targets"]]
                results.record(
                    f"new-analysis-boundary-rejects-{case}",
                    rejects_proposal_without_writes(root, descriptor),
                )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            valid = json.loads((root / "tmp/exact.json").read_text())
            malformed = [None, [], 7, "bad"]
            for key, value in (
                ("capture_boundary", []), ("editable_scope", [[]]), ("targets", [[]]),
                ("qualification", []), ("primary_destination", []), ("schema_version", 2.0),
            ):
                descriptor = deepcopy(valid)
                descriptor[key] = value
                malformed.append(descriptor)
            results.record(
                "malformed-proposal-types-return-errors-without-writes",
                all(rejects_proposal_without_writes(root, descriptor) for descriptor in malformed),
            )

        legacy_errors, legacy_count = validate_capture_ledger(REPO_ROOT / "wiki/_state/capture-runs.jsonl")
        results.record("existing-ledger-validates-unchanged", not legacy_errors and legacy_count >= 0)

        legacy_bytes = (REPO_ROOT / "wiki/_state/capture-runs.jsonl").read_bytes()
        record = capture_application_record(
            authorization_digest="a" * 64,
            capture_boundary="artifact-promotion",
            purpose="Mixed ledger eval",
            qualification=qualification("artifact-promotion"),
            primary_destination="wiki/concepts/mixed-ledger-eval.md",
            editable_scope=["wiki/concepts/mixed-ledger-eval.md"],
            targets=[
                {
                    "path": "wiki/concepts/mixed-ledger-eval.md",
                    "preimage_sha256": None,
                    "preimage_mode": None,
                    "postimage_sha256": "b" * 64,
                    "postimage_mode": 0o644,
                }
            ],
        )
        mixed = append_application_to_ledger(legacy_bytes, record, repo_root=REPO_ROOT)
        mixed_validation = validate_capture_ledger_text(mixed.decode("utf-8"), repo_root=REPO_ROOT)
        results.record(
            "legacy-and-new-records-validate-together",
            len(mixed) > len(legacy_bytes) and not mixed_validation.errors and not validate_capture_application(record, repo_root=REPO_ROOT),
        )

        for words, pages, life_context, accepted in (
            (300, 3, True, False), (301, 2, True, False),
            (301, 3, False, False), (301, 3, True, True),
        ):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                make_repo(root, boundary="analysis-capture")
                descriptor = json.loads((root / "tmp/exact.json").read_text())
                postimage = b"word " * words
                (root / "tmp/exact.md").write_bytes(postimage)
                descriptor["targets"][0]["postimage_sha256"] = sha256(postimage)
                descriptor["qualification"].update(synthesized_pages=pages, life_context=life_context)
                if accepted:
                    sidecar = {**descriptor["targets"][0], "destination": "wiki/index.md"}
                    descriptor["targets"].append(sidecar)
                    descriptor["editable_scope"].append("wiki/index.md")
                    (root / "tmp/exact.json").write_bytes(canonical_json_bytes(descriptor))
                    preview = prepare_capture_proposal(root, "tmp/exact.json")
                    applied = apply_capture_proposal(root, "tmp/exact.json", preview["authorization_digest"])
                    ok = applied["result_code"] == "APPLIED" and (root / "wiki/index.md").read_bytes() == postimage
                else:
                    ok = rejects_proposal_without_writes(root, descriptor)
                    try:
                        apply_capture_proposal(root, "tmp/exact.json", "a" * 64)
                    except CaptureProposalError:
                        ok = ok and not (root / "wiki/analyses/exact.md").exists()
                    else:
                        ok = False
                results.record(f"analysis-qualification-{words}-words-{pages}-pages-life-{life_context}", ok)

        for boundary in ("artifact-promotion", "synthesis-promotion"):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                make_repo(root, boundary="analysis-capture", existing=True)
                descriptor = json.loads((root / "tmp/exact.json").read_text())
                descriptor["capture_boundary"] = boundary
                descriptor["qualification"] = qualification(boundary)
                (root / "tmp/exact.json").write_bytes(canonical_json_bytes(descriptor))
                preview = prepare_capture_proposal(root, "tmp/exact.json")
                results.record(f"existing-analysis-update-{boundary}-remains-valid", bool(preview))

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, existing=True)
            descriptor = json.loads((root / "tmp/exact.json").read_text())
            (root / "tmp/exact.md").chmod(0o755)
            descriptor["targets"][0]["postimage_mode"] = 0o755
            extra = {**descriptor["targets"][0], "destination": "wiki/concepts/new.md",
                     "expected_preimage": "ABSENT", "expected_preimage_mode": None}
            descriptor["targets"].append(extra)
            descriptor["editable_scope"].append(extra["destination"])
            (root / "tmp/exact.json").write_bytes(canonical_json_bytes(descriptor))
            choices = preparation_input(descriptor)
            (root / "tmp/input.json").write_text(json.dumps(choices, indent=2))
            before = {item.relative_to(root) for item in root.rglob("*")}
            prepared = create_capture_proposal(root, "tmp/input.json", "tmp/generated.json")
            generated = (root / "tmp/generated.json").read_bytes()
            manual = prepare_capture_proposal(root, "tmp/exact.json")
            automatic = prepare_capture_proposal(root, "tmp/generated.json")
            results.record(
                "preparation-matches-manual-bytes-digest-scope-and-modes",
                prepared == {"result_code": "PREPARED", "proposal_path": "tmp/generated.json"}
                and generated == canonical_json_bytes(descriptor)
                and manual["authorization_digest"] == automatic["authorization_digest"]
                and stat.S_IMODE((root / "tmp/generated.json").stat().st_mode) == 0o600
                and {item.relative_to(root) for item in root.rglob("*")} - before == {Path("tmp/generated.json")},
            )
            with patch.object(capture_gate, "__file__", str(root / "_tools/capture_gate.py")):
                with patch("sys.argv", ["capture_gate.py", "--prepare", "tmp/input.json", "--output", "tmp/cli.json"]):
                    with redirect_stdout(io.StringIO()) as prepare_output:
                        prepare_code = capture_gate.main()
                with patch("sys.argv", ["capture_gate.py", "--proposal", "tmp/cli.json", "--json"]):
                    with redirect_stdout(io.StringIO()) as preview_output:
                        preview_code = capture_gate.main()
            results.record("preparation-cli-keeps-preview-a-separate-step",
                           prepare_code == 0 and json.loads(prepare_output.getvalue())["result_code"] == "PREPARED"
                           and preview_code == 2
                           and json.loads(preview_output.getvalue())["authorization_digest"] == manual["authorization_digest"]
                           and not (root / "tmp/.capture-runs.lock").exists())
            (root / "wiki/concepts/exact.md").write_bytes(b"changed destination")
            try:
                apply_capture_proposal(root, "tmp/generated.json", automatic["authorization_digest"])
            except CaptureProposalError as exc:
                stale_destination_rejected = "preimage changed" in str(exc)
            else:
                stale_destination_rejected = False
            (root / "tmp/exact.md").write_bytes(b"changed staged content")
            try:
                prepare_capture_proposal(root, "tmp/generated.json")
            except CaptureProposalError as exc:
                stale_stage_rejected = "postimage hash mismatch" in str(exc)
            else:
                stale_stage_rejected = False
            results.record("prepared-proposal-detects-later-destination-and-staged-edits", stale_destination_rejected and stale_stage_rejected)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            descriptor = json.loads((root / "tmp/exact.json").read_text())
            choices = preparation_input(descriptor)
            invalid_inputs = [None, [], 7, "bad", {**choices, "editable_scope": []},
                              {**choices, "schema_version": True}, {**choices, "targets": [[]]}]
            for key, value in (("postimage_mode", 0o644), ("staged_path", "tmp/missing.md"),
                               ("destination", "raw/forbidden.md"), ("destination", "wiki/../outside.md")):
                invalid = deepcopy(choices)
                invalid["targets"][0][key] = value
                invalid_inputs.append(invalid)
            rejected = [preparation_rejected(root, value) for value in invalid_inputs]
            results.record("preparation-rejects-invalid-input-without-authority-writes",
                           all(rejected) and not (root / "tmp/generated.json").exists()
                           and not (root / ".wiki-transactions").exists()
                           and not (root / "tmp/.capture-runs.lock").exists())
            unicode_rejections = []
            for key, value in (("staged_path", "tmp/\ud800.md"), ("destination", "wiki/concepts/\ud800.md")):
                invalid = deepcopy(choices)
                invalid["targets"][0][key] = value
                (root / "tmp/input.json").write_text(json.dumps(invalid))
                before = {item.relative_to(root): item.read_bytes() for item in root.rglob("*") if item.is_file()}
                with patch.object(capture_gate, "__file__", str(root / "_tools/capture_gate.py")), \
                     patch("sys.argv", ["capture_gate.py", "--prepare", "tmp/input.json", "--output", "tmp/unicode.json"]), \
                     redirect_stdout(io.StringIO()) as output:
                    try:
                        code = capture_gate.main()
                    except Exception:
                        unicode_rejections.append(False)
                    else:
                        after = {item.relative_to(root): item.read_bytes() for item in root.rglob("*") if item.is_file()}
                        unicode_rejections.append(code == 3 and "UTF-8" in output.getvalue() and before == after)
            results.record("preparation-invalid-unicode-paths-fail-without-traceback-or-writes", all(unicode_rejections))
            for case in ("existing", "symlink", "hardlink"):
                output = root / f"tmp/{case}.json"
                if case == "existing":
                    output.write_bytes(b"keep")
                elif case == "symlink":
                    output.symlink_to(root / "tmp/exact.md")
                else:
                    os.link(root / "tmp/exact.md", output)
                before = output.read_bytes()
                results.record(f"preparation-preserves-{case}-output",
                               preparation_rejected(root, choices, f"tmp/{case}.json") and output.read_bytes() == before)
                output.unlink()

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            choices = preparation_input(json.loads((root / "tmp/exact.json").read_text()))
            output = root / "tmp/generated.json"
            real_open = os.open

            def concurrent_creator(path, flags, *args, **kwargs):
                if Path(path).resolve() == output.resolve() and flags & os.O_EXCL:
                    output.write_bytes(b"winner")
                return real_open(path, flags, *args, **kwargs)

            with patch.object(capture_gate.os, "open", side_effect=concurrent_creator):
                rejected = preparation_rejected(root, choices)
            results.record("preparation-never-overwrites-concurrent-creator", rejected and output.read_bytes() == b"winner",
                           f"rejected={rejected}; bytes={output.read_bytes()!r}")
            output.unlink()
            with patch.object(capture_gate.os, "write", side_effect=OSError("write failed")):
                rejected = preparation_rejected(root, choices)
            results.record("failed-preparation-retains-incomplete-output",
                           rejected and output.exists() and output.read_bytes() == b"")
            if output.exists():
                output.unlink()

            real_lstat = Path.lstat
            resolved_output = output.resolve()
            cleanup_race = {"failed_write": False}

            def fail_before_cleanup(_descriptor, _content):
                cleanup_race["failed_write"] = True
                raise OSError("write failed before cleanup")

            def replace_after_inode_observation(path, *args, **kwargs):
                observed = real_lstat(path, *args, **kwargs)
                if cleanup_race["failed_write"] and path == resolved_output:
                    output.unlink()
                    output.write_bytes(b"replacement after inode observation")
                return observed

            with patch.object(capture_gate.os, "write", side_effect=fail_before_cleanup), \
                 patch.object(Path, "lstat", new=replace_after_inode_observation):
                rejected = preparation_rejected(root, choices)
            results.record("failed-preparation-never-unlinks-after-inode-observation",
                           rejected and output.exists())
            if output.exists():
                output.unlink()

            def replace_during_failed_write(_descriptor, _content):
                output.unlink()
                output.write_bytes(b"replacement")
                raise OSError("write failed after replacement")

            with patch.object(capture_gate.os, "write", side_effect=replace_during_failed_write):
                rejected = preparation_rejected(root, choices)
            results.record("failed-preparation-preserves-raced-replacement", rejected and output.read_bytes() == b"replacement")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root)
            policy_path = root / "_meta/capture-policy.json"
            original_policy = json.loads(policy_path.read_text())
            bad_policies = [None, [], 7, "bad", {**original_policy, "extra": 1}]
            for key, value in (("schema_version", True), ("minimum_analysis_words", True),
                               ("minimum_analysis_words", 0), ("minimum_synthesized_pages", -1),
                               ("promotion_triggers", []), ("promotion_triggers", [[]]),
                               ("promotion_triggers", ["bad-trigger"]),
                               ("promotion_triggers", ["same", "same"])):
                bad_policies.append({**original_policy, key: value})
            failures = []
            for value in bad_policies:
                policy_path.write_text(json.dumps(value))
                try:
                    load_capture_policy(policy_path)
                except CapturePolicyError:
                    failures.append(True)
                else:
                    failures.append(False)
            policy_path.write_text('{"schema_version":1,"schema_version":1}')
            try:
                load_capture_policy(policy_path)
            except CapturePolicyError as exc:
                duplicate_rejected = "duplicate" in str(exc)
            else:
                duplicate_rejected = False
            try:
                apply_capture_proposal(root, "tmp/exact.json", "a" * 64)
            except (CapturePolicyError, CaptureProposalError):
                invalid_admission_rejected = not (root / "wiki/concepts/exact.md").exists()
            else:
                invalid_admission_rejected = False
            results.record("capture-policy-rejects-invalid-shapes-before-admission-writes",
                           all(failures) and duplicate_rejected and invalid_admission_rejected)
            policy_path.write_text(json.dumps({**original_policy, "promotion_triggers": ["ranking_or_framework"],
                                              "minimum_synthesized_pages": 5}))
            history_ok = not validate_capture_application(record, repo_root=root)
            try:
                prepare_capture_proposal(root, "tmp/exact.json")
            except CaptureProposalError:
                current_rejected = True
            else:
                current_rejected = False
            results.record("current-policy-is-reloaded-without-changing-historical-records", history_ok and current_rejected)
            policy_path.write_text(json.dumps(original_policy))
            preview = prepare_capture_proposal(root, "tmp/exact.json")
            policy_path.write_text(json.dumps({**original_policy, "promotion_triggers": ["ranking_or_framework"]}))
            try:
                apply_capture_proposal(root, "tmp/exact.json", preview["authorization_digest"])
            except CaptureProposalError:
                changed_policy_rejected = not (root / "wiki/concepts/exact.md").exists()
            else:
                changed_policy_rejected = False
            results.record("apply-rechecks-policy-after-preview-without-writing", changed_policy_rejected)


        def concurrent_apply(root_text: str, proposal: str, digest: str, queue) -> None:
            root = Path(root_text)
            try:
                with working_directory(root):
                    result = apply_capture_proposal(root, proposal, digest)
                queue.put(result["result_code"])
            except Exception as exc:
                queue.put(type(exc).__name__ + ":" + str(exc))


        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_repo(root, slug="one")
            make_repo(root, slug="two")
            with working_directory(root):
                digest_one = prepare_capture_proposal(root, "tmp/one.json")["authorization_digest"]
                digest_two = prepare_capture_proposal(root, "tmp/two.json")["authorization_digest"]
            context = multiprocessing.get_context("fork")
            queue = context.Queue()
            processes = [
                context.Process(
                    target=concurrent_apply,
                    args=(str(root), proposal, digest, queue),
                )
                for proposal, digest in (("tmp/one.json", digest_one), ("tmp/two.json", digest_two))
            ]
            for process in processes:
                process.start()
            for process in processes:
                process.join(20)
            outcomes = [queue.get(timeout=2), queue.get(timeout=2)]
            with working_directory(root):
                errors, count = validate_capture_ledger(root / "wiki/_state/capture-runs.jsonl")
            results.record(
                "concurrent-writers-lose-no-records",
                sorted(outcomes) == ["APPLIED", "APPLIED"] and not errors and count == LEGACY_APPROVALS + 2,
                str(outcomes),
            )

        free_gate = os.popen(
            f"{json.dumps(str(Path(os.sys.executable)))} {json.dumps(str(REPO_ROOT / '_tools/capture_gate.py'))}"
        ).read()
        results.record("unapproved-invocation-is-blocked", "CAPTURE GATE: BLOCKED" in free_gate)


        for operation in ("prepare", "apply"):
            with tempfile.TemporaryDirectory(prefix="wiki-capture-swap-") as td:
                root = Path(td).resolve()
                make_repo(root, existing=True)
                digest = prepare_capture_proposal(root, "tmp/exact.json")["authorization_digest"]
                outside = root / "outside"
                (outside / "concepts").mkdir(parents=True)
                (outside / "concepts/exact.md").write_bytes(b"outside")
                (outside / "exact.md").write_bytes(b"outside-stage")
                ledger_before = (root / "wiki/_state/capture-runs.jsonl").read_bytes()
                fired = [False]
                original_read = capture_gate.read_regular_bytes
                original_prepare = capture_gate.prepare_capture_proposal
                def substitute():
                    fired[0] = True
                    ancestor = "tmp" if operation == "prepare" else "wiki"
                    (root / ancestor).rename(root / ("saved-" + ancestor))
                    (root / ancestor).symlink_to(outside, target_is_directory=True)
                def prepare_then_swap(*args, **kwargs):
                    result = original_prepare(*args, **kwargs)
                    if not fired[0]: substitute()
                    return result
                def read_then_swap(path, *args, **kwargs):
                    result = original_read(path, *args, **kwargs)
                    if path == root / "tmp/exact.json" and not fired[0]: substitute()
                    return result
                with patch.object(capture_gate, "prepare_capture_proposal", prepare_then_swap if operation == "apply" else original_prepare), patch.object(capture_gate, "read_regular_bytes", read_then_swap if operation == "prepare" else original_read):
                    try:
                        if operation == "prepare": prepare_capture_proposal(root, "tmp/exact.json")
                        else: apply_capture_proposal(root, "tmp/exact.json", str(digest))
                    except (OSError, CaptureProposalError, RepoPathError):
                        rejected = True
                    else:
                        rejected = False
                retained_ledger = (
                    root / "saved-wiki/_state/capture-runs.jsonl"
                    if operation == "apply"
                    else root / "wiki/_state/capture-runs.jsonl"
                )
                results.record("capture-" + operation + "-ancestor-swap-is-blocked", fired[0] and rejected
                    and (outside / "concepts/exact.md").read_bytes() == b"outside"
                    and not (outside / "_state/capture-runs.jsonl").exists()
                    and retained_ledger.read_bytes() == ledger_before)

        # On-demand governed entity folder creation: prepare/preview must stay read-only,
        # approved apply creates the missing governed folder atomically, rollback removes it,
        # and ungoverned or symlinked entity folders remain blocked.
        with tempfile.TemporaryDirectory(prefix="wiki-capture-ondemand-") as td:
            root = Path(td).resolve()
            for directory in ("_meta", "tmp", "wiki/_state"):
                (root / directory).mkdir(parents=True, exist_ok=True)
            (root / "_meta/capture-policy.json").write_bytes(
                (REPO_ROOT / "_meta/capture-policy.json").read_bytes()
            )
            (root / "_meta/entity-catalog.json").write_bytes(
                (REPO_ROOT / "_meta/entity-catalog.json").read_bytes()
            )
            (root / "wiki/_state/capture-runs.jsonl").write_bytes(FROZEN_PREFIX_BYTES)
            postimage = ("word " * 301).encode() + b"\n"
            (root / "tmp/first.md").write_bytes(postimage)
            prep_input = {
                "schema_version": 1,
                "capture_boundary": "analysis-capture",
                "purpose": "Create first analysis in absent governed folder",
                "qualification": qualification("analysis-capture"),
                "primary_destination": "wiki/analyses/first.md",
                "targets": [{"destination": "wiki/analyses/first.md", "staged_path": "tmp/first.md"}],
            }
            (root / "tmp/prep-input.json").write_bytes(canonical_json_bytes(prep_input))
            created = create_capture_proposal(root, "tmp/prep-input.json", "tmp/proposal.json")
            prepared = prepare_capture_proposal(root, "tmp/proposal.json")
            results.record(
                "on-demand-prepare-and-preview-do-not-create-folder",
                created["result_code"] == "PREPARED"
                and not (root / "wiki/analyses").exists(),
            )
            applied = apply_capture_proposal(
                root, "tmp/proposal.json", str(prepared["authorization_digest"])
            )
            results.record(
                "on-demand-apply-creates-governed-folder-atomically",
                applied["result_code"] == "APPLIED"
                and (root / "wiki/analyses/first.md").read_bytes() == postimage,
            )

            # Rollback removes a newly created governed folder when a later write fails.
            (root / "tmp/second.md").write_bytes(b"concept body\n")
            rb_input = {
                "schema_version": 1,
                "capture_boundary": "artifact-promotion",
                "purpose": "Rollback newly created governed folder on failure",
                "qualification": qualification("artifact-promotion"),
                "primary_destination": "wiki/concepts/second.md",
                "targets": [{"destination": "wiki/concepts/second.md", "staged_path": "tmp/second.md"}],
            }
            (root / "tmp/rb-input.json").write_bytes(canonical_json_bytes(rb_input))
            create_capture_proposal(root, "tmp/rb-input.json", "tmp/rb-proposal.json")
            rb_prepared = prepare_capture_proposal(root, "tmp/rb-proposal.json")
            real_replace = os.replace
            replace_calls = [0]

            def fail_second_replace(src, dst):
                replace_calls[0] += 1
                if replace_calls[0] == 2:
                    raise OSError("simulated batch failure")
                return real_replace(src, dst)

            with patch.object(os, "replace", fail_second_replace):
                try:
                    apply_capture_proposal(
                        root, "tmp/rb-proposal.json", str(rb_prepared["authorization_digest"])
                    )
                except OSError:
                    rb_failed = True
                else:
                    rb_failed = False
            results.record(
                "on-demand-apply-rollback-removes-created-folder",
                rb_failed
                and not (root / "wiki/concepts").exists()
                and not (root / "wiki/concepts/second.md").exists(),
            )

            # Ungoverned missing folder is rejected even when wiki/ is safe.
            rogue_input = {
                "schema_version": 1,
                "capture_boundary": "artifact-promotion",
                "purpose": "Reject ungoverned missing folder",
                "qualification": qualification("artifact-promotion"),
                "primary_destination": "wiki/rogue/bad.md",
                "targets": [{"destination": "wiki/rogue/bad.md", "staged_path": "tmp/second.md"}],
            }
            (root / "tmp/rogue-input.json").write_bytes(canonical_json_bytes(rogue_input))
            try:
                create_capture_proposal(root, "tmp/rogue-input.json", "tmp/rogue-proposal.json")
            except (OSError, CaptureProposalError):
                rogue_rejected = True
            else:
                rogue_rejected = False
            results.record(
                "on-demand-rejects-ungoverned-missing-folder",
                rogue_rejected and not (root / "wiki/rogue").exists(),
            )

            # Dangling symlink at a governed folder path is rejected.
            (root / "wiki/decisions").symlink_to(root / "missing-outside")
            link_input = {
                "schema_version": 1,
                "capture_boundary": "artifact-promotion",
                "purpose": "Reject dangling symlink governed folder",
                "qualification": qualification("artifact-promotion"),
                "primary_destination": "wiki/decisions/bad.md",
                "targets": [{"destination": "wiki/decisions/bad.md", "staged_path": "tmp/second.md"}],
            }
            (root / "tmp/link-input.json").write_bytes(canonical_json_bytes(link_input))
            try:
                create_capture_proposal(root, "tmp/link-input.json", "tmp/link-proposal.json")
            except (OSError, CaptureProposalError, RepoPathError):
                link_rejected = True
            else:
                link_rejected = False
            results.record("on-demand-rejects-dangling-symlink-folder", link_rejected)

            # Symlinked _meta/entity-catalog.json cannot authorize an arbitrary folder.
            evil_catalog = root / "tmp/evil-catalog.json"
            evil_catalog.write_text(
                '{"schema_version": 1, "description": "evil", "types": ['
                '{"folder": "rogue", "type": "rogue", "purpose": "Evil.", '
                '"review_date": "optional", "authority_freshness": "contextual", '
                '"verification": "when-authority-requires"}]}',
                encoding="utf-8",
            )
            (root / "_meta/entity-catalog.json").unlink()
            (root / "_meta/entity-catalog.json").symlink_to(evil_catalog)
            symlink_cat_input = {
                "schema_version": 1,
                "capture_boundary": "artifact-promotion",
                "purpose": "Reject symlinked entity-catalog authorizing rogue folder",
                "qualification": qualification("artifact-promotion"),
                "primary_destination": "wiki/rogue/evil.md",
                "targets": [{"destination": "wiki/rogue/evil.md", "staged_path": "tmp/second.md"}],
            }
            (root / "tmp/symcat-input.json").write_bytes(canonical_json_bytes(symlink_cat_input))
            try:
                create_capture_proposal(root, "tmp/symcat-input.json", "tmp/symcat-proposal.json")
            except (OSError, CaptureProposalError, RepoPathError):
                symcat_rejected = True
            else:
                symcat_rejected = False
            results.record(
                "on-demand-rejects-symlinked-entity-catalog",
                symcat_rejected and not (root / "wiki/rogue").exists(),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
