#!/usr/bin/env python3
"""Run the live wiki evaluation suites in parallel."""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path

import test_proof

SUITES: dict[str, list[str]] = {
    "lint": [sys.executable, "_tools/evals/wiki_eval_lint.py"],
    "parse": [sys.executable, "_tools/evals/wiki_eval_parse.py"],
    "evidence": [sys.executable, "_tools/evals/wiki_eval_evidence.py"],
    "provenance": [sys.executable, "_tools/evals/wiki_eval_provenance.py"],
    "export": [sys.executable, "_tools/evals/wiki_eval_export.py"],
    "capture": [sys.executable, "_tools/evals/wiki_eval_capture.py"],
    "capture-runs": [sys.executable, "_tools/capture_ledger.py"],
    "rebuild": [sys.executable, "_tools/evals/wiki_eval_rebuild.py"],
    "rotate-log": [sys.executable, "_tools/evals/wiki_eval_rotate_log.py"],
    "durable-files": [sys.executable, "_tools/evals/wiki_eval_durable_files.py"],
    "governance": [sys.executable, "_tools/evals/wiki_eval_governance.py"],
    "ops": [sys.executable, "_tools/evals/wiki_eval_ops.py"],
    "tier1": [sys.executable, "_tools/lint.py", "--tier1"],
}

FULL_PROFILE = "full"
PORTABLE_PROFILE = "portable"
FULL_ONLY = frozenset({"tier1"})
PORTABLE_OVERRIDES: dict[str, list[str]] = {
    "export": [sys.executable, "_tools/evals/wiki_eval_export.py", "--profile", "portable"],
}


def suite_commands_for_profile(profile: str) -> dict[str, list[str]]:
    if profile not in {FULL_PROFILE, PORTABLE_PROFILE}:
        raise ValueError(f"unknown eval profile: {profile}")
    out: dict[str, list[str]] = {}
    for name, cmd in SUITES.items():
        if profile == PORTABLE_PROFILE and name in FULL_ONLY:
            continue
        out[name] = PORTABLE_OVERRIDES[name] if (profile == PORTABLE_PROFILE and name in PORTABLE_OVERRIDES) else cmd
    return out


def unregistered_suites(*, scripts_dir: Path | None = None, suites: dict[str, list[str]] | None = None) -> list[str]:
    active = SUITES if suites is None else suites
    root_dir = Path(__file__).resolve().parent if scripts_dir is None else scripts_dir
    repo_root = root_dir.parent
    registered = {
        (Path(cmd[1]).resolve() if Path(cmd[1]).is_absolute() else (repo_root / cmd[1]).resolve())
        for cmd in active.values()
        if len(cmd) >= 2 and Path(cmd[1]).name.startswith("wiki_eval_") and Path(cmd[1]).name.endswith(".py")
    }
    orphans = {
        p.relative_to(root_dir).as_posix()
        for d in (root_dir / "evals", root_dir)
        if d.is_dir()
        for p in d.glob("wiki_eval_*.py")
        if p.resolve() not in registered
    }
    return sorted(orphans)


def _execute(command: list[str]) -> tuple[int, str]:
    tools_dir = str(Path(__file__).resolve().parent)
    evals_dir = str(Path(__file__).resolve().parent / "evals")
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(part for part in (tools_dir, evals_dir, existing) if part)
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, env=env)
    return proc.returncode, proc.stdout


def main(argv: list[str] | None = None) -> int:
    print(f"Python runtime: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}", flush=True)
    ap = argparse.ArgumentParser(description="Run live wiki tooling evals.")
    ap.add_argument("--profile", choices=(FULL_PROFILE, PORTABLE_PROFILE), default=FULL_PROFILE)
    ap.add_argument("--suite", action="append", choices=sorted(SUITES))
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    args = ap.parse_args(argv)

    cmds = suite_commands_for_profile(args.profile)
    names = args.suite or list(cmds)
    if bad := sorted(n for n in names if n not in cmds):
        print(f"Wiki eval profile {args.profile} does not allow suite(s): {', '.join(bad)}")
        return 2

    repo = Path(__file__).resolve().parents[1]
    recording = args.profile == FULL_PROFILE and not args.suite
    before = None
    if recording:
        try:
            before = test_proof.tree_state(repo)
        except test_proof.ProofError as exc:
            recording = False
            print(f"Test proof will not be recorded: {exc}", flush=True)

    failures: list[str] = []
    if orphans := unregistered_suites():
        failures.append("unregistered suite file(s) not in SUITES: " + ", ".join(orphans))

    workers = max(1, args.jobs)
    if workers == 1 or len(names) <= 1:
        results = {n: _execute(cmds[n]) for n in names}
    else:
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
    if recording and before is not None:
        try:
            entry = test_proof.record(repo, before=before, suites=names)
        except (test_proof.ProofError, OSError) as exc:
            print(f"Test proof not recorded: {exc}")
        else:
            print(f"Test proof recorded for {entry['commit']} on Python {entry['python']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
