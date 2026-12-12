#!/usr/bin/env python3
"""Minimal safe filesystem, hashing, JSON, and repo-path helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any, TypeGuard

META_REL_DIR = Path("_meta")
STATE_REL_DIR = Path("wiki/_state")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
HTTP_URL_RE = re.compile(r"https?://[^\s\])}>\"']+", re.IGNORECASE)


class RepoPathError(ValueError):
    """A repository path failed syntax, scope, or containment validation."""


def is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def is_http_url(value: object) -> bool:
    return isinstance(value, str) and HTTP_URL_RE.fullmatch(value) is not None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o644) -> None:
    """Atomically write bytes via a same-directory temp file and os.replace."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise


def validate_repo_path(
    value: object,
    *,
    allowed_prefixes: Iterable[str] = (),
    allowed_root_files: Iterable[str] = (),
) -> str:
    """Validate canonical POSIX repo-relative path syntax and optional scope."""
    if not isinstance(value, str) or not value:
        raise RepoPathError("path must be a nonempty string")
    if "\x00" in value or "\\" in value or value.startswith("/") or URI_SCHEME_RE.match(value):
        raise RepoPathError(f"non-canonical repo path: {value!r}")
    parts = value.split("/")
    if any(p in {"", ".", ".."} for p in parts) or PurePosixPath(value).as_posix() != value:
        raise RepoPathError(f"path must be canonical POSIX form: {value!r}")
    prefixes = tuple(allowed_prefixes)
    root_files = frozenset(allowed_root_files)
    if prefixes or root_files:
        if value not in root_files and not any(value.startswith(p + "/") for p in prefixes):
            raise RepoPathError(f"path is outside allowed roots: {value}")
    return value


def resolve_repo_path(
    value: object,
    *,
    repo_root: Path,
    allowed_prefixes: Iterable[str] = (),
    allowed_root_files: Iterable[str] = (),
    must_exist: bool = True,
    require_file: bool = True,
) -> str:
    """Validate syntax, scope, and symlink containment under repo_root."""
    canonical = validate_repo_path(value, allowed_prefixes=allowed_prefixes, allowed_root_files=allowed_root_files)
    root = repo_root.resolve()
    candidate = root.joinpath(*canonical.split("/"))
    if candidate.is_symlink():
        raise RepoPathError(f"symlink not permitted: {canonical}")
    if must_exist:
        if not candidate.exists():
            raise RepoPathError(f"path does not exist: {canonical}")
        if require_file and not candidate.is_file():
            raise RepoPathError(f"path is not a regular file: {canonical}")
        resolved = candidate.resolve(strict=True)
    elif candidate.exists():
        if require_file and not candidate.is_file():
            raise RepoPathError(f"path is not a regular file: {canonical}")
        resolved = candidate.resolve(strict=True)
    else:
        resolved = candidate.parent.resolve()
    if not resolved.is_relative_to(root):
        raise RepoPathError(f"path escapes repository root: {canonical}")
    for prefix in allowed_prefixes:
        if canonical.startswith(prefix + "/"):
            anchor = root.joinpath(*prefix.split("/"))
            if anchor.is_symlink():
                raise RepoPathError(f"allowed root is a symlink: {prefix}")
            if anchor.exists() and not resolved.is_relative_to(anchor.resolve()):
                raise RepoPathError(f"path escapes allowed root {prefix}: {canonical}")
            break
    return canonical


def meta_relpath(filename: str) -> Path:
    return META_REL_DIR / filename


def state_relpath(filename: str) -> Path:
    return STATE_REL_DIR / filename
