#!/usr/bin/env python3
"""Ranked, non-blocking review signals for wiki lint Tier 2."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from datetime import date
from pathlib import Path
from typing import Any, TypedDict

from _fs import LOG_ROTATION_WARN_BYTES, LOG_ROTATION_WARN_LINES, parse_iso_date, parse_review_by
from _wiki_parse import (
    STATUS_RE,
    VOLATILE_STATUS_RE,
    ParsedPage,
    authored_body_view,
    extract_link_slugs,
    glossary_entry_lines,
    has_internal_link,
    markdown_lines,
    normalize_quote,
    parse_log_entry_type,
    read_meta,
    resolve_source_repo_references,
)

SYNTHESIS_BURST_THRESHOLD = 8
BLOATED_ENTITY_BYTES = 18_000
_STALE_OWNER_FRESHNESS = frozenset({"current-state", "deprecated"})
_QUOTED_LEAD_RE = re.compile(r'["“]((?:(?!\n[ \t]*\n)[^"“”]){20,}?)["”]\s*\(')
_SOURCE_TAG_RE = re.compile(r"\bsource[sd]?\s*:", re.IGNORECASE)
_OWN_FRAMING_RE = re.compile(r"\bown\b[^()]*\bframing\b", re.IGNORECASE)
_MD_LINK_PROSE_RE = re.compile(r"(?<!\!)\[([^\]]+)\]\([^)]+\)")
_TIMESTAMP_RE = re.compile(r"\[\d{1,2}:\d{2}(?::\d{2})?\]")


def _iter_quoted_citations(text: str) -> Iterator[tuple[str, list[str]]]:
    """Yield (quoted_text, cited_slugs) for quoted claims followed by a source citation parenthetical."""
    n = len(text)
    for m in _QUOTED_LEAD_RE.finditer(text):
        start = m.end() - 1
        depth = 0
        end = start
        limit = min(n, start + 600)
        while end < limit:
            ch = text[end]
            if ch == "\n" and end + 1 < limit and text[end + 1] == "\n":
                break
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end += 1
                    break
            end += 1
        if depth != 0:
            continue
        cblob = text[start:end]
        if not _SOURCE_TAG_RE.search(cblob) or _OWN_FRAMING_RE.search(cblob):
            continue
        if slugs := extract_link_slugs(cblob):
            yield m.group(1), slugs

Adjudications = dict[str, set[Any]]
SignalResult = tuple[Sequence[str], int]


class PageFacts(TypedDict):
    fm: dict[str, str]
    freshness: date | None
    body_links: bool
    source_items: list[str]


class Tier2Context:
    def __init__(
        self,
        repo_root: Path,
        pages: list[Path],
        adjudicated: Adjudications,
        *,
        parsed_pages: dict[Path, ParsedPage] | None = None,
        meta_texts: dict[str, str] | None = None,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.wiki_root = self.repo_root / "wiki"

        def _norm(p: Path) -> Path:
            q = p if p.is_absolute() else (self.repo_root / p)
            return q.parent.resolve() / q.name

        self.pages = [_norm(p) for p in pages]
        self.data: dict[Path, PageFacts] = {}
        self.inbound: dict[Path, int] = {p: 0 for p in self.pages}
        self.outbound: dict[Path, set[str]] = {}
        self.parsed_pages: dict[Path, ParsedPage] = {_norm(k): v for k, v in (parsed_pages or {}).items()}
        self.meta_texts = meta_texts
        self.adj = adjudicated
        self.adj_used: Adjudications = {k: set() for k in adjudicated}
        self.quote_skipped = 0

        for p in self.pages:
            parsed = self.parsed_pages.get(p) or ParsedPage(p, p.read_text("utf-8"))
            self.parsed_pages[p] = parsed
            fm, ab = parsed.fm or {}, parsed.evidentiary_view
            status_dates = [d for v in STATUS_RE.findall(parsed.authored_link_view) if (d := parse_iso_date(v))]
            updated = parse_iso_date(fm["updated"]) if fm.get("updated") else None
            dates = [d for d in (updated, max(status_dates) if status_dates else None) if d is not None]
            self.data[p] = {
                "fm": fm,
                "freshness": max(dates) if dates else None,
                "body_links": has_internal_link(ab),
                "source_items": parsed.source_items,
            }
            self.outbound[p] = set(extract_link_slugs(parsed.authored_link_view))

        stems = {p.stem: p for p in self.pages}
        for p in self.pages:
            for slug in self.outbound[p]:
                if slug in stems and stems[slug] is not p:
                    self.inbound[stems[slug]] += 1

    def rel(self, page: Path) -> str:
        return page.relative_to(self.wiki_root).as_posix()

    def suppress(self, category: str, key: Any) -> bool:
        if key in self.adj.get(category, ()):
            self.adj_used.setdefault(category, set()).add(key)
            return True
        return False


def _sig_quote_mismatch(ctx: Tier2Context) -> SignalResult:
    by_stem = {p.stem: p for p in ctx.pages}
    slug_cache: dict[str, list[str]] = {}
    raw_cache: dict[str, list[str]] = {}

    def raw_hs(canon: str) -> list[str]:
        if canon not in raw_cache:
            rp = ctx.repo_root.joinpath(*canon.split("/"))
            targets = (
                [rp]
                if rp.is_file()
                else (sorted(p for p in rp.rglob("*") if p.is_file() and not p.is_symlink()) if rp.is_dir() else [])
            )
            found: list[str] = []
            for t in targets:
                try:
                    found.append(normalize_quote(_TIMESTAMP_RE.sub(" ", t.read_text(encoding="utf-8"))))
                except (OSError, UnicodeDecodeError):
                    pass
            raw_cache[canon] = found
        return raw_cache[canon]

    def haystacks(slug: str) -> list[str]:
        if slug not in slug_cache:
            cited = by_stem.get(slug)
            if cited is None:
                return []
            cp = ctx.parsed_pages[cited]
            hs: list[str] = []
            for item in cp.source_items:
                for kind, canon in resolve_source_repo_references(item, repo_root=ctx.repo_root)[0]:
                    if kind == "raw":
                        hs.extend(raw_hs(canon))
            slug_cache[slug] = hs
        return slug_cache[slug]

    out: list[str] = []
    sup = 0
    for p in ctx.pages:
        rel = ctx.rel(p)
        for qraw, cited_slugs in _iter_quoted_citations(ctx.parsed_pages[p].evidentiary_view):
            frags = [f for part in re.split(r"\.\.\.|…|\[[^\]]*\]", qraw) if len((f := normalize_quote(part)).split()) >= 6]
            if not frags:
                continue
            hs = [h for slug in cited_slugs for h in haystacks(slug)]
            if not hs:
                ctx.quote_skipped += 1
                continue
            if any(all(f in h for f in frags) for h in hs):
                continue
            if ctx.suppress("quotes", (rel, normalize_quote(qraw))):
                sup += 1
            else:
                out.append(f'{rel}: "{qraw[:70]}{"..." if len(qraw) > 70 else ""}" not found in cited source(s)')
    return sorted(out), sup


def _sig_orphans(ctx: Tier2Context) -> SignalResult:
    out: list[str] = []
    sup = 0
    for o in sorted(ctx.rel(p) for p in ctx.pages if ctx.inbound[p] == 0):
        if ctx.suppress("orphans", o):
            sup += 1
        else:
            out.append(o)
    return out, sup


def _sig_uncited(ctx: Tier2Context) -> SignalResult:
    return sorted(ctx.rel(p) for p in ctx.pages if p.parent.name != "sources" and not ctx.data[p]["source_items"] and not ctx.data[p]["body_links"]), 0


def _sig_unconsumed_sources(ctx: Tier2Context) -> SignalResult:
    consumed: set[str] = {s for p in ctx.pages if p.parent.name != "sources" for s in ctx.outbound[p]}
    out: list[str] = []
    sup = 0
    for p in sorted(ctx.pages):
        if p.parent.name == "sources" and p.stem not in consumed:
            rel = ctx.rel(p)
            if ctx.suppress("unconsumed_sources", rel) or ctx.suppress("orphans", rel):
                sup += 1
            else:
                out.append(f"{rel}: no authored link from any non-source entity page")
    return out, sup


def _sig_log_rotation_due(ctx: Tier2Context) -> SignalResult:
    if (text := read_meta(ctx.wiki_root, "log", ctx.meta_texts)[0]) is None:
        return [], 0
    if (lines := len(markdown_lines(text))) > LOG_ROTATION_WARN_LINES:
        return [f"wiki/_maintenance/log.md has {lines} lines (threshold {LOG_ROTATION_WARN_LINES})"], 0
    if (nbytes := len(text.encode("utf-8"))) > LOG_ROTATION_WARN_BYTES:
        return [f"wiki/_maintenance/log.md has {nbytes} bytes (threshold {LOG_ROTATION_WARN_BYTES})"], 0
    return [], 0


def _sig_recompile_candidates(ctx: Tier2Context) -> SignalResult:
    by_stem: dict[str, list[Path]] = {}
    for p in ctx.pages:
        by_stem.setdefault(p.stem, []).append(p)
    out: list[str] = []
    sup = 0
    for p in sorted(ctx.pages):
        if p.parent.name == "sources" or (freshness := ctx.data[p]["freshness"]) is None:
            continue
        rel = ctx.rel(p)
        hits: list[str] = []
        for slug in sorted(ctx.outbound.get(p, set())):
            matches = by_stem.get(slug, [])
            if len(matches) != 1 or matches[0].parent.name != "sources":
                continue
            src = matches[0]
            if (su := parse_iso_date(ctx.data[src]["fm"].get("updated", ""))) is None or su <= freshness:
                continue
            srel = ctx.rel(src)
            if ctx.suppress("recompile", (rel, srel)):
                sup += 1
            else:
                hits.append(f"{srel} {su.isoformat()}")
        if hits:
            out.append(f"{rel} (page {freshness.isoformat()}): newer sources: {'; '.join(hits)}")
    return out, sup


def _sig_stale_owner_links(ctx: Tier2Context) -> SignalResult:
    by_stem: dict[str, list[Path]] = {}
    for p in ctx.pages:
        by_stem.setdefault(p.stem, []).append(p)
    owners: dict[str, tuple[Path, str, date]] = {}
    for slug, matches in by_stem.items():
        if len(matches) != 1 or matches[0].parent.name == "sources":
            continue
        owner = matches[0]
        ofm = ctx.data[owner]["fm"]
        ofresh = ofm.get("authority_freshness", "").strip().casefold()
        if ofresh not in _STALE_OWNER_FRESHNESS:
            continue
        if (ou := parse_iso_date(ofm.get("updated", ""))) is None:
            continue
        owners[slug] = (owner, ofresh, ou)

    ranked: list[tuple[date, str, str]] = []
    sup = 0
    for p in sorted(ctx.pages):
        if p.parent.name == "sources":
            continue
        if ctx.data[p]["fm"].get("authority_freshness", "").strip().casefold() == "deprecated":
            continue
        if (freshness := ctx.data[p]["freshness"]) is None:
            continue
        rel = ctx.rel(p)
        hits: list[tuple[date, str, str]] = []
        for slug in sorted(ctx.outbound.get(p, set())):
            if (target := owners.get(slug)) is None or target[0] is p:
                continue
            owner, ofresh, ou = target
            if ou <= freshness:
                continue
            orel = ctx.rel(owner)
            if ctx.suppress("stale_owner_links", (rel, orel)):
                sup += 1
            else:
                hits.append((ou, orel, f"{orel} ({ofresh}, {ou.isoformat()})"))
        if hits:
            hits.sort(key=lambda item: (-item[0].toordinal(), item[1]))
            newest = hits[0][0]
            ranked.append((newest, rel, f"{rel} (page {freshness.isoformat()}): newer owners: {'; '.join(h[2] for h in hits)}"))

    for meta_name in ("overview", "glossary"):
        if (text := read_meta(ctx.wiki_root, meta_name, ctx.meta_texts)[0]) is None:
            continue
        mparsed = ParsedPage(ctx.wiki_root / f"{meta_name}.md", text)
        mfm = mparsed.fm or {}
        if (mfresh := parse_iso_date(mfm.get("updated", ""))) is None:
            continue
        mrel = f"{meta_name}.md"
        hits = []
        for slug in sorted(set(extract_link_slugs(mparsed.authored_link_view))):
            if (target := owners.get(slug)) is None:
                continue
            owner, ofresh, ou = target
            if ou <= mfresh:
                continue
            orel = ctx.rel(owner)
            if ctx.suppress("stale_owner_links", (mrel, orel)):
                sup += 1
            else:
                hits.append((ou, orel, f"{orel} ({ofresh}, {ou.isoformat()})"))
        if hits:
            hits.sort(key=lambda item: (-item[0].toordinal(), item[1]))
            newest = hits[0][0]
            ranked.append((newest, mrel, f"{mrel} (page {mfresh.isoformat()}): newer owners: {'; '.join(h[2] for h in hits)}"))
    ranked.sort(key=lambda item: (-item[0].toordinal(), item[1]))
    return [line for _, _, line in ranked], sup


def _sig_glossary_volatile(ctx: Tier2Context) -> SignalResult:
    gtext = read_meta(ctx.wiki_root, "glossary", ctx.meta_texts)[0]
    out: list[str] = []
    sup = 0
    for key in dict.fromkeys((t, m.group(0).lower()) for t, line in glossary_entry_lines(gtext) for m in VOLATILE_STATUS_RE.finditer(line)):
        if ctx.suppress("glossary_volatile", key):
            sup += 1
        else:
            out.append(f"glossary.md '{key[0]}': \"{key[1]}\"")
    return out, sup


def _sig_review_due(ctx: Tier2Context) -> SignalResult:
    today = date.today()
    due = sorted(
        ((today - rb).days, ctx.rel(p), rb.isoformat())
        for p in ctx.pages
        if (rb := parse_review_by(ctx.data[p]["fm"])[0]) is not None and rb <= today
    )
    return [f"{rel} (review_by {val}, {ov} day(s) overdue)" for ov, rel, val in reversed(due)], 0


def _sig_synthesis_due(ctx: Tier2Context) -> SignalResult:
    if (text := read_meta(ctx.wiki_root, "log", ctx.meta_texts)[0]) is None:
        return [], 0
    ingests = 0
    for raw in markdown_lines(authored_body_view(text)):
        etype = parse_log_entry_type(raw) or ""
        ingests = 0 if etype.startswith("synthesis") else (ingests + 1 if etype == "ingest" else ingests)
    return ([f"{ingests} ingests since last synthesis (threshold {SYNTHESIS_BURST_THRESHOLD})"], 0) if ingests >= SYNTHESIS_BURST_THRESHOLD else ([], 0)


def _sig_bloated_entities(ctx: Tier2Context) -> SignalResult:
    out: list[str] = []
    sup = 0
    for p in sorted(ctx.pages):
        if p.parent.name == "sources":
            continue
        if ctx.data[p]["fm"].get("authority_freshness", "").strip() == "deprecated":
            continue
        prose = _MD_LINK_PROSE_RE.sub(r"\1", ctx.parsed_pages[p].evidentiary_view)
        size = len(prose.encode("utf-8"))
        if size > BLOATED_ENTITY_BYTES:
            rel = ctx.rel(p)
            if ctx.suppress("bloated_entities", rel):
                sup += 1
            else:
                out.append(f"{rel} ({size} B authored body; distill instead of appending)")
    return out, sup


def _sig_adjudication_dead(ctx: Tier2Context) -> SignalResult:
    names = {
        "orphans": "accepted_orphans",
        "quotes": "reviewed_quotes",
        "recompile": "reviewed_recompile_candidates",
        "recompile_inactive": "reviewed_recompile_candidates (outdated digests)",
        "stale_owner_links": "reviewed_stale_owner_links",
        "stale_owner_links_inactive": "reviewed_stale_owner_links (outdated digests)",
        "glossary_volatile": "reviewed_glossary_volatile",
        "unconsumed_sources": "reviewed_unconsumed_sources",
        "bloated_entities": "reviewed_bloated_entities",
    }
    out: list[str] = []
    for key, cat in names.items():
        for e in sorted(ctx.adj.get(key, set()) - ctx.adj_used.get(key, set()), key=repr):
            fmt = " -> ".join(str(x) for x in e) if isinstance(e, tuple) else str(e)
            out.append(f"{cat}: {fmt}")
    return sorted(out), 0


TIER2_SIGNALS: tuple[tuple[str, str, Callable[[Tier2Context], SignalResult]], ...] = (
    ("quote_mismatch", "quote mismatches (quoted text not verbatim in cited source)", _sig_quote_mismatch),
    ("orphans", "orphans (no inbound links)", _sig_orphans),
    ("uncited", "uncited (no sources, no body links)", _sig_uncited),
    ("unconsumed_sources", "source pages not consumed by any non-source entity page", _sig_unconsumed_sources),
    ("log_rotation_due", "log rotation due", _sig_log_rotation_due),
    ("recompile_candidates", "compiled pages with newer source inputs", _sig_recompile_candidates),
    ("stale_owner_links", "live pages linking to newer current-state or deprecated owners", _sig_stale_owner_links),
    ("glossary_volatile_status", "glossary entries restating volatile status", _sig_glossary_volatile),
    ("review_due", "outcome reviews due (review_by passed)", _sig_review_due),
    ("synthesis_due", "ingest burst with no synthesis pass following", _sig_synthesis_due),
    ("bloated_entities", "oversized entity pages (>18 KB authored body; distill)", _sig_bloated_entities),
    ("adjudication_dead", "adjudication entries suppressing nothing this run", _sig_adjudication_dead),
)


def run_tier2_lint(
    entity_pages: Sequence[Path],
    adjudicated: Adjudications,
    *,
    repo_root: Path | None = None,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
    skipped_out: dict[str, int] | None = None,
) -> tuple[dict[str, list[str]], int]:
    root = (repo_root or Path.cwd()).resolve()
    ctx = Tier2Context(root, list(entity_pages), adjudicated, parsed_pages=parsed_pages, meta_texts=meta_texts)
    out: dict[str, list[str]] = {}
    suppressed = 0
    for key, _label, sig in TIER2_SIGNALS:
        if sig is not _sig_adjudication_dead:
            items, delta = sig(ctx)
            out[key] = list(items)
            suppressed += delta
    dead, dead_delta = _sig_adjudication_dead(ctx)
    out["adjudication_dead"] = list(dead)
    if skipped_out is not None and ctx.quote_skipped:
        skipped_out["quote_mismatch"] = ctx.quote_skipped
    return out, suppressed + dead_delta
