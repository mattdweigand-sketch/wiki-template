#!/usr/bin/env python3
"""Shared lint constants, PageContext, frontmatter/reference helpers, and adjudications."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator, Mapping
from datetime import date
from pathlib import Path
from typing import Union

from _durable_files import SHA256_RE, load_strict_json, sha256_bytes
from _repo_paths import EXISTING_FILE, HTTP_URL_RE, RepoPathError, is_http_url, resolve_repo_path, validate_repo_path_syntax
from _wiki_parse import (
    LINK_RE,
    META_PAGES,
    ParsedPage,
    RAW_REPO_TOKEN_RE,
    WIKI_REPO_TOKEN_RE,
    authored_body_view,
    canonical_authored_text,
    markdown_lines,
    strip_yaml_inline_comment,
)
from review_due import parse_iso_date
from wiki_registries import load_entity_catalog, load_wiki_schema_vocabularies

LintFailure = tuple[str, str, str]
LintFailures = list[LintFailure]
AdjudicationValue = Union[str, frozenset[str], tuple[str, str]]
Adjudications = dict[str, set[AdjudicationValue]]

WIKI_ROOT = Path("wiki")
ADJUDICATIONS_PATH = Path("wiki/_state/lint-adjudications.json")
LOG_ROTATION_WARN_LINES = 600
LOG_ROTATION_WARN_BYTES = 100_000
STALE_SWEEP_PROOF_REQUIRED_FROM = date(2026, 7, 5)

ENTITY_CATALOG = load_entity_catalog()
SCHEMA_VOCABULARIES = load_wiki_schema_vocabularies()
FOLDER_TYPE = ENTITY_CATALOG.folder_types
ROOT_ALLOWED_FILES = frozenset({".gitignore", "AGENTS.md", "LICENSE", "README.md"})
ROOT_ALLOWED_DIRS = frozenset({
    ".agents", ".git", ".github", "_meta", "_tools", "deliverables", "raw",
    "tmp", "wiki", "workflows",
})
WIKI_ALLOWED_FILES = frozenset(f"{n}.md" for n in META_PAGES)
WIKI_ALLOWED_DIRS = frozenset(FOLDER_TYPE)
WIKI_INTERNAL_DIRS = frozenset({"_archive", "_state"})
WIKI_STATE_ALLOWED_FILES = frozenset({
    "capture-runs.jsonl",
    "lint-adjudications.json",
    "raw-artifacts.json",
})
RAW_ALLOWED_FILES = frozenset({".gitkeep", "README.md"})
VALID_CONFIDENCE = frozenset(SCHEMA_VOCABULARIES.confidence)
VALID_SOURCE_TYPE = frozenset(SCHEMA_VOCABULARIES.source_types)
VALID_AUTHORITY_KIND = frozenset(SCHEMA_VOCABULARIES.authority_kinds)
VALID_AUTHORITY_FRESHNESS = frozenset(SCHEMA_VOCABULARIES.authority_freshness)
AUTHORITY_ANCHOR_FIELDS = ("authority_ref", "authority_freshness", "verify_before_action", "last_verified")
AUTHORITY_METADATA_FIELDS = ("authority_kind",) + AUTHORITY_ANCHOR_FIELDS
BASE_KEYS = frozenset({"title", "type", "created", "updated", "sources", "tags", "confidence"})
RELATED_LABELS = frozenset(SCHEMA_VOCABULARIES.related_label_names)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATUS_RE = re.compile(r"\*\*Status(?: note)?\s*\((\d{4}-\d{2}-\d{2})\)")
VOLATILE_STATUS_RE = re.compile(
    r"\b(still (?:missing|open|pending|owed|outstanding)|remains? open"
    r"|not yet|tentative(?:ly)?|awaiting|in progress|up in the air"
    r"|yet to be|to be determined|unresolved|pending)\b",
    re.IGNORECASE,
)
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
SOURCE_NONSLUG_PREFIX_RE = re.compile(r"^(experience|web|deliverable|source)[:\s]", re.I)
STOPWORDS = frozenset({
    "the", "and", "that", "this", "with", "from", "into", "your", "you",
    "are", "for", "not", "but", "what", "when", "where", "which", "they",
    "them", "then", "than", "have", "has", "had", "was", "were", "will",
    "would", "can", "could", "should", "its", "it's", "their", "these",
    "those", "there", "here", "page", "pages", "wiki", "type", "tags",
})


class PageContext:
    """Shared parsed page state passed to every Tier-1 per-page check."""

    __slots__ = (
        "path", "rel", "stem", "folder", "text", "parsed", "fm",
        "fm_block", "frontmatter_error", "valid_slugs", "source_slugs",
        "folder_types", "repo_root", "scope_cache",
    )

    def __init__(
        self,
        path: Path,
        text: str,
        valid_slugs: Collection[str],
        source_slugs: Collection[str],
        *,
        parsed: ParsedPage | None = None,
        folder_types: Mapping[str, str] | None = None,
        repo_root: Path | None = None,
        scope_cache: dict[str, Path | None] | None = None,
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
        self.folder_types = FOLDER_TYPE if folder_types is None else folder_types
        self.repo_root = repo_root if repo_root is not None else Path.cwd().resolve()
        self.scope_cache = scope_cache


Tier1Check = Callable[[PageContext], LintFailures]


def fm_scalar(value: str | None) -> str:
    if value is None:
        return ""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


def read_meta(name: str, meta_texts: dict[str, str] | None = None) -> tuple[str | None, str | None]:
    """Read wiki/<name>.md once, using cache when provided. Returns (text, decode_error)."""
    if meta_texts is not None and name in meta_texts:
        return meta_texts[name], None
    path = WIKI_ROOT / f"{name}.md"
    if not path.exists():
        return None, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"not valid UTF-8: {exc}" if isinstance(exc, UnicodeDecodeError) else f"could not read: {exc}"
    if meta_texts is not None:
        meta_texts[name] = text
    return text, None


def block_list_has_items(fm_text: str, key: str) -> bool:
    """True iff a top-level YAML key carries a nonempty inline value/list or indented '- item'."""
    lines = [ln.rstrip("\r\n") for ln in markdown_lines(fm_text)]
    pat = re.compile(rf"^{re.escape(key)}:\s*(.*)$")
    for i, line in enumerate(lines):
        m = pat.match(line)
        if not m:
            continue
        inline = strip_yaml_inline_comment(m.group(1))
        if inline:
            if inline == "[]":
                return False
            if len(inline) >= 2 and inline[0] == inline[-1] and inline[0] in "\"'":
                return bool(inline[1:-1].strip())
            return True
        for nxt in lines[i + 1 :]:
            im = re.match(r"^[ \t]+-\s+(.*)$", nxt)
            if im:
                val = strip_yaml_inline_comment(im.group(1))
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1].strip()
                if val:
                    return True
            elif nxt and not nxt[0].isspace():
                break
        return False
    return False


_TOKEN_STRIP_RE = re.compile(r"[`*#|>_\-\[\]()]")
_TOKEN_WORD_RE = re.compile(r"[a-z][a-z0-9']+")
_UNSAFE_PATH_RE = re.compile(r"(?:raw|wiki)[\\/]", re.IGNORECASE)
_BLOCK_ITEM_RE = re.compile(r"^[ \t]+-\s+(.*)$")


def tokens(text: str) -> set[str]:
    cleaned = _TOKEN_STRIP_RE.sub(" ", LINK_RE.sub(" ", text)).lower()
    return {w for w in _TOKEN_WORD_RE.findall(cleaned) if len(w) >= 4 and w not in STOPWORDS}


def is_nonrepository_source_reference(value: str) -> bool:
    return bool(SOURCE_NONSLUG_PREFIX_RE.match(value)) or is_http_url(value)


def _unsafe_source_path_expressions(item: str, safe_spans: list[tuple[int, int]]) -> list[tuple[str, str]]:
    chars = list(item)
    for m in HTTP_URL_RE.finditer(item):
        for i in range(*m.span()):
            chars[i] = "\x00"
    scan = "".join(chars)
    out: list[tuple[str, str]] = []
    for m in re.finditer(r"(?:raw|wiki)[\\/]", scan, re.IGNORECASE):
        if any(s <= m.start() < e for s, e in safe_spans):
            continue
        s, e = m.start(), m.end()
        while s > 0 and not scan[s - 1].isspace() and scan[s - 1] not in ",])}|":
            s -= 1
        while e < len(scan) and not scan[e].isspace() and scan[e] not in ",])}|":
            e += 1
        expr = item[s:e].strip("([{<\"'")
        fam = "raw" if m.group(0).lower().startswith("raw") else "wiki"
        if expr and (fam, expr) not in out:
            out.append((fam, expr))
    return out


def source_repo_references(
    item: str,
    *,
    repo_root: Path | str | None = None,
    scope_cache: dict[str, Path | None] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Resolve canonical raw/wiki refs in one sources: item."""
    root = Path.cwd().resolve() if repo_root is None else (repo_root if isinstance(repo_root, Path) and repo_root.is_absolute() else Path(repo_root).resolve())
    if is_nonrepository_source_reference(item):
        return [], []
    whole_raw = item if item.startswith("raw/") else None
    raw_matches = [] if whole_raw else list(RAW_REPO_TOKEN_RE.finditer(item))
    wiki_matches = list(WIKI_REPO_TOKEN_RE.finditer(item))
    safe_spans = [(0, len(item))] if whole_raw else [m.span() for m in (*raw_matches, *wiki_matches)]
    errors = [f"unsafe {fam} repository path expression: {expr!r}" for fam, expr in _unsafe_source_path_expressions(item, safe_spans)]
    if not whole_raw and not raw_matches and not wiki_matches and not errors and (
        "/" in item or "\\" in item or item.startswith((".", "~")) or (not any(c.isspace() for c in item) and Path(item).suffix)
    ):
        errors.append(f"unsafe provenance path expression: {item!r}")

    refs: list[tuple[str, str]] = []
    raw_refs = [whole_raw] if whole_raw else [m.group(0).rstrip(".,:") for m in raw_matches]
    for rref in raw_refs:
        assert rref is not None
        try:
            canon = resolve_repo_path(
                rref[:-1] if rref.endswith("/") else rref,
                repo_root=root, allowed_prefixes=("raw",), mode=EXISTING_FILE,
                require_regular_file=False, resolved_root=root, scope_cache=scope_cache,
            )
            refs.append(("raw", canon))
        except RepoPathError:
            errors.append(f"'{rref}' does not exist or is unsafe")
    for m in wiki_matches:
        wref = m.group(0)
        try:
            canon = resolve_repo_path(
                wref, repo_root=root, allowed_prefixes=("wiki",), mode=EXISTING_FILE,
                resolved_root=root, scope_cache=scope_cache,
            )
            refs.append(("wiki", canon))
        except RepoPathError:
            errors.append(f"'{wref}' does not exist or is unsafe")
    return refs, errors


def normalize_quote(text: str) -> str:
    text = text.lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("—", " ").replace("–", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", text)).strip()


def glossary_entry_lines(glossary_text: str | None = None) -> Iterator[tuple[str, str]]:
    """Yield (term, line) for every non-fenced, non-comment headed glossary entry."""
    if glossary_text is None:
        text, _err = read_meta("glossary")
        if text is None:
            return
    else:
        text = glossary_text
    term: str | None = None
    for raw in markdown_lines(authored_body_view(text)):
        line = raw.rstrip("\r\n")
        if line.startswith("### "):
            term = line[4:].strip()
        elif line.startswith(("# ", "## ")):
            term = None
        elif term is not None:
            yield term, line


_ADJ_PAGE_KEYS = ("accepted_orphans", "hub_pages", "reviewed_confidence_low", "reviewed_unconsumed_sources")
_ADJ_PAIR_KEYS = ("skipped_crossref_pairs", "reviewed_near_duplicates", "reviewed_recompile_candidates")
_ADJ_ALL_KEYS = frozenset((*_ADJ_PAGE_KEYS, *_ADJ_PAIR_KEYS, "reviewed_quotes", "reviewed_glossary_volatile"))


def read_adjudications(path: Path = ADJUDICATIONS_PATH) -> tuple[dict[str, object], str | None]:
    """Parse and validate wiki/_state/lint-adjudications.json."""
    if not path.exists():
        return {}, None
    try:
        raw = load_strict_json(path)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return {}, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return {}, "top level must be a JSON object"
    if unknown := sorted(k for k in set(raw) - _ADJ_ALL_KEYS if not k.startswith("_")):
        return {}, f"unknown top-level category key(s): {', '.join(unknown)}; suppression entries under an unrecognized key would silently detach"

    for key in sorted(_ADJ_ALL_KEYS):
        if key not in raw:
            continue
        entries = raw[key]
        if not isinstance(entries, list):
            return {}, f"'{key}' must be a JSON list of entries"
        for e in entries:
            if not isinstance(e, dict):
                return {}, f"every '{key}' entry must be a JSON object"
            if not isinstance(e.get("reason"), str) or not e["reason"].strip():
                return {}, f"every '{key}' entry needs a non-empty string 'reason' field"
            dval = e.get("date")
            if not isinstance(dval, str) or parse_iso_date(dval) is None:
                return {}, f"every '{key}' entry needs a real YYYY-MM-DD 'date' field (got {dval!r})"
            if key in _ADJ_PAGE_KEYS and not isinstance(e.get("page"), str):
                return {}, f"every '{key}' entry needs a string 'page' field"
            if key in _ADJ_PAIR_KEYS:
                pair = e.get("pair")
                if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair)):
                    return {}, f"every '{key}' entry needs a two-item string 'pair' field"
                if key == "reviewed_recompile_candidates":
                    for val in pair:
                        try:
                            validate_repo_path_syntax(val, allowed_root_files=(val,))
                            if val.startswith("wiki/") or not val.endswith(".md"):
                                raise RepoPathError("expected a wiki-relative .md path")
                        except RepoPathError as exc:
                            return {}, f"invalid recompile review path {val!r}: {exc}"
                    dkeys = ("compiled_sha256", "source_sha256")
                    if any(k in e for k in dkeys) and not all(isinstance(e.get(k), str) and SHA256_RE.fullmatch(e[k]) for k in dkeys):
                        return {}, "recompile review needs both compiled_sha256 and source_sha256 as lowercase SHA-256 digests"
            if key == "reviewed_quotes" and not (isinstance(e.get("page"), str) and isinstance(e.get("quote"), str)):
                return {}, "every 'reviewed_quotes' entry needs string 'page' and 'quote' fields"
            if key == "reviewed_glossary_volatile" and not (isinstance(e.get("term"), str) and isinstance(e.get("phrase"), str)):
                return {}, "every 'reviewed_glossary_volatile' entry needs string 'term' and 'phrase' fields"
    return raw, None


def _recompile_review_matches(entry: dict[str, object], parsed_pages: dict[Path, ParsedPage] | None = None) -> bool:
    root = Path.cwd().resolve()
    for page, key in zip(entry["pair"], ("compiled_sha256", "source_sha256")):  # type: ignore[arg-type]
        if key not in entry:
            return False
        try:
            rel = Path(resolve_repo_path(f"wiki/{page}", repo_root=root, allowed_prefixes=("wiki",), resolved_root=root))
            text = parsed_pages[rel].text if (parsed_pages is not None and rel in parsed_pages) else rel.read_text(encoding="utf-8")
            if sha256_bytes(canonical_authored_text(text).encode("utf-8")) != entry[key]:
                return False
        except (OSError, UnicodeError, ValueError):
            return False
    return True


def load_adjudications(
    parsed_pages: dict[Path, ParsedPage] | None = None,
    *,
    raw_adjudications: dict[str, object] | None = None,
) -> Adjudications:
    raw = raw_adjudications if raw_adjudications is not None else read_adjudications()[0]
    if not raw:
        return {k: set() for k in ("orphans", "hubs", "pairs", "confidence", "duplicates", "quotes", "recompile", "recompile_inactive", "glossary_volatile", "unconsumed_sources")}
    reviews = raw.get("reviewed_recompile_candidates", [])
    current_reviews = {tuple(e["pair"]) for e in reviews if _recompile_review_matches(e, parsed_pages)}  # type: ignore[union-attr]
    return {
        "orphans": {e["page"] for e in raw.get("accepted_orphans", [])},  # type: ignore[union-attr]
        "hubs": {e["page"] for e in raw.get("hub_pages", [])},  # type: ignore[union-attr]
        "pairs": {frozenset(e["pair"]) for e in raw.get("skipped_crossref_pairs", [])},  # type: ignore[union-attr]
        "confidence": {e["page"] for e in raw.get("reviewed_confidence_low", [])},  # type: ignore[union-attr]
        "duplicates": {frozenset(e["pair"]) for e in raw.get("reviewed_near_duplicates", [])},  # type: ignore[union-attr]
        "quotes": {(e["page"], normalize_quote(e["quote"])) for e in raw.get("reviewed_quotes", [])},  # type: ignore[union-attr]
        "recompile": current_reviews,
        "recompile_inactive": {tuple(e["pair"]) for e in reviews} - current_reviews,  # type: ignore[union-attr]
        "glossary_volatile": {(e["term"], e["phrase"].lower()) for e in raw.get("reviewed_glossary_volatile", [])},  # type: ignore[union-attr]
        "unconsumed_sources": {e["page"] for e in raw.get("reviewed_unconsumed_sources", [])},  # type: ignore[union-attr]
    }
