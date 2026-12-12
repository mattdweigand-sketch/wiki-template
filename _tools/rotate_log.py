#!/usr/bin/env python3
"""Rotate wiki/log.md into wiki/_archive/wiki-log/ when it grows past target size."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from _fs import atomic_write_bytes
from _wiki_parse import authored_body_view, markdown_lines, parse_log_entry_date
from review_due import parse_iso_date

LOG_ROTATION_WARN_LINES = 600
DEFAULT_TARGET_LINES = 350
MIN_HEADROOM = 25
LOG_PATH = Path("wiki/log.md")
ARCHIVE_DIR = Path("wiki/_archive/wiki-log")


class RotationError(Exception):
    """A planned rotation would be unsafe or useless."""


@dataclass(frozen=True)
class Entry:
    date: str
    lines: list[str]


@dataclass(frozen=True)
class RotationPlan:
    no_op: bool
    before_lines: int
    after_lines: int
    target_lines: int
    archive_path: Path | None = None
    oldest: str = ""
    newest: str = ""
    moved_entries: int = 0
    kept_entries: int = 0
    archive_text: str = ""
    live_text: str = ""


def parse_log(text: str) -> tuple[list[str], list[Entry]]:
    raw_lines = markdown_lines(text)
    masked_lines = markdown_lines(authored_body_view(text))
    starts = [i for i, ml in enumerate(masked_lines) if parse_log_entry_date(ml) is not None]
    if not starts:
        raise RotationError("wiki/log.md has no recognized log entry headers")
    entries: list[Entry] = []
    for pos, start in enumerate(starts):
        end = starts[pos + 1] if pos + 1 < len(starts) else len(raw_lines)
        el = list(raw_lines[start:end])
        if el and not el[-1].endswith(("\n", "\r")):
            el[-1] += "\n"
        ed = parse_log_entry_date(masked_lines[start])
        assert ed is not None
        entries.append(Entry(ed, el))
    return raw_lines[: starts[0]], entries


def _pick_archive_path(root: Path, base_rel: Path, candidate_text: str) -> Path:
    idx = 1
    while True:
        rel = base_rel if idx == 1 else base_rel.with_name(f"{base_rel.stem}-{idx}.md")
        full = root / rel
        if not full.exists():
            return rel
        if full.is_file() and full.read_text(encoding="utf-8") == candidate_text:
            return rel
        idx += 1


def build_plan(root: Path, target_lines: int, rotation_date: str) -> RotationPlan:
    max_useful = LOG_ROTATION_WARN_LINES - MIN_HEADROOM
    if not 1 <= target_lines < max_useful:
        raise RotationError(f"--target-lines must be 1..{max_useful - 1}")
    if parse_iso_date(rotation_date) is None:
        raise RotationError("--date must be YYYY-MM-DD")
    log_path = root / LOG_PATH
    if not log_path.is_file():
        raise RotationError(f"{LOG_PATH} does not exist")
    log_text = log_path.read_text(encoding="utf-8")
    before_count = len(markdown_lines(log_text))
    if before_count <= target_lines:
        return RotationPlan(True, before_count, before_count, target_lines)

    header, entries = parse_log(log_text)
    if len(entries) < 2:
        raise RotationError("fewer than two entries; cannot rotate while retaining newest")
    entry_lengths = [len(e.lines) for e in entries]
    kept_total = sum(entry_lengths)
    new_header_len = len(header) + 2 + (1 if header and header[-1].strip() else 0)
    needs_blank = not (entries[-1].lines and entries[-1].lines[-1].strip() == "")
    rot_entry_len = 8 if needs_blank else 7

    chosen_cut: int | None = None
    for cut in range(1, len(entries)):
        kept_total -= entry_lengths[cut - 1]
        if new_header_len + kept_total + rot_entry_len <= target_lines:
            chosen_cut = cut
            break
    if chosen_cut is None:
        raise RotationError("cannot rotate under target while retaining newest entry; raise --target-lines")

    moved, kept = entries[:chosen_cut], entries[chosen_cut:]
    oldest, newest = moved[0].date, moved[-1].date
    archive_lines = [
        "# Rotated Wiki Log\n", "\n", "Source: wiki/log.md\n",
        f"Range: {oldest} to {newest}\n", f"Rotated: {rotation_date}\n", f"Entries: {len(moved)}\n", "\n",
        "Entries below are preserved from wiki/log.md in original order.\n",
        "\n", "---\n", "\n",
        *(line for e in moved for line in e.lines),
    ]
    if len(archive_lines) >= 2 and archive_lines[-2].strip() == "---" and archive_lines[-1].strip() == "":
        archive_lines.pop()
    archive_text = "".join(archive_lines)
    archive_rel = _pick_archive_path(root, ARCHIVE_DIR / f"{oldest}-to-{newest}.md", archive_text)

    new_header = list(header)
    if new_header and new_header[-1].strip():
        if not new_header[-1].endswith(("\n", "\r")):
            new_header[-1] += "\n"
        new_header.append("\n")
    new_header.extend([f"Archived entries: {oldest} to {newest} -> {archive_rel.as_posix()}.\n", "\n"])

    kept_flat = [line for e in kept for line in e.lines]
    after_count = len(new_header) + len(kept_flat) + rot_entry_len
    rot_lines = [
        *(["\n"] if needs_blank else []),
        "---\n", "\n",
        f"## [{rotation_date}] maintenance | Log rotation\n",
        f"Archived range: {oldest} through {newest} to {archive_rel.as_posix()}.\n",
        f"Line delta: wiki/log.md {before_count} lines -> {after_count} lines.\n",
        f"Entries archived: {len(moved)}. Entries retained: {len(kept)}.\n",
        "Verification: rotate_log.py completed; rerun lint after rotation.\n",
    ]
    live_lines = new_header + kept_flat + rot_lines
    return RotationPlan(
        False, before_count, len(live_lines), target_lines,
        root / archive_rel, oldest, newest, len(moved), len(kept),
        archive_text, "".join(live_lines),
    )


def apply_plan(root: Path, plan: RotationPlan) -> None:
    if plan.no_op:
        return
    assert plan.archive_path is not None
    if not plan.archive_path.exists():
        atomic_write_bytes(plan.archive_path, plan.archive_text.encode("utf-8"), mode=0o644)
    atomic_write_bytes(root / LOG_PATH, plan.live_text.encode("utf-8"), mode=0o644)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--target-lines", type=int, default=DEFAULT_TARGET_LINES)
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--repo-root", type=Path, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        root = (args.repo_root or Path.cwd()).resolve()
        plan = build_plan(root, args.target_lines, args.date)
        if not args.dry_run:
            apply_plan(root, plan)
        if plan.no_op:
            print(f"No rotation needed: {LOG_PATH} has {plan.before_lines} lines (target {plan.target_lines}).")
        else:
            action = "Would rotate" if args.dry_run else "Rotated"
            assert plan.archive_path is not None
            print(f"{action} {LOG_PATH}: {plan.before_lines} -> {plan.after_lines} lines (archive {plan.archive_path.relative_to(root)})")
        return 0
    except (RotationError, OSError) as exc:
        print(f"rotate_log.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
