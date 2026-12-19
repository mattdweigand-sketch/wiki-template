#!/usr/bin/env python3
"""Check a proposed number or date against one named wiki page. Never read raw files."""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

from _fs import load_folder_types, parse_review_by, resolve_repo_path
from _wiki_parse import ParsedPage, markdown_lines

# Match the complete recorded quantity before comparing the proposed answer.
# A partial number, unsigned amount or shortened unit must never validate it.
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
_DATE = rf"(?:{_MONTH} \d{{1,2}}, \d{{4}}|\d{{1,4}}[-/]\d{{1,2}}[-/]\d{{1,4}})"
_DATES = re.compile(rf"(?<![\w$£€¥])(?:{_DATE}|(?:19|20)\d{{2}})\b", re.I)
_UNIT = r"(?:%|[a-zµ°]+(?:/[a-zµ]+)*)"
_AMOUNT = rf"[+−-]?[$£€¥]?[+−-]?{_NUMBER}(?:[-–]{_NUMBER})?"
_VALUE = re.compile(
    rf"(?<![\w$£€¥+−–.,/-])(?:{_DATE}|{_AMOUNT}(?:\s?(?!(?:on|in|at|and|or|for|as|to|by|from|total)\b){_UNIT})?)"
    r"(?![\w%/−–-]|[.,]\d)", re.I,
)
_SEPARATOR = re.compile(r"\s*[:|,=]?\s*(?:(?:is|was|of|at|on)\s+)?", re.I)
_CLAUSES = re.compile(r";|[.!?](?:\s|$)")
_LINKS = re.compile(r"\[\[.*?\]\]|\]\([^)]*\)|https?://\S+")
_NEGATED = re.compile(r"\b(?:not|never|unconfirmed|disputed|contested)\b", re.I)
_CONTINUATION = re.compile(r"\s*(?:/|per\s|(?:-|–|to|and|or)\s*[+−$£€¥\d-])", re.I)


def _read_page(root: Path, page: str, historical: bool) -> ParsedPage:
    rel = resolve_repo_path(page, repo_root=root, allowed_prefixes=("wiki",))
    path = root / rel
    parts = rel.split("/")
    if len(parts) != 3 or parts[1] not in load_folder_types(root) or path.suffix != ".md" or path.parent.is_symlink():
        raise ValueError("expected a wiki entity page")
    parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
    fm = parsed.fm or {}
    due, bad_date = parse_review_by(fm)
    if parsed.fm_error or bad_date or fm.get("confidence") == "contested":
        raise ValueError("malformed metadata or contested page")
    if not historical and (
        fm.get("authority_freshness") in {"deprecated", "predictive"}
        or fm.get("summary", "").casefold().startswith("superseded")
        or parsed.body.lstrip().casefold().startswith("superseded")
        or (due is not None and due < date.today())
    ):
        raise ValueError("not current evidence, check the owning page")
    return parsed


def _adjacent_value(clause: str, label: re.Match[str]) -> re.Match[str] | None:
    tail = clause[label.end():]
    after = _SEPARATOR.match(tail)
    following = _VALUE.match(tail, after.end()) if after else None
    if following and after and after[0].strip().casefold() != "on":
        return following
    # In "a $50 sale on 2026-01-01", the date qualifies the amount.
    prefix = clause[:label.start()].rstrip()
    return next((m for m in _VALUE.finditer(prefix) if m.end() == len(prefix)), following)


def check_fact(
    root: Path, page: str, field: str, value: str, *, period: str = "", historical: bool = False,
) -> str:
    """Return a cited passage for an unambiguous literal. Meaning still needs review."""
    if not field.strip() or not _VALUE.fullmatch(value) or (period and not period.strip()):
        raise ValueError("use an exact label and a complete recorded quantity or date")
    parsed = _read_page(root, page, historical)
    anchor = re.compile(rf"(?<!\w){re.escape(field)}(?!\w)", re.I)
    when = re.compile(rf"(?<!\w){re.escape(period)}(?!\w)", re.I) if period else None
    matches: dict[str, tuple[int, str]] = {}
    for i, raw in enumerate(markdown_lines(parsed.masked), 1):
        line = _LINKS.sub(" ", raw).replace("\0", " ").replace("**", "").strip()
        for clause in _CLAUSES.split(line):
            for label in anchor.finditer(clause):
                match = _adjacent_value(clause, label)
                if not match:
                    continue
                if when:
                    context = clause.replace(match[0], " ")
                    if not when.search(context) or len(set(_DATES.findall(context))) > 1:
                        continue
                if _CONTINUATION.match(match.string, match.end()):
                    raise ValueError("incomplete range or unit")
                if _NEGATED.search(clause) or (not historical and "superseded" in clause.casefold()):
                    raise ValueError("disputed, negated or superseded passage")
                matches.setdefault(match[0], (i, raw.replace("\0", " ").strip()))
    if len(matches) > 1:
        raise ValueError("conflicting values, narrow the label or period")
    if value not in matches:
        raise ValueError("no matching field, value and period in one passage")
    lineno, quote = matches[value]
    status = "historical" if historical else "literal"
    return f"{page}:{lineno} [{status}] {value}\n  {quote}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--page", required=True)
    parser.add_argument("--field", required=True)
    parser.add_argument("--value", required=True)
    parser.add_argument("--period", default="")
    parser.add_argument("--historical", action="store_true")
    args = parser.parse_args()
    try:
        print(check_fact(
            args.repo_root, args.page, args.field, args.value, period=args.period, historical=args.historical,
        ))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
