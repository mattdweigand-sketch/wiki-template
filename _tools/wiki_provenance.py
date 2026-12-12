#!/usr/bin/env python3
"""Validate immutable raw artifacts across live, staged, and CI Git views."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Mapping, Sequence

from _durable_files import (
    DuplicateJsonKeyError,
    SHA256_RE,
    atomic_replace_bytes,
    is_strict_int,
    load_strict_json_text,
    sha256_bytes,
)
from _repo_paths import RepoPathError, validate_repo_path_syntax
from _wiki_parse import (
    FrontmatterError,
    RAW_REPO_TOKEN_RE,
    _leading_frontmatter,
    _parse_frontmatter_block,
    source_items,
)

MANIFEST_PATH = "wiki/_state/raw-artifacts.json"
LEGACY_MANIFEST_PATH = "scripts/raw-artifacts.json"
RAW_BUCKETS_PATH = "_meta/raw-buckets.json"
LEGACY_RAW_BUCKETS_PATH = "scripts/raw-buckets.json"
STAT_CACHE_NAME = "wiki-raw-stat-cache.json"
MANIFEST_FIELDS = frozenset({"artifacts", "schema_version"})
ARTIFACT_FIELDS = frozenset({"captured_at", "files", "source_slug"})
FILE_FIELDS = frozenset({"path", "sha256", "size"})
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
ZERO_BASE_RE = re.compile(r"0{40,64}\Z")
TRACKED_RAW_EXCEPTIONS = frozenset({"raw/.gitkeep", "raw/README.md"})
_HTTP_STRIP_RE = re.compile(r"https?://\S+")
_TRAILING_NOTE_RE = re.compile(r"\s+\([^)]*\)\s*$")


class _GitRevisionUnavailableError(ValueError):
    pass


@dataclass(frozen=True)
class _RepositoryView:
    files: Mapping[str, bytes]
    modes: Mapping[str, str]
    issues: tuple[str, ...] = ()
    revision: str | None = None
    raw_digests: Mapping[str, tuple[int, str]] = field(default_factory=dict)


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
        if not isinstance(source_slug, str) or not SLUG_RE.fullmatch(source_slug):
            raise ValueError(f"invalid source slug {source_slug!r}")
        try:
            return self.source_closures[source_slug]
        except KeyError as exc:
            raise ValueError(f"source slug {source_slug!r} has no raw artifact record") from exc


def _strict_json(content: bytes, label: str) -> tuple[object | None, list[str]]:
    try:
        return load_strict_json_text(content.decode("utf-8")), []
    except DuplicateJsonKeyError as exc:
        return None, [f"{label}: duplicate JSON key {exc.key!r}"]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, [f"{label}: invalid JSON: {exc}"]


def _git(repo_root: Path, arguments: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *arguments], cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)


def _relevant_path(path: str) -> bool:
    return (
        path in {MANIFEST_PATH, LEGACY_MANIFEST_PATH, RAW_BUCKETS_PATH, LEGACY_RAW_BUCKETS_PATH}
        or path.startswith("wiki/sources/")
        or path.casefold().startswith("raw/")
    )


def _is_forbidden_tracked_raw(path: str) -> bool:
    return path.casefold().startswith("raw/") and path not in TRACKED_RAW_EXCEPTIONS and not path.endswith("/.gitkeep")


def _read_git_blobs(repo_root: Path, object_ids: Sequence[str], *, blob_cache: dict[str, bytes] | None = None) -> dict[str, bytes]:
    cache = {} if blob_cache is None else blob_cache
    pending = list(dict.fromkeys(oid for oid in object_ids if oid not in cache))
    if not pending:
        return cache
    res = subprocess.run(["git", "cat-file", "--batch"], cwd=repo_root, input=("\n".join(pending) + "\n").encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if res.returncode != 0:
        raise ValueError(f"Git blob {pending[0]} is unreadable")
    loaded: dict[str, bytes] = {}
    offset, raw = 0, res.stdout
    for oid in pending:
        hend = raw.find(b"\n", offset)
        hdr = raw[offset:hend].split(b" ")
        if hend < 0 or len(hdr) != 3 or hdr[:2] != [oid.encode("ascii"), b"blob"] or not hdr[2].isdigit():
            raise ValueError(f"Git blob {oid} is unreadable")
        size = int(hdr[2])
        start, end = hend + 1, hend + 1 + size
        if end >= len(raw) or raw[end : end + 1] != b"\n":
            raise ValueError(f"Git blob {oid} is unreadable")
        loaded[oid] = raw[start:end]
        offset = end + 1
    if offset != len(raw):
        raise ValueError(f"Git blob {pending[-1]} is unreadable")
    cache.update(loaded)
    return cache


def _parse_git_listing(repo_root: Path, raw_out: bytes, *, is_index: bool, revision: str | None = None, blob_cache: dict[str, bytes] | None = None) -> _RepositoryView:
    objects: dict[str, str] = {}
    modes: dict[str, str] = {}
    issues: list[str] = []
    for entry in raw_out.split(b"\0"):
        if not entry:
            continue
        meta, rpath = entry.split(b"\t", 1)
        parts = meta.decode("ascii").split(" ", 2)
        try:
            path = rpath.decode("utf-8")
        except UnicodeDecodeError:
            issues.append("Git listing contains a non-UTF-8 path")
            continue
        if not _relevant_path(path):
            continue
        if is_index:
            mode, oid, stage = parts
            ok = stage == "0" and mode in {"100644", "100755"}
        else:
            mode, kind, oid = parts
            ok = kind == "blob" and mode in {"100644", "100755"}
        if not ok:
            issues.append(f"{path}: not a regular Git file")
            continue
        objects[path], modes[path] = oid, mode
    blobs = _read_git_blobs(repo_root, list(objects.values()), blob_cache=blob_cache)
    return _RepositoryView({p: blobs[oid] for p, oid in objects.items()}, modes, tuple(issues), revision)


def _revision_view(repo_root: Path, revision: str, *, blob_cache: dict[str, bytes] | None = None) -> _RepositoryView:
    res = _git(repo_root, ("rev-parse", "--verify", f"{revision}^{{commit}}"))
    if res.returncode != 0:
        raise _GitRevisionUnavailableError(f"Git revision {revision!r} is unavailable")
    sha = res.stdout.decode("ascii").strip()
    tree = _git(repo_root, ("ls-tree", "-r", "-z", "--full-tree", sha))
    if tree.returncode != 0:
        raise ValueError(f"Git tree {revision!r} is unreadable")
    return _parse_git_listing(repo_root, tree.stdout, is_index=False, revision=sha, blob_cache=blob_cache)


def _index_view(repo_root: Path, *, blob_cache: dict[str, bytes] | None = None) -> _RepositoryView:
    idx = _git(repo_root, ("ls-files", "--stage", "-z"))
    if idx.returncode != 0:
        raise ValueError("Git index is unreadable")
    return _parse_git_listing(repo_root, idx.stdout, is_index=True, blob_cache=blob_cache)


def _stream_raw_digest(path: Path, expected_size: int) -> tuple[int, str]:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise OSError("not a single-link regular file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            size = os.fstat(fd).st_size
        if size != expected_size:
            raise OSError("file size changed during hashing")
        return size, digest
    finally:
        os.close(fd)


def _live_view(
    repo_root: Path,
    *,
    verify_bytes: bool = False,
    preloaded_sources: Mapping[str, bytes] | None = None,
    preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None,
) -> _RepositoryView:
    files: dict[str, bytes] = {}
    modes: dict[str, str] = {}
    raw_digests: dict[str, tuple[int, str]] = {}
    issues: list[str] = []

    cands = [repo_root / MANIFEST_PATH, repo_root / LEGACY_MANIFEST_PATH, repo_root / RAW_BUCKETS_PATH, repo_root / LEGACY_RAW_BUCKETS_PATH]
    src_root = repo_root / "wiki/sources"
    if src_root.is_symlink():
        issues.append("wiki/sources: symlink is unsafe")
    elif src_root.is_dir():
        cands.extend(sorted(src_root.glob("*.md")))

    for cand in cands:
        rel = cand.relative_to(repo_root).as_posix()
        try:
            meta = cand.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
            issues.append(f"{rel}: must be a regular file with one link")
            continue
        if preloaded_sources is not None and rel in preloaded_sources:
            files[rel] = preloaded_sources[rel]
        else:
            try:
                files[rel] = cand.read_bytes()
            except OSError as exc:
                issues.append(f"{rel}: unreadable: {exc}")
                continue
        modes[rel] = "100755" if meta.st_mode & stat.S_IXUSR else "100644"

    git_dir = repo_root / ".git"
    cache_path = (git_dir / STAT_CACHE_NAME) if (not verify_bytes and preverified_raw_digests is None and git_dir.is_dir() and not git_dir.is_symlink()) else None
    try:
        old_cache = (json.loads(cache_path.read_text(encoding="utf-8")).get("entries") or {}) if cache_path else {}
        if not isinstance(old_cache, dict):
            old_cache = {}
    except (OSError, ValueError):
        old_cache = {}
    new_cache: dict[str, list[object]] = {}
    dirty = False

    raw_root = repo_root / "raw"
    if raw_root.is_symlink():
        issues.append("raw: symlink is unsafe")
    elif raw_root.is_dir():
        raw_entries: list[tuple[str, Path, os.stat_result]] = []
        stack = [raw_root]
        while stack:
            cur = stack.pop()
            for entry in sorted(os.scandir(cur), key=lambda e: e.name):
                p = Path(entry.path)
                rel = p.relative_to(repo_root).as_posix()
                try:
                    m = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(m.st_mode):
                    issues.append(f"{rel}: symlink is unsafe")
                elif stat.S_ISDIR(m.st_mode):
                    stack.append(p)
                elif stat.S_ISREG(m.st_mode) and m.st_nlink == 1:
                    raw_entries.append((rel, p, m))
                else:
                    issues.append(f"{rel}: must be a regular file with one link")
        for rel, cand, meta in sorted(raw_entries):
            modes[rel] = "100755" if meta.st_mode & stat.S_IXUSR else "100644"
            if preverified_raw_digests is not None and rel in preverified_raw_digests:
                raw_digests[rel] = preverified_raw_digests[rel]
                continue
            sig = [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns]
            cached = old_cache.get(rel)
            if not verify_bytes and isinstance(cached, list) and len(cached) == 6 and cached[:5] == sig and isinstance(cached[5], str) and SHA256_RE.fullmatch(cached[5]):
                raw_digests[rel] = (meta.st_size, cached[5])
                new_cache[rel] = cached
            else:
                try:
                    size, digest = _stream_raw_digest(cand, meta.st_size)
                except OSError as exc:
                    issues.append(f"{rel}: unreadable: {exc}")
                    continue
                raw_digests[rel] = (size, digest)
                new_cache[rel] = [*sig, digest]
                dirty = True

    if cache_path is not None and (dirty or set(new_cache) != set(old_cache)):
        try:
            atomic_replace_bytes(cache_path, (json.dumps({"entries": new_cache}, separators=(",", ":")) + "\n").encode("utf-8"), mode=0o600)
        except OSError:
            pass
    return _RepositoryView(files, modes, tuple(issues), None, raw_digests)


def _select_view_registry(
    view: _RepositoryView, canonical: str, legacy: str, *, allow_legacy_paths: bool = False
) -> tuple[str, bytes | None, list[str]]:
    if canonical in view.files and legacy in view.files:
        return canonical, None, [f"{canonical}: ambiguous duplicate with legacy {legacy}"]
    if canonical in view.files:
        return canonical, view.files[canonical], []
    if allow_legacy_paths and legacy in view.files:
        return legacy, view.files[legacy], []
    return canonical, None, []


def _selected_raw_buckets(view: _RepositoryView, *, allow_legacy_paths: bool = False) -> tuple[set[str], list[str]]:
    label, content, dup_issues = _select_view_registry(view, RAW_BUCKETS_PATH, LEGACY_RAW_BUCKETS_PATH, allow_legacy_paths=allow_legacy_paths)
    if dup_issues:
        return set(), dup_issues
    if content is None:
        return set(), [f"{label}: missing"]
    val, issues = _strict_json(content, label)
    if issues:
        return set(), issues
    if not isinstance(val, dict) or not isinstance(val.get("buckets"), dict) or not all(isinstance(k, str) for k in val["buckets"]):
        return set(), [f"{label}: invalid buckets object"]
    return set(val["buckets"]), []


def _safe_raw_path(path: str, buckets: set[str]) -> bool:
    try:
        canon = validate_repo_path_syntax(path, allowed_prefixes=("raw",))
    except RepoPathError:
        return False
    parts = PurePosixPath(canon).parts
    return len(parts) >= 3 and parts[1] in buckets


def _parse_manifest(
    view: _RepositoryView, *, allow_missing: bool, allow_legacy_paths: bool = False
) -> tuple[list[dict[str, object]], list[str]]:
    label, content, dup_issues = _select_view_registry(view, MANIFEST_PATH, LEGACY_MANIFEST_PATH, allow_legacy_paths=allow_legacy_paths)
    if dup_issues:
        return [], dup_issues
    if content is None:
        return [], ([] if allow_missing else [f"{label}: missing"])
    val, issues = _strict_json(content, label)
    if issues:
        return [], issues
    if content != (json.dumps(val, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8"):
        issues.append(f"{label}: JSON is not canonical")
    if not isinstance(val, dict) or set(val) != MANIFEST_FIELDS:
        return [], [*issues, f"{label}: fields must be artifacts and schema_version"]
    if not is_strict_int(val.get("schema_version")) or val["schema_version"] != 1:
        issues.append(f"{label}: schema_version must be integer 1")
    if not isinstance(val.get("artifacts"), list):
        return [], [*issues, f"{label}: artifacts must be a list"]
    return val["artifacts"], issues  # type: ignore[return-value]


def _extract_raw_paths_from_items(items: Sequence[str], source_path: str, available: set[str]) -> tuple[set[str], list[str]]:
    paths: set[str] = set()
    issues: list[str] = []
    for item in items:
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


def _source_raw_paths(
    content: bytes, source_path: str, available: set[str],
    preparsed: tuple[str, list[str]] | None = None,
) -> tuple[set[str], list[str]]:
    if preparsed is not None:
        ftype, items = preparsed
        if ftype != "source":
            return set(), [f"{source_path}: type must be source"]
        return _extract_raw_paths_from_items(items, source_path, available)
    try:
        parts = _leading_frontmatter(content.decode("utf-8"))
        fields = _parse_frontmatter_block(parts.block) if parts is not None else None
        block = parts.block if parts is not None else ""
    except (UnicodeDecodeError, FrontmatterError) as exc:
        return set(), [f"{source_path}: invalid frontmatter: {exc}"]
    if fields is None or fields.get("type", "").strip("\"'") != "source":
        return set(), [f"{source_path}: type must be source"]
    return _extract_raw_paths_from_items(source_items(block), source_path, available)


def _validate_view(
    view: _RepositoryView, *, allow_missing_manifest: bool, require_raw_bytes: bool,
    allow_legacy_paths: bool = False,
    preparsed_sources: Mapping[str, tuple[str, list[str]]] | None = None,
) -> tuple[list[dict[str, object]], tuple[str, ...]]:
    issues = list(view.issues)
    buckets, b_issues = _selected_raw_buckets(view, allow_legacy_paths=allow_legacy_paths)
    issues.extend(b_issues)
    artifacts, m_issues = _parse_manifest(view, allow_missing=allow_missing_manifest, allow_legacy_paths=allow_legacy_paths)
    issues.extend(m_issues)
    slugs: set[str] = set()
    raw_paths: set[str] = set()
    prev_slug = ""
    parsed: list[dict[str, object]] = []

    for idx, art in enumerate(artifacts):
        lbl = f"artifacts[{idx}]"
        if not isinstance(art, dict) or set(art) != ARTIFACT_FIELDS:
            issues.append(f"{lbl}: fields differ from the manifest contract")
            continue
        slug, captured_at, members = art["source_slug"], art["captured_at"], art["files"]
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            issues.append(f"{lbl}.source_slug: must be kebab-case")
            continue
        if slug in slugs:
            issues.append(f"{lbl}.source_slug: duplicate {slug}")
        if prev_slug and slug <= prev_slug:
            issues.append(f"{lbl}: artifacts are not sorted by source_slug")
        prev_slug = slug
        slugs.add(slug)
        try:
            if not isinstance(captured_at, str) or date.fromisoformat(captured_at).isoformat() != captured_at:
                raise ValueError
        except ValueError:
            issues.append(f"{lbl}.captured_at: must be YYYY-MM-DD")
        if not isinstance(members, list) or not members:
            issues.append(f"{lbl}.files: must be a nonempty list")
            continue

        mpaths: list[str] = []
        for midx, m in enumerate(members):
            ml = f"{lbl}.files[{midx}]"
            if not isinstance(m, dict) or set(m) != FILE_FIELDS:
                issues.append(f"{ml}: fields differ from the file contract")
                continue
            path, size, digest = m["path"], m["size"], m["sha256"]
            if not isinstance(path, str) or not _safe_raw_path(path, buckets):
                issues.append(f"{ml}.path: unsafe or outside a selected raw bucket")
                continue
            if path in raw_paths:
                issues.append(f"{ml}.path: duplicate {path}")
            raw_paths.add(path)
            mpaths.append(path)
            actual = view.raw_digests.get(path) or ((len(view.files[path]), sha256_bytes(view.files[path])) if path in view.files else None)
            if require_raw_bytes and actual is None:
                issues.append(f"{path}: missing")
                continue
            size_ok = is_strict_int(size) and size >= 0  # type: ignore[operator]
            dig_ok = isinstance(digest, str) and bool(SHA256_RE.fullmatch(digest))
            if not size_ok:
                issues.append(f"{ml}.size: must be a nonnegative integer")
            if not dig_ok:
                issues.append(f"{ml}.sha256: must be lowercase SHA-256")
            if require_raw_bytes and actual is not None:
                if view.modes.get(path) not in {"100644", "100755"}:
                    issues.append(f"{path}: not a regular file")
                if size_ok and size != actual[0]:
                    issues.append(f"{ml}.size: does not match {path}")
                if dig_ok and digest != actual[1]:
                    issues.append(f"{ml}.sha256: does not match {path}")
        if mpaths != sorted(mpaths):
            issues.append(f"{lbl}.files: paths are not sorted")

        spath = f"wiki/sources/{slug}.md"
        sbytes = view.files.get(spath)
        if sbytes is None:
            issues.append(f"{spath}: missing")
        else:
            spaths, sissues = _source_raw_paths(sbytes, spath, set(mpaths), preparsed_sources.get(spath) if preparsed_sources else None)
            issues.extend(sissues)
            if spaths != set(mpaths):
                issues.append(f"{spath}: raw sources do not equal manifest files")
        parsed.append(art)

    if require_raw_bytes and not allow_missing_manifest:
        present = {p for p in (set(view.raw_digests) | {p for p in view.files if p.startswith("raw/")}) if not p.endswith("/.gitkeep") and p not in TRACKED_RAW_EXCEPTIONS}
        for p in sorted(present - raw_paths):
            issues.append(f"{p}: raw file is absent from {MANIFEST_PATH}")
    return parsed, tuple(dict.fromkeys(issues))


def _tracked_raw_issues(view: _RepositoryView) -> tuple[str, ...]:
    return tuple(f"{p}: raw source artifacts must not be tracked by Git" for p in sorted(set(view.files) | set(view.raw_digests)) if _is_forbidden_tracked_raw(p))


def history_tracked_raw_issues(
    repo_root: Path, trusted_base: str, target_ref: str = "HEAD", *, exclude_remotes: bool = False
) -> tuple[str, ...]:
    rhead = _git(repo_root, ("rev-parse", "--verify", f"{target_ref}^{{commit}}"))
    if rhead.returncode != 0:
        return (f"cannot resolve {target_ref} for tracked raw history check",)
    head_sha = rhead.stdout.decode("ascii").strip()
    base_cmd = ["log", "-m", "--diff-filter=d", "--pretty=format:", "-z", "--name-only"]
    if ZERO_BASE_RE.fullmatch(trusted_base) or not trusted_base:
        if exclude_remotes and _git(repo_root, ("for-each-ref", "--format=%(refname)", "refs/remotes")).stdout.strip():
            cmd = [*base_cmd, head_sha, "--not", "--remotes", "--", ":(icase)raw"]
        else:
            cmd = [*base_cmd, head_sha, "--", ":(icase)raw"]
    else:
        rbase = _git(repo_root, ("rev-parse", "--verify", f"{trusted_base}^{{commit}}"))
        if rbase.returncode != 0:
            return (f"cannot resolve trusted base {trusted_base!r} for tracked raw history check",)
        base_sha = rbase.stdout.decode("ascii").strip()
        if base_sha == head_sha:
            return ()
        cmd = [*base_cmd, f"{base_sha}..{head_sha}", "--", ":(icase)raw"]
    log = _git(repo_root, cmd)
    if log.returncode != 0:
        return ("cannot inspect Git commit range for tracked raw paths",)
    forbidden = {p for e in log.stdout.split(b"\0") if e and _is_forbidden_tracked_raw(p := e.decode("utf-8", errors="replace").lstrip("\r\n"))}
    return tuple(f"{p}: raw source artifacts must not be tracked by Git (found in commit history)" for p in sorted(forbidden))


def _validate_against_baseline(
    proposed: _RepositoryView, baseline: _RepositoryView, *,
    proposed_has_raw_bytes: bool, proposed_is_git_view: bool, baseline_is_git_view: bool,
    proposed_allow_legacy_paths: bool = False,
    baseline_allow_legacy_paths: bool = True,
    extra_issues: Sequence[str] = (),
    preparsed_sources: Mapping[str, tuple[str, list[str]]] | None = None,
) -> tuple[str, ...]:
    p_arts, p_issues = _validate_view(
        proposed, allow_missing_manifest=False, require_raw_bytes=proposed_has_raw_bytes,
        allow_legacy_paths=proposed_allow_legacy_paths, preparsed_sources=preparsed_sources,
    )
    non_raw_p = {k: v for k, v in proposed.files.items() if not k.casefold().startswith("raw/")}
    non_raw_b = {k: v for k, v in baseline.files.items() if not k.casefold().startswith("raw/")}
    if (
        non_raw_p == non_raw_b
        and not baseline.issues
        and (not baseline_is_git_view or not _tracked_raw_issues(baseline))
    ):
        return tuple(dict.fromkeys((*p_issues, *(_tracked_raw_issues(proposed) if proposed_is_git_view else ()), *extra_issues)))
    b_arts, b_issues = _validate_view(
        baseline, allow_missing_manifest=True, require_raw_bytes=False,
        allow_legacy_paths=baseline_allow_legacy_paths,
    )
    pmap = {a["source_slug"]: a for a in p_arts if isinstance(a, dict) and isinstance(a.get("source_slug"), str)}
    id_issues = [
        f"{a['source_slug']}: accepted raw artifact was {'deleted' if a['source_slug'] not in pmap else 'changed or rebound'}"
        for a in b_arts if isinstance(a, dict) and isinstance(a.get("source_slug"), str) and pmap.get(a["source_slug"]) != a
    ]
    tracking = (*(_tracked_raw_issues(proposed) if proposed_is_git_view else ()), *(_tracked_raw_issues(baseline) if baseline_is_git_view else ()), *extra_issues)
    return tuple(dict.fromkeys((*p_issues, *b_issues, *tracking, *id_issues)))


def validate_live_provenance(
    repo_root: Path, *, verify_bytes: bool = False,
    preloaded_sources: Mapping[str, bytes] | None = None,
    preparsed_sources: Mapping[str, tuple[str, list[str]]] | None = None,
) -> tuple[str, ...]:
    root = repo_root.resolve()
    try:
        return _validate_against_baseline(
            _live_view(root, verify_bytes=verify_bytes, preloaded_sources=preloaded_sources),
            _revision_view(root, "HEAD"),
            proposed_has_raw_bytes=True, proposed_is_git_view=False, baseline_is_git_view=True,
            preparsed_sources=preparsed_sources,
        )
    except (OSError, ValueError) as exc:
        return (f"provenance validation failed: {exc}",)


def validate_restored_provenance(repo_root: Path, *, preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None) -> tuple[str, ...]:
    try:
        return _validate_view(_live_view(repo_root.resolve(), verify_bytes=True, preverified_raw_digests=preverified_raw_digests), allow_missing_manifest=False, require_raw_bytes=True)[1]
    except (OSError, ValueError) as exc:
        return (f"restored provenance validation failed: {exc}",)


def _empty_prior_view(proposed: _RepositoryView) -> _RepositoryView:
    for rel in (RAW_BUCKETS_PATH, LEGACY_RAW_BUCKETS_PATH):
        if rel in proposed.files:
            return _RepositoryView({rel: proposed.files[rel]}, {rel: "100644"})
    return _RepositoryView({RAW_BUCKETS_PATH: b""}, {RAW_BUCKETS_PATH: "100644"})


def validate_staged_provenance(repo_root: Path) -> tuple[str, ...]:
    root = repo_root.resolve()
    try:
        cache: dict[str, bytes] = {}
        proposed = _index_view(root, blob_cache=cache)
        try:
            baseline = _revision_view(root, "HEAD", blob_cache=cache)
        except _GitRevisionUnavailableError:
            sym = _git(root, ("symbolic-ref", "--quiet", "HEAD"))
            if sym.returncode != 0 or _git(root, ("show-ref", "--verify", "--quiet", sym.stdout.decode("utf-8").strip())).returncode != 1:
                raise
            baseline = _empty_prior_view(proposed)
        return _validate_against_baseline(proposed, baseline, proposed_has_raw_bytes=False, proposed_is_git_view=True, baseline_is_git_view=True)
    except (OSError, ValueError) as exc:
        return (f"provenance validation failed: {exc}",)


def validate_ci_provenance(repo_root: Path, trusted_base: str) -> tuple[str, ...]:
    root = repo_root.resolve()
    try:
        if not trusted_base or trusted_base.startswith("-"):
            raise ValueError("an explicit trusted base is required")
        initial = bool(ZERO_BASE_RE.fullmatch(trusted_base))
        if not initial:
            if _git(root, ("merge-base", "--is-ancestor", trusted_base, "HEAD")).returncode != 0:
                return (f"trusted base {trusted_base!r} is not an ancestor of HEAD",)
        else:
            sh = _git(root, ("rev-parse", "--is-shallow-repository"))
            if sh.returncode != 0 or sh.stdout.decode("ascii", "replace").strip() == "true":
                raise ValueError("initial-push provenance requires complete non-shallow Git history")

        cache: dict[str, bytes] = {}
        views: dict[str, _RepositoryView] = {}
        def view(rev: str) -> _RepositoryView:
            if rev not in views:
                views[rev] = _revision_view(root, rev, blob_cache=cache)
            return views[rev]

        head = view("HEAD")
        baseline = _empty_prior_view(head) if initial else view(trusted_base)
        issues = list(_validate_against_baseline(
            head, baseline, proposed_has_raw_bytes=False, proposed_is_git_view=True, baseline_is_git_view=True,
            proposed_allow_legacy_paths=False, baseline_allow_legacy_paths=True,
            extra_issues=history_tracked_raw_issues(root, trusted_base),
        ))

        rev_proc = _git(root, ("rev-list", "--reverse", "--topo-order", "--parents", "HEAD" if initial else f"{trusted_base}..HEAD"))
        if rev_proc.returncode != 0:
            raise ValueError("introduced Git history is unreadable")
        validated: set[str] = set()
        if not initial and baseline.revision:
            _, base_view_issues = _validate_view(
                baseline, allow_missing_manifest=False, require_raw_bytes=False, allow_legacy_paths=True
            )
            if not base_view_issues and not _tracked_raw_issues(baseline):
                validated.add(baseline.revision)
        for line in rev_proc.stdout.decode("ascii").splitlines():
            parts = line.split()
            if not parts:
                continue
            commit, parents = parts[0], parts[1:]
            if not parents and not initial:
                raise ValueError("unexpected root commit inside an ancestral provenance range")
            proposed = view(commit)
            is_historical_non_head = commit != head.revision
            edges = [(p, view(p)) for p in parents] if parents else [(None, _empty_prior_view(proposed))]
            ok = True
            for psha, prior in edges:
                if (
                    initial
                    and MANIFEST_PATH not in proposed.files
                    and LEGACY_MANIFEST_PATH not in proposed.files
                    and MANIFEST_PATH not in prior.files
                    and LEGACY_MANIFEST_PATH not in prior.files
                ):
                    tr = _tracked_raw_issues(proposed)
                    if tr:
                        ok = False
                    issues.extend(f"{commit[:12]}: {i}" for i in tr)
                    continue
                if (
                    is_historical_non_head
                    and psha in validated
                    and proposed.files == prior.files
                    and proposed.modes == prior.modes
                    and not proposed.issues
                    and not prior.issues
                ):
                    continue
                e_issues = _validate_against_baseline(
                    proposed, prior, proposed_has_raw_bytes=False, proposed_is_git_view=True, baseline_is_git_view=True,
                    proposed_allow_legacy_paths=is_historical_non_head, baseline_allow_legacy_paths=True,
                )
                if e_issues:
                    ok = False
                issues.extend(f"{commit[:12]}: {i}" for i in e_issues)
            if ok and (MANIFEST_PATH in proposed.files or LEGACY_MANIFEST_PATH in proposed.files):
                validated.add(commit)
        return tuple(dict.fromkeys(issues))
    except (OSError, ValueError) as exc:
        return (f"provenance validation failed: {exc}",)


def _snapshot(view: _RepositoryView, baseline_rev: str | None) -> SourceProvenanceSnapshot:
    arts, errs = _parse_manifest(view, allow_missing=False)
    if errs:
        raise ValueError("; ".join(errs))
    closures = {
        str(a["source_slug"]): RawSourceClosure(
            str(a["source_slug"]), f"wiki/sources/{a['source_slug']}.md",
            sha256_bytes(view.files[f"wiki/sources/{a['source_slug']}.md"]),
            tuple(RawClosureFile(m["path"], m["size"], m["sha256"]) for m in a["files"]),  # type: ignore[index,union-attr]
        )
        for a in arts
    }
    return SourceProvenanceSnapshot(baseline_rev, sha256_bytes(view.files[MANIFEST_PATH]), MappingProxyType(closures))


def load_live_provenance_snapshot(repo_root: Path) -> SourceProvenanceSnapshot:
    root = repo_root.resolve()
    baseline, live = _revision_view(root, "HEAD"), _live_view(root)
    if issues := _validate_against_baseline(live, baseline, proposed_has_raw_bytes=True, proposed_is_git_view=False, baseline_is_git_view=True):
        raise ValueError("; ".join(issues))
    return _snapshot(live, baseline.revision)


def resolve_live_source_closure(repo_root: Path, source_slug: str) -> RawSourceClosure:
    return load_live_provenance_snapshot(repo_root).resolve_source_closure(source_slug)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate raw artifact provenance.")
    ap.add_argument("view", choices=("live", "staged", "pre-commit", "ci"))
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
        issues = (*(f"live: {i}" for i in validate_live_provenance(root, verify_bytes=args.verify_bytes)), *(f"staged: {i}" for i in validate_staged_provenance(root)))
    elif not args.trusted_base:
        ap.error("ci view requires --trusted-base")
    else:
        issues = validate_ci_provenance(root, args.trusted_base)
    for issue in issues:
        print(f"provenance: {issue}", file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
