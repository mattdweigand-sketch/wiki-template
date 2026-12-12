#!/usr/bin/env python3
"""Shared stdlib unittest runner and fast git fixture helpers for wiki evals."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def git_env() -> dict[str, str]:
    """Environment with committer/author set so throwaway repos need zero `git config` forks."""
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "Wiki Eval",
        "GIT_AUTHOR_EMAIL": "eval@example.com",
        "GIT_COMMITTER_NAME": "Wiki Eval",
        "GIT_COMMITTER_EMAIL": "eval@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    })
    return env


def git_run(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=False, env=git_env(),
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr or proc.stdout}")
    return proc


def init_git_repo(repo: Path, commit_msg: str | None = "seed") -> str | None:
    git_run(repo, "init", "-q", "-b", "main")
    if commit_msg is None:
        return None
    git_run(repo, "add", "-A")
    git_run(repo, "commit", "-q", "-m", commit_msg)
    return git_run(repo, "rev-parse", "HEAD").stdout.strip()


def run_unittest(module_name: str = "__main__") -> int:
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[module_name])
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1
