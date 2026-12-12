#!/usr/bin/env python3
"""Lint the wiki against its own rules, split by Tier 1 (hard) and Tier 2 (ranked review)."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from _repo_paths import registry_relpath
from _wiki_parse import FACTORY_RULE_PAGES, META_PAGES, ParsedPage, authored_body_view, dangling_slugs, get_entity_pages
from capture_ledger import CapturePolicyError, load_capture_policy
from wiki_lint_checks import (
    TIER1_PAGE_CHECKS,
    TIER1_PATH_CHECKS,
    check_domain_configuration,
    check_folder_structure,
    check_log_entry_headers,
    check_meta_utf8,
    check_no_tracked_raw,
    check_stale_sweep_proof_entries,
    check_stray_tool_tags,
    parse_sourcing_queue_count_markers,
    resolve_active_entity_catalog,
)
from wiki_lint_core import (
    ADJUDICATIONS_PATH,
    LintFailures,
    PageContext,
    VOLATILE_STATUS_RE,
    WIKI_ALLOWED_FILES,
    WIKI_ROOT,
    glossary_entry_lines,
    load_adjudications,
    read_adjudications,
    read_meta,
)
from wiki_lint_signals import TIER2_SIGNALS, run_tier2_lint
from wiki_provenance import (
    MANIFEST_PATH,
    validate_live_provenance,
    validate_restored_provenance,
    validate_staged_provenance,
)


def parse_index_targets(meta_texts: dict[str, str] | None = None) -> tuple[set[str], list[str], LintFailures]:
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


def meta_dangling_links(valid_slugs: Collection[str], meta_texts: dict[str, str] | None = None) -> list[str]:
    out: list[str] = []
    for name in sorted(META_PAGES - {"log"}):
        text, _ = read_meta(name, meta_texts)
        if text is not None:
            out.extend(f"{name}.md: [[{slug}]]" for slug in dangling_slugs(text, valid_slugs))
    return sorted(set(out))


def _factory_rule_slugs() -> set[str]:
    return {slug for slug, rel in FACTORY_RULE_PAGES.items() if Path(rel).is_file()}


def run_tier1_lint(
    entity_pages: Sequence[Path] | None = None,
    valid_slugs: Collection[str] | None = None,
    index_targets: set[str] | None = None,
    index_duplicates: Sequence[str] = (),
    index_read_fails: Sequence[tuple[str, str, str]] = (),
    *,
    provenance_view: str = "none",
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
    adjudications_out: dict[str, object] | None = None,
    preverified_raw_digests: Mapping[str, tuple[int, str]] | None = None,
) -> tuple[LintFailures, dict[Path, ParsedPage], dict[str, str]]:
    """Run all Tier-1 deterministic checks and return (failures, parsed_pages, meta_texts)."""
    local_parsed = parsed_pages if parsed_pages is not None else {}
    local_meta = meta_texts if meta_texts is not None else {}
    regular = [
        p for p in (entity_pages if entity_pages is not None else get_entity_pages(WIKI_ROOT))
        if not p.is_symlink() and p.is_file()
    ]
    if valid_slugs is None:
        valid_slugs = {p.stem for p in regular} | META_PAGES | _factory_rule_slugs()
    if index_targets is None:
        index_targets, index_duplicates, index_read_fails = parse_index_targets(local_meta)

    fails: LintFailures = []
    encoding_fails: dict[Path, tuple[str, str, str]] = {}
    preloaded_sources: dict[str, bytes] = {}
    preparsed_sources: dict[str, tuple[str, list[str]]] = {}
    for p in regular:
        if p in local_parsed:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        try:
            raw = p.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            msg = f"not valid UTF-8: {exc}" if isinstance(exc, UnicodeDecodeError) else f"could not read: {exc}"
            encoding_fails[p] = ("encoding", rel, msg)
            continue
        parsed = ParsedPage(p, text)
        local_parsed[p] = parsed
        if p.parent.name == "sources":
            preloaded_sources[f"wiki/{rel}"] = raw
            if not parsed.fm_error and parsed.fm is not None:
                preparsed_sources[f"wiki/{rel}"] = (parsed.fm.get("type", "").strip("\"'"), parsed.source_items)

    restored = provenance_view == "restored"
    active_catalog, catalog_fails = resolve_active_entity_catalog(require_present=restored)
    active_folder_types = active_catalog.folder_types
    fails.extend(catalog_fails)
    fails.extend(check_domain_configuration(catalog=active_catalog))
    fails.extend(check_folder_structure(allowed_wiki_dirs=set(active_folder_types)))
    fails.extend(check_no_tracked_raw())
    fails.extend(check_meta_utf8(local_meta))
    fails.extend(check_stray_tool_tags(local_parsed, local_meta))
    fails.extend(parse_sourcing_queue_count_markers(local_meta, folder_types=active_folder_types)[1])
    fails.extend(check_log_entry_headers(local_meta))
    fails.extend(check_stale_sweep_proof_entries(local_meta))
    fails.extend(index_read_fails)

    policy_path = registry_relpath("capture-policy.json")
    try:
        load_capture_policy(policy_path)
    except CapturePolicyError as exc:
        fails.append(("capture-policy", str(policy_path), str(exc)))

    cwd = Path.cwd().resolve()
    if provenance_view == "restored":
        prov_issues = validate_restored_provenance(cwd, preverified_raw_digests=preverified_raw_digests)
    elif provenance_view == "git":
        prov_issues = validate_staged_provenance(cwd)
    elif provenance_view == "live":
        prov_issues = validate_live_provenance(cwd, preloaded_sources=preloaded_sources, preparsed_sources=preparsed_sources)
    else:
        prov_issues = ()
    fails.extend(("raw-provenance", MANIFEST_PATH, i) for i in prov_issues)

    by_stem: dict[str, list[Path]] = {}
    for p in regular:
        by_stem.setdefault(p.stem, []).append(p)
    source_slugs = {p.stem for p in regular if p.parent.name == "sources"}

    fails.extend(("meta-dangling-link", hit, "resolves to nothing") for hit in meta_dangling_links(valid_slugs, local_meta))
    for stem, ps in sorted(by_stem.items()):
        if len(ps) > 1:
            others = ", ".join(str(q.relative_to(WIKI_ROOT)) for q in ps)
            for p in ps:
                fails.append(("duplicate-stem", str(p.relative_to(WIKI_ROOT)), f"stem '{stem}' is shared by: {others}"))

    entity_relpaths: set[str] = set()
    scope_cache: dict[str, Path | None] = {}
    for p in regular:
        rel = str(p.relative_to(WIKI_ROOT))
        entity_relpaths.add(rel)
        if p in encoding_fails:
            fails.append(encoding_fails[p])
            continue
        parsed = local_parsed[p]
        ctx = PageContext(
            p, parsed.text, valid_slugs, source_slugs,
            parsed=parsed, folder_types=active_folder_types, repo_root=cwd, scope_cache=scope_cache,
        )
        for check in TIER1_PATH_CHECKS:
            fails.extend(check(ctx))
        if ctx.fm is None:
            detail = "missing or malformed frontmatter" + (f": {ctx.frontmatter_error}" if ctx.frontmatter_error else "")
            fails.append(("frontmatter", rel, detail))
            continue
        for check in TIER1_PAGE_CHECKS:
            fails.extend(check(ctx))

    existing_meta = {n for n in WIKI_ALLOWED_FILES if (WIKI_ROOT / n).is_file()}
    if not index_read_fails:
        for r in sorted(entity_relpaths - index_targets):
            fails.append(("index-missing", r, "no row in index.md"))
        for t in sorted(index_targets - entity_relpaths - existing_meta):
            if "://" not in t:
                fails.append(("index-stale", t, "index.md row points to missing page"))
        for t in index_duplicates:
            if "://" not in t and t not in existing_meta:
                fails.append(("index-duplicate", t, "multiple index.md rows point to this page"))

    adj_path = ADJUDICATIONS_PATH
    raw, adj_err = read_adjudications(adj_path)
    if adjudications_out is not None and not adj_err:
        adjudications_out.update(raw)
    if adj_err:
        fails.append(("adjudication-file", str(adj_path), adj_err))
    else:
        referenced = [e["page"] for k in ("accepted_orphans", "hub_pages", "reviewed_confidence_low", "reviewed_quotes", "reviewed_unconsumed_sources") for e in raw.get(k, [])]  # type: ignore[union-attr]
        referenced += [p for k in ("skipped_crossref_pairs", "reviewed_near_duplicates") for e in raw.get(k, []) for p in e["pair"]]  # type: ignore[union-attr]
        for page in sorted(set(referenced)):
            if page not in entity_relpaths:
                fails.append(("adjudication-stale", str(adj_path), f"entry references missing page '{page}'"))
        for e in raw.get("reviewed_recompile_candidates", []):  # type: ignore[union-attr]
            comp, src = e["pair"]
            if comp not in entity_relpaths:
                fails.append(("adjudication-stale", str(adj_path), f"recompile entry references missing compiled page '{comp}'"))
            elif Path(comp).parent.name == "sources":
                fails.append(("adjudication-stale", str(adj_path), f"recompile compiled page must not be under sources/: '{comp}'"))
            if src not in entity_relpaths:
                fails.append(("adjudication-stale", str(adj_path), f"recompile entry references missing source page '{src}'"))
            elif Path(src).parent.name != "sources":
                fails.append(("adjudication-stale", str(adj_path), f"recompile source page must be under sources/: '{src}'"))
        if gv := raw.get("reviewed_glossary_volatile", []):
            terms = {t for t, _ in glossary_entry_lines(local_meta.get("glossary"))}
            for e in gv:  # type: ignore[union-attr]
                if e["term"] not in terms:
                    fails.append(("adjudication-stale", str(adj_path), f"glossary_volatile entry references missing glossary term '{e['term']}'"))
                if not VOLATILE_STATUS_RE.fullmatch(e["phrase"]):
                    fails.append(("adjudication-stale", str(adj_path), f"glossary_volatile phrase '{e['phrase']}' is not in the volatile-language vocabulary"))

    return list(dict.fromkeys(fails)), local_parsed, local_meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lint the wiki by enforcement tier.")
    ap.add_argument("--strict", action="store_true", help="fail on Tier-2 candidates too")
    ap.add_argument("--tier1", action="store_true", help="run Tier 1 only")
    ap.add_argument("--restored-tree", action="store_true", help="validate restored raw/source closure without Git history")
    ap.add_argument("--git-view", action="store_true", help="validate the staged manifest and source closure")
    args = ap.parse_args(argv)
    if (args.restored_tree or args.git_view) and not args.tier1:
        ap.error("--restored-tree and --git-view require --tier1")
    if args.restored_tree and args.git_view:
        ap.error("--restored-tree and --git-view are mutually exclusive")
    if not WIKI_ROOT.exists():
        print(f"Error: 'wiki/' not found. Run from the repo root. cwd={Path.cwd()}", file=sys.stderr)
        return 2

    entity_pages = [p for p in get_entity_pages(WIKI_ROOT) if not p.is_symlink() and p.is_file()]
    valid_slugs = {p.stem for p in entity_pages} | META_PAGES | _factory_rule_slugs()
    meta_texts: dict[str, str] = {}
    parsed_pages: dict[Path, ParsedPage] = {}
    raw_adj: dict[str, object] = {}
    idx_targets, idx_dups, idx_fails = parse_index_targets(meta_texts)

    print(f"Wiki lint: {len(entity_pages)} entity pages\n")
    t1, _, _ = run_tier1_lint(
        entity_pages, valid_slugs, idx_targets, idx_dups, idx_fails,
        provenance_view="restored" if args.restored_tree else ("git" if args.git_view else "live"),
        parsed_pages=parsed_pages, meta_texts=meta_texts, adjudications_out=raw_adj,
    )
    print("TIER 1  (deterministic; must fix)")
    if not t1:
        print("  all checks passed")
    else:
        by_check: dict[str, list[tuple[str, str]]] = {}
        for chk, page, detail in t1:
            by_check.setdefault(chk, []).append((page, detail))
        for chk in sorted(by_check):
            rows = by_check[chk]
            print(f"  [{chk}]  {len(rows)}")
            for page, detail in rows[:25]:
                print(f"      {page}: {detail}")
            if len(rows) > 25:
                print(f"      ... and {len(rows) - 25} more")
    print()

    t2 = None
    if not args.tier1:
        t2 = run_tier2_lint(entity_pages, load_adjudications(parsed_pages, raw_adjudications=raw_adj), parsed_pages=parsed_pages, meta_texts=meta_texts)
        suppressed = t2.pop("_suppressed", 0)
        print("TIER 2  (review; ranked candidates, judgment decides)")
        for key, label, _ in TIER2_SIGNALS:
            items = t2[key]
            print(f"  {label}: {len(items)}")
            for it in items:  # type: ignore[union-attr]
                if key == "near_duplicate":
                    print(f"      {it[1]}  ~  {it[2]}  (jaccard {it[0]:.2f})")
                elif key == "missing_related":
                    print(f"      {it[2]}  +  {it[3]}  (overlap {it[0]:.2f}, {it[1]} shared)")
                else:
                    print(f"      {it}")
        if suppressed:
            print(f"  (adjudicated, suppressed via {ADJUDICATIONS_PATH}: {suppressed})")
        print()

    print(f"Summary: {len(t1)} Tier-1 failure(s)" + ("" if args.tier1 else f"; {sum(len(v) for v in t2.values())} Tier-2 candidate(s)"))  # type: ignore[union-attr]
    return 1 if t1 or (args.strict and t2 and any(t2.values())) else 0


if __name__ == "__main__":
    sys.exit(main())
