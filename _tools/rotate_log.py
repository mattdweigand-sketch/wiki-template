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
from wiki_lint_contract import LOG_ROTATION_WARN_LINES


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


def flatten(entries: list[Entry]) -> list[str]:
    out: list[str] = []
    for entry in entries:
        out.extend(entry.lines)
    return out


def parse_log(lines_or_text: str | list[str] | tuple[str, ...]) -> tuple[list[str], list[Entry]]:
    """Split log text into header and dated entries, ignoring code fences and comments."""
    text = lines_or_text if isinstance(lines_or_text, str) else "".join(lines_or_text)
    raw_lines = markdown_lines(text)
    masked_lines = markdown_lines(authored_body_view(text))
    header_indices = [
        i for i, masked_line in enumerate(masked_lines)
        if parse_log_entry_date(masked_line) is not None
    ]
    if not header_indices:
        raise RotationError("wiki/log.md has no recognized log entry headers")

    header = raw_lines[: header_indices[0]]
    entries: list[Entry] = []
    for pos, start in enumerate(header_indices):
        end = header_indices[pos + 1] if pos + 1 < len(header_indices) else len(raw_lines)
        entry_lines = list(raw_lines[start:end])
        if entry_lines and not entry_lines[-1].endswith(("\n", "\r")):
            entry_lines[-1] = entry_lines[-1] + "\n"
        entry_date = parse_log_entry_date(masked_lines[start])
        assert entry_date is not None
        entries.append(Entry(entry_date, entry_lines))
    return header, entries


def archive_header(oldest: str, newest: str, rotation_date: str, moved_entries: int) -> list[str]:
    return [
        "# Rotated Wiki Log\n",
        "\n",
        "Source: wiki/log.md\n",
        f"Range: {oldest} to {newest}\n",
        f"Rotated: {rotation_date}\n",
        f"Entries: {moved_entries}\n",
        "\n",
        "Entries below are preserved from wiki/log.md in original order. This file has no frontmatter because wiki/_archive/ is outside the wiki entity corpus.\n",
        "\n",
        "---\n",
        "\n",
    ]


def trim_terminal_blank_line(lines: list[str]) -> list[str]:
    if len(lines) >= 2 and lines[-2] == "---\n" and lines[-1] == "\n":
        return lines[:-1]
    return lines


def add_archive_pointer(header: list[str], archive_rel: Path, oldest: str, newest: str) -> list[str]:
    out = list(header)
    if out and out[-1].strip():
        if not out[-1].endswith(("\n", "\r")):
            out[-1] = out[-1] + "\n"
        out.append("\n")
    out.append(f"Archived entries: {oldest} to {newest} -> {archive_rel.as_posix()}.\n")
    out.append("\n")
    return out


def rotation_entry(
    *,
    rotation_date: str,
    archive_rel: Path,
    oldest: str,
    newest: str,
    moved_entries: int,
    kept_entries: int,
    before_lines: int,
    after_lines: int,
) -> list[str]:
    return [
        "\n",
        "---\n",
        "\n",
        f"## [{rotation_date}] maintenance | Log rotation\n",
        f"Archived range: {oldest} through {newest} to {archive_rel.as_posix()}.\n",
        f"Line delta: wiki/log.md {before_lines} lines -> {after_lines} lines.\n",
        f"Entries archived: {moved_entries}. Entries retained: {kept_entries}.\n",
        "Verification: rotate_log.py payload conservation check passed; rerun lint after rotation.\n",
    ]


def validate_target(target_lines: int) -> None:
    max_useful = LOG_ROTATION_WARN_LINES - MIN_ROTATION_HEADROOM_LINES
    if target_lines <= 0:
        raise RotationError("--target-lines must be positive")
    if target_lines >= max_useful:
        raise RotationError(
            f"--target-lines must be below {max_useful} so the rotation clears "
            f"the {LOG_ROTATION_WARN_LINES}-line lint threshold with headroom"
        )


def assert_payload_conserved(original: list[Entry], moved: list[Entry], kept: list[Entry]) -> None:
    if flatten(original) != flatten(moved) + flatten(kept):
        raise RotationError("payload conservation failed: original log entries changed")


def _archive_candidate_index(path: Path, base_rel: Path) -> int | None:
    if path.name == base_rel.name:
        return 1
    prefix = f"{base_rel.stem}-"
    if not path.name.startswith(prefix) or path.suffix != ".md":
        return None
    raw_index = path.stem[len(prefix) :]
    if not raw_index.isdigit():
        return None
    index = int(raw_index)
    return index if index >= 2 and raw_index == str(index) else None


def select_archive_path(root: Path, base_rel: Path, candidate_text: str) -> tuple[Path, bytes | None]:
    archive_dir = root / base_rel.parent
    existing: dict[int, Path] = {}
    if archive_dir.exists() or archive_dir.is_symlink():
        directory_info = archive_dir.lstat()
        if stat.S_ISLNK(directory_info.st_mode) or not stat.S_ISDIR(directory_info.st_mode):
            raise RotationError(f"{base_rel.parent} exists but is not a directory")
        for path in archive_dir.iterdir():
            index = _archive_candidate_index(path, base_rel)
            if index is not None:
                existing[index] = path

    for index in sorted(existing):
        path = existing[index]
        try:
            content, _ = read_regular_bytes(path, root=root)
            assert content is not None
            text = content.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RotationError(
                f"cannot compare existing archive {path.relative_to(root)}: {exc}"
            ) from exc
        if text == candidate_text:
            return path.relative_to(root), content

    index = 1
    while index in existing:
        index += 1
    if index == 1:
        return base_rel, None
    return base_rel.with_name(f"{base_rel.stem}-{index}.md"), None


def build_plan(root: Path, target_lines: int, rotation_date: str) -> RotationPlan:
    validate_target(target_lines)

    log_path = root / LOG_PATH
    if not log_path.exists():
        raise RotationError(f"{LOG_PATH} does not exist")

    try:
        log_preimage, _ = read_regular_bytes(log_path, root=root)
        assert log_preimage is not None
        log_text = log_preimage.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RotationError(f"cannot read {LOG_PATH} once as UTF-8: {exc}") from exc

    original_lines = markdown_lines(log_text)
    before_count = len(original_lines)
    if before_count <= target_lines:
        return RotationPlan(
            no_op=True,
            before_lines=before_count,
            after_lines=before_count,
            target_lines=target_lines,
            log_preimage=log_preimage,
        )

    header, entries = parse_log(log_text)
    if len(entries) < 2:
        raise RotationError(
            "cannot rotate under target without archiving the newest entry; "
            "wiki/log.md has fewer than two entries"
        )

    # O(E) running kept line count instead of O(N * E) slicing + flattening.
    entry_lengths = [len(entry.lines) for entry in entries]
    kept_line_total = sum(entry_lengths)
    rotation_entry_lines = 8  # fixed 8 lines in rotation_entry()
    header_extra = 2 + (1 if header and header[-1].strip() else 0)
    new_header_len = len(header) + header_extra

    chosen_cut: int | None = None
    for cut in range(1, len(entries)):
        kept_line_total -= entry_lengths[cut - 1]
        after_count = new_header_len + kept_line_total + rotation_entry_lines
        if after_count <= target_lines:
            chosen_cut = cut
            break

    if chosen_cut is None:
        raise RotationError(
            "cannot rotate under target while retaining the newest entry; "
            "choose a larger --target-lines value"
        )

    moved = entries[:chosen_cut]
    kept = entries[chosen_cut:]
    assert_payload_conserved(entries, moved, kept)

    oldest = moved[0].date
    newest = moved[-1].date
    archive_lines = trim_terminal_blank_line(
        archive_header(oldest, newest, rotation_date, len(moved)) + flatten(moved)
    )
    base_archive_rel = ARCHIVE_DIR / f"{oldest}-to-{newest}.md"
    archive_rel, archive_preimage = select_archive_path(
        root, base_archive_rel, "".join(archive_lines)
    )
    new_header = add_archive_pointer(header, archive_rel, oldest, newest)
    kept_flat = flatten(kept)
    after_count = len(new_header) + len(kept_flat) + rotation_entry_lines
    live_lines = (
        new_header
        + kept_flat
        + rotation_entry(
            rotation_date=rotation_date,
            archive_rel=archive_rel,
            oldest=oldest,
            newest=newest,
            moved_entries=len(moved),
            kept_entries=len(kept),
            before_lines=before_count,
            after_lines=after_count,
        )
    )
    if len(live_lines) != after_count:
        raise RotationError("internal line-count error while building rotation plan")

    return RotationPlan(
        no_op=False,
        before_lines=before_count,
        after_lines=after_count,
        target_lines=target_lines,
        archive_path=root / archive_rel,
        oldest=oldest,
        newest=newest,
        moved_entries=len(moved),
        kept_entries=len(kept),
        archive_lines=archive_lines,
        live_lines=live_lines,
        log_preimage=log_preimage,
        archive_preimage=archive_preimage,
    )


def write_plan(root: Path, plan: RotationPlan) -> None:
    if plan.no_op:
        return
    if (
        plan.archive_path is None
        or plan.archive_lines is None
        or plan.live_lines is None
        or plan.log_preimage is None
    ):
        raise RotationError("internal error: write requested for incomplete plan")

    archive_bytes = "".join(plan.archive_lines).encode("utf-8")
    live_bytes = "".join(plan.live_lines).encode("utf-8")
    plan.archive_path.parent.mkdir(parents=True, exist_ok=True)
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
        atomic_write_batch(
            root,
            outputs,
            expected_preimages=preimages,
            guard_preimages=guards,
        )
    except DurableFileError as exc:
        raise RotationError(str(exc)) from exc


def print_plan(plan: RotationPlan, *, root: Path, dry_run: bool) -> None:
    if plan.no_op:
        print(
            f"No rotation needed: {LOG_PATH} has {plan.before_lines} lines "
            f"against target {plan.target_lines}."
        )
        return

    action = "Would rotate" if dry_run else "Rotated"
    archive_rel = plan.archive_path.relative_to(root) if plan.archive_path else ARCHIVE_DIR
    print(f"{action} {LOG_PATH}: {plan.before_lines} lines -> {plan.after_lines} lines")
    print(f"Archive: {archive_rel}")
    print(f"Range: {plan.oldest} to {plan.newest}")
    print(f"Entries archived: {plan.moved_entries}; entries retained: {plan.kept_entries}")
    print(f"Target: {plan.target_lines}; lint threshold: {LOG_ROTATION_WARN_LINES}")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Rotate wiki/log.md into wiki/_archive/wiki-log/.")
    p.add_argument("--dry-run", action="store_true", help="Show the planned rotation without writing.")
    p.add_argument(
        "--target-lines",
        type=int,
        default=DEFAULT_TARGET_LINES,
        help=f"Maximum live log lines after rotation (default: {DEFAULT_TARGET_LINES}).",
    )
    p.add_argument(
        "--date",
        default=date.today().isoformat(),
        help="Rotation date for the maintenance entry (YYYY-MM-DD).",
    )
    p.add_argument("--repo-root", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        date.fromisoformat(args.date)
    except ValueError:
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
        print_plan(plan, root=root, dry_run=args.dry_run)
        return 0
    except (RotationError, DurableFileError) as exc:
        print(f"rotate_log.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
