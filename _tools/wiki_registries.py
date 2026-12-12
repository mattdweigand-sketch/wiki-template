#!/usr/bin/env python3
"""Load governed wiki registries (_meta/entity-catalog.json, schema-vocabularies.json) and domain layout."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from _fs import load_json
from _wiki_parse import FrontmatterError, split_frontmatter

META_DIR = Path(__file__).resolve().parents[1] / "_meta"
CATALOG_PATH = META_DIR / "entity-catalog.json"
VOCAB_PATH = META_DIR / "schema-vocabularies.json"
INTERNAL_WIKI_DIRS = frozenset({"_archive", "_state"})


class RegistryError(ValueError):
    """A governed registry JSON file or domain config is missing or malformed."""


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
        return {e.folder: e.type_name for e in self.entries}


@dataclass(frozen=True)
class WikiSchemaVocabularies:
    confidence: tuple[str, ...]
    source_types: tuple[str, ...]
    authority_kinds: tuple[str, ...]
    authority_freshness: tuple[str, ...]
    related_label_names: tuple[str, ...]


def load_entity_catalog(path: Path | None = None) -> EntityCatalog:
    try:
        raw = load_json(path or CATALOG_PATH)
        entries = tuple(
            EntityTypeSpec(
                folder=str(item["folder"]),
                type_name=str(item["type"]),
                purpose=str(item["purpose"]),
                review_date=str(item["review_date"]),
                authority_freshness=str(item["authority_freshness"]),
                verification=str(item["verification"]),
            )
            for item in raw["types"]
        )
        if not entries:
            raise ValueError("types list is empty")
        return EntityCatalog(description=str(raw["description"]), entries=entries)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RegistryError(f"invalid entity catalog: {exc}") from exc


def load_wiki_schema_vocabularies(path: Path | None = None) -> WikiSchemaVocabularies:
    try:
        raw = load_json(path or VOCAB_PATH)
        return WikiSchemaVocabularies(
            confidence=tuple(str(v) for v in raw["confidence"]),
            source_types=tuple(str(v) for v in raw["source_types"]),
            authority_kinds=tuple(str(v) for v in raw["authority_kinds"]),
            authority_freshness=tuple(str(v) for v in raw["authority_freshness"]),
            related_label_names=tuple(str(item["label"]) for item in raw["related_labels"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RegistryError(f"invalid schema vocabularies: {exc}") from exc


def validate_configured_layout(repo_root: Path, catalog: EntityCatalog) -> list[str]:
    """Require wiki/domain.md status=configured and only governed wiki/ entity folders (created on demand)."""
    errors: list[str] = []
    domain_path = repo_root / "wiki/domain.md"
    try:
        fm, _ = split_frontmatter(domain_path.read_text(encoding="utf-8"))
        status = (fm or {}).get("status", "").strip().strip("\"'")
        if status != "configured":
            errors.append("wiki/domain.md status must be configured")
    except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
        errors.append(f"cannot read wiki/domain.md: {exc}")

    wiki_root = repo_root / "wiki"
    if not wiki_root.is_dir():
        return [*errors, "wiki/ directory is missing"]
    actual = {p.name for p in wiki_root.iterdir() if p.is_dir() and p.name not in INTERNAL_WIKI_DIRS}
    if extra := sorted(actual - set(catalog.folder_types)):
        errors.append("unsupported entity folders: " + ", ".join(extra))
    return errors
