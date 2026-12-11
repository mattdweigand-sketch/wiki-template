#!/usr/bin/env python3
"""Regression eval for stale_text_sweep.py.

Guards the read-only stale-text sweep helper: zero-hit and multi-hit behavior,
log-proof JSON arrays, no content edits to searched files, and a clean
exit when rg cannot execute.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from eval_lib import EvalTestCase, active_results

from wiki_lint_repository_checks import validate_stale_sweep_proof

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "_tools" / "stale_text_sweep.py"


def run_helper(
    root: Path, *args: str, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )


def proof_line(stdout: str) -> str:
    for line in stdout.splitlines():
        if line.startswith("Stale-text sweep:"):
            return line
    return ""


def proof_array(line: str, field: str) -> list[str] | None:
    match = re.search(rf"{field}=(\[.*?\])(?:;|$)", line)
    if not match:
        return None
    parsed = json.loads(match.group(1))
    return parsed if isinstance(parsed, list) else None


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): path.read_text()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }

results = active_results


class StaleTextSweepTests(EvalTestCase):
    def test_suite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-stale-sweep-eval-") as td:
            root = Path(td)
            wiki = root / "wiki"
            wiki.mkdir()
            (wiki / "alpha.md").write_text("Alpha page has no target phrase.\n")

            before = snapshot(wiki)
            proc = run_helper(root, "--phrase", "missing phrase", "--root", "wiki")
            after = snapshot(wiki)
            proof = proof_line(proc.stdout)
            results.record(
                "zero-hit-case",
                proc.returncode == 0
                and "Command: rg -n -i -- 'missing phrase' wiki" in proc.stdout
                and "Total hits: 0" in proc.stdout
                and "  none" in proc.stdout
                and "hit_count=0" in proof,
                "stdout: " + proc.stdout.replace("\n", " | "),
            )
            results.record(
                "zero-hit-read-only",
                before == after,
                f"before={before!r} after={after!r}",
            )

        with tempfile.TemporaryDirectory(prefix="wiki-stale-sweep-eval-") as td:
            root = Path(td)
            wiki = root / "wiki"
            nested = wiki / "nested"
            nested.mkdir(parents=True)
            (wiki / "alpha.md").write_text(
                "Old claim appears once.\nNo match here.\nold claim appears twice.\n"
            )
            (nested / "beta.md").write_text("OLD CLAIM also appears here.\n")

            before = snapshot(wiki)
            proc = run_helper(
                root,
                "--phrase", "old claim",
                "--root", "wiki",
                "--pages-fixed", "wiki/alpha.md",
                "--historical-no-change-hit", "wiki/nested/beta.md:1",
            )
            after = snapshot(wiki)
            proof = proof_line(proc.stdout)
            commands = proof_array(proof, "commands")
            pages_fixed = proof_array(proof, "pages_fixed")
            historical = proof_array(proof, "historical_no_change_hits")

            results.record(
                "multi-hit-case",
                proc.returncode == 0
                and "Total hits: 3" in proc.stdout
                and "  wiki/alpha.md: 2" in proc.stdout
                and "  wiki/nested/beta.md: 1" in proc.stdout
                and "hit_count=3" in proof,
                "stdout: " + proc.stdout.replace("\n", " | "),
            )
            results.record(
                "proof-arrays-valid-json",
                validate_stale_sweep_proof(proof) is None
                and commands == ["rg -n -i -- 'old claim' wiki"]
                and pages_fixed == ["wiki/alpha.md"]
                and historical == ["wiki/nested/beta.md:1"],
                "proof: " + proof,
            )
            proc_dot = run_helper(root, "--phrase", "old claim", "--root", "./wiki/")
            results.record(
                "canonicalizes-dot-slash-wiki-root",
                proc_dot.returncode == 0
                and validate_stale_sweep_proof(proof_line(proc_dot.stdout)) is None,
                proof_line(proc_dot.stdout),
            )
            results.record(
                "multi-hit-read-only",
                before == after,
                f"before={before!r} after={after!r}",
            )

        with tempfile.TemporaryDirectory(prefix="wiki-stale-sweep-eval-") as td:
            root = Path(td)
            (root / "wiki").mkdir()
            (root / "wiki" / "alpha.md").write_text("Old claim.\n")
            # An rg on PATH that the OS refuses to execute, like a wrong-arch binary.
            bad_bin = root / "bad-bin"
            bad_bin.mkdir()
            (bad_bin / "rg").write_bytes(b"\xcf\xfa\xed\xfe not a runnable binary")
            (bad_bin / "rg").chmod(0o755)
            env = {**os.environ, "PATH": str(bad_bin)}
            proc = run_helper(root, "--phrase", "old claim", "--root", "wiki", env=env)
            results.record(
                "unrunnable-rg-fails-cleanly",
                proc.returncode == 2
                and "Traceback" not in proc.stderr
                and "error: could not run rg" in proc.stderr
                and "Stale-text sweep:" not in proc.stdout,
                f"rc={proc.returncode} stderr={proc.stderr!r}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
