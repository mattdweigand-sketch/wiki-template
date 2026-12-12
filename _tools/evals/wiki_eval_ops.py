#!/usr/bin/env python3
"""Consolidated eval suite for test_proof.py, wiki_eval.py, wiki-run, stale_text_sweep.py, and review_due.py."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from eval_lib import REPO_ROOT, SCRIPTS_DIR, init_git_repo, run_unittest
import review_due as rd
import stale_text_sweep as sts
import test_proof as tp
import wiki_eval as we


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class OpsAndToolingEvalTests(unittest.TestCase):
    def test_test_proof_record_staleness_missing_check_tty_and_pre_push(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-tp-") as tmp:
            root = (Path(tmp) / "repo").resolve()
            _write(root / ".gitignore", "raw/*\n!raw/.gitkeep\n")
            _write(root / "raw/.gitkeep", "")
            _write(root / "_meta/raw-buckets.json", '{"description":"b","buckets":{}}\n')
            _write(root / "wiki/_state/raw-artifacts.json", '{"artifacts":[],"schema_version":1}\n')
            sha = init_git_repo(root, "seed proof")
            assert sha is not None
            proof_path = root / ".git/wiki-test-proof.json"

            # Missing proof is reported.
            self.assertTrue(tp.problems(root, sha, proof_path=proof_path))

            # Record on clean tree passes.
            before = tp.tree_state(root)
            tp.record(root, before=before, suites=["a", "b"], proof_path=proof_path)
            self.assertEqual(tp.problems(root, sha, proof_path=proof_path, required_suites=["a", "b"]), [])

            # Missing required suite or different Python makes proof stale.
            self.assertTrue(tp.problems(root, sha, proof_path=proof_path, required_suites=["a", "b", "c"]))
            self.assertTrue(tp.problems(root, sha, proof_path=proof_path, python="3.12.0"))

            # Regression: missing required `raw_provenance_live` check in proof fails validation.
            data = json.loads(proof_path.read_text(encoding="utf-8"))
            data["records"][sha]["checks"] = {}
            proof_path.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(tp.problems(root, sha, proof_path=proof_path))

            # Dirty tree refuses to record proof.
            _write(root / "dirty.txt", "x")
            with self.assertRaises(tp.ProofError):
                tp.record(root, before=tp.tree_state(root), suites=["a"], proof_path=proof_path)
            (root / "dirty.txt").unlink()

            # Pre-push ignores ref deletion (all-zero SHA) and checks real pushes.
            zero = "0" * 40
            self.assertEqual(tp.pre_push_problems(root, [f"(delete) {zero} refs/heads/old {sha}"], proof_path=proof_path), [])
            self.assertTrue(tp.pre_push_problems(root, [f"refs/heads/main {sha} refs/heads/main {zero}"], proof_path=proof_path))

            # Regression (PR #5): pre-push fails fast on an interactive TTY instead of hanging on stdin.
            fake_tty = io.StringIO()
            fake_tty.isatty = lambda: True  # type: ignore[method-assign]
            err_buf = io.StringIO()
            with mock.patch.object(sys, "stdin", fake_tty), mock.patch.object(sys, "stderr", err_buf):
                rc = tp.main(["pre-push"])
            self.assertEqual(rc, 1)
            self.assertIn("stdin", err_buf.getvalue())

    def test_wiki_eval_registration_and_ci_wiring(self) -> None:
        self.assertEqual(we.unregistered_suites(), [])
        self.assertIn("tier1", we.suite_commands_for_profile(we.FULL_PROFILE))
        self.assertNotIn("tier1", we.suite_commands_for_profile(we.PORTABLE_PROFILE))
        ci_text = (REPO_ROOT / ".github/workflows/wiki-ci.yml").read_text(encoding="utf-8")
        self.assertIn("_tools/wiki_eval.py --profile portable", ci_text)
        # Verify hooks are present and executable.
        for hook in ("pre-commit", "pre-push"):
            p = REPO_ROOT / "_tools/hooks" / hook
            self.assertTrue(p.is_file() and os.access(p, os.X_OK), f"missing executable hook {hook}")

    def test_wiki_run_python313_enforcement(self) -> None:
        proc = subprocess.run(
            [str(SCRIPTS_DIR / "wiki-run"), "python3", "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "3.13")

        # Regression (S7): fake non-3.13 python3 earlier in PATH must not shadow child python3 resolution.
        with tempfile.TemporaryDirectory(prefix="wiki-run-path-") as tmp:
            fakebin = Path(tmp) / "fakebin"
            fakebin.mkdir()
            fake_py = fakebin / "python3"
            fake_py.write_text("#!/bin/sh\necho WRONG_PY\nexit 0\n", encoding="utf-8")
            fake_py.chmod(0o755)
            env = os.environ.copy()
            env["PATH"] = f"{fakebin}:{env.get('PATH', '')}"
            p2 = subprocess.run(
                [str(SCRIPTS_DIR / "wiki-run"), "sh", "-c", "python3 -c 'import sys; print(sys.version_info[:2])'"],
                capture_output=True, text=True, check=False, env=env,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertEqual(p2.stdout.strip(), "(3, 13)")

    def test_stale_text_sweep_literal_regex_metacharacters(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-sts-") as tmp:
            root = Path(tmp).resolve()
            _write(root / "a.md", "Exact phrase: foo.bar[0] + baz\nNot this: fooXbar0\n")
            # Regression: fixed-string `-F` must NOT treat `.` or `[0]` as regex wildcards!
            cmd, hits, _, code = sts.run_search("foo.bar[0]", root, shown_root=".")
            self.assertEqual(code, 0)
            self.assertIn("-F", cmd)
            self.assertEqual(hits, 1)

    def test_review_due_dates_crlf_and_live_corpus(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-rd-") as tmp:
            root = Path(tmp).resolve()
            _write(root / "wiki/concepts/due.md", "---\r\ntitle: Due\r\nreview_by: 2026-06-01\r\n---\r\nBody\r\n")
            _write(root / "wiki/concepts/later.md", "---\ntitle: Later\nreview_by: 2026-07-01\n---\nBody\n")
            _write(root / "wiki/concepts/bad.md", "---\ntitle: Bad\nreview_by: 2026-02-30\n---\nBody\n")
            due, invalid = rd.collect_due_reviews(root / "wiki", today=date(2026, 6, 15))
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0][1], "concepts/due.md")
            self.assertEqual(len(invalid), 1)
            self.assertIn("concepts/bad.md", invalid[0])
        _, live_invalid = rd.collect_due_reviews(REPO_ROOT / "wiki", today=date.today())
        self.assertEqual(live_invalid, [])


if __name__ == "__main__":
    raise SystemExit(run_unittest())
