#!/usr/bin/env python3
"""Strict repository-relative path validation shared by wiki tooling."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Iterable, Literal

PathMode = Literal["existing_file", "may_create_file"]
EXISTING_FILE: PathMode = "existing_file"
MAY_CREATE_FILE: PathMode = "may_create_file"
REGISTRIES_REL_DIR = Path("_meta")

URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
HTTP_URL_RE = re.compile(r"https?://[^\s\])}>\"']+", re.IGNORECASE)


class RepoPathError(ValueError):
    """A repository path failed lexical, scope, or filesystem validation."""


def is_http_url(value: object) -> bool:
    return isinstance(value, str) and HTTP_URL_RE.fullmatch(value) is not None


def _canonical_root(root: Path) -> Path:
    try:
        resolved = Path(root).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RepoPathError(f"repository root is not readable: {root}") from exc
    if not resolved.is_dir():
        raise RepoPathError(f"repository root is not a directory: {root}")
    return resolved


def validate_raw_repo_path(value: object) -> str:
    """Validate canonical POSIX repo-relative path syntax (no scope or FS check)."""
    if not isinstance(value, str) or not value:
        raise RepoPathError("path must be a nonempty string")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise RepoPathError("path must encode as UTF-8") from exc
    if "\x00" in value or "\\" in value or value.startswith("/") or URI_SCHEME_RE.match(value):
        raise RepoPathError(f"path is not a canonical POSIX repository-relative path: {value!r}")
    parts = value.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        raise RepoPathError(f"path must not contain empty, '.', or '..' components: {value!r}")
    if PurePosixPath(value).as_posix() != value:
        raise RepoPathError(f"path must be canonical POSIX repository-relative form: {value!r}")
    return value


def _validated_scopes(
    allowed_prefixes: Iterable[str], allowed_root_files: Iterable[str]
) -> tuple[tuple[str, ...], frozenset[str]]:
    prefixes: list[str] = []
    for prefix in allowed_prefixes:
        canon = validate_raw_repo_path(prefix)
        if canon in prefixes:
            raise RepoPathError(f"duplicate allowed prefix: {canon}")
        prefixes.append(canon)
    return tuple(prefixes), frozenset(validate_raw_repo_path(p) for p in allowed_root_files)


def _lexical_scope(value: str, prefixes: tuple[str, ...], root_files: frozenset[str]) -> str | None:
    if value in root_files:
        return None
    for prefix in prefixes:
        if value.startswith(prefix + "/"):
            return prefix
    raise RepoPathError(f"path is outside allowed repository roots: {value}")


def validate_repo_path_syntax(
    value: object, *, allowed_prefixes: Iterable[str] = (), allowed_root_files: Iterable[str] = ()
) -> str:
    canonical = validate_raw_repo_path(value)
    prefixes, root_files = _validated_scopes(allowed_prefixes, allowed_root_files)
    _lexical_scope(canonical, prefixes, root_files)
    return canonical


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _nearest_existing_parent(path: Path) -> Path:
    cur = path
    while not cur.exists() and not cur.is_symlink() and cur.parent != cur:
        cur = cur.parent
    try:
        resolved = cur.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RepoPathError(f"nearest existing parent is not resolvable: {cur}") from exc
    if not resolved.is_dir():
        raise RepoPathError(f"nearest existing parent is not a directory: {cur}")
    return resolved


def _resolve_scope_anchor(root: Path, matched_prefix: str) -> Path | None:
    cursor = root
    for comp in matched_prefix.split("/"):
        cursor /= comp
        if cursor.is_symlink():
            raise RepoPathError(f"allowed root must not be a symlink: {matched_prefix}")
        if cursor.exists() and not cursor.is_dir():
            raise RepoPathError(f"allowed root is not a directory: {matched_prefix}")
        if not cursor.exists():
            return None
    try:
        anchor = cursor.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RepoPathError(f"allowed root is not resolvable: {matched_prefix}") from exc
    if not anchor.is_dir():
        raise RepoPathError(f"allowed root is not a directory: {matched_prefix}")
    return anchor


def resolve_repo_path(
    value: object,
    *,
    repo_root: Path,
    allowed_prefixes: Iterable[str] = (),
    allowed_root_files: Iterable[str] = (),
    mode: PathMode = EXISTING_FILE,
    require_regular_file: bool = True,
    resolved_root: Path | None = None,
    scope_cache: dict[str, Path | None] | None = None,
) -> str:
    """Return a canonical repo-relative file path or raise ``RepoPathError``."""
    if mode not in {EXISTING_FILE, MAY_CREATE_FILE}:
        raise RepoPathError(f"unsupported path existence mode: {mode!r}")
    canonical = validate_raw_repo_path(value)
    prefixes, root_files = _validated_scopes(allowed_prefixes, allowed_root_files)
    matched_prefix = _lexical_scope(canonical, prefixes, root_files)
    root = resolved_root if resolved_root is not None else _canonical_root(Path(repo_root))
    candidate = root.joinpath(*canonical.split("/"))

    if canonical in root_files and candidate.is_symlink():
        raise RepoPathError(f"allowed root file must not be a symlink: {canonical}")

    if mode == EXISTING_FILE:
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RepoPathError(f"path is not an existing file: {canonical}") from exc
        if require_regular_file and not resolved.is_file():
            raise RepoPathError(f"path is not an existing regular file: {canonical}")
        target = resolved
    elif candidate.exists() or candidate.is_symlink():
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RepoPathError(f"path target is not resolvable: {canonical}") from exc
        if resolved.is_dir() or (require_regular_file and not resolved.is_file()):
            raise RepoPathError(f"path target is not a regular file: {canonical}")
        target = resolved
    else:
        target = _nearest_existing_parent(candidate.parent)

    if not _is_within(target, root):
        raise RepoPathError(f"path escapes repository root: {canonical}")

    if matched_prefix is not None:
        if scope_cache is not None and matched_prefix in scope_cache:
            anchor = scope_cache[matched_prefix]
        else:
            anchor = _resolve_scope_anchor(root, matched_prefix)
            if scope_cache is not None:
                scope_cache[matched_prefix] = anchor
        if anchor is not None and not _is_within(target, anchor):
            raise RepoPathError(f"path escapes allowed repository root {matched_prefix}: {canonical}")

    return canonical


def registry_relpath(filename: str) -> Path:
    return REGISTRIES_REL_DIR / filename
