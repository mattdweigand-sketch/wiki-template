#!/usr/bin/env python3
"""Persistent adjudication parsing and suppression views for wiki lint."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from collections.abc import Iterator
from typing import Union

from _repo_paths import resolve_repo_path
from _wiki_parse import ParsedPage, authored_body_view, canonical_authored_text
from wiki_lint_contract import WIKI_ROOT
from wiki_lint_repository_checks import read_adjudications


AdjudicationValue = Union[str, frozenset[str], tuple[str, str]]
Adjudications = dict[str, set[AdjudicationValue]]


def normalize_quote(text: str) -> str:
    """Lowercase, straighten curly quotes, collapse whitespace and punctuation
    that survives transcription differences, so verbatim matching is honest
    but not brittle."""
    text = text.lower()
    text = text.replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    text = text.replace("—", " ").replace("–", " ")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def glossary_entry_lines(glossary_text: str | None = None) -> Iterator[tuple[str, str]]:
    """Yield (term, line) for every non-fenced, non-comment headed glossary entry."""
    if glossary_text is None:
        path = WIKI_ROOT / "glossary.md"
        if not path.exists():
            return
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return
    else:
        text = glossary_text
    masked = authored_body_view(text)
    term = None
    for line in masked.splitlines():
        if line.startswith("### "):
            term = line[4:].strip()
            continue
        if line.startswith(("# ", "## ")):
            term = None
            continue
        if term is not None:
            yield term, line


def _recompile_review_matches(
    entry: dict[str, object],
    parsed_pages: dict[Path, ParsedPage] | None = None,
) -> bool:
    for page, key in zip(entry["pair"], ("compiled_sha256", "source_sha256")):
        if key not in entry:
            return False
        try:
            relative = resolve_repo_path(
                f"wiki/{page}", repo_root=Path.cwd(), allowed_prefixes=("wiki",)
            )
            rel_path = Path(relative)
            if parsed_pages is not None and rel_path in parsed_pages:
                text = parsed_pages[rel_path].text
            else:
                text = rel_path.read_text(encoding="utf-8")
            digest = hashlib.sha256(canonical_authored_text(text).encode("utf-8")).hexdigest()
        except (OSError, UnicodeError, ValueError):
            return False
        if digest != entry[key]:
            return False
    return True


def load_adjudications(
    parsed_pages: dict[Path, ParsedPage] | None = None,
) -> Adjudications:
    """Settled Tier-2 judgments, held as data so lint stops re-surfacing them.

    Returns a dict of plain sets/pair-sets; empty when the file is absent so
    lint stays fully operable without it.
    """
    empty: Adjudications = {
        "orphans": set(), "hubs": set(), "pairs": set(),
        "confidence": set(), "duplicates": set(), "quotes": set(),
        "drift": set(), "recompile": set(), "recompile_inactive": set(), "home_records": set(),
        "authority_missing": set(),
        "glossary_volatile": set(),
        "unconsumed_sources": set(),
    }
    raw, err = read_adjudications()
    if not raw:
        # absent file or invalid file: suppress nothing; tier1 reports the error
        return empty
    reviews = raw.get("reviewed_recompile_candidates", [])
    current_reviews = {
        tuple(e["pair"]) for e in reviews if _recompile_review_matches(e, parsed_pages)
    }
    return {
        "orphans": {e["page"] for e in raw.get("accepted_orphans", [])},
        "hubs": {e["page"] for e in raw.get("hub_pages", [])},
        "pairs": {frozenset(e["pair"]) for e in raw.get("skipped_crossref_pairs", [])},
        "confidence": {e["page"] for e in raw.get("reviewed_confidence_low", [])},
        "duplicates": {frozenset(e["pair"]) for e in raw.get("reviewed_near_duplicates", [])},
        "quotes": {(e["page"], normalize_quote(e["quote"]))
                   for e in raw.get("reviewed_quotes", [])},
        "drift": {(e["pair"][0], e["pair"][1])
                  for e in raw.get("reviewed_status_drift", [])},
        "recompile": current_reviews,
        "recompile_inactive": {tuple(e["pair"]) for e in reviews} - current_reviews,
        "home_records": {e["page"]
                         for e in raw.get("reviewed_home_record_isolation", [])},
        "authority_missing": {e["page"] for e in raw.get("reviewed_authority_missing", [])},
        "glossary_volatile": {(e["term"], e["phrase"].lower())
                              for e in raw.get("reviewed_glossary_volatile", [])},
        "unconsumed_sources": {e["page"]
                               for e in raw.get("reviewed_unconsumed_sources", [])},
    }



__all__ = [
    "Adjudications",
    "glossary_entry_lines",
    "load_adjudications",
    "normalize_quote",
]
