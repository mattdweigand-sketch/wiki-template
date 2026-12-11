#!/usr/bin/env python3
"""Stable vocabulary and parsed page context shared by wiki lint layers."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from datetime import date
from pathlib import Path

from _wiki_parse import META_PAGES, ParsedPage
from wiki_entity_catalog import load_entity_catalog
from wiki_schema_vocabularies import load_wiki_schema_vocabularies


LintFailure = tuple[str, str, str]
LintFailures = list[LintFailure]

WIKI_ROOT = Path("wiki")
ADJUDICATIONS_PATH = Path("wiki/_state/lint-adjudications.json")
LOG_ROTATION_WARN_LINES = 600
LOG_ROTATION_WARN_BYTES = 100_000
# Date-only log entries before this cutoff predate the structured stale-text
# sweep proof template. Do not rewrite old history just to satisfy this check.
STALE_SWEEP_PROOF_REQUIRED_FROM = date(2026, 7, 5)

# META_PAGES is shared with rebuild_referenced_by.py via _wiki_parse, so the
# corpus enumeration cannot drift between linter and rebuild.

ENTITY_CATALOG = load_entity_catalog()
SCHEMA_VOCABULARIES = load_wiki_schema_vocabularies()
# Stable compatibility mapping derived from the governed catalog. Callers do
# not read entity-catalog.json directly.
FOLDER_TYPE = ENTITY_CATALOG.folder_types
ROOT_ALLOWED_FILES = {
    ".gitignore", "AGENTS.md", "LICENSE", "README.md",
}
ROOT_ALLOWED_DIRS = {
    ".agents", ".git", ".github", "_meta", "_tools", "deliverables", "raw",
    "tmp", "wiki", "workflows",
}
# Retired layout surfaces remain accepted only when validating restored legacy backups.
LEGACY_RESTORED_ROOT_FILES = {
    "CLAUDE.md", "CONTEXT.md", "GEMINI.md", "REFERENCES.md",
}
LEGACY_RESTORED_ROOT_DIRS = {
    ".claude", "archive", "scripts",
}
WIKI_ALLOWED_FILES = {f"{name}.md" for name in META_PAGES}
LEGACY_RESTORED_WIKI_FILES = {"SCHEMA.md", "design-notes.md"}
WIKI_ALLOWED_DIRS = set(FOLDER_TYPE)
WIKI_INTERNAL_DIRS = {"_archive", "_state"}
WIKI_STATE_ALLOWED_FILES = {
    "capture-runs.jsonl",
    "lint-adjudications.json",
    "raw-artifacts.json",
}
LEGACY_RESTORED_WIKI_STATE_FILES = {
    "current-state-owners.json",
    "home-records.json",
}
RAW_ALLOWED_FILES = {".gitkeep", "README.md"}
VALID_CONFIDENCE = set(SCHEMA_VOCABULARIES.confidence)
VALID_SOURCE_TYPE = set(SCHEMA_VOCABULARIES.source_types)
VALID_AUTHORITY_KIND = set(SCHEMA_VOCABULARIES.authority_kinds)
VALID_AUTHORITY_FRESHNESS = set(SCHEMA_VOCABULARIES.authority_freshness)
AUTHORITY_ANCHOR_FIELDS = (
    "authority_ref", "authority_freshness", "verify_before_action",
    "last_verified",
)
AUTHORITY_METADATA_FIELDS = ("authority_kind",) + AUTHORITY_ANCHOR_FIELDS
BASE_KEYS = {"title", "type", "created", "updated", "sources", "tags", "confidence"}
RELATED_LABELS = set(SCHEMA_VOCABULARIES.related_label_names)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATUS_RE = re.compile(r"\*\*Status(?: note)?\s*\((\d{4}-\d{2}-\d{2})\)")
# Volatile status language in glossary entries. Glossary definitions are
# durable by design; live status belongs on owner pages. File-level updated:
# dates are too coarse to catch a single glossary entry that silently rots.
VOLATILE_STATUS_RE = re.compile(
    r"\b(still (?:missing|open|pending|owed|outstanding)|remains? open"
    r"|not yet|tentative(?:ly)?|awaiting|in progress|up in the air"
    r"|yet to be|to be determined|unresolved|pending)\b",
    re.IGNORECASE,
)
SOURCING_QUEUE_COUNT_MARKER_RE = re.compile(r"<!--\s*lint:entity-count\b(?P<attrs>.*?)-->")
SOURCING_QUEUE_COUNT_MARKER_INTENT_RE = re.compile(
    r"<!--(?=[^>]*\blint\s*:\s*entity-counts?\b)[\s\S]*?-->"
)
SOURCING_QUEUE_COUNT_ATTR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*)=([^\s]+)")
RAW_REPO_TOKEN_RE = re.compile(
    r"(?<![-A-Za-z0-9_./:\x00\x5c])raw/[^\s,\]\"')]+"
)
WIKI_REPO_TOKEN_RE = re.compile(
    r"(?<![-A-Za-z0-9_./:\x00\x5c])"
    r"wiki/[^\s,\])]+?\.md(?=$|[\s,\])}>\"'|]|[.;:](?=$|\s))"
)
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
STOPWORDS = {
    "the", "and", "that", "this", "with", "from", "into", "your", "you",
    "are", "for", "not", "but", "what", "when", "where", "which", "they",
    "them", "then", "than", "have", "has", "had", "was", "were", "will",
    "would", "can", "could", "should", "its", "it's", "their", "these",
    "those", "there", "here", "page", "pages", "wiki", "type", "tags",
}


class PageContext:
    """Everything a Tier-1 per-page check needs about one entity page.

    Built once per page in the run_tier1_lint() loop and passed to each registered check,
    so the checks share parsing work (read, split_frontmatter, frontmatter_block)
    instead of each re-deriving it."""

    __slots__ = ("path", "rel", "stem", "folder", "text", "parsed", "fm",
                 "fm_block", "frontmatter_error", "valid_slugs", "source_slugs",
                 "restored_tree", "folder_types")

    path: Path
    rel: str
    stem: str
    folder: str | None
    text: str
    parsed: ParsedPage
    fm: dict[str, str] | None
    fm_block: str
    frontmatter_error: str | None
    valid_slugs: Collection[str]
    source_slugs: Collection[str]
    restored_tree: bool
    folder_types: Mapping[str, str]

    def __init__(
        self,
        path: Path,
        text: str,
        valid_slugs: Collection[str],
        source_slugs: Collection[str],
        *,
        parsed: ParsedPage | None = None,
        restored_tree: bool = False,
        folder_types: Mapping[str, str] | None = None,
    ) -> None:
        self.path = path
        self.rel = str(path.relative_to(WIKI_ROOT))
        self.stem = path.stem
        self.folder = path.parent.name if path.parent != WIKI_ROOT else None
        self.text = text
        self.parsed = parsed if parsed is not None else ParsedPage(path, text)
        self.fm = self.parsed.fm
        self.fm_block = self.parsed.fm_block
        self.frontmatter_error = self.parsed.fm_error
        self.valid_slugs = valid_slugs
        self.source_slugs = source_slugs
        self.restored_tree = restored_tree
        self.folder_types = FOLDER_TYPE if folder_types is None else folder_types


Tier1Check = Callable[[PageContext], LintFailures]



__all__ = [
    "ADJUDICATIONS_PATH",
    "AUTHORITY_ANCHOR_FIELDS",
    "AUTHORITY_METADATA_FIELDS",
    "BASE_KEYS",
    "DATE_PREFIX_RE",
    "DATE_RE",
    "ENTITY_CATALOG",
    "FOLDER_TYPE",
    "KEBAB_RE",
    "LEGACY_RESTORED_ROOT_DIRS",
    "LEGACY_RESTORED_ROOT_FILES",
    "LEGACY_RESTORED_WIKI_FILES",
    "LEGACY_RESTORED_WIKI_STATE_FILES",
    "LintFailure",
    "LintFailures",
    "LOG_ROTATION_WARN_BYTES",
    "LOG_ROTATION_WARN_LINES",
    "PageContext",
    "RAW_ALLOWED_FILES",
    "RAW_REPO_TOKEN_RE",
    "RELATED_LABELS",
    "ROOT_ALLOWED_DIRS",
    "ROOT_ALLOWED_FILES",
    "SCHEMA_VOCABULARIES",
    "SOURCING_QUEUE_COUNT_ATTR_RE",
    "SOURCING_QUEUE_COUNT_MARKER_INTENT_RE",
    "SOURCING_QUEUE_COUNT_MARKER_RE",
    "STALE_SWEEP_PROOF_REQUIRED_FROM",
    "STATUS_RE",
    "STOPWORDS",
    "Tier1Check",
    "VALID_AUTHORITY_FRESHNESS",
    "VALID_AUTHORITY_KIND",
    "VALID_CONFIDENCE",
    "VALID_SOURCE_TYPE",
    "VOLATILE_STATUS_RE",
    "WIKI_ALLOWED_DIRS",
    "WIKI_ALLOWED_FILES",
    "WIKI_REPO_TOKEN_RE",
    "WIKI_ROOT",
]
