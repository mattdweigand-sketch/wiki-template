#!/usr/bin/env python3
"""Public-behavior evals for raw artifact provenance."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest

from eval_lib import EvalTestCase, active_results

import wiki_provenance
from wiki_provenance import (
    load_live_provenance_snapshot,
    resolve_live_source_closure,
    resolve_restored_source_closure,
    validate_ci_provenance,
    validate_live_provenance,
    validate_restored_provenance,
    validate_staged_provenance,
)

results = active_results


def _git(root: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments], cwd=root, check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def _source_page(raw_path: str) -> str:
    return (
        "---\n"
        "title: Fixture source\n"
        "type: source\n"
        "sources: [\"" + raw_path + "\"]\n"
        "---\n\nFixture source.\n"
    )


def _initialize_repository(root: Path, *, manifest: bool = True) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "maintenance.auto", "false")
    _git(root, "config", "gc.auto", "0")
    _git(root, "config", "user.email", "eval@example.invalid")
    _git(root, "config", "user.name", "Wiki Eval")
    (root / "_meta").mkdir()
    (root / "wiki/_state").mkdir(parents=True)
    (root / "wiki/sources").mkdir(parents=True)
    (root / "raw/fixtures").mkdir(parents=True)
    (root / "raw/fixtures/.gitkeep").write_text("", encoding="utf-8")
    (root / ".gitignore").write_text(
        "raw/*\n!raw/.gitkeep\n!raw/README.md\n!raw/*/\nraw/*/*\n!raw/*/.gitkeep\n",
        encoding="utf-8",
    )
    _write_json(root / "_meta/raw-buckets.json", {
        "description": "fixture",
        "policy": "fixture",
        "buckets": {"fixtures": "fixture sources"},
    })
    (root / "wiki/domain.md").write_text("---\nstatus: configured\n---\n")
    if manifest:
        _write_json(root / "wiki/_state/raw-artifacts.json", {
            "artifacts": [], "schema_version": 1,
        })


def _commit_all(root: Path, message: str) -> str:
    _git(root, "add", ".")
    _git(root, "commit", "-qm", message)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def _install_artifact(root: Path, content: bytes = b"source bytes\n") -> None:
    raw_path = "raw/fixtures/source.txt"
    (root / raw_path).write_bytes(content)
    (root / "wiki/sources/fixture-source.md").write_text(_source_page(raw_path))
    _write_json(root / "wiki/_state/raw-artifacts.json", {
        "artifacts": [{
            "captured_at": "2026-08-22",
            "files": [{
                "path": raw_path,
                "sha256": hashlib.sha256(content).hexdigest(),
                "size": len(content),
            }],
            "source_slug": "fixture-source",
        }],
        "schema_version": 1,
    })


def _record(name: str, passed: bool) -> None:
    results.record(name, passed)


class ProvenanceTests(EvalTestCase):
    def test_suite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-provenance-live-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            _commit_all(repository, "accepted fixture")
            _record("valid-live-closure-passes", validate_live_provenance(repository) == ())


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-mutation-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            _commit_all(repository, "accepted fixture")
            (repository / "raw/fixtures/source.txt").write_bytes(b"changed bytes\n")
            _record("raw-byte-mutation-fails", bool(validate_live_provenance(repository)))


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-coordinated-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            _commit_all(repository, "accepted fixture")
            changed = b"coordinated change\n"
            (repository / "raw/fixtures/source.txt").write_bytes(changed)
            manifest = json.loads((repository / "wiki/_state/raw-artifacts.json").read_text())
            manifest["artifacts"][0]["files"][0]["size"] = len(changed)
            manifest["artifacts"][0]["files"][0]["sha256"] = hashlib.sha256(changed).hexdigest()
            _write_json(repository / "wiki/_state/raw-artifacts.json", manifest)
            issues = validate_live_provenance(repository)
            _record(
                "coordinated-mutation-still-fails-against-head",
                any("changed or rebound" in issue for issue in issues),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-delete-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            _commit_all(repository, "accepted fixture")
            _write_json(repository / "wiki/_state/raw-artifacts.json", {
                "artifacts": [], "schema_version": 1,
            })
            issues = validate_live_provenance(repository)
            _record(
                "accepted-deletion-fails",
                any("accepted raw artifact was deleted" in issue for issue in issues),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-staged-") as directory:
            repository = Path(directory)
            _initialize_repository(repository, manifest=False)
            _commit_all(repository, "pre-manifest baseline")
            _install_artifact(repository)
            _git(repository, "add", "wiki/_state/raw-artifacts.json", "wiki/sources/fixture-source.md")
            (repository / "raw/fixtures/source.txt").write_bytes(b"unstaged worktree bytes\n")
            (repository / "wiki/sources/fixture-source.md").write_text("unstaged worktree page\n")
            _record(
                "complete-staged-record-uses-only-index-bytes",
                validate_staged_provenance(repository) == (),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-tracked-raw-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            _git(repository, "add", ".")
            _git(repository, "add", "-f", "raw/fixtures/source.txt")
            _git(repository, "commit", "-qm", "tracked raw fixture")
            _record(
                "tracked-raw-artifact-fails",
                any(
                    "must not be tracked" in issue
                    for issue in validate_live_provenance(repository)
                ),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-tracked-raw-case-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _commit_all(repository, "baseline")
            (repository / "Raw").mkdir(exist_ok=True)
            (repository / "Raw/leak.txt").write_text("secret", encoding="utf-8")
            _git(repository, "add", "-f", "Raw/leak.txt")
            _record(
                "tracked-raw-case-variant-fails",
                any(
                    "must not be tracked" in issue
                    for issue in validate_staged_provenance(repository)
                ),
            )


        def _partial_case(root: Path) -> None:
            _install_artifact(root)
            (root / "raw/fixtures/source.txt").unlink()


        def _duplicate_case(root: Path) -> None:
            _install_artifact(root)
            manifest = json.loads((root / "wiki/_state/raw-artifacts.json").read_text())
            duplicate = json.loads(json.dumps(manifest["artifacts"][0]))
            duplicate["source_slug"] = "second-source"
            manifest["artifacts"].append(duplicate)
            (root / "wiki/sources/second-source.md").write_text(_source_page("raw/fixtures/source.txt"))
            _write_json(root / "wiki/_state/raw-artifacts.json", manifest)


        def _unsafe_case(root: Path) -> None:
            _install_artifact(root)
            manifest = json.loads((root / "wiki/_state/raw-artifacts.json").read_text())
            manifest["artifacts"][0]["files"][0]["path"] = "raw/fixtures/../escape.txt"
            _write_json(root / "wiki/_state/raw-artifacts.json", manifest)


        def _mismatch_case(root: Path) -> None:
            _install_artifact(root)
            manifest = json.loads((root / "wiki/_state/raw-artifacts.json").read_text())
            manifest["artifacts"][0]["files"][0]["sha256"] = "0" * 64
            _write_json(root / "wiki/_state/raw-artifacts.json", manifest)


        def _backslash_case(root: Path) -> None:
            _install_artifact(root)
            manifest = json.loads((root / "wiki/_state/raw-artifacts.json").read_text())
            manifest["artifacts"][0]["files"][0]["path"] = "raw/fixtures/name\\with-backslash.txt"
            _write_json(root / "wiki/_state/raw-artifacts.json", manifest)


        for case_name, mutate in (
            ("partial-record-fails", _partial_case),
            ("duplicate-record-fails", _duplicate_case),
            ("unsafe-record-fails", _unsafe_case),
            ("backslash-path-fails", _backslash_case),
            ("mismatched-record-fails", _mismatch_case),
        ):
            with tempfile.TemporaryDirectory(prefix="wiki-provenance-invalid-") as directory:
                repository = Path(directory)
                _initialize_repository(repository)
                _commit_all(repository, "empty baseline")
                mutate(repository)
                case_issues = validate_live_provenance(repository)
                if case_name == "backslash-path-fails":
                    passed = any("unsafe or outside" in issue for issue in case_issues)
                else:
                    passed = bool(case_issues)
                _record(case_name, passed)


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-ci-base-") as directory:
            repository = Path(directory)
            _initialize_repository(repository, manifest=False)
            _write_json(repository / "wiki/_state/raw-artifacts.json", {"legacy": True})
            _commit_all(repository, "obsolete historical contract")
            _write_json(repository / "wiki/_state/raw-artifacts.json", {
                "artifacts": [], "schema_version": 1,
            })
            trusted_base = _commit_all(repository, "trusted contract base")
            _install_artifact(repository)
            _commit_all(repository, "new accepted artifact")
            _record(
                "ci-uses-only-trusted-base-and-proposal",
                validate_ci_provenance(repository, trusted_base) == (),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-unrelated-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            trusted_base = _commit_all(repository, "accepted fixture")
            (repository / "README.md").write_text("unrelated contract change\n")
            _commit_all(repository, "unrelated change")
            _record(
                "later-unrelated-change-keeps-identity-valid",
                validate_ci_provenance(repository, trusted_base) == (),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-snapshot-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            accepted_revision = _commit_all(repository, "snapshot fixture")
            with patch.object(wiki_provenance, "_live_view", wraps=wiki_provenance._live_view) as live_reads, \
                 patch.object(wiki_provenance, "_revision_view", wraps=wiki_provenance._revision_view) as revision_reads:
                snapshot = load_live_provenance_snapshot(repository)
                first = snapshot.resolve_source_closure("fixture-source")
                second = snapshot.resolve_source_closure("fixture-source")
            _record(
                "snapshot-reuses-identities-from-one-validated-read",
                first is second and snapshot.baseline_revision == accepted_revision
                and (live_reads.call_count, revision_reads.call_count) == (1, 1)
                and first.source_sha256 == hashlib.sha256((repository / first.source_path).read_bytes()).hexdigest(),
            )
            _record("single-source-public-resolver-retains-closure", resolve_live_source_closure(repository, "fixture-source") == first)
            with patch.object(wiki_provenance, "_git", side_effect=AssertionError("restored resolver used Git")), \
                 patch.object(wiki_provenance, "_live_view", wraps=wiki_provenance._live_view) as restored_reads:
                restored = resolve_restored_source_closure(repository, "fixture-source")
            _record("restored-closure-uses-one-offline-view", restored == first and restored_reads.call_count == 1)
            (repository / "raw/fixtures/source.txt").write_bytes(b"changed after snapshot\n")
            try:
                load_live_provenance_snapshot(repository)
            except ValueError:
                failed_fresh = True
            else:
                failed_fresh = False
            _record("later-provenance-snapshot-revalidates-live-bytes", failed_fresh)


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-fixed-baseline-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            accepted_revision = _commit_all(repository, "accepted baseline")
            original_git = wiki_provenance._git
            advanced = False

            def advance_head_after_resolution(repo_root: Path, arguments):
                nonlocal advanced
                result = original_git(repo_root, arguments)
                if arguments == ("rev-parse", "--verify", "HEAD^{commit}") and not advanced:
                    advanced = True
                    _install_artifact(repository, b"different committed source\n")
                    _commit_all(repository, "concurrent baseline change")
                return result

            with patch.object(wiki_provenance, "_git", side_effect=advance_head_after_resolution):
                try:
                    load_live_provenance_snapshot(repository)
                except ValueError as exc:
                    rejected = "changed or rebound" in str(exc)
                else:
                    rejected = False
            _record("resolved-head-cannot-switch-baseline-during-snapshot", advanced and rejected)


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-batch-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            source_path = repository / "wiki/sources/fixture-source.md"
            (repository / "wiki/sources/same-object.md").write_bytes(source_path.read_bytes())
            accepted_revision = _commit_all(repository, "batch fixture")
            original_run = subprocess.run
            with patch.object(wiki_provenance.subprocess, "run", wraps=original_run) as calls:
                staged_issues = validate_staged_provenance(repository)
            batches = [
                call for call in calls.call_args_list
                if call.args[0] == ["git", "cat-file", "--batch"]
            ]
            requested = batches[0].kwargs["input"].splitlines() if batches else []
            _record(
                "staged-views-fetch-shared-objects-once-in-one-batch",
                staged_issues == () and len(batches) == 1
                and len(requested) == len(set(requested)) and bool(requested),
            )
            # Binary contents must be framed by the declared size, not split on newlines.
            content = b"binary\x00source\nwith\nnewlines\xff"
            object_id = subprocess.check_output(
                ["git", "hash-object", "-w", "--stdin"], cwd=repository, input=content,
            ).decode().strip()
            empty_id = subprocess.check_output(
                ["git", "hash-object", "-w", "--stdin"], cwd=repository, input=b"",
            ).decode().strip()
            blobs = wiki_provenance._read_git_blobs(repository, [object_id, empty_id])
            _record(
                "batch-reads-binary-and-empty-blobs-exactly",
                blobs[object_id] == content and blobs[empty_id] == b""
                and wiki_provenance._read_git_blobs(repository, []) == {},
            )
            for label, unreadable in (("missing", "f" * 40), ("non-blob", accepted_revision)):
                try:
                    wiki_provenance._read_git_blobs(repository, [unreadable])
                except ValueError as exc:
                    rejected = str(exc) == f"Git blob {unreadable} is unreadable"
                else:
                    rejected = False
                _record(f"batch-rejects-{label}-object", rejected)

            alternate_index = repository / ".git/alternate-index"
            with patch.dict(os.environ, {"GIT_INDEX_FILE": str(alternate_index)}):
                _git(repository, "read-tree", "HEAD")
                _git(repository, "update-index", "--force-remove", "wiki/_state/raw-artifacts.json")
                alternate_issues = validate_staged_provenance(repository)
            _record(
                "batch-respects-alternate-index-environment",
                any("wiki/_state/raw-artifacts.json: missing" in issue for issue in alternate_issues)
                and validate_staged_provenance(repository) == (),
            )

            _install_artifact(repository, b"staged rebinding\n")
            _git(repository, "add", "wiki/_state/raw-artifacts.json", "wiki/sources/fixture-source.md")
            _record(
                "shared-object-cache-does-not-hide-staged-rebinding",
                any("changed or rebound" in issue for issue in validate_staged_provenance(repository)),
            )
            _commit_all(repository, "rebound fixture")
            _record(
                "shared-object-cache-does-not-hide-ci-rebinding",
                any("changed or rebound" in issue for issue in validate_ci_provenance(repository, accepted_revision)),
            )


        object_id = "a" * 40
        header = object_id.encode() + b" blob "
        for label, output, code in (
            ("truncated-body", header + b"10\nshort\n", 0),
            ("wrong-size", header + b"2\nabc\n", 0),
            ("wrong-object", b"b" * 40 + b" blob 1\nx\n", 0),
            ("bad-size", header + b"-1\nx\n", 0),
            ("missing-header-newline", header + b"1", 0),
            ("trailing-data", header + b"1\nx\nextra", 0),
            ("failed-process", b"", 1),
        ):
            cache: dict[str, bytes] = {}
            response = subprocess.CompletedProcess([], code, stdout=output, stderr=b"")
            with patch.object(wiki_provenance.subprocess, "run", return_value=response):
                try:
                    wiki_provenance._read_git_blobs(Path.cwd(), [object_id], blob_cache=cache)
                except ValueError as exc:
                    rejected = str(exc) == f"Git blob {object_id} is unreadable"
                else:
                    rejected = False
            _record(f"batch-rejects-{label}-without-caching", rejected and not cache)


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-batch-baseline-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            # An unborn HEAD is allowed; a dangling reference must not disable the baseline.
            _git(repository, "add", ".")
            _record("batch-preserves-unborn-head-staging", validate_staged_provenance(repository) == ())
            revision = _commit_all(repository, "baseline fixture")
            head_ref = subprocess.check_output(
                ["git", "symbolic-ref", "HEAD"], cwd=repository, text=True,
            ).strip()
            (repository / ".git" / head_ref).write_text("f" * len(revision) + "\n", encoding="ascii")
            _record("dangling-head-cannot-disable-baseline", bool(validate_staged_provenance(repository)))


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-missing-baseline-blob-") as directory:
            repository = Path(directory)
            _initialize_repository(repository)
            _install_artifact(repository)
            _commit_all(repository, "baseline fixture")
            missing_oid = subprocess.check_output(
                ["git", "rev-parse", "HEAD:wiki/sources/fixture-source.md"], cwd=repository, text=True,
            ).strip()
            source = repository / "wiki/sources/fixture-source.md"
            source.write_text(source.read_text() + "\nIndex-only body update.\n")
            _git(repository, "add", "wiki/sources/fixture-source.md")
            (repository / ".git/objects" / missing_oid[:2] / missing_oid[2:]).unlink()
            issues = validate_staged_provenance(repository)
            _record(
                "unreadable-resolved-baseline-does-not-become-an-empty-baseline",
                any(f"Git blob {missing_oid} is unreadable" in issue for issue in issues),
            )


        with tempfile.TemporaryDirectory(prefix="wiki-provenance-shallow-source-") as source_directory:
            source = Path(source_directory)
            _initialize_repository(source)
            _install_artifact(source)
            trusted_base = _commit_all(source, "accepted fixture")
            (source / "README.md").write_text("next revision\n", encoding="utf-8")
            _commit_all(source, "next revision")
            with tempfile.TemporaryDirectory(prefix="wiki-provenance-shallow-clone-") as clone_directory:
                clone = Path(clone_directory) / "repository"
                subprocess.run(
                    [
                        "git",
                        "clone",
                        "-c",
                        "maintenance.auto=false",
                        "-c",
                        "gc.auto=0",
                        "--quiet",
                        "--depth",
                        "1",
                        source.as_uri(),
                        str(clone),
                    ],
                    check=True,
                )
                shallow_issues = validate_ci_provenance(clone, trusted_base)
                _record("ci-initial-push-rejects-shallow-history", bool(validate_ci_provenance(clone, "0" * 40)))
                _git(clone, "fetch", "--quiet", "--unshallow")
                full_history_issues = validate_ci_provenance(clone, trusted_base)
            _record(
                "ci-trusted-base-requires-fetched-history",
                bool(shallow_issues) and full_history_issues == (),
            )


        for defect in ("manifest-revert", "transient-raw", "merge-deletion", "merge-rebinding", "initial-push", "root-transient-raw-initial-push"):
            with tempfile.TemporaryDirectory(prefix="wiki-provenance-history-") as directory:
                root = Path(directory)
                _initialize_repository(root)
                if defect == "root-transient-raw-initial-push":
                    (root / "raw/fixtures").mkdir(parents=True, exist_ok=True)
                    (root / "raw/fixtures/secret.pdf").write_bytes(b"secret in root commit\n")
                    _git(root, "add", "-f", "raw/fixtures/secret.pdf")
                    base = _commit_all(root, "root commit with leaked raw")
                    _git(root, "rm", "--cached", "raw/fixtures/secret.pdf")
                    _commit_all(root, "conceal root leak")
                    issues = validate_ci_provenance(root, "0" * 40)
                    _record(defect, any("must not be tracked" in issue for issue in issues))
                    continue
                base = _commit_all(root, "trusted empty base")
                _install_artifact(root)
                accepted = _commit_all(root, "accepted identity")
                manifest = (root / "wiki/_state/raw-artifacts.json").read_bytes()
                if defect == "manifest-revert":
                    _install_artifact(root, b"rewritten identity\n")
                    _commit_all(root, "rewrite")
                    (root / "wiki/_state/raw-artifacts.json").write_bytes(manifest)
                    _commit_all(root, "conceal rewrite")
                elif defect == "transient-raw":
                    _git(root, "add", "-f", "raw/fixtures/source.txt")
                    _commit_all(root, "expose raw")
                    _git(root, "rm", "--cached", "raw/fixtures/source.txt")
                    _commit_all(root, "remove exposure")
                elif defect.startswith("merge-"):
                    _git(root, "checkout", "-qb", "side", base)
                    (root / "README.md").write_text("side edit\n", encoding="utf-8")
                    _commit_all(root, "side")
                    _git(root, "merge", "--no-commit", "--no-ff", accepted)
                    if defect == "merge-deletion":
                        _write_json(root / "wiki/_state/raw-artifacts.json", {"artifacts": [], "schema_version": 1})
                        (root / "wiki/sources/fixture-source.md").unlink()
                    else:
                        _install_artifact(root, b"rebound in merge\n")
                    _commit_all(root, "invalid merge resolution")
                (root / "raw/fixtures/source.txt").unlink(missing_ok=True)
                issues = validate_ci_provenance(root, "0" * 40 if defect == "initial-push" else base)
                fragment = "must not be tracked" if defect == "transient-raw" else "accepted raw artifact"
                _record(defect, issues == () if defect == "initial-push" else any(fragment in issue for issue in issues))


        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, "init", "-q")
            _git(root, "config", "maintenance.auto", "false")
            _git(root, "config", "gc.auto", "0")
            _git(root, "config", "user.email", "eval@example.invalid")
            _git(root, "config", "user.name", "Wiki Eval")
            (root / "scripts").mkdir()
            (root / "wiki/sources").mkdir(parents=True)
            (root / "raw/fixtures").mkdir(parents=True)
            (root / "raw/fixtures/.gitkeep").write_text("", encoding="utf-8")
            (root / ".gitignore").write_text("raw/*\n!raw/.gitkeep\n!raw/*/\nraw/*/*\n!raw/*/.gitkeep\n", encoding="utf-8")
            buckets_payload = {"description": "fixture", "policy": "fixture", "buckets": {"fixtures": "fixture sources"}}
            _write_json(root / "scripts/raw-buckets.json", buckets_payload)
            raw_bytes = b"legacy accepted bytes\n"
            (root / "wiki/sources/fixture-source.md").write_text(_source_page("raw/fixtures/source.txt"))
            manifest_payload = {
                "artifacts": [{
                    "captured_at": "2026-08-22",
                    "files": [{
                        "path": "raw/fixtures/source.txt",
                        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                        "size": len(raw_bytes),
                    }],
                    "source_slug": "fixture-source",
                }],
                "schema_version": 1,
            }
            _write_json(root / "scripts/raw-artifacts.json", manifest_payload)
            legacy_base = _commit_all(root, "legacy scripts layout")
            (root / "_meta").mkdir()
            (root / "wiki/_state").mkdir(parents=True)
            _write_json(root / "_meta/raw-buckets.json", buckets_payload)
            _write_json(root / "wiki/_state/raw-artifacts.json", manifest_payload)
            (root / "scripts/raw-buckets.json").unlink()
            (root / "scripts/raw-artifacts.json").unlink()
            (root / "scripts").rmdir()
            _commit_all(root, "migrate to _meta and wiki/_state")
            _record(
                "cross-layout-migration-preserves-ci-provenance",
                validate_ci_provenance(root, legacy_base) == ()
                and validate_ci_provenance(root, "0" * 40) == (),
            )
            _write_json(root / "wiki/_state/raw-artifacts.json", {"artifacts": [], "schema_version": 1})
            (root / "wiki/sources/fixture-source.md").unlink()
            _commit_all(root, "drop accepted artifact after migration")
            dropped = validate_ci_provenance(root, legacy_base)
            _record(
                "cross-layout-migration-still-catches-deleted-artifact",
                any("accepted raw artifact was deleted" in issue for issue in dropped),
            )

        with tempfile.TemporaryDirectory(prefix="wiki-prov-dual-") as td:
            root = Path(td)
            _initialize_repository(root)
            _commit_all(root, "base")
            (root / "scripts").mkdir()
            _write_json(root / "scripts/raw-artifacts.json", {"artifacts": [], "schema_version": 1})
            _record(
                "live-rejects-ambiguous-duplicate-manifest",
                any("ambiguous duplicate" in issue for issue in validate_live_provenance(root)),
            )
            (root / "wiki/_state/raw-artifacts.json").unlink()
            _record(
                "live-rejects-retired-legacy-manifest",
                any("retired legacy registry path" in issue for issue in validate_live_provenance(root)),
            )
            _record(
                "restored-rejects-retired-legacy-manifest",
                any("retired legacy registry path" in issue for issue in validate_restored_provenance(root)),
            )
            # Restore canonical manifest, then test dual and retired raw-buckets.json.
            (root / "scripts/raw-artifacts.json").unlink()
            _write_json(root / "wiki/_state/raw-artifacts.json", {"artifacts": [], "schema_version": 1})
            _write_json(root / "scripts/raw-buckets.json", {"buckets": [], "schema_version": 1})
            _record(
                "live-rejects-ambiguous-duplicate-raw-buckets",
                any("ambiguous duplicate" in issue for issue in validate_live_provenance(root)),
            )
            (root / "_meta/raw-buckets.json").unlink()
            _record(
                "live-rejects-retired-legacy-raw-buckets",
                any("retired legacy registry path" in issue for issue in validate_live_provenance(root)),
            )
            _record(
                "restored-rejects-retired-legacy-raw-buckets",
                any("retired legacy registry path" in issue for issue in validate_restored_provenance(root)),
            )

        with tempfile.TemporaryDirectory(prefix="wiki-prov-missing-base-") as td:
            root = Path(td)
            _initialize_repository(root)
            (root / "wiki/_state/raw-artifacts.json").unlink()
            base_no_manifest = _commit_all(root, "base without manifest")
            (root / "notes.txt").write_text("unrelated edit without manifest\n", encoding="utf-8")
            c1_no_manifest = _commit_all(root, "intermediate commit still missing manifest")
            _write_json(root / "wiki/_state/raw-artifacts.json", {"artifacts": [], "schema_version": 1})
            _commit_all(root, "head introduces manifest")
            missing_issues = validate_ci_provenance(root, base_no_manifest)
            _record(
                "ci-flags-intermediate-missing-manifest-when-base-lacks-manifest",
                any(
                    c1_no_manifest[:12] in issue and "raw-artifacts.json: missing" in issue
                    for issue in missing_issues
                ),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
