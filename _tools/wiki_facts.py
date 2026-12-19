#!/usr/bin/env python3
"""Check a proposed number or date against one named wiki page. Never read raw files."""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

from _fs import load_folder_types, parse_review_by, resolve_repo_path
from _wiki_parse import HEADING_RE, ParsedPage

# Match the complete recorded quantity before comparing the proposed answer.
# A partial number, unsigned amount or shortened unit must never validate it.
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
_DATE = rf"(?:{_MONTH} \d{{1,2}}, \d{{4}}|\d{{1,4}}[-/]\d{{1,2}}[-/]\d{{1,4}})"
_PERIOD = rf"(?:{_DATE}|(?:{_MONTH}|Q[1-4])(?:\s+\d{{4}})?|(?:19|20)\d{{2}})"
_BEFORE = re.compile(rf"(?<![\w$£€¥])({_PERIOD})[,:|\s]*$", re.I)
_AFTER = re.compile(rf"^\s*(?:in|on|at|for|during|as of)\s+({_PERIOD})(?!\w)", re.I)
_WORD = r"(?!(?:on|in|at|and|or|for|as|to|by|from|total|per|[a-z]+ly)\b)[^\W\d_]+"
_UNIT = rf"(?:%|°?{_WORD}(?:/{_WORD})*(?:\s+{_WORD})?)"
_AMOUNT = rf"[+−-]?[$£€¥]?[+−-]?{_NUMBER}(?:[-–]{_NUMBER})?"
_VALUE = re.compile(
    rf"(?<![\w$£€¥+−–—.,/-])(?:{_DATE}|{_AMOUNT}(?:\s*{_UNIT})?)"
    r"(?![\w%/−–—-]|[.,]\d)", re.I,
)
_SEPARATOR = re.compile(r"\s*[:|,=]?\s*(?:(?:is|was|of|at|on)\s+)?", re.I)
_CLAUSES = re.compile(r";|[.!?](?:\s|$)")
_LINKS = re.compile(r"\[\[.*?\]\]|\]\([^)]*\)|https?://\S+")
_NEGATED = re.compile(r"\b(?:not|never|unconfirmed|disputed|contested)\b", re.I)
_EXTRA_QUANTITY = re.compile(r"[\d$£€¥+−±×÷%<>=^*/]|\bper\s", re.I)


def is_deprecated(parsed: ParsedPage) -> bool:
    """Apply the same visible supersession markers to indexing and answer checks."""
    fm = parsed.fm or {}
    if fm.get("authority_freshness", "").strip().casefold() == "deprecated":
        return True
    if fm.get("summary", "").lstrip("*_ ").casefold().startswith("superseded"):
        return True
    for _, _, visible in parsed.evidentiary_line_views():
        line = visible.replace("\0", " ").strip()
        if line.lstrip("#>*_- ").casefold().startswith("superseded"):
            return True
        if line and not HEADING_RE.match(line):
            break
    return False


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
        is_deprecated(parsed)
        or fm.get("authority_freshness") == "predictive"
        or (due is not None and due < date.today())
    ):
        raise ValueError("not current evidence, check the owning page")
    return parsed


def _adjacent_value(clause: str, label: re.Match[str]) -> tuple[str, str, str] | None:
    """Return the quantity plus context outside the label/quantity pair."""
    prefix = clause[:label.start()].rstrip()
    tail = clause[label.end():]
    after = _SEPARATOR.match(tail)
    following = _VALUE.match(tail, after.end()) if after else None
    # In "a $50 sale on 2026-01-01", the date qualifies the amount.
    if not following or (after and after[0].strip().casefold() == "on"):
        for previous in _VALUE.finditer(prefix):
            if previous.end() == len(prefix):
                return previous[0], prefix[:previous.start()], tail
    if following:
        # Only discard a preceding event when the new field is explicit:
        # "Billed $40, paid $30". Never split an unlabelled list of values.
        if prefix.endswith(",") and not _BEFORE.search(prefix) and re.search(r"[^\W\d_].*\d", prefix):
            prefix = ""
        return following[0], prefix, tail[following.end():]
    return None


def _check_context(left: str, right: str, period: str) -> bool:
    """Allow one adjacent time qualifier. Reject additional quantities on either side."""
    # Sentence endings were already split. Any attached symbol could extend the unit.
    if right and not right[0].isspace() and right[0] not in ",)|":
        raise ValueError("unparsed quantity suffix")
    before, after = _BEFORE.search(left), _AFTER.match(right)
    stamp = before or after
    if period and (not stamp or not re.search(rf"(?<!\w){re.escape(period)}(?!\w)", stamp[1], re.I)):
        return False
    if before and after:
        raise ValueError("multiple time qualifiers")
    if before:
        left = left[:before.start()]
    if after:
        right = right[after.end():]
    if _EXTRA_QUANTITY.search(f"{left} {right}") or re.match(r"\s*\|\s*\S", right):
        raise ValueError("additional quantity, operator or table cell")
    return True


def check_fact(
    root: Path, page: str, field: str, value: str, *, period: str = "", historical: bool = False,
) -> str:
    """Return a cited passage for an unambiguous literal. Meaning still needs review."""
    if not field.strip() or not _VALUE.fullmatch(value) or (period and not period.strip()):
        raise ValueError("use an exact label and a complete recorded quantity or date")
    parsed = _read_page(root, page, historical)
    anchor = re.compile(rf"(?<!\w){re.escape(field)}(?!\w)", re.I)
    matches: dict[str, tuple[int, str]] = {}
    for i, _, raw in parsed.evidentiary_line_views():
        if "~~" in raw:
            continue
        line = _LINKS.sub(" ", raw).replace("\0", " ").replace("**", "").strip()
        for clause in _CLAUSES.split(line):
            labels = list(anchor.finditer(clause))
            for label in labels:
                match = _adjacent_value(clause, label)
                if not match:
                    continue
                amount, left, right = match
                if not _check_context(left, right, period):
                    continue
                if len(labels) > 1:
                    raise ValueError("repeated field")
                if _NEGATED.search(clause) or (not historical and "superseded" in clause.casefold()):
                    raise ValueError("disputed, negated or superseded passage")
                matches.setdefault(amount, (i, raw.replace("\0", " ").strip()))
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
