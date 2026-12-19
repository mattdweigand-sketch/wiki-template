#!/usr/bin/env python3
"""Find cited pages and check the complete, structured answer against wiki lines."""

from __future__ import annotations

import argparse
import json
import re
from contextlib import closing
from decimal import Decimal, Inexact, localcontext
from pathlib import Path
from typing import Any

from _fs import load_folder_types, resolve_repo_path
from _quantities import QUANTITY
from _wiki_parse import LINK_RE, ParsedPage
from wiki_documents import _originals
from wiki_facts import check_fact
from wiki_lookup import _load_alias_groups, _open_db, _score_and_rank_docs

BASES = {"document", "owner", "inference", "mixed", "gap"}
_FIELDS = {"page", "field", "value", "period", "subject", "historical", "basis", "source", "context"}
_MONEY = re.compile(r"([+-]?)([$€£¥])(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?")
_QUALIFIER = re.compile(
    r"\b(?:up to|at (?:most|least)|below|above|over|under|less than|more than|about|around|"
    r"approx(?:imate(?:ly)?)?|estimat(?:e|ed)|limit|cap|ceiling|minimum|maximum|"
    r"per|(?:a|an) (?:day|month|week|year|hour)|daily|monthly|weekly|yearly|if|unless)\b|[~≈<>≤≥]",
    re.I,
)


def answer_routes(root: Path, query: str, *, cache: bool = False) -> dict[str, str]:
    """Rank five owners, then follow one authored link. A path is never proof."""
    if not query.strip():
        raise ValueError("empty query")
    root = root.resolve()
    with closing(_open_db(root, load_folder_types(root), allow_rebuild=cache)) as db:
        docs, _, _ = _score_and_rank_docs(db, query, "", include_meta=True, alias_groups=_load_alias_groups(root))
        rank = {row["rel"]: i for i, row in enumerate(docs)}
        routes = {row["rel"]: "" for row in docs[:5]}
        for parent in list(routes):
            for (path,) in db.execute(
                "SELECT d.rel FROM links l JOIN docs d ON l.dst_slug=d.stem "
                "WHERE l.src_rel=? AND d.is_meta=0 ORDER BY d.is_source DESC, d.rel", (parent,)
            ):
                routes.setdefault(path, parent)
    return dict(sorted(routes.items(), key=lambda pair: rank.get(pair[0], len(rank))))


def passages(root: Path, routes: dict[str, str], field: str) -> list[str]:
    """Show scoped leads from owners and their references. Do not grade them here."""
    if not field.strip() or not field.isprintable():
        raise ValueError("use a nonempty single-line field")
    hits: list[str] = []
    with closing(_open_db(root.resolve(), load_folder_types(root), allow_rebuild=False)) as db:
        selected = {rel for (rel,) in db.execute(
            "SELECT DISTINCT rel FROM sections_fts WHERE instr(lower(body), lower(?)) > 0", (field,)
        )}
    for page, via in routes.items():
        if page not in selected or Path(page).name in {"index.md", "glossary.md"}:
            continue
        path = root / resolve_repo_path(page, repo_root=root, allowed_prefixes=("wiki",))
        parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
        if parsed.fm_error:
            continue
        for i, raw, visible in parsed.evidentiary_line_views():
            if field.casefold() in visible.casefold() and "~~" not in raw:
                trail = f" via {via}" if via else ""
                hits.append(f"{page}:{i}{trail}\n  {raw.strip()[:480]}")
                break
        if len(hits) == 10:
            break
    return hits


def qualified_line(parsed: ParsedPage, fact: dict[str, Any], context: str) -> int:
    """Locate a full conditional passage for human reading. Never validate a detached value."""
    if not isinstance(context, str) or len(context.split()) < 2 or context in (fact["field"], fact["value"]):
        raise ValueError("include a separate, explicit qualification")
    found = []
    header = ""
    previous = ""
    for i, _, visible in parsed.evidentiary_line_views():
        line = visible.replace("\0", " ").replace("**", "").strip()
        if "|" not in line:
            header = ""
        elif re.fullmatch(r"[| :\-]+", line) and "|" in previous:
            header = previous
        previous = line
        if not line or "~~" in line or context.casefold() not in line.casefold():
            continue
        if not all(fact.get(key, "").casefold() in (header + " " + line).casefold()
                   for key in ("field", "subject", "period")):
            continue
        if any(m[0] == fact["value"] for m in QUANTITY.finditer(line)):
            found.append(i)
    if len(found) != 1:
        raise ValueError("expected exactly one qualified passage")
    return found[0]


def _amount(values: list[str], op: str) -> str:
    if op not in ("sum", "difference") or len(values) < 2 or (op == "difference" and len(values) != 2):
        raise ValueError("sum needs at least two amounts, difference exactly two")
    currency = ""
    parts: list[Decimal] = []
    for text in values:
        match = _MONEY.fullmatch(text)
        if not match or (currency and match[2] != currency):
            raise ValueError("use complete amounts in one currency, without rates, ranges or estimates")
        currency = match[2]
        parts.append(Decimal(match[1] + match[3].replace(",", "") + (match[4] or "")))
    with localcontext() as ctx:
        ctx.traps[Inexact] = True
        try:
            total = sum(parts, Decimal(0)) if op == "sum" else parts[0] - parts[1]
        except Inexact as exc:
            raise ValueError("amount exceeds exact calculation precision") from exc
        return f"{'-' if total < 0 else ''}{currency}{abs(total):,.2f}"


def _claim(root: Path, routes: dict[str, str], item: dict[str, Any], *, calculating: bool) -> tuple[str, str]:
    if not isinstance(item, dict) or item.keys() - _FIELDS or not isinstance(item.get("historical", False), bool):
        raise ValueError("invalid fact keys or historical flag")
    if any(not isinstance(v, str) or not v.isprintable() or not v.strip()
           for k, v in item.items() if k != "historical"):
        raise ValueError("use single-line nonempty strings")
    if not {"page", "field", "value", "basis"} <= item.keys() or item["page"] not in routes:
        raise ValueError("specify a retrieved page, field, value and basis")
    basis = item["basis"]
    if basis not in BASES - {"gap"}:
        raise ValueError("unknown basis or missing evidence")
    page = item["page"]
    if "context" in item:
        if "source" in item:
            raise ValueError("a passage lead cannot verify a source")
        path = root / resolve_repo_path(page, repo_root=root, allowed_prefixes=("wiki",))
        parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
        if parsed.fm_error:
            raise ValueError("malformed page")
        location = f"{page}:{qualified_line(parsed, item, item['context'])}"
        return location, f"Read full passage at {location} ({item['context']}). Standalone value unverified."
    proof = check_fact(root, page, item["field"], item["value"], period=item.get("period", ""),
                       historical=item.get("historical", False), subject=item.get("subject", ""))
    first, _, quote = proof.partition("\n")
    if calculating and _QUALIFIER.search(quote):
        raise ValueError("qualified amount or rate cannot enter an exact total")
    location = first.split(" [", 1)[0]
    source = item.get("source")
    if source and basis != "document":
        raise ValueError("a source cannot change the basis of a claim")
    if basis == "document":
        source = source or Path(page).stem
        owner = f"wiki/sources/{source}.md"
        cited = set(LINK_RE.findall(quote.partition("\n")[0]))
        if (page != owner and cited != {source}) or not _originals(root, "", owner=source):
            raise ValueError("document needs a registered source page or a source linked on the cited line")
        basis = f"document link [[{source}]]"
    elif basis == "owner":
        basis = "owner report, current status unconfirmed"
    context = [item[k] for k in ("subject", "field", "period") if k in item]
    if item.get("historical"):
        context.append("historical")
    line = f"{' / '.join(context)} = {item['value']} ({basis}, {location})"
    return location, line


def render_answer(root: Path, routes: dict[str, str], claims: list[dict[str, Any]], *,
                  operation: str = "", final: str | None = None) -> str:
    """Recheck every cited input. No free-form additions can pass an exact final check."""
    if not claims:
        raise ValueError("provide at least one claim")
    checked = [_claim(root, routes, item, calculating=bool(operation)) for item in claims]
    lines = [entry for _, entry in checked]
    if operation:
        if any("context" in item for item in claims):
            raise ValueError("passage leads cannot support arithmetic")
        if len({loc for loc, _ in checked}) != len(checked):
            raise ValueError("each calculation input needs a separate cited line")
        values = [item["value"] for item in claims]
        total = _amount(values, operation)
        expression = (" + " if operation == "sum" else " - ").join(values)
        lines.append(f"Calculated {expression} = {total}")
    output = "\n".join(lines)
    if final is not None and output != final:
        raise ValueError("final answer differs from the checked claims")
    return output


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--query", required=True)
    ap.add_argument("--alternate")
    ap.add_argument("--find", help="read matching wiki lines in ranked and linked pages")
    ap.add_argument("--claim", action="append", default=[], help="JSON object with page, field, value and basis")
    ap.add_argument("--operation", choices=("sum", "difference"), default="")
    ap.add_argument("--final", help="exact text to recheck")
    args = ap.parse_args()
    root = Path.cwd()
    try:
        routes = answer_routes(root, args.query)
        if args.alternate:
            for page, parent in answer_routes(root, args.alternate).items():
                routes.setdefault(page, parent)
        if args.find is not None:
            if args.claim or args.operation or args.final is not None:
                raise ValueError("keep evidence lookup and final checking separate")
            print("\n".join(passages(root, routes, args.find)) or "No matching passage in this search.")
        elif args.claim or args.operation or args.final is not None:
            print(render_answer(root, routes, [json.loads(s) for s in args.claim],
                                operation=args.operation, final=args.final))
        else:
            for page, parent in routes.items():
                print(f"{page} via {parent}" if parent else page)
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
