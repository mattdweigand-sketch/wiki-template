#!/usr/bin/env python3
"""Hermetic self-tests for the live eval registry and result accounting."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from eval_lib import EvalTestCase, active_results

import wiki_eval


def main() -> int:
    results = active_results
    check = results.record

    registered_helper = getattr(wiki_eval, "registered_eval_scripts", None)
    check(
        "registered-eval-scripts-helper-exists",
        callable(registered_helper),
        "wiki_eval.registered_eval_scripts is missing",
    )

    profile_errors = wiki_eval.suite_profile_errors(
        wiki_eval.SUITES,
        wiki_eval.SUITE_PROFILES,
        wiki_eval.PORTABLE_COMMAND_OVERRIDES,
    )
    check(
        "live-suite-profile-classification-is-complete",
        not profile_errors,
        repr(profile_errors),
    )
    unclassified = dict(wiki_eval.SUITES)
    unclassified["new-suite"] = [sys.executable, "_tools/new-suite.py"]
    check(
        "new-suite-requires-explicit-profile-classification",
        any(
            "missing=['new-suite']" in error
            for error in wiki_eval.suite_profile_errors(
                unclassified,
                wiki_eval.SUITE_PROFILES,
                wiki_eval.PORTABLE_COMMAND_OVERRIDES,
            )
        ),
    )
    portable_commands = wiki_eval.suite_commands_for_profile(wiki_eval.PORTABLE_PROFILE)
    check(
        "portable-profile-excludes-private-tier1",
        "tier1" not in portable_commands,
        repr(portable_commands.get("tier1")),
    )
    check(
        "portable-profile-selects-portable-export-mode",
        portable_commands["export"][-2:] == ["--profile", "portable"],
        repr(portable_commands["export"]),
    )

    workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/wiki-ci.yml").read_text(
        encoding="utf-8"
    )
    check(
        "ci-invokes-the-governed-portable-profile",
        "_tools/wiki-run python3 _tools/wiki_eval.py --profile portable" in workflow
        and "lint.py --tier1" not in workflow,
    )

    with tempfile.TemporaryDirectory(prefix="wiki-eval-runner-") as td:
        scripts_dir = Path(td)
        real = scripts_dir / "wiki_eval_real.py"
        decoy = scripts_dir / "wiki_eval_decoy.py"
        real.write_text("raise SystemExit(0)\n", encoding="utf-8")
        decoy.write_text("raise SystemExit(0)\n", encoding="utf-8")
        suites = {
            "real": [sys.executable, str(real)],
            "decoy-argument": [sys.executable, "runner.py", str(decoy)],
        }
        if callable(registered_helper):
            registered = registered_helper(suites)
            check(
                "only-command-position-one-registers",
                registered == {real.name},
                f"registered={sorted(registered)}",
            )
        else:
            check(
                "only-command-position-one-registers",
                False,
                "registration helper unavailable",
            )
        try:
            orphans = wiki_eval.unregistered_suites(
                scripts_dir=scripts_dir,
                suites=suites,
            )
        except TypeError as exc:
            check("orphan-check-is-injectable", False, str(exc))
        else:
            check(
                "orphan-check-is-injectable",
                orphans == [decoy.name],
                f"orphans={orphans}",
            )

    with tempfile.TemporaryDirectory(prefix="wiki-eval-layout-") as td:
        root_tools = Path(td) / "_tools"
        evals_dir = root_tools / "evals"
        evals_dir.mkdir(parents=True)
        registered_suite = evals_dir / "wiki_eval_real.py"
        stray_duplicate = root_tools / "wiki_eval_real.py"
        stray_novel = root_tools / "wiki_eval_stray.py"
        for file_path in (registered_suite, stray_duplicate, stray_novel):
            file_path.write_text("raise SystemExit(0)\n", encoding="utf-8")
        layout_suites = {
            "real": [sys.executable, "_tools/evals/wiki_eval_real.py"],
        }
        layout_orphans = wiki_eval.unregistered_suites(
            scripts_dir=root_tools,
            suites=layout_suites,
        )
        check(
            "stray-root-duplicate-and-novel-suites-are-flagged",
            layout_orphans == ["wiki_eval_real.py", "wiki_eval_stray.py"],
            f"layout_orphans={layout_orphans}",
        )

    class _ForcedFailure(EvalTestCase):
        def test_fail(self) -> None:
            self.record("forced-failure", False, "intentional")

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(_ForcedFailure)
    run_result = unittest.TestResult()
    suite.run(run_result)
    check(
        "eval-testcase-false-record-fails-unittest",
        not run_result.wasSuccessful() and len(run_result.failures) == 1,
        f"failures={len(run_result.failures)}",
    )
    return 0


class EvalRunnerTests(EvalTestCase):
    def test_suite(self) -> None:
        main()


if __name__ == "__main__":
    unittest.main(verbosity=2)
