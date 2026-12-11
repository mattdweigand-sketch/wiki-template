#!/usr/bin/env python3
"""Regression evals for the structured approval ledger validator.

The schema header is frozen as exact prefix bytes owned by
``capture_ledger.FROZEN_LEGACY_PREFIX``. CLI cases run on ledgers that
start with the real frozen prefix. In-process cases that need a different
start pass an explicitly pinned fixture prefix; nothing bypasses the freeze.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
import unittest

from eval_lib import EvalTestCase, active_results

from capture_ledger import (
    FROZEN_LEGACY_PREFIX,
    LegacyPrefix,
    capture_application_record,
    legacy_prefix_errors,
    validate_approval,
    validate_capture_application,
    validate_capture_ledger,
    validate_capture_ledger_text,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
APPROVAL_VALIDATOR = REPO_ROOT / "_tools" / "capture_ledger.py"
LIVE_LEDGER = REPO_ROOT / "wiki" / "_state" / "capture-runs.jsonl"
FROZEN_PREFIX_BYTES = LIVE_LEDGER.read_bytes()[: FROZEN_LEGACY_PREFIX.size]
FROZEN_LINES = FROZEN_PREFIX_BYTES.decode("utf-8").splitlines(keepends=True)

results = active_results


def render(line: object | str) -> str:
    if isinstance(line, str):
        return line
    return json.dumps(line, sort_keys=True, separators=(",", ":"))


def run_cli(name: str, content: bytes, expect_code: int, expect: tuple[str, ...] = ()) -> None:
    with tempfile.TemporaryDirectory(prefix="wiki-ledger-eval-") as td:
        path = Path(td) / "ledger.jsonl"
        path.write_bytes(content)
        proc = subprocess.run(
            [sys.executable, str(APPROVAL_VALIDATOR), str(path)],
            text=True,
            capture_output=True,
            check=False,
        )
    output = proc.stdout + proc.stderr
    ok = proc.returncode == expect_code and all(marker in output for marker in expect)
    missing = [marker for marker in expect if marker not in output]
    detail = f"exit {proc.returncode} (expected {expect_code}); missing {missing}; output: " + output.replace("\n", " | ")
    results.record(name, ok, detail)


def run_validator(name: str, lines: list[object | str], expect_code: int,
                  expect: tuple[str, ...] = ()) -> None:
    """Validate the real frozen prefix followed by ``lines`` through the CLI."""
    tail = "".join(render(line) + "\n" for line in lines)
    run_cli(name, FROZEN_PREFIX_BYTES + tail.encode("utf-8"), expect_code, expect)


def pin(prefix: bytes) -> LegacyPrefix:
    """Explicitly pin a fixture prefix for in-process validation."""
    return LegacyPrefix(prefix.count(b"\n"), len(prefix), hashlib.sha256(prefix).hexdigest())


def check_text(name: str, text: str, prefix: LegacyPrefix, valid: bool,
               expect: tuple[str, ...] = ()) -> None:
    result = validate_capture_ledger_text(text, repo_root=REPO_ROOT, legacy_prefix=prefix)
    joined = "; ".join(result.errors)
    ok = (not result.errors) == valid and all(marker in joined for marker in expect)
    results.record(name, ok, joined or "no errors")


def approval_schema() -> dict[str, object]:
    return {
        "record_type": "schema",
        "schema_version": 1,
        "description": "approval ledger fixture",
    }


def legacy_capture() -> dict[str, object]:
    return {
        "record_type": "capture_approval",
        "schema_version": 1,
        "approval_status": "approved",
        "artifact": "Fixture analysis",
        "route": "analysis-capture",
        "phase": "accepted",
        "primary_home": "wiki/analyses/fixture.md",
        "pages_touched": ["wiki/analyses/fixture.md", "wiki/index.md"],
        "synthesized_pages": 3,
        "word_count": 301,
        "life_context": True,
        "triggers": [],
        "approved_at": "2026-06-15T00:00:00+00:00",
    }


def legacy_synthesis() -> dict[str, object]:
    return {
        "record_type": "synthesis_approval",
        "schema_version": 1,
        "approval_status": "approved",
        "artifact": "Fixture synthesis",
        "drafts": "wiki/overview.md draft",
        "primary_home": "wiki/synthesis.md",
        "pages_touched": ["wiki/synthesis.md", "wiki/overview.md"],
        "ledger_update_required": True,
        "approved_at": "2026-06-15T00:00:00+00:00",
    }


class LedgersTests(EvalTestCase):
    def test_suite(self) -> None:
        application = capture_application_record(
            authorization_digest="a" * 64,
            capture_boundary="artifact-promotion",
            purpose="Historical application fixture",
            qualification={"synthesized_pages": 0, "life_context": False,
                           "triggers": ["reusable_distinction"], "reviewed_synthesis": False},
            primary_destination="wiki/concepts/fixture.md",
            editable_scope=["wiki/concepts/fixture.md"],
            targets=[{"path": "wiki/concepts/fixture.md", "preimage_sha256": None,
                      "preimage_mode": None, "postimage_sha256": "b" * 64, "postimage_mode": 0o644}],
        )


        # ---- Frozen legacy prefix ----
        results.record(
            "live-ledger-begins-with-the-frozen-prefix",
            len(FROZEN_LINES) == FROZEN_LEGACY_PREFIX.lines
            and not legacy_prefix_errors(LIVE_LEDGER.read_bytes(), FROZEN_LEGACY_PREFIX),
            f"lines={len(FROZEN_LINES)}",
        )
        run_cli("live-ledger-validates", LIVE_LEDGER.read_bytes(), 0, ("validation passed",))
        run_validator("modern-append-after-prefix-passes", [application], 0, ("validation passed",))
        run_cli(
            "prefix-truncation-fails",
            FROZEN_PREFIX_BYTES[:64],
            1,
            ("frozen legacy prefix",),
        )
        run_cli(
            "prefix-removed-entirely-fails",
            b"",
            1,
            ("shorter than the frozen legacy prefix",),
        )
        changed = bytearray(FROZEN_PREFIX_BYTES)
        position = FROZEN_PREFIX_BYTES.index(b'"Append-only') + 1
        changed[position:position + 1] = b"a"
        run_cli("prefix-changed-byte-fails", bytes(changed), 1, ("frozen legacy prefix bytes changed",))
        multi_legacy = "".join(render(r) + "\n" for r in (approval_schema(), legacy_capture(), legacy_synthesis()))
        multi_reordered = "".join(render(r) + "\n" for r in (approval_schema(), legacy_synthesis(), legacy_capture()))
        check_text(
            "prefix-reordered-legacy-lines-fail",
            multi_reordered,
            pin(multi_legacy.encode("utf-8")),
            False,
            ("frozen legacy prefix bytes changed",),
        )
        schema_only = (render(approval_schema()) + "\n").encode("utf-8")
        check_text(
            "pinned-fixture-prefix-passes",
            schema_only.decode("utf-8") + render(application) + "\n",
            pin(schema_only),
            True,
        )
        wrong_boundary = pin(schema_only)
        check_text(
            "prefix-incorrect-line-boundary-fails",
            schema_only.decode("utf-8"),
            LegacyPrefix(wrong_boundary.lines + 1, wrong_boundary.size, wrong_boundary.sha256),
            False,
            ("boundary mismatch",),
        )
        short_pin = pin(schema_only[:-1])
        check_text(
            "prefix-ending-mid-line-fails",
            schema_only.decode("utf-8"),
            LegacyPrefix(1, short_pin.size, short_pin.sha256),
            False,
            ("boundary mismatch",),
        )
        for name, record in (("capture", legacy_capture()), ("synthesis", legacy_synthesis())):
            run_validator(
                f"later-legacy-{name}-approval-fails",
                [record],
                1,
                ("records are frozen; new legacy approvals are rejected",),
            )
            check_text(
                f"later-legacy-{name}-approval-fails-after-pinned-fixture-prefix",
                schema_only.decode("utf-8") + render(record) + "\n",
                pin(schema_only),
                False,
                ("records are frozen",),
            )
        check_text(
            "legacy-records-inside-a-pinned-prefix-pass",
            schema_only.decode("utf-8") + render(legacy_capture()) + "\n",
            pin(schema_only + (render(legacy_capture()) + "\n").encode("utf-8")),
            True,
        )

        # ---- Generic structure ----
        run_validator("malformed-json-fails", ["{not json"], 1, ("invalid JSON",))
        duplicate_key_line = render(application).replace(
            '"purpose":"Historical application fixture"',
            '"purpose":"evil","purpose":"Historical application fixture"',
            1,
        )
        run_validator("duplicate-json-key-fails", [duplicate_key_line], 1, ("duplicate JSON key: purpose",))
        run_validator("unhashable-record-type-fails-cleanly", [{"record_type": []}], 1, ("unsupported record_type",))
        run_validator("blank-line-fails", ["", application], 1, ("blank lines are not allowed",))
        run_validator("duplicate-schema-fails", [approval_schema()], 1, ("expected exactly one schema record",))
        run_validator("schema-not-first-fails", [approval_schema()], 1, ("schema record must be the first line",))
        check_text(
            "missing-schema-fails",
            render(application) + "\n",
            pin(b""),
            False,
            ("expected exactly one schema record, found 0",),
        )
        run_validator("duplicate-approval-record-fails", [application, application], 1, ("duplicate approval record",))
        same_digest = deepcopy(application)
        same_digest["purpose"] = "Different purpose, same authorization"
        run_validator(
            "duplicate-authorization-digest-fails",
            [application, same_digest],
            1,
            ("duplicate capture application authorization_digest",),
        )

        live_o = subprocess.run(
            [sys.executable, "-O", str(APPROVAL_VALIDATOR)],
            text=True, capture_output=True, check=False, cwd=REPO_ROOT,
        )
        results.record(
            "live-ledger-validates-under-python-O",
            live_o.returncode == 0 and "validation passed" in live_o.stdout,
            f"exit {live_o.returncode}; output: {live_o.stdout.strip()}",
        )

        # ---- Modern application records ----
        for key, value in (
            ("capture_boundary", []), ("schema_version", []), ("qualification", []),
            ("editable_scope", [[]]), ("targets", [[]]), ("primary_destination", []),
        ):
            invalid = deepcopy(application)
            invalid[key] = value
            run_validator("application-malformed-" + key, [invalid], 1, ("validation failed",))

        for value in (None, [], 7, "bad"):
            results.record("application-top-level-type-" + type(value).__name__,
                           bool(validate_capture_application(value)))
            results.record("approval-top-level-type-" + type(value).__name__,
                           bool(validate_approval(value)))

        legacy_application = deepcopy(application)
        legacy_application["schema_version"] = 2
        for target in legacy_application["targets"]:
            target.pop("preimage_mode")
            target.pop("postimage_mode")
        run_validator("frozen-schema-2-application-remains-readable",
                      [legacy_application], 0, ("validation passed",))

        for historical_application in (legacy_application, application):
            for destination in ("CLAUDE.md", ".claude/commands/wiki-ask.md"):
                retired_target = deepcopy(historical_application)
                retired_target["primary_destination"] = destination
                retired_target["editable_scope"] = [destination]
                retired_target["targets"][0]["path"] = destination
                run_validator(
                    f"frozen-schema-{retired_target['schema_version']}-retired-path-{destination}",
                    [retired_target], 0, ("validation passed",),
                )

        surrogate_application = deepcopy(application)
        surrogate_path = "wiki/concepts/\ud800.md"
        surrogate_application["primary_destination"] = surrogate_path
        surrogate_application["editable_scope"] = [surrogate_path]
        surrogate_application["targets"][0]["path"] = surrogate_path
        run_validator("application-surrogate-path-has-printable-cli-error",
                      [surrogate_application], 1,
                      ("editable_scope path is outside the capture boundary: 'wiki/concepts/\\ud800.md'",))

        with tempfile.TemporaryDirectory(prefix="wiki-ledger-inferred-root-") as td:
            root = Path(td).resolve()
            poisoned = root / "poisoned"
            outside = root / "outside"
            (poisoned / "wiki" / "_state").mkdir(parents=True)
            outside.mkdir()
            (poisoned / "wiki" / "concepts").symlink_to(outside, target_is_directory=True)
            escaped_record = deepcopy(application)
            escaped_record["primary_destination"] = "wiki/concepts/escaped.md"
            escaped_record["editable_scope"] = ["wiki/concepts/escaped.md"]
            escaped_record["targets"][0]["path"] = "wiki/concepts/escaped.md"
            ledger_path = poisoned / "wiki" / "_state" / "capture-runs.jsonl"
            ledger_path.write_bytes(
                FROZEN_PREFIX_BYTES + (json.dumps(escaped_record, sort_keys=True) + "\n").encode("utf-8")
            )
            inferred_errors, _ = validate_capture_ledger(ledger_path)
            results.record(
                "validate-capture-ledger-infers-repo-root-from-wiki-state-path",
                any("outside the capture boundary" in err for err in inferred_errors),
                repr(inferred_errors),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
