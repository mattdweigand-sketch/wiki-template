#!/usr/bin/env python3
"""Hermetic self-tests for the live eval registry and result accounting."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import subprocess
import sys
import tempfile
from pathlib import Path

import wiki_eval
from eval_lib import Results


def main() -> int:
    results = Results()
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

    result_failure = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from eval_lib import Results; "
                "r = Results(); r.record('forced-failure', False); "
                "raise SystemExit(r.finish())"
            ),
        ],
        cwd=Path(__file__).resolve().parent,
        capture_output=True,
        text=True,
    )
    check(
        "results-false-record-exits-one",
        result_failure.returncode == 1,
        f"exit={result_failure.returncode}; stderr={result_failure.stderr!r}",
    )
    check(
        "results-false-record-reports-exact-summary",
        "Summary: 0 passed, 1 failed" in result_failure.stdout,
        result_failure.stdout.strip(),
    )
    return results.finish()


if __name__ == "__main__":
    sys.exit(main())
