#!/usr/bin/env python3
"""Ranked, non-blocking review signals for wiki lint Tier 2."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import TypedDict, Union

from _wiki_parse import LINK_RE, ParsedPage, authored_body_view, markdown_lines, parse_log_entry_type
from review_due import parse_iso_date, parse_review_by
from wiki_lint_checks import parse_sourcing_queue_count_markers, resolve_active_entity_catalog
from wiki_lint_core import (
    Adjudications,
    LOG_ROTATION_WARN_BYTES,
    LOG_ROTATION_WARN_LINES,
    STATUS_RE,
    VOLATILE_STATUS_RE,
    WIKI_ROOT,
    glossary_entry_lines,
    normalize_quote,
    read_meta,
    source_repo_references,
    tokens,
)

SYNTHESIS_BURST_THRESHOLD = 8
# Stop quoted span at blank lines (double newline) so unrelated paragraphs cannot match.
QUOTED_CITATION_RE = re.compile(
    r'["“]((?:(?!\n[ \t]*\n)[^"“”]){20,}?)["”]\s*\((?:own[^)]*?, )?source[sd]?:?\s*([^)]*\[\[[^)]*)\)',
    re.IGNORECASE,
)


class Tier2PageFacts(TypedDict):
    fm: dict[str, str]
    status_date: date | None
    freshness: date | None
    tokens: set[str]
    words: int
    body_links: bool
    source_items: list[str]


Tier2Item = Union[str, tuple[float, str, str], tuple[float, int, str, str]]
Tier2SignalResult = tuple[list[Tier2Item], int]
Tier2Report = dict[str, Union[list[Tier2Item], int]]


def _latest_status_date(parsed: ParsedPage) -> date | None:
    vals = [d for v in STATUS_RE.findall(parsed.authored_link_view) if (d := parse_iso_date(v)) is not None]
    return max(vals) if vals else None


def quote_fragments(quote: str) -> list[str]:
    return [f for p in re.split(r"\.\.\.|…|\[[^\]]*\]", quote) if len((f := normalize_quote(p)).split()) >= 6]


def _raw_text_haystacks(canonical: str, repo_root: Path, cache: dict[str, list[str]]) -> list[str]:
    if canonical in cache:
        return cache[canonical]
    rp = repo_root.joinpath(*canonical.split("/"))
    found: list[str] = []
    targets = [rp] if rp.is_file() else (sorted(p for p in rp.rglob("*") if p.is_file() and not p.is_symlink()) if rp.is_dir() else [])
    for target in targets:
        try:
            found.append(normalize_quote(target.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    cache[canonical] = found
    return found


def quote_mismatches(
    entity_pages: Sequence[Path],
    adjudicated_quotes: set[object],
    used: set[object] | None = None,
    *,
    parsed_pages: dict[Path, ParsedPage] | None = None,
) -> tuple[list[str], int]:
    by_stem = {p.stem: p for p in entity_pages}
    repo_root = Path.cwd().resolve()
    slug_cache: dict[str, list[str]] = {}
    raw_cache: dict[str, list[str]] = {}

    def haystacks_for_slug(slug: str) -> list[str]:
        if slug in slug_cache:
            return slug_cache[slug]
        cited = by_stem.get(slug)
        if cited is None:
            slug_cache[slug] = []
            return []
        if parsed_pages is not None and cited in parsed_pages:
            cp = parsed_pages[cited]
        else:
            try:
                cp = ParsedPage(cited, cited.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                slug_cache[slug] = []
                return []
        hs = [normalize_quote(cp.text)]
        for item in cp.source_items:
            refs, _ = source_repo_references(item, repo_root=repo_root)
            for kind, canonical in refs:
                if kind == "raw":
                    hs.extend(_raw_text_haystacks(canonical, repo_root, raw_cache))
        slug_cache[slug] = hs
        return hs

    out: list[str] = []
    suppressed = 0
    for p in entity_pages:
        if parsed_pages is not None and p in parsed_pages:
            parsed = parsed_pages[p]
        else:
            try:
                parsed = ParsedPage(p, p.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
        rel = str(p.relative_to(WIKI_ROOT))
        for m in QUOTED_CITATION_RE.finditer(parsed.evidentiary_view):
            quote_raw, cite_blob = m.group(1), m.group(2)
            frags = quote_fragments(quote_raw)
            if not frags or "own framing" in m.group(0).lower() or "own interview framing" in m.group(0).lower():
                continue
            hs = [h for slug in LINK_RE.findall(cite_blob) for h in haystacks_for_slug(slug)]
            if not hs or any(all(f in h for f in frags) for h in hs):
                continue
            key = (rel, normalize_quote(quote_raw))
            if key in adjudicated_quotes:
                if used is not None:
                    used.add(key)
                suppressed += 1
            else:
                preview = quote_raw[:70] + ("..." if len(quote_raw) > 70 else "")
                out.append(f'{rel}: "{preview}" not found in cited source(s)')
    return sorted(out), suppressed


class Tier2Context:
    __slots__ = ("pages", "data", "inbound", "outbound", "adj", "adj_used", "parsed_pages", "meta_texts")

    def __init__(
        self,
        pages: list[Path],
        adjudicated: Adjudications,
        *,
        parsed_pages: dict[Path, ParsedPage] | None = None,
        meta_texts: dict[str, str] | None = None,
    ) -> None:
        self.pages = pages
        self.data: dict[Path, Tier2PageFacts] = {}
        self.inbound: dict[Path, int] = {p: 0 for p in pages}
        self.outbound: dict[Path, set[str]] = {}
        self.parsed_pages: dict[Path, ParsedPage] = dict(parsed_pages) if parsed_pages is not None else {}
        self.meta_texts = meta_texts

        for p in pages:
            parsed = self.parsed_pages.get(p)
            if parsed is None:
                try:
                    text = p.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    text = ""
                parsed = ParsedPage(p, text)
                self.parsed_pages[p] = parsed
            fm = parsed.fm or {}
            ab = parsed.evidentiary_view
            status_date = _latest_status_date(parsed)
            updated = parse_iso_date(fm["updated"]) if fm.get("updated") else None
            dates = [d for d in (updated, status_date) if d is not None]
            self.data[p] = {
                "fm": fm,
                "status_date": status_date,
                "freshness": max(dates) if dates else None,
                "tokens": tokens(ab),
                "words": len(re.findall(r"\w+", ab)),
                "body_links": bool(LINK_RE.search(ab)),
                "source_items": parsed.source_items,
            }
            self.outbound[p] = set(LINK_RE.findall(parsed.authored_link_view))

        stems = {p.stem: p for p in pages}
        for p in pages:
            for slug in self.outbound[p]:
                if slug in stems and stems[slug] is not p:
                    self.inbound[stems[slug]] += 1
        self.adj = adjudicated
        self.adj_used: Adjudications = {k: set() for k in adjudicated}


Tier2Signal = Callable[[Tier2Context], Tier2SignalResult]


def signal_quote_mismatch(ctx: Tier2Context) -> Tier2SignalResult:
    return quote_mismatches(ctx.pages, ctx.adj["quotes"], ctx.adj_used["quotes"], parsed_pages=ctx.parsed_pages)


def signal_orphans(ctx: Tier2Context) -> Tier2SignalResult:
    out, sup = [], 0
    for o in sorted(str(p.relative_to(WIKI_ROOT)) for p in ctx.pages if ctx.inbound[p] == 0):
        if o in ctx.adj["orphans"]:
            ctx.adj_used["orphans"].add(o)
            sup += 1
        else:
            out.append(o)
    return out, sup


def signal_near_duplicate(ctx: Tier2Context) -> Tier2SignalResult:
    entries = [
        (len(ctx.data[p]["tokens"]), ctx.data[p]["tokens"], str(p.relative_to(WIKI_ROOT)))
        for p in ctx.pages if p.parent.name != "sources" and ctx.data[p]["tokens"]
    ]
    dups, sup = [], 0
    for (la, ta, ra), (lb, tb, rb) in combinations(entries, 2):
        if min(la, lb) < 0.35 * max(la, lb):
            continue
        inter = len(ta & tb)
        j = inter / (la + lb - inter)
        if j >= 0.35:
            pair = frozenset((ra, rb))
            if pair in ctx.adj["duplicates"]:
                ctx.adj_used["duplicates"].add(pair)
                sup += 1
            else:
                dups.append((j, ra, rb))
    return sorted(dups, reverse=True)[:15], sup


def signal_uncited(ctx: Tier2Context) -> Tier2SignalResult:
    return sorted(
        str(p.relative_to(WIKI_ROOT))
        for p in ctx.pages
        if p.parent.name != "sources" and not ctx.data[p]["source_items"] and not ctx.data[p]["body_links"]
    ), 0


def signal_thin(ctx: Tier2Context) -> Tier2SignalResult:
    return sorted(f"{p.relative_to(WIKI_ROOT)} ({ctx.data[p]['words']}w)" for p in ctx.pages if ctx.data[p]["words"] < 80), 0


def signal_confidence_upgrade(ctx: Tier2Context) -> Tier2SignalResult:
    out, sup = [], 0
    for p in ctx.pages:
        if p.parent.name != "sources" and ctx.data[p]["fm"].get("confidence") == "low" and ctx.inbound[p] >= 2:
            rel = str(p.relative_to(WIKI_ROOT))
            if rel in ctx.adj["confidence"]:
                ctx.adj_used["confidence"].add(rel)
                sup += 1
            else:
                out.append(f"{rel} ({ctx.inbound[p]} inbound)")
    return sorted(out), sup


def signal_missing_related(ctx: Tier2Context) -> Tier2SignalResult:
    cands = [
        (p.parent.name == "sources", p.stem, ctx.outbound[p] - {p.stem}, str(p.relative_to(WIKI_ROOT)))
        for p in ctx.pages if len(ctx.outbound[p] - {p.stem}) >= 3
    ]
    out, sup = [], 0
    for (sa, st_a, oa, ra), (sb, st_b, ob, rb) in combinations(cands, 2):
        if (sa and sb) or st_b in oa or st_a in ob or min(len(oa), len(ob)) * 2 < max(len(oa), len(ob)):
            continue
        shared = len(oa & ob)
        if shared < 3:
            continue
        score = shared / (len(oa) + len(ob) - shared)
        if score < 0.5:
            continue
        pair = frozenset((ra, rb))
        if ra in ctx.adj["hubs"] or rb in ctx.adj["hubs"] or pair in ctx.adj["pairs"]:
            for hub in (ra, rb):
                if hub in ctx.adj["hubs"]:
                    ctx.adj_used["hubs"].add(hub)
            if pair in ctx.adj["pairs"]:
                ctx.adj_used["pairs"].add(pair)
            sup += 1
        else:
            out.append((score, shared, ra, rb))
    return sorted(out, reverse=True), sup


def signal_log_rotation_due(ctx: Tier2Context) -> Tier2SignalResult:
    text, _ = read_meta("log", ctx.meta_texts)
    if text is None:
        return [], 0
    lines = len(markdown_lines(text))
    nbytes = len(text.encode("utf-8"))
    if lines > LOG_ROTATION_WARN_LINES:
        return [f"{WIKI_ROOT / 'log.md'} has {lines} lines; threshold is {LOG_ROTATION_WARN_LINES}"], 0
    if nbytes > LOG_ROTATION_WARN_BYTES:
        return [f"{WIKI_ROOT / 'log.md'} has {nbytes} bytes; threshold is {LOG_ROTATION_WARN_BYTES}"], 0
    return [], 0


def signal_sourcing_queue_count_drift(ctx: Tier2Context) -> Tier2SignalResult:
    active_catalog, _ = resolve_active_entity_catalog()
    markers, fails = parse_sourcing_queue_count_markers(
        meta_texts=ctx.meta_texts, folder_types=active_catalog.folder_types
    )
    if fails or not markers:
        return [], 0
    counts: dict[str, int] = {}
    for p in ctx.pages:
        counts[p.parent.name] = counts.get(p.parent.name, 0) + 1
    return [
        f"{WIKI_ROOT / 'sourcing-queue.md'}: folder {folder} declares {declared} but actual count is {counts.get(folder, 0)}"
        for folder, declared, _ in markers if declared != counts.get(folder, 0)
    ], 0


def signal_recompile_candidates(ctx: Tier2Context) -> Tier2SignalResult:
    by_stem: dict[str, list[Path]] = {}
    for p in ctx.pages:
        by_stem.setdefault(p.stem, []).append(p)
    out, sup = [], 0
    for p in sorted(ctx.pages):
        freshness = ctx.data[p]["freshness"]
        if p.parent.name == "sources" or freshness is None:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        hits = []
        for slug in sorted(ctx.outbound.get(p, set())):
            matches = by_stem.get(slug, [])
            if len(matches) != 1 or matches[0].parent.name != "sources":
                continue
            src = matches[0]
            su = parse_iso_date(ctx.data[src]["fm"].get("updated", ""))
            if su is None or su <= freshness:
                continue
            srel = str(src.relative_to(WIKI_ROOT))
            if (rel, srel) in ctx.adj["recompile"]:
                ctx.adj_used["recompile"].add((rel, srel))
                sup += 1
            else:
                hits.append(f"{srel} {su.isoformat()}")
        if hits:
            out.append(f"{rel} (page {freshness.isoformat()}): newer sources: {'; '.join(hits)}")
    return out, sup


def signal_glossary_volatile_status(ctx: Tier2Context) -> Tier2SignalResult:
    gtext = ctx.meta_texts.get("glossary") if ctx.meta_texts is not None else None
    hits = dict.fromkeys((t, m.group(0).lower()) for t, line in glossary_entry_lines(gtext) for m in VOLATILE_STATUS_RE.finditer(line))
    out, sup = [], 0
    for key in hits:
        if key in ctx.adj["glossary_volatile"]:
            ctx.adj_used["glossary_volatile"].add(key)
            sup += 1
        else:
            out.append(f"glossary.md '{key[0]}': \"{key[1]}\" (rewrite to a dated fact or delegate to the owner page)")
    return out, sup


def signal_unconsumed_sources(ctx: Tier2Context) -> Tier2SignalResult:
    consumed = set().union(*(ctx.outbound[p] for p in ctx.pages if p.parent.name != "sources")) if ctx.pages else set()
    out, sup = [], 0
    for p in sorted(ctx.pages):
        if p.parent.name != "sources" or p.stem in consumed:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        if rel in ctx.adj["unconsumed_sources"]:
            ctx.adj_used["unconsumed_sources"].add(rel)
            sup += 1
        elif rel in ctx.adj["orphans"]:
            ctx.adj_used["orphans"].add(rel)
            sup += 1
        else:
            out.append(f"{rel}: no authored link from any non-source entity page")
    return out, sup


def signal_synthesis_due(ctx: Tier2Context) -> Tier2SignalResult:
    text, _ = read_meta("log", ctx.meta_texts)
    if text is None:
        return [], 0
    ingests = 0
    for raw in markdown_lines(authored_body_view(text)):
        etype = parse_log_entry_type(raw) or ""
        if etype.startswith("synthesis"):
            ingests = 0
        elif etype == "ingest":
            ingests += 1
    if ingests < SYNTHESIS_BURST_THRESHOLD:
        return [], 0
    return [f"{ingests} ingest entries since the last synthesis pass (threshold {SYNTHESIS_BURST_THRESHOLD}); consider a synthesize run"], 0


def signal_review_due(ctx: Tier2Context) -> Tier2SignalResult:
    today = date.today()
    due = sorted(
        ((today - rb).days, str(p.relative_to(WIKI_ROOT)), rb.isoformat())
        for p in ctx.pages
        if (rb := parse_review_by(ctx.data[p]["fm"])[0]) is not None and rb <= today
    )
    return [f"{rel} (review_by {val}, {ov} day(s) overdue)" for ov, rel, val in reversed(due)], 0


def signal_adjudication_dead(ctx: Tier2Context) -> Tier2SignalResult:
    names = {
        "orphans": "accepted_orphans", "pairs": "skipped_crossref_pairs",
        "confidence": "reviewed_confidence_low", "duplicates": "reviewed_near_duplicates",
        "quotes": "reviewed_quotes", "recompile": "reviewed_recompile_candidates",
        "recompile_inactive": "reviewed_recompile_candidates (missing or outdated authored digests)",
        "glossary_volatile": "reviewed_glossary_volatile", "unconsumed_sources": "reviewed_unconsumed_sources",
    }
    out: list[str] = []
    for key, cat in names.items():
        for e in sorted(ctx.adj[key] - ctx.adj_used[key], key=repr):
            if isinstance(e, frozenset):
                out.append(f"{cat}: {' ~ '.join(sorted(e))}")
            elif isinstance(e, tuple):
                out.append(f"{cat}: {' -> '.join(str(x) for x in e)}")
            else:
                out.append(f"{cat}: {e}")
    return sorted(out), 0


TIER2_SIGNALS: tuple[tuple[str, str, Tier2Signal], ...] = (
    ("quote_mismatch", "quote mismatches (quoted text not verbatim in cited source)", signal_quote_mismatch),
    ("orphans", "orphans (no inbound links)", signal_orphans),
    ("near_duplicate", "near-duplicate pairs (prefer updating over creating)", signal_near_duplicate),
    ("uncited", "uncited (no sources, no body links)", signal_uncited),
    ("thin", "thin pages (<80 words)", signal_thin),
    ("confidence_upgrade", "confidence:low with >=2 inbound (upgrade?)", signal_confidence_upgrade),
    ("missing_related", "missing cross-refs (link profiles >=50% overlapping, not linked)", signal_missing_related),
    ("unconsumed_sources", "source pages not consumed by any non-source entity page (wire an authored link or adjudicate)", signal_unconsumed_sources),
    ("log_rotation_due", "log rotation due", signal_log_rotation_due),
    ("sourcing_queue_count_drift", "sourcing queue entity count drift", signal_sourcing_queue_count_drift),
    ("recompile_candidates", "compiled pages with newer source inputs (review for no-change, small update, or recompile)", signal_recompile_candidates),
    ("glossary_volatile_status", "glossary entries restating volatile status (rewrite to a dated fact or delegate to the owner page)", signal_glossary_volatile_status),
    ("review_due", "outcome reviews due (review_by has passed; run the review workflow)", signal_review_due),
    ("synthesis_due", "ingest burst with no synthesis pass following (consider a synthesize run)", signal_synthesis_due),
    ("adjudication_dead", "adjudication entries suppressing nothing this run (prune or keep deliberately)", signal_adjudication_dead),
)


def run_tier2_lint(
    entity_pages: Sequence[Path],
    adjudicated: Adjudications,
    *,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> Tier2Report:
    ctx = Tier2Context(list(entity_pages), adjudicated, parsed_pages=parsed_pages, meta_texts=meta_texts)
    out: Tier2Report = {}
    suppressed = 0
    for key, _label, sig in TIER2_SIGNALS:
        if sig is signal_adjudication_dead:
            continue
        items, delta = sig(ctx)
        out[key] = items
        suppressed += delta
    dead_items, dead_delta = signal_adjudication_dead(ctx)
    out["adjudication_dead"] = dead_items
    out["_suppressed"] = suppressed + dead_delta
    return out
