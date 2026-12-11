#!/usr/bin/env python3
"""Tier-1 wiki lint orchestration over repository and page checks."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from pathlib import Path

from _wiki_parse import META_PAGES, ParsedPage, dangling_slugs
from capture_ledger import CAPTURE_POLICY_REL as CAPTURE_POLICY_PATH, CapturePolicyError, load_capture_policy
from wiki_lint_adjudications import glossary_entry_lines
from wiki_lint_contract import (
    ADJUDICATIONS_PATH,
    LintFailures,
    PageContext,
    VOLATILE_STATUS_RE,
    WIKI_ALLOWED_FILES,
    WIKI_ROOT,
)
from wiki_lint_page_checks import TIER1_PAGE_CHECKS, TIER1_PATH_CHECKS
from wiki_lint_current_state import (
    CURRENT_STATE_OWNERS_PATH,
    load_current_state_owner_registry,
)
from wiki_lint_home_records import (
    HOME_RECORDS_PATH,
    load_home_record_isolation_policy,
)
from wiki_lint_repository_checks import (
    check_domain_configuration,
    check_folder_structure,
    check_log_entry_headers,
    check_meta_utf8,
    check_no_tracked_raw,
    check_sourcing_queue_count_markers,
    check_stale_sweep_proof_entries,
    check_stray_tool_tags,
    read_adjudications,
)
from wiki_provenance import (
    MANIFEST_PATH,
    validate_live_provenance,
    validate_restored_provenance,
    validate_staged_provenance,
)


def meta_dangling_links(
    valid_slugs: Collection[str],
    meta_texts: dict[str, str] | None = None,
) -> list[str]:
    """Dangling [[links]] in wiki/ meta pages (excluding log.md)."""
    out = []
    for name in sorted(META_PAGES):
        if name == "log":
            continue
        if meta_texts is not None and name in meta_texts:
            text = meta_texts[name]
        else:
            p = WIKI_ROOT / f"{name}.md"
            if not p.exists():
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
        for slug in dangling_slugs(text, valid_slugs):
            out.append(f"{name}.md: [[{slug}]]")
    return sorted(set(out))


def run_tier1_lint(
    entity_pages: Sequence[Path],
    valid_slugs: Collection[str],
    index_targets: set[str],
    index_duplicates: Sequence[str],
    index_read_fails: Sequence[tuple[str, str, str]] = (),
    *,
    provenance_view: str = "none",
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> LintFailures:
    """Compose repository and page checks while preserving failure order."""
    fails = []  # (check, page_relpath, detail)
    regular_entity_pages = [
        p for p in entity_pages if not p.is_symlink() and p.is_file()
    ]
    encoding_fails: dict[Path, tuple[str, str, str]] = {}
    local_parsed = parsed_pages if parsed_pages is not None else {}
    for p in regular_entity_pages:
        if p in local_parsed:
            continue
        r_pre = str(p.relative_to(WIKI_ROOT))
        try:
            text_pre = p.read_text(encoding="utf-8")
        except UnicodeDecodeError as e:
            encoding_fails[p] = ("encoding", r_pre, f"not valid UTF-8: {e}")
            continue
        except OSError as e:
            encoding_fails[p] = ("encoding", r_pre, f"could not read: {e}")
            continue
        local_parsed[p] = ParsedPage(p, text_pre)

    restored = provenance_view == "restored"
    fails.extend(check_domain_configuration())
    fails.extend(check_folder_structure(restored_tree=restored))
    fails.extend(check_no_tracked_raw())
    fails.extend(check_meta_utf8(meta_texts))
    fails.extend(check_stray_tool_tags(local_parsed, meta_texts))
    fails.extend(check_sourcing_queue_count_markers(meta_texts))
    fails.extend(check_log_entry_headers(meta_texts))
    fails.extend(check_stale_sweep_proof_entries(meta_texts))
    fails.extend(index_read_fails)
    policy_path = CAPTURE_POLICY_PATH
    if restored and not policy_path.exists() and Path("scripts/capture-policy.json").exists():
        policy_path = Path("scripts/capture-policy.json")
    try:
        load_capture_policy(policy_path)
    except CapturePolicyError as exc:
        fails.append(("capture-policy", str(policy_path), str(exc)))
    if provenance_view == "restored":
        provenance_issues = validate_restored_provenance(Path.cwd())
    elif provenance_view == "git":
        provenance_issues = validate_staged_provenance(Path.cwd())
    elif provenance_view == "live":
        provenance_issues = validate_live_provenance(Path.cwd())
    else:
        provenance_issues = ()
    manifest_label = MANIFEST_PATH
    if restored and not Path(MANIFEST_PATH).exists() and Path("scripts/raw-artifacts.json").exists():
        manifest_label = "scripts/raw-artifacts.json"
    fails.extend(("raw-provenance", manifest_label, issue) for issue in provenance_issues)

    def rel(p):
        return str(p.relative_to(WIKI_ROOT))

    # wikilinks resolve by bare stem, so two pages sharing one is an
    # ambiguous link target and a miscounted inbound graph
    by_stem = {}
    for p in regular_entity_pages:
        by_stem.setdefault(p.stem, []).append(p)
    # source-page slugs, for resolving bare-slug provenance refs
    source_slugs = {
        p.stem for p in regular_entity_pages if p.parent.name == "sources"
    }

    # meta-page dangling links are a hard failure too: a broken [[link]] in
    # index/overview/glossary/synthesis is as deterministic as one on an entity
    # page, so it gates the commit rather than only surfacing for review.
    for hit in meta_dangling_links(valid_slugs, meta_texts):
        fails.append(("meta-dangling-link", hit, "resolves to nothing"))
    for stem, ps in sorted(by_stem.items()):
        if len(ps) > 1:
            others = ", ".join(rel(q) for q in ps)
            for p in ps:
                fails.append(("duplicate-stem", rel(p), f"stem '{stem}' is shared by: {others}"))

    entity_relpaths = set()
    for p in regular_entity_pages:
        r = rel(p)
        entity_relpaths.add(r)
        if p in encoding_fails:
            fails.append(encoding_fails[p])
            continue
        parsed = local_parsed[p]
        text = parsed.text

        ctx = PageContext(
            p,
            text,
            valid_slugs,
            source_slugs,
            parsed=parsed,
            restored_tree=restored,
        )

        # path-only checks run even without parseable frontmatter.
        for check in TIER1_PATH_CHECKS:
            fails.extend(check(ctx))

        if ctx.fm is None:
            detail = "missing or malformed frontmatter"
            if ctx.frontmatter_error:
                detail += f": {ctx.frontmatter_error}"
            fails.append(("frontmatter", r, detail))
            continue

        # frontmatter-dependent per-page checks, in registry order.
        for check in TIER1_PAGE_CHECKS:
            fails.extend(check(ctx))

    # index coverage (only for paths that name an entity folder). If index.md
    # itself is unreadable, report that root cause instead of flooding the output
    # with every page as index-missing.
    existing_meta_files = {
        name for name in WIKI_ALLOWED_FILES if (WIKI_ROOT / name).is_file()
    }
    if restored:
        existing_meta_files |= {
            name for name in ("SCHEMA.md", "design-notes.md") if (WIKI_ROOT / name).is_file()
        }
    if not index_read_fails:
        for r in sorted(entity_relpaths - index_targets):
            fails.append(("index-missing", r, "no row in index.md"))
        for t in sorted(index_targets - entity_relpaths - existing_meta_files):
            if "://" not in t:
                fails.append(("index-stale", t, "index.md row points to missing page"))
        for t in index_duplicates:
            if "://" not in t and t not in existing_meta_files:
                fails.append(("index-duplicate", t, "multiple index.md rows point to this page"))

    all_wiki_relpaths = entity_relpaths | existing_meta_files

    owners_path = CURRENT_STATE_OWNERS_PATH
    if restored and not owners_path.exists() and Path("scripts/current-state-owners.json").exists():
        owners_path = Path("scripts/current-state-owners.json")
    owner_registry = load_current_state_owner_registry(owners_path)
    if owner_registry.error:
        fails.append((
            "current-state-owners",
            str(owners_path),
            owner_registry.error,
        ))
    else:
        for owner in sorted(owner_registry.owners):
            if owner not in all_wiki_relpaths:
                fails.append((
                    "current-state-owners",
                    str(owners_path),
                    f"entry references missing page '{owner}'",
                ))

    home_path = HOME_RECORDS_PATH
    if restored and not home_path.exists() and Path("scripts/home-records.json").exists():
        home_path = Path("scripts/home-records.json")
    home_policy, home_error = load_home_record_isolation_policy(home_path)
    if home_error:
        fails.append(("home-records", str(home_path), home_error))
    elif home_policy is not None:
        entity_stems = {path.stem for path in regular_entity_pages}
        registered = set(home_policy.consumer_slugs)
        if home_policy.records_slug:
            registered.add(home_policy.records_slug)
        for slug in sorted(registered):
            if slug not in entity_stems:
                fails.append((
                    "home-records",
                    str(home_path),
                    f"entry references missing page '{slug}'",
                ))

    # the adjudication file must parse and every entry must reference an
    # existing page; otherwise suppression silently turns off or a rename
    # silently detaches the settled judgment.
    adj_path = ADJUDICATIONS_PATH
    if restored and not adj_path.exists() and Path("scripts/lint-adjudications.json").exists():
        adj_path = Path("scripts/lint-adjudications.json")
    raw, adj_err = read_adjudications(restored_tree=restored)
    if adj_err:
        fails.append(("adjudication-file", str(adj_path), adj_err))
    else:
        referenced = []
        for key in ("accepted_orphans", "hub_pages", "reviewed_confidence_low",
                    "reviewed_home_record_isolation", "reviewed_quotes",
                    "reviewed_authority_missing",
                    "reviewed_unconsumed_sources"):
            referenced += [e["page"] for e in raw.get(key, [])]
        for key in ("skipped_crossref_pairs", "reviewed_near_duplicates"):
            for e in raw.get(key, []):
                referenced += e["pair"]
        for page in sorted(set(referenced)):
            if page not in entity_relpaths:
                fails.append(("adjudication-stale", str(adj_path),
                              f"entry references missing page '{page}'"))
        drift_referenced = []
        for entry in raw.get("reviewed_status_drift", []):
            drift_referenced += entry["pair"]
        for page in sorted(set(drift_referenced)):
            if page not in all_wiki_relpaths:
                fails.append((
                    "adjudication-stale",
                    str(adj_path),
                    f"status_drift entry references missing page '{page}'",
                ))
        for e in raw.get("reviewed_recompile_candidates", []):
            compiled, source = e["pair"]
            if compiled not in entity_relpaths:
                fails.append(("adjudication-stale", str(adj_path),
                              f"recompile entry references missing compiled page '{compiled}'"))
            elif Path(compiled).parent.name == "sources":
                fails.append(("adjudication-stale", str(adj_path),
                              f"recompile compiled page must not be under sources/: '{compiled}'"))
            if source not in entity_relpaths:
                fails.append(("adjudication-stale", str(adj_path),
                              f"recompile entry references missing source page '{source}'"))
            elif Path(source).parent.name != "sources":
                fails.append(("adjudication-stale", str(adj_path),
                              f"recompile source page must be under sources/: '{source}'"))
        gv_entries = raw.get("reviewed_glossary_volatile", [])
        if gv_entries:
            glossary_text = meta_texts.get("glossary") if meta_texts is not None else None
            glossary_terms = {term for term, _line in glossary_entry_lines(glossary_text)}
            for e in gv_entries:
                if e["term"] not in glossary_terms:
                    fails.append(("adjudication-stale", str(adj_path),
                                  "glossary_volatile entry references missing "
                                  f"glossary term '{e['term']}'"))
                if not VOLATILE_STATUS_RE.fullmatch(e["phrase"]):
                    fails.append(("adjudication-stale", str(adj_path),
                                  f"glossary_volatile phrase '{e['phrase']}' is "
                                  "not in the volatile-language vocabulary"))

    seen = set()
    deduped = []
    for f in fails:
        if f not in seen:
            seen.add(f)
            deduped.append(f)
    return deduped


def parse_index_targets(
    meta_texts: dict[str, str] | None = None,
) -> tuple[set[str], list[str], LintFailures]:
    """(targets, duplicates, read_fails): every .md path index.md links."""
    idx = WIKI_ROOT / "index.md"
    if meta_texts is not None and "index" in meta_texts:
        text = meta_texts["index"]
    else:
        if not idx.exists():
            return set(), [], []
        try:
            text = idx.read_text(encoding="utf-8")
            if meta_texts is not None:
                meta_texts["index"] = text
        except UnicodeDecodeError as e:
            return set(), [], [("index", str(idx), f"not valid UTF-8: {e}")]
    targets = re.findall(r"\]\(([^)]+?\.md)\)", text)
    seen, dups = set(), set()
    for t in targets:
        if t in seen:
            dups.add(t)
        seen.add(t)
    return seen, sorted(dups), []


__all__ = ["parse_index_targets", "run_tier1_lint"]
