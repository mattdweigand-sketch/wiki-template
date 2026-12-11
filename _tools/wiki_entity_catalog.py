#!/usr/bin/env python3
"""Validated governed entity catalog and domain layout contract."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from _strict_json import DuplicateJsonKeyError, reject_duplicate_json_keys
from _wiki_parse import FrontmatterError, split_frontmatter


CATALOG_PATH = Path(__file__).resolve().parents[1] / "_meta/entity-catalog.json"
INTERNAL_WIKI_DIRS = frozenset({"_archive", "_state"})
CATALOG_FIELDS = {"schema_version", "description", "types"}
TYPE_FIELDS = {
    "folder",
    "type",
    "purpose",
    "review_date",
    "authority_freshness",
    "verification",
}
REVIEW_DATE_VALUES = {"expected", "optional"}
# Entity-type defaults include "contextual", which means no single frontmatter
# freshness value is presumed. This catalog semantic is distinct from the
# governed frontmatter values in schema-vocabularies.json.
AUTHORITY_FRESHNESS_VALUES = {
    "contextual",
    "current-state",
    "immutable-source",
    "stable-meaning",
}
VERIFICATION_VALUES = {
    "before-consequential-action",
    "when-authority-requires",
}
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class CatalogError(ValueError):
    """The governed entity catalog or domain configuration is invalid."""


EntityCatalogError = CatalogError


@dataclass(frozen=True)
class EntityTypeSpec:
    folder: str
    type_name: str
    purpose: str
    review_date: str
    authority_freshness: str
    verification: str


@dataclass(frozen=True)
class EntityCatalog:
    description: str
    entries: tuple[EntityTypeSpec, ...]

    @property
    def folder_types(self) -> dict[str, str]:
        return {entry.folder: entry.type_name for entry in self.entries}

    @property
    def type_folders(self) -> dict[str, str]:
        return {entry.type_name: entry.folder for entry in self.entries}


@dataclass(frozen=True)
class DomainConfiguration:
    """Live domain state required by repository validation."""

    status: str


@dataclass(frozen=True)
class EntityLayoutValidation:
    missing_folders: tuple[str, ...]
    extra_folders: tuple[str, ...]
    errors: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.errors


def _nonempty_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise CatalogError(f"{label} must be a nonempty trimmed string")
    return value


def _enum(value: object, label: str, allowed: set[str]) -> str:
    normalized = _nonempty_string(value, label)
    if normalized not in allowed:
        raise CatalogError(
            f"{label} must be one of {', '.join(sorted(allowed))}; got {normalized!r}"
        )
    return normalized


def _parse_entry(value: object, index: int) -> EntityTypeSpec:
    label = f"types[{index}]"
    if not isinstance(value, dict):
        raise CatalogError(f"{label} must be an object")
    if set(value) != TYPE_FIELDS:
        raise CatalogError(f"{label} fields differ from the live catalog contract")
    folder = _nonempty_string(value.get("folder"), f"{label}.folder")
    type_name = _nonempty_string(value.get("type"), f"{label}.type")
    if not KEBAB_RE.fullmatch(folder):
        raise CatalogError(f"{label}.folder is not kebab-case: {folder!r}")
    if not KEBAB_RE.fullmatch(type_name):
        raise CatalogError(f"{label}.type is not kebab-case: {type_name!r}")
    return EntityTypeSpec(
        folder=folder,
        type_name=type_name,
        purpose=_nonempty_string(value.get("purpose"), f"{label}.purpose"),
        review_date=_enum(
            value.get("review_date"), f"{label}.review_date", REVIEW_DATE_VALUES
        ),
        authority_freshness=_enum(
            value.get("authority_freshness"),
            f"{label}.authority_freshness",
            AUTHORITY_FRESHNESS_VALUES,
        ),
        verification=_enum(
            value.get("verification"), f"{label}.verification", VERIFICATION_VALUES
        ),
    )


def load_entity_catalog(catalog_path: Path | None = None) -> EntityCatalog:
    """Load and fail closed on any catalog shape or vocabulary drift."""
    path = CATALOG_PATH if catalog_path is None else catalog_path
    try:
        raw = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except DuplicateJsonKeyError as exc:
        raise CatalogError(f"duplicate JSON key {exc.key!r}") from exc
    except CatalogError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"cannot read entity catalog: {exc}") from exc
    if not isinstance(raw, dict):
        raise CatalogError("catalog top level must be an object")
    if set(raw) != CATALOG_FIELDS:
        raise CatalogError("catalog top-level fields differ from the live contract")
    schema_version = raw.get("schema_version")
    if schema_version != 1 or isinstance(schema_version, bool):
        raise CatalogError("catalog schema_version must be integer 1")
    values = raw.get("types")
    if not isinstance(values, list) or not values:
        raise CatalogError("types must be a nonempty list")
    entries = tuple(_parse_entry(value, index) for index, value in enumerate(values))
    folders = [entry.folder for entry in entries]
    type_names = [entry.type_name for entry in entries]
    duplicate_folders = sorted({folder for folder in folders if folders.count(folder) > 1})
    duplicate_types = sorted({name for name in type_names if type_names.count(name) > 1})
    if duplicate_folders:
        raise CatalogError(f"duplicate folder {duplicate_folders[0]!r}")
    if duplicate_types:
        raise CatalogError(f"duplicate type {duplicate_types[0]!r}")
    if "property" in type_names and entries[type_names.index("property")].folder != "properties":
        raise CatalogError("property must map to properties")
    return EntityCatalog(
        description=_nonempty_string(raw.get("description"), "description"),
        entries=entries,
    )


def read_domain_configuration(repo_root: Path) -> DomainConfiguration:
    """Require the ready-to-use domain state used by live validation."""
    try:
        frontmatter, _ = split_frontmatter(
            (repo_root / "wiki/domain.md").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
        raise CatalogError(f"cannot read wiki/domain.md configuration: {exc}") from exc
    if frontmatter is None:
        raise CatalogError("wiki/domain.md has no frontmatter configuration")
    status = frontmatter.get("status", "").strip()
    if len(status) >= 2 and status[0] == status[-1] and status[0] in "\"'":
        status = status[1:-1].strip()
    if status != "configured":
        raise CatalogError("wiki/domain.md status must be configured")
    return DomainConfiguration(status=status)


def validate_configured_layout(
    repo_root: Path,
    catalog: EntityCatalog,
) -> EntityLayoutValidation:
    """Require wiki/domain.md status=configured and exact entity-folder parity."""
    errors: list[str] = []
    try:
        read_domain_configuration(repo_root)
    except CatalogError as exc:
        errors.append(str(exc))
    wiki_root = repo_root / "wiki"
    if not wiki_root.is_dir():
        return EntityLayoutValidation((), (), (*errors, "wiki/ directory is missing"))
    try:
        actual = {
            path.name
            for path in wiki_root.iterdir()
            if path.is_dir() and path.name not in INTERNAL_WIKI_DIRS
        }
    except OSError as exc:
        return EntityLayoutValidation((), (), (*errors, f"cannot inspect wiki/: {exc}"))
    expected = set(catalog.folder_types)
    missing = tuple(sorted(expected - actual))
    extra = tuple(sorted(actual - expected))
    if missing:
        errors.append("governed entity folders missing: " + ", ".join(missing))
    if extra:
        errors.append("unsupported entity folders: " + ", ".join(extra))
    return EntityLayoutValidation(missing, extra, tuple(errors))


__all__ = [
    "CatalogError",
    "DomainConfiguration",
    "EntityCatalog",
    "EntityCatalogError",
    "EntityLayoutValidation",
    "EntityTypeSpec",
    "load_entity_catalog",
    "read_domain_configuration",
    "validate_configured_layout",
]
