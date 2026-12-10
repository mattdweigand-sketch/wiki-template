#!/usr/bin/env python3
"""Ranked, non-blocking review signals for wiki lint Tier 2."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import TypedDict, Union

from _wiki_parse import (
    FrontmatterError,
    LINK_RE,
    ParsedPage,
    authored_body_view,
    authored_link_view,
    evidentiary_view,
    parse_log_entry_type,
)
from review_due import REVIEW_BY_RE
from wiki_lint_adjudications import Adjudications, glossary_entry_lines, normalize_quote
from wiki_lint_contract import (
    DATE_RE,
    LOG_ROTATION_WARN_BYTES,
    LOG_ROTATION_WARN_LINES,
    VOLATILE_STATUS_RE,
    WIKI_ROOT,
)
from wiki_lint_frontmatter import nonblocking_frontmatter_block, source_items, source_repo_references, tokens
from wiki_lint_current_state import (
    CurrentStateOwnerRegistry,
    frontmatter_updated_date,
    latest_status_date_parsed,
    load_current_state_owner_registry,
    signal_authority_missing,
    signal_authority_owner_mismatch,
    signal_owner_registry_empty,
    signal_owner_self_drift,
    signal_owner_status_missing,
    signal_status_drift,
)
from wiki_lint_home_records import (
    HomeRecordIsolationPolicy,
    load_home_record_isolation_policy,
    signal_home_record_isolation,
)
from wiki_lint_repository_checks import parse_sourcing_queue_count_markers

# A quoted span followed by an inline source citation, e.g.
#   "exact words from the source" (source: [[some-page]])
# Straight or curly double quotes; the citation may name several pages.
# This stays deterministic and adjacency-gated on purpose: deciding whether a
# non-adjacent quoted phrase is an attributed source quote, the author's own
# framing, or a rhetorical/example line is a judgment call, which the wiki keeps
# in the /wiki-lint evidence-review prose (Tier 3), not in this script.
QUOTED_CITATION_RE = re.compile(
    r'["“]([^"“”]{20,}?)["”]\s*\((?:own[^)]*?, )?source[sd]?:?\s*([^)]*\[\[[^)]*)\)',
    re.IGNORECASE,
)


def quote_fragments(quote):
    """Split a quote on ellipses and bracketed edits; fragments of 6+ words
    must each appear in the source for the quote to count as verbatim."""
    parts = re.split(r"\.\.\.|…|\[[^\]]*\]", quote)
    frags = [normalize_quote(p) for p in parts]
    return [f for f in frags if len(f.split()) >= 6]


def quote_mismatches(
    entity_pages: Sequence[Path],
    adjudicated_quotes: set[object],
    used: set[object] | None = None,
    *,
    parsed_pages: dict[Path, ParsedPage] | None = None,
) -> tuple[list[str], int]:
    """Tier-2 candidates: quoted text attributed to a source that does not
    appear verbatim in the cited wiki page or its raw files."""
    by_stem = {p.stem: p for p in entity_pages}
    cited_haystacks_cache: dict[str, list[str]] = {}
    raw_norm_cache: dict[str, str | None] = {}

    def haystacks_for_slug(slug: str) -> list[str]:
        if slug in cited_haystacks_cache:
            return cited_haystacks_cache[slug]
        cited = by_stem.get(slug)
        if cited is None:
            cited_haystacks_cache[slug] = []
            return []
        if parsed_pages is not None and cited in parsed_pages:
            cited_parsed = parsed_pages[cited]
            cited_text = cited_parsed.text
            cited_fm = cited_parsed.fm_block
        else:
            try:
                cited_text = cited.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                cited_haystacks_cache[slug] = []
                return []
            cited_fm = nonblocking_frontmatter_block(cited_text)

        hs = [normalize_quote(cited_text)]
        if cited_fm:
            for item in source_items(cited_fm):
                references, _errors = source_repo_references(item)
                for kind, canonical in references:
                    if kind != "raw":
                        continue
                    if canonical not in raw_norm_cache:
                        rp = Path.cwd().joinpath(*canonical.split("/"))
                        norm_raw: str | None = None
                        if rp.is_file():
                            try:
                                norm_raw = normalize_quote(rp.read_text(encoding="utf-8"))
                            except (OSError, UnicodeDecodeError):
                                norm_raw = None
                        raw_norm_cache[canonical] = norm_raw
                    if raw_norm_cache[canonical] is not None:
                        hs.append(raw_norm_cache[canonical])  # type: ignore[arg-type]
        cited_haystacks_cache[slug] = hs
        return hs

    out, suppressed = [], 0
    for p in entity_pages:
        if parsed_pages is not None and p in parsed_pages:
            parsed = parsed_pages[p]
            if parsed.fm_error:
                try:
                    scan = evidentiary_view(parsed.text)
                except FrontmatterError:
                    scan = ""
            else:
                scan = parsed.evidentiary_view
        else:
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            try:
                scan = evidentiary_view(text)
            except FrontmatterError:
                scan = ""
        rel = str(p.relative_to(WIKI_ROOT))
        for m in QUOTED_CITATION_RE.finditer(scan):
            quote_raw, cite_blob = m.group(1), m.group(2)
            frags = quote_fragments(quote_raw)
            if not frags:
                continue
            if "own framing" in m.group(0).lower() or "own interview framing" in m.group(0).lower():
                continue
            haystacks: list[str] = []
            for slug in LINK_RE.findall(cite_blob):
                haystacks.extend(haystacks_for_slug(slug))
            if not haystacks:
                continue
            if any(all(f in h for f in frags) for h in haystacks):
                continue
            key = (rel, normalize_quote(quote_raw))
            if key in adjudicated_quotes:
                if used is not None:
                    used.add(key)
                suppressed += 1
                continue
            preview = quote_raw[:70] + ("..." if len(quote_raw) > 70 else "")
            out.append(f'{rel}: "{preview}" not found in cited source(s)')
    return sorted(out), suppressed


# --------------------------- Tier 2 ---------------------------


# --------------------------- Tier 2: candidate-signal registry ---------------------------
#
# Tier-2 surfaces ranked review candidates, never hard failures. Each signal
# below is a small function over a shared Tier2Context: it returns
# (items, suppressed_delta), where items is the ranked candidate list and
# suppressed_delta counts how many candidates were dropped because they are
# adjudicated. run_tier2_lint() builds the shared context once, then runs each registered
# signal in order, so the report order and counts are byte-for-byte identical to
# the previous inlined version.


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


class Tier2Context:
    """Shared per-page state every Tier-2 signal reads.

    Computed once in run_tier2_lint() (page text, tokens, word counts, the inbound and
    outbound link graphs, and the adjudication sets), so the individual signal
    functions stay small and never re-walk the corpus."""

    __slots__ = (
        "pages",
        "data",
        "inbound",
        "outbound",
        "adj",
        "adj_used",
        "parsed_pages",
        "meta_texts",
        "owner_registry",
        "home_policy",
    )

    pages: list[Path]
    data: dict[Path, Tier2PageFacts]
    inbound: dict[Path, int]
    outbound: dict[Path, set[str]]
    adj: Adjudications
    adj_used: Adjudications
    parsed_pages: dict[Path, ParsedPage]
    meta_texts: dict[str, str] | None
    owner_registry: CurrentStateOwnerRegistry
    home_policy: tuple[HomeRecordIsolationPolicy | None, str | None]

    def __init__(
        self,
        pages: list[Path],
        valid_slugs: Collection[str],
        adjudicated: Adjudications,
        *,
        parsed_pages: dict[Path, ParsedPage] | None = None,
        meta_texts: dict[str, str] | None = None,
    ) -> None:
        _ = valid_slugs
        self.pages = pages
        self.data = {}
        self.inbound = {p: 0 for p in pages}
        self.outbound = {}
        self.parsed_pages = dict(parsed_pages) if parsed_pages is not None else {}
        self.meta_texts = meta_texts
        self.owner_registry = load_current_state_owner_registry()
        self.home_policy = load_home_record_isolation_policy()
        for p in pages:
            parsed = self.parsed_pages.get(p)
            if parsed is None:
                try:
                    text = p.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    text = ""
                parsed = ParsedPage(p, text)
                self.parsed_pages[p] = parsed

            fm = parsed.fm
            if parsed.fm_error:
                try:
                    ab = evidentiary_view(parsed.text)
                except FrontmatterError:
                    ab = ""
                try:
                    link_view = authored_link_view(parsed.text)
                except FrontmatterError:
                    link_view = ""
            else:
                ab = parsed.evidentiary_view
                link_view = parsed.authored_link_view
            status_date = latest_status_date_parsed(parsed)
            dates = [d for d in (frontmatter_updated_date(fm), status_date)
                     if d is not None]
            self.data[p] = {
                "fm": fm or {},
                "status_date": status_date,
                "freshness": max(dates) if dates else None,
                "tokens": tokens(ab),
                "words": len(re.findall(r"\w+", ab)),
                "body_links": bool(LINK_RE.search(ab)),
                "source_items": source_items(parsed.fm_block),
            }
            self.outbound[p] = set(LINK_RE.findall(link_view))

        stems = {p.stem: p for p in pages}
        for p in pages:
            for slug in self.outbound[p]:
                if slug in stems and stems[slug] is not p:
                    self.inbound[stems[slug]] += 1

        # adjudicated is always supplied by the sole caller (tier2 <- main, which
        # passes load_adjudications()); load_adjudications already returns the
        # empty template when the file is absent, so no fallback is needed here.
        self.adj = adjudicated
        # Which adjudication entries actually suppressed a candidate this run.
        # Signals record usage as they suppress; signal_adjudication_dead (kept
        # last in TIER2_SIGNALS) reports the entries that suppressed nothing.
        self.adj_used = {key: set() for key in adjudicated}


Tier2Signal = Callable[[Tier2Context], Tier2SignalResult]


def signal_quote_mismatch(ctx: Tier2Context) -> Tier2SignalResult:
    """Quoted text attributed to a source that is not verbatim in the cited page."""
    return quote_mismatches(
        ctx.pages,
        ctx.adj["quotes"],
        ctx.adj_used["quotes"],
        parsed_pages=ctx.parsed_pages,
    )


def signal_orphans(ctx: Tier2Context) -> Tier2SignalResult:
    """Pages with no inbound links."""
    orphans = [str(p.relative_to(WIKI_ROOT)) for p in ctx.pages if ctx.inbound[p] == 0]
    out, suppressed = [], 0
    for o in sorted(orphans):
        if o in ctx.adj["orphans"]:
            ctx.adj_used["orphans"].add(o)
            suppressed += 1
        else:
            out.append(o)
    return out, suppressed


def signal_near_duplicate(ctx: Tier2Context) -> Tier2SignalResult:
    """Derived-page pairs whose token sets overlap heavily (Jaccard >= 0.35).

    Compares derived pages only; a source page mirroring its own concept or
    analysis is expected overlap, not a duplicate."""
    entries = [
        (len(ctx.data[p]["tokens"]), ctx.data[p]["tokens"], str(p.relative_to(WIKI_ROOT)))
        for p in ctx.pages
        if p.parent.name != "sources" and ctx.data[p]["tokens"]
    ]
    dups, suppressed = [], 0
    for (la, ta, ra), (lb, tb, rb) in combinations(entries, 2):
        if min(la, lb) < 0.35 * max(la, lb):
            continue
        inter = len(ta & tb)
        j = inter / (la + lb - inter)
        if j >= 0.35:
            pair_set = frozenset((ra, rb))
            if pair_set in ctx.adj["duplicates"]:
                ctx.adj_used["duplicates"].add(pair_set)
                suppressed += 1
                continue
            dups.append((j, ra, rb))
    return sorted(dups, reverse=True)[:15], suppressed


def signal_uncited(ctx: Tier2Context) -> Tier2SignalResult:
    """Non-source pages with no sources and no body links. Checked via
    source_items on the raw frontmatter block: the key parser flattens a
    block-style sources: list to '', which must still count as cited."""
    uncited = []
    for p in ctx.pages:
        if p.parent.name == "sources":
            continue
        if not ctx.data[p]["source_items"] and not ctx.data[p]["body_links"]:
            uncited.append(str(p.relative_to(WIKI_ROOT)))
    return sorted(uncited), 0


def signal_thin(ctx: Tier2Context) -> Tier2SignalResult:
    """Pages under 80 authored words."""
    return sorted(
        f"{p.relative_to(WIKI_ROOT)} ({ctx.data[p]['words']}w)"
        for p in ctx.pages if ctx.data[p]["words"] < 80
    ), 0


def signal_confidence_upgrade(ctx: Tier2Context) -> Tier2SignalResult:
    """confidence:low pages with >=2 inbound links (candidates to upgrade)."""
    upgrade, suppressed = [], 0
    for p in ctx.pages:
        if p.parent.name == "sources":
            continue
        fm = ctx.data[p]["fm"]
        if fm.get("confidence") == "low" and ctx.inbound[p] >= 2:
            rel = str(p.relative_to(WIKI_ROOT))
            if rel in ctx.adj["confidence"]:
                ctx.adj_used["confidence"].add(rel)
                suppressed += 1
                continue
            upgrade.append(f"{p.relative_to(WIKI_ROOT)} ({ctx.inbound[p]} inbound)")
    return sorted(upgrade), suppressed


def signal_missing_related(ctx: Tier2Context) -> Tier2SignalResult:
    """Page pairs whose outbound link profiles overlap heavily but are not linked."""
    candidates = [
        (
            p.parent.name == "sources",
            p.stem,
            ctx.outbound[p] - {p.stem},
            str(p.relative_to(WIKI_ROOT)),
        )
        for p in ctx.pages
        if len(ctx.outbound[p] - {p.stem}) >= 3
    ]
    cocite, suppressed = [], 0
    for (src_a, stem_a, out_a, ra), (src_b, stem_b, out_b, rb) in combinations(candidates, 2):
        if src_a and src_b:
            continue
        if stem_b in out_a or stem_a in out_b:
            continue
        if min(len(out_a), len(out_b)) * 2 < max(len(out_a), len(out_b)):
            continue
        shared_len = len(out_a & out_b)
        if shared_len < 3:
            continue
        union_len = len(out_a) + len(out_b) - shared_len
        score = shared_len / union_len if union_len else 0.0
        if score < 0.5:
            continue
        pair_set = frozenset((ra, rb))
        if ra in ctx.adj["hubs"] or rb in ctx.adj["hubs"] or pair_set in ctx.adj["pairs"]:
            for hub in (ra, rb):
                if hub in ctx.adj["hubs"]:
                    ctx.adj_used["hubs"].add(hub)
            if pair_set in ctx.adj["pairs"]:
                ctx.adj_used["pairs"].add(pair_set)
            suppressed += 1
            continue
        cocite.append((score, shared_len, ra, rb))
    return sorted(cocite, reverse=True), suppressed


def signal_log_rotation_due(ctx: Tier2Context) -> Tier2SignalResult:
    """Log file has crossed the documented rotation warning threshold."""
    path = WIKI_ROOT / "log.md"
    if ctx.meta_texts is not None and "log" in ctx.meta_texts:
        text = ctx.meta_texts["log"]
    else:
        if not path.exists():
            return [], 0
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return [], 0
    line_count = len(text.splitlines())
    byte_count = len(text.encode("utf-8"))
    if line_count > LOG_ROTATION_WARN_LINES:
        return ([f"{path} has {line_count} lines; threshold is {LOG_ROTATION_WARN_LINES}"], 0)
    if byte_count > LOG_ROTATION_WARN_BYTES:
        return ([f"{path} has {byte_count} bytes; threshold is {LOG_ROTATION_WARN_BYTES}"], 0)
    return [], 0


def signal_sourcing_queue_count_drift(ctx: Tier2Context) -> Tier2SignalResult:
    """Entity-count markers in sourcing-queue.md that disagree with the corpus."""
    markers, fails = parse_sourcing_queue_count_markers(meta_texts=ctx.meta_texts)
    if fails or not markers:
        return [], 0
    counts: dict[str, int] = {}
    for page in ctx.pages:
        counts[page.parent.name] = counts.get(page.parent.name, 0) + 1
    out = []
    for folder, declared, _line in markers:
        actual = counts.get(folder, 0)
        if declared != actual:
            out.append(
                f"{WIKI_ROOT / 'sourcing-queue.md'}: folder {folder} "
                f"declares {declared} but actual count is {actual}"
            )
    return out, 0


def signal_recompile_candidates(ctx: Tier2Context) -> Tier2SignalResult:
    """Compiled pages older than authored source links they already depend on.

    This is a review prompt, not a stale-page verdict. It only follows direct
    authored links from non-source pages to source pages; reverse source-to-page
    links are intentionally left out until the noisier direction has a proven
    precision case.
    """
    stem_to_pages = {}
    for p in ctx.pages:
        stem_to_pages.setdefault(p.stem, []).append(p)

    out, suppressed = [], 0
    for p in sorted(ctx.pages):
        if p.parent.name == "sources":
            continue
        page_freshness = ctx.data[p].get("freshness")
        if page_freshness is None:
            continue
        page_rel = str(p.relative_to(WIKI_ROOT))
        source_hits = []
        for slug in sorted(ctx.outbound.get(p, set())):
            matches = stem_to_pages.get(slug, [])
            if len(matches) != 1:
                continue
            source = matches[0]
            if source.parent.name != "sources":
                continue
            source_updated = frontmatter_updated_date(ctx.data[source]["fm"])
            if source_updated is None or source_updated <= page_freshness:
                continue
            source_rel = str(source.relative_to(WIKI_ROOT))
            pair = (page_rel, source_rel)
            if pair in ctx.adj["recompile"]:
                ctx.adj_used["recompile"].add(pair)
                suppressed += 1
                continue
            source_hits.append((source_rel, source_updated))
        if source_hits:
            hits = "; ".join(
                f"{source_rel} {source_updated.isoformat()}"
                for source_rel, source_updated in source_hits
            )
            out.append(
                f"{page_rel} (page {page_freshness.isoformat()}): "
                f"newer sources: {hits}"
            )
    return out, suppressed


def signal_glossary_volatile_status(ctx: Tier2Context) -> Tier2SignalResult:
    """Glossary entries restating volatile status.

    Definitions should be durable. When a glossary entry says something is
    still pending or remains open, the claim can rot without any source page
    changing. Resolve by rewriting to a dated fact or delegating to the owner
    page. Adjudicate only durable definitional or rhetorical usage.
    """
    out = []
    suppressed = 0
    glossary_text = ctx.meta_texts.get("glossary") if ctx.meta_texts is not None else None
    hits = dict.fromkeys(
        (term, m.group(0).lower())
        for term, line in glossary_entry_lines(glossary_text)
        for m in VOLATILE_STATUS_RE.finditer(line)
    )
    for term, phrase in hits:
        if (term, phrase) in ctx.adj["glossary_volatile"]:
            ctx.adj_used["glossary_volatile"].add((term, phrase))
            suppressed += 1
            continue
        out.append(f"glossary.md '{term}': \"{phrase}\" (rewrite to a dated "
                   "fact or delegate to the owner page)")
    return out, suppressed


def signal_unconsumed_sources(ctx: Tier2Context) -> Tier2SignalResult:
    """Source pages that no non-source entity page cites with an authored link.

    A source linked only by sibling sources, meta pages, or generated
    "Referenced by" blocks was filed but never integrated into the knowledge
    layer. The orphan check cannot see this class because batch-ingested sources
    can cross-link each other; accepted_orphans also suppresses this signal
    because an intentional standalone record is accepted as unconsumed too.
    """
    consumed = set()
    for p in ctx.pages:
        if p.parent.name != "sources":
            consumed |= ctx.outbound[p]

    out, suppressed = [], 0
    for p in sorted(ctx.pages):
        if p.parent.name != "sources" or p.stem in consumed:
            continue
        rel = str(p.relative_to(WIKI_ROOT))
        if rel in ctx.adj["unconsumed_sources"]:
            ctx.adj_used["unconsumed_sources"].add(rel)
            suppressed += 1
        elif rel in ctx.adj["orphans"]:
            ctx.adj_used["orphans"].add(rel)
            suppressed += 1
        else:
            out.append(f"{rel}: no authored link from any non-source entity page")
    return out, suppressed


# Ingest entries since the last synthesis pass that count as a burst worth
# distilling. The synthesize workflow stays manual and approval-gated; this only
# surfaces the trigger.
SYNTHESIS_BURST_THRESHOLD = 8


def signal_synthesis_due(ctx: Tier2Context) -> Tier2SignalResult:
    """Ingest burst with no synthesis pass following."""
    path = WIKI_ROOT / "log.md"
    if ctx.meta_texts is not None and "log" in ctx.meta_texts:
        text = ctx.meta_texts["log"]
    else:
        if not path.exists():
            return [], 0
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return [], 0
    ingests_since = 0
    for line in authored_body_view(text).splitlines():
        entry_type = parse_log_entry_type(line) or ""
        if entry_type.startswith("synthesis"):
            ingests_since = 0
        elif entry_type == "ingest":
            ingests_since += 1
    if ingests_since < SYNTHESIS_BURST_THRESHOLD:
        return [], 0
    return ([f"{ingests_since} ingest entries since the last synthesis pass "
             f"(threshold {SYNTHESIS_BURST_THRESHOLD}); consider a synthesize run"], 0)


def signal_review_due(ctx: Tier2Context) -> Tier2SignalResult:
    """Pages whose review_by date has passed (outcome grading due)."""
    today = date.today()
    due: list[tuple[int, str, str]] = []
    for p in ctx.pages:
        parsed = ctx.parsed_pages.get(p)
        fm_block = parsed.fm_block if parsed is not None else ""
        if not fm_block:
            continue
        m = REVIEW_BY_RE.search(fm_block)
        if not m:
            continue
        val = m.group(1).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1].strip()
        if not val or not DATE_RE.match(val):
            continue
        try:
            review_by = date.fromisoformat(val)
        except ValueError:
            continue
        if review_by <= today:
            due.append(((today - review_by).days, str(p.relative_to(WIKI_ROOT)), val))
    due.sort(reverse=True)
    return ([f"{rel} (review_by {val}, {overdue} day(s) overdue)"
             for overdue, rel, val in due], 0)


def _adjudication_entry_labels(category, entries):
    """Human-readable labels for dead adjudication entries of one category."""
    out = []
    for e in sorted(entries, key=repr):
        if isinstance(e, frozenset):
            out.append(f"{category}: " + " ~ ".join(sorted(e)))
        elif isinstance(e, tuple):
            out.append(f"{category}: " + " -> ".join(str(x) for x in e))
        else:
            out.append(f"{category}: {e}")
    return out


def signal_adjudication_dead(ctx: Tier2Context) -> Tier2SignalResult:
    """Adjudication entries that suppressed nothing this run. A dead entry means
    the candidate it settled no longer fires at all, so the suppression is inert
    residue; prune it (or keep it deliberately, if the candidate is expected to
    return). run_tier2_lint() computes this after every other signal regardless of
    registry position, because it reads which entries those signals actually
    consumed via ctx.adj_used.

    hub_pages and reviewed_status_drift are excluded on purpose: they suppress
    event-driven candidates that can legitimately go quiet between events and
    re-fire later, so "suppressed nothing this run" says nothing about whether
    the entry is inert. The lint workflow documents the exclusion."""
    out = []
    names = {
        "orphans": "accepted_orphans",
        "pairs": "skipped_crossref_pairs", "confidence": "reviewed_confidence_low",
        "duplicates": "reviewed_near_duplicates", "quotes": "reviewed_quotes",
        "recompile": "reviewed_recompile_candidates",
        "recompile_inactive": "reviewed_recompile_candidates (missing or outdated authored digests)",
        "home_records": "reviewed_home_record_isolation",
        "authority_missing": "reviewed_authority_missing",
        "glossary_volatile": "reviewed_glossary_volatile",
        "unconsumed_sources": "reviewed_unconsumed_sources",
    }
    for key, category in names.items():
        dead = ctx.adj[key] - ctx.adj_used[key]
        out.extend(_adjudication_entry_labels(category, dead))
    return sorted(out), 0


# Tier-2 signals as (output key, report label, signal fn), in report order.
# run_tier2_lint() runs each over the shared context and records its (items,
# suppressed_delta) under the key; main() reports them in this order using the
# label. Key, order, and label live in one tuple so adding/removing/reordering a
# signal is a single edit and the computation and report cannot drift. To add a
# signal, write a small signal_*(ctx) -> (items, suppressed) function and add a
# row here. (Meta-page dangling links moved to Tier-1 as a hard failure and are
# no longer surfaced here.)
TIER2_SIGNALS: tuple[tuple[str, str, Tier2Signal], ...] = (
    ("quote_mismatch", "quote mismatches (quoted text not verbatim in cited source)", signal_quote_mismatch),
    ("orphans", "orphans (no inbound links)", signal_orphans),
    ("near_duplicate", "near-duplicate pairs (prefer updating over creating)", signal_near_duplicate),
    ("uncited", "uncited (no sources, no body links)", signal_uncited),
    ("thin", "thin pages (<80 words)", signal_thin),
    ("confidence_upgrade", "confidence:low with >=2 inbound (upgrade?)", signal_confidence_upgrade),
    ("missing_related", "missing cross-refs (link profiles >=50% overlapping, not linked)", signal_missing_related),
    ("home_record_isolation", "home-record sources not consumed by operations pages", signal_home_record_isolation),
    ("unconsumed_sources", "source pages not consumed by any non-source entity page (wire an authored link or adjudicate)", signal_unconsumed_sources),
    ("log_rotation_due", "log rotation due", signal_log_rotation_due),
    ("sourcing_queue_count_drift", "sourcing queue entity count drift", signal_sourcing_queue_count_drift),
    ("status_drift", "current-state drift (page older than a newer Status note on an owner page it references)", signal_status_drift),
    ("recompile_candidates", "compiled pages with newer source inputs (review for no-change, small update, or recompile)", signal_recompile_candidates),
    ("glossary_volatile_status", "glossary entries restating volatile status (rewrite to a dated fact or delegate to the owner page)", signal_glossary_volatile_status),
    ("authority_missing", "pages likely needing authority metadata but lacking authority_kind", signal_authority_missing),
    ("authority_owner_mismatch", "authority owner-page refs not registered in current-state owners", signal_authority_owner_mismatch),
    ("owner_status_missing", "current-state owners with no parseable **Status (date)** note (add one or retire from the registry)", signal_owner_status_missing),
    ("owner_self_drift", "current-state owners whose **Status (date)** note is newer than their own updated: date (bump updated:)", signal_owner_self_drift),
    ("owner_registry_empty", "current-state owner registry empty while the corpus has pages (drift detection disabled)", signal_owner_registry_empty),
    ("review_due", "outcome reviews due (review_by has passed; run the review workflow)", signal_review_due),
    ("synthesis_due", "ingest burst with no synthesis pass following (consider a synthesize run)", signal_synthesis_due),
    # adjudication_dead's row sets its report position; run_tier2_lint() computes it
    # after every other signal regardless of where this row sits, because it
    # reads which adjudication entries the other signals consumed.
    ("adjudication_dead", "adjudication entries suppressing nothing this run (prune or keep deliberately)", signal_adjudication_dead),
)


def run_tier2_lint(
    entity_pages: Sequence[Path],
    valid_slugs: Collection[str],
    adjudicated: Adjudications,
    *,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> Tier2Report:
    """Compute every ranked signal from one shared corpus context."""
    ctx = Tier2Context(
        list(entity_pages),
        valid_slugs,
        adjudicated,
        parsed_pages=parsed_pages,
        meta_texts=meta_texts,
    )

    out = {}
    suppressed = 0
    for key, _label, signal in TIER2_SIGNALS:
        if signal is signal_adjudication_dead:
            continue
        items, delta = signal(ctx)
        out[key] = items
        suppressed += delta

    # Computed after the loop so it sees every other signal's adjudication
    # consumption; the ordering is structural, not a "keep this row last" rule.
    dead_items, dead_delta = signal_adjudication_dead(ctx)
    out["adjudication_dead"] = dead_items
    suppressed += dead_delta

    out["_suppressed"] = suppressed
    return out


# --------------------------- reporting ---------------------------


__all__ = [
    "TIER2_SIGNALS",
    "Tier2Context",
    "Tier2PageFacts",
    "Tier2Report",
    "Tier2Signal",
    "Tier2SignalResult",
    "run_tier2_lint",
]
