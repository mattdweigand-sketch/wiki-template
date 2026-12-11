#!/usr/bin/env python3
"""CLI boundary checks for the exact capture gate."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
import unittest

from eval_lib import EvalTestCase, active_results

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "_tools/capture_gate.py"

results = active_results


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GATE), *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


class GateTests(EvalTestCase):
    def test_suite(self) -> None:
        help_run = run("--help")
        results.record(
            "help-is-read-only",
            help_run.returncode == 0 and "--proposal" in help_run.stdout and "--prepare" in help_run.stdout,
        )

        no_args = run()
        results.record(
            "missing-mode-fails-cleanly",
            no_args.returncode == 3 and "BLOCKED" in no_args.stdout and "Traceback" not in no_args.stderr,
        )

        legacy = run("--approved", "--primary-home", "wiki/concepts/legacy.md")
        results.record(
            "retired-legacy-flags-cannot-authorize",
            legacy.returncode != 0 and "Traceback" not in legacy.stderr,
        )

        digest_without_proposal = run("--approve-digest", "a" * 64)
        results.record(
            "digest-requires-proposal",
            digest_without_proposal.returncode == 3
            and "requires --proposal" in digest_without_proposal.stdout,
        )

        for flags in (
            ("--output", "tmp/prepared.json"),
            ("--prepare", "tmp/input.json"),
            ("--prepare", "tmp/input.json", "--output", "tmp/prepared.json", "--proposal", "tmp/other.json"),
            ("--prepare", "tmp/input.json", "--output", "tmp/prepared.json", "--approve-digest", "a" * 64),
            ("--prepare", "tmp/input.json", "--output", "tmp/prepared.json", "--json"),
        ):
            invalid_mode = run(*flags)
            results.record(
                "preparation-mode-rejects-" + "-".join(flag for flag in flags if flag.startswith("--")),
                invalid_mode.returncode == 3
                and "BLOCKED" in invalid_mode.stdout
                and "Traceback" not in invalid_mode.stderr,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
