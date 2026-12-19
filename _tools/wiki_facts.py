#!/usr/bin/env python3
"""Check a proposed number or date against one named wiki page. Never read raw files."""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path

from _fs import load_folder_types, parse_review_by, resolve_repo_path
from _quantities import (
    FIXED_MONEY,
    MONEY_QUALIFIER,
    PERIOD,
    QUANTITY,
    STAMP,
    check_remainder,
    measured_list,
    period_matches,
    valid_dates,
)
from _wiki_parse import HEADING_RE, ParsedPage

_BEFORE = re.compile(rf"(?<![\w$£€¥])({PERIOD})[,:\s]*(?:at the (?:quoted|stated) *)?$", re.I)
_AFTER = re.compile(rf"^\s*(?:(?:card )?sale +)?(?:in|on|at|for|during|as of|due)\s+({PERIOD})(?!\w)", re.I)
_SEPARATOR = re.compile(r"\s*(?:[:,=]|\((?![$£€¥]))?\s*(?:(?:is|was|of|at|on|every)\s+)?", re.I)
_CLAUSES = re.compile(r";|(?<!\s)[.!?](?:\s|$)")
_LINKS = re.compile(r"\[\[.*?\]\]|\]\([^)]*\)|https?://\S+")
_NEGATED = re.compile(
    r"(?:n['’]t|\b(?:no(?! more will\b)|not|never|unconfirmed|disputed|contested|conflict(?:ing)?|unpaid|pending|"
    r"unverified|denied|rejected|void(?:ed)?|withdrawn|reversed|cancelled|canceled|if|conditional|would have|will pay|plan to pay|only after))\b", re.I,
)
_STALE = re.compile(r"\b(?:superseded|obsolete|outdated|expired|previously|formerly|replaced|stale|deprecated)\b", re.I)
_DIVIDER = re.compile(r":?-+:?")
_TIME_HEADER = re.compile(r"date|as of|period|year|month|quarter|service period", re.I)
_EVENT = {
    "paid": "payment", "payment": "payment",
    "billed": "billing", "billing": "billing",
    "invoiced": "invoice", "invoice": "invoice",
    "issued": "issue", "shipped": "shipment",
}
_EVENT_DATES = {f"{label} date": event for label, event in _EVENT.items()}
_NOTES_HEADER = re.compile(r"status|notes?|details?|payment", re.I)
_DATED_NOTE = re.compile(rf"(?:paid|billed|issued|shipped|dated|as of)(?: on)? +({PERIOD})(?![\w/-])", re.I)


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


def _anchor(label: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(label)}(?!\w)", re.I)


def _current(text: str, historical: bool) -> bool:
    if _NEGATED.search(text):
        raise ValueError("disputed, conditional or negated passage")
    return historical or not _STALE.search(text)


def _period(left: str, right: str) -> tuple[str, str, str]:
    """Consume just the date attached to this field, never a nearby event's date."""
    before, after = _BEFORE.search(left), _AFTER.match(right)
    if before and after:
        raise ValueError("multiple time qualifiers")
    if before:
        prefix = left[:before.start()]
        if re.search(rf"\b{PERIOD}\s*(?:,|and|or|to|through|until|[-–—])\s*$", prefix, re.I):
            raise ValueError("multiple time qualifiers")
        return before[1], prefix, right
    if after:
        tail = right[after.end():]
        if re.match(rf"\s*(?:,|and|or|to|through|until|[-–—])\s*{PERIOD}\b", tail, re.I):
            raise ValueError("multiple time qualifiers")
        return after[1], left, tail
    return "", left, right


def _events(clause: str) -> list[str]:
    """Split explicit event pairs. Bare lists and arithmetic stay together."""
    # Parenthesized platform architectures describe a version, not another amount.
    clause = re.sub(r"(?<=\+) *\((?!or )[A-Za-z][A-Za-z0-9 /]*\)(?=,|$)", "", clause)
    return re.split(
        r", +(?=(?:paid|billed|charged|refunded|offered|sold|refreshed|updated|totall?ing|for up to)\b)"
        r"|(?<=\+), +(?=(?:and +)?[A-Za-z])"
        r"| +(?=(?:reports?|leaves) +[$£€¥]|for up to |(?:refreshed|updated) every |with (?:backing|support) from )"
        r"|(?<=offered) +and +(?=[$£€¥])"
        r"| +(?=across +\d|into +(?:the +)?top +\d)"
        r"| +(?=\(\d+ +\w+ +types\b)", clause, flags=re.I,
    )


def _count_context(
    amount: str, label: re.Match[str], left: str, right: str, parenthesized: bool,
) -> tuple[str, str]:
    """Isolate an explicitly named count, preserving other amounts and operators."""
    if not re.fullmatch(r"[≈~]?\d[\d,]* +[a-z][a-z -]+s", amount, re.I):
        return left, right
    if (re.fullmatch(r"(?:\w+ +){1,3}(?:needs?|requires?)", label[0], re.I)
            and re.search(r"(?:^|, +)\d[\d,]*$", left)
            and re.fullmatch(r" +by +day +\d+(?: +\([≈~]?\d+ per [a-z ]+(?:: [^()$£€¥]*)?\))?", right, re.I)):
        return "", ""
    # An example list can contain a slash without being a compound rate.
    examples = r" +\([a-zA-Z][^()\d$£€¥%+*=]*[, ][^()\d$£€¥%+*=]*\)"
    if re.match(examples + r" +or +\w+ +\w+ +\([^()$£€¥]+\)", right):
        right = ""
    right = re.sub(examples, "", right)
    if parenthesized and re.match(r": +\d+ +(?:[A-Za-z]+/|(?:for|of) +)", right):
        right = ""
        if re.fullmatch(r"[A-Za-z -]+ +\+ +[A-Za-z -]+", left):
            left = ""
    # A complete noun phrase can follow other labelled counts, never a bare number.
    if re.search(r"[a-z]{3,},\s*$", left, re.I) and label.end() == len(label.string):
        left = ""
    return left, right


def _prose(
    clause: str, anchor: re.Pattern[str], subject: str, period: str, historical: bool, *, fixed: bool,
) -> Iterator[str]:
    clause = re.sub(r"^[-*] +(?=[A-Za-z])", "", clause.strip())
    # A subject before a labelled pair governs both events, but not the next sentence.
    if subject:
        scope = _anchor(subject).search(clause)
        if not scope or clause[:scope.start()].strip(" -*").casefold() not in {"", "the"}:
            return
        clause = clause[scope.end():]
    events = _events(clause)
    for index, event in enumerate(events):
        if subject and index:
            # Only a directly attributed event can lend its subject to a later verb.
            prior = QUANTITY.sub("#", events[index - 1]).strip()
            if not re.fullmatch(r"(?:(?:billed|paid|charged|refunded|offered|sold) +#|(?:reported +)?# +(?:offered|sold))", prior, re.I):
                break
        # Formatting can share a line with a label. Keep operator signs intact.
        event = re.sub(r"\*([A-Za-z][^*\d$£€¥]+)\*", r"\1", event)
        labels = list(anchor.finditer(event))
        for label in labels:
            left, right = event[:label.start()].rstrip(), event[label.end():]
            separator = _SEPARATOR.match(right)
            following = QUANTITY.match(right, separator.end()) if separator else None
            embedded = next((
                m for m in QUANTITY.finditer(event)
                if m.start() < label.start() and label.end() <= m.end()
            ), None)
            if embedded:
                amount = embedded[0]
                left, right = event[:embedded.start()], event[embedded.end():]
            elif following is None or (separator and separator[0].strip().casefold() == "on"):
                # A noun after an amount can be followed by its event date.
                previous = next((m for m in QUANTITY.finditer(left) if m.end() == len(left)), None)
                if previous:
                    amount = previous[0]
                    left = left[:previous.start()]
                elif following:
                    amount, right = following[0], right[following.end():]
                else:
                    continue
            else:
                amount, right = following[0], right[following.end():]
            stamp, left, right = _period(left, right)
            if not period_matches(stamp, period):
                continue
            if len(labels) > 1:
                raise ValueError("repeated field")
            if subject and left.strip(" :,(") and not re.fullmatch(
                r"(?:(?:reported|was|is|has|had|on|at|in)\s*)+", left.strip(), re.I,
            ):
                continue
            if not _current(clause, historical):
                continue
            left, right = _count_context(amount, label, left, right, bool(separator and "(" in separator[0]))
            # An explicit annual salary and its payout schedule are different quantities.
            if (not fixed and re.fullmatch(r"annual (?:base )?(?:pay|salary|compensation)", label[0], re.I)
                    and re.fullmatch(r" +paid (?:twice )?(?:monthly|weekly|biweekly|semimonthly)", right, re.I)):
                right = ""
            check_remainder(left, right, amount)
            if fixed and (len(events) != 1 or left.strip(" :") or right.strip()):
                raise ValueError("calculation needs an unqualified field and amount")
            yield amount


def _cells(line: str) -> list[str]:
    return [s.strip().replace(r"\|", "|") for s in re.split(r"(?<!\\)\|", line.removeprefix("|").removesuffix("|"))]


def _table_value(cell: str, value: str, field: str) -> str | None:
    # A paired heading can record the same amount twice. Different amounts
    # need a separate label, even if one matches the proposal exactly.
    if " / " in field and " / " in cell:
        first, _, second = cell.partition(" / ")
        if QUANTITY.fullmatch(first) and re.fullmatch(rf"{re.escape(first)}(?:, +status +(?i:paid|confirmed))?", second):
            return first
    if multiple := measured_list(cell, value):
        return multiple
    cell = re.sub(rf"^{re.escape(field)}(?:\s*[:=]\s*|\s+)", "", cell, count=1, flags=re.I)
    match = QUANTITY.match(cell)
    if not match:
        if QUANTITY.search(cell):
            raise ValueError("cannot isolate a quantity in another matching row")
        return None
    suffix = cell[match.end():]
    if not (STAMP.fullmatch(match[0]) and re.fullmatch(r"(?:,| +at) +(?:1[0-2]|0?[1-9]):[0-5]\d +[AP]M", suffix, re.I)):
        check_remainder("", suffix, match[0])
    return match[0]


_SUBJECT_HEADER = re.compile(r"item|line|name|subject|project|event|customer|description|category|product|plan|service", re.I)


def _cell_prose(
    cells: list[str], headers: list[str], field: str, subject: str, period: str, historical: bool,
) -> Iterator[str]:
    """Scope a prose label to a single cell and the requested row or column."""
    anchor = _anchor(field)
    for j, cell in enumerate(cells):
        if not anchor.search(cell) or not QUANTITY.search(cell):
            continue
        if subject and subject.casefold() not in (cells[0].casefold(), headers[j].casefold() if headers else ""):
            continue
        status = " ".join(c for h, c in zip(headers, cells, strict=False) if _NOTES_HEADER.fullmatch(h))
        if not headers:
            status = " ".join(cells)
        if not _current(status, historical):
            continue
        for clause in _CLAUSES.split(cell):
            yield from _prose(clause, anchor, "", period, historical, fixed=False)


def _selected_event(header: str, field: str) -> str:
    """Date metadata qualifies the selected column, never an incidental word in a name."""
    if not header or header.casefold() in {"amount", "value", "total"}:
        header = field
    label = re.fullmatch(r"(?:(?:amount|total) +)?(\w+)(?: +(?:amount|total))?", header, re.I)
    return _EVENT.get(label[1].casefold(), "") if label else ""


def _require_fixed_cell(cells: list[str], headers: list[str], selected: int, amount: str) -> None:
    """A qualifier anywhere in a row can change the amount. Other price headings do not."""
    title = headers[selected] if headers else ""
    if cells[selected] != amount or MONEY_QUALIFIER.search(title) or any(MONEY_QUALIFIER.search(c) for c in cells):
        raise ValueError("calculation needs a standalone amount in an unqualified row")
    total = re.fullmatch(r"(?:line(?: item)? )?total", title, re.I)
    for index, cell in enumerate(cells):
        heading = headers[index] if headers else ""
        if total and index != selected:
            # A separate numeric rate or cost category describes the line, not its payment schedule.
            if heading.casefold() == "rate" and (FIXED_MONEY.fullmatch(cell) or re.fullmatch(r"\d+(?:\.\d+)?", cell)):
                continue
            if heading.casefold() == "type" and re.fullmatch(r"labou?r|services?|goods|materials?|parts?|supplies|equipment", cell, re.I):
                continue
        if re.fullmatch(r"frequency|cadence|basis|rate|type", heading, re.I):
            if not re.fullmatch(r"fixed|one[- ](?:time|off)|once", cell, re.I):
                raise ValueError("calculation needs a fixed or one-time amount")
        if index != selected and cell and (_NOTES_HEADER.fullmatch(heading) or (not headers and index)):
            if not re.fullmatch(r"paid|confirmed|complete|settled|billed|charged", cell, re.I):
                raise ValueError("review notes before using this amount")


def _row(
    cells: list[str], headers: list[str], field: str, subject: str, period: str,
    historical: bool, value: str, *, fixed: bool,
) -> Iterator[str]:
    """Select a single intersection before reading values. Never search across a row."""
    if len(cells) < 2 or (headers and len(headers) != len(cells)):
        return
    row, rest = cells[0], cells[1:]
    row_stamp = STAMP.search(row)
    row_name = row[:row_stamp.start()].rstrip(" ,(") if row_stamp else row
    names = {row.casefold(), row_name.casefold()}
    names.update(c.casefold() for h, c in zip(headers, cells, strict=False) if _SUBJECT_HEADER.fullmatch(h))
    columns = [j for j, name in enumerate(headers) if name.casefold() == field.casefold()]
    if columns:
        if subject and subject.casefold() not in names:
            return
    elif field.casefold() in names:
        if subject:
            columns = [j for j, name in enumerate(headers) if name.casefold() == subject.casefold()]
        elif len(rest) == 1:
            columns = [1]
        elif headers:
            columns = [
                j for j, name in enumerate(headers) if j and
                (re.fullmatch(r"value|amount|total|cost|price|details?", name, re.I) or STAMP.fullmatch(name))
            ]
        elif len(rest) == 2 and _DATED_NOTE.match(rest[-1]):
            columns = [1]
    if not columns:
        for amount in _cell_prose(cells, headers, field, subject, period, historical):
            if fixed:
                raise ValueError("calculation needs a standalone table amount")
            yield amount
        return
    if row_stamp and row[row_stamp.end():].strip(" )"):
        # A single leading month can be part of an exact name such as "July dues".
        named = row.casefold() in {field.casefold(), subject.casefold()}
        if not named or row_stamp.start() or not row_stamp[0].isalpha() or STAMP.search(row, row_stamp.end()):
            raise ValueError("ambiguous date in the row label")
        row_stamp = None
    if len(columns) > 1 and not all(STAMP.fullmatch(headers[j]) for j in columns):
        raise ValueError("ambiguous table heading")
    for j in columns:
        selected = _selected_event(headers[j] if headers else "", field)
        stamps = [row_stamp[0]] if row_stamp and j and not (headers and headers[0].casefold() in _EVENT_DATES) else []
        if headers and STAMP.fullmatch(headers[j]):
            stamps.append(headers[j])
        for k, cell in enumerate(cells):
            heading = headers[k] if headers else ""
            if k == j or (k == 0 and heading.casefold() not in _EVENT_DATES):
                continue
            event = _EVENT_DATES.get(heading.casefold())
            if event and event != selected:
                continue
            if event or _TIME_HEADER.fullmatch(heading):
                if cell and not STAMP.fullmatch(cell):
                    raise ValueError("unclear row date")
                stamps.append(cell)
            elif (not headers or _NOTES_HEADER.fullmatch(headers[k])) and (note := _DATED_NOTE.match(cell)):
                noted_event = _EVENT.get(note[0].split()[0].casefold())
                if noted_event and selected != noted_event:
                    if selected:
                        raise ValueError("different event date")
                    if headers and any(_selected_event(h, "") for h in headers):
                        continue
                residual = re.sub(r"\b(?:invoice|receipt|order) *#?\d+\b", "", cell[note.end():], flags=re.I)
                check_remainder("", residual.rstrip("."))
                stamps.append(note[1])
        if len(set(stamps)) > 1:
            raise ValueError("multiple row dates")
        if not period_matches(stamps[0] if stamps else "", period):
            continue
        if not _current(" | ".join([*cells, headers[j] if headers else ""]), historical):
            continue
        result = _table_value(cells[j], value, field)
        if result:
            if fixed:
                _require_fixed_cell(cells, headers, j, result)
            yield result


def check_fact(
    root: Path, page: str, field: str, value: str, *, period: str = "", historical: bool = False, subject: str = "",
    fixed: bool = False,
) -> str:
    """Return a cited passage for a literal with an unambiguous subject, field and period."""
    if not field.strip() or not QUANTITY.fullmatch(value) or not valid_dates(value):
        raise ValueError("use an exact label and a complete recorded quantity or date")
    if (period and not STAMP.fullmatch(period)) or (subject and not subject.strip()):
        raise ValueError("use an explicit subject and a complete period")
    if fixed and (not FIXED_MONEY.fullmatch(value) or MONEY_QUALIFIER.search(f"{subject} {field}")):
        raise ValueError("calculation requires fixed money, without estimates, limits or rates")
    parsed = _read_page(root, page, historical)
    anchor = _anchor(field)
    matches: dict[str, tuple[int, str]] = {}
    views = parsed.evidentiary_line_views()
    lines = {
        i: _LINKS.sub(" ", visible).replace("\0", " ").replace("**", "").strip()
        for i, _, visible in views
    }
    headers: list[str] = []
    previous = 0
    header_quote = ""
    for i, _, visible in views:
        line = lines[i]
        if previous != i - 1 or "|" not in line:
            headers = []
        previous = i
        if "~~" in line:
            continue
        quote = visible.replace("\0", " ").strip()
        if "|" in line:
            cells = _cells(line)
            if all(_DIVIDER.fullmatch(cell) for cell in cells):
                continue
            below = _cells(lines.get(i + 1, ""))
            if len(below) == len(cells) and all(_DIVIDER.fullmatch(cell) for cell in below):
                headers, header_quote = cells, f"\n  {page}:{i} {quote}"
                continue
            for amount in _row(cells, headers, field, subject, period, historical, value, fixed=fixed):
                matches.setdefault(amount, (i, quote + (header_quote if headers else "")))
        else:
            for clause in _CLAUSES.split(line):
                for amount in _prose(clause, anchor, subject, period, historical, fixed=fixed):
                    if fixed and MONEY_QUALIFIER.search(line):
                        raise ValueError("qualified amount cannot enter an exact total")
                    matches.setdefault(amount, (i, quote))
    if len(matches) > 1:
        raise ValueError("conflicting values, narrow the label, subject or period")
    if value not in matches:
        raise ValueError("no matching subject, field, value and period in one passage")
    lineno, quote = matches[value]
    status = "historical" if historical else "literal"
    return f"{page}:{lineno} [{status}] {value}\n  {quote}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--page", required=True)
    parser.add_argument("--field", required=True)
    parser.add_argument("--value", required=True)
    parser.add_argument("--subject", default="")
    parser.add_argument("--period", default="")
    parser.add_argument("--historical", action="store_true")
    args = parser.parse_args()
    try:
        print(check_fact(
            args.repo_root, args.page, args.field, args.value, period=args.period, historical=args.historical, subject=args.subject,
        ))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
