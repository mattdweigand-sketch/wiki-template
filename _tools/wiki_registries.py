#!/usr/bin/env python3
"""Governed wiki registries: entity catalog, domain layout, and schema vocabularies."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from _durable_files import DuplicateJsonKeyError, is_strict_int, load_strict_json
from _wiki_parse import FrontmatterError, split_frontmatter

META_DIR = Path(__file__).resolve().parents[1] / "_meta"
CATALOG_PATH = META_DIR / "entity-catalog.json"
SCHEMA_VOCABULARIES_PATH = META_DIR / "schema-vocabularies.json"
INTERNAL_WIKI_DIRS = frozenset({"_archive", "_state"})

CATALOG_FIELDS = {"schema_version", "description", "types"}
TYPE_FIELDS = {"folder", "type", "purpose", "review_date", "authority_freshness", "verification"}
REVIEW_DATE_VALUES = {"expected", "optional"}
AUTHORITY_FRESHNESS_VALUES = {"contextual", "current-state", "immutable-source", "stable-meaning"}
VERIFICATION_VALUES = {"before-consequential-action", "when-authority-requires"}
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

SCHEMA_VOCABULARY_FIELDS = {
    "schema_version",
    "authority_freshness",
    "authority_kinds",
    "confidence",
    "related_labels",
    "source_types",
}


class CatalogError(ValueError):
    """The governed entity catalog or domain configuration is missing, unreadable, or invalid."""


EntityCatalogError = CatalogError


class SchemaVocabularyError(ValueError):
    """The governed schema vocabulary file is missing or invalid."""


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


@dataclass(frozen=True)
class RelatedLabelSpec:
    label: str
    meaning: str


@dataclass(frozen=True)
class WikiSchemaVocabularies:
    confidence: tuple[str, ...]
    source_types: tuple[str, ...]
    authority_kinds: tuple[str, ...]
    authority_freshness: tuple[str, ...]
    related_labels: tuple[RelatedLabelSpec, ...]

    @property
    def related_label_names(self) -> tuple[str, ...]:
        return tuple(spec.label for spec in self.related_labels)


def _load_registry_object(
    path: Path, expected_fields: set[str], err_cls: type[ValueError], label: str
) -> dict[str, object]:
    try:
        raw = load_strict_json(path)
    except DuplicateJsonKeyError as exc:
        raise err_cls(f"duplicate {label} JSON key {exc.key!r}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise err_cls(f"cannot read {label}: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != expected_fields:
        raise err_cls(f"{label} top-level fields differ from the contract")
    if not is_strict_int(raw.get("schema_version")) or raw.get("schema_version") != 1:
        raise err_cls(f"{label} schema_version must be integer 1")
    return raw


def _trimmed(value: object, label: str, err_cls: type[ValueError], *, strict_trim: bool = True) -> str:
    if not isinstance(value, str) or not value.strip() or (strict_trim and value != value.strip()):
        raise err_cls(f"{label} must be a nonempty trimmed string")
    return value.strip()


def _enum(value: object, label: str, allowed: set[str]) -> str:
    normalized = _trimmed(value, label, CatalogError)
    if normalized not in allowed:
        raise CatalogError(f"{label} must be one of {', '.join(sorted(allowed))}; got {normalized!r}")
    return normalized


def _ordered_unique_strings(payload: object, field: str) -> tuple[str, ...]:
    if not isinstance(payload, list) or not payload:
        raise SchemaVocabularyError(f"{field} must be a nonempty string list")
    values = tuple(_trimmed(v, field, SchemaVocabularyError, strict_trim=True) for v in payload)
    if len(values) != len(set(values)):
        raise SchemaVocabularyError(f"{field} must not contain duplicates")
    return values


def load_entity_catalog(catalog_path: Path | None = None) -> EntityCatalog:
    """Load and fail closed on any catalog shape or vocabulary drift."""
    raw = _load_registry_object(
        CATALOG_PATH if catalog_path is None else catalog_path,
        CATALOG_FIELDS,
        CatalogError,
        "entity catalog",
    )
    values = raw.get("types")
    if not isinstance(values, list) or not values:
        raise CatalogError("types must be a nonempty list")
    entries: list[EntityTypeSpec] = []
    seen_folders: set[str] = set()
    seen_types: set[str] = set()
    for index, item in enumerate(values):
        label = f"types[{index}]"
        if not isinstance(item, dict) or set(item) != TYPE_FIELDS:
            raise CatalogError(f"{label} fields differ from the live catalog contract")
        folder = _trimmed(item.get("folder"), f"{label}.folder", CatalogError)
        type_name = _trimmed(item.get("type"), f"{label}.type", CatalogError)
        if not KEBAB_RE.fullmatch(folder):
            raise CatalogError(f"{label}.folder is not kebab-case: {folder!r}")
        if not KEBAB_RE.fullmatch(type_name):
            raise CatalogError(f"{label}.type is not kebab-case: {type_name!r}")
        if folder in seen_folders:
            raise CatalogError(f"duplicate folder {folder!r}")
        if type_name in seen_types:
            raise CatalogError(f"duplicate type {type_name!r}")
        seen_folders.add(folder)
        seen_types.add(type_name)
        entries.append(
            EntityTypeSpec(
                folder=folder,
                type_name=type_name,
                purpose=_trimmed(item.get("purpose"), f"{label}.purpose", CatalogError),
                review_date=_enum(item.get("review_date"), f"{label}.review_date", REVIEW_DATE_VALUES),
                authority_freshness=_enum(
                    item.get("authority_freshness"),
                    f"{label}.authority_freshness",
                    AUTHORITY_FRESHNESS_VALUES,
                ),
                verification=_enum(item.get("verification"), f"{label}.verification", VERIFICATION_VALUES),
            )
        )
    return EntityCatalog(
        description=_trimmed(raw.get("description"), "description", CatalogError),
        entries=tuple(entries),
    )


def read_domain_configuration(repo_root: Path) -> DomainConfiguration:
    """Require the ready-to-use domain state used by live validation."""
    try:
        frontmatter, _ = split_frontmatter((repo_root / "wiki/domain.md").read_text(encoding="utf-8"))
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


def validate_configured_layout(repo_root: Path, catalog: EntityCatalog) -> EntityLayoutValidation:
    """Require wiki/domain.md status=configured and only governed wiki/ entity folders.

    Governed entity folders are created on demand when the first page of that type
    is added; absent governed folders are valid, while ungoverned folders fail.
    """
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
    extra = tuple(sorted(actual - set(catalog.folder_types)))
    if extra:
        errors.append("unsupported entity folders: " + ", ".join(extra))
    return EntityLayoutValidation((), extra, tuple(errors))


def load_wiki_schema_vocabularies(path: Path | None = None) -> WikiSchemaVocabularies:
    """Load and validate the single owned vocabulary record."""
    payload = _load_registry_object(
        SCHEMA_VOCABULARIES_PATH if path is None else path,
        SCHEMA_VOCABULARY_FIELDS,
        SchemaVocabularyError,
        "schema vocabularies",
    )
    labels_payload = payload.get("related_labels")
    if not isinstance(labels_payload, list) or not labels_payload:
        raise SchemaVocabularyError("related_labels must be a nonempty object list")
    labels: list[RelatedLabelSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(labels_payload, start=1):
        if not isinstance(item, dict) or set(item) != {"label", "meaning"}:
            raise SchemaVocabularyError(f"related label {index} fields are invalid")
        label = _trimmed(item.get("label"), f"related label {index} label", SchemaVocabularyError, strict_trim=True)
        meaning = _trimmed(item.get("meaning"), f"related label {index} meaning", SchemaVocabularyError, strict_trim=True)
        if label in seen:
            raise SchemaVocabularyError("related label names must be unique")
        seen.add(label)
        labels.append(RelatedLabelSpec(label=label, meaning=meaning))
    return WikiSchemaVocabularies(
        confidence=_ordered_unique_strings(payload.get("confidence"), "confidence"),
        source_types=_ordered_unique_strings(payload.get("source_types"), "source_types"),
        authority_kinds=_ordered_unique_strings(payload.get("authority_kinds"), "authority_kinds"),
        authority_freshness=_ordered_unique_strings(payload.get("authority_freshness"), "authority_freshness"),
        related_labels=tuple(labels),
    )
