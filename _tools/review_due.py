#!/usr/bin/env python3
"""List wiki pages whose dated prediction or decision is due for outcome review.

A page opts into the grading loop by adding `review_by: YYYY-MM-DD` to its
frontmatter. This surfaces every page whose review_by is on or before today, so
the highest-stakes predictions and decisions get graded against what actually
happened instead of standing on self-assessed confidence forever.

The script is deterministic and surfaces only: recording the realized outcome
and adjusting confidence is a human judgment, performed via
workflows/maintenance/review.md, which then advances or clears review_by so the
page leaves this list until its next checkpoint. Lint validates the date format;
this report is informational and always exits 0.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

from _wiki_parse import FrontmatterError, get_entity_pages, split_frontmatter


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_review_by(fm: dict[str, str] | None) -> tuple[date | None, str | None]:
    """Parse review_by from parsed frontmatter.

    Returns (parsed_date, invalid_raw_value). Both are None if not enrolled.
    """
    if not fm or "review_by" not in fm:
        return None, None
    val = fm["review_by"].strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        val = val[1:-1].strip()
    if not val:
        return None, None  # bare 'review_by:' means not enrolled; lint skips it too
    if not DATE_RE.match(val):
        return None, val
    try:
        return date.fromisoformat(val), None
    except ValueError:  # shape-valid but impossible date, e.g. 2026-13-99
        return None, val


def iso_date_arg(value: str) -> date:
    """Argparse converter for clean usage errors on malformed --today."""
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a valid YYYY-MM-DD date"
        ) from exc


def collect_due_reviews(
    root: Path,
    today: date,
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
            continue
        if review_by is not None and review_by <= today:
            due.append(((today - review_by).days, rel, review_by.isoformat()))
    due.sort(reverse=True)
    return due, bad


def main() -> int:
    ap = argparse.ArgumentParser(description="List pages due for outcome review.")
    ap.add_argument("--root", default="wiki", help="Wiki root to scan.")
    ap.add_argument("--today", type=iso_date_arg, default=None,
                    help="Override today (YYYY-MM-DD), for tests.")
    args = ap.parse_args()
    today = args.today or date.today()

    due, bad = collect_due_reviews(Path(args.root), today)
    print(f"Outcome review due as of {today.isoformat()}: {len(due)} page(s)")
    for overdue, rel, val in due:
        print(f"  {rel}  (review_by {val}, {overdue} day(s) overdue)")
    if bad:
        print(f"Invalid review_by values (lint also flags these): {len(bad)}")
        for rel, val in bad:
            print(f"  {rel}: '{val}'")
    return 0  # informational: a review backlog is not a failure


__all__ = ["DATE_RE", "collect_due_reviews", "parse_review_by"]


if __name__ == "__main__":
    sys.exit(main())
