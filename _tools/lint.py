#!/usr/bin/env python3
"""Lint the wiki: Tier 1 (deterministic failures) and Tier 2 (ranked review candidates)."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from _fs import (
    HTTP_URL_RE,
    SHA256_RE,
    RepoPathError,
    is_http_url,
    load_json,
    meta_relpath,
    resolve_repo_path,
    sha256_bytes,
    state_relpath,
    validate_repo_path,
)
from _wiki_parse import (
    FACTORY_RULE_PAGES,
    FENCE_OPEN_RE,
    LINK_RE,
    META_PAGES,
    RAW_REPO_TOKEN_RE,
    WIKI_REPO_TOKEN_RE,
    ParsedPage,
    authored_body_view,
    canonical_authored_text,
    dangling_slugs,
    get_entity_pages,
    markdown_lines,
    markdown_structure_view,
    parse_log_entry_date,
)
from review_due import parse_iso_date
from wiki_evidence import EvidenceError, extract_evidence_source_slugs
from wiki_provenance import (
    MANIFEST_PATH,
    validate_live_provenance,
    validate_restored_provenance,
    validate_staged_provenance,
)
from wiki_registries import (
    EntityCatalog,
    RegistryError,
    load_entity_catalog,
    load_wiki_schema_vocabularies,
    validate_configured_layout,
)

LintFailure = tuple[str, str, str]
LintFailures = list[LintFailure]
Adjudications = dict[str, set[Any]]

WIKI_ROOT = Path("wiki")
ADJUDICATIONS_PATH = state_relpath("lint-adjudications.json")
LOG_ROTATION_WARN_LINES = 600
LOG_ROTATION_WARN_BYTES = 100_000

ENTITY_CATALOG = load_entity_catalog()
SCHEMA_VOCABULARIES = load_wiki_schema_vocabularies()
FOLDER_TYPE = ENTITY_CATALOG.folder_types
ROOT_ALLOWED_FILES = frozenset({".gitignore", "AGENTS.md", "LICENSE", "README.md", "pyproject.toml"})
ROOT_ALLOWED_DIRS = frozenset({
    ".agents", ".git", ".github", "_meta", "_tools", "deliverables", "raw",
    "tmp", "wiki", "workflows",
})
WIKI_ALLOWED_FILES = frozenset(f"{n}.md" for n in META_PAGES)
WIKI_INTERNAL_DIRS = frozenset({"_archive", "_state"})
WIKI_STATE_ALLOWED_FILES = frozenset({"lint-adjudications.json", "raw-artifacts.json"})
RAW_ALLOWED_FILES = frozenset({".gitkeep", "README.md"})
VALID_CONFIDENCE = frozenset(SCHEMA_VOCABULARIES.confidence)
VALID_SOURCE_TYPE = frozenset(SCHEMA_VOCABULARIES.source_types)
VALID_AUTHORITY_KIND = frozenset(SCHEMA_VOCABULARIES.authority_kinds)
VALID_AUTHORITY_FRESHNESS = frozenset(SCHEMA_VOCABULARIES.authority_freshness)
AUTHORITY_ANCHOR_FIELDS = ("authority_ref", "authority_freshness", "verify_before_action", "last_verified")
AUTHORITY_METADATA_FIELDS = ("authority_kind",) + AUTHORITY_ANCHOR_FIELDS
BASE_KEYS = frozenset({"title", "type", "created", "updated", "sources", "tags", "confidence"})
RELATED_LABELS = frozenset(SCHEMA_VOCABULARIES.related_label_names)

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
STRAY_TAG_EXACT = frozenset({"</content>", "</invoke>"})
_SYNTHESIS_CITE_RE = re.compile(r"\(\s*(?:[^()]*?[;,]\s*)?sources?:([^)]*)\)", re.I)
_DISAGREEMENT_HEADING_RE = re.compile(r"^##+[ \t]+Disagreement\b", re.M | re.I)
_OPEN_QUESTIONS_HEADING_RE = re.compile(r"^##+ Open [Qq]uestions", re.M)
_RELATED_LABEL_RE = re.compile(r"^-\s+([A-Za-z][A-Za-z ]*?):\s")
_MD_LINK_RE = re.compile(r"(?<!\!)\[(?:\\.|[^\[\]])*\]\(((?:[^()\s]|\([^()\s]*\))+)(?:\s[^)]*)?\)")
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_ALLOWED_LOCAL_PREFIXES = tuple(sorted(ROOT_ALLOWED_DIRS - {".git"}))

_ADJ_PAGE_KEYS = ("accepted_orphans", "hub_pages", "reviewed_confidence_low", "reviewed_unconsumed_sources")
_ADJ_PAIR_KEYS = ("skipped_crossref_pairs", "reviewed_near_duplicates", "reviewed_recompile_candidates")
_ADJ_ALL_KEYS = frozenset((*_ADJ_PAGE_KEYS, *_ADJ_PAIR_KEYS, "reviewed_quotes", "reviewed_glossary_volatile"))


class PageContext:
    __slots__ = ("path", "rel", "stem", "folder", "parsed", "valid_slugs", "source_slugs", "repo_root", "folder_types")

    def __init__(
        self,
        path: Path,
        parsed: ParsedPage,
        valid_slugs: Collection[str],
        source_slugs: Collection[str],
        repo_root: Path,
        folder_types: Mapping[str, str],
    ) -> None:
        self.path = path
        self.rel = str(path.relative_to(WIKI_ROOT))
        self.stem = path.stem
        self.folder = path.parent.name if path.parent != WIKI_ROOT else None
        self.parsed = parsed
        self.valid_slugs = valid_slugs
        self.source_slugs = source_slugs
        self.repo_root = repo_root
        self.folder_types = folder_types


def fm_scalar(value: str | None) -> str:
    if value is None:
        return ""
    val = value.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1].strip()
    return val


def normalize_quote(text: str) -> str:
    text = text.lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("—", " ").replace("–", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", text)).strip()


def read_meta(name: str, meta_texts: dict[str, str] | None = None) -> tuple[str | None, str | None]:
    if meta_texts is not None and name in meta_texts:
        return meta_texts[name], None
    path = WIKI_ROOT / f"{name}.md"
    if not path.exists():
        return None, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read UTF-8: {exc}"
    if meta_texts is not None:
        meta_texts[name] = text
    return text, None


def glossary_entry_lines(glossary_text: str | None = None) -> Iterator[tuple[str, str]]:
    text = glossary_text if glossary_text is not None else read_meta("glossary")[0]
    if text is None:
        return
    term: str | None = None
    for raw in markdown_lines(authored_body_view(text)):
        line = raw.rstrip("\r\n")
        if line.startswith("### "):
            term = line[4:].strip()
        elif line.startswith(("# ", "## ")):
            term = None
        elif term is not None:
            yield term, line


def is_nonrepository_source_reference(value: str) -> bool:
    return bool(SOURCE_NONSLUG_PREFIX_RE.match(value)) or is_http_url(value)


def source_repo_references(item: str, *, repo_root: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """Resolve raw/ and wiki/*.md provenance paths inside one sources: item."""
    if is_nonrepository_source_reference(item):
        return [], []
    whole_raw = item if item.startswith("raw/") else None
    raw_matches = [] if whole_raw else list(RAW_REPO_TOKEN_RE.finditer(item))
    wiki_matches = list(WIKI_REPO_TOKEN_RE.finditer(item))
    safe_spans = [(0, len(item))] if whole_raw else [m.span() for m in (*raw_matches, *wiki_matches)]

    scan = HTTP_URL_RE.sub(lambda m: "\x00" * (m.end() - m.start()), item)
    errors: list[str] = []
    for m in re.finditer(r"(?:raw|wiki)[\\/]", scan, re.IGNORECASE):
        if not any(s <= m.start() < e for s, e in safe_spans):
            errors.append(f"unsafe repository path expression in {item!r}")
            break
    if not whole_raw and not raw_matches and not wiki_matches and not errors and (
        "/" in item or "\\" in item or item.startswith((".", "~"))
        or (not any(c.isspace() for c in item) and Path(item).suffix)
    ):
        errors.append(f"unsafe provenance path expression: {item!r}")

    refs: list[tuple[str, str]] = []
    for rref in ([whole_raw] if whole_raw else [m.group(0).rstrip(".,:") for m in raw_matches]):
        assert rref is not None
        try:
            canon = resolve_repo_path(
                rref[:-1] if rref.endswith("/") else rref,
                repo_root=repo_root, allowed_prefixes=("raw",), require_file=False,
            )
            refs.append(("raw", canon))
        except RepoPathError:
            errors.append(f"'{rref}' does not exist or is unsafe")
    for m in wiki_matches:
        wref = m.group(0)
        try:
            refs.append(("wiki", resolve_repo_path(wref, repo_root=repo_root, allowed_prefixes=("wiki",))))
        except RepoPathError:
            errors.append(f"'{wref}' does not exist or is unsafe")
    return refs, errors


# --------------------------- Tier-1 Page Checks ---------------------------


def _check_page(ctx: PageContext) -> LintFailures:
    fails: LintFailures = []
    if not KEBAB_RE.match(ctx.stem):
        fails.append(("filename", ctx.rel, "not kebab-case"))
    if DATE_PREFIX_RE.match(ctx.stem):
        fails.append(("filename", ctx.rel, "has date prefix"))
    if ctx.folder is not None and ctx.folder not in ctx.folder_types:
        fails.append(("entity-folder", ctx.rel, f"unknown folder '{ctx.folder}'"))

    fm = ctx.parsed.fm
    if fm is None:
        detail = "missing or malformed frontmatter" + (f": {ctx.parsed.fm_error}" if ctx.parsed.fm_error else "")
        fails.append(("frontmatter", ctx.rel, detail))
        return fails

    required = set(BASE_KEYS) | ({"source_type"} if ctx.folder == "sources" else {"agent_use_cases"})
    if missing := sorted(required - set(fm)):
        fails.append(("frontmatter", ctx.rel, "missing keys: " + ", ".join(missing)))
    for key in sorted(({"title", "type", "created", "updated", "confidence"} | ({"source_type"} if ctx.folder == "sources" else set())) & set(fm)):
        if not fm_scalar(fm[key]):
            fails.append(("frontmatter", ctx.rel, f"{key} must be a nonempty scalar"))
    if "agent_use_cases" in required and "agent_use_cases" in fm and not ctx.parsed.fm_lists.get("agent_use_cases"):
        fails.append(("frontmatter", ctx.rel, "agent_use_cases has no list items"))

    expected_type = ctx.folder_types.get(ctx.folder or "")
    actual_type = fm_scalar(fm.get("type"))
    if "type" in fm and expected_type and actual_type != expected_type:
        fails.append(("type", ctx.rel, f"type '{actual_type}' != folder type '{expected_type}'"))

    conf = fm_scalar(fm.get("confidence"))
    if conf and conf not in VALID_CONFIDENCE:
        fails.append(("confidence", ctx.rel, f"invalid value '{conf}'"))

    if ctx.folder == "sources":
        st = fm_scalar(fm.get("source_type"))
        if st and st not in VALID_SOURCE_TYPE:
            fails.append(("source-type", ctx.rel, f"invalid value '{st}'"))
    elif "source_type" in fm:
        fails.append(("source-type", ctx.rel, "source_type set on non-source page"))

    for k in ("created", "updated", "review_by"):
        raw = fm_scalar(fm.get(k))
        if raw and parse_iso_date(raw) is None:
            fails.append(("date", ctx.rel, f"{k} '{raw}' is not a real YYYY-MM-DD date"))

    fails.extend(_check_authority(ctx, fm))

    for item in ctx.parsed.source_items:
        if is_nonrepository_source_reference(item):
            continue
        refs, errs = source_repo_references(item, repo_root=ctx.repo_root)
        fails.extend(("source-ref", ctx.rel, e) for e in errs)
        if not refs and not errs:
            if KEBAB_RE.match(item):
                if item not in ctx.source_slugs:
                    fails.append(("source-ref", ctx.rel, f"source '{item}' matches no wiki/sources/ page"))
            else:
                fails.append(("source-ref", ctx.rel, f"unclassified provenance reference: {item!r}"))

    for slug in LINK_RE.findall(ctx.parsed.authored_link_view):
        if not slug.endswith("/") and slug not in ctx.valid_slugs:
            fails.append(("dangling-link", ctx.rel, f"[[{slug}]] resolves to nothing"))

    for item in ctx.parsed.source_items:
        if item in {"synthesis", "wiki/synthesis.md"} or "synthesis" in LINK_RE.findall(item):
            fails.append(("synthesis-as-source", ctx.rel, "sources: cites synthesis ledger; cite original pages"))
    ev = ctx.parsed.evidentiary_view
    for m in _SYNTHESIS_CITE_RE.finditer(ev):
        if "synthesis" in LINK_RE.findall(m.group(1)):
            fails.append(("synthesis-as-source", ctx.rel, "body cites [[synthesis]] as a source"))

    if ctx.folder != "sources":
        for ln, _raw, vis in ctx.parsed.evidentiary_line_views():
            try:
                extract_evidence_source_slugs(vis)
            except EvidenceError as exc:
                fails.append(("citation-tag", ctx.rel, f"line {ln}: {exc}"))
        if not _OPEN_QUESTIONS_HEADING_RE.search(ev):
            fails.append(("open-questions", ctx.rel, "missing Open questions / gaps section"))

    for body in ctx.parsed.masked_section_bodies("Related pages"):
        for line in markdown_lines(body):
            lm = _RELATED_LABEL_RE.match(line)
            if lm and "[[" in line and lm.group(1) not in RELATED_LABELS:
                fails.append(("related-label", ctx.rel, f"'{lm.group(1)}:' is not an allowed relationship label"))

    if conf in ("low", "contested"):
        if not re.search(r"confidence", ev, re.I):
            fails.append(("confidence-restate", ctx.rel, f"confidence '{conf}' not restated in body"))
        if conf == "contested" and not _DISAGREEMENT_HEADING_RE.search(ev):
            fails.append(("confidence-restate", ctx.rel, "contested page lacks a Disagreement section"))

    return fails


def _check_authority(ctx: PageContext, fm: dict[str, str]) -> LintFailures:
    fails: LintFailures = []
    kind = fm_scalar(fm.get("authority_kind"))
    freshness = fm_scalar(fm.get("authority_freshness"))
    verify = fm_scalar(fm.get("verify_before_action"))
    verified = fm_scalar(fm.get("last_verified"))
    ref = fm_scalar(fm.get("authority_ref"))

    if "authority_kind" in fm and kind not in VALID_AUTHORITY_KIND:
        fails.append(("authority-field-values", ctx.rel, f"authority_kind '{kind}' is not accepted"))
    if "authority_freshness" in fm and freshness not in VALID_AUTHORITY_FRESHNESS:
        fails.append(("authority-field-values", ctx.rel, f"authority_freshness '{freshness}' is not accepted"))
    if "verify_before_action" in fm and verify not in {"true", "false"}:
        fails.append(("authority-field-values", ctx.rel, "verify_before_action must be true or false"))
    if "last_verified" in fm and parse_iso_date(verified) is None:
        fails.append(("authority-field-values", ctx.rel, f"last_verified '{verified}' is not YYYY-MM-DD"))
    if (present := [k for k in AUTHORITY_ANCHOR_FIELDS if k in fm]) and "authority_kind" not in fm:
        fails.append(("authority-kind-anchor", ctx.rel, "authority metadata without authority_kind: " + ", ".join(present)))

    def _exists_under(prefixes: tuple[str, ...], *, root_files: frozenset[str] = frozenset(), require_file: bool = True) -> bool:
        try:
            resolve_repo_path(ref, repo_root=ctx.repo_root, allowed_prefixes=prefixes, allowed_root_files=root_files, require_file=require_file)
            return True
        except RepoPathError:
            return False

    if kind in VALID_AUTHORITY_KIND:
        if kind != "none" and not ref:
            fails.append(("authority-ref-required", ctx.rel, f"authority_ref required for authority_kind '{kind}'"))
        elif kind == "none" and ref:
            fails.append(("authority-ref-shape", ctx.rel, "authority_kind 'none' forbids authority_ref"))
        elif ref:
            if kind == "raw-source" and not _exists_under(("raw",), require_file=False):
                fails.append(("authority-ref-shape", ctx.rel, f"raw-source authority_ref '{ref}' must exist under raw/"))
            elif kind == "source-page" and (not ref.endswith(".md") or not _exists_under(("wiki/sources",))):
                fails.append(("authority-ref-shape", ctx.rel, f"source-page authority_ref '{ref}' must exist under wiki/sources/"))
            elif kind == "owner-page" and (not ref.endswith(".md") or ref.startswith("wiki/sources/") or not _exists_under(("wiki",))):
                fails.append(("authority-ref-shape", ctx.rel, f"owner-page authority_ref '{ref}' must be a non-source wiki/*.md file"))
            elif kind == "external-url" and not is_http_url(ref):
                fails.append(("authority-ref-shape", ctx.rel, f"external-url authority_ref '{ref}' must be http(s)://"))
            elif kind == "local-resource" and not ref.lower().startswith("source:") and not _exists_under(_ALLOWED_LOCAL_PREFIXES, root_files=ROOT_ALLOWED_FILES, require_file=False):
                fails.append(("authority-ref-shape", ctx.rel, f"local-resource authority_ref '{ref}' must exist or start with source:"))
            elif kind == "mixed" and not ref.lower().startswith("source:") and not is_http_url(ref):
                path_shaped = "/" in ref or "\\" in ref or ref.startswith((".", "~")) or ref in ROOT_ALLOWED_FILES
                if path_shaped and not _exists_under(_ALLOWED_LOCAL_PREFIXES, root_files=ROOT_ALLOWED_FILES, require_file=False):
                    fails.append(("authority-ref-shape", ctx.rel, f"mixed authority_ref '{ref}' is an unsafe repo path"))

    if ctx.folder == "sources" and any(k in fm for k in AUTHORITY_METADATA_FIELDS):
        if kind in VALID_AUTHORITY_KIND and kind not in {"raw-source", "external-url", "mixed"}:
            fails.append(("source-page-authority", ctx.rel, "source pages must use raw-source, external-url, or mixed"))
        if freshness in VALID_AUTHORITY_FRESHNESS and freshness != "immutable-source":
            fails.append(("source-page-authority", ctx.rel, "source pages may only set authority_freshness to immutable-source"))
    if freshness == "predictive" and not fm_scalar(fm.get("review_by")):
        fails.append(("predictive-review-enrollment", ctx.rel, "authority_freshness 'predictive' requires review_by"))
    return fails


# --------------------------- Repo & Governance Checks ---------------------------


def _load_active_catalog(cwd: Path) -> tuple[EntityCatalog, LintFailures]:
    target = meta_relpath("entity-catalog.json")
    try:
        return load_entity_catalog(cwd / target), []
    except RegistryError as exc:
        return ENTITY_CATALOG, [("entity-configuration", str(target), str(exc))]


def _check_folder_structure(cwd: Path, catalog: EntityCatalog) -> LintFailures:
    fails: LintFailures = []
    skip_dirs = {".git", "raw", "tmp", "deliverables", ".venv", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk("."):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        if ".DS_Store" in filenames:
            fails.append(("os-metadata", str(Path(dirpath) / ".DS_Store"), "remove Finder metadata file"))

    for p in sorted(Path(".").iterdir()):
        if p.is_symlink():
            fails.append(("repo-structure", p.name, "unexpected top-level symlink"))
        elif p.is_dir() and p.name not in ROOT_ALLOWED_DIRS:
            fails.append(("repo-structure", p.name, "unexpected top-level directory"))
        elif p.is_file() and p.name not in ROOT_ALLOWED_FILES:
            fails.append(("repo-structure", p.name, "unexpected top-level file"))

    allowed_entity_dirs = frozenset(catalog.folder_types)
    if WIKI_ROOT.exists():
        for p in sorted(WIKI_ROOT.iterdir()):
            if p.is_symlink():
                fails.append(("wiki-structure", str(p), "unexpected wiki/ symlink"))
            elif p.is_dir():
                if p.name in WIKI_INTERNAL_DIRS:
                    if p.name == "_state":
                        for e in sorted(p.iterdir()):
                            if e.is_symlink() or not e.is_file() or e.name not in WIKI_STATE_ALLOWED_FILES:
                                fails.append(("wiki-structure", str(e), "unexpected wiki/_state/ entry"))
                    elif p.name == "_archive":
                        for e in sorted(p.rglob("*")):
                            if e.is_symlink():
                                fails.append(("wiki-structure", str(e), "unexpected wiki/_archive/ symlink"))
                elif p.name not in allowed_entity_dirs:
                    fails.append(("wiki-structure", str(p), "unexpected wiki/ folder"))
                else:
                    for e in sorted(p.iterdir()):
                        if e.is_symlink() or e.is_dir() or (e.name != ".gitkeep" and e.suffix != ".md"):
                            fails.append(("wiki-structure", str(e), "entity folders may contain only direct .md files"))
            elif p.is_file() and p.name not in WIKI_ALLOWED_FILES:
                fails.append(("wiki-structure", str(p), "unexpected wiki/ root file"))

    for problem in validate_configured_layout(cwd, catalog):
        fails.append(("entity-configuration", "wiki/domain.md", problem))

    bpath = meta_relpath("raw-buckets.json")
    raw_allowed: set[str] | None = None
    try:
        raw_allowed = set(load_json(bpath)["buckets"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        fails.append(("raw-buckets", str(bpath), f"invalid raw-buckets.json: {exc}"))
    raw_present: set[str] = set()
    if Path("raw").exists():
        for p in sorted(Path("raw").iterdir()):
            if p.is_symlink():
                fails.append(("raw-structure", str(p), "unexpected raw/ symlink"))
            elif p.is_dir():
                raw_present.add(p.name)
                if not KEBAB_RE.match(p.name) or (raw_allowed is not None and p.name not in raw_allowed):
                    fails.append(("raw-structure", str(p), f"unregistered or non-kebab raw/ folder (see {bpath})"))
            elif p.is_file() and p.name not in RAW_ALLOWED_FILES:
                fails.append(("raw-structure", str(p), "loose raw/ file; place in a registered bucket"))
    if raw_allowed is not None:
        for name in sorted(raw_allowed - raw_present):
            fails.append(("raw-structure", f"raw/{name}", "registered raw/ bucket is missing from disk"))
    return fails


def _check_workflow_links(repo_root: Path) -> LintFailures:
    """Verify relative Markdown links in AGENTS.md, README.md, _meta/references.md, and workflows/**/*.md resolve."""
    fails: LintFailures = []
    docs: list[Path] = [
        repo_root / n for n in ("AGENTS.md", "README.md", "_meta/references.md") if (repo_root / n).is_file()
    ]
    if (repo_root / "workflows").is_dir():
        docs.extend(sorted((repo_root / "workflows").rglob("*.md")))
    for doc in docs:
        rel = doc.relative_to(repo_root).as_posix()
        text = doc.read_text(encoding="utf-8")
        vis = markdown_structure_view(text)
        for m in _MD_LINK_RE.finditer(vis):
            target = text[m.start(1) : m.end(1)].strip().strip("<>").split("#", 1)[0].split("?", 1)[0]
            if not target or _URI_SCHEME_RE.match(target):
                continue
            cand = (doc.parent / target).resolve()
            if not cand.is_relative_to(repo_root):
                fails.append(("workflow-link", rel, f"link escapes repo: {target}"))
            elif cand.suffix.lower() == ".md" and not cand.is_file():
                fails.append(("workflow-link", rel, f"broken link: {target}"))
    return fails


def _check_no_tracked_raw() -> LintFailures:
    cwd = Path.cwd().resolve()
    if not any((c / ".git").exists() for c in (cwd, *cwd.parents)):
        return []
    out = subprocess.run(["git", "ls-files", "-z", "--", ":(icase)raw"], capture_output=True, timeout=10, check=False)
    if out.returncode != 0:
        return [("raw-tracked", "raw/", "git ls-files failed")]
    allowed = {"raw/.gitkeep", "raw/readme.md"}
    return [
        ("raw-tracked", p, "raw/ artifact tracked in git")
        for p in out.stdout.decode("utf-8", "replace").split("\0")
        if p and p.lower() not in allowed and not p.lower().endswith("/.gitkeep")
    ]


def _check_log_headers(meta_texts: dict[str, str]) -> LintFailures:
    text, err = read_meta("log", meta_texts)
    if err:
        return [("log-entry-header", str(WIKI_ROOT / "log.md"), err)]
    if text is None:
        return []
    fails: LintFailures = []
    close_re: re.Pattern[str] | None = None
    for i, raw in enumerate(markdown_lines(text), 1):
        line = raw.rstrip("\r\n")
        if close_re is not None:
            if close_re.match(line):
                close_re = None
            elif line.startswith("## "):
                fails.append(("log-entry-header", "wiki/log.md", f"line {i}: fenced '## ' line"))
            continue
        if fm := FENCE_OPEN_RE.match(line):
            run = fm.group(1)
            close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(run[0])}{{{len(run)},}}[ \t]*$")
        elif line.startswith("## ") and parse_log_entry_date(line) is None:
            fails.append(("log-entry-header", "wiki/log.md", f"line {i}: unrecognized log header: {line.strip()!r}"))
    return fails


def read_adjudications(path: Path = ADJUDICATIONS_PATH) -> tuple[dict[str, Any], str | None]:
    if not path.exists():
        return {}, None
    try:
        raw = load_json(path)
    except (OSError, ValueError) as exc:
        return {}, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return {}, "top level must be a JSON object"
    if unknown := sorted(k for k in set(raw) - _ADJ_ALL_KEYS if not k.startswith("_")):
        return {}, f"unknown category key(s): {', '.join(unknown)}"
    for key in sorted(_ADJ_ALL_KEYS & set(raw)):
        entries = raw[key]
        if not isinstance(entries, list):
            return {}, f"'{key}' must be a list"
        for e in entries:
            if not isinstance(e, dict) or not isinstance(e.get("reason"), str) or not e["reason"].strip():
                return {}, f"'{key}' entry needs non-empty reason"
            if not isinstance(e.get("date"), str) or parse_iso_date(e["date"]) is None:
                return {}, f"'{key}' entry needs YYYY-MM-DD date"
            if key in _ADJ_PAGE_KEYS and not isinstance(e.get("page"), str):
                return {}, f"'{key}' entry needs string page"
            if key in _ADJ_PAIR_KEYS:
                pair = e.get("pair")
                if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair)):
                    return {}, f"'{key}' entry needs 2-item string pair"
                if key == "reviewed_recompile_candidates":
                    for val in pair:
                        try:
                            validate_repo_path(val)
                            if val.startswith("wiki/") or not val.endswith(".md"):
                                raise RepoPathError("expected wiki-relative .md")
                        except RepoPathError as exc:
                            return {}, f"invalid recompile path {val!r}: {exc}"
                    dkeys = ("compiled_sha256", "source_sha256")
                    if any(k in e for k in dkeys) and not all(isinstance(e.get(k), str) and SHA256_RE.fullmatch(e[k]) for k in dkeys):
                        return {}, "recompile review needs valid compiled_sha256 and source_sha256"
            if key == "reviewed_quotes" and not (isinstance(e.get("page"), str) and isinstance(e.get("quote"), str)):
                return {}, "reviewed_quotes needs page and quote"
            if key == "reviewed_glossary_volatile" and not (isinstance(e.get("term"), str) and isinstance(e.get("phrase"), str)):
                return {}, "reviewed_glossary_volatile needs term and phrase"
    return raw, None


def _recompile_matches(entry: dict[str, Any], parsed_pages: dict[Path, ParsedPage] | None) -> bool:
    root = Path.cwd().resolve()
    for page, key in zip(entry["pair"], ("compiled_sha256", "source_sha256"), strict=True):
        if key not in entry:
            return False
        try:
            rel = Path(resolve_repo_path(f"wiki/{page}", repo_root=root, allowed_prefixes=("wiki",)))
            text = parsed_pages[rel].text if (parsed_pages and rel in parsed_pages) else rel.read_text("utf-8")
            if sha256_bytes(canonical_authored_text(text).encode("utf-8")) != entry[key]:
                return False
        except (OSError, ValueError):
            return False
    return True


def load_adjudications(
    parsed_pages: dict[Path, ParsedPage] | None = None,
    *,
    raw_adjudications: dict[str, Any] | None = None,
) -> Adjudications:
    raw = raw_adjudications if raw_adjudications is not None else read_adjudications()[0]
    reviews = raw.get("reviewed_recompile_candidates", [])
    current_reviews = {tuple(e["pair"]) for e in reviews if _recompile_matches(e, parsed_pages)}
    return {
        "orphans": {e["page"] for e in raw.get("accepted_orphans", [])},
        "hubs": {e["page"] for e in raw.get("hub_pages", [])},
        "pairs": {frozenset(e["pair"]) for e in raw.get("skipped_crossref_pairs", [])},
        "confidence": {e["page"] for e in raw.get("reviewed_confidence_low", [])},
        "duplicates": {frozenset(e["pair"]) for e in raw.get("reviewed_near_duplicates", [])},
        "quotes": {(e["page"], normalize_quote(e["quote"])) for e in raw.get("reviewed_quotes", [])},
        "recompile": current_reviews,
        "recompile_inactive": {tuple(e["pair"]) for e in reviews} - current_reviews,
        "glossary_volatile": {(e["term"], e["phrase"].lower()) for e in raw.get("reviewed_glossary_volatile", [])},
        "unconsumed_sources": {e["page"] for e in raw.get("reviewed_unconsumed_sources", [])},
    }


def parse_index_targets(meta_texts: dict[str, str]) -> tuple[set[str], list[str], LintFailures]:
    text, err = read_meta("index", meta_texts)
    if err:
        return set(), [], [("index", str(WIKI_ROOT / "index.md"), err)]
    if text is None:
        return set(), [], []
    seen: set[str] = set()
    dups: set[str] = set()
    for t in re.findall(r"\]\(([^)]+?\.md)\)", authored_body_view(text)):
        (dups if t in seen else seen).add(t)
    return seen, sorted(dups), []


def run_tier1_lint(
    entity_pages: Sequence[Path] | None = None,
    *,
    provenance_view: str = "none",
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
    adjudications_out: dict[str, Any] | None = None,
    preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None,
) -> tuple[LintFailures, dict[Path, ParsedPage], dict[str, str]]:
    local_parsed = parsed_pages if parsed_pages is not None else {}
    local_meta = meta_texts if meta_texts is not None else {}
    cwd = Path.cwd().resolve()
    active_catalog, cat_fails = _load_active_catalog(cwd)
    active_folder_types = active_catalog.folder_types

    regular = [
        p for p in (entity_pages if entity_pages is not None else get_entity_pages(WIKI_ROOT))
        if not p.is_symlink() and p.is_file()
    ]
    rule_slugs = {slug for slug, rel in FACTORY_RULE_PAGES.items() if (cwd / rel).is_file()}
    valid_slugs = {p.stem for p in regular} | META_PAGES | rule_slugs
    source_slugs = {p.stem for p in regular if p.parent.name == "sources"}

    fails: LintFailures = list(cat_fails)
    encoding_fails: dict[Path, LintFailure] = {}
    preloaded_sources: dict[str, bytes] = {}
    for p in regular:
        if p in local_parsed:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        try:
            raw = p.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            encoding_fails[p] = ("encoding", rel, f"not valid UTF-8: {exc}")
            continue
        local_parsed[p] = ParsedPage(p, text)
        if p.parent.name == "sources":
            preloaded_sources[f"wiki/{rel}"] = raw

    fails.extend(_check_folder_structure(cwd, active_catalog))
    fails.extend(_check_no_tracked_raw())
    fails.extend(_check_workflow_links(cwd))
    for name in sorted(META_PAGES):
        _, err = read_meta(name, local_meta)
        if err:
            fails.append(("meta-encoding", str(WIKI_ROOT / f"{name}.md"), err))
    fails.extend(_check_log_headers(local_meta))

    for p in sorted(set(local_parsed) | {WIKI_ROOT / f"{n}.md" for n in META_PAGES if (WIKI_ROOT / f"{n}.md").is_file()}):
        p_text = local_parsed[p].text if p in local_parsed else (read_meta(p.stem, local_meta)[0] or "")
        if "</content>" in p_text or "</invoke>" in p_text or "<parameter" in p_text:
            rel = str(p.relative_to(WIKI_ROOT))
            for i, line in enumerate(markdown_lines(authored_body_view(p_text)), 1):
                s = line.strip()
                if s in STRAY_TAG_EXACT or s.startswith("<parameter"):
                    fails.append(("stray-tag", rel, f"line {i}: stray tool-call artifact '{s}'"))

    idx_targets, idx_dups, idx_fails = parse_index_targets(local_meta)
    fails.extend(idx_fails)

    if provenance_view == "restored":
        prov_issues = validate_restored_provenance(cwd, preverified_raw_digests=preverified_raw_digests)
    elif provenance_view == "git":
        prov_issues = validate_staged_provenance(cwd)
    elif provenance_view == "live":
        prov_issues = validate_live_provenance(cwd, preloaded_sources=preloaded_sources)
    else:
        prov_issues = ()
    fails.extend(("raw-provenance", MANIFEST_PATH, i) for i in prov_issues)

    for name in sorted(META_PAGES - {"log"}):
        meta_text, _ = read_meta(name, local_meta)
        if meta_text is not None:
            for slug in sorted(set(dangling_slugs(meta_text, valid_slugs))):
                fails.append(("meta-dangling-link", f"{name}.md: [[{slug}]]", "resolves to nothing"))

    by_stem: dict[str, list[Path]] = {}
    for p in regular:
        by_stem.setdefault(p.stem, []).append(p)
    for stem, ps in sorted(by_stem.items()):
        if len(ps) > 1:
            others = ", ".join(str(q.relative_to(WIKI_ROOT)) for q in ps)
            for p in ps:
                fails.append(("duplicate-stem", str(p.relative_to(WIKI_ROOT)), f"stem '{stem}' shared by: {others}"))

    entity_rels: set[str] = set()
    for p in regular:
        rel = str(p.relative_to(WIKI_ROOT))
        entity_rels.add(rel)
        if p in encoding_fails:
            fails.append(encoding_fails[p])
            continue
        fails.extend(_check_page(PageContext(p, local_parsed[p], valid_slugs, source_slugs, cwd, active_folder_types)))

    existing_meta = {n for n in WIKI_ALLOWED_FILES if (WIKI_ROOT / n).is_file()}
    if not idx_fails:
        for r in sorted(entity_rels - idx_targets):
            fails.append(("index-missing", r, "no row in index.md"))
        for t in sorted(idx_targets - entity_rels - existing_meta):
            if "://" not in t:
                fails.append(("index-stale", t, "index.md row points to missing page"))
        for t in idx_dups:
            if "://" not in t and t not in existing_meta:
                fails.append(("index-duplicate", t, "multiple index.md rows point to this page"))

    adj_path = state_relpath("lint-adjudications.json")
    raw_adj, adj_err = read_adjudications(adj_path)
    if adjudications_out is not None and not adj_err:
        adjudications_out.update(raw_adj)
    if adj_err:
        fails.append(("adjudication-file", str(adj_path), adj_err))
    else:
        referenced = [e["page"] for k in (*_ADJ_PAGE_KEYS, "reviewed_quotes") for e in raw_adj.get(k, [])]
        referenced += [p for k in ("skipped_crossref_pairs", "reviewed_near_duplicates") for e in raw_adj.get(k, []) for p in e["pair"]]
        for page in sorted(set(referenced)):
            if page not in entity_rels:
                fails.append(("adjudication-stale", str(adj_path), f"entry references missing page '{page}'"))
        for e in raw_adj.get("reviewed_recompile_candidates", []):
            comp, src = e["pair"]
            if comp not in entity_rels or Path(comp).parent.name == "sources":
                fails.append(("adjudication-stale", str(adj_path), f"invalid compiled page '{comp}'"))
            if src not in entity_rels or Path(src).parent.name != "sources":
                fails.append(("adjudication-stale", str(adj_path), f"invalid source page '{src}'"))
        if gv := raw_adj.get("reviewed_glossary_volatile", []):
            terms = {t for t, _ in glossary_entry_lines(local_meta.get("glossary"))}
            for e in gv:
                if e["term"] not in terms or not VOLATILE_STATUS_RE.fullmatch(e["phrase"]):
                    fails.append(("adjudication-stale", str(adj_path), f"invalid glossary_volatile entry {e['term']!r}"))

    return list(dict.fromkeys(fails)), local_parsed, local_meta


def main(argv: list[str] | None = None) -> int:
    from lint_signals import TIER2_SIGNALS, run_tier2_lint

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--strict", action="store_true", help="Fail on Tier-2 candidates too.")
    ap.add_argument("--tier1", action="store_true", help="Run Tier 1 only.")
    ap.add_argument("--restored-tree", action="store_true", help="Validate restored raw/source closure.")
    ap.add_argument("--git-view", action="store_true", help="Validate staged manifest and source closure.")
    args = ap.parse_args(argv)
    if (args.restored_tree or args.git_view) and not args.tier1:
        ap.error("--restored-tree and --git-view require --tier1")
    if args.restored_tree and args.git_view:
        ap.error("--restored-tree and --git-view are mutually exclusive")
    if not WIKI_ROOT.exists():
        print(f"Error: 'wiki/' not found in {Path.cwd()}", file=sys.stderr)
        return 2

    entity_pages = [p for p in get_entity_pages(WIKI_ROOT) if not p.is_symlink() and p.is_file()]
    meta_texts: dict[str, str] = {}
    parsed_pages: dict[Path, ParsedPage] = {}
    raw_adj: dict[str, Any] = {}

    print(f"Wiki lint: {len(entity_pages)} entity pages\n")
    t1, _, _ = run_tier1_lint(
        entity_pages,
        provenance_view="restored" if args.restored_tree else ("git" if args.git_view else "live"),
        parsed_pages=parsed_pages,
        meta_texts=meta_texts,
        adjudications_out=raw_adj,
    )
    print("TIER 1  (deterministic; must fix)")
    if not t1:
        print("  all checks passed")
    else:
        by_chk: dict[str, list[tuple[str, str]]] = {}
        for chk, page, detail in t1:
            by_chk.setdefault(chk, []).append((page, detail))
        for chk in sorted(by_chk):
            rows = by_chk[chk]
            print(f"  [{chk}]  {len(rows)}")
            for page, detail in rows[:25]:
                print(f"      {page}: {detail}")
            if len(rows) > 25:
                print(f"      ... and {len(rows) - 25} more")
    print()

    t2_count = 0
    if not args.tier1:
        t2, suppressed = run_tier2_lint(
            entity_pages,
            load_adjudications(parsed_pages, raw_adjudications=raw_adj),
            parsed_pages=parsed_pages,
            meta_texts=meta_texts,
        )
        print("TIER 2  (review; ranked candidates, judgment decides)")
        for key, label, _ in TIER2_SIGNALS:
            items = t2[key]
            t2_count += len(items)
            print(f"  {label}: {len(items)}")
            for it in items:
                if key == "near_duplicate" and isinstance(it, tuple) and len(it) == 3:
                    print(f"      {it[1]}  ~  {it[2]}  (jaccard {it[0]:.2f})")
                elif key == "missing_related" and isinstance(it, tuple) and len(it) == 4:
                    print(f"      {it[2]}  +  {it[3]}  (overlap {it[0]:.2f}, {it[1]} shared)")
                else:
                    print(f"      {it}")
        if suppressed:
            print(f"  (adjudicated, suppressed via {ADJUDICATIONS_PATH}: {suppressed})")
        print()

    print(f"Summary: {len(t1)} Tier-1 failure(s)" + ("" if args.tier1 else f"; {t2_count} Tier-2 candidate(s)"))
    return 1 if t1 or (args.strict and t2_count > 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
