#!/usr/bin/env python3
"""Validate raw/ source provenance: never tracked in Git, byte-exact against manifest, immutable vs baseline."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from _fs import SHA256_RE, RepoPathError, is_strict_int, sha256_bytes, sha256_file, validate_repo_path
from _wiki_parse import RAW_REPO_TOKEN_RE, ParsedPage

MANIFEST_PATH = "wiki/_state/raw-artifacts.json"
RAW_BUCKETS_PATH = "_meta/raw-buckets.json"
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
ZERO_BASE_RE = re.compile(r"0{40,64}\Z")
TRACKED_RAW_EXCEPTIONS = frozenset({"raw/.gitkeep", "raw/README.md"})
_HTTP_STRIP_RE = re.compile(r"https?://\S+")
_TRAILING_NOTE_RE = re.compile(r"\s+\([^)]*\)\s*$")


@dataclass(frozen=True)
class RawClosureFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class RawSourceClosure:
    source_slug: str
    source_path: str
    source_sha256: str
    files: tuple[RawClosureFile, ...]


@dataclass(frozen=True)
class SourceProvenanceSnapshot:
    baseline_revision: str | None
    manifest_sha256: str
    source_closures: Mapping[str, RawSourceClosure]

    def resolve_source_closure(self, source_slug: str) -> RawSourceClosure:
        if not SLUG_RE.fullmatch(source_slug) or source_slug not in self.source_closures:
            raise ValueError(f"source slug {source_slug!r} has no raw artifact record")
        return self.source_closures[source_slug]


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=repo_root, capture_output=True, check=False)


def _is_forbidden_tracked_raw(path: str) -> bool:
    return path.casefold().startswith("raw/") and path not in TRACKED_RAW_EXCEPTIONS and not path.endswith("/.gitkeep")


def _git_show(repo_root: Path, spec: str) -> bytes | None:
    res = _git(repo_root, "show", spec)
    return res.stdout if res.returncode == 0 else None


def _git_ls_tracked_raw(repo_root: Path) -> list[str]:
    res = _git(repo_root, "ls-files", "-z", "--", ":(icase)raw")
    if res.returncode != 0:
        return ["cannot inspect Git index for raw/ paths"]
    return [
        f"{p}: raw source artifacts must not be tracked by Git"
        for raw in res.stdout.split(b"\0")
        if raw and _is_forbidden_tracked_raw(p := raw.decode("utf-8", "replace"))
    ]


def history_tracked_raw_issues(
    repo_root: Path, trusted_base: str, target_ref: str = "HEAD", *, exclude_remotes: bool = False
) -> list[str]:
    rhead = _git(repo_root, "rev-parse", "--verify", f"{target_ref}^{{commit}}")
    if rhead.returncode != 0:
        return [f"cannot resolve {target_ref}"]
    head_sha = rhead.stdout.decode("ascii").strip()
    base_cmd = ["log", "-m", "--diff-filter=d", "--pretty=format:", "-z", "--name-only"]
    if ZERO_BASE_RE.fullmatch(trusted_base) or not trusted_base:
        if exclude_remotes and _git(repo_root, "for-each-ref", "--format=%(refname)", "refs/remotes").stdout.strip():
            cmd = [*base_cmd, head_sha, "--not", "--remotes", "--", ":(icase)raw"]
        else:
            cmd = [*base_cmd, head_sha, "--", ":(icase)raw"]
    else:
        rbase = _git(repo_root, "rev-parse", "--verify", f"{trusted_base}^{{commit}}")
        if rbase.returncode != 0:
            return [f"cannot resolve trusted base {trusted_base!r}"]
        base_sha = rbase.stdout.decode("ascii").strip()
        if base_sha == head_sha:
            return []
        cmd = [*base_cmd, f"{base_sha}..{head_sha}", "--", ":(icase)raw"]
    res = _git(repo_root, *cmd)
    if res.returncode != 0:
        return ["cannot inspect Git commit history for raw/ paths"]
    bad = sorted({
        p for entry in res.stdout.split(b"\0")
        if entry and _is_forbidden_tracked_raw(p := entry.decode("utf-8", "replace").lstrip("\r\n"))
    })
    return [f"{p}: raw source artifacts must not be tracked by Git (in commit history)" for p in bad]


def validate_pre_push(repo_root: Path, stdin_lines: Sequence[str]) -> tuple[str, ...]:
    """Validate pushed commit ranges for tracked raw/ history plus live raw bytes."""
    root = repo_root.resolve()
    issues: list[str] = []
    for line in stdin_lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, _remote_ref, remote_sha = parts
        if ZERO_BASE_RE.fullmatch(local_sha) or local_ref == "(delete)":
            continue
        issues.extend(
            f"{local_sha[:12]}: {issue}"
            for issue in history_tracked_raw_issues(root, remote_sha, local_sha, exclude_remotes=True)
        )
    issues.extend(f"live: {i}" for i in validate_live_provenance(root, verify_bytes=True))
    return tuple(dict.fromkeys(issues))


def _extract_source_raw_paths(source_bytes: bytes, source_path: str, available: set[str]) -> tuple[set[str], list[str]]:
    try:
        parsed = ParsedPage(Path(source_path), source_bytes.decode("utf-8"))
    except UnicodeDecodeError as exc:
        return set(), [f"{source_path}: not valid UTF-8: {exc}"]
    if parsed.fm_error or parsed.fm is None or parsed.fm.get("type", "").strip("\"'") != "source":
        return set(), [f"{source_path}: missing valid type: source frontmatter"]
    paths: set[str] = set()
    issues: list[str] = []
    for item in parsed.source_items:
        cleaned = _HTTP_STRIP_RE.sub("", item)
        if item.startswith("raw/"):
            cand = item.rstrip(".,:")
            if cand not in available and " (" in cand:
                cand = _TRAILING_NOTE_RE.sub("", cand).rstrip(".,:")
            matches = [cand]
        else:
            matches = [m.group(0).rstrip(".,:") for m in RAW_REPO_TOKEN_RE.finditer(cleaned)]
        if "raw/" in cleaned and not matches:
            issues.append(f"{source_path}: unsafe raw path in sources")
        for match in matches:
            desc = {c for c in available if c.startswith(match.rstrip("/") + "/")}
            if match.endswith("/") or desc:
                if not desc:
                    issues.append(f"{source_path}: raw directory has no files: {match}")
                paths.update(desc)
            else:
                paths.add(match)
    return paths, issues


def _parse_manifest_bytes(content: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    try:
        data = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [], [f"{MANIFEST_PATH}: invalid JSON: {exc}"]
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("artifacts"), list):
        return [], [f"{MANIFEST_PATH}: expected schema_version 1 with artifacts list"]
    return data["artifacts"], []


def _load_buckets(content: bytes | None) -> tuple[set[str], list[str]]:
    if content is None:
        return set(), [f"{RAW_BUCKETS_PATH}: missing"]
    try:
        data = json.loads(content.decode("utf-8"))
        buckets = data["buckets"]
        if not isinstance(buckets, dict):
            raise TypeError("buckets must be an object")
        return set(buckets), []
    except (UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
        return set(), [f"{RAW_BUCKETS_PATH}: invalid buckets: {exc}"]


def _validate_artifacts(
    artifacts: list[dict[str, Any]],
    buckets: set[str],
    source_reader: Mapping[str, bytes],
    raw_digests: Mapping[str, tuple[int, str]] | None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    issues: list[str] = []
    by_slug: dict[str, dict[str, Any]] = {}
    seen_raw: set[str] = set()
    prev_slug = ""

    for idx, art in enumerate(artifacts):
        lbl = f"artifacts[{idx}]"
        if not isinstance(art, dict) or set(art) != {"captured_at", "files", "source_slug"}:
            issues.append(f"{lbl}: invalid fields")
            continue
        slug, captured_at, members = art["source_slug"], art["captured_at"], art["files"]
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            issues.append(f"{lbl}.source_slug: must be kebab-case")
            continue
        if slug in by_slug:
            issues.append(f"{lbl}.source_slug: duplicate {slug}")
        if prev_slug and slug <= prev_slug:
            issues.append(f"{lbl}: artifacts must be sorted by source_slug")
        prev_slug = slug
        try:
            if not isinstance(captured_at, str) or date.fromisoformat(captured_at).isoformat() != captured_at:
                raise ValueError
        except ValueError:
            issues.append(f"{lbl}.captured_at: must be YYYY-MM-DD")
        if not isinstance(members, list) or not members:
            issues.append(f"{lbl}.files: must be nonempty list")
            continue

        mpaths: list[str] = []
        for midx, m in enumerate(members):
            ml = f"{lbl}.files[{midx}]"
            if not isinstance(m, dict) or set(m) != {"path", "size", "sha256"}:
                issues.append(f"{ml}: invalid fields")
                continue
            path, size, digest = m["path"], m["size"], m["sha256"]
            try:
                canon = validate_repo_path(path, allowed_prefixes=("raw",))
                parts = PurePosixPath(canon).parts
                if len(parts) < 3 or parts[1] not in buckets:
                    raise RepoPathError("outside selected raw bucket")
            except RepoPathError as exc:
                issues.append(f"{ml}.path: {exc}")
                continue
            if canon in seen_raw:
                issues.append(f"{ml}.path: duplicate {canon}")
            seen_raw.add(canon)
            mpaths.append(canon)
            if not is_strict_int(size) or size < 0:
                issues.append(f"{ml}.size: must be nonnegative int")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                issues.append(f"{ml}.sha256: must be lowercase SHA-256")
            if raw_digests is not None:
                actual = raw_digests.get(canon)
                if actual is None:
                    issues.append(f"{canon}: missing on disk")
                elif actual != (size, digest):
                    issues.append(f"{canon}: disk size/sha256 differs from manifest")
        if mpaths != sorted(mpaths):
            issues.append(f"{lbl}.files: paths are not sorted")

        spath = f"wiki/sources/{slug}.md"
        sbytes = source_reader.get(spath)
        if sbytes is None:
            issues.append(f"{spath}: missing")
        else:
            spaths, sissues = _extract_source_raw_paths(sbytes, spath, set(mpaths))
            issues.extend(sissues)
            if spaths != set(mpaths):
                issues.append(f"{spath}: raw sources do not equal manifest files")
        by_slug[slug] = art

    if raw_digests is not None:
        for extra in sorted(set(raw_digests) - seen_raw):
            issues.append(f"{extra}: raw file is absent from {MANIFEST_PATH}")
    return by_slug, issues


def _check_monotonic(proposed: Mapping[str, dict[str, Any]], baseline_bytes: bytes | None) -> list[str]:
    if baseline_bytes is None:
        return []
    b_arts, b_errs = _parse_manifest_bytes(baseline_bytes)
    if b_errs:
        return b_errs
    issues: list[str] = []
    for art in b_arts:
        slug = art.get("source_slug")
        if not isinstance(slug, str):
            continue
        if slug not in proposed:
            issues.append(f"{slug}: accepted raw artifact was deleted")
        elif proposed[slug] != art:
            issues.append(f"{slug}: accepted raw artifact was changed or rebound")
    return issues


def _disk_raw_digests(repo_root: Path) -> tuple[dict[str, tuple[int, str]], list[str]]:
    raw_root = repo_root / "raw"
    digests: dict[str, tuple[int, str]] = {}
    issues: list[str] = []
    if raw_root.is_symlink():
        return digests, ["raw: symlink is not allowed"]
    if not raw_root.is_dir():
        return digests, issues
    for p in sorted(raw_root.rglob("*")):
        rel = p.relative_to(repo_root).as_posix()
        if p.is_symlink():
            issues.append(f"{rel}: symlink is not allowed")
            continue
        if not p.is_file() or p.name == ".gitkeep" or rel in TRACKED_RAW_EXCEPTIONS:
            continue
        digests[rel] = (p.stat().st_size, sha256_file(p))
    return digests, issues


def _disk_sources(repo_root: Path, preloaded: Mapping[str, bytes] | None = None) -> dict[str, bytes]:
    if preloaded is not None:
        return dict(preloaded)
    src_dir = repo_root / "wiki/sources"
    if not src_dir.is_dir():
        return {}
    return {
        p.relative_to(repo_root).as_posix(): p.read_bytes()
        for p in sorted(src_dir.glob("*.md"))
        if p.is_file() and not p.is_symlink()
    }


def _git_sources_for(repo_root: Path, spec_prefix: str, slugs: Sequence[str]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for slug in slugs:
        spath = f"wiki/sources/{slug}.md"
        if (data := _git_show(repo_root, f"{spec_prefix}{spath}")) is not None:
            out[spath] = data
    return out


def validate_live_provenance(
    repo_root: Path,
    *,
    verify_bytes: bool = True,
    preloaded_sources: Mapping[str, bytes] | None = None,
    preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None,
) -> tuple[str, ...]:
    _ = verify_bytes
    root = repo_root.resolve()
    mpath = root / MANIFEST_PATH
    if not mpath.is_file():
        return (f"{MANIFEST_PATH}: missing",)
    mbytes = mpath.read_bytes()
    arts, issues = _parse_manifest_bytes(mbytes)
    buckets, b_issues = _load_buckets((root / RAW_BUCKETS_PATH).read_bytes() if (root / RAW_BUCKETS_PATH).is_file() else None)
    issues.extend(b_issues)
    raw_issues: list[str]
    if preverified_raw_digests is not None:
        raw_digests, raw_issues = dict(preverified_raw_digests), []
    else:
        raw_digests, raw_issues = _disk_raw_digests(root)
    issues.extend(raw_issues)
    sources = _disk_sources(root, preloaded_sources)
    by_slug, a_issues = _validate_artifacts(arts, buckets, sources, raw_digests)
    issues.extend(a_issues)
    if (root / ".git").exists():
        issues.extend(_check_monotonic(by_slug, _git_show(root, f"HEAD:{MANIFEST_PATH}")))
    return tuple(dict.fromkeys(issues))


def validate_restored_provenance(
    repo_root: Path, *, preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None
) -> tuple[str, ...]:
    root = repo_root.resolve()
    mpath = root / MANIFEST_PATH
    if not mpath.is_file():
        return (f"{MANIFEST_PATH}: missing",)
    arts, issues = _parse_manifest_bytes(mpath.read_bytes())
    buckets, b_issues = _load_buckets((root / RAW_BUCKETS_PATH).read_bytes() if (root / RAW_BUCKETS_PATH).is_file() else None)
    issues.extend(b_issues)
    raw_digests, raw_issues = (
        (dict(preverified_raw_digests), []) if preverified_raw_digests is not None else _disk_raw_digests(root)
    )
    issues.extend(raw_issues)
    _, a_issues = _validate_artifacts(arts, buckets, _disk_sources(root), raw_digests)
    issues.extend(a_issues)
    return tuple(dict.fromkeys(issues))


def validate_staged_provenance(repo_root: Path) -> tuple[str, ...]:
    root = repo_root.resolve()
    issues = _git_ls_tracked_raw(root)
    mbytes = _git_show(root, f":{MANIFEST_PATH}")
    if mbytes is None:
        return tuple(dict.fromkeys([*issues, f"{MANIFEST_PATH}: missing from Git index"]))
    arts, m_issues = _parse_manifest_bytes(mbytes)
    issues.extend(m_issues)
    buckets, b_issues = _load_buckets(_git_show(root, f":{RAW_BUCKETS_PATH}"))
    issues.extend(b_issues)
    slugs = [str(a["source_slug"]) for a in arts if isinstance(a, dict) and isinstance(a.get("source_slug"), str)]
    by_slug, a_issues = _validate_artifacts(arts, buckets, _git_sources_for(root, ":", slugs), None)
    issues.extend(a_issues)
    issues.extend(_check_monotonic(by_slug, _git_show(root, f"HEAD:{MANIFEST_PATH}")))
    return tuple(dict.fromkeys(issues))


def validate_ci_provenance(repo_root: Path, trusted_base: str) -> tuple[str, ...]:
    root = repo_root.resolve()
    if not trusted_base or trusted_base.startswith("-"):
        return ("an explicit trusted base is required",)
    initial = bool(ZERO_BASE_RE.fullmatch(trusted_base))
    if not initial and _git(root, "merge-base", "--is-ancestor", trusted_base, "HEAD").returncode != 0:
        return (f"trusted base {trusted_base!r} is not an ancestor of HEAD",)
    issues = history_tracked_raw_issues(root, trusted_base)
    mbytes = _git_show(root, f"HEAD:{MANIFEST_PATH}")
    if mbytes is None:
        return tuple(dict.fromkeys([*issues, f"{MANIFEST_PATH}: missing at HEAD"]))
    arts, m_issues = _parse_manifest_bytes(mbytes)
    issues.extend(m_issues)
    buckets, b_issues = _load_buckets(_git_show(root, f"HEAD:{RAW_BUCKETS_PATH}"))
    issues.extend(b_issues)
    slugs = [str(a["source_slug"]) for a in arts if isinstance(a, dict) and isinstance(a.get("source_slug"), str)]
    by_slug, a_issues = _validate_artifacts(arts, buckets, _git_sources_for(root, "HEAD:", slugs), None)
    issues.extend(a_issues)
    if not initial:
        issues.extend(_check_monotonic(by_slug, _git_show(root, f"{trusted_base}:{MANIFEST_PATH}")))
    return tuple(dict.fromkeys(issues))


def load_live_provenance_snapshot(repo_root: Path) -> SourceProvenanceSnapshot:
    root = repo_root.resolve()
    if issues := validate_live_provenance(root):
        raise ValueError("; ".join(issues))
    mbytes = (root / MANIFEST_PATH).read_bytes()
    arts, _ = _parse_manifest_bytes(mbytes)
    closures = {
        str(a["source_slug"]): RawSourceClosure(
            source_slug=str(a["source_slug"]),
            source_path=f"wiki/sources/{a['source_slug']}.md",
            source_sha256=sha256_file(root / f"wiki/sources/{a['source_slug']}.md"),
            files=tuple(RawClosureFile(m["path"], int(m["size"]), str(m["sha256"])) for m in a["files"]),
        )
        for a in arts
    }
    rev = _git(root, "rev-parse", "--verify", "HEAD")
    head = rev.stdout.decode("ascii").strip() if rev.returncode == 0 else None
    return SourceProvenanceSnapshot(head, sha256_bytes(mbytes), MappingProxyType(closures))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate raw artifact provenance.")
    ap.add_argument("view", choices=("live", "staged", "pre-commit", "pre-push", "ci"))
    ap.add_argument("--repo-root", type=Path, default=None)
    ap.add_argument("--trusted-base")
    ap.add_argument("--verify-bytes", action="store_true")
    args = ap.parse_args(argv)
    root = (args.repo_root or Path.cwd()).resolve()
    if args.view == "live":
        issues = validate_live_provenance(root, verify_bytes=args.verify_bytes)
    elif args.view == "staged":
        issues = validate_staged_provenance(root)
    elif args.view == "pre-commit":
        issues = (
            *(f"live: {i}" for i in validate_live_provenance(root, verify_bytes=args.verify_bytes)),
            *(f"staged: {i}" for i in validate_staged_provenance(root)),
        )
    elif args.view == "pre-push":
        stdin_lines = [] if sys.stdin.isatty() else sys.stdin.read().splitlines()
        issues = validate_pre_push(root, stdin_lines)
    elif not args.trusted_base:
        ap.error("ci view requires --trusted-base")
    else:
        issues = validate_ci_provenance(root, args.trusted_base)
    for issue in issues:
        print(f"provenance: {issue}", file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
