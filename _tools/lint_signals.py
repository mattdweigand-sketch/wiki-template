#!/usr/bin/env python3
"""Ranked, non-blocking review signals for wiki lint Tier 2."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import TypedDict

from _wiki_parse import LINK_RE, ParsedPage, authored_body_view, markdown_lines, parse_log_entry_type
from lint import (
    LOG_ROTATION_WARN_BYTES,
    LOG_ROTATION_WARN_LINES,
    STATUS_RE,
    VOLATILE_STATUS_RE,
    WIKI_ROOT,
    Adjudications,
    glossary_entry_lines,
    normalize_quote,
    read_meta,
    source_repo_references,
)
from review_due import parse_iso_date, parse_review_by

SYNTHESIS_BURST_THRESHOLD = 8
QUOTED_CITATION_RE = re.compile(
    r'["“]((?:(?!\n[ \t]*\n)[^"“”]){20,}?)["”]\s*\((?:own[^)]*?, )?source[sd]?:?\s*([^)]*\[\[[^)]*)\)',
    re.IGNORECASE,
)
STOPWORDS = frozenset({
    "the", "and", "that", "this", "with", "from", "into", "your", "you", "are", "for", "not", "but",
    "what", "when", "where", "which", "they", "them", "then", "than", "have", "has", "had", "was",
    "were", "will", "would", "can", "could", "should", "its", "it's", "their", "these", "those",
    "there", "here", "page", "pages", "wiki", "type", "tags",
})
_TOKEN_STRIP_RE = re.compile(r"[`*#|>_\-\[\]()]")
_TOKEN_WORD_RE = re.compile(r"[a-z][a-z0-9']+")


class PageFacts(TypedDict):
    fm: dict[str, str]
    freshness: date | None
    tokens: set[str]
    words: int
    body_links: bool
    source_items: list[str]


Tier2Item = str | tuple[float, str, str] | tuple[float, int, str, str]
SignalResult = tuple[list[Tier2Item], int]


def _tokens(text: str) -> set[str]:
    cleaned = _TOKEN_STRIP_RE.sub(" ", LINK_RE.sub(" ", text)).lower()
    return {w for w in _TOKEN_WORD_RE.findall(cleaned) if len(w) >= 4 and w not in STOPWORDS}


def _quote_fragments(quote: str) -> list[str]:
    return [f for p in re.split(r"\.\.\.|…|\[[^\]]*\]", quote) if len((f := normalize_quote(p)).split()) >= 6]


def _raw_haystacks(canonical: str, repo_root: Path, cache: dict[str, list[str]]) -> list[str]:
    if canonical in cache:
        return cache[canonical]
    rp = repo_root.joinpath(*canonical.split("/"))
    targets = [rp] if rp.is_file() else (sorted(p for p in rp.rglob("*") if p.is_file() and not p.is_symlink()) if rp.is_dir() else [])
    found: list[str] = []
    for t in targets:
        try:
            found.append(normalize_quote(t.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    cache[canonical] = found
    return found


class Tier2Context:
    def __init__(
        self,
        pages: list[Path],
        adjudicated: Adjudications,
        *,
        parsed_pages: dict[Path, ParsedPage] | None = None,
        meta_texts: dict[str, str] | None = None,
    ) -> None:
        self.pages = pages
        self.data: dict[Path, PageFacts] = {}
        self.inbound: dict[Path, int] = {p: 0 for p in pages}
        self.outbound: dict[Path, set[str]] = {}
        self.parsed_pages = dict(parsed_pages) if parsed_pages else {}
        self.meta_texts = meta_texts
        self.adj = adjudicated
        self.adj_used: Adjudications = {k: set() for k in adjudicated}

        for p in pages:
            parsed = self.parsed_pages.get(p) or ParsedPage(p, p.read_text("utf-8"))
            self.parsed_pages[p] = parsed
            fm = parsed.fm or {}
            ab = parsed.evidentiary_view
            status_dates = [d for v in STATUS_RE.findall(parsed.authored_link_view) if (d := parse_iso_date(v))]
            updated = parse_iso_date(fm["updated"]) if fm.get("updated") else None
            dates = [d for d in (updated, max(status_dates) if status_dates else None) if d is not None]
            self.data[p] = {
                "fm": fm,
                "freshness": max(dates) if dates else None,
                "tokens": _tokens(ab),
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


def _sig_quote_mismatch(ctx: Tier2Context) -> SignalResult:
    by_stem = {p.stem: p for p in ctx.pages}
    root = Path.cwd().resolve()
    slug_cache: dict[str, list[str]] = {}
    raw_cache: dict[str, list[str]] = {}

    def haystacks(slug: str) -> list[str]:
        if slug in slug_cache:
            return slug_cache[slug]
        cited = by_stem.get(slug)
        if cited is None:
            return []
        cp = ctx.parsed_pages[cited]
        hs = [normalize_quote(cp.text)]
        for item in cp.source_items:
            refs, _ = source_repo_references(item, repo_root=root)
            for kind, canon in refs:
                if kind == "raw":
                    hs.extend(_raw_haystacks(canon, root, raw_cache))
        slug_cache[slug] = hs
        return hs

    out: list[Tier2Item] = []
    sup = 0
    for p in ctx.pages:
        rel = str(p.relative_to(WIKI_ROOT))
        for m in QUOTED_CITATION_RE.finditer(ctx.parsed_pages[p].evidentiary_view):
            qraw, cblob = m.group(1), m.group(2)
            frags = _quote_fragments(qraw)
            if not frags or "own framing" in m.group(0).lower() or "own interview framing" in m.group(0).lower():
                continue
            hs = [h for slug in LINK_RE.findall(cblob) for h in haystacks(slug)]
            if not hs or any(all(f in h for f in frags) for h in hs):
                continue
            key = (rel, normalize_quote(qraw))
            if key in ctx.adj["quotes"]:
                ctx.adj_used["quotes"].add(key)
                sup += 1
            else:
                preview = qraw[:70] + ("..." if len(qraw) > 70 else "")
                out.append(f'{rel}: "{preview}" not found in cited source(s)')
    return sorted(out), sup


def _sig_orphans(ctx: Tier2Context) -> SignalResult:
    out: list[Tier2Item] = []
    sup = 0
    for o in sorted(str(p.relative_to(WIKI_ROOT)) for p in ctx.pages if ctx.inbound[p] == 0):
        if o in ctx.adj["orphans"]:
            ctx.adj_used["orphans"].add(o)
            sup += 1
        else:
            out.append(o)
    return out, sup


def _sig_near_duplicate(ctx: Tier2Context) -> SignalResult:
    entries = [
        (len(ctx.data[p]["tokens"]), ctx.data[p]["tokens"], str(p.relative_to(WIKI_ROOT)))
        for p in ctx.pages
        if p.parent.name != "sources" and ctx.data[p]["tokens"]
    ]
    dups: list[tuple[float, str, str]] = []
    sup = 0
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
    return list(sorted(dups, reverse=True)[:15]), sup


def _sig_uncited(ctx: Tier2Context) -> SignalResult:
    items: list[Tier2Item] = sorted(
        str(p.relative_to(WIKI_ROOT))
        for p in ctx.pages
        if p.parent.name != "sources" and not ctx.data[p]["source_items"] and not ctx.data[p]["body_links"]
    )
    return items, 0


def _sig_thin(ctx: Tier2Context) -> SignalResult:
    items: list[Tier2Item] = sorted(
        f"{p.relative_to(WIKI_ROOT)} ({ctx.data[p]['words']}w)"
        for p in ctx.pages
        if ctx.data[p]["words"] < 80
    )
    return items, 0


def _sig_confidence_upgrade(ctx: Tier2Context) -> SignalResult:
    out: list[Tier2Item] = []
    sup = 0
    for p in ctx.pages:
        if p.parent.name != "sources" and ctx.data[p]["fm"].get("confidence") == "low" and ctx.inbound[p] >= 2:
            rel = str(p.relative_to(WIKI_ROOT))
            if rel in ctx.adj["confidence"]:
                ctx.adj_used["confidence"].add(rel)
                sup += 1
            else:
                out.append(f"{rel} ({ctx.inbound[p]} inbound)")
    return sorted(out), sup


def _sig_missing_related(ctx: Tier2Context) -> SignalResult:
    cands = [
        (p.parent.name == "sources", p.stem, ctx.outbound[p] - {p.stem}, str(p.relative_to(WIKI_ROOT)))
        for p in ctx.pages
        if len(ctx.outbound[p] - {p.stem}) >= 3
    ]
    out: list[tuple[float, int, str, str]] = []
    sup = 0
    for (sa, st_a, oa, ra), (sb, st_b, ob, rb) in combinations(cands, 2):
        if (sa and sb) or st_b in oa or st_a in ob or min(len(oa), len(ob)) * 2 < max(len(oa), len(ob)):
            continue
        shared = len(oa & ob)
        if shared < 3 or (score := shared / (len(oa) + len(ob) - shared)) < 0.5:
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
    return list(sorted(out, reverse=True)), sup


def _sig_unconsumed_sources(ctx: Tier2Context) -> SignalResult:
    consumed: set[str] = set().union(*(ctx.outbound[p] for p in ctx.pages if p.parent.name != "sources")) if ctx.pages else set()
    out: list[Tier2Item] = []
    sup = 0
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


def _sig_log_rotation_due(ctx: Tier2Context) -> SignalResult:
    text, _ = read_meta("log", ctx.meta_texts)
    if text is None:
        return [], 0
    lines = len(markdown_lines(text))
    nbytes = len(text.encode("utf-8"))
    if lines > LOG_ROTATION_WARN_LINES:
        return [f"wiki/log.md has {lines} lines (threshold {LOG_ROTATION_WARN_LINES})"], 0
    if nbytes > LOG_ROTATION_WARN_BYTES:
        return [f"wiki/log.md has {nbytes} bytes (threshold {LOG_ROTATION_WARN_BYTES})"], 0
    return [], 0


def _sig_recompile_candidates(ctx: Tier2Context) -> SignalResult:
    by_stem: dict[str, list[Path]] = {}
    for p in ctx.pages:
        by_stem.setdefault(p.stem, []).append(p)
    out: list[Tier2Item] = []
    sup = 0
    for p in sorted(ctx.pages):
        freshness = ctx.data[p]["freshness"]
        if p.parent.name == "sources" or freshness is None:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        hits: list[str] = []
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


def _sig_glossary_volatile(ctx: Tier2Context) -> SignalResult:
    gtext = ctx.meta_texts.get("glossary") if ctx.meta_texts is not None else None
    hits = dict.fromkeys((t, m.group(0).lower()) for t, line in glossary_entry_lines(gtext) for m in VOLATILE_STATUS_RE.finditer(line))
    out: list[Tier2Item] = []
    sup = 0
    for key in hits:
        if key in ctx.adj["glossary_volatile"]:
            ctx.adj_used["glossary_volatile"].add(key)
            sup += 1
        else:
            out.append(f"glossary.md '{key[0]}': \"{key[1]}\"")
    return out, sup


def _sig_review_due(ctx: Tier2Context) -> SignalResult:
    today = date.today()
    due = sorted(
        ((today - rb).days, str(p.relative_to(WIKI_ROOT)), rb.isoformat())
        for p in ctx.pages
        if (rb := parse_review_by(ctx.data[p]["fm"])[0]) is not None and rb <= today
    )
    items: list[Tier2Item] = [f"{rel} (review_by {val}, {ov} day(s) overdue)" for ov, rel, val in reversed(due)]
    return items, 0


def _sig_synthesis_due(ctx: Tier2Context) -> SignalResult:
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
    return [f"{ingests} ingests since last synthesis (threshold {SYNTHESIS_BURST_THRESHOLD})"], 0


def _sig_adjudication_dead(ctx: Tier2Context) -> SignalResult:
    names = {
        "orphans": "accepted_orphans", "pairs": "skipped_crossref_pairs",
        "confidence": "reviewed_confidence_low", "duplicates": "reviewed_near_duplicates",
        "quotes": "reviewed_quotes", "recompile": "reviewed_recompile_candidates",
        "recompile_inactive": "reviewed_recompile_candidates (outdated digests)",
        "glossary_volatile": "reviewed_glossary_volatile", "unconsumed_sources": "reviewed_unconsumed_sources",
    }
    out: list[Tier2Item] = []
    for key, cat in names.items():
        for e in sorted(ctx.adj[key] - ctx.adj_used[key], key=repr):
            if isinstance(e, frozenset):
                out.append(f"{cat}: {' ~ '.join(sorted(e))}")
            elif isinstance(e, tuple):
                out.append(f"{cat}: {' -> '.join(str(x) for x in e)}")
            else:
                out.append(f"{cat}: {e}")
    return sorted(out), 0


TIER2_SIGNALS: tuple[tuple[str, str, Callable[[Tier2Context], SignalResult]], ...] = (
    ("quote_mismatch", "quote mismatches (quoted text not verbatim in cited source)", _sig_quote_mismatch),
    ("orphans", "orphans (no inbound links)", _sig_orphans),
    ("near_duplicate", "near-duplicate pairs (prefer updating over creating)", _sig_near_duplicate),
    ("uncited", "uncited (no sources, no body links)", _sig_uncited),
    ("thin", "thin pages (<80 words)", _sig_thin),
    ("confidence_upgrade", "confidence:low with >=2 inbound (upgrade?)", _sig_confidence_upgrade),
    ("missing_related", "missing cross-refs (link profiles >=50% overlapping, not linked)", _sig_missing_related),
    ("unconsumed_sources", "source pages not consumed by any non-source entity page", _sig_unconsumed_sources),
    ("log_rotation_due", "log rotation due", _sig_log_rotation_due),
    ("recompile_candidates", "compiled pages with newer source inputs", _sig_recompile_candidates),
    ("glossary_volatile_status", "glossary entries restating volatile status", _sig_glossary_volatile),
    ("review_due", "outcome reviews due (review_by passed)", _sig_review_due),
    ("synthesis_due", "ingest burst with no synthesis pass following", _sig_synthesis_due),
    ("adjudication_dead", "adjudication entries suppressing nothing this run", _sig_adjudication_dead),
)


def run_tier2_lint(
    entity_pages: Sequence[Path],
    adjudicated: Adjudications,
    *,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> tuple[dict[str, list[Tier2Item]], int]:
    ctx = Tier2Context(list(entity_pages), adjudicated, parsed_pages=parsed_pages, meta_texts=meta_texts)
    out: dict[str, list[Tier2Item]] = {}
    suppressed = 0
    for key, _label, sig in TIER2_SIGNALS:
        if sig is _sig_adjudication_dead:
            continue
        items, delta = sig(ctx)
        out[key] = items
        suppressed += delta
    dead, dead_delta = _sig_adjudication_dead(ctx)
    out["adjudication_dead"] = dead
    return out, suppressed + dead_delta
