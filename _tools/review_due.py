#!/usr/bin/env python3
"""List wiki pages whose dated prediction or decision is due for outcome review."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

from _wiki_parse import FrontmatterError, get_entity_pages, split_frontmatter

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_iso_date(raw: str) -> date | None:
    """Parse strict YYYY-MM-DD date string or return None."""
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        val = val[1:-1].strip()
    if not DATE_RE.fullmatch(val):
        return None
    try:
        return date.fromisoformat(val)
    except ValueError:
        return None


def parse_review_by(fm: dict[str, str] | None) -> tuple[date | None, str | None]:
    """Return (parsed_date, invalid_raw_value); both None when not enrolled."""
    if not fm or "review_by" not in fm:
        return None, None
    val = fm["review_by"].strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        val = val[1:-1].strip()
    if not val:
        return None, None
    parsed = parse_iso_date(val)
    return (parsed, None) if parsed is not None else (None, val)


def iso_date_arg(value: str) -> date:
    parsed = parse_iso_date(value)
    if parsed is None:
        raise argparse.ArgumentTypeError(f"{value!r} is not a valid YYYY-MM-DD date")
    return parsed


def collect_due_reviews(
    root: Path, today: date
) -> tuple[list[tuple[int, str, str]], list[tuple[str, str]]]:
    due: list[tuple[int, str, str]] = []
    bad: list[tuple[str, str]] = []
    for p in get_entity_pages(root):
        try:
            fm, _ = split_frontmatter(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, FrontmatterError):
            continue
        review_by, invalid_val = parse_review_by(fm)
        rel = str(p.relative_to(root))
        if invalid_val is not None:
            bad.append((rel, invalid_val))
        elif review_by is not None and review_by <= today:
            due.append(((today - review_by).days, rel, review_by.isoformat()))
    due.sort(reverse=True)
    return due, bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="List pages due for outcome review.")
    ap.add_argument("--root", default="wiki", help="Wiki root to scan.")
    ap.add_argument("--today", type=iso_date_arg, default=None, help="Override today (YYYY-MM-DD).")
    args = ap.parse_args(argv)
    today = args.today or date.today()
    due, bad = collect_due_reviews(Path(args.root), today)
    print(f"Outcome review due as of {today.isoformat()}: {len(due)} page(s)")
    for overdue, rel, val in due:
        print(f"  {rel}  (review_by {val}, {overdue} day(s) overdue)")
    if bad:
        print(f"Invalid review_by values (lint also flags these): {len(bad)}")
        for rel, val in bad:
            print(f"  {rel}: '{val}'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
