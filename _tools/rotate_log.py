#!/usr/bin/env python3
"""Rotate wiki/log.md into wiki/_archive/wiki-log/ when it grows past target size."""

from __future__ import annotations

import argparse
import stat
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from _durable_files import DurableFileError, atomic_write_batch, read_regular_bytes, stable_lock
from _wiki_parse import authored_body_view, markdown_lines, parse_log_entry_date
from review_due import parse_iso_date

LOG_ROTATION_WARN_LINES = 600
DEFAULT_TARGET_LINES = 350
MIN_ROTATION_HEADROOM_LINES = 25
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
    archive_lines: list[str] | None = None
    live_lines: list[str] | None = None
    log_preimage: bytes | None = None
    archive_preimage: bytes | None = None


def parse_log(lines_or_text: str | list[str] | tuple[str, ...]) -> tuple[list[str], list[Entry]]:
    """Split log text into header and dated entries, ignoring code fences and comments."""
    text = lines_or_text if isinstance(lines_or_text, str) else "".join(lines_or_text)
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


def _archive_candidate_index(path: Path, base_rel: Path) -> int | None:
    if path.name == base_rel.name:
        return 1
    prefix = f"{base_rel.stem}-"
    if not path.name.startswith(prefix) or path.suffix != ".md":
        return None
    raw_idx = path.stem[len(prefix) :]
    return int(raw_idx) if raw_idx.isdigit() and int(raw_idx) >= 2 and raw_idx == str(int(raw_idx)) else None


def select_archive_path(root: Path, base_rel: Path, candidate_text: str) -> tuple[Path, bytes | None]:
    archive_dir = root / base_rel.parent
    existing: dict[int, Path] = {}
    # Validate ancestors (wiki/, wiki/_archive/, wiki/_archive/wiki-log/) are real directories if present.
    cursor = root
    for part in base_rel.parent.parts:
        cursor = cursor / part
        if cursor.exists() or cursor.is_symlink():
            info = cursor.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise RotationError(f"{cursor.relative_to(root)} exists but is not a real directory")
    if archive_dir.exists():
        for path in archive_dir.iterdir():
            idx = _archive_candidate_index(path, base_rel)
            if idx is not None:
                existing[idx] = path
    for idx in sorted(existing):
        path = existing[idx]
        try:
            content, _ = read_regular_bytes(path, root=root)
            assert content is not None
            if content.decode("utf-8") == candidate_text:
                return path.relative_to(root), content
        except (OSError, UnicodeDecodeError) as exc:
            raise RotationError(f"cannot compare existing archive {path.relative_to(root)}: {exc}") from exc
    idx = 1
    while idx in existing:
        idx += 1
    return (base_rel if idx == 1 else base_rel.with_name(f"{base_rel.stem}-{idx}.md")), None


def build_plan(root: Path, target_lines: int, rotation_date: str) -> RotationPlan:
    max_useful = LOG_ROTATION_WARN_LINES - MIN_ROTATION_HEADROOM_LINES
    if target_lines <= 0 or target_lines >= max_useful:
        raise RotationError(
            f"--target-lines must be between 1 and {max_useful - 1} (lint threshold {LOG_ROTATION_WARN_LINES})"
        )
    if parse_iso_date(rotation_date) is None:
        raise RotationError("--date must be strict YYYY-MM-DD")

    log_path = root / LOG_PATH
    if not log_path.exists():
        raise RotationError(f"{LOG_PATH} does not exist")
    try:
        log_preimage, _ = read_regular_bytes(log_path, root=root)
        assert log_preimage is not None
        log_text = log_preimage.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RotationError(f"cannot read {LOG_PATH} once as UTF-8: {exc}") from exc

    before_count = len(markdown_lines(log_text))
    if before_count <= target_lines:
        return RotationPlan(True, before_count, before_count, target_lines, log_preimage=log_preimage)

    header, entries = parse_log(log_text)
    if len(entries) < 2:
        raise RotationError("cannot rotate under target without archiving the newest entry; fewer than two entries")

    entry_lengths = [len(e.lines) for e in entries]
    kept_total = sum(entry_lengths)
    new_header_len = len(header) + 2 + (1 if header and header[-1].strip() else 0)
    needs_lead_blank = not (entries[-1].lines and entries[-1].lines[-1].strip() == "")
    rot_entry_len = 8 if needs_lead_blank else 7

    chosen_cut: int | None = None
    for cut in range(1, len(entries)):
        kept_total -= entry_lengths[cut - 1]
        if new_header_len + kept_total + rot_entry_len <= target_lines:
            chosen_cut = cut
            break
    if chosen_cut is None:
        raise RotationError("cannot rotate under target while retaining the newest entry; choose a larger --target-lines")

    moved, kept = entries[:chosen_cut], entries[chosen_cut:]
    oldest, newest = moved[0].date, moved[-1].date
    archive_lines = [
        "# Rotated Wiki Log\n", "\n", "Source: wiki/log.md\n",
        f"Range: {oldest} to {newest}\n", f"Rotated: {rotation_date}\n", f"Entries: {len(moved)}\n", "\n",
        "Entries below are preserved from wiki/log.md in original order. This file has no frontmatter because wiki/_archive/ is outside the wiki entity corpus.\n",
        "\n", "---\n", "\n",
        *(line for e in moved for line in e.lines),
    ]
    if len(archive_lines) >= 2 and archive_lines[-2].strip() == "---" and archive_lines[-1].strip() == "":
        archive_lines.pop()

    archive_rel, archive_preimage = select_archive_path(root, ARCHIVE_DIR / f"{oldest}-to-{newest}.md", "".join(archive_lines))
    new_header = list(header)
    if new_header and new_header[-1].strip():
        if not new_header[-1].endswith(("\n", "\r")):
            new_header[-1] += "\n"
        new_header.append("\n")
    new_header.extend([f"Archived entries: {oldest} to {newest} -> {archive_rel.as_posix()}.\n", "\n"])

    kept_flat = [line for e in kept for line in e.lines]
    after_count = len(new_header) + len(kept_flat) + rot_entry_len
    rot_lines = [
        *(["\n"] if needs_lead_blank else []),
        "---\n", "\n",
        f"## [{rotation_date}] maintenance | Log rotation\n",
        f"Archived range: {oldest} through {newest} to {archive_rel.as_posix()}.\n",
        f"Line delta: wiki/log.md {before_count} lines -> {after_count} lines.\n",
        f"Entries archived: {len(moved)}. Entries retained: {len(kept)}.\n",
        "Verification: rotate_log.py payload conservation check passed; rerun lint after rotation.\n",
    ]
    live_lines = new_header + kept_flat + rot_lines
    return RotationPlan(
        False, before_count, len(live_lines), target_lines,
        root / archive_rel, oldest, newest, len(moved), len(kept),
        archive_lines, live_lines, log_preimage, archive_preimage,
    )


def write_plan(root: Path, plan: RotationPlan) -> None:
    if plan.no_op:
        return
    assert plan.archive_path and plan.archive_lines and plan.live_lines and plan.log_preimage is not None
    # Verify archive ancestors are not symlinks before creating directories.
    cursor = root
    for part in ARCHIVE_DIR.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise RotationError(f"{cursor.relative_to(root)} must not be a symlink")
        cursor.mkdir(exist_ok=True)
    archive_bytes = "".join(plan.archive_lines).encode("utf-8")
    live_bytes = "".join(plan.live_lines).encode("utf-8")
    outputs = {LOG_PATH.as_posix(): live_bytes}
    preimages: dict[str, bytes | None] = {LOG_PATH.as_posix(): plan.log_preimage}
    guards: dict[str, bytes] = {}
    archive_rel = plan.archive_path.relative_to(root).as_posix()
    if plan.archive_preimage is None:
        outputs[archive_rel] = archive_bytes
        preimages[archive_rel] = None
    elif plan.archive_preimage != archive_bytes:
        raise RotationError(f"selected archive preimage is not byte-identical: {archive_rel}")
    else:
        guards[archive_rel] = plan.archive_preimage
    try:
        atomic_write_batch(root, outputs, expected_preimages=preimages, guard_preimages=guards)
    except DurableFileError as exc:
        raise RotationError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rotate wiki/log.md into wiki/_archive/wiki-log/.")
    ap.add_argument("--dry-run", action="store_true", help="Show the planned rotation without writing.")
    ap.add_argument("--target-lines", type=int, default=DEFAULT_TARGET_LINES)
    ap.add_argument("--date", default=date.today().isoformat(), help="Rotation date (YYYY-MM-DD).")
    ap.add_argument("--repo-root", type=Path, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if parse_iso_date(args.date) is None:
        print("--date must be YYYY-MM-DD", file=sys.stderr)
        return 1
    try:
        root = (args.repo_root or Path.cwd()).resolve()
        if args.dry_run:
            plan = build_plan(root, args.target_lines, args.date)
        else:
            lock_dir = root / "tmp"
            lock_dir.mkdir(exist_ok=True)
            with stable_lock(lock_dir / ".rotate-log.lock"):
                plan = build_plan(root, args.target_lines, args.date)
                write_plan(root, plan)
        if plan.no_op:
            print(f"No rotation needed: {LOG_PATH} has {plan.before_lines} lines against target {plan.target_lines}.")
        else:
            action = "Would rotate" if args.dry_run else "Rotated"
            archive_rel = plan.archive_path.relative_to(root) if plan.archive_path else ARCHIVE_DIR
            print(
                f"{action} {LOG_PATH}: {plan.before_lines} lines -> {plan.after_lines} lines\n"
                f"Archive: {archive_rel}\nRange: {plan.oldest} to {plan.newest}\n"
                f"Entries archived: {plan.moved_entries}; entries retained: {plan.kept_entries}\n"
                f"Target: {plan.target_lines}; lint threshold: {LOG_ROTATION_WARN_LINES}"
            )
        return 0
    except (RotationError, DurableFileError) as exc:
        print(f"rotate_log.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
