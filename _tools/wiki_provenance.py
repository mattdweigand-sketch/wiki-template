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
from typing import Mapping, Optional, Sequence

from _durable_files import atomic_replace_bytes
from _repo_paths import RepoPathError, validate_repo_path_syntax
from _strict_json import DuplicateJsonKeyError, reject_duplicate_json_keys
from _wiki_parse import FrontmatterError, frontmatter_block, split_frontmatter
from wiki_lint_contract import RAW_REPO_TOKEN_RE
from wiki_lint_frontmatter import source_items


MANIFEST_PATH = "wiki/_state/raw-artifacts.json"
LEGACY_MANIFEST_PATH = "scripts/raw-artifacts.json"
RAW_BUCKETS_PATH = "_meta/raw-buckets.json"
LEGACY_RAW_BUCKETS_PATH = "scripts/raw-buckets.json"
STAT_CACHE_NAME = "wiki-raw-stat-cache.json"
MANIFEST_FIELDS = {"artifacts", "schema_version"}
ARTIFACT_FIELDS = {"captured_at", "files", "source_slug"}
FILE_FIELDS = {"path", "sha256", "size"}
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
TRACKED_RAW_EXCEPTIONS = frozenset({"raw/.gitkeep", "raw/README.md"})


class _GitRevisionUnavailableError(ValueError):
    """A revision cannot be resolved, unlike a resolved tree with unreadable blobs."""


@dataclass(frozen=True)
class _RepositoryView:
    files: Mapping[str, bytes]
    modes: Mapping[str, str]
    issues: tuple[str, ...] = ()
    revision: str | None = None
    raw_digests: Mapping[str, tuple[int, str]] = field(default_factory=dict)
    allow_legacy: bool = False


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
    """Source identities derived from one globally validated set of live bytes."""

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


def _strict_json(content: bytes, label: str) -> tuple[Optional[object], list[str]]:
    try:
        text = content.decode("utf-8")
        value = json.loads(text, object_pairs_hook=reject_duplicate_json_keys)
    except DuplicateJsonKeyError as exc:
        return None, [f"{label}: duplicate JSON key {exc.key!r}"]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, [f"{label}: invalid JSON: {exc}"]
    return value, []


def _git(repo_root: Path, arguments: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *arguments],
        cwd=repo_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _relevant_path(path: str) -> bool:
    return (
        path in {MANIFEST_PATH, LEGACY_MANIFEST_PATH, RAW_BUCKETS_PATH, LEGACY_RAW_BUCKETS_PATH}
        or path.startswith("wiki/sources/")
        or path.casefold().startswith("raw/")
    )


def _read_git_blobs(
    repo_root: Path,
    object_ids: Sequence[str],
    *,
    blob_cache: dict[str, bytes] | None = None,
) -> dict[str, bytes]:
    cache = {} if blob_cache is None else blob_cache
    pending = list(dict.fromkeys(oid for oid in object_ids if oid not in cache))
    if not pending:
        return cache
    result = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=repo_root,
        input=("\n".join(pending) + "\n").encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"Git blob {pending[0]} is unreadable")
    loaded: dict[str, bytes] = {}
    offset = 0
    for object_id in pending:
        header_end = result.stdout.find(b"\n", offset)
        header = result.stdout[offset:header_end].split(b" ")
        if (
            header_end < 0
            or len(header) != 3
            or header[:2] != [object_id.encode("ascii"), b"blob"]
            or not header[2].isdigit()
        ):
            raise ValueError(f"Git blob {object_id} is unreadable")
        size = int(header[2])
        start = header_end + 1
        end = start + size
        if end >= len(result.stdout) or result.stdout[end : end + 1] != b"\n":
            raise ValueError(f"Git blob {object_id} is unreadable")
        loaded[object_id] = result.stdout[start:end]
        offset = end + 1
    if offset != len(result.stdout):
        raise ValueError(f"Git blob {pending[-1]} is unreadable")
    cache.update(loaded)
    return cache


def _revision_view(
    repo_root: Path, revision: str, *, blob_cache: dict[str, bytes] | None = None
) -> _RepositoryView:
    resolved = _git(repo_root, ("rev-parse", "--verify", f"{revision}^{{commit}}"))
    if resolved.returncode != 0:
        raise _GitRevisionUnavailableError(f"Git revision {revision!r} is unavailable")
    resolved_revision = resolved.stdout.decode("ascii").strip()
    tree = _git(repo_root, ("ls-tree", "-r", "-z", "--full-tree", resolved_revision))
    if tree.returncode != 0:
        raise ValueError(f"Git tree {revision!r} is unreadable")
    objects: dict[str, str] = {}
    modes: dict[str, str] = {}
    issues: list[str] = []
    for raw_entry in tree.stdout.split(b"\0"):
        if not raw_entry:
            continue
        metadata, raw_path = raw_entry.split(b"\t", 1)
        mode, kind, object_id = metadata.decode("ascii").split(" ", 2)
        try:
            path = raw_path.decode("utf-8")
        except UnicodeDecodeError:
            issues.append("Git tree contains a non-UTF-8 path")
            continue
        if not _relevant_path(path):
            continue
        if kind != "blob" or mode not in {"100644", "100755"}:
            issues.append(f"{path}: not a regular Git file")
            continue
        objects[path] = object_id
        modes[path] = mode
    blobs = _read_git_blobs(repo_root, list(objects.values()), blob_cache=blob_cache)
    files = {path: blobs[object_id] for path, object_id in objects.items()}
    return _RepositoryView(files, modes, tuple(issues), resolved_revision)


def _index_view(
    repo_root: Path, *, blob_cache: dict[str, bytes] | None = None
) -> _RepositoryView:
    index = _git(repo_root, ("ls-files", "--stage", "-z"))
    if index.returncode != 0:
        raise ValueError("Git index is unreadable")
    objects: dict[str, str] = {}
    modes: dict[str, str] = {}
    issues: list[str] = []
    for raw_entry in index.stdout.split(b"\0"):
        if not raw_entry:
            continue
        metadata, raw_path = raw_entry.split(b"\t", 1)
        mode, object_id, stage = metadata.decode("ascii").split(" ", 2)
        try:
            path = raw_path.decode("utf-8")
        except UnicodeDecodeError:
            issues.append("Git index contains a non-UTF-8 path")
            continue
        if not _relevant_path(path):
            continue
        if stage != "0" or mode not in {"100644", "100755"}:
            issues.append(f"{path}: not a regular stage-zero Git file")
            continue
        objects[path] = object_id
        modes[path] = mode
    blobs = _read_git_blobs(repo_root, list(objects.values()), blob_cache=blob_cache)
    files = {path: blobs[object_id] for path, object_id in objects.items()}
    return _RepositoryView(files, modes, tuple(issues))


def _stat_cache_path(repo_root: Path) -> Path | None:
    git_dir = repo_root / ".git"
    if git_dir.is_dir() and not git_dir.is_symlink():
        return git_dir / STAT_CACHE_NAME
    return None


def _load_stat_cache(cache_path: Path | None) -> dict[str, list[object]]:
    if cache_path is None:
        return {}
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = payload.get("entries") if isinstance(payload, dict) else None
    return entries if isinstance(entries, dict) else {}


def _save_stat_cache(cache_path: Path | None, entries: dict[str, list[object]]) -> None:
    if cache_path is None:
        return
    try:
        data = (json.dumps({"entries": entries}, separators=(",", ":")) + "\n").encode("utf-8")
        atomic_replace_bytes(cache_path, data, mode=0o600)
    except OSError:
        pass


def _stream_raw_digest(path: Path, expected_meta: os.stat_result) -> tuple[int, str]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise OSError("not a single-link regular file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            size = os.fstat(fd).st_size
        if size != expected_meta.st_size:
            raise OSError("file size changed during hashing")
        return size, digest
    finally:
        os.close(fd)


def _live_view(
    repo_root: Path, *, verify_bytes: bool = False, allow_legacy: bool = False
) -> _RepositoryView:
    """Inspect live repo files, streaming raw/ SHA-256 digests without buffering 500MB in RAM."""
    files: dict[str, bytes] = {}
    modes: dict[str, str] = {}
    raw_digests: dict[str, tuple[int, str]] = {}
    issues: list[str] = []

    small_candidates = [
        repo_root / MANIFEST_PATH,
        repo_root / RAW_BUCKETS_PATH,
        repo_root / LEGACY_MANIFEST_PATH,
        repo_root / LEGACY_RAW_BUCKETS_PATH,
    ]
    source_root = repo_root / "wiki/sources"
    if source_root.is_dir() and not source_root.is_symlink():
        small_candidates.extend(sorted(source_root.glob("*.md")))

    for candidate in small_candidates:
        relative = candidate.relative_to(repo_root).as_posix()
        try:
            metadata = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            issues.append(f"{relative}: must be a regular file with one link")
            continue
        try:
            files[relative] = candidate.read_bytes()
        except OSError as exc:
            issues.append(f"{relative}: unreadable: {exc}")
            continue
        modes[relative] = "100755" if metadata.st_mode & stat.S_IXUSR else "100644"

    cache_path = None if verify_bytes else _stat_cache_path(repo_root)
    old_cache = _load_stat_cache(cache_path)
    new_cache: dict[str, list[object]] = {}
    cache_dirty = False

    raw_root = repo_root / "raw"
    if raw_root.is_dir() and not raw_root.is_symlink():
        raw_candidates: list[Path] = []
        for directory, folder_names, file_names in os.walk(raw_root, followlinks=False):
            folder_names.sort()
            file_names.sort()
            for folder_name in list(folder_names):
                folder = Path(directory) / folder_name
                if folder.is_symlink():
                    issues.append(f"{folder.relative_to(repo_root).as_posix()}: symlink is unsafe")
                    folder_names.remove(folder_name)
            raw_candidates.extend(Path(directory) / name for name in file_names)

        for candidate in raw_candidates:
            relative = candidate.relative_to(repo_root).as_posix()
            try:
                metadata = candidate.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                issues.append(f"{relative}: must be a regular file with one link")
                continue
            modes[relative] = "100755" if metadata.st_mode & stat.S_IXUSR else "100644"
            sig = [
                metadata.st_dev,
                metadata.st_ino,
                metadata.st_size,
                metadata.st_mtime_ns,
                metadata.st_ctime_ns,
            ]
            cached = old_cache.get(relative)
            if (
                not verify_bytes
                and isinstance(cached, list)
                and len(cached) == 6
                and cached[:5] == sig
                and isinstance(cached[5], str)
                and SHA256_RE.fullmatch(cached[5])
            ):
                raw_digests[relative] = (metadata.st_size, cached[5])
                new_cache[relative] = cached
            else:
                try:
                    size, digest = _stream_raw_digest(candidate, metadata)
                except OSError as exc:
                    issues.append(f"{relative}: unreadable: {exc}")
                    continue
                raw_digests[relative] = (size, digest)
                new_cache[relative] = [*sig, digest]
                cache_dirty = True

    if cache_path is not None and (cache_dirty or set(new_cache) != set(old_cache)):
        _save_stat_cache(cache_path, new_cache)

    return _RepositoryView(files, modes, tuple(issues), None, raw_digests, allow_legacy=allow_legacy)


def _select_view_registry(
    view: _RepositoryView,
    canonical: str,
    legacy: str,
    *,
    allow_legacy_paths: bool = False,
) -> tuple[str, bytes | None, list[str]]:
    can_fallback = allow_legacy_paths or view.allow_legacy
    if canonical in view.files and legacy in view.files:
        return canonical, None, [f"{canonical}: ambiguous duplicate with legacy {legacy}"]
    if legacy in view.files and not can_fallback:
        return legacy, None, [f"{legacy}: retired legacy registry path; move to {canonical}"]
    if canonical in view.files:
        return canonical, view.files[canonical], []
    if can_fallback and legacy in view.files:
        return legacy, view.files[legacy], []
    return canonical, None, []


def _selected_raw_buckets(
    view: _RepositoryView, *, allow_legacy_paths: bool = False
) -> tuple[set[str], list[str]]:
    label, content, dup_issues = _select_view_registry(
        view, RAW_BUCKETS_PATH, LEGACY_RAW_BUCKETS_PATH, allow_legacy_paths=allow_legacy_paths
    )
    if dup_issues:
        return set(), dup_issues
    if content is None:
        return set(), [f"{label}: missing"]
    value, issues = _strict_json(content, label)
    if issues:
        return set(), issues
    if not isinstance(value, dict) or not isinstance(value.get("buckets"), dict):
        return set(), [f"{label}: missing buckets object"]
    buckets = value["buckets"]
    if not all(isinstance(key, str) for key in buckets):
        return set(), [f"{label}: bucket names must be strings"]
    return set(buckets), []


def _safe_raw_path(path: str, buckets: set[str]) -> bool:
    try:
        canonical = validate_repo_path_syntax(path, allowed_prefixes=("raw",))
    except RepoPathError:
        return False
    pure = PurePosixPath(canonical)
    return len(pure.parts) >= 3 and pure.parts[1] in buckets


def _parse_manifest(
    view: _RepositoryView, *, allow_missing: bool, allow_legacy_paths: bool = False
) -> tuple[list[dict[str, object]], list[str]]:
    label, content, dup_issues = _select_view_registry(
        view, MANIFEST_PATH, LEGACY_MANIFEST_PATH, allow_legacy_paths=allow_legacy_paths
    )
    if dup_issues:
        return [], dup_issues
    if content is None:
        if allow_missing:
            return [], []
        return [], [f"{label}: missing"]
    value, issues = _strict_json(content, label)
    if issues:
        return [], issues
    canonical = (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        + b"\n"
    )
    if content != canonical:
        issues.append(f"{label}: JSON is not canonical")
    if not isinstance(value, dict) or set(value) != MANIFEST_FIELDS:
        return [], issues + [f"{label}: fields must be artifacts and schema_version"]
    if value.get("schema_version") != 1 or isinstance(value.get("schema_version"), bool):
        issues.append(f"{label}: schema_version must be integer 1")
    artifacts = value.get("artifacts")
    if not isinstance(artifacts, list):
        return [], issues + [f"{label}: artifacts must be a list"]
    return artifacts, issues


def _source_raw_paths(
    content: bytes,
    source_path: str,
    available_raw_paths: set[str],
) -> tuple[set[str], list[str]]:
    try:
        text = content.decode("utf-8")
        fields, _body = split_frontmatter(text)
        block = frontmatter_block(text)
    except (UnicodeDecodeError, FrontmatterError) as exc:
        return set(), [f"{source_path}: invalid frontmatter: {exc}"]
    if fields is None or fields.get("type", "").strip("\"'") != "source":
        return set(), [f"{source_path}: type must be source"]
    paths: set[str] = set()
    issues: list[str] = []
    for item in source_items(block):
        cleaned = re.sub(r"https?://\S+", "", item)
        matches = (
            [item.rstrip(".,:")]
            if item.startswith("raw/")
            else [match.group(0).rstrip(".,:") for match in RAW_REPO_TOKEN_RE.finditer(cleaned)]
        )
        if "raw/" in cleaned and not matches:
            issues.append(f"{source_path}: unsafe raw path in sources")
        for match in matches:
            prefix = match.rstrip("/") + "/"
            descendants = {
                candidate for candidate in available_raw_paths if candidate.startswith(prefix)
            }
            if match.endswith("/") or descendants:
                if not descendants:
                    issues.append(f"{source_path}: raw directory has no files: {match}")
                paths.update(descendants)
            else:
                paths.add(match)
    return paths, issues


def _raw_file_identity(view: _RepositoryView, path: str) -> tuple[int, str] | None:
    if path in view.raw_digests:
        return view.raw_digests[path]
    content = view.files.get(path)
    if content is not None:
        return len(content), hashlib.sha256(content).hexdigest()
    return None


def _present_raw_paths(view: _RepositoryView) -> set[str]:
    all_raw = set(view.raw_digests) | {p for p in view.files if p.startswith("raw/")}
    return {
        path
        for path in all_raw
        if not path.endswith("/.gitkeep") and path not in TRACKED_RAW_EXCEPTIONS
    }


def _validate_view(
    view: _RepositoryView,
    *,
    allow_missing_manifest: bool,
    require_raw_bytes: bool,
    allow_legacy_paths: bool = False,
) -> tuple[list[dict[str, object]], tuple[str, ...]]:
    issues = list(view.issues)
    buckets, bucket_issues = _selected_raw_buckets(view, allow_legacy_paths=allow_legacy_paths)
    issues.extend(bucket_issues)
    artifacts, manifest_issues = _parse_manifest(
        view, allow_missing=allow_missing_manifest, allow_legacy_paths=allow_legacy_paths
    )
    issues.extend(manifest_issues)
    source_slugs: set[str] = set()
    raw_paths: set[str] = set()
    previous_slug = ""
    parsed: list[dict[str, object]] = []
    for index, artifact in enumerate(artifacts):
        label = f"artifacts[{index}]"
        if not isinstance(artifact, dict) or set(artifact) != ARTIFACT_FIELDS:
            issues.append(f"{label}: fields differ from the manifest contract")
            continue
        source_slug = artifact.get("source_slug")
        captured_at = artifact.get("captured_at")
        members = artifact.get("files")
        if not isinstance(source_slug, str) or not SLUG_RE.fullmatch(source_slug):
            issues.append(f"{label}.source_slug: must be kebab-case")
            continue
        if source_slug in source_slugs:
            issues.append(f"{label}.source_slug: duplicate {source_slug}")
        if previous_slug and source_slug <= previous_slug:
            issues.append(f"{label}: artifacts are not sorted by source_slug")
        previous_slug = source_slug
        source_slugs.add(source_slug)
        try:
            if not isinstance(captured_at, str) or date.fromisoformat(captured_at).isoformat() != captured_at:
                raise ValueError
        except ValueError:
            issues.append(f"{label}.captured_at: must be YYYY-MM-DD")
        if not isinstance(members, list) or not members:
            issues.append(f"{label}.files: must be a nonempty list")
            continue
        member_paths: list[str] = []
        for member_index, member in enumerate(members):
            member_label = f"{label}.files[{member_index}]"
            if not isinstance(member, dict) or set(member) != FILE_FIELDS:
                issues.append(f"{member_label}: fields differ from the file contract")
                continue
            path = member.get("path")
            size = member.get("size")
            digest = member.get("sha256")
            if not isinstance(path, str) or not _safe_raw_path(path, buckets):
                issues.append(f"{member_label}.path: unsafe or outside a selected raw bucket")
                continue
            if path in raw_paths:
                issues.append(f"{member_label}.path: duplicate {path}")
            raw_paths.add(path)
            member_paths.append(path)
            actual_raw = _raw_file_identity(view, path)
            if require_raw_bytes and actual_raw is None:
                issues.append(f"{path}: missing")
                continue
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                issues.append(f"{member_label}.size: must be a nonnegative integer")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                issues.append(f"{member_label}.sha256: must be lowercase SHA-256")
            if require_raw_bytes and actual_raw is not None:
                actual_size, actual_digest = actual_raw
                if view.modes.get(path) not in {"100644", "100755"}:
                    issues.append(f"{path}: not a regular file")
                if isinstance(size, int) and not isinstance(size, bool) and size != actual_size:
                    issues.append(f"{member_label}.size: does not match {path}")
                if isinstance(digest, str) and SHA256_RE.fullmatch(digest) and digest != actual_digest:
                    issues.append(f"{member_label}.sha256: does not match {path}")
        if member_paths != sorted(member_paths):
            issues.append(f"{label}.files: paths are not sorted")
        source_path = f"wiki/sources/{source_slug}.md"
        source_content = view.files.get(source_path)
        if source_content is None:
            issues.append(f"{source_path}: missing")
        else:
            source_paths, source_issues = _source_raw_paths(
                source_content, source_path, set(member_paths)
            )
            issues.extend(source_issues)
            if source_paths != set(member_paths):
                issues.append(f"{source_path}: raw sources do not equal manifest files")
        parsed.append(artifact)
    present_raw = _present_raw_paths(view)
    if require_raw_bytes and not allow_missing_manifest:
        for path in sorted(present_raw - raw_paths):
            issues.append(f"{path}: raw file is absent from {MANIFEST_PATH}")
    return parsed, tuple(dict.fromkeys(issues))


def _tracked_raw_issues(view: _RepositoryView) -> tuple[str, ...]:
    tracked = set(view.files) | set(view.raw_digests)
    return tuple(
        f"{path}: raw source artifacts must not be tracked by Git"
        for path in sorted(tracked)
        if path.casefold().startswith("raw/")
        and path not in TRACKED_RAW_EXCEPTIONS
        and not path.endswith("/.gitkeep")
    )


ZERO_BASE_RE = re.compile(r"0{40,64}\Z")


def _history_tracked_raw_issues(repo_root: Path, trusted_base: str) -> tuple[str, ...]:
    """Detect any private raw/ file committed anywhere in trusted_base..HEAD (even if later git-rm'd)."""
    resolved_head = _git(repo_root, ("rev-parse", "--verify", "HEAD^{commit}"))
    if resolved_head.returncode != 0:
        return ("cannot resolve HEAD for tracked raw history check",)
    head_sha = resolved_head.stdout.decode("ascii").strip()
    if ZERO_BASE_RE.fullmatch(trusted_base):
        rev_range = "HEAD"
    else:
        resolved_base = _git(repo_root, ("rev-parse", "--verify", f"{trusted_base}^{{commit}}"))
        if resolved_base.returncode != 0:
            return (f"cannot resolve trusted base {trusted_base!r} for tracked raw history check",)
        base_sha = resolved_base.stdout.decode("ascii").strip()
        if base_sha == head_sha:
            return ()
        rev_range = f"{base_sha}..HEAD"
    log = _git(
        repo_root,
        ("log", "-m", "--diff-filter=d", "--pretty=format:", "-z", "--name-only", rev_range, "--", ":(icase)raw"),
    )
    if log.returncode != 0:
        return ("cannot inspect Git commit range for tracked raw paths",)
    forbidden: set[str] = set()
    for raw_entry in log.stdout.split(b"\0"):
        if not raw_entry:
            continue
        path = raw_entry.decode("utf-8", errors="replace").lstrip("\r\n")
        if (
            path.casefold().startswith("raw/")
            and path not in TRACKED_RAW_EXCEPTIONS
            and not path.endswith("/.gitkeep")
        ):
            forbidden.add(path)
    return tuple(
        f"{path}: raw source artifacts must not be tracked by Git (found in commit history)"
        for path in sorted(forbidden)
    )


def _accepted_identity_issues(
    baseline_artifacts: list[dict[str, object]],
    proposed_artifacts: list[dict[str, object]],
) -> tuple[str, ...]:
    proposed = {
        artifact["source_slug"]: artifact
        for artifact in proposed_artifacts
        if isinstance(artifact, dict) and isinstance(artifact.get("source_slug"), str)
    }
    issues: list[str] = []
    for accepted in baseline_artifacts:
        if not isinstance(accepted, dict) or not isinstance(accepted.get("source_slug"), str):
            continue
        slug = accepted["source_slug"]
        if slug not in proposed:
            issues.append(f"{slug}: accepted raw artifact was deleted")
        elif proposed[slug] != accepted:
            issues.append(f"{slug}: accepted raw artifact was changed or rebound")
    return tuple(issues)


def _validate_against_baseline(
    proposed: _RepositoryView,
    baseline: _RepositoryView,
    *,
    proposed_has_raw_bytes: bool,
    baseline_has_raw_bytes: bool,
    proposed_is_git_view: bool,
    baseline_is_git_view: bool,
    proposed_allow_legacy_paths: bool = False,
    baseline_allow_legacy_paths: bool = True,
    extra_issues: Sequence[str] = (),
) -> tuple[str, ...]:
    proposed_artifacts, proposed_issues = _validate_view(
        proposed,
        allow_missing_manifest=False,
        require_raw_bytes=proposed_has_raw_bytes,
        allow_legacy_paths=proposed_allow_legacy_paths,
    )
    baseline_artifacts, baseline_issues = _validate_view(
        baseline,
        allow_missing_manifest=True,
        require_raw_bytes=baseline_has_raw_bytes,
        allow_legacy_paths=baseline_allow_legacy_paths,
    )
    tracking_issues = (
        *(_tracked_raw_issues(proposed) if proposed_is_git_view else ()),
        *(_tracked_raw_issues(baseline) if baseline_is_git_view else ()),
        *extra_issues,
    )
    return tuple(
        dict.fromkeys(
            (
                *proposed_issues,
                *baseline_issues,
                *tracking_issues,
                *_accepted_identity_issues(baseline_artifacts, proposed_artifacts),
            )
        )
    )


def validate_live_provenance(
    repo_root: Path, *, verify_bytes: bool = False
) -> tuple[str, ...]:
    """Validate live raw identities against current HEAD."""
    root = repo_root.resolve()
    try:
        return _validate_against_baseline(
            _live_view(root, verify_bytes=verify_bytes),
            _revision_view(root, "HEAD"),
            proposed_has_raw_bytes=True,
            baseline_has_raw_bytes=False,
            proposed_is_git_view=False,
            baseline_is_git_view=True,
        )
    except (OSError, ValueError) as exc:
        return (f"provenance validation failed: {exc}",)


def validate_restored_provenance(repo_root: Path) -> tuple[str, ...]:
    """Validate one restored tree's complete raw/source closure without Git history."""
    try:
        _artifacts, issues = _validate_view(
            _live_view(repo_root.resolve(), verify_bytes=True, allow_legacy=True),
            allow_missing_manifest=False,
            require_raw_bytes=True,
            allow_legacy_paths=True,
        )
        return issues
    except (OSError, ValueError) as exc:
        return (f"restored provenance validation failed: {exc}",)


def _empty_prior_view(proposed: _RepositoryView) -> _RepositoryView:
    if RAW_BUCKETS_PATH in proposed.files or LEGACY_RAW_BUCKETS_PATH not in proposed.files:
        return _RepositoryView(
            {RAW_BUCKETS_PATH: proposed.files.get(RAW_BUCKETS_PATH, b"")},
            {RAW_BUCKETS_PATH: "100644"},
        )
    return _RepositoryView(
        {LEGACY_RAW_BUCKETS_PATH: proposed.files[LEGACY_RAW_BUCKETS_PATH]},
        {LEGACY_RAW_BUCKETS_PATH: "100644"},
        allow_legacy=True,
    )


def validate_staged_provenance(repo_root: Path) -> tuple[str, ...]:
    """Validate index-only raw identities against current HEAD."""
    root = repo_root.resolve()
    try:
        blob_cache: dict[str, bytes] = {}
        proposed = _index_view(root, blob_cache=blob_cache)
        try:
            baseline = _revision_view(root, "HEAD", blob_cache=blob_cache)
        except _GitRevisionUnavailableError:
            symbolic_head = _git(root, ("symbolic-ref", "--quiet", "HEAD"))
            if symbolic_head.returncode != 0:
                raise
            head_ref = symbolic_head.stdout.decode("utf-8").strip()
            if _git(root, ("show-ref", "--verify", "--quiet", head_ref)).returncode != 1:
                raise
            baseline = _empty_prior_view(proposed)
        return _validate_against_baseline(
            proposed,
            baseline,
            proposed_has_raw_bytes=False,
            baseline_has_raw_bytes=False,
            proposed_is_git_view=True,
            baseline_is_git_view=True,
        )
    except (OSError, ValueError) as exc:
        return (f"provenance validation failed: {exc}",)


def validate_ci_provenance(repo_root: Path, trusted_base: str) -> tuple[str, ...]:
    """Validate HEAD and every introduced parent edge in trusted_base..HEAD (or all of HEAD for 0*40)."""
    root = repo_root.resolve()
    try:
        if not trusted_base or trusted_base.startswith("-"):
            raise ValueError("an explicit trusted base is required")
        initial_push = bool(ZERO_BASE_RE.fullmatch(trusted_base))
        if not initial_push:
            ancestry = _git(root, ("merge-base", "--is-ancestor", trusted_base, "HEAD"))
            if ancestry.returncode != 0:
                return (f"trusted base {trusted_base!r} is not an ancestor of HEAD",)
        else:
            shallow = _git(root, ("rev-parse", "--is-shallow-repository"))
            if shallow.returncode != 0 or shallow.stdout.decode("ascii", "replace").strip() == "true":
                raise ValueError("initial-push provenance requires complete non-shallow Git history")

        blob_cache: dict[str, bytes] = {}
        views: dict[str, _RepositoryView] = {}

        def view(revision: str) -> _RepositoryView:
            if revision not in views:
                views[revision] = _revision_view(root, revision, blob_cache=blob_cache)
            return views[revision]

        def empty_prior(proposed: _RepositoryView) -> _RepositoryView:
            return _empty_prior_view(proposed)

        head = view("HEAD")
        baseline = empty_prior(head) if initial_push else view(trusted_base)
        history_issues = _history_tracked_raw_issues(root, trusted_base)
        issues = list(
            _validate_against_baseline(
                head,
                baseline,
                proposed_has_raw_bytes=False,
                baseline_has_raw_bytes=False,
                proposed_is_git_view=True,
                baseline_is_git_view=True,
                extra_issues=history_issues,
            )
        )

        rev_range = "HEAD" if initial_push else f"{trusted_base}..HEAD"
        revisions = _git(root, ("rev-list", "--reverse", "--topo-order", rev_range))
        if revisions.returncode != 0:
            raise ValueError("introduced Git history is unreadable")
        validated_commits: set[str] = set()
        if not initial_push:
            _base_artifacts, base_view_issues = _validate_view(
                baseline,
                allow_missing_manifest=False,
                require_raw_bytes=False,
                allow_legacy_paths=True,
            )
            if not base_view_issues and not _tracked_raw_issues(baseline):
                resolved_base = _git(root, ("rev-parse", "--verify", f"{trusted_base}^{{commit}}"))
                if resolved_base.returncode == 0:
                    validated_commits.add(resolved_base.stdout.decode("ascii", "replace").strip())
        for commit in revisions.stdout.decode("ascii").splitlines():
            if not commit:
                continue
            raw_commit = _git(root, ("cat-file", "-p", commit))
            if raw_commit.returncode != 0:
                raise ValueError(f"Git commit {commit} is unreadable")
            header = raw_commit.stdout.decode("utf-8", "replace").split("\n\n", 1)[0]
            parents = [
                line.split()[1]
                for line in header.splitlines()
                if line.startswith("parent ")
            ]
            if not parents and not initial_push:
                raise ValueError("unexpected root commit inside an ancestral provenance range")
            proposed = view(commit)
            is_historical_non_head = commit != head.revision
            parent_edges = (
                [(parent, view(parent)) for parent in parents]
                if parents
                else [(None, empty_prior(proposed))]
            )
            commit_ok = True
            for parent_sha, prior in parent_edges:
                if (
                    initial_push
                    and MANIFEST_PATH not in proposed.files
                    and LEGACY_MANIFEST_PATH not in proposed.files
                    and MANIFEST_PATH not in prior.files
                    and LEGACY_MANIFEST_PATH not in prior.files
                ):
                    # Historical template commits prior to raw-artifacts.json introduction:
                    # still enforce zero tracked raw files on every commit.
                    tracked_issues = _tracked_raw_issues(proposed)
                    if tracked_issues:
                        commit_ok = False
                    issues.extend(f"{commit[:12]}: {issue}" for issue in tracked_issues)
                    continue
                if (
                    parent_sha in validated_commits
                    and proposed.files == prior.files
                    and proposed.modes == prior.modes
                    and not proposed.issues
                    and not prior.issues
                ):
                    continue
                edge_issues = _validate_against_baseline(
                    proposed,
                    prior,
                    proposed_has_raw_bytes=False,
                    baseline_has_raw_bytes=False,
                    proposed_is_git_view=True,
                    baseline_is_git_view=True,
                    proposed_allow_legacy_paths=is_historical_non_head,
                    baseline_allow_legacy_paths=True,
                )
                if edge_issues:
                    commit_ok = False
                issues.extend(f"{commit[:12]}: {issue}" for issue in edge_issues)
            if commit_ok and (
                MANIFEST_PATH in proposed.files or LEGACY_MANIFEST_PATH in proposed.files
            ):
                validated_commits.add(commit)
        return tuple(dict.fromkeys(issues))
    except (OSError, ValueError) as exc:
        return (f"provenance validation failed: {exc}",)


def _source_provenance_snapshot(
    view: _RepositoryView, baseline_revision: str | None, *, allow_legacy_paths: bool = False
) -> SourceProvenanceSnapshot:
    artifacts, manifest_issues = _parse_manifest(
        view, allow_missing=False, allow_legacy_paths=allow_legacy_paths
    )
    if manifest_issues:
        raise ValueError("; ".join(manifest_issues))
    closures: dict[str, RawSourceClosure] = {}
    for artifact in artifacts:
        source_slug = str(artifact["source_slug"])
        source_path = f"wiki/sources/{source_slug}.md"
        closures[source_slug] = RawSourceClosure(
            source_slug=source_slug,
            source_path=source_path,
            source_sha256=hashlib.sha256(view.files[source_path]).hexdigest(),
            files=tuple(
                RawClosureFile(path=member["path"], size=member["size"], sha256=member["sha256"])
                for member in artifact["files"]  # type: ignore[union-attr]
            ),
        )
    _label, manifest_bytes, _dup = _select_view_registry(
        view, MANIFEST_PATH, LEGACY_MANIFEST_PATH, allow_legacy_paths=allow_legacy_paths
    )
    assert manifest_bytes is not None
    return SourceProvenanceSnapshot(
        baseline_revision=baseline_revision,
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        source_closures=MappingProxyType(closures),
    )


def load_live_provenance_snapshot(repo_root: Path) -> SourceProvenanceSnapshot:
    """Validate all live identities once against current HEAD."""
    root = repo_root.resolve()
    baseline = _revision_view(root, "HEAD")
    live = _live_view(root)
    issues = _validate_against_baseline(
        live,
        baseline,
        proposed_has_raw_bytes=True,
        baseline_has_raw_bytes=False,
        proposed_is_git_view=False,
        baseline_is_git_view=True,
    )
    if issues:
        raise ValueError("; ".join(issues))
    return _source_provenance_snapshot(live, baseline.revision)


def resolve_live_source_closure(repo_root: Path, source_slug: str) -> RawSourceClosure:
    """Validate live provenance against HEAD and resolve one source page's raw closure."""
    return load_live_provenance_snapshot(repo_root).resolve_source_closure(source_slug)


def resolve_restored_source_closure(repo_root: Path, source_slug: str) -> RawSourceClosure:
    """Validate offline provenance without Git and resolve one source page's raw closure."""
    live = _live_view(repo_root.resolve(), verify_bytes=True, allow_legacy=True)
    _artifacts, issues = _validate_view(
        live,
        allow_missing_manifest=False,
        require_raw_bytes=True,
        allow_legacy_paths=True,
    )
    if issues:
        raise ValueError("; ".join(issues))
    return _source_provenance_snapshot(live, None, allow_legacy_paths=True).resolve_source_closure(source_slug)


def build_backfill_manifest(repo_root: Path) -> tuple[dict[str, object] | None, tuple[str, ...]]:
    """Build a manifest only when source frontmatter proves one owner per raw file."""
    root = repo_root.resolve()
    view = _live_view(root, verify_bytes=True)
    issues = list(view.issues)
    _buckets, bucket_issues = _selected_raw_buckets(view)
    issues.extend(bucket_issues)
    present_raw = _present_raw_paths(view)
    owners: dict[str, list[str]] = {}
    source_records: dict[str, tuple[str, set[str]]] = {}
    for source_path in sorted(path for path in view.files if path.startswith("wiki/sources/")):
        slug = Path(source_path).stem
        content = view.files[source_path]
        raw_paths, source_issues = _source_raw_paths(content, source_path, present_raw)
        issues.extend(source_issues)
        if not raw_paths:
            continue
        for path in sorted(raw_paths - present_raw):
            issues.append(f"{source_path}: referenced raw file is missing: {path}")
        try:
            fields, _body = split_frontmatter(content.decode("utf-8"))
        except (UnicodeDecodeError, FrontmatterError) as exc:
            issues.append(f"{source_path}: invalid frontmatter: {exc}")
            continue
        created = fields.get("created", "").strip("\"'") if fields else ""
        try:
            if date.fromisoformat(created).isoformat() != created:
                raise ValueError
        except ValueError:
            issues.append(f"{source_path}: created must be YYYY-MM-DD")
            continue
        usable = raw_paths & present_raw
        source_records[slug] = (created, usable)
        for path in usable:
            owners.setdefault(path, []).append(slug)
    for path in sorted(present_raw - set(owners)):
        issues.append(f"{path}: raw file has no source-page owner")
    for path, slugs in sorted(owners.items()):
        if len(slugs) != 1:
            issues.append(f"{path}: raw file has multiple source-page owners: {sorted(slugs)}")
    if issues:
        return None, tuple(dict.fromkeys(issues))
    artifacts: list[dict[str, object]] = []
    for slug in sorted(source_records):
        captured_at, raw_paths = source_records[slug]
        if not raw_paths:
            continue
        files_entry = []
        for path in sorted(raw_paths):
            ident = _raw_file_identity(view, path)
            assert ident is not None
            files_entry.append({"path": path, "sha256": ident[1], "size": ident[0]})
        artifacts.append({"captured_at": captured_at, "files": files_entry, "source_slug": slug})
    return {"artifacts": artifacts, "schema_version": 1}, ()


def write_backfill_manifest(repo_root: Path) -> tuple[int, int]:
    """Install one canonical manifest after an ambiguity-free backfill."""
    root = repo_root.resolve()
    manifest, issues = build_backfill_manifest(root)
    if issues or manifest is None:
        raise ValueError("; ".join(issues))
    payload = (
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        + b"\n"
    )
    target = root / MANIFEST_PATH
    expected = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
    atomic_replace_bytes(target, payload, mode=0o644, expected_sha256=expected)
    artifacts = manifest["artifacts"]
    assert isinstance(artifacts, list)
    return len(artifacts), sum(len(item["files"]) for item in artifacts)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Validate raw artifact provenance.")
    ap.add_argument("view", choices=("live", "staged", "pre-commit", "ci", "backfill"))
    ap.add_argument("--repo-root", type=Path, default=None)
    ap.add_argument("--trusted-base")
    ap.add_argument("--write", action="store_true")
    ap.add_argument(
        "--verify-bytes",
        action="store_true",
        help="Force full raw-byte SHA-256 streaming instead of using the git-dir stat cache.",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    root = (args.repo_root or Path.cwd()).resolve()
    if args.view == "backfill":
        try:
            if args.write:
                artifact_count, file_count = write_backfill_manifest(root)
                print(
                    f"provenance backfill wrote {artifact_count} source records for {file_count} raw files"
                )
                return 0
            manifest, issues = build_backfill_manifest(root)
            if not issues and manifest is not None:
                artifacts = manifest["artifacts"]
                assert isinstance(artifacts, list)
                print(
                    "provenance backfill ready: "
                    f"{len(artifacts)} source records, "
                    f"{sum(len(item['files']) for item in artifacts)} raw files"
                )
                return 0
        except (OSError, ValueError) as exc:
            issues = (f"provenance backfill failed: {exc}",)
    elif args.view == "live":
        issues = validate_live_provenance(root, verify_bytes=args.verify_bytes)
    elif args.view == "staged":
        issues = validate_staged_provenance(root)
    elif args.view == "pre-commit":
        live_issues = tuple(
            f"live: {issue}" for issue in validate_live_provenance(root, verify_bytes=args.verify_bytes)
        )
        staged_issues = tuple(
            f"staged: {issue}" for issue in validate_staged_provenance(root)
        )
        issues = (*live_issues, *staged_issues)
    elif not args.trusted_base:
        parser().error("ci view requires --trusted-base")
    else:
        issues = validate_ci_provenance(root, args.trusted_base)
    for issue in issues:
        print(f"provenance: {issue}", file=sys.stderr)
    return 1 if issues else 0


__all__ = [
    "MANIFEST_PATH",
    "RawClosureFile",
    "RawSourceClosure",
    "SourceProvenanceSnapshot",
    "TRACKED_RAW_EXCEPTIONS",
    "build_backfill_manifest",
    "load_live_provenance_snapshot",
    "resolve_live_source_closure",
    "resolve_restored_source_closure",
    "validate_ci_provenance",
    "validate_live_provenance",
    "validate_restored_provenance",
    "validate_staged_provenance",
    "write_backfill_manifest",
]


if __name__ == "__main__":
    raise SystemExit(main())
