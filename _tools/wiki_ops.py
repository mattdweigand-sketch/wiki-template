#!/usr/bin/env python3
"""Unified wiki maintenance operations: sync, index, backlinks, rotate-log, review-due."""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from _fs import (
    LOG_ROTATION_WARN_LINES,
    RegistryError,
    RepoPathError,
    atomic_write_bytes,
    load_folder_types,
    parse_iso_date,
    parse_review_by,
    resolve_repo_path,
)
from _wiki_parse import (
    LINK_RE,
    META_PAGES,
    ParsedPage,
    authored_body_view,
    canonical_authored_text,
    get_entity_pages,
    markdown_lines,
    parse_log_entry_date,
    section_spans,
)

DEFAULT_CORE_SUMMARIES: tuple[tuple[str, str], ...] = (
    ("domain.md", "Context name, scope, and example questions"),
    ("overview.md", "Big-picture narrative and current orientation"),
    ("glossary.md", "Canonical definitions of key terms and mental models"),
    ("primer.md", "Entry points by question type — start here if you're an agent"),
    ("log.md", "Append-only record of every wiki action"),
    ("sourcing-queue.md", "Prioritized knowledge gaps and how to fill them"),
    ("contradictions.md", "Open and resolved contradictions between sources"),
    ("synthesis.md", "Synthesis ledger: current-state digest and run history of deltas"),
)
ENTITY_ROW_RE = re.compile(r"^\|\s*\[[^\]]+\]\(([^)]+\.md)\)\s*\|\s*(.*?)\s*\|$")
SECTION_HEADING_RE = re.compile(r"^##\s+([a-z0-9-]+)/\s*$")
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)((?:\\\\)*)\|")

DEFAULT_TARGET_LINES = 350
MIN_HEADROOM = 25
LOG_PATH = Path("wiki/log.md")
ARCHIVE_DIR = Path("wiki/_archive/wiki-log")


class OpsError(ValueError):
    """A controlled wiki maintenance operation failure."""


def build_referenced_by_block(refs: dict[str, list[str]]) -> str:
    if not refs:
        return "## Referenced by\n\n_No inbound links yet._\n"
    lines = ["## Referenced by\n"]
    for label in sorted(refs):
        hdr = "**wiki/**" if label == "wiki root" else f"**{label}/**"
        lines.append(f"\n{hdr}  {', '.join(sorted(refs[label]))}\n")
    return "\n".join(lines) + "\n"


def render_backlinks_page(authored: str, new_block: str, *, parsed: ParsedPage | None = None) -> str:
    block = new_block.rstrip("\n") + "\n"
    if generated := (parsed.section_spans("Referenced by") if parsed else section_spans(authored, "Referenced by")):
        parts: list[str] = []
        last = 0
        for idx, (s, e) in enumerate(generated):
            parts.append(authored[last:s])
            if idx == 0:
                parts.append(block)
            last = e
        rendered = "".join((*parts, authored[last:]))
        return rendered if rendered.endswith("\n") else rendered + "\n"
    if related := (parsed.section_spans("Related pages") if parsed else section_spans(authored, "Related pages")):
        rs = related[0][0]
        return block + authored if rs == 0 else authored[:rs].rstrip("\n") + "\n\n" + block + authored[rs:]
    return authored.rstrip("\n") + "\n\n" + block


def _load_parsed_pages(wiki_root: Path, parsed_map: dict[Path, ParsedPage] | None = None) -> dict[Path, ParsedPage]:
    out = dict(parsed_map) if parsed_map is not None else {}
    for p in get_entity_pages(wiki_root):
        if p in out or p.is_symlink() or not p.is_file():
            continue
        try:
            out[p] = ParsedPage(p, p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise OpsError(f"cannot read {p}: {exc}") from exc
    return out


def rebuild_backlinks(
    wiki_root: Path, *, parsed_map: dict[Path, ParsedPage] | None = None
) -> tuple[dict[Path, str], dict[Path, int]]:
    pages = _load_parsed_pages(wiki_root, parsed_map)
    reverse_index: dict[str, dict[str, list[Path]]] = {}
    for page, parsed in pages.items():
        if parsed.fm_error:
            raise OpsError(f"malformed frontmatter in {page}: {parsed.fm_error}")
        parts = page.relative_to(wiki_root).parts
        label = parts[0] if len(parts) > 1 else "wiki root"
        for slug in set(LINK_RE.findall(parsed.authored_link_view)):
            reverse_index.setdefault(slug, {}).setdefault(label, []).append(page)

    changed: dict[Path, str] = {}
    inbound_counts: dict[Path, int] = {}
    for page, parsed in pages.items():
        refs_dd: defaultdict[str, list[str]] = defaultdict(list)
        for label, srcs in reverse_index.get(page.stem, {}).items():
            refs_dd[label].extend(f"[[{s.stem}]]" for s in srcs if s != page)
        refs = {k: v for k, v in refs_dd.items() if v}
        inbound_counts[page] = sum(len(v) for v in refs.values())
        rendered = render_backlinks_page(parsed.text, build_referenced_by_block(refs), parsed=parsed)
        if rendered == parsed.text:
            continue
        if len(section_spans(rendered, "Referenced by")) != 1 or canonical_authored_text(rendered) != canonical_authored_text(parsed.text):
            raise OpsError(f"backlink render invariant failed for {page}")
        changed[page] = rendered
    return changed, inbound_counts


def _sanitize_summary(raw: str) -> str:
    return _UNESCAPED_PIPE_RE.sub(r"\1\\|", " ".join(raw.replace("\r", " ").replace("\n", " ").split()))


def _extract_auto_summary(parsed: ParsedPage) -> str:
    para: list[str] = []
    in_alert = False
    for raw_line in markdown_lines(parsed.body if parsed.fm_error else parsed.evidentiary_view):
        line = raw_line.strip()
        if not line or line.startswith(("> [!", "#", "|", "---")):
            in_alert = line.startswith("> [!")
            if para:
                break
            continue
        if in_alert and line.startswith(">"):
            continue
        in_alert = False
        if line.startswith(("- ", "* ")):
            if para:
                break
            line = line[2:].strip()
        para.append(line)
    if para:
        joined = " ".join(para)
        if len(joined) > 280:
            joined = (joined[:277].rsplit(" ", 1)[0] or joined[:277]) + "..."
        return _sanitize_summary(joined)
    return _sanitize_summary(parsed.fm["title"].strip()) if parsed.fm and parsed.fm.get("title", "").strip() else parsed.path.stem


def _default_preamble(wiki_root: Path) -> str:
    lines = ["# Wiki Index", "", "Master list of all pages. Updated on every ingest, capture, or lint. One line per page.", "", "---", "", "## Core Files", "", "| File | Summary |", "|---|---|"]
    known = {f for f, _ in DEFAULT_CORE_SUMMARIES}
    lines.extend(f"| [{f}]({f}) | {d} |" for f, d in DEFAULT_CORE_SUMMARIES if (wiki_root / f).is_file())
    lines.extend(f"| [{m}.md]({m}.md) | Governance page |" for m in sorted(META_PAGES - {"index"}) if f"{m}.md" not in known and (wiki_root / f"{m}.md").is_file())
    return "\n".join(lines)


def _parse_existing_index(
    text: str, folder_types: dict[str, str]
) -> tuple[str | None, list[str], dict[str, list[str]], dict[str, str]]:
    lines = [line.rstrip("\r\n") for line in markdown_lines(text)]
    first_idx: int | None = None
    section_order: list[str] = []
    for idx, line in enumerate(lines):
        if (m := SECTION_HEADING_RE.match(line)) and m.group(1) in folder_types:
            if first_idx is None:
                first_idx = idx
            if m.group(1) not in section_order:
                section_order.append(m.group(1))
    preamble: str | None = None
    if first_idx is not None:
        cut = first_idx
        while cut > 0 and lines[cut - 1].strip() in {"", "---"}:
            was_rule = lines[cut - 1].strip() == "---"
            cut -= 1
            if was_rule:
                while cut > 0 and lines[cut - 1].strip() == "":
                    cut -= 1
                break
        if cut > 0:
            preamble = "\n".join(lines[:cut])
    order: dict[str, list[str]] = {f: [] for f in folder_types}
    summaries: dict[str, str] = {}
    for line in lines[first_idx or 0 :]:
        if (m := ENTITY_ROW_RE.match(line)):
            rel = m.group(1).strip()
            parts = rel.split("/")
            if len(parts) == 2 and parts[0] in folder_types and rel not in summaries:
                summaries[rel] = m.group(2).strip()
                order[parts[0]].append(rel)
    return preamble, section_order, order, summaries


def build_index_markdown(
    repo_root: Path,
    *,
    summary_overrides: Mapping[str, str] | None = None,
    parsed_map: Mapping[Path, ParsedPage] | None = None,
) -> tuple[str, str, list[str], list[str], list[str]]:
    root = repo_root.resolve()
    wiki_root = root / "wiki"
    try:
        folder_types = load_folder_types(root)
        resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",), must_exist=False)
    except (RegistryError, RepoPathError) as exc:
        raise OpsError(str(exc)) from exc
    idx_path = wiki_root / "index.md"
    existing_text = idx_path.read_text(encoding="utf-8") if idx_path.is_file() else ""
    preamble, existing_sections, existing_order, existing_summaries = _parse_existing_index(existing_text, folder_types)
    ordered_folders = [*existing_sections, *(f for f in folder_types if f not in existing_sections)]
    overrides: dict[str, str] = {}
    for raw_rel, raw_summary in (summary_overrides or {}).items():
        clean = raw_rel.removeprefix("wiki/")
        parts = clean.split("/")
        if len(parts) != 2 or parts[0] not in folder_types or not clean.endswith(".md") or not (wiki_root / clean).is_file() or not raw_summary.strip():
            raise OpsError(f"invalid --set-summary target or empty summary: {raw_rel!r}")
        overrides[clean] = _sanitize_summary(raw_summary)

    live: dict[str, dict[str, ParsedPage]] = {f: {} for f in folder_types}
    all_live: set[str] = set()
    for folder in ordered_folders:
        fdir = wiki_root / folder
        if not fdir.is_dir() or fdir.is_symlink():
            continue
        for entry in sorted(fdir.iterdir()):
            if not entry.is_symlink() and entry.is_file() and entry.suffix == ".md":
                rel = f"{folder}/{entry.name}"
                live[folder][rel] = (parsed_map.get(entry) if parsed_map else None) or ParsedPage(entry, entry.read_text("utf-8"))
                all_live.add(rel)

    added = sorted(all_live - set(existing_summaries))
    pruned = sorted(set(existing_summaries) - all_live)
    updated: list[str] = []
    blocks: list[str] = [preamble if preamble is not None else _default_preamble(wiki_root)]
    for folder in ordered_folders:
        pmap = live[folder]
        if not pmap:
            continue
        preserved = [r for r in existing_order[folder] if r in pmap]
        pset = set(preserved)
        new_rels = sorted(
            (r for r in pmap if r not in pset),
            key=lambda r: ((pmap[r].fm or {}).get("updated", ""), (pmap[r].fm or {}).get("created", ""), r),
            reverse=True,
        )
        rows = ["", "---", "", f"## {folder}/", "", "| File | Summary |", "|---|---|"]
        for rel in [*new_rels, *preserved]:
            parsed = pmap[rel]
            fm_sum = (parsed.fm or {}).get("summary", "").strip()
            if rel in overrides:
                if fm_sum:
                    raise OpsError(f"--set-summary conflicts with frontmatter summary on wiki/{rel}")
                summary = overrides[rel]
            else:
                summary = _sanitize_summary(fm_sum) if fm_sum else existing_summaries.get(rel) or _extract_auto_summary(parsed)
            if rel in existing_summaries and summary != existing_summaries[rel]:
                updated.append(rel)
            rows.append(f"| [{rel.split('/', 1)[1]}]({rel}) | {summary} |")
        blocks.append("\n".join(rows))
    return "\n".join(blocks).rstrip("\n") + "\n", existing_text, added, pruned, sorted(updated)


@dataclass(frozen=True)
class RotationPlan:
    no_op: bool
    before_lines: int
    after_lines: int
    target_lines: int
    archive_path: Path | None = None
    archive_text: str = ""
    live_text: str = ""


def _pick_archive_path(root: Path, base_rel: Path, candidate_text: str) -> Path:
    idx = 1
    while True:
        rel = base_rel if idx == 1 else base_rel.with_name(f"{base_rel.stem}-{idx}.md")
        full = root / rel
        if not full.exists() or (full.is_file() and full.read_text(encoding="utf-8") == candidate_text):
            return rel
        idx += 1


def build_rotation_plan(root: Path, target_lines: int, rotation_date: str) -> RotationPlan:
    max_useful = LOG_ROTATION_WARN_LINES - MIN_HEADROOM
    if not 1 <= target_lines < max_useful or parse_iso_date(rotation_date) is None:
        raise OpsError(f"invalid --target-lines (1..{max_useful - 1}) or --date (YYYY-MM-DD)")
    log_path = root / LOG_PATH
    if not log_path.is_file():
        raise OpsError(f"{LOG_PATH} does not exist")
    log_text = log_path.read_text(encoding="utf-8")
    raw_lines = markdown_lines(log_text)
    if len(raw_lines) <= target_lines:
        return RotationPlan(True, len(raw_lines), len(raw_lines), target_lines)

    masked_lines = markdown_lines(authored_body_view(log_text))
    starts = [i for i, ml in enumerate(masked_lines) if parse_log_entry_date(ml) is not None]
    if len(starts) < 2:
        raise OpsError("fewer than two recognized log entries; cannot rotate while retaining newest")
    header = raw_lines[: starts[0]]
    entries: list[tuple[str, list[str]]] = []
    for pos, start in enumerate(starts):
        el = list(raw_lines[start : starts[pos + 1] if pos + 1 < len(starts) else len(raw_lines)])
        if el and not el[-1].endswith(("\n", "\r")):
            el[-1] += "\n"
        ed = parse_log_entry_date(masked_lines[start])
        assert ed is not None
        entries.append((ed, el))

    kept_total = sum(len(el) for _, el in entries)
    new_hdr_len = len(header) + 2 + int(bool(header and header[-1].strip()))
    needs_blank = not (entries[-1][1] and entries[-1][1][-1].strip() == "")
    rot_len = 8 if needs_blank else 7
    cut = next((c for c in range(1, len(entries)) if (kept_total := kept_total - len(entries[c - 1][1])) >= 0 and new_hdr_len + kept_total + rot_len <= target_lines), None)
    if cut is None:
        raise OpsError("cannot rotate under target while retaining newest entry; raise --target-lines")

    moved, kept = entries[:cut], entries[cut:]
    oldest, newest = moved[0][0], moved[-1][0]
    arch_lines = [
        "# Rotated Wiki Log\n", "\n", "Source: wiki/log.md\n",
        f"Range: {oldest} to {newest}\n", f"Rotated: {rotation_date}\n", f"Entries: {len(moved)}\n", "\n",
        "Entries below are preserved from wiki/log.md in original order.\n", "\n", "---\n", "\n",
        *(line for _, el in moved for line in el),
    ]
    if len(arch_lines) >= 2 and arch_lines[-2].strip() == "---" and arch_lines[-1].strip() == "":
        arch_lines.pop()
    arch_text = "".join(arch_lines)
    arch_rel = _pick_archive_path(root, ARCHIVE_DIR / f"{oldest}-to-{newest}.md", arch_text)

    new_hdr = list(header)
    if new_hdr and new_hdr[-1].strip():
        if not new_hdr[-1].endswith(("\n", "\r")):
            new_hdr[-1] += "\n"
        new_hdr.append("\n")
    new_hdr.extend([f"Archived entries: {oldest} to {newest} -> {arch_rel.as_posix()}.\n", "\n"])
    kept_flat = [line for _, el in kept for line in el]
    after = len(new_hdr) + len(kept_flat) + rot_len
    rot_lines = [
        *(["\n"] if needs_blank else []),
        "---\n", "\n",
        f"## [{rotation_date}] maintenance | Log rotation\n",
        f"Archived range: {oldest} through {newest} to {arch_rel.as_posix()}.\n",
        f"Line delta: wiki/log.md {len(raw_lines)} lines -> {after} lines.\n",
        f"Entries archived: {len(moved)}. Entries retained: {len(kept)}.\n",
        "Verification: wiki_ops.py rotate-log completed; rerun lint after rotation.\n",
    ]
    return RotationPlan(False, len(raw_lines), after, target_lines, root / arch_rel, arch_text, "".join(new_hdr + kept_flat + rot_lines))


def apply_rotation_plan(root: Path, plan: RotationPlan) -> None:
    if plan.no_op:
        return
    assert plan.archive_path is not None
    if not plan.archive_path.exists():
        atomic_write_bytes(plan.archive_path, plan.archive_text.encode("utf-8"), mode=0o644)
    atomic_write_bytes(root / LOG_PATH, plan.live_text.encode("utf-8"), mode=0o644)


def collect_due_reviews(wiki_root: Path, today: date) -> tuple[list[tuple[int, str, str]], list[tuple[str, str]]]:
    due: list[tuple[int, str, str]] = []
    bad: list[tuple[str, str]] = []
    for p in get_entity_pages(wiki_root):
        try:
            parsed = ParsedPage(p, p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if parsed.fm_error:
            continue
        rb, invalid = parse_review_by(parsed.fm)
        rel = str(p.relative_to(wiki_root))
        if invalid is not None:
            bad.append((rel, invalid))
        elif rb is not None and rb <= today:
            due.append(((today - rb).days, rel, rb.isoformat()))
    due.sort(reverse=True)
    return due, bad


def _iso_date_arg(value: str) -> date:
    if (parsed := parse_iso_date(value)) is None:
        raise argparse.ArgumentTypeError(f"{value!r} is not a valid YYYY-MM-DD date")
    return parsed


def _run_index(root: Path, *, check: bool, overrides: dict[str, str], parsed_map: Mapping[Path, ParsedPage] | None = None) -> int:
    rendered, existing, added, pruned, updated = build_index_markdown(root, summary_overrides=overrides, parsed_map=parsed_map)
    if check:
        if rendered == existing:
            print("wiki/index.md: synchronized")
            return 0
        details = [f"{k}={len(v)} ({', '.join(v[:5])})" for k, v in (("missing", added), ("stale", pruned), ("summary_drift", updated)) if v] or ["formatting drift"]
        print("wiki/index.md: out of sync — " + "; ".join(details), file=sys.stderr)
        return 1
    changed = rendered != existing
    if changed:
        atomic_write_bytes(root / "wiki/index.md", rendered.encode("utf-8"), mode=0o644)
    print(f"wiki/index.md: {'updated' if changed else 'unchanged'} (added={len(added)}, pruned={len(pruned)}, updated={len(updated)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("sync", "index"):
        p = sub.add_parser(name)
        p.add_argument("--repo-root", type=Path, default=Path.cwd())
        p.add_argument("--check", action="store_true")
        p.add_argument("--set-summary", nargs=2, action="append", default=[], metavar=("RELPATH", "SUMMARY"))
        if name == "sync":
            p.add_argument("--lint", action="store_true")
    sub.add_parser("backlinks").add_argument("--repo-root", type=Path, default=Path.cwd())
    rl = sub.add_parser("rotate-log")
    rl.add_argument("--dry-run", action="store_true")
    rl.add_argument("--target-lines", type=int, default=DEFAULT_TARGET_LINES)
    rl.add_argument("--date", default=date.today().isoformat())
    rl.add_argument("--repo-root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    rd = sub.add_parser("review-due")
    rd.add_argument("--root", type=Path, default=Path("wiki"))
    rd.add_argument("--today", type=_iso_date_arg, default=None)

    args = ap.parse_args(argv)
    try:
        if args.command == "review-due":
            today = args.today or date.today()
            due, bad = collect_due_reviews(args.root, today)
            print(f"Outcome review due as of {today.isoformat()}: {len(due)} page(s)")
            for ov, rel, val in due:
                print(f"  {rel}  (review_by {val}, {ov} day(s) overdue)")
            for rel, val in bad:
                print(f"  invalid review_by {rel}: '{val}'")
            return 0
        root = args.repo_root.resolve()
        if args.command == "rotate-log":
            plan = build_rotation_plan(root, args.target_lines, args.date)
            if not args.dry_run:
                apply_rotation_plan(root, plan)
            if plan.no_op:
                print(f"No rotation needed: {LOG_PATH} has {plan.before_lines} lines (target {plan.target_lines}).")
            else:
                assert plan.archive_path is not None
                print(f"{'Would rotate' if args.dry_run else 'Rotated'} {LOG_PATH}: {plan.before_lines} -> {plan.after_lines} lines (archive {plan.archive_path.relative_to(root)})")
            return 0
        wiki_root = root / "wiki"
        if not wiki_root.exists():
            raise OpsError(f"'wiki/' not found in {root}")
        if args.command == "backlinks":
            changed, counts = rebuild_backlinks(wiki_root)
            for page, text in sorted(changed.items()):
                atomic_write_bytes(page, text.encode("utf-8"), mode=0o644)
            print(f"Processed {len(counts)} pages; changed {len(changed)}.")
            return 0
        if args.check and args.set_summary:
            ap.error("--check and --set-summary cannot be combined")
        overrides = dict(args.set_summary)
        if args.command == "index":
            return _run_index(root, check=args.check, overrides=overrides)

        parsed_map = _load_parsed_pages(wiki_root)
        changed, counts = rebuild_backlinks(wiki_root, parsed_map=parsed_map)
        if args.check:
            if changed:
                print(f"Backlinks out of sync on {len(changed)} page(s).", file=sys.stderr)
                return 1
        else:
            for page, text in sorted(changed.items()):
                atomic_write_bytes(page, text.encode("utf-8"), mode=0o644)
                parsed_map[page] = ParsedPage(page, text)
            print(f"Backlinks: processed {len(counts)} pages; changed {len(changed)}.")
        rc = _run_index(root, check=args.check, overrides=overrides, parsed_map=parsed_map)
        if rc != 0 or not args.lint:
            return rc

        import lint

        old_cwd = Path.cwd()
        try:
            os.chdir(root)
            rel_parsed = {p.relative_to(root): pp for p, pp in parsed_map.items()}
            t1, _, _ = lint.run_tier1_lint(sorted(rel_parsed), provenance_view="live", parsed_pages=rel_parsed)
        finally:
            os.chdir(old_cwd)
        if t1:
            for chk, page_rel, detail in t1[:25]:
                print(f"  [{chk}] {page_rel}: {detail}", file=sys.stderr)
            print(f"Tier-1 lint failed: {len(t1)} failure(s)", file=sys.stderr)
            return 1
        print(f"Tier-1 lint passed ({len(parsed_map)} entity pages).")
        return 0
    except (OpsError, OSError, UnicodeDecodeError) as exc:
        print(f"wiki_ops.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
