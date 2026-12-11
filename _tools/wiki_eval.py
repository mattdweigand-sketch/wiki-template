#!/usr/bin/env python3
"""Run the live wiki evaluation suites (parallelized across independent suites).

Entrypoint for the deterministic checks that guard live tooling. The SUITES
registry below is the single enumeration of what runs; each suite's own
docstring describes what it guards.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path

import test_proof


SUITES = {
    "eval-runner": [sys.executable, "_tools/evals/wiki_eval_runner.py"],
    "launcher": [sys.executable, "_tools/evals/wiki_eval_launcher.py"],
    "parse-primitives": [sys.executable, "_tools/evals/wiki_eval_parse_primitives.py"],
    "repo-paths": [sys.executable, "_tools/evals/wiki_eval_repo_paths.py"],
    "parse-callers": [sys.executable, "_tools/evals/wiki_eval_parse_callers.py"],
    "provenance": [sys.executable, "_tools/evals/wiki_eval_provenance.py"],
    "rebuild": [sys.executable, "_tools/evals/wiki_eval_rebuild.py"],
    "rebuild-index": [sys.executable, "_tools/evals/wiki_eval_rebuild_index.py"],
    "lint-pages": [sys.executable, "_tools/evals/wiki_eval_lint_pages.py"],
    "lint-repository": [sys.executable, "_tools/evals/wiki_eval_lint_repository.py"],
    "lint-signals": [sys.executable, "_tools/evals/wiki_eval_lint_signals.py"],
    "entity-catalog": [sys.executable, "_tools/evals/wiki_eval_entity_catalog.py"],
    "lookup": [sys.executable, "_tools/evals/wiki_eval_lookup.py"],
    "document-reachability": [
        sys.executable,
        "_tools/evals/wiki_eval_document_reachability.py",
    ],
    "gate": [sys.executable, "_tools/evals/wiki_eval_gate.py"],
    "application": [sys.executable, "_tools/evals/wiki_eval_application.py"],
    "capture-runs": [sys.executable, "_tools/capture_ledger.py"],
    "export": [sys.executable, "_tools/evals/wiki_eval_export.py"],
    "rotate-log": [sys.executable, "_tools/evals/wiki_eval_rotate_log.py"],
    "backup-state": [sys.executable, "_tools/evals/wiki_eval_backup.py"],
    "review-due": [sys.executable, "_tools/evals/wiki_eval_review.py"],
    "stale-text-sweep": [sys.executable, "_tools/evals/wiki_eval_stale_text_sweep.py"],
    "ledger-validators": [sys.executable, "_tools/evals/wiki_eval_ledgers.py"],
    "schema-docs": [sys.executable, "_tools/evals/wiki_eval_schema_docs.py"],
    "schema-vocabularies": [
        sys.executable,
        "_tools/evals/wiki_eval_schema_vocabularies.py",
    ],
    "wrapper-parity": [sys.executable, "_tools/evals/wiki_eval_wrappers.py"],
    "evidence-fidelity": [sys.executable, "_tools/evals/wiki_eval_evidence.py"],
    "durable-files": [sys.executable, "_tools/evals/wiki_eval_durable_files.py"],
    "regressions": [sys.executable, "_tools/evals/wiki_eval_regressions.py"],
    "test-proof": [sys.executable, "_tools/evals/wiki_eval_test_proof.py"],
    "tier1": [sys.executable, "_tools/lint.py", "--tier1"],
}

FULL_PROFILE = "full"
PORTABLE_PROFILE = "portable"
SUITE_PROFILES = {
    "eval-runner": {FULL_PROFILE, PORTABLE_PROFILE},
    "launcher": {FULL_PROFILE, PORTABLE_PROFILE},
    "parse-primitives": {FULL_PROFILE, PORTABLE_PROFILE},
    "repo-paths": {FULL_PROFILE, PORTABLE_PROFILE},
    "parse-callers": {FULL_PROFILE, PORTABLE_PROFILE},
    "provenance": {FULL_PROFILE, PORTABLE_PROFILE},
    "rebuild": {FULL_PROFILE, PORTABLE_PROFILE},
    "rebuild-index": {FULL_PROFILE, PORTABLE_PROFILE},
    "lint-pages": {FULL_PROFILE, PORTABLE_PROFILE},
    "lint-repository": {FULL_PROFILE, PORTABLE_PROFILE},
    "lint-signals": {FULL_PROFILE, PORTABLE_PROFILE},
    "entity-catalog": {FULL_PROFILE, PORTABLE_PROFILE},
    "lookup": {FULL_PROFILE, PORTABLE_PROFILE},
    "document-reachability": {FULL_PROFILE, PORTABLE_PROFILE},
    "gate": {FULL_PROFILE, PORTABLE_PROFILE},
    "application": {FULL_PROFILE, PORTABLE_PROFILE},
    "capture-runs": {FULL_PROFILE, PORTABLE_PROFILE},
    "export": {FULL_PROFILE, PORTABLE_PROFILE},
    "rotate-log": {FULL_PROFILE, PORTABLE_PROFILE},
    "backup-state": {FULL_PROFILE, PORTABLE_PROFILE},
    "review-due": {FULL_PROFILE, PORTABLE_PROFILE},
    "stale-text-sweep": {FULL_PROFILE, PORTABLE_PROFILE},
    "ledger-validators": {FULL_PROFILE, PORTABLE_PROFILE},
    "schema-docs": {FULL_PROFILE, PORTABLE_PROFILE},
    "schema-vocabularies": {FULL_PROFILE, PORTABLE_PROFILE},
    "wrapper-parity": {FULL_PROFILE, PORTABLE_PROFILE},
    "evidence-fidelity": {FULL_PROFILE, PORTABLE_PROFILE},
    "durable-files": {FULL_PROFILE, PORTABLE_PROFILE},
    "regressions": {FULL_PROFILE, PORTABLE_PROFILE},
    "test-proof": {FULL_PROFILE, PORTABLE_PROFILE},
    "tier1": {FULL_PROFILE},
}
PORTABLE_COMMAND_OVERRIDES = {
    "export": [
        sys.executable,
        "_tools/evals/wiki_eval_export.py",
        "--profile",
        "portable",
    ],
}


def suite_profile_errors(
    suites: dict[str, list[str]],
    suite_profiles: dict[str, set[str]],
    portable_overrides: dict[str, list[str]],
) -> list[str]:
    """Return incomplete or invalid eval-profile classification errors."""
    errors: list[str] = []
    missing = sorted(set(suites) - set(suite_profiles))
    unknown = sorted(set(suite_profiles) - set(suites))
    if missing or unknown:
        errors.append(f"suite profile coverage differs; missing={missing}; unknown={unknown}")
    allowed_profiles = {FULL_PROFILE, PORTABLE_PROFILE}
    for name, profiles in suite_profiles.items():
        if not profiles or not profiles <= allowed_profiles or FULL_PROFILE not in profiles:
            errors.append(f"suite {name} has invalid profiles: {sorted(profiles)}")
    for name in portable_overrides:
        if name not in suites or PORTABLE_PROFILE not in suite_profiles.get(name, set()):
            errors.append(f"portable override is not classified portable: {name}")
    return errors


def suite_commands_for_profile(profile: str) -> dict[str, list[str]]:
    """Return the exact named suite commands allowed for one eval profile."""
    if profile not in {FULL_PROFILE, PORTABLE_PROFILE}:
        raise ValueError(f"unknown eval profile: {profile}")
    commands: dict[str, list[str]] = {}
    for name, command in SUITES.items():
        if profile not in SUITE_PROFILES[name]:
            continue
        commands[name] = (
            PORTABLE_COMMAND_OVERRIDES[name]
            if profile == PORTABLE_PROFILE and name in PORTABLE_COMMAND_OVERRIDES
            else command
        )
    return commands


def registered_eval_scripts(suites: dict[str, list[str]]) -> set[str]:
    """Eval script basenames registered as the executable's script argument."""
    registered: set[str] = set()
    for command in suites.values():
        if len(command) < 2:
            continue
        candidate = Path(command[1]).name
        if candidate.startswith("wiki_eval_") and candidate.endswith(".py"):
            registered.add(candidate)
    return registered


def unregistered_suites(
    *,
    scripts_dir: Path | None = None,
    suites: dict[str, list[str]] | None = None,
) -> list[str]:
    """Return ``wiki_eval_*.py`` files absent from command position 1."""
    active_suites = SUITES if suites is None else suites
    if scripts_dir is not None:
        evals_dir = scripts_dir / "evals"
        if not evals_dir.is_dir():
            registered = registered_eval_scripts(active_suites)
            return sorted(
                path.name
                for path in scripts_dir.glob("wiki_eval_*.py")
                if path.name not in registered
            )
        root_dir = scripts_dir
    else:
        root_dir = Path(__file__).resolve().parent
    repo_root = root_dir.parent
    registered_paths = {
        (
            Path(command[1]).resolve()
            if Path(command[1]).is_absolute()
            else (repo_root / command[1]).resolve()
        )
        for command in active_suites.values()
        if len(command) >= 2
        and Path(command[1]).name.startswith("wiki_eval_")
        and Path(command[1]).name.endswith(".py")
    }
    orphans: set[str] = set()
    for directory in (root_dir / "evals", root_dir):
        for path in directory.glob("wiki_eval_*.py"):
            if path.resolve() not in registered_paths:
                orphans.add(path.relative_to(root_dir).as_posix())
    return sorted(orphans)


def should_record_proof(profile: str, suite_filter: list[str] | None) -> bool:
    """Only an unfiltered full-profile run can prove a commit for publishing."""
    return profile == FULL_PROFILE and not suite_filter


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run live wiki tooling evals.")
    p.add_argument(
        "--profile",
        choices=(FULL_PROFILE, PORTABLE_PROFILE),
        default=FULL_PROFILE,
        help="Use full local checks or the explicit no-private-raw CI profile.",
    )
    p.add_argument(
        "--suite",
        action="append",
        choices=sorted(SUITES),
        help="Suite to run. Repeat for multiple suites. Defaults to all.",
    )
    p.add_argument(
        "--jobs",
        type=int,
        default=min(8, os.cpu_count() or 4),
        help="Max concurrent suite processes (default: min(8, cpu_count)).",
    )
    return p


def _execute_buffered(command: list[str]) -> tuple[int, str]:
    tools_dir = str(Path(__file__).resolve().parent)
    evals_dir = str(Path(__file__).resolve().parent / "evals")
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (tools_dir, evals_dir, existing) if part
    )
    proc = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
        env=env,
    )
    return proc.returncode, proc.stdout


def main() -> int:
    print(
        f"Python runtime: {sys.version_info.major}."
        f"{sys.version_info.minor}.{sys.version_info.micro}",
        flush=True,
    )
    args = parser().parse_args()
    profile_errors = suite_profile_errors(SUITES, SUITE_PROFILES, PORTABLE_COMMAND_OVERRIDES)
    if profile_errors:
        for error in profile_errors:
            print(f"Wiki eval profile error: {error}")
        return 1
    profile_commands = suite_commands_for_profile(args.profile)
    suite_names = args.suite or list(profile_commands)

    unavailable = sorted(name for name in suite_names if name not in profile_commands)
    if unavailable:
        print(
            f"Wiki eval profile {args.profile} does not allow suite(s): "
            + ", ".join(unavailable)
        )
        return 2

    repo = Path(__file__).resolve().parents[1]
    recording = should_record_proof(args.profile, args.suite)
    before = None
    if recording:
        try:
            before = test_proof.tree_state(repo)
        except test_proof.ProofError as exc:
            recording = False
            print(f"Test proof will not be recorded: {exc}", flush=True)

    failures: list[str] = []
    orphans = unregistered_suites()
    if orphans:
        failures.append(
            "unregistered suite file(s) not in SUITES: " + ", ".join(orphans)
        )

    workers = max(1, args.jobs)
    # In full profile, run `tier1` before `export` so provenance stat-cache
    # initialization inside `.git/` cannot race `export_files(REPO_ROOT)`.
    # Running `tier1` first (~1s) lets `export` (~20s) run in parallel with all
    # other suites instead of serializing `export` at the end.
    tier1_first = (
        args.profile == FULL_PROFILE
        and "export" in suite_names
        and "tier1" in suite_names
        and workers > 1
    )
    results_map: dict[str, tuple[int, str]] = {}
    if tier1_first:
        results_map["tier1"] = _execute_buffered(profile_commands["tier1"])
    parallel_names = [n for n in suite_names if n not in results_map]

    if workers == 1 or len(parallel_names) <= 1:
        for name in parallel_names:
            results_map[name] = _execute_buffered(profile_commands[name])
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                name: pool.submit(_execute_buffered, profile_commands[name])
                for name in parallel_names
            }
            for name, fut in futures.items():
                results_map[name] = fut.result()

    for name in suite_names:
        code, out = results_map[name]
        print(f"== {name} ==")
        if out:
            print(out, end="" if out.endswith("\n") else "\n")
        print(flush=True)
        if code != 0:
            failures.append(f"{name} exited {code}")

    if failures:
        print("Wiki eval failed:")
        for failure in failures:
            print(f"- {failure}")
        return 1

    print("Wiki eval passed")
    if recording:
        try:
            entry = test_proof.record(repo, before=before, suites=suite_names)
        except (test_proof.ProofError, OSError) as exc:
            print(f"Test proof not recorded: {exc}")
        else:
            print(f"Test proof recorded for {entry['commit']} on Python {entry['python']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
