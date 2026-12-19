#!/usr/bin/env python3
"""Run the live wiki evaluation suites in parallel."""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path

SUITES: dict[str, list[str]] = {
    "parse": [sys.executable, "_tools/evals/wiki_eval_parse.py"],
    "lint": [sys.executable, "_tools/evals/wiki_eval_lint.py"],
    "evidence": [sys.executable, "_tools/evals/wiki_eval_evidence.py"],
    "provenance": [sys.executable, "_tools/evals/wiki_eval_provenance.py"],
    "backup": [sys.executable, "_tools/evals/wiki_eval_backup.py"],
    "ops": [sys.executable, "_tools/evals/wiki_eval_ops.py"],
    "lookup": [sys.executable, "_tools/evals/wiki_eval_lookup.py"],
    "documents": [sys.executable, "_tools/evals/wiki_eval_documents.py"],
    "facts": [sys.executable, "_tools/evals/wiki_eval_facts.py"],
    "answers": [sys.executable, "_tools/evals/wiki_eval_answers.py"],
    "answer_live": [sys.executable, "_tools/evals/wiki_eval_answers.py", "--live"],
    "document_live": [sys.executable, "_tools/evals/wiki_eval_document_live.py"],
    "tier1": [sys.executable, "_tools/lint.py", "--tier1"],
    "citations": [sys.executable, "_tools/wiki_evidence.py", "check"],
    "recovery": [sys.executable, "_tools/backup.py", "check"],
    "benchmark": [sys.executable, "_tools/evals/wiki_eval_lookup.py", "--live-bench", "--strict"],
}

FULL_PROFILE = "full"
PORTABLE_PROFILE = "portable"
FULL_ONLY = frozenset({"tier1", "citations", "recovery", "benchmark", "document_live", "answer_live"})


def suite_commands_for_profile(profile: str) -> dict[str, list[str]]:
    if profile not in {FULL_PROFILE, PORTABLE_PROFILE}:
        raise ValueError(f"unknown eval profile: {profile}")
    return {name: cmd for name, cmd in SUITES.items() if not (profile == PORTABLE_PROFILE and name in FULL_ONLY)}


def unregistered_suites(tools_dir: Path | None = None) -> list[str]:
    root_dir = Path(__file__).resolve().parent if tools_dir is None else tools_dir
    repo_root = root_dir.parent
    registered = {
        (repo_root / cmd[1]).resolve()
        for cmd in SUITES.values()
        if len(cmd) >= 2 and Path(cmd[1]).name.startswith("wiki_eval_")
    }
    evals_dir = root_dir / "evals"
    if not evals_dir.is_dir():
        return []
    return sorted(
        p.relative_to(root_dir).as_posix()
        for p in evals_dir.glob("wiki_eval_*.py")
        if p.resolve() not in registered
    )


def _execute(command: list[str]) -> tuple[int, str]:
    tools_dir = str(Path(__file__).resolve().parent)
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{tools_dir}{os.pathsep}{existing}" if existing else tools_dir
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, env=env)
    return proc.returncode, proc.stdout


def main(argv: list[str] | None = None) -> int:
    print(f"Python runtime: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}", flush=True)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--profile", choices=(FULL_PROFILE, PORTABLE_PROFILE), default=FULL_PROFILE)
    ap.add_argument("--suite", action="append", choices=sorted(SUITES))
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    args = ap.parse_args(argv)

    cmds = suite_commands_for_profile(args.profile)
    names = args.suite or list(cmds)
    if bad := sorted(n for n in names if n not in cmds):
        print(f"Wiki eval profile {args.profile} does not allow suite(s): {', '.join(bad)}")
        return 2

    failures: list[str] = []
    if orphans := unregistered_suites():
        failures.append("unregistered suite file(s): " + ", ".join(orphans))

    workers = max(1, args.jobs)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {n: pool.submit(_execute, cmds[n]) for n in names}
        results = {n: fut.result() for n, fut in futs.items()}

    for name in names:
        code, out = results[name]
        print(f"== {name} ==")
        if out:
            print(out, end="" if out.endswith("\n") else "\n")
        print(flush=True)
        if code != 0:
            failures.append(f"{name} exited {code}")

    if failures:
        print("Wiki eval failed:")
        for f in failures:
            print(f"- {f}")
        return 1
    print("Wiki eval passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
