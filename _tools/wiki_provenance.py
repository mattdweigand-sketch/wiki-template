#!/usr/bin/env python3
"""Validate raw/ source provenance: never tracked in Git, byte-exact against manifest, immutable vs baseline."""

from __future__ import annotations

import argparse
import functools
import json
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from _fs import (
    KEBAB_RE,
    SHA256_RE,
    RepoPathError,
    atomic_write_bytes,
    is_strict_int,
    parse_iso_date,
    resolve_repo_path,
    sha256_bytes,
    sha256_file,
    validate_repo_path,
)
from _wiki_parse import ParsedPage, extract_source_tokens

MANIFEST_PATH = "wiki/_state/raw-artifacts.json"
RAW_BUCKETS_PATH = "_meta/raw-buckets.json"
ZERO_BASE_RE = re.compile(r"0{40,64}\Z")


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
        if not KEBAB_RE.fullmatch(source_slug) or source_slug not in self.source_closures:
            raise ValueError(f"source slug {source_slug!r} has no raw artifact record")
        return self.source_closures[source_slug]


def _git(repo_root: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=repo_root, input=stdin, capture_output=True, check=False)


def _git_show(repo_root: Path, spec: str) -> bytes | None:
    res = _git(repo_root, "show", spec)
    return res.stdout if res.returncode == 0 else None


def is_forbidden_tracked_raw(path: str) -> bool:
    """Single source of truth for which raw/ paths are forbidden in Git."""
    low = path.casefold()
    return low.startswith("raw/") and low not in {"raw/.gitkeep", "raw/readme.md"} and not low.endswith("/.gitkeep")


def is_ignored_raw_disk_file(path: str) -> bool:
    """Finder metadata inside raw/ is ignored on disk while remaining forbidden if tracked in Git."""
    return PurePosixPath(path).name.casefold() == ".ds_store"


def load_manifest_raw_paths(repo_root: Path) -> set[str]:
    """Return all registered raw/ file paths from wiki/_state/raw-artifacts.json."""
    mpath = repo_root.resolve() / MANIFEST_PATH
    if not mpath.is_file():
        return set()
    arts, errs = _parse_manifest_bytes(mpath.read_bytes())
    if errs:
        return set()
    return {
        str(m["path"])
        for a in arts
        if isinstance(a, dict) and isinstance(a.get("files"), list)
        for m in a["files"]
        if isinstance(m, dict) and isinstance(m.get("path"), str)
    }


def has_any_raw_artifact_file(repo_root: Path) -> bool:
    raw_root = repo_root.resolve() / "raw"
    if not raw_root.is_dir() or raw_root.is_symlink():
        return False
    for p in raw_root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            rel = p.relative_to(repo_root.resolve()).as_posix()
            if is_forbidden_tracked_raw(rel) and not is_ignored_raw_disk_file(rel):
                return True
    return False


def tracked_raw_issues(repo_root: Path) -> list[str]:
    root = repo_root.resolve()
    if not any((c / ".git").exists() for c in (root, *root.parents)):
        return []
    res = _git(root, "ls-files", "-z", "--", ":(icase)raw")
    if res.returncode != 0:
        return ["cannot inspect Git index for raw/ paths"]
    return [
        f"{p}: raw source artifacts must not be tracked by Git"
        for raw in res.stdout.split(b"\0")
        if raw and is_forbidden_tracked_raw(p := raw.decode("utf-8", "replace"))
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
        has_rem = exclude_remotes and bool(_git(repo_root, "for-each-ref", "--format=%(refname)", "refs/remotes").stdout.strip())
        rev_args = [head_sha, "--not", "--remotes"] if has_rem else [head_sha]
    else:
        rbase = _git(repo_root, "rev-parse", "--verify", f"{trusted_base}^{{commit}}")
        if rbase.returncode != 0:
            return [f"cannot resolve trusted base {trusted_base!r}"]
        base_sha = rbase.stdout.decode("ascii").strip()
        if base_sha == head_sha:
            return []
        rev_args = [f"{base_sha}..{head_sha}"]
    res = _git(repo_root, *base_cmd, *rev_args, "--", ":(icase)raw")
    if res.returncode != 0:
        return ["cannot inspect Git commit history for raw/ paths"]
    bad = sorted({
        p for entry in res.stdout.split(b"\0")
        if entry and is_forbidden_tracked_raw(p := entry.decode("utf-8", "replace").lstrip("\r\n"))
    })
    return [f"{p}: raw source artifacts must not be tracked by Git (in commit history)" for p in bad]


def _git_sources_for(repo_root: Path, spec_prefix: str, slugs: Sequence[str]) -> dict[str, bytes]:
    """Read all manifest source pages from Git in one `git cat-file --batch` call."""
    if not slugs:
        return {}
    specs = "\n".join(f"{spec_prefix}wiki/sources/{s}.md" for s in slugs) + "\n"
    res = _git(repo_root, "cat-file", "--batch", stdin=specs.encode("utf-8"))
    if res.returncode != 0:
        return {}
    raw = res.stdout
    out: dict[str, bytes] = {}
    pos = 0
    for slug in slugs:
        if (nl := raw.find(b"\n", pos)) < 0:
            break
        header = raw[pos:nl].decode("utf-8", "replace")
        pos = nl + 1
        if header.endswith((" missing", " ambiguous")):
            continue
        parts = header.split()
        if len(parts) < 3 or not parts[2].isdigit():
            break
        size = int(parts[2])
        if parts[1] == "blob":
            out[f"wiki/sources/{slug}.md"] = raw[pos : pos + size]
        pos += size + 1
    return out


def _extract_source_raw_paths(source_bytes: bytes, source_path: str, available: set[str]) -> tuple[set[str], list[str]]:
    try:
        parsed = ParsedPage(Path(source_path), source_bytes.decode("utf-8"))
    except UnicodeDecodeError as exc:
        return set(), [f"{source_path}: not valid UTF-8: {exc}"]
    if parsed.fm_error or parsed.fm is None or parsed.fm.get("type", "").strip() != "source":
        return set(), [f"{source_path}: missing valid type: source frontmatter"]
    paths: set[str] = set()
    issues: list[str] = []
    for item in parsed.source_items:
        raw_tokens, _, errs = extract_source_tokens(item, available_raw=available)
        issues.extend(f"{source_path}: {err}" for err in errs)
        for match in raw_tokens:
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
    if not isinstance(data, dict) or not is_strict_int(data.get("schema_version")) or data["schema_version"] != 1 or not isinstance(data.get("artifacts"), list):
        return [], [f"{MANIFEST_PATH}: expected schema_version 1 with artifacts list"]
    return data["artifacts"], []


def _load_buckets(content: bytes | None) -> tuple[set[str], list[str]]:
    if content is None:
        return set(), [f"{RAW_BUCKETS_PATH}: missing"]
    try:
        buckets = json.loads(content.decode("utf-8"))["buckets"]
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
        if not isinstance(slug, str) or not KEBAB_RE.fullmatch(slug):
            issues.append(f"{lbl}.source_slug: must be kebab-case")
            continue
        if slug in by_slug:
            issues.append(f"{lbl}.source_slug: duplicate {slug}")
        if prev_slug and slug <= prev_slug:
            issues.append(f"{lbl}: artifacts must be sorted by source_slug")
        prev_slug = slug
        if not isinstance(captured_at, str) or parse_iso_date(captured_at) is None:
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
                if len(PurePosixPath(canon).parts) < 3 or PurePosixPath(canon).parts[1] not in buckets:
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
        if (sbytes := source_reader.get(spath)) is None:
            issues.append(f"{spath}: missing")
        else:
            spaths, sissues = _extract_source_raw_paths(sbytes, spath, set(mpaths))
            issues.extend(sissues)
            if spaths != set(mpaths):
                issues.append(f"{spath}: raw sources do not equal manifest files")
        by_slug[slug] = art

    if raw_digests is not None:
        issues.extend(f"{extra}: raw file is absent from {MANIFEST_PATH}" for extra in sorted(set(raw_digests) - seen_raw))
    return by_slug, issues


def _check_monotonic(
    proposed: Mapping[str, dict[str, Any]],
    baseline_bytes: bytes | None,
    *,
    only_slugs: Collection[str] | None = None,
) -> list[str]:
    if baseline_bytes is None:
        return []
    b_arts, b_errs = _parse_manifest_bytes(baseline_bytes)
    if b_errs:
        return b_errs
    wanted = set(only_slugs) if only_slugs is not None else None
    return [
        f"{slug}: accepted raw artifact was deleted" if slug not in proposed else f"{slug}: accepted raw artifact was changed or rebound"
        for art in b_arts
        if isinstance(slug := art.get("source_slug"), str)
        and (wanted is None or slug in wanted)
        and (slug not in proposed or proposed[slug] != art)
    ]


def _disk_raw_digests(
    repo_root: Path, *, only_paths: Collection[str] | None = None
) -> tuple[dict[str, tuple[int, str]], list[str]]:
    raw_root = repo_root / "raw"
    if raw_root.is_symlink():
        return {}, ["raw: symlink is not allowed"]
    if not raw_root.is_dir():
        return {}, []
    digests: dict[str, tuple[int, str]] = {}
    issues: list[str] = []

    if only_paths is not None:
        for raw_rel in sorted(only_paths):
            try:
                canon = resolve_repo_path(raw_rel, repo_root=repo_root, allowed_prefixes=("raw",), must_exist=False)
            except RepoPathError as exc:
                issues.append(f"{raw_rel}: {exc}")
                continue
            p = repo_root / canon
            if p.is_file() and is_forbidden_tracked_raw(canon) and not is_ignored_raw_disk_file(canon):
                digests[canon] = (p.stat().st_size, sha256_file(p))
        return digests, issues
    for p in sorted(raw_root.rglob("*")):
        rel = p.relative_to(repo_root).as_posix()
        if p.is_symlink():
            issues.append(f"{rel}: symlink is not allowed")
        elif p.is_file() and is_forbidden_tracked_raw(rel) and not is_ignored_raw_disk_file(rel):
            digests[rel] = (p.stat().st_size, sha256_file(p))
    return digests, issues


def _disk_sources(repo_root: Path, preloaded: Mapping[str, bytes] | None = None, *, slugs: Collection[str] | None = None) -> dict[str, bytes]:
    if preloaded is not None:
        return dict(preloaded)
    src_dir = repo_root / "wiki/sources"
    if not src_dir.is_dir():
        return {}
    targets = [src_dir / f"{s}.md" for s in sorted(slugs)] if slugs is not None else sorted(src_dir.glob("*.md"))
    return {p.relative_to(repo_root).as_posix(): p.read_bytes() for p in targets if p.is_file() and not p.is_symlink()}


def _validate_view(
    *,
    manifest_bytes: bytes | None,
    missing_label: str,
    bucket_bytes: bytes | None,
    sources_fn: Callable[[list[str]], dict[str, bytes]],
    raw_digests: Mapping[str, tuple[int, str]] | None,
    baseline_bytes: bytes | None = None,
    initial_issues: Sequence[str] = (),
    target_slugs: Collection[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, bytes], tuple[str, ...]]:
    issues = list(initial_issues)
    if manifest_bytes is None:
        return [], {}, tuple(dict.fromkeys([*issues, f"{MANIFEST_PATH}: {missing_label}"]))
    arts, m_issues = _parse_manifest_bytes(manifest_bytes)
    buckets, b_issues = _load_buckets(bucket_bytes)
    issues.extend((*m_issues, *b_issues))
    if target_slugs is not None:
        wanted = set(target_slugs)
        arts = [a for a in arts if isinstance(a, dict) and a.get("source_slug") in wanted]
    slugs = [
        slug
        for a in arts
        if isinstance(a, dict) and isinstance(slug := a.get("source_slug"), str) and KEBAB_RE.fullmatch(slug)
    ]
    sources = sources_fn(slugs)
    by_slug, a_issues = _validate_artifacts(arts, buckets, sources, raw_digests)
    issues.extend(a_issues)
    if baseline_bytes is not None:
        issues.extend(_check_monotonic(by_slug, baseline_bytes, only_slugs=target_slugs))
    return arts, sources, tuple(dict.fromkeys(issues))


def validate_live_provenance(
    repo_root: Path,
    *,
    check_monotonic: bool = True,
    preloaded_sources: Mapping[str, bytes] | None = None,
    preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None,
) -> tuple[str, ...]:
    root = repo_root.resolve()
    mpath, bpath = root / MANIFEST_PATH, root / RAW_BUCKETS_PATH
    raw_issues: list[str]
    if preverified_raw_digests is not None:
        raw_digests: dict[str, tuple[int, str]] = dict(preverified_raw_digests)
        raw_issues = []
    else:
        raw_digests, raw_issues = _disk_raw_digests(root)
    baseline = _git_show(root, f"HEAD:{MANIFEST_PATH}") if check_monotonic and (root / ".git").exists() else None
    _, _, issues = _validate_view(
        manifest_bytes=mpath.read_bytes() if mpath.is_file() else None,
        missing_label="missing",
        bucket_bytes=bpath.read_bytes() if bpath.is_file() else None,
        sources_fn=lambda _s: _disk_sources(root, preloaded_sources),
        raw_digests=raw_digests,
        baseline_bytes=baseline,
        initial_issues=raw_issues,
    )
    return issues


def validate_manifest_provenance(
    repo_root: Path,
    *,
    preloaded_sources: Mapping[str, bytes] | None = None,
) -> tuple[str, ...]:
    """Validate manifest, buckets, and working-tree source declarations without requiring raw/ bytes on disk."""
    root = repo_root.resolve()
    mpath, bpath = root / MANIFEST_PATH, root / RAW_BUCKETS_PATH
    _, _, issues = _validate_view(
        manifest_bytes=mpath.read_bytes() if mpath.is_file() else None,
        missing_label="missing",
        bucket_bytes=bpath.read_bytes() if bpath.is_file() else None,
        sources_fn=lambda _s: _disk_sources(root, preloaded_sources),
        raw_digests=None,
        baseline_bytes=None,
    )
    return issues


def validate_restored_provenance(
    repo_root: Path, *, preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None
) -> tuple[str, ...]:
    return validate_live_provenance(repo_root, check_monotonic=False, preverified_raw_digests=preverified_raw_digests)


def validate_staged_provenance(repo_root: Path) -> tuple[str, ...]:
    root = repo_root.resolve()
    return _validate_view(
        manifest_bytes=_git_show(root, f":{MANIFEST_PATH}"),
        missing_label="missing from Git index",
        bucket_bytes=_git_show(root, f":{RAW_BUCKETS_PATH}"),
        sources_fn=lambda slugs: _git_sources_for(root, ":", slugs),
        raw_digests=None,
        baseline_bytes=_git_show(root, f"HEAD:{MANIFEST_PATH}"),
        initial_issues=tracked_raw_issues(root),
    )[2]


def validate_ci_provenance(repo_root: Path, trusted_base: str) -> tuple[str, ...]:
    root = repo_root.resolve()
    if not trusted_base or trusted_base.startswith("-"):
        return ("an explicit trusted base is required",)
    initial = bool(ZERO_BASE_RE.fullmatch(trusted_base))
    if not initial and _git(root, "merge-base", "--is-ancestor", trusted_base, "HEAD").returncode != 0:
        return (f"trusted base {trusted_base!r} is not an ancestor of HEAD",)
    return _validate_view(
        manifest_bytes=_git_show(root, f"HEAD:{MANIFEST_PATH}"),
        missing_label="missing at HEAD",
        bucket_bytes=_git_show(root, f"HEAD:{RAW_BUCKETS_PATH}"),
        sources_fn=lambda slugs: _git_sources_for(root, "HEAD:", slugs),
        raw_digests=None,
        baseline_bytes=None if initial else _git_show(root, f"{trusted_base}:{MANIFEST_PATH}"),
        initial_issues=history_tracked_raw_issues(root, trusted_base),
    )[2]


def _pre_push_baseline_sha(root: Path, local_sha: str, remote_sha: str) -> str | None:
    if not ZERO_BASE_RE.fullmatch(remote_sha):
        return remote_sha
    for ref in ("refs/remotes/origin/main", "refs/remotes/origin/HEAD"):
        mb = _git(root, "merge-base", ref, local_sha)
        if mb.returncode == 0 and (sha := mb.stdout.decode("ascii", "replace").strip()):
            return sha
    return None


def validate_pre_push(repo_root: Path, stdin_lines: Sequence[str], *, check_live: bool = True) -> tuple[str, ...]:
    root = repo_root.resolve()
    issues: list[str] = []
    for line in stdin_lines:
        parts = line.split()
        if len(parts) == 4 and not ZERO_BASE_RE.fullmatch(parts[1]) and parts[0] != "(delete)":
            local_sha, remote_sha = parts[1], parts[3]
            issues.extend(f"{local_sha[:12]}: {i}" for i in history_tracked_raw_issues(root, remote_sha, local_sha, exclude_remotes=False))
            base_sha = _pre_push_baseline_sha(root, local_sha, remote_sha)
            mbytes = _git_show(root, f"{local_sha}:{MANIFEST_PATH}")
            bbytes = _git_show(root, f"{local_sha}:{RAW_BUCKETS_PATH}")
            base_manifest = _git_show(root, f"{base_sha}:{MANIFEST_PATH}") if base_sha is not None else None
            _, _, view_issues = _validate_view(
                manifest_bytes=mbytes,
                missing_label=f"missing at {local_sha[:12]}",
                bucket_bytes=bbytes,
                sources_fn=functools.partial(_git_sources_for, root, f"{local_sha}:"),
                raw_digests=None,
                baseline_bytes=base_manifest,
                initial_issues=(),
            )
            issues.extend(f"{local_sha[:12]}: {i}" for i in view_issues)
    if check_live:
        issues.extend(f"live: {i}" for i in validate_live_provenance(root))
    return tuple(dict.fromkeys(issues))


def load_live_provenance_snapshot(
    repo_root: Path, *, target_slugs: Collection[str] | None = None
) -> SourceProvenanceSnapshot:
    root = repo_root.resolve()
    mpath, bpath = root / MANIFEST_PATH, root / RAW_BUCKETS_PATH
    if not mpath.is_file():
        raise ValueError(f"{MANIFEST_PATH}: missing")
    mbytes = mpath.read_bytes()
    only_raw: set[str] | None = None
    if target_slugs is not None:
        all_arts, _ = _parse_manifest_bytes(mbytes)
        wanted = set(target_slugs)
        only_raw = {
            m["path"]
            for a in all_arts
            if isinstance(a, dict) and a.get("source_slug") in wanted and isinstance(a.get("files"), list)
            for m in a["files"]
            if isinstance(m, dict) and isinstance(m.get("path"), str)
        }
    raw_digests, raw_issues = _disk_raw_digests(root, only_paths=only_raw)
    baseline = _git_show(root, f"HEAD:{MANIFEST_PATH}") if (root / ".git").exists() else None
    arts, sources, issues = _validate_view(
        manifest_bytes=mbytes,
        missing_label="missing",
        bucket_bytes=bpath.read_bytes() if bpath.is_file() else None,
        sources_fn=lambda slugs: _disk_sources(root, slugs=slugs if target_slugs is not None else None),
        raw_digests=raw_digests,
        baseline_bytes=baseline,
        initial_issues=raw_issues,
        target_slugs=target_slugs,
    )
    if issues:
        raise ValueError("; ".join(issues))
    closures = {
        str(a["source_slug"]): RawSourceClosure(
            source_slug=str(a["source_slug"]),
            source_path=f"wiki/sources/{a['source_slug']}.md",
            source_sha256=sha256_bytes(sources[f"wiki/sources/{a['source_slug']}.md"]),
            files=tuple(RawClosureFile(m["path"], int(m["size"]), str(m["sha256"])) for m in a["files"]),
        )
        for a in arts
    }
    rev = _git(root, "rev-parse", "--verify", "HEAD")
    return SourceProvenanceSnapshot(rev.stdout.decode("ascii").strip() if rev.returncode == 0 else None, sha256_bytes(mbytes), MappingProxyType(closures))


def register_source_artifact(
    repo_root: Path, source_rel: str, *, captured_at: str | None = None
) -> dict[str, Any]:
    """Deterministically hash a source page's raw closure and register it in raw-artifacts.json."""
    root = repo_root.resolve()
    canon_source = resolve_repo_path(source_rel, repo_root=root, allowed_prefixes=("wiki/sources",))
    if len(PurePosixPath(canon_source).parts) != 3 or not canon_source.endswith(".md"):
        raise ValueError(f"source path must be wiki/sources/<slug>.md: {canon_source}")
    slug = Path(canon_source).stem
    if not KEBAB_RE.fullmatch(slug):
        raise ValueError(f"source slug must be kebab-case: {slug}")

    sbytes = (root / canon_source).read_bytes()
    parsed = ParsedPage(root / canon_source, sbytes.decode("utf-8"))
    if parsed.fm_error or parsed.fm is None or parsed.fm.get("type", "").strip() != "source":
        raise ValueError(f"{canon_source}: missing valid type: source frontmatter")
    cap_date = (captured_at or parsed.fm.get("created", "") or date.today().isoformat()).strip()
    if parse_iso_date(cap_date) is None:
        raise ValueError(f"invalid captured_at date: {cap_date!r}")

    canon_bpath = resolve_repo_path(RAW_BUCKETS_PATH, repo_root=root, allowed_prefixes=("_meta",))
    buckets, b_issues = _load_buckets((root / canon_bpath).read_bytes())
    if b_issues:
        raise ValueError("; ".join(b_issues))

    canon_mpath = resolve_repo_path(MANIFEST_PATH, repo_root=root, allowed_prefixes=("wiki/_state",), must_exist=False)
    mpath = root / canon_mpath

    raw_root = root / "raw"
    if raw_root.is_symlink():
        raise ValueError("raw: symlink is not allowed")
    available: set[str] = set()
    if raw_root.is_dir():
        for p in raw_root.rglob("*"):
            if p.is_file() and not p.is_symlink():
                rel = p.relative_to(root).as_posix()
                if is_forbidden_tracked_raw(rel) and not is_ignored_raw_disk_file(rel):
                    available.add(rel)

    raw_paths, s_issues = _extract_source_raw_paths(sbytes, canon_source, available)
    if s_issues:
        raise ValueError("; ".join(s_issues))
    if not raw_paths:
        raise ValueError(f"{canon_source}: no raw/ paths declared in frontmatter sources")

    if mpath.is_file():
        arts, m_issues = _parse_manifest_bytes(mpath.read_bytes())
        if m_issues:
            raise ValueError("; ".join(m_issues))
    else:
        arts = []

    by_slug = {str(a["source_slug"]): a for a in arts if isinstance(a, dict) and isinstance(a.get("source_slug"), str)}
    owned_by_other: dict[str, str] = {
        str(m["path"]): other_slug
        for other_slug, art in by_slug.items()
        if other_slug != slug and isinstance(art.get("files"), list)
        for m in art["files"]
        if isinstance(m, dict) and isinstance(m.get("path"), str)
    }

    members: list[dict[str, Any]] = []
    for rp in sorted(raw_paths):
        canon_rp = resolve_repo_path(rp, repo_root=root, allowed_prefixes=("raw",))
        if not is_forbidden_tracked_raw(canon_rp):
            raise ValueError(f"{canon_rp}: non-artifact raw path cannot be registered")
        if len(PurePosixPath(canon_rp).parts) < 3 or PurePosixPath(canon_rp).parts[1] not in buckets:
            raise ValueError(f"{canon_rp}: outside registered raw buckets")
        if owner := owned_by_other.get(canon_rp):
            raise ValueError(f"{canon_rp}: already owned by source slug {owner!r}")
        fp = root / canon_rp
        members.append({"path": canon_rp, "size": fp.stat().st_size, "sha256": sha256_file(fp)})

    new_entry = {"captured_at": cap_date, "files": members, "source_slug": slug}
    baseline = _git_show(root, f"HEAD:{MANIFEST_PATH}") if (root / ".git").exists() else None
    if baseline is not None and (mono_issues := _check_monotonic({slug: new_entry}, baseline, only_slugs={slug})):
        raise ValueError("; ".join(mono_issues))

    by_slug[slug] = new_entry
    updated_arts = [by_slug[k] for k in sorted(by_slug)]
    payload = (json.dumps({"schema_version": 1, "artifacts": updated_arts}, indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(mpath, payload, mode=0o644)
    return new_entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate or register raw artifact provenance.")
    ap.add_argument("view", choices=("live", "staged", "pre-commit", "pre-push", "ci", "register"))
    ap.add_argument("--repo-root", type=Path, default=None)
    ap.add_argument("--trusted-base")
    ap.add_argument("--history-only", action="store_true")
    ap.add_argument("--source", help="Source page path (wiki/sources/<slug>.md) for register")
    ap.add_argument("--captured-at", default=None, help="Override YYYY-MM-DD captured_at for register")
    args = ap.parse_args(argv)
    root = (args.repo_root or Path.cwd()).resolve()
    if args.view == "register":
        if not args.source:
            ap.error("register requires --source wiki/sources/<slug>.md")
        try:
            entry = register_source_artifact(root, args.source, captured_at=args.captured_at)
        except (OSError, ValueError) as exc:
            print(f"provenance: {exc}", file=sys.stderr)
            return 1
        print(f"Registered {entry['source_slug']} ({len(entry['files'])} raw file(s)) in {MANIFEST_PATH}.")
        return 0
    if args.view == "live":
        issues = validate_live_provenance(root)
    elif args.view == "staged":
        issues = validate_staged_provenance(root)
    elif args.view == "pre-commit":
        issues = (*(f"live: {i}" for i in validate_live_provenance(root)), *(f"staged: {i}" for i in validate_staged_provenance(root)))
    elif args.view == "pre-push":
        issues = validate_pre_push(root, [] if sys.stdin.isatty() else sys.stdin.read().splitlines(), check_live=not args.history_only)
    elif not args.trusted_base:
        ap.error("ci view requires --trusted-base")
    else:
        issues = validate_ci_provenance(root, args.trusted_base)
    for issue in issues:
        print(f"provenance: {issue}", file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
