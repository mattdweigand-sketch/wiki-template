#!/usr/bin/env python3
"""Safe filesystem, hashing, date, registry, and repo-path helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, TypeGuard

META_REL_DIR = Path("_meta")
STATE_REL_DIR = Path("wiki/_state")
MAINTENANCE_REL_DIR = Path("wiki/_maintenance")
INTERNAL_WIKI_DIRS = frozenset({"_archive", "_maintenance", "_state"})
SHELF_INDEX_NAME = "_index.md"
ROOT_META_PAGES = frozenset({"overview", "glossary", "index"})
MAINTENANCE_META_PAGES = frozenset({"domain", "contradictions", "sourcing-queue", "synthesis", "log", "status"})
LEGACY_MAINTENANCE_META_PAGES = frozenset({"primer"})
META_PAGES = ROOT_META_PAGES | MAINTENANCE_META_PAGES
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
HTTP_URL_RE = re.compile(r"https?://[^\s\])}>\"']+", re.IGNORECASE)
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LOG_ROTATION_WARN_LINES = 600
LOG_ROTATION_WARN_BYTES = 100_000


class RepoPathError(ValueError):
    """A repository path failed syntax, scope, or containment validation."""


class RegistryError(ValueError):
    """A governed registry JSON file or domain config is missing or malformed."""


@dataclass(frozen=True)
class SchemaVocabularies:
    confidence: frozenset[str]
    source_types: frozenset[str]
    authority_kinds: frozenset[str]
    authority_freshness: frozenset[str]
    related_labels: frozenset[str]


def is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def is_http_url(value: object) -> bool:
    return isinstance(value, str) and HTTP_URL_RE.fullmatch(value) is not None


def parse_iso_date(raw: str) -> date | None:
    val = raw.strip()
    if not DATE_RE.fullmatch(val):
        return None
    try:
        return date.fromisoformat(val)
    except ValueError:
        return None


def parse_review_by(fm: dict[str, str] | None) -> tuple[date | None, str | None]:
    if not fm or not (val := fm.get("review_by", "").strip()):
        return None, None
    parsed = parse_iso_date(val)
    return (parsed, None) if parsed is not None else (None, val)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o644) -> None:
    """Atomically write bytes via a same-directory temp file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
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
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value or value.startswith("/") or URI_SCHEME_RE.match(value):
        raise RepoPathError(f"non-canonical repo path: {value!r}")
    if any(p in {"", ".", ".."} for p in value.split("/")) or PurePosixPath(value).as_posix() != value:
        raise RepoPathError(f"path must be canonical POSIX form: {value!r}")
    prefixes, root_files = tuple(allowed_prefixes), frozenset(allowed_root_files)
    if (prefixes or root_files) and value not in root_files and not any(value.startswith(p + "/") for p in prefixes):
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
    prefixes = tuple(allowed_prefixes)
    canonical = validate_repo_path(value, allowed_prefixes=prefixes, allowed_root_files=allowed_root_files)
    root = repo_root.resolve()
    cand = root.joinpath(*canonical.split("/"))
    if cand.is_symlink():
        raise RepoPathError(f"symlink not permitted: {canonical}")
    if cand.exists():
        if require_file and not cand.is_file():
            raise RepoPathError(f"path is not a regular file: {canonical}")
        resolved = cand.resolve(strict=True)
    elif must_exist:
        raise RepoPathError(f"path does not exist: {canonical}")
    else:
        resolved = cand.parent.resolve()
    if not resolved.is_relative_to(root):
        raise RepoPathError(f"path escapes repository root: {canonical}")
    for prefix in prefixes:
        if canonical.startswith(prefix + "/"):
            anchor = root.joinpath(*prefix.split("/"))
            if anchor.is_symlink() or (anchor.exists() and not resolved.is_relative_to(anchor.resolve())):
                raise RepoPathError(f"path escapes allowed root {prefix}: {canonical}")
            break
    return canonical


def meta_relpath(filename: str) -> Path:
    return META_REL_DIR / filename


def state_relpath(filename: str) -> Path:
    return STATE_REL_DIR / filename


def meta_wiki_relpath(name: str) -> str:
    return f"_maintenance/{name}.md" if name in (MAINTENANCE_META_PAGES | LEGACY_MAINTENANCE_META_PAGES) else f"{name}.md"


def meta_repo_relpath(name: str) -> str:
    return f"wiki/{meta_wiki_relpath(name)}"


def find_meta_path(wiki_root: Path, name: str, *, allow_legacy_root: bool = False) -> Path:
    primary = wiki_root / meta_wiki_relpath(name)
    if primary.exists() or not allow_legacy_root or name not in (MAINTENANCE_META_PAGES | LEGACY_MAINTENANCE_META_PAGES):
        return primary
    legacy = wiki_root / f"{name}.md"
    return legacy if legacy.exists() else primary


def _meta_path(filename: str, repo_root: Path | None) -> Path:
    local = (repo_root or Path.cwd()).resolve() / META_REL_DIR / filename
    return local if local.is_file() else Path(__file__).resolve().parents[1] / META_REL_DIR / filename


def load_folder_types(repo_root: Path | None = None) -> dict[str, str]:
    try:
        out = {str(it["folder"]): str(it["type"]) for it in load_json(_meta_path("entity-catalog.json", repo_root))["types"]}
        if not out:
            raise ValueError("types list is empty")
        return out
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RegistryError(f"invalid entity catalog: {exc}") from exc


def load_folder_purposes(repo_root: Path | None = None) -> dict[str, str]:
    try:
        return {
            str(it["folder"]): str(it.get("purpose", "")).strip()
            for it in load_json(_meta_path("entity-catalog.json", repo_root))["types"]
        }
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RegistryError(f"invalid entity catalog: {exc}") from exc


def load_schema_vocabularies(repo_root: Path | None = None) -> SchemaVocabularies:
    try:
        raw = load_json(_meta_path("schema-vocabularies.json", repo_root))
        return SchemaVocabularies(
            confidence=frozenset(str(v) for v in raw["confidence"]),
            source_types=frozenset(str(v) for v in raw["source_types"]),
            authority_kinds=frozenset(str(v) for v in raw["authority_kinds"]),
            authority_freshness=frozenset(str(v) for v in raw["authority_freshness"]),
            related_labels=frozenset(str(it["label"]) for it in raw["related_labels"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RegistryError(f"invalid schema vocabularies: {exc}") from exc


def validate_configured_layout(
    repo_root: Path, folder_types: Mapping[str, str], *, allow_legacy_root: bool = False
) -> list[str]:
    """Require domain.md status=configured and only governed wiki/ entity folders."""
    from _wiki_parse import FrontmatterError, split_frontmatter

    errors: list[str] = []
    wiki_root = repo_root / "wiki"
    domain_path = find_meta_path(wiki_root, "domain", allow_legacy_root=allow_legacy_root)
    domain_rel = domain_path.relative_to(repo_root).as_posix()
    try:
        fm, _ = split_frontmatter(domain_path.read_text(encoding="utf-8"))
        if (fm or {}).get("status", "").strip() != "configured":
            errors.append(f"{domain_rel} status must be configured")
    except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
        errors.append(f"cannot read {domain_rel}: {exc}")

    if not wiki_root.is_dir():
        return [*errors, "wiki/ directory is missing"]
    actual = {p.name for p in wiki_root.iterdir() if p.is_dir() and p.name not in INTERNAL_WIKI_DIRS}
    if extra := sorted(actual - set(folder_types)):
        errors.append("unsupported entity folders: " + ", ".join(extra))
    return errors
