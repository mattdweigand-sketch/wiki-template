#!/usr/bin/env python3
"""Record and check proof that the full local checks passed on a commit."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable

from _durable_files import atomic_replace_bytes

SCHEMA_VERSION = 1
PROOF_NAME = "wiki-test-proof.json"
MANIFEST = "wiki/_state/raw-artifacts.json"
LEGACY_MANIFEST = "scripts/raw-artifacts.json"
MAX_RECORDS = 50
ZERO_SHA = "0" * 40


class ProofError(Exception):
    """Proof could not be recorded."""


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if check and proc.returncode != 0:
        raise ProofError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def default_proof_path(repo: Path) -> Path:
    path = Path(git(repo, "rev-parse", "--git-path", PROOF_NAME))
    return path if path.is_absolute() else repo / path


def python_version() -> str:
    return "{}.{}.{}".format(*sys.version_info[:3])


def manifest_sha256_at(repo: Path, commit: str) -> str | None:
    for rel in (MANIFEST, LEGACY_MANIFEST):
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"{commit}:{rel}"],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            return hashlib.sha256(proc.stdout).hexdigest()
    return None


def tree_state(repo: Path) -> dict[str, object]:
    """Commit, tree, and cleanliness of the working tree right now."""
    commit = git(repo, "rev-parse", "HEAD")
    return {
        "commit": commit,
        "tree": git(repo, "rev-parse", "HEAD^{tree}"),
        "dirty": git(repo, "status", "--porcelain", "--untracked-files=normal") != "",
    }


def load(path: Path) -> dict[str, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, dict):
        return {}
    return {k: v for k, v in records.items() if isinstance(v, dict)}


def default_checks(repo: Path) -> dict[str, str]:
    proc = subprocess.run(
        [sys.executable, "_tools/wiki_provenance.py", "live"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    return {"raw_provenance_live": "passed" if proc.returncode == 0 else "failed"}


def record(
    repo: Path,
    *,
    before: dict[str, object],
    suites: Iterable[str],
    proof_path: Path | None = None,
    checks: Callable[[Path], dict[str, str]] | None = None,
) -> dict[str, object]:
    """Record proof for HEAD after a passing full run that started at ``before``."""
    after = tree_state(repo)
    if before["dirty"] or after["dirty"]:
        raise ProofError("working tree has uncommitted changes; the run does not prove a commit")
    if before["commit"] != after["commit"] or before["tree"] != after["tree"]:
        raise ProofError("HEAD changed during the run")
    results = (checks or default_checks)(repo)
    failed = sorted(name for name, value in results.items() if value != "passed")
    if failed:
        raise ProofError("post-run checks failed: " + ", ".join(failed))
    commit = str(after["commit"])
    entry = {
        "schema_version": SCHEMA_VERSION,
        "commit": commit,
        "tree": after["tree"],
        "manifest_sha256": manifest_sha256_at(repo, commit),
        "python": python_version(),
        "profile": "full",
        "result": "passed",
        "suites": sorted(suites),
        "checks": results,
        "recorded_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    path = proof_path or default_proof_path(repo)
    records = load(path)
    records.pop(commit, None)
    records[commit] = entry
    while len(records) > MAX_RECORDS:
        records.pop(next(iter(records)))
    payload = (json.dumps({"records": records}, indent=1, sort_keys=True) + "\n").encode("utf-8")
    atomic_replace_bytes(path, payload, mode=0o600)
    return entry


def problems(
    repo: Path,
    commit: str,
    *,
    proof_path: Path | None = None,
    required_suites: Iterable[str] | None = None,
    python: str | None = None,
) -> list[str]:
    """Why ``commit`` lacks current proof; empty means the proof is current."""
    full = git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False)
    if not full:
        return [f"{commit}: not a commit in this clone"]
    entry = load(proof_path or default_proof_path(repo)).get(full)
    if entry is None:
        return [f"{full[:12]}: no full-check proof recorded for this commit"]
    found: list[str] = []
    if entry.get("schema_version") != SCHEMA_VERSION:
        found.append("unsupported proof schema")
    if entry.get("commit") != full:
        found.append("proof is keyed to a different commit")
    if entry.get("profile") != "full" or entry.get("result") != "passed":
        found.append("proof is not a passing full-profile run")
    if entry.get("tree") != git(repo, "rev-parse", f"{full}^{{tree}}"):
        found.append("tree differs from the tested tree")
    if entry.get("manifest_sha256") != manifest_sha256_at(repo, full):
        found.append("source manifest differs from the tested manifest")
    if entry.get("python") != (python or python_version()):
        found.append(f"tested on Python {entry.get('python')}, now {python or python_version()}")
    checks = entry.get("checks")
    if not isinstance(checks, dict) or set(checks.values()) != {"passed"}:
        found.append("post-run checks did not all pass")
    if required_suites is not None:
        missing = sorted(set(required_suites) - set(entry.get("suites") or []))
        if missing:
            found.append("suites not in the tested run: " + ", ".join(missing))
    return [f"{full[:12]}: stale proof: {item}" for item in found]


TRACKED_RAW_EXCEPTIONS = frozenset({"raw/.gitkeep", "raw/README.md"})


def _tracked_raw_in_range(repo: Path, local_sha: str, remote_sha: str) -> list[str]:
    base_cmd = ["git", "log", "-m", "--diff-filter=d", "--pretty=format:", "-z", "--name-only"]
    if remote_sha and remote_sha != ZERO_SHA:
        if remote_sha == local_sha:
            return []
        cmd = [*base_cmd, f"{remote_sha}..{local_sha}", "--", ":(icase)raw"]
    else:
        remotes = git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes", check=False)
        if remotes.strip():
            cmd = [*base_cmd, local_sha, "--not", "--remotes", "--", ":(icase)raw"]
        else:
            cmd = [*base_cmd, local_sha, "--", ":(icase)raw"]
    proc = subprocess.run(cmd, cwd=repo, capture_output=True, check=False)
    if proc.returncode != 0:
        return [f"{local_sha[:12]}: cannot inspect commit range for tracked raw paths"]
    bad: set[str] = set()
    for raw_entry in proc.stdout.split(b"\0"):
        if not raw_entry:
            continue
        path = raw_entry.decode("utf-8", errors="replace").lstrip("\r\n")
        if (
            path.casefold().startswith("raw/")
            and path not in TRACKED_RAW_EXCEPTIONS
            and not path.endswith("/.gitkeep")
        ):
            bad.add(path)
    return [f"{local_sha[:12]}: commit history tracks forbidden raw path: {p}" for p in sorted(bad)]


def pre_push_problems(repo: Path, lines: Iterable[str], **kwargs) -> list[str]:
    """Check every non-deleting ref update git hands the pre-push hook."""
    found: list[str] = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, _remote_ref, remote_sha = parts
        if local_sha == ZERO_SHA or local_ref == "(delete)":
            continue
        found.extend(problems(repo, local_sha, **kwargs))
        found.extend(_tracked_raw_in_range(repo, local_sha, remote_sha))
    return found


def full_suites() -> list[str]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wiki_eval import FULL_PROFILE, suite_commands_for_profile

    return sorted(suite_commands_for_profile(FULL_PROFILE))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("status")
    s.add_argument("commit", nargs="?", default="HEAD")
    c = sub.add_parser("check")
    c.add_argument("commits", nargs="+")
    sub.add_parser("pre-push")
    args = p.parse_args(argv)
    try:
        repo = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        suites = full_suites()
        if args.command == "status":
            full = git(repo, "rev-parse", "--verify", f"{args.commit}^{{commit}}")
            entry = load(default_proof_path(repo)).get(full)
            print(json.dumps(entry, indent=1, sort_keys=True) if entry else f"no proof for {full}")
            found = problems(repo, full, required_suites=suites)
        elif args.command == "check":
            found = [item for commit in args.commits for item in problems(repo, commit, required_suites=suites)]
        else:
            if sys.stdin.isatty():
                raise ProofError(
                    "pre-push expects git hook ref lines on stdin; run "
                    "'_tools/wiki-run python3 _tools/test_proof.py check HEAD' interactively"
                )
            found = pre_push_problems(repo, sys.stdin.read().splitlines(), required_suites=suites)
    except ProofError as exc:
        print(f"test proof: {exc}", file=sys.stderr)
        return 1
    for item in found:
        print(f"test proof: {item}", file=sys.stderr)
    if found:
        print(
            "Run '_tools/wiki-run python3 _tools/wiki_eval.py' on a clean tree at the exact "
            "commit, then push again. Never bypass with --no-verify.",
            file=sys.stderr,
        )
        return 1
    if args.command != "status":
        print("test proof: current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
