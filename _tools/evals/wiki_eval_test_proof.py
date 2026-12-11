#!/usr/bin/env python3
"""Regression eval for full-check test proof and the pre-push publishing gate.

Proves that proof is recorded only for an unfiltered full run on a clean,
unchanged tree with passing post-run checks; that the checker accepts current
proof and rejects missing, corrupt, failed, partial, and stale proof (new
commit, tampered tree or manifest binding, other Python, missing suites); and
that the pre-push gate checks every non-deleting ref update. Fixtures are
throwaway git repositories, so the suite runs in both profiles.
"""

from __future__ import annotations

import json
import os
import pty
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from eval_lib import EvalTestCase, active_results

import test_proof as tp
from wiki_eval import FULL_PROFILE, PORTABLE_PROFILE, should_record_proof

REPO_ROOT = Path(__file__).resolve().parents[2]

results = active_results
SUITES = ["alpha", "beta"]
PY = tp.python_version()


def passing(_repo: Path) -> dict[str, str]:
    return {"raw_provenance_live": "passed"}


def failing(_repo: Path) -> dict[str, str]:
    return {"raw_provenance_live": "failed"}


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


def fixture(td: str) -> Path:
    repo = Path(td) / "repo"
    (repo / "wiki/_state").mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "maintenance.auto", "false")
    git(repo, "config", "gc.auto", "0")
    (repo / tp.MANIFEST).write_text('{"artifacts":[]}\n')
    (repo / "page.md").write_text("one\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--no-gpg-sign", "-m", "base")
    return repo


def commit_change(repo: Path, rel: str, text: str) -> str:
    (repo / rel).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--no-gpg-sign", "-m", "change")
    return git(repo, "rev-parse", "HEAD")


def rec(repo: Path, proof: Path, checks=passing) -> dict:
    return tp.record(repo, before=tp.tree_state(repo), suites=SUITES, proof_path=proof, checks=checks)


def check(repo: Path, commit: str, proof: Path, **kw) -> list[str]:
    return tp.problems(repo, commit, proof_path=proof, required_suites=SUITES, **kw)


def expect_rejected(name: str, found: list[str], marker: str) -> None:
    results.record(name, bool(found) and any(marker in item for item in found), "; ".join(found) or "accepted")


def tamper(proof: Path, commit: str, **fields) -> None:
    data = json.loads(proof.read_text())
    data["records"][commit].update(fields)
    proof.write_text(json.dumps(data))


class TestProofTests(EvalTestCase):
    def test_suite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-proof-eval-") as td:
            repo = fixture(td)
            proof = Path(td) / "proof.json"
            head = git(repo, "rev-parse", "HEAD")

            expect_rejected("missing-proof-is-rejected", check(repo, head, proof), "no full-check proof")

            entry = rec(repo, proof)
            results.record("current-proof-is-accepted", check(repo, head, proof) == [], str(check(repo, head, proof)))
            results.record(
                "proof-binds-commit-tree-manifest-python-suites",
                entry["commit"] == head
                and entry["tree"] == git(repo, "rev-parse", "HEAD^{tree}")
                and entry["manifest_sha256"] == tp.manifest_sha256_at(repo, head)
                and entry["python"] == PY and entry["suites"] == SUITES
                and entry["profile"] == "full" and entry["result"] == "passed",
                json.dumps(entry, sort_keys=True),
            )
            results.record("proof-lives-outside-the-tree",
                           git(repo, "status", "--porcelain") == "", git(repo, "status", "--porcelain"))

            expect_rejected("other-python-is-stale", check(repo, head, proof, python="3.13.0-other"), "tested on Python")
            expect_rejected("missing-suite-is-stale",
                            tp.problems(repo, head, proof_path=proof, required_suites=SUITES + ["gamma"]),
                            "suites not in the tested run: gamma")

            newer = commit_change(repo, "page.md", "two\n")
            expect_rejected("new-commit-after-run-is-rejected", check(repo, newer, proof), "no full-check proof")
            results.record("older-tested-commit-stays-accepted", check(repo, head, proof) == [])

            manifest_commit = commit_change(repo, tp.MANIFEST, '{"artifacts":[1]}\n')
            expect_rejected("manifest-change-after-run-is-rejected", check(repo, manifest_commit, proof),
                            "no full-check proof")

            rec(repo, proof)
            current = git(repo, "rev-parse", "HEAD")
            tamper(proof, current, manifest_sha256="0" * 64)
            expect_rejected("manifest-binding-mismatch-is-stale", check(repo, current, proof), "source manifest differs")
            rec(repo, proof)
            tamper(proof, current, tree="0" * 40)
            expect_rejected("tree-binding-mismatch-is-stale", check(repo, current, proof), "tree differs")
            rec(repo, proof)
            tamper(proof, current, result="failed")
            expect_rejected("failed-run-proof-is-rejected", check(repo, current, proof), "not a passing full-profile run")
            rec(repo, proof)
            tamper(proof, current, profile="portable")
            expect_rejected("portable-run-proof-is-rejected", check(repo, current, proof), "not a passing full-profile run")
            rec(repo, proof)
            tamper(proof, current, checks={"raw_provenance_live": "failed"})
            expect_rejected("failed-post-run-check-proof-is-rejected", check(repo, current, proof), "post-run checks")

            rec(repo, proof)
            (repo / "page.md").write_text("dirty\n")
            try:
                rec(repo, proof)
                results.record("dirty-tree-records-nothing", False, "recorded on a dirty tree")
            except tp.ProofError as exc:
                results.record("dirty-tree-records-nothing", "uncommitted" in str(exc), str(exc))
            (repo / "untracked.md").write_text("new\n")
            git(repo, "checkout", "-q", "--", "page.md")
            try:
                rec(repo, proof)
                results.record("untracked-file-records-nothing", False, "recorded with an untracked file")
            except tp.ProofError as exc:
                results.record("untracked-file-records-nothing", "uncommitted" in str(exc), str(exc))
            (repo / "untracked.md").unlink()

            before = tp.tree_state(repo)
            moved = commit_change(repo, "page.md", "three\n")
            try:
                tp.record(repo, before=before, suites=SUITES, proof_path=proof, checks=passing)
                results.record("head-change-during-run-records-nothing", False, "recorded across a HEAD change")
            except tp.ProofError as exc:
                results.record("head-change-during-run-records-nothing", "HEAD changed" in str(exc), str(exc))
            expect_rejected("head-change-leaves-new-commit-unproven", check(repo, moved, proof), "no full-check proof")

            try:
                rec(repo, proof, checks=failing)
                results.record("failed-post-run-check-records-nothing", False, "recorded despite failed check")
            except tp.ProofError as exc:
                results.record("failed-post-run-check-records-nothing", "raw_provenance_live" in str(exc), str(exc))

            corrupt = Path(td) / "corrupt.json"
            corrupt.write_text("{not json")
            expect_rejected("corrupt-proof-file-is-rejected", check(repo, moved, corrupt), "no full-check proof")

            rec(repo, proof)
            lines = [f"refs/heads/b {moved} refs/heads/b {tp.ZERO_SHA}"]
            results.record("pre-push-accepts-current-proof",
                           tp.pre_push_problems(repo, lines, proof_path=proof, required_suites=SUITES) == [])
            later = commit_change(repo, "page.md", "four\n")
            mixed = lines + [f"refs/heads/main {later} refs/heads/main {moved}"]
            expect_rejected("pre-push-rejects-any-unproven-ref",
                            tp.pre_push_problems(repo, mixed, proof_path=proof, required_suites=SUITES),
                            "no full-check proof")
            deletion = [f"(delete) {tp.ZERO_SHA} refs/heads/old {moved}"]
            results.record("pre-push-allows-branch-deletion",
                           tp.pre_push_problems(repo, deletion, proof_path=proof, required_suites=SUITES) == [])
            expect_rejected("unknown-commit-is-rejected", check(repo, "f" * 40, proof), "not a commit")

            cli = subprocess.run(
                [sys.executable, str(REPO_ROOT / "_tools" / "test_proof.py"), "pre-push"],
                cwd=repo, input=f"refs/heads/main {later} refs/heads/main {moved}\n",
                capture_output=True, text=True, check=False,
            )
            results.record("pre-push-cli-exits-nonzero-without-proof",
                           cli.returncode == 1 and "no full-check proof" in cli.stderr, cli.stderr)

            expected_tty_msg = (
                "pre-push expects git hook ref lines on stdin; run "
                "'_tools/wiki-run python3 _tools/test_proof.py check HEAD' interactively"
            )
            master_fd, slave_fd = pty.openpty()
            try:
                try:
                    tty_cli = subprocess.run(
                        [sys.executable, str(REPO_ROOT / "_tools" / "test_proof.py"), "pre-push"],
                        cwd=repo,
                        stdin=slave_fd,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    tty_ok = tty_cli.returncode == 1 and expected_tty_msg in tty_cli.stderr
                    tty_detail = f"rc={tty_cli.returncode} stderr={tty_cli.stderr.strip()!r}"
                except subprocess.TimeoutExpired:
                    tty_ok = False
                    tty_detail = "timed out waiting on PTY stdin"
            finally:
                os.close(slave_fd)
                os.close(master_fd)
            results.record("pre-push-cli-fails-fast-on-tty-stdin", tty_ok, tty_detail)

            # Intermediate commit that tracked a raw/ artifact (then deleted it) is caught by pre-push!
            (repo / "raw/notes").mkdir(parents=True, exist_ok=True)
            (repo / "raw/README.md").write_text("allowed template\n")
            (repo / "raw/notes/secret.txt").write_text("leaked\n")
            git(repo, "add", "-f", "raw/README.md", "raw/notes/secret.txt")
            git(repo, "commit", "-q", "--no-gpg-sign", "-m", "accidental raw commit")
            git(repo, "rm", "-q", "raw/notes/secret.txt")
            cleaned = git(repo, "commit", "-q", "--no-gpg-sign", "-m", "remove leaked raw")
            cleaned_sha = git(repo, "rev-parse", "HEAD")
            rec(repo, proof)
            leak_problems = tp.pre_push_problems(
                repo,
                [f"refs/heads/main {cleaned_sha} refs/heads/main {later}"],
                proof_path=proof,
                required_suites=SUITES,
            )
            expect_rejected("pre-push-rejects-intermediate-tracked-raw-commit", leak_problems, "forbidden raw path: raw/notes/secret.txt")
            # Same-tip pre-push range is a clean no-op when proof is valid.
            results.record(
                "pre-push-same-sha-range-skips-ancestor-raw-scan",
                tp.pre_push_problems(
                    repo,
                    [f"refs/heads/main {cleaned_sha} refs/heads/main {cleaned_sha}"],
                    proof_path=proof,
                    required_suites=SUITES,
                ) == [],
            )

        results.record("only-unfiltered-full-runs-record",
                       should_record_proof(FULL_PROFILE, None)
                       and not should_record_proof(FULL_PROFILE, ["tier1"])
                       and not should_record_proof(PORTABLE_PROFILE, None))

        hook = REPO_ROOT / "_tools" / "hooks" / "pre-push"
        hook_text = hook.read_text()
        results.record(
            "pre-push-hook-runs-checker-through-launcher",
            os.access(hook, os.X_OK)
            and "_tools/wiki-run python3 _tools/test_proof.py pre-push" in hook_text
            and "_tools/wiki-run python3 _tools/wiki_provenance.py live" in hook_text,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
