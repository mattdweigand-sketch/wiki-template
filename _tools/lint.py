#!/usr/bin/env python3
"""Lint the wiki: Tier 1 (deterministic failures) and Tier 2 (ranked review candidates)."""

from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.parse
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from _fs import (
    KEBAB_RE,
    LEGACY_MAINTENANCE_META_PAGES,
    MAINTENANCE_META_PAGES,
    META_PAGES,
    ROOT_META_PAGES,
    SHA256_RE,
    SHELF_INDEX_NAME,
    URI_SCHEME_RE,
    RegistryError,
    RepoPathError,
    SchemaVocabularies,
    find_meta_path,
    is_http_url,
    load_folder_types,
    load_json,
    load_schema_vocabularies,
    meta_relpath,
    parse_iso_date,
    resolve_repo_path,
    sha256_bytes,
    state_relpath,
    validate_configured_layout,
    validate_repo_path,
)
from _wiki_parse import (
    FACTORY_RULE_PAGES,
    FENCE_OPEN_RE,
    HEADING_RE,
    LINK_RE,
    MD_LINK_RE,
    TRAILING_HASH_RE,
    VOLATILE_STATUS_RE,
    FrontmatterError,
    ParsedPage,
    _split_frontmatter_region,
    authored_body_view,
    canonical_authored_text,
    dangling_slugs,
    extract_leading_h1,
    extract_source_tokens,
    get_entity_pages,
    glossary_entry_lines,
    has_internal_link,
    is_nonrepository_source_reference,
    markdown_lines,
    mask_markdown,
    normalize_quote,
    parse_log_entry_date,
    read_meta,
    resolve_source_repo_references,
)
from lint_signals import TIER2_SIGNALS, Adjudications, run_tier2_lint
from wiki_evidence import citation_lines
from wiki_provenance import (
    MANIFEST_PATH,
    has_any_raw_artifact_file,
    load_manifest_raw_paths,
    tracked_raw_issues,
    validate_live_provenance,
    validate_manifest_provenance,
    validate_restored_provenance,
    validate_staged_provenance,
)

LintFailure = tuple[str, str, str]
LintFailures = list[LintFailure]

ADJUDICATIONS_PATH = state_relpath("lint-adjudications.json")
ROOT_ALLOWED_FILES = frozenset({".gitignore", "AGENTS.md", "LICENSE", "README.md", "pyproject.toml"})
ROOT_ALLOWED_DIRS = frozenset({
    ".agents", ".git", ".github", "_meta", "_shared", "_templates", "_tools", "deliverables", "raw", "tmp", "wiki", "workflows",
})
WIKI_ALLOWED_FILES = frozenset(f"{n}.md" for n in ROOT_META_PAGES)
WIKI_MAINTENANCE_ALLOWED_FILES = frozenset(f"{n}.md" for n in MAINTENANCE_META_PAGES)
WIKI_LEGACY_MAINTENANCE_ALLOWED_FILES = WIKI_MAINTENANCE_ALLOWED_FILES | frozenset(
    f"{n}.md" for n in LEGACY_MAINTENANCE_META_PAGES
)
WIKI_LEGACY_ALLOWED_FILES = WIKI_ALLOWED_FILES | WIKI_LEGACY_MAINTENANCE_ALLOWED_FILES
WIKI_STATE_ALLOWED_FILES = frozenset({"lint-adjudications.json", "raw-artifacts.json"})
RAW_ALLOWED_FILES = frozenset({".gitkeep", "README.md"})
AUTHORITY_ANCHOR_FIELDS = ("authority_ref", "authority_freshness", "verify_before_action", "last_verified")
AUTHORITY_METADATA_FIELDS = ("authority_kind",) + AUTHORITY_ANCHOR_FIELDS
BASE_KEYS = frozenset({"title", "type", "created", "updated", "sources", "tags", "confidence"})
_ALLOWED_LOCAL_PREFIXES = tuple(sorted(ROOT_ALLOWED_DIRS - {".git"}))

DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
STRAY_TAG_EXACT = frozenset({"</content>", "</invoke>"})
_DISAGREEMENT_HEADING_RE = re.compile(r"^##+[ \t]+Disagreement\b", re.M | re.I)
_OPEN_QUESTIONS_HEADING_RE = re.compile(r"^##+ Open [Qq]uestions", re.M)
_RELATED_LABEL_RE = re.compile(r"^-\s+([A-Za-z][A-Za-z ]*?):\s")
_CONTRADICTION_STATUS_RE = re.compile(r"^###\s+\[Status:\s*([^\]]+?)\s*\]", re.I)
_MD_LINK_RE = MD_LINK_RE
_WORKFLOW_REF_RE = re.compile(r"`(workflows/[A-Za-z0-9._/-]+\.md)`")
# Include literal paths in code spans and command examples that Markdown link checks skip.
_OPERATIONAL_PATH_RE = re.compile(
    r"(?<![\w./-])(?:\./)?(?:"
    r"(?:wiki|workflows|_meta|_shared|_templates|_tools|scripts|\.agents)/[\w.-]+(?:/[\w.-]+)*\.(?:md|py|jsonl?)"
    r"|(?:CONTEXT|REFERENCES|SCHEMA)\.md)(?![\w/-])"
)
_GFM_STRIP_RE = re.compile(r"[^\w\s-]")

_ADJ_PAGE_KEYS = ("accepted_orphans", "reviewed_unconsumed_sources", "reviewed_bloated_entities")
_ADJ_ALL_KEYS = frozenset((
    *_ADJ_PAGE_KEYS,
    "reviewed_recompile_candidates",
    "reviewed_stale_owner_links",
    "reviewed_quotes",
    "reviewed_glossary_volatile",
))
_RETIRED_PAGE_KEYS = ("hub_pages", "reviewed_confidence_low")
_RETIRED_PAIR_KEYS = ("skipped_crossref_pairs", "reviewed_near_duplicates")

source_repo_references = resolve_source_repo_references


# --------------------------- Tier-1 Page Checks ---------------------------


def _raw_in_manifest(ref: str, registered_raw: Collection[str]) -> bool:
    try:
        canon = validate_repo_path(ref.rstrip("/"), allowed_prefixes=("raw",))
    except RepoPathError:
        return False
    prefix = canon + "/"
    return canon in registered_raw or any(p.startswith(prefix) for p in registered_raw)


def _check_authority(
    rel: str,
    folder: str | None,
    fm: dict[str, str],
    repo_root: Path,
    vocab: SchemaVocabularies,
    *,
    registered_raw: Collection[str] | None = None,
) -> LintFailures:
    fails: LintFailures = []
    kind, freshness = fm.get("authority_kind", "").strip(), fm.get("authority_freshness", "").strip()
    verify, verified, ref = fm.get("verify_before_action", "").strip(), fm.get("last_verified", "").strip(), fm.get("authority_ref", "").strip()

    for key, ok, msg in (
        ("authority_kind", kind in vocab.authority_kinds, f"authority_kind '{kind}' is not accepted"),
        ("authority_freshness", freshness in vocab.authority_freshness, f"authority_freshness '{freshness}' is not accepted"),
        ("verify_before_action", verify in {"true", "false"}, "verify_before_action must be true or false"),
        ("last_verified", parse_iso_date(verified) is not None, f"last_verified '{verified}' is not YYYY-MM-DD"),
    ):
        if key in fm and not ok:
            fails.append(("authority-field-values", rel, msg))
    if (present := [k for k in AUTHORITY_ANCHOR_FIELDS if k in fm]) and "authority_kind" not in fm:
        fails.append(("authority-kind-anchor", rel, "authority metadata without authority_kind: " + ", ".join(present)))

    def _ok(prefixes: tuple[str, ...], *, root_files: frozenset[str] = frozenset(), require_file: bool = True) -> bool:
        if registered_raw is not None and "raw" in prefixes and ref.startswith("raw/"):
            return _raw_in_manifest(ref, registered_raw)
        try:
            resolve_repo_path(ref, repo_root=repo_root, allowed_prefixes=prefixes, allowed_root_files=root_files, require_file=require_file)
            return True
        except RepoPathError:
            return False

    if kind in vocab.authority_kinds:
        if kind != "none" and not ref:
            fails.append(("authority-ref-required", rel, f"authority_ref required for authority_kind '{kind}'"))
        elif kind == "none" and ref:
            fails.append(("authority-ref-shape", rel, "authority_kind 'none' forbids authority_ref"))
        elif ref:
            path_shaped = "/" in ref or "\\" in ref or ref.startswith((".", "~")) or ref in ROOT_ALLOWED_FILES
            rules = {
                "raw-source": (_ok(("raw",), require_file=False), f"raw-source authority_ref '{ref}' must exist under raw/"),
                "source-page": (ref.endswith(".md") and _ok(("wiki/sources",)), f"source-page authority_ref '{ref}' must exist under wiki/sources/"),
                "owner-page": (ref.endswith(".md") and not ref.startswith("wiki/sources/") and _ok(("wiki",)), f"owner-page authority_ref '{ref}' must be a non-source wiki/*.md file"),
                "external-url": (is_http_url(ref), f"external-url authority_ref '{ref}' must be http(s)://"),
                "local-resource": (ref.lower().startswith("source:") or _ok(_ALLOWED_LOCAL_PREFIXES, root_files=ROOT_ALLOWED_FILES, require_file=False), f"local-resource authority_ref '{ref}' must exist or start with source:"),
                "mixed": (ref.lower().startswith("source:") or is_http_url(ref) or not path_shaped or _ok(_ALLOWED_LOCAL_PREFIXES, root_files=ROOT_ALLOWED_FILES, require_file=False), f"mixed authority_ref '{ref}' is an unsafe repo path"),
            }
            if kind in rules and not rules[kind][0]:
                fails.append(("authority-ref-shape", rel, rules[kind][1]))

    if folder == "sources" and any(k in fm for k in AUTHORITY_METADATA_FIELDS):
        if kind in vocab.authority_kinds and kind not in {"raw-source", "external-url", "mixed"}:
            fails.append(("source-page-authority", rel, "source pages must use raw-source, external-url, or mixed"))
        if freshness in vocab.authority_freshness and freshness != "immutable-source":
            fails.append(("source-page-authority", rel, "source pages may only set authority_freshness to immutable-source"))
    if freshness == "predictive" and not fm.get("review_by", "").strip():
        fails.append(("predictive-review-enrollment", rel, "authority_freshness 'predictive' requires review_by"))
    return fails


def _check_md_links_in_text(
    doc: Path,
    masked_text: str,
    raw_text: str,
    repo_root: Path,
    anchor_cache: dict[Path, set[str]],
    *,
    check_code: str,
    rel_label: str,
) -> LintFailures:
    fails: LintFailures = []
    for m in _MD_LINK_RE.finditer(masked_text):
        raw_target = raw_text[m.start(1) : m.end(1)].strip().strip("<>")
        if not raw_target or URI_SCHEME_RE.match(raw_target):
            continue
        target, _, frag = raw_target.split("?", 1)[0].partition("#")
        target_path = urllib.parse.unquote(target)
        cand = (doc.parent / target_path).resolve() if target_path else doc.resolve()
        if not cand.is_relative_to(repo_root):
            fails.append((check_code, rel_label, f"link escapes repo: {raw_target}"))
        elif not cand.exists():
            fails.append((check_code, rel_label, f"broken link: {raw_target}"))
        elif frag and cand.is_file() and cand.suffix.lower() == ".md":
            if cand not in anchor_cache:
                try:
                    anchor_cache[cand] = _gfm_heading_slugs(cand, cand.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError) as exc:
                    target_rel = cand.relative_to(repo_root).as_posix()
                    fails.append((check_code, rel_label, f"cannot read anchor target {target_rel}: {exc}"))
                    continue
            if frag.lower() not in anchor_cache[cand]:
                fails.append((check_code, rel_label, f"broken anchor: {raw_target}"))
    return fails


def _check_page(
    path: Path,
    parsed: ParsedPage,
    valid_slugs: Collection[str],
    source_slugs: Collection[str],
    repo_root: Path,
    wiki_root: Path,
    folder_types: Mapping[str, str],
    vocab: SchemaVocabularies,
    *,
    allow_legacy_root: bool = False,
    anchor_cache: dict[Path, set[str]] | None = None,
    registered_raw: Collection[str] | None = None,
) -> LintFailures:
    rel, stem = path.relative_to(wiki_root).as_posix(), path.stem
    folder = path.parent.name if path.parent != wiki_root else None
    fails: LintFailures = []
    if not KEBAB_RE.match(stem):
        fails.append(("filename", rel, "not kebab-case"))
    if DATE_PREFIX_RE.match(stem):
        fails.append(("filename", rel, "has date prefix"))
    if folder is not None and folder not in folder_types:
        fails.append(("entity-folder", rel, f"unknown folder '{folder}'"))
    if (fm := parsed.fm) is None:
        return [*fails, ("frontmatter", rel, "missing or malformed frontmatter" + (f": {parsed.fm_error}" if parsed.fm_error else ""))]

    required = set(BASE_KEYS) | ({"source_type"} if folder == "sources" else {"agent_use_cases"})
    if missing := sorted(required - set(fm)):
        fails.append(("frontmatter", rel, "missing keys: " + ", ".join(missing)))
    scalars = ({"title", "type", "created", "updated", "confidence"} | ({"source_type"} if folder == "sources" else set())) & set(fm)
    fails.extend(("frontmatter", rel, f"{k} must be a nonempty scalar") for k in sorted(scalars) if not fm[k].strip())
    if "agent_use_cases" in required and "agent_use_cases" in fm and not parsed.fm_lists.get("agent_use_cases"):
        fails.append(("frontmatter", rel, "agent_use_cases has no list items"))

    expected_type, actual_type = folder_types.get(folder or ""), fm.get("type", "").strip()
    if "type" in fm and expected_type and actual_type != expected_type:
        fails.append(("type", rel, f"type '{actual_type}' != folder type '{expected_type}'"))
    conf = fm.get("confidence", "").strip()
    if conf and conf not in vocab.confidence:
        fails.append(("confidence", rel, f"invalid value '{conf}'"))
    if folder == "sources":
        if (st := fm.get("source_type", "").strip()) and st not in vocab.source_types:
            fails.append(("source-type", rel, f"invalid value '{st}'"))
        if "sources" in fm and not parsed.source_items:
            fails.append(("frontmatter", rel, "source pages must declare at least one source"))
    elif "source_type" in fm:
        fails.append(("source-type", rel, "source_type set on non-source page"))
    for k in ("created", "updated", "review_by"):
        if (raw := fm.get(k, "").strip()) and parse_iso_date(raw) is None:
            fails.append(("date", rel, f"{k} '{raw}' is not a real YYYY-MM-DD date"))

    title = fm.get("title", "").strip()
    if not allow_legacy_root and title:
        h1 = extract_leading_h1(parsed)
        if h1 is None:
            fails.append(("missing-h1", rel, "entity page must start with '# <title>' matching frontmatter title"))
        elif h1 != title:
            fails.append(("h1-title-mismatch", rel, f"leading H1 {h1!r} != frontmatter title {title!r}"))

    fails.extend(_check_authority(rel, folder, fm, repo_root, vocab, registered_raw=registered_raw))

    for item in parsed.source_items:
        if item in {"synthesis", "wiki/synthesis.md", "wiki/_maintenance/synthesis.md"} or "synthesis" in LINK_RE.findall(item):
            fails.append(("synthesis-as-source", rel, "sources: cites synthesis ledger; cite original pages"))
        if is_nonrepository_source_reference(item):
            continue
        if registered_raw is not None:
            raw_toks, wiki_toks, errs = extract_source_tokens(item, available_raw=registered_raw)
            refs: list[tuple[str, str]] = []
            for rref in raw_toks:
                if _raw_in_manifest(rref, registered_raw):
                    refs.append(("raw", rref.rstrip("/")))
                else:
                    errs.append(f"'{rref}' is not registered in {MANIFEST_PATH}")
            for wref in wiki_toks:
                try:
                    refs.append(("wiki", resolve_repo_path(wref, repo_root=repo_root, allowed_prefixes=("wiki",))))
                except RepoPathError:
                    errs.append(f"'{wref}' does not exist or is unsafe")
        else:
            refs, errs = source_repo_references(item, repo_root=repo_root)
        fails.extend(("source-ref", rel, e) for e in errs)
        if not refs and not errs:
            if KEBAB_RE.match(item):
                if item not in source_slugs:
                    fails.append(("source-ref", rel, f"source '{item}' matches no wiki/sources/ page"))
            else:
                fails.append(("source-ref", rel, f"unclassified provenance reference: {item!r}"))

    wiki_links = [s for s in LINK_RE.findall(parsed.authored_link_view) if not s.endswith("/")]
    fails.extend(("dangling-link", rel, f"[[{s}]] resolves to nothing") for s in wiki_links if s not in valid_slugs)
    if not allow_legacy_root:
        fails.extend(("wikilink-syntax", rel, f"use relative Markdown link instead of [[{s}]]") for s in wiki_links)
    acache = anchor_cache if anchor_cache is not None else {}
    fails.extend(
        _check_md_links_in_text(
            path, parsed.masked.replace("\x00", " "), parsed.text, repo_root, acache, check_code="dangling-link", rel_label=rel
        )
    )
    ev = parsed.evidentiary_view
    cites = list(citation_lines(parsed))
    if any("synthesis" in slugs for _, slugs, _ in cites):
        fails.append(("synthesis-as-source", rel, "body cites synthesis ledger as a source"))
    if folder != "sources":
        for ln, _, errors in cites:
            fails.extend(("citation-tag", rel, f"line {ln}: {err}") for err in errors)
        if not _OPEN_QUESTIONS_HEADING_RE.search(ev):
            fails.append(("open-questions", rel, "missing Open questions / gaps section"))
    for body in parsed.masked_section_bodies("Related pages"):
        for line in markdown_lines(body):
            if (lm := _RELATED_LABEL_RE.match(line)) and has_internal_link(line) and lm.group(1) not in vocab.related_labels:
                fails.append(("related-label", rel, f"'{lm.group(1)}:' is not an allowed relationship label"))
    if conf in ("low", "contested"):
        if not re.search(r"confidence", ev, re.I):
            fails.append(("confidence-restate", rel, f"confidence '{conf}' not restated in body"))
        if conf == "contested" and not _DISAGREEMENT_HEADING_RE.search(ev):
            fails.append(("confidence-restate", rel, "contested page lacks a Disagreement section"))
    return fails


# --------------------------- Repo & Governance Checks ---------------------------


def _check_folder_structure(
    repo_root: Path,
    folder_types: Mapping[str, str],
    *,
    allow_legacy_root: bool = False,
    allow_missing_raw: bool = False,
) -> LintFailures:
    fails: LintFailures = []
    skip = {".git", "raw", "tmp", "deliverables", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        if ".DS_Store" in filenames:
            rel_ds = (Path(dirpath) / ".DS_Store").relative_to(repo_root).as_posix()
            fails.append(("os-metadata", rel_ds, "remove Finder metadata file"))

    for p in sorted(repo_root.iterdir()):
        if p.is_symlink() or (p.is_dir() and p.name not in ROOT_ALLOWED_DIRS) or (p.is_file() and p.name not in ROOT_ALLOWED_FILES):
            fails.append(("repo-structure", p.name, "unexpected top-level entry"))
        elif p.is_dir() and p.name in {"_shared", "_templates"}:
            fails.extend(
                ("repo-structure", e.relative_to(repo_root).as_posix(), f"unexpected {p.name}/ symlink")
                for e in sorted(p.rglob("*"))
                if e.is_symlink()
            )

    wiki_root = repo_root / "wiki"
    wiki_dirs = frozenset(folder_types)
    root_allowed = WIKI_LEGACY_ALLOWED_FILES if allow_legacy_root else WIKI_ALLOWED_FILES
    if wiki_root.exists():
        for p in sorted(wiki_root.iterdir()):
            rel_p = p.relative_to(repo_root).as_posix()
            if p.is_symlink() or (p.is_file() and p.name not in root_allowed):
                fails.append(("wiki-structure", rel_p, "unexpected wiki/ entry"))
            elif p.is_dir():
                if p.name == "_state":
                    fails.extend(
                        ("wiki-structure", e.relative_to(repo_root).as_posix(), "unexpected wiki/_state/ entry")
                        for e in sorted(p.iterdir())
                        if e.is_symlink() or not e.is_file() or e.name not in WIKI_STATE_ALLOWED_FILES
                    )
                elif p.name == "_maintenance":
                    maint_allowed = WIKI_LEGACY_MAINTENANCE_ALLOWED_FILES if allow_legacy_root else WIKI_MAINTENANCE_ALLOWED_FILES
                    fails.extend(
                        ("wiki-structure", e.relative_to(repo_root).as_posix(), "unexpected wiki/_maintenance/ entry")
                        for e in sorted(p.iterdir())
                        if e.is_symlink() or not e.is_file() or e.name not in maint_allowed
                    )
                elif p.name == "_archive":
                    fails.extend(
                        ("wiki-structure", e.relative_to(repo_root).as_posix(), "unexpected wiki/_archive/ symlink")
                        for e in sorted(p.rglob("*"))
                        if e.is_symlink()
                    )
                elif p.name not in wiki_dirs:
                    fails.append(("wiki-structure", rel_p, "unexpected wiki/ folder"))
                else:
                    fails.extend(
                        ("wiki-structure", e.relative_to(repo_root).as_posix(), "entity folders may contain only direct .md files")
                        for e in sorted(p.iterdir())
                        if e.is_symlink() or e.is_dir() or (e.name != ".gitkeep" and e.suffix != ".md")
                    )
        if allow_legacy_root and (wiki_root / "_maintenance").is_dir():
            for name in sorted(MAINTENANCE_META_PAGES | LEGACY_MAINTENANCE_META_PAGES):
                if (wiki_root / f"{name}.md").exists() and (wiki_root / "_maintenance" / f"{name}.md").exists():
                    fails.append(("wiki-structure", f"wiki/{name}.md", "duplicate maintenance file at wiki/ root and wiki/_maintenance/"))

    domain_rel = find_meta_path(wiki_root, "domain", allow_legacy_root=allow_legacy_root).relative_to(repo_root).as_posix()
    fails.extend(
        ("entity-configuration", domain_rel, problem)
        for problem in validate_configured_layout(repo_root, folder_types, allow_legacy_root=allow_legacy_root)
    )

    bpath_rel = meta_relpath("raw-buckets.json")
    raw_allowed: set[str] | None = None
    try:
        raw_allowed = set(load_json(repo_root / bpath_rel)["buckets"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        fails.append(("raw-buckets", bpath_rel.as_posix(), f"invalid raw-buckets.json: {exc}"))
    raw_present: set[str] = set()
    raw_root = repo_root / "raw"
    if raw_root.exists():
        for p in sorted(raw_root.iterdir()):
            rel_p = p.relative_to(repo_root).as_posix()
            if p.is_file() and p.name.casefold() == ".ds_store":
                continue
            if p.is_symlink() or (p.is_file() and p.name not in RAW_ALLOWED_FILES):
                fails.append(("raw-structure", rel_p, "unexpected raw/ file or symlink"))
            elif p.is_dir():
                raw_present.add(p.name)
                if not KEBAB_RE.match(p.name) or (raw_allowed is not None and p.name not in raw_allowed):
                    fails.append(("raw-structure", rel_p, f"unregistered or non-kebab raw/ folder (see {bpath_rel.as_posix()})"))
    if raw_allowed is not None and not allow_missing_raw:
        fails.extend(("raw-structure", f"raw/{n}", "registered raw/ bucket is missing from disk") for n in sorted(raw_allowed - raw_present))
    return fails


def _gfm_heading_slugs(path: Path, text: str) -> set[str]:
    try:
        region = _split_frontmatter_region(text)
        body_offset = region[2] if region is not None else 0
    except FrontmatterError:
        body_offset = 0
    masked = mask_markdown(text, body_offset=body_offset, mask_inline_code=False).replace("\x00", " ")
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for line in markdown_lines(masked):
        if m := HEADING_RE.match(line.rstrip("\r\n")):
            raw_heading = TRAILING_HASH_RE.sub("", m.group(2)).strip().replace("`", "")
            base = _GFM_STRIP_RE.sub("", raw_heading.lower()).replace(" ", "-")
            seen = counts.get(base, 0)
            slugs.add(base if seen == 0 else f"{base}-{seen}")
            counts[base] = seen + 1
    return slugs


def _has_symlink_component(repo_root: Path, rel_path: str) -> bool:
    cur = repo_root
    for part in Path(rel_path).parts:
        cur /= part
        if cur.is_symlink():
            return True
    return False


def _check_workflow_links(
    repo_root: Path, *, restored: bool = False, anchor_cache: dict[Path, set[str]] | None = None
) -> LintFailures:
    fails: LintFailures = []
    docs = [
        repo_root / n
        for n in (
            "AGENTS.md",
            "README.md",
            "_meta/schema.md",
            "_meta/design-notes.md",
            "wiki/overview.md",
            "wiki/_maintenance/domain.md",
            "wiki/_maintenance/status.md",
        )
        if (repo_root / n).is_file()
    ]
    if (repo_root / "workflows").is_dir():
        docs.extend(sorted((repo_root / "workflows").rglob("*.md")))
    shared_dir = repo_root / "_shared"
    if shared_dir.is_dir() and not shared_dir.is_symlink():
        docs.extend(sorted(p for p in shared_dir.rglob("*.md") if p.is_file() and not p.is_symlink()))
    if (repo_root / "wiki").is_dir():
        docs.extend(sorted(p for p in (repo_root / "wiki").glob(f"*/{SHELF_INDEX_NAME}") if p.is_file() and not p.is_symlink()))
    skill_docs = sorted((repo_root / ".agents/skills").glob("wiki-*/SKILL.md")) if (repo_root / ".agents/skills").is_dir() else []
    acache = anchor_cache if anchor_cache is not None else {}
    parsed_skills: dict[Path, ParsedPage] = {}
    for doc in (*docs, *skill_docs):
        rel = doc.relative_to(repo_root).as_posix()
        try:
            text = doc.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            fails.append(("encoding", rel, f"not valid UTF-8: {exc}"))
            continue
        parsed = ParsedPage(doc, text)
        is_generated = rel == "wiki/_maintenance/status.md" or (
            doc.name == SHELF_INDEX_NAME and doc.parent.parent == repo_root / "wiki"
        )
        if not restored and not is_generated:
            for lineno, line in enumerate(text.splitlines(), 1):
                for ref in _OPERATIONAL_PATH_RE.findall(line):
                    # Fresh clones add the benchmark once real pages answer a user question.
                    if ref == "_meta/lookup-benchmark.json" and rel in {"workflows/ask.md", "workflows/maintain.md"}:
                        continue
                    target = repo_root / ref
                    if ".." in ref.split("/") or _has_symlink_component(repo_root, ref) or not target.is_file():
                        fails.append(("stale-path", rel, f"line {lineno}: {ref}"))
        if doc in skill_docs:
            parsed_skills[doc] = parsed
        fails.extend(
            _check_md_links_in_text(
                doc, parsed.masked.replace("\x00", " "), text, repo_root, acache, check_code="workflow-link", rel_label=rel
            )
        )
    for sdoc in skill_docs:
        if (sparsed := parsed_skills.get(sdoc)) is None:
            continue
        rel = sdoc.relative_to(repo_root).as_posix()
        if sparsed.fm_error or sparsed.fm is None or sparsed.fm.get("name", "").strip() != sdoc.parent.name or not sparsed.fm.get("description", "").strip():
            fails.append(("skill-wrapper", rel, "invalid skill frontmatter (name must match folder with description)"))
        else:
            wrefs = _WORKFLOW_REF_RE.findall(sparsed.body)
            if not wrefs:
                fails.append(("skill-wrapper", rel, "skill wrapper must reference a workflows/*.md file"))
            fails.extend(("skill-wrapper", rel, f"missing workflow target: {r}") for r in wrefs if not (repo_root / r).is_file())
    return fails


def _check_log_headers(wiki_root: Path, meta_texts: dict[str, str], *, allow_legacy_root: bool = False) -> LintFailures:
    log_rel = "wiki/" + find_meta_path(wiki_root, "log", allow_legacy_root=allow_legacy_root).relative_to(wiki_root).as_posix()
    text, err = read_meta(wiki_root, "log", meta_texts, allow_legacy_root=allow_legacy_root)
    if err or text is None:
        return [("log-entry-header", log_rel, err)] if err else []
    fails: LintFailures = []
    close_re: re.Pattern[str] | None = None
    for i, raw in enumerate(markdown_lines(text), 1):
        line = raw.rstrip("\r\n")
        if close_re is not None:
            if close_re.match(line):
                close_re = None
            elif line.startswith("## "):
                fails.append(("log-entry-header", log_rel, f"line {i}: fenced '## ' line"))
        elif fm := FENCE_OPEN_RE.match(line):
            close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fm.group(1)[0])}{{{len(fm.group(1))},}}[ \t]*$")
        elif line.startswith("## ") and parse_log_entry_date(line) is None:
            fails.append(("log-entry-header", log_rel, f"line {i}: unrecognized log header: {line.strip()!r}"))
    return fails


def _check_contradictions_sections(
    wiki_root: Path, meta_texts: dict[str, str], *, allow_legacy_root: bool = False
) -> LintFailures:
    text, err = read_meta(wiki_root, "contradictions", meta_texts, allow_legacy_root=allow_legacy_root)
    if err or text is None:
        return []
    contr_rel = find_meta_path(wiki_root, "contradictions", allow_legacy_root=allow_legacy_root).relative_to(wiki_root).as_posix()
    fails: LintFailures = []
    section: str | None = None
    for i, raw in enumerate(markdown_lines(authored_body_view(text)), 1):
        line = raw.rstrip("\r\n")
        if line.startswith("## "):
            heading = line[3:].strip().casefold()
            section = heading if heading in {"open", "resolved"} else None
        elif section is not None and (m := _CONTRADICTION_STATUS_RE.match(line)):
            status = m.group(1).strip().casefold()
            if section == "open" and status != "open":
                fails.append((
                    "contradictions-section",
                    contr_rel,
                    f"line {i}: '[Status: {status}]' entry under '## Open'; move to '## Resolved'",
                ))
            elif section == "resolved" and status == "open":
                fails.append((
                    "contradictions-section",
                    contr_rel,
                    f"line {i}: '[Status: open]' entry under '## Resolved'; move to '## Open'",
                ))
    return fails


def read_adjudications(path: Path = ADJUDICATIONS_PATH, *, restored: bool = False) -> tuple[dict[str, Any], str | None]:
    if not path.exists():
        return {}, None
    try:
        raw = load_json(path)
    except (OSError, ValueError) as exc:
        return {}, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return {}, "top level must be a JSON object"
    # Older archives contain retired review categories. Validate their original
    # shape and references only during restore, without rewriting saved bytes.
    allowed = _ADJ_ALL_KEYS.union(_RETIRED_PAGE_KEYS, _RETIRED_PAIR_KEYS) if restored else _ADJ_ALL_KEYS
    if unknown := sorted(k for k in set(raw) - allowed if not k.startswith("_")):
        return {}, f"unknown category key(s): {', '.join(unknown)}"
    for key in sorted(allowed & set(raw)):
        entries = raw[key]
        if not isinstance(entries, list):
            return {}, f"'{key}' must be a list"
        for e in entries:
            if not isinstance(e, dict) or not isinstance(e.get("reason"), str) or not e["reason"].strip() or not isinstance(e.get("date"), str) or parse_iso_date(e["date"]) is None:
                return {}, f"'{key}' entry needs non-empty reason and YYYY-MM-DD date"
            if key in (*_ADJ_PAGE_KEYS, *_RETIRED_PAGE_KEYS) and not isinstance(e.get("page"), str):
                return {}, f"'{key}' entry needs string page"
            if key in (*_RETIRED_PAIR_KEYS, "reviewed_recompile_candidates", "reviewed_stale_owner_links"):
                pair = e.get("pair")
                if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair)):
                    return {}, f"'{key}' entry needs 2-item string pair"
                if key in _RETIRED_PAIR_KEYS:
                    continue
                for val in pair:
                    try:
                        if validate_repo_path(val).startswith("wiki/") or not val.endswith(".md"):
                            raise RepoPathError("expected wiki-relative .md")
                    except RepoPathError as exc:
                        return {}, f"invalid {key} path {val!r}: {exc}"
                dkeys = ("compiled_sha256", "source_sha256") if key == "reviewed_recompile_candidates" else ("dependent_sha256", "owner_sha256")
                if any(k in e for k in dkeys) and not all(isinstance(e.get(k), str) and SHA256_RE.fullmatch(e[k]) for k in dkeys):
                    return {}, f"{key} review needs valid {dkeys[0]} and {dkeys[1]}"
            if key == "reviewed_quotes" and not (isinstance(e.get("page"), str) and isinstance(e.get("quote"), str)):
                return {}, "reviewed_quotes needs page and quote"
            if key == "reviewed_glossary_volatile" and not (isinstance(e.get("term"), str) and isinstance(e.get("phrase"), str)):
                return {}, "reviewed_glossary_volatile needs term and phrase"
    return raw, None


def _pair_digests_match(
    entry: dict[str, Any],
    digest_keys: tuple[str, str],
    repo_root: Path,
    parsed_pages: dict[Path, ParsedPage] | None,
) -> bool:
    for page, key in zip(entry["pair"], digest_keys, strict=True):
        if key not in entry:
            return False
        try:
            canon = resolve_repo_path(f"wiki/{page}", repo_root=repo_root, allowed_prefixes=("wiki",))
            abs_path = repo_root / canon
            text = (
                parsed_pages[abs_path].text
                if (parsed_pages and abs_path in parsed_pages)
                else (
                    parsed_pages[Path(canon)].text
                    if (parsed_pages and Path(canon) in parsed_pages)
                    else abs_path.read_text("utf-8")
                )
            )
            if sha256_bytes(canonical_authored_text(text).encode("utf-8")) != entry[key]:
                return False
        except (OSError, ValueError):
            return False
    return True


def load_adjudications(
    parsed_pages: dict[Path, ParsedPage] | None = None,
    *,
    repo_root: Path | None = None,
    raw_adjudications: dict[str, Any] | None = None,
) -> Adjudications:
    root = (repo_root or Path.cwd()).resolve()
    raw = raw_adjudications if raw_adjudications is not None else read_adjudications(root / ADJUDICATIONS_PATH)[0]
    reviews = raw.get("reviewed_recompile_candidates", [])
    current = {tuple(e["pair"]) for e in reviews if _pair_digests_match(e, ("compiled_sha256", "source_sha256"), root, parsed_pages)}
    owner_reviews = raw.get("reviewed_stale_owner_links", [])
    owner_current = {tuple(e["pair"]) for e in owner_reviews if _pair_digests_match(e, ("dependent_sha256", "owner_sha256"), root, parsed_pages)}
    return {
        "orphans": {e["page"] for e in raw.get("accepted_orphans", [])},
        "quotes": {(e["page"], normalize_quote(e["quote"])) for e in raw.get("reviewed_quotes", [])},
        "recompile": current,
        "recompile_inactive": {tuple(e["pair"]) for e in reviews} - current,
        "stale_owner_links": owner_current,
        "stale_owner_links_inactive": {tuple(e["pair"]) for e in owner_reviews} - owner_current,
        "glossary_volatile": {(e["term"], e["phrase"].lower()) for e in raw.get("reviewed_glossary_volatile", [])},
        "unconsumed_sources": {e["page"] for e in raw.get("reviewed_unconsumed_sources", [])},
        "bloated_entities": {e["page"] for e in raw.get("reviewed_bloated_entities", [])},
    }


def _check_adjudication_staleness(raw_adj: dict[str, Any], entity_rels: set[str], meta_texts: dict[str, str], adj_label: str) -> LintFailures:
    fails: LintFailures = []
    refd = [e["page"] for k in (*_ADJ_PAGE_KEYS, *_RETIRED_PAGE_KEYS, "reviewed_quotes") for e in raw_adj.get(k, [])]
    refd.extend(p for k in _RETIRED_PAIR_KEYS for entry in raw_adj.get(k, []) for p in entry["pair"])
    fails.extend(("adjudication-stale", adj_label, f"entry references missing page '{p}'") for p in sorted(set(refd) - entity_rels))
    for e in raw_adj.get("reviewed_recompile_candidates", []):
        comp, src = e["pair"]
        if comp not in entity_rels or Path(comp).parent.name == "sources":
            fails.append(("adjudication-stale", adj_label, f"invalid compiled page '{comp}'"))
        if src not in entity_rels or Path(src).parent.name != "sources":
            fails.append(("adjudication-stale", adj_label, f"invalid source page '{src}'"))
    allowed_meta = {f"{m}.md" for m in ("overview", "glossary") if meta_texts.get(m) is not None}
    for e in raw_adj.get("reviewed_stale_owner_links", []):
        dep, owner = e["pair"]
        if (dep not in entity_rels and dep not in allowed_meta) or Path(dep).parent.name == "sources":
            fails.append(("adjudication-stale", adj_label, f"invalid dependent page '{dep}'"))
        if owner not in entity_rels or Path(owner).parent.name == "sources":
            fails.append(("adjudication-stale", adj_label, f"invalid owner page '{owner}'"))
    if gv := raw_adj.get("reviewed_glossary_volatile", []):
        terms = {t for t, _ in glossary_entry_lines(meta_texts.get("glossary"))}
        fails.extend(("adjudication-stale", adj_label, f"invalid glossary_volatile entry {e['term']!r}") for e in gv if e["term"] not in terms or not VOLATILE_STATUS_RE.fullmatch(e["phrase"]))
    return fails


def run_tier1_lint(
    entity_pages: Sequence[Path] | None = None,
    *,
    repo_root: Path | None = None,
    provenance_view: str = "none",
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
    adjudications_out: dict[str, Any] | None = None,
    preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None,
    allow_missing_raw: bool = False,
) -> tuple[LintFailures, dict[Path, ParsedPage], dict[str, str]]:
    root = (repo_root or Path.cwd()).resolve()
    wiki_root = root / "wiki"
    try:
        folder_types, vocab = load_folder_types(root), load_schema_vocabularies(root)
    except RegistryError as exc:
        return [("entity-configuration", meta_relpath("entity-catalog.json").as_posix(), str(exc))], {}, {}

    def _norm(p: Path) -> Path:
        q = p if p.is_absolute() else (root / p)
        return q.parent.resolve() / q.name

    allow_legacy_root = provenance_view == "restored"
    local_parsed: dict[Path, ParsedPage] = (
        {_norm(k): v for k, v in parsed_pages.items()} if parsed_pages is not None else {}
    )
    local_meta = meta_texts if meta_texts is not None else {}
    raw_pages = (
        [_norm(p) for p in entity_pages]
        if entity_pages is not None
        else get_entity_pages(wiki_root, allow_legacy_root=allow_legacy_root)
    )
    regular = [p for p in raw_pages if not p.is_symlink() and p.is_file()]
    rule_slugs = {slug for slug, rel in FACTORY_RULE_PAGES.items() if (root / rel).is_file()}
    source_slugs = {p.stem for p in regular if p.parent.name == "sources"}

    fails: LintFailures = []
    encoding_fails: dict[Path, LintFailure] = {}
    preloaded_sources: dict[str, bytes] = {}
    for p in regular:
        rel = p.relative_to(wiki_root).as_posix()
        if p in local_parsed:
            if p.parent.name == "sources":
                preloaded_sources[f"wiki/{rel}"] = local_parsed[p].text.encode("utf-8")
            continue
        try:
            raw = p.read_bytes()
            local_parsed[p] = ParsedPage(p, raw.decode("utf-8"))
            if p.parent.name == "sources":
                preloaded_sources[f"wiki/{rel}"] = raw
        except (OSError, UnicodeDecodeError) as exc:
            encoding_fails[p] = ("encoding", rel, f"not valid UTF-8: {exc}")

    active_meta_pages = META_PAGES | LEGACY_MAINTENANCE_META_PAGES if allow_legacy_root else META_PAGES
    valid_slugs = {p.stem for p in regular} | active_meta_pages | rule_slugs
    anchor_cache: dict[Path, set[str]] = {}
    manifest_raw = load_manifest_raw_paths(root)
    empty_raw_tree = (
        not allow_missing_raw
        and provenance_view == "live"
        and preverified_raw_digests is None
        and bool(manifest_raw)
        and not has_any_raw_artifact_file(root)
    )
    use_manifest_raw = allow_missing_raw or empty_raw_tree
    registered_raw = manifest_raw if use_manifest_raw else None

    fails.extend(
        _check_folder_structure(
            root, folder_types, allow_legacy_root=allow_legacy_root, allow_missing_raw=use_manifest_raw
        )
    )
    if empty_raw_tree:
        fails.append((
            "raw-missing",
            "raw/",
            f"raw/ has 0 of {len(manifest_raw)} registered files on disk; restore from private backup or run lint.py --tier1 --allow-missing-raw",
        ))
    if provenance_view != "git":
        fails.extend(("raw-tracked", "raw/", i) for i in tracked_raw_issues(root))
    fails.extend(_check_workflow_links(root, restored=allow_legacy_root, anchor_cache=anchor_cache))
    for name in sorted(active_meta_pages):
        if err := read_meta(wiki_root, name, local_meta, allow_legacy_root=allow_legacy_root)[1]:
            mrel = find_meta_path(wiki_root, name, allow_legacy_root=allow_legacy_root).relative_to(root).as_posix()
            fails.append(("meta-encoding", mrel, err))
    fails.extend(_check_log_headers(wiki_root, local_meta, allow_legacy_root=allow_legacy_root))
    fails.extend(_check_contradictions_sections(wiki_root, local_meta, allow_legacy_root=allow_legacy_root))

    meta_paths = {
        p
        for n in active_meta_pages
        if (p := find_meta_path(wiki_root, n, allow_legacy_root=allow_legacy_root)).is_file()
    }
    for p in sorted(set(local_parsed) | meta_paths):
        p_text = (
            local_parsed[p].text
            if p in local_parsed
            else (read_meta(wiki_root, p.stem, local_meta, allow_legacy_root=allow_legacy_root)[0] or "")
        )
        # Older archives predate metadata citation checks. Live exports pass this check first.
        if p in meta_paths and not allow_legacy_root:
            for ln, _, errors in citation_lines(ParsedPage(p, p_text)):
                fails.extend(("citation-tag", p.relative_to(wiki_root).as_posix(), f"line {ln}: {err}") for err in errors)
        if "</content>" in p_text or "</invoke>" in p_text or "<parameter" in p_text:
            rel = p.relative_to(wiki_root).as_posix()
            for i, line in enumerate(markdown_lines(authored_body_view(p_text)), 1):
                if (s := line.strip()) in STRAY_TAG_EXACT or s.startswith("<parameter"):
                    fails.append(("stray-tag", rel, f"line {i}: stray tool-call artifact '{s}'"))

    idx_text, idx_err = read_meta(wiki_root, "index", local_meta, allow_legacy_root=allow_legacy_root)
    idx_targets: set[str] = set()
    idx_dups: set[str] = set()
    if idx_err:
        fails.append(("index", "wiki/index.md", idx_err))
    elif idx_text is not None:
        for t in re.findall(r"\]\(([^)]+?\.md)\)", authored_body_view(idx_text)):
            if t.endswith(f"/{SHELF_INDEX_NAME}"):
                continue
            (idx_dups if t in idx_targets else idx_targets).add(t)

    prov_issues: Sequence[str] = ()
    if use_manifest_raw:
        prov_issues = validate_manifest_provenance(root, preloaded_sources=preloaded_sources or None)
    elif provenance_view == "restored":
        prov_issues = validate_restored_provenance(root, preverified_raw_digests=preverified_raw_digests)
    elif provenance_view == "git":
        prov_issues = validate_staged_provenance(root)
    elif provenance_view == "live":
        prov_issues = validate_live_provenance(
            root, preloaded_sources=preloaded_sources or None, preverified_raw_digests=preverified_raw_digests
        )
    fails.extend(("raw-provenance", MANIFEST_PATH, i) for i in prov_issues)

    for name in sorted(active_meta_pages - {"log"}):
        if (meta_text := read_meta(wiki_root, name, local_meta, allow_legacy_root=allow_legacy_root)[0]) is not None:
            mpath = find_meta_path(wiki_root, name, allow_legacy_root=allow_legacy_root)
            mwiki_rel = mpath.relative_to(wiki_root).as_posix()
            mparsed = ParsedPage(mpath, meta_text)
            fails.extend(
                ("meta-dangling-link", f"{mwiki_rel}: [[{s}]]", "resolves to nothing")
                for s in sorted(set(dangling_slugs(meta_text, valid_slugs)))
            )
            if not allow_legacy_root:
                fails.extend(
                    ("wikilink-syntax", mwiki_rel, f"use relative Markdown link instead of [[{s}]]")
                    for s in sorted({s for s in LINK_RE.findall(mparsed.authored_link_view) if not s.endswith("/")})
                )
            fails.extend(
                _check_md_links_in_text(
                    mpath, mparsed.masked.replace("\x00", " "), meta_text, root, anchor_cache,
                    check_code="meta-dangling-link", rel_label=mwiki_rel,
                )
            )

    by_stem: dict[str, list[Path]] = {}
    for p in regular:
        by_stem.setdefault(p.stem, []).append(p)
        if p.stem in META_PAGES:
            fails.append(("duplicate-stem", p.relative_to(wiki_root).as_posix(), f"stem '{p.stem}' collides with reserved meta page"))
    for stem, ps in sorted(by_stem.items()):
        if len(ps) > 1:
            others = ", ".join(q.relative_to(wiki_root).as_posix() for q in ps)
            fails.extend(("duplicate-stem", p.relative_to(wiki_root).as_posix(), f"stem '{stem}' shared by: {others}") for p in ps)

    entity_rels = {p.relative_to(wiki_root).as_posix() for p in regular}
    for p in regular:
        if p in encoding_fails:
            fails.append(encoding_fails[p])
        else:
            fails.extend(
                _check_page(
                    p, local_parsed[p], valid_slugs, source_slugs, root, wiki_root, folder_types, vocab,
                    allow_legacy_root=allow_legacy_root, anchor_cache=anchor_cache, registered_raw=registered_raw,
                )
            )

    existing_meta = {p.relative_to(wiki_root).as_posix() for p in meta_paths}
    if not idx_err:
        fails.extend(("index-missing", r, "no row in index.md") for r in sorted(entity_rels - idx_targets))
        fails.extend(("index-stale", t, "index.md row points to missing page") for t in sorted(idx_targets - entity_rels - existing_meta) if "://" not in t)
        fails.extend(("index-duplicate", t, "multiple index.md rows point to this page") for t in sorted(idx_dups) if "://" not in t and t not in existing_meta)

    adj_file = root / ADJUDICATIONS_PATH
    adj_label = ADJUDICATIONS_PATH.as_posix()
    raw_adj, adj_err = read_adjudications(adj_file, restored=allow_legacy_root)
    if adjudications_out is not None and not adj_err:
        adjudications_out.update(raw_adj)
    fails.extend([("adjudication-file", adj_label, adj_err)] if adj_err else _check_adjudication_staleness(raw_adj, entity_rels, local_meta, adj_label))
    if parsed_pages is not None:
        parsed_pages.update(local_parsed)
    return list(dict.fromkeys(fails)), local_parsed, local_meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tier1", action="store_true")
    ap.add_argument(
        "--allow-missing-raw",
        action="store_true",
        help="Validate raw/ references against wiki/_state/raw-artifacts.json without requiring raw/ files on disk.",
    )
    ap.add_argument("--repo-root", type=Path, default=Path.cwd())
    args = ap.parse_args(argv)
    root = args.repo_root.resolve()
    wiki_root = root / "wiki"
    if not wiki_root.exists():
        print(f"Error: 'wiki/' not found in {root}", file=sys.stderr)
        return 2

    entity_pages = [p for p in get_entity_pages(wiki_root) if not p.is_symlink() and p.is_file()]
    meta_texts: dict[str, str] = {}
    parsed_pages: dict[Path, ParsedPage] = {}
    raw_adj: dict[str, Any] = {}
    print(f"Wiki lint: {len(entity_pages)} entity pages\n")
    t1, _, _ = run_tier1_lint(
        entity_pages,
        repo_root=root,
        provenance_view="live",
        parsed_pages=parsed_pages,
        meta_texts=meta_texts,
        adjudications_out=raw_adj,
        allow_missing_raw=args.allow_missing_raw,
    )
    print("TIER 1  (deterministic; must fix)")
    if not t1:
        print("  all checks passed")
    else:
        by_chk: dict[str, list[tuple[str, str]]] = {}
        for chk, page, detail in t1:
            by_chk.setdefault(chk, []).append((page, detail))
        for chk, rows in sorted(by_chk.items()):
            print(f"  [{chk}]  {len(rows)}")
            for page, detail in rows[:25]:
                print(f"      {page}: {detail}")
            if len(rows) > 25:
                print(f"      ... and {len(rows) - 25} more")
    print()

    t2_count = 0
    if not args.tier1:
        t2_skipped: dict[str, int] = {}
        t2, suppressed = run_tier2_lint(
            entity_pages,
            load_adjudications(parsed_pages, repo_root=root, raw_adjudications=raw_adj),
            repo_root=root,
            parsed_pages=parsed_pages,
            meta_texts=meta_texts,
            skipped_out=t2_skipped,
        )
        print("TIER 2  (review; ranked candidates, judgment decides)")
        for key, label, _ in TIER2_SIGNALS:
            items = t2[key]
            t2_count += len(items)
            print(f"  {label}: {len(items)}")
            for it in items:
                print(f"      {it}")
            if key == "quote_mismatch" and (skipped := t2_skipped.get("quote_mismatch", 0)):
                print(f"      (skipped {skipped} quote(s) with non-text or unavailable raw sources)")
        if suppressed:
            print(f"  (adjudicated, suppressed via {ADJUDICATIONS_PATH}: {suppressed})")
        print()

    print(f"Summary: {len(t1)} Tier-1 failure(s)" + ("" if args.tier1 else f"; {t2_count} Tier-2 candidate(s)"))
    return 1 if t1 else 0


if __name__ == "__main__":
    raise SystemExit(main())
