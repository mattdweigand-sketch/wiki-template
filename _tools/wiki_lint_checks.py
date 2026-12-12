#!/usr/bin/env python3
"""Deterministic Tier-1 page and repository checks for wiki lint."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from collections.abc import Collection, Mapping
from pathlib import Path

from _durable_files import DurableFileError, load_strict_json, require_single_link_regular
from _repo_paths import EXISTING_FILE, RepoPathError, is_http_url, registry_relpath, resolve_repo_path
from _wiki_parse import (
    FENCE_OPEN_RE,
    LINK_RE,
    META_PAGES,
    ParsedPage,
    authored_body_view,
    get_entity_pages,
    markdown_lines,
    parse_log_entry_date,
    parse_log_entry_type,
)
from review_due import parse_iso_date
from wiki_evidence import EvidenceError, extract_evidence_source_slugs
from wiki_lint_core import (
    AUTHORITY_ANCHOR_FIELDS,
    AUTHORITY_METADATA_FIELDS,
    BASE_KEYS,
    DATE_PREFIX_RE,
    ENTITY_CATALOG,
    FOLDER_TYPE,
    KEBAB_RE,
    LintFailures,
    PageContext,
    RAW_ALLOWED_FILES,
    RELATED_LABELS,
    ROOT_ALLOWED_DIRS,
    ROOT_ALLOWED_FILES,
    STALE_SWEEP_PROOF_REQUIRED_FROM,
    Tier1Check,
    VALID_AUTHORITY_FRESHNESS,
    VALID_AUTHORITY_KIND,
    VALID_CONFIDENCE,
    VALID_SOURCE_TYPE,
    WIKI_ALLOWED_DIRS,
    WIKI_ALLOWED_FILES,
    WIKI_INTERNAL_DIRS,
    WIKI_ROOT,
    WIKI_STATE_ALLOWED_FILES,
    block_list_has_items,
    fm_scalar,
    is_nonrepository_source_reference,
    read_meta,
    source_repo_references,
)
from wiki_registries import CatalogError, EntityCatalog, load_entity_catalog, validate_configured_layout

SOURCING_QUEUE_COUNT_MARKER_RE = re.compile(r"<!--\s*lint:entity-count\b(?P<attrs>.*?)-->")
SOURCING_QUEUE_COUNT_MARKER_INTENT_RE = re.compile(r"<!--(?=[^>]*\blint\s*:\s*entity-counts?\b)[\s\S]*?-->")
SOURCING_QUEUE_COUNT_ATTR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*)=([^\s]+)")
STRAY_TAG_EXACT = frozenset({"</content>", "</invoke>"})
_SYNTHESIS_CITE_RE = re.compile(r"\(\s*(?:[^()]*?[;,]\s*)?sources?:([^)]*)\)", re.I)
_DISAGREEMENT_HEADING_RE = re.compile(r"^##+[ \t]+Disagreement\b", re.M | re.I)
_OPEN_QUESTIONS_HEADING_RE = re.compile(r"^##+ Open [Qq]uestions", re.M)
_RELATED_LABEL_RE = re.compile(r"^-\s+([A-Za-z][A-Za-z ]*?):\s")
_ALLOWED_LOCAL_PREFIXES = tuple(sorted(ROOT_ALLOWED_DIRS - {".git"}))


# --------------------------- Per-page checks ---------------------------


def check_filename(ctx: PageContext) -> LintFailures:
    fails: LintFailures = []
    if not KEBAB_RE.match(ctx.stem):
        fails.append(("filename", ctx.rel, "not kebab-case"))
    if DATE_PREFIX_RE.match(ctx.stem):
        fails.append(("filename", ctx.rel, "has date prefix"))
    return fails


def check_entity_folder(ctx: PageContext) -> LintFailures:
    if ctx.folder is not None and ctx.folder not in ctx.folder_types:
        return [("entity-folder", ctx.rel, f"unknown folder '{ctx.folder}'")]
    return []


def check_required_keys(ctx: PageContext) -> LintFailures:
    assert ctx.fm is not None
    fails: LintFailures = []
    required = set(BASE_KEYS) | ({"source_type"} if ctx.folder == "sources" else {"agent_use_cases"})
    if missing := sorted(required - set(ctx.fm)):
        fails.append(("frontmatter", ctx.rel, "missing keys: " + ", ".join(missing)))
    req_scalars = {"title", "type", "created", "updated", "confidence"} | ({"source_type"} if ctx.folder == "sources" else set())
    for key in sorted(req_scalars & set(ctx.fm)):
        if not fm_scalar(ctx.fm[key]):
            fails.append(("frontmatter", ctx.rel, f"{key} must be a nonempty scalar"))
    if "agent_use_cases" in required and "agent_use_cases" in ctx.fm and not block_list_has_items(ctx.fm_block, "agent_use_cases"):
        fails.append(("frontmatter", ctx.rel, "agent_use_cases has no list items"))
    return fails


def check_type_matches_folder(ctx: PageContext) -> LintFailures:
    assert ctx.fm is not None
    expected = ctx.folder_types.get(ctx.folder) if ctx.folder is not None else None
    actual = fm_scalar(ctx.fm.get("type"))
    if "type" in ctx.fm and expected and actual != expected:
        return [("type", ctx.rel, f"type '{actual}' != folder type '{expected}'")]
    return []


def check_confidence_value(ctx: PageContext) -> LintFailures:
    assert ctx.fm is not None
    val = fm_scalar(ctx.fm.get("confidence"))
    return [("confidence", ctx.rel, f"invalid value '{val}'")] if val and val not in VALID_CONFIDENCE else []


def check_source_type_placement(ctx: PageContext) -> LintFailures:
    assert ctx.fm is not None
    if ctx.folder == "sources":
        st = fm_scalar(ctx.fm.get("source_type"))
        return [("source-type", ctx.rel, f"invalid value '{st}'")] if st and st not in VALID_SOURCE_TYPE else []
    return [("source-type", ctx.rel, "source_type set on non-source page")] if "source_type" in ctx.fm else []


def check_dates(ctx: PageContext) -> LintFailures:
    assert ctx.fm is not None
    fails: LintFailures = []
    for k in ("created", "updated", "review_by"):
        raw = fm_scalar(ctx.fm.get(k))
        if raw and parse_iso_date(raw) is None:
            fails.append(("date", ctx.rel, f"{k} '{raw}' is not a real YYYY-MM-DD date"))
    return fails


def check_authority_metadata(ctx: PageContext) -> LintFailures:
    """Validate authority_* metadata fields, anchor presence, ref shape, source rules, and review enrollment."""
    assert ctx.fm is not None
    fails: LintFailures = []
    kind = fm_scalar(ctx.fm.get("authority_kind"))
    freshness = fm_scalar(ctx.fm.get("authority_freshness"))
    verify = fm_scalar(ctx.fm.get("verify_before_action"))
    verified = fm_scalar(ctx.fm.get("last_verified"))
    ref = fm_scalar(ctx.fm.get("authority_ref"))

    if "authority_kind" in ctx.fm and kind not in VALID_AUTHORITY_KIND:
        fails.append(("authority-field-values", ctx.rel, f"authority_kind '{kind}' is not an accepted value"))
    if "authority_freshness" in ctx.fm and freshness not in VALID_AUTHORITY_FRESHNESS:
        fails.append(("authority-field-values", ctx.rel, f"authority_freshness '{freshness}' is not an accepted value"))
    if "verify_before_action" in ctx.fm and verify not in {"true", "false"}:
        fails.append(("authority-field-values", ctx.rel, "verify_before_action must be true or false"))
    if "last_verified" in ctx.fm and parse_iso_date(verified) is None:
        fails.append(("authority-field-values", ctx.rel, f"last_verified '{verified}' is not a real YYYY-MM-DD date"))

    if (present := [k for k in AUTHORITY_ANCHOR_FIELDS if k in ctx.fm]) and "authority_kind" not in ctx.fm:
        fails.append(("authority-kind-anchor", ctx.rel, "authority metadata present without authority_kind: " + ", ".join(present)))

    if kind in VALID_AUTHORITY_KIND:
        if kind != "none" and not ref:
            fails.append(("authority-ref-required", ctx.rel, f"authority_ref required when authority_kind is '{kind}'"))
        elif kind == "none" and ref:
            fails.append(("authority-ref-shape", ctx.rel, "authority_kind 'none' requires authority_ref to be absent or empty"))
        elif ref:
            def _contained(prefixes: tuple[str, ...], *, root_files: frozenset[str] = frozenset(), regular: bool = True) -> bool:
                try:
                    resolve_repo_path(
                        ref, repo_root=ctx.repo_root, allowed_prefixes=prefixes, allowed_root_files=root_files,
                        mode=EXISTING_FILE, require_regular_file=regular, resolved_root=ctx.repo_root,
                        scope_cache=ctx.scope_cache,
                    )
                    return True
                except RepoPathError:
                    return False

            if kind == "raw-source" and not _contained(("raw",), regular=False):
                fails.append(("authority-ref-shape", ctx.rel, f"raw-source authority_ref '{ref}' must be a contained existing raw/ path"))
            elif kind == "source-page" and (not ref.endswith(".md") or not _contained(("wiki/sources",))):
                fails.append(("authority-ref-shape", ctx.rel, f"source-page authority_ref '{ref}' must be a contained existing wiki/sources/*.md file"))
            elif kind == "owner-page":
                if not ref.endswith(".md") or not _contained(("wiki",)):
                    fails.append(("authority-ref-shape", ctx.rel, f"owner-page authority_ref '{ref}' must be a contained existing wiki/*.md file"))
                elif ref.startswith("wiki/sources/"):
                    fails.append(("authority-ref-shape", ctx.rel, f"owner-page authority_ref '{ref}' must not be under wiki/sources/"))
            elif kind == "external-url" and not is_http_url(ref):
                fails.append(("authority-ref-shape", ctx.rel, f"external-url authority_ref '{ref}' must be exactly one http:// or https:// URL"))
            elif kind == "local-resource" and not ref.lower().startswith("source:"):
                if not _contained(_ALLOWED_LOCAL_PREFIXES, root_files=ROOT_ALLOWED_FILES, regular=False):
                    fails.append(("authority-ref-shape", ctx.rel, f"local-resource authority_ref '{ref}' must exist under the repo root or start with source:"))
            elif kind == "mixed" and not ref.lower().startswith("source:") and not is_http_url(ref):
                path_shaped = "/" in ref or "\\" in ref or ref.startswith((".", "~")) or ref in ROOT_ALLOWED_FILES or (not any(c.isspace() for c in ref) and Path(ref).suffix)
                if path_shaped and not _contained(_ALLOWED_LOCAL_PREFIXES, root_files=ROOT_ALLOWED_FILES, regular=False):
                    fails.append(("authority-ref-shape", ctx.rel, f"mixed authority_ref '{ref}' is an unsafe repository path"))

    if ctx.folder == "sources" and any(k in ctx.fm for k in AUTHORITY_METADATA_FIELDS):
        if kind in VALID_AUTHORITY_KIND and kind not in {"raw-source", "external-url", "mixed"}:
            fails.append(("source-page-authority", ctx.rel, "source pages with authority metadata must use raw-source, external-url, or mixed"))
        if freshness in VALID_AUTHORITY_FRESHNESS and freshness != "immutable-source":
            fails.append(("source-page-authority", ctx.rel, "source pages may only set authority_freshness to immutable-source"))

    if freshness == "predictive" and not fm_scalar(ctx.fm.get("review_by")):
        fails.append(("predictive-review-enrollment", ctx.rel, "authority_freshness 'predictive' requires review_by"))
    return fails


def check_source_refs(ctx: PageContext) -> LintFailures:
    fails: LintFailures = []
    for item in ctx.parsed.source_items:
        if is_nonrepository_source_reference(item):
            continue
        references, errors = source_repo_references(item, repo_root=ctx.repo_root, scope_cache=ctx.scope_cache)
        fails.extend(("source-ref", ctx.rel, e) for e in errors)
        if references or errors:
            continue
        if KEBAB_RE.match(item):
            if item not in ctx.source_slugs:
                fails.append(("source-ref", ctx.rel, f"source '{item}' matches no wiki/sources/ page"))
        else:
            fails.append(("source-ref", ctx.rel, f"unclassified provenance reference: {item!r}"))
    return fails


def check_dangling_links(ctx: PageContext) -> LintFailures:
    if ctx.frontmatter_error:
        return []
    return [
        ("dangling-link", ctx.rel, f"[[{slug}]] resolves to nothing")
        for slug in LINK_RE.findall(ctx.parsed.authored_link_view)
        if not slug.endswith("/") and slug not in ctx.valid_slugs
    ]


def check_synthesis_not_cited(ctx: PageContext) -> LintFailures:
    fails: LintFailures = []
    for item in ctx.parsed.source_items:
        if item == "synthesis" or item == "wiki/synthesis.md" or "synthesis" in LINK_RE.findall(item):
            fails.append(("synthesis-as-source", ctx.rel, "sources: cites the synthesis ledger; cite the original pages"))
    for m in _SYNTHESIS_CITE_RE.finditer(ctx.parsed.evidentiary_view):
        if "synthesis" in LINK_RE.findall(m.group(1)):
            fails.append(("synthesis-as-source", ctx.rel, "body cites [[synthesis]] as a source; cite the original pages"))
    return fails


def check_citation_tags(ctx: PageContext) -> LintFailures:
    if ctx.folder == "sources":
        return []
    fails: LintFailures = []
    for ln, _line, vis in ctx.parsed.evidentiary_line_views():
        try:
            extract_evidence_source_slugs(vis)
        except EvidenceError as exc:
            fails.append(("citation-tag", ctx.rel, f"line {ln}: {exc}"))
    return fails


def check_related_labels(ctx: PageContext) -> LintFailures:
    fails: LintFailures = []
    for body in ctx.parsed.masked_section_bodies("Related pages"):
        for line in markdown_lines(body):
            lm = _RELATED_LABEL_RE.match(line)
            if lm and "[[" in line and lm.group(1) not in RELATED_LABELS:
                fails.append(("related-label", ctx.rel, f"'{lm.group(1)}:' is not an allowed relationship label"))
    return fails


def check_open_questions(ctx: PageContext) -> LintFailures:
    if ctx.folder == "sources":
        return []
    if not _OPEN_QUESTIONS_HEADING_RE.search(ctx.parsed.evidentiary_view):
        return [("open-questions", ctx.rel, "missing Open questions / gaps section")]
    return []


def check_confidence_restate(ctx: PageContext) -> LintFailures:
    assert ctx.fm is not None
    fails: LintFailures = []
    conf = fm_scalar(ctx.fm.get("confidence"))
    if conf in ("low", "contested"):
        ab = ctx.parsed.evidentiary_view
        if not re.search(r"confidence", ab, re.I):
            fails.append(("confidence-restate", ctx.rel, f"confidence '{conf}' not restated in body"))
        if conf == "contested" and not _DISAGREEMENT_HEADING_RE.search(ab):
            fails.append(("confidence-restate", ctx.rel, "contested page lacks a Disagreement section"))
    return fails


TIER1_PATH_CHECKS: tuple[Tier1Check, ...] = (check_filename, check_entity_folder)
TIER1_PAGE_CHECKS: tuple[Tier1Check, ...] = (
    check_required_keys, check_type_matches_folder, check_confidence_value,
    check_source_type_placement, check_dates, check_authority_metadata,
    check_source_refs, check_dangling_links, check_synthesis_not_cited,
    check_citation_tags, check_related_labels, check_open_questions, check_confidence_restate,
)


# --------------------------- Repository checks ---------------------------


def resolve_active_entity_catalog(*, require_present: bool = False) -> tuple[EntityCatalog, LintFailures]:
    """Load the target repo's entity catalog from cwd, falling back to host catalog when absent."""
    repo_root = Path.cwd().resolve()
    target = registry_relpath("entity-catalog.json")
    if not target.exists() and not target.is_symlink():
        if require_present:
            return ENTITY_CATALOG, [("entity-configuration", str(target), "entity catalog file is missing")]
        return ENTITY_CATALOG, []
    try:
        require_single_link_regular(repo_root / target, root=repo_root)
        return load_entity_catalog(repo_root / target), []
    except (DurableFileError, CatalogError) as exc:
        return ENTITY_CATALOG, [("entity-configuration", str(target), f"cannot load entity catalog: {exc}")]


def check_domain_configuration(catalog: EntityCatalog = ENTITY_CATALOG) -> LintFailures:
    """Require wiki/domain.md status=configured and only governed wiki/ entity folders."""
    validation = validate_configured_layout(Path.cwd().resolve(), catalog)
    return [("entity-configuration", "wiki/domain.md", problem) for problem in validation.errors]


def read_raw_buckets_registry() -> tuple[set[str] | None, str | None]:
    path = registry_relpath("raw-buckets.json")
    if not path.exists():
        return None, "raw bucket taxonomy file is missing"
    try:
        raw = load_strict_json(path)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return None, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return None, "top level must be a JSON object"
    if not isinstance(raw.get("description"), str) or not fm_scalar(raw["description"]):
        return None, "must contain a nonempty string 'description'"
    buckets = raw.get("buckets")
    if not isinstance(buckets, dict) or not buckets:
        return None, "must contain a nonempty 'buckets' object"
    for k, v in buckets.items():
        if not isinstance(k, str) or not KEBAB_RE.fullmatch(k):
            return None, f"bucket key {k!r} is not kebab-case"
        if not isinstance(v, str) or not fm_scalar(v):
            return None, f"bucket {k!r} needs a nonempty string description"
    return set(buckets), None


def check_meta_utf8(meta_texts: dict[str, str] | None = None) -> LintFailures:
    fails: LintFailures = []
    for name in sorted(META_PAGES):
        _, err = read_meta(name, meta_texts)
        if err:
            fails.append(("meta-encoding", str(WIKI_ROOT / f"{name}.md"), err))
    return fails


def check_folder_structure(*, allowed_wiki_dirs: Collection[str] | None = None) -> LintFailures:
    fails: LintFailures = []
    wiki_allowed_dirs = WIKI_ALLOWED_DIRS if allowed_wiki_dirs is None else set(allowed_wiki_dirs)
    skip_dirs = {".git", "raw", "tmp", "deliverables", ".venv", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk("."):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        if ".DS_Store" in filenames:
            fails.append(("os-metadata", str(Path(dirpath) / ".DS_Store"), "remove Finder metadata file"))

    for p in sorted(Path(".").iterdir()):
        if p.is_symlink():
            fails.append(("repo-structure", p.name, "unexpected top-level symlink"))
        elif p.is_dir():
            if p.name not in ROOT_ALLOWED_DIRS:
                fails.append(("repo-structure", p.name, "unexpected top-level directory"))
        elif p.is_file():
            if p.name not in ROOT_ALLOWED_FILES:
                fails.append(("repo-structure", p.name, "unexpected top-level file"))
        else:
            fails.append(("repo-structure", p.name, "unexpected top-level entry type"))

    if WIKI_ROOT.exists():
        for p in sorted(WIKI_ROOT.iterdir()):
            rel = str(p)
            if p.is_symlink():
                fails.append(("wiki-structure", rel, "unexpected wiki/ symlink"))
            elif p.is_dir():
                if p.name in WIKI_INTERNAL_DIRS:
                    if p.name == "_state":
                        for entry in sorted(p.iterdir()):
                            erel = str(entry)
                            if entry.is_symlink() or not entry.is_file():
                                fails.append(("wiki-structure", erel, "unexpected wiki/_state/ entry"))
                            elif entry.name not in WIKI_STATE_ALLOWED_FILES:
                                fails.append(("wiki-structure", erel, "unexpected wiki/_state/ file"))
                    elif p.name == "_archive":
                        for entry in sorted(p.rglob("*")):
                            if entry.is_symlink():
                                fails.append(("wiki-structure", str(entry), "unexpected wiki/_archive/ symlink"))
                elif p.name not in wiki_allowed_dirs:
                    fails.append(("wiki-structure", rel, "unexpected wiki/ folder"))
                else:
                    for e in sorted(p.iterdir()):
                        erel = str(e)
                        if e.is_symlink() or not (e.is_dir() or e.is_file()):
                            fails.append(("wiki-structure", erel, "unexpected direct special entry in entity folder"))
                        elif e.is_dir():
                            fails.append(("wiki-structure", erel, "direct directory in entity folder; pages must be direct .md files"))
                        elif e.name != ".gitkeep" and e.suffix != ".md":
                            fails.append(("wiki-structure", erel, "direct non-.md file in entity folder"))
            elif p.is_file():
                if p.name not in WIKI_ALLOWED_FILES:
                    fails.append(("wiki-structure", rel, "unexpected wiki/ root file"))
            else:
                fails.append(("wiki-structure", rel, "unexpected wiki/ entry type"))

    buckets_path = registry_relpath("raw-buckets.json")
    raw_allowed, raw_err = read_raw_buckets_registry()
    if raw_err:
        fails.append(("raw-buckets", str(buckets_path), raw_err))
    raw_present: set[str] = set()
    if Path("raw").exists():
        for p in sorted(Path("raw").iterdir()):
            rel = str(p)
            if p.is_symlink():
                fails.append(("raw-structure", rel, "unexpected raw/ symlink"))
            elif p.is_dir():
                raw_present.add(p.name)
                if not KEBAB_RE.match(p.name):
                    fails.append(("raw-structure", rel, "raw/ folder is not kebab-case"))
                if raw_allowed is not None and p.name not in raw_allowed:
                    fails.append(("raw-structure", rel, f"raw/ folder missing from {buckets_path}"))
            elif p.is_file():
                if p.name not in RAW_ALLOWED_FILES:
                    fails.append(("raw-structure", rel, "loose raw/ file; place source artifacts in a typed subfolder"))
            else:
                fails.append(("raw-structure", rel, "unexpected raw/ entry type"))
    if raw_allowed is not None:
        for name in sorted(raw_allowed - raw_present):
            fails.append(("raw-structure", f"raw/{name}", "registered raw/ bucket is missing from the tree"))

    if Path("deliverables").exists():
        for p in sorted(Path("deliverables").iterdir()):
            rel = str(p)
            if p.is_symlink():
                fails.append(("deliverables-structure", rel, "unexpected deliverables/ symlink"))
            elif p.is_dir():
                if not KEBAB_RE.match(p.name):
                    fails.append(("deliverables-structure", rel, "deliverables/ subfolder is not kebab-case"))
            elif p.name != ".gitkeep":
                fails.append(("deliverables-structure", rel, "loose deliverable; move it into a clearly labeled subfolder"))
    return fails


def check_no_tracked_raw() -> LintFailures:
    cwd = Path.cwd().resolve()
    has_git = any((c / ".git").exists() for c in (cwd, *cwd.parents))
    if not has_git and "GIT_DIR" not in os.environ:
        return []
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--", ":(icase)raw"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return [("raw-tracked", "raw/", f"git ls-files failed inside worktree; invariant blocked: {exc}")] if has_git else []
    if out.returncode != 0:
        if has_git:
            err = out.stderr.decode("utf-8", "replace").strip()
            return [("raw-tracked", "raw/", f"git ls-files failed inside worktree (exit {out.returncode}){': ' + err if err else ''}")]
        return []
    allowed = {"raw/.gitkeep", "raw/readme.md"}
    return [
        ("raw-tracked", p, "source artifact tracked in git; raw/ artifacts are gitignored by default (only raw/.gitkeep, raw/<bucket>/.gitkeep, and raw/README.md are tracked)")
        for p in out.stdout.decode("utf-8", "replace").split("\0")
        if p and p.lower() not in allowed and not p.endswith("/.gitkeep")
    ]


def check_stray_tool_tags(
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> LintFailures:
    fails: LintFailures = []
    if not WIKI_ROOT.exists():
        return fails
    pages = set(parsed_pages) if parsed_pages is not None else set(get_entity_pages(WIKI_ROOT))
    pages.update(WIKI_ROOT / f"{n}.md" for n in META_PAGES if (WIKI_ROOT / f"{n}.md").exists())
    for p in sorted(pages):
        if p.is_symlink() or not p.is_file():
            continue
        if parsed_pages is not None and p in parsed_pages:
            text = parsed_pages[p].text
        elif p.parent == WIKI_ROOT and p.stem in META_PAGES:
            t, _ = read_meta(p.stem, meta_texts)
            if t is None:
                continue
            text = t
        else:
            try:
                text = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
        # Fast pre-check skips masking ~99.9% of pages cleanly.
        if "</content>" not in text and "</invoke>" not in text and "<parameter" not in text:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        for i, raw in enumerate(markdown_lines(authored_body_view(text)), 1):
            s = raw.strip()
            if s in STRAY_TAG_EXACT or s.startswith("<parameter"):
                fails.append(("stray-tag", rel, f"line {i}: stray tool-call artifact '{s}'"))
    return fails


def parse_sourcing_queue_count_markers(
    meta_texts: dict[str, str] | None = None,
    *,
    folder_types: Mapping[str, str] | None = None,
) -> tuple[list[tuple[str, int, int]], LintFailures]:
    known_folders = FOLDER_TYPE if folder_types is None else folder_types
    path = WIKI_ROOT / "sourcing-queue.md"
    text, err = read_meta("sourcing-queue", meta_texts)
    if err:
        return [], [("sourcing-queue-count-marker", str(path), err)]
    if text is None:
        return [], []
    markers: list[tuple[str, int, int]] = []
    fails: LintFailures = []
    seen_folders: set[str] = set()
    strict_matches = list(SOURCING_QUEUE_COUNT_MARKER_RE.finditer(text))
    strict_spans = {m.span() for m in strict_matches}
    for m in SOURCING_QUEUE_COUNT_MARKER_INTENT_RE.finditer(text):
        if m.span() not in strict_spans:
            fails.append(("sourcing-queue-count-marker", str(path), f"line {text.count(chr(10), 0, m.start()) + 1}: malformed entity-count marker"))
    for m in strict_matches:
        ln = text.count("\n", 0, m.start()) + 1
        attrs = m.group("attrs")
        am = list(SOURCING_QUEUE_COUNT_ATTR_RE.finditer(attrs))
        valid = True
        cursor = 0
        for item in am:
            if attrs[cursor : item.start()].strip():
                valid = False
            cursor = item.end()
        if attrs[cursor:].strip():
            valid = False
        if not valid:
            fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: malformed attribute text"))
        vals: dict[str, str] = {}
        for k, v in ((i.group(1), i.group(2)) for i in am):
            if k not in {"folder", "count"}:
                fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: unknown attribute '{k}'"))
                valid = False
            elif k in vals:
                fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: duplicate attribute '{k}'"))
                valid = False
            else:
                vals[k] = v
        folder, count_text = vals.get("folder"), vals.get("count")
        if not folder or folder not in known_folders or folder in seen_folders:
            msg = "missing folder" if not folder else (f"unknown folder '{folder}'" if folder not in known_folders else f"duplicate folder '{folder}'")
            fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: {msg}"))
            valid = False
        count: int | None = None
        if count_text is None:
            fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: missing count"))
            valid = False
        else:
            try:
                count = int(count_text)
                if count < 0:
                    fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: count must be non-negative"))
                    valid = False
            except ValueError:
                fails.append(("sourcing-queue-count-marker", str(path), f"line {ln}: count '{count_text}' is not an integer"))
                valid = False
        if valid and folder is not None and count is not None:
            seen_folders.add(folder)
            markers.append((folder, count, ln))
    return markers, fails


def check_log_entry_headers(meta_texts: dict[str, str] | None = None) -> LintFailures:
    path = WIKI_ROOT / "log.md"
    text, err = read_meta("log", meta_texts)
    if err:
        return [("log-entry-header", str(path), err)]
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
                fails.append(("log-entry-header", str(path), f"line {i}: fenced '## ' line; reword example: {line.strip()!r}"))
            continue
        if fm := FENCE_OPEN_RE.match(line):
            run = fm.group(1)
            close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(run[0])}{{{len(run)},}}[ \t]*$")
        elif line.startswith("## ") and parse_log_entry_date(line) is None:
            fails.append(("log-entry-header", str(path), f"line {i}: '## ' line is not a recognized log entry header: {line.strip()!r}"))
    return fails


def log_entries(text: str) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    raw_lines = [l.rstrip("\r\n") for l in markdown_lines(text)]
    vis_lines = [l.rstrip("\r\n") for l in markdown_lines(authored_body_view(text))]
    for ln, (raw, vis) in enumerate(zip(raw_lines, vis_lines), 1):
        edate = parse_log_entry_date(vis)
        if edate is not None:
            if current is not None:
                entries.append(current)
            current = {"line": ln, "header": raw, "date": edate, "type": parse_log_entry_type(vis), "body": []}
        elif current is not None:
            current["body"].append((ln, vis))  # type: ignore[union-attr]
    if current is not None:
        entries.append(current)
    return entries


def _split_stale_sweep_fields(payload: str) -> tuple[list[str], str | None]:
    out: list[str] = []
    cur: list[str] = []
    in_str = esc = False
    depth = 0
    for ch in payload:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth < 0:
                return [], "unbalanced JSON brackets"
        elif ch == ";" and depth == 0:
            out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if in_str:
        return [], "unterminated quoted string"
    if depth != 0:
        return [], "unbalanced JSON brackets"
    out.append("".join(cur).strip())
    return [x for x in out if x], None


def _json_str_array(val: str, field: str) -> tuple[list[str] | None, str | None]:
    try:
        parsed = json.loads(val)
    except json.JSONDecodeError as exc:
        return None, f"{field} must be a JSON array of strings: {exc.msg}"
    if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
        return None, f"{field} must be a JSON array of strings"
    return parsed, None


def validate_stale_sweep_proof(line: str) -> str | None:
    prefix = "Stale-text sweep:"
    if not line.startswith(prefix):
        return "line must start with 'Stale-text sweep:'"
    payload = line[len(prefix) :].strip()
    if not payload:
        return "missing status field"
    segs, err = _split_stale_sweep_fields(payload)
    if err:
        return err
    fields: dict[str, str] = {}
    for seg in segs:
        if "=" not in seg:
            return f"field segment missing '=': {seg!r}"
        k, v = (p.strip() for p in seg.split("=", 1))
        if not k:
            return f"field segment has empty key: {seg!r}"
        if k in fields:
            return f"duplicate field '{k}'"
        fields[k] = v

    status = fields.get("status")
    if status not in {"completed", "not_applicable"}:
        return "status must be completed or not_applicable"
    if status == "completed":
        req = {"status", "commands", "hit_count", "pages_fixed", "historical_no_change_hits"}
        if missing := req - set(fields):
            return "completed proof missing field(s): " + ", ".join(sorted(missing))
        if extra := set(fields) - req:
            return "completed proof has unexpected field(s): " + ", ".join(sorted(extra))
        cmds, err = _json_str_array(fields["commands"], "commands")
        if err:
            return err
        if not cmds:
            return "commands must include at least one command string"
        for cmd in cmds:
            try:
                parts = shlex.split(cmd)
            except ValueError as exc:
                return f"commands entries must be shell-parseable: {exc}"
            if not parts or parts[0] != "rg" or "--" not in parts:
                return "commands entries must be rg evidence shaped like: rg -n -i [-F] -- '<phrase>' wiki"
            sep = parts.index("--")
            if parts[1:sep] not in (["-n", "-i"], ["-n", "-i", "-F"]):
                return "commands entries must use -n -i (with optional -F) before --"
            tail = parts[sep + 1 :]
            if len(tail) != 2 or not tail[0].strip() or tail[1].rstrip("/") != "wiki":
                return "commands entries must name one nonempty phrase and the wiki root after --"
        for f in ("pages_fixed", "historical_no_change_hits"):
            _, err = _json_str_array(fields[f], f)
            if err:
                return err
        if not re.fullmatch(r"\d+", fields["hit_count"]):
            return "hit_count must be a non-negative integer"
        return None

    req = {"status", "reason"}
    if missing := req - set(fields):
        return "not_applicable proof missing field(s): " + ", ".join(sorted(missing))
    if extra := set(fields) - req:
        return "not_applicable proof has unexpected field(s): " + ", ".join(sorted(extra))
    try:
        reason = json.loads(fields["reason"])
    except json.JSONDecodeError as exc:
        return f"reason must be a JSON string: {exc.msg}"
    if not isinstance(reason, str) or not reason.strip():
        return "reason must be a non-empty JSON string"
    return None


def check_stale_sweep_proof_entries(meta_texts: dict[str, str] | None = None) -> LintFailures:
    path = WIKI_ROOT / "log.md"
    text, err = read_meta("log", meta_texts)
    if err:
        return [("stale-sweep-proof", str(path), err)]
    if text is None:
        return []
    fails: LintFailures = []
    for entry in log_entries(text):
        if entry["type"] != "ingest":
            continue
        edate = parse_iso_date(str(entry["date"]))
        if edate is None:
            fails.append(("stale-sweep-proof", str(path), f"line {entry['line']}: ingest entry date {entry['date']} is not a real calendar date"))
            continue
        if edate < STALE_SWEEP_PROOF_REQUIRED_FROM:
            continue
        proof_lines = [(ln, line) for ln, line in entry["body"] if line.startswith("Stale-text sweep:")]  # type: ignore[union-attr]
        if not proof_lines:
            fails.append(("stale-sweep-proof", str(path), f"line {entry['line']}: ingest entry dated {entry['date']} is missing structured Stale-text sweep proof"))
            continue
        if len(proof_lines) > 1:
            fails.append(("stale-sweep-proof", str(path), f"line {entry['line']}: ingest entry has multiple Stale-text sweep proof lines"))
        for ln, line in proof_lines:
            if perr := validate_stale_sweep_proof(line):
                fails.append(("stale-sweep-proof", str(path), f"line {ln}: {perr}"))
    return fails
