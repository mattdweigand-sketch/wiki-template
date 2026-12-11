#!/usr/bin/env python3
"""Deterministically rebuild or verify wiki/index.md from live entity pages.

Preserves existing curated row summaries and row order while:
- honoring optional frontmatter `summary:` overrides and `--set-summary` edits
- auto-populating newly added entity pages from their first prose paragraph
- pruning deleted pages and duplicate rows
- writing atomically without requiring the agent to load all of wiki/index.md
"""

from __future__ import annotations

import argparse
import re
import stat
import sys
from pathlib import Path

from _durable_files import DurableFileError, atomic_replace_bytes, stable_lock
from _repo_paths import EXISTING_FILE, MAY_CREATE_FILE, RepoPathError, resolve_repo_path
from _wiki_parse import META_PAGES, ParsedPage
from wiki_entity_catalog import EntityCatalogError, load_entity_catalog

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


class IndexRebuildError(ValueError):
    """Raised when wiki/index.md cannot be parsed or safely rebuilt."""


def _sanitize_summary(raw: str) -> str:
    collapsed = " ".join(raw.replace("\r", " ").replace("\n", " ").split())
    # Escape unescaped table pipes outside wikilinks.
    return re.sub(r"(?<!\\)\|", r"\\|", collapsed)


def _extract_auto_summary(parsed: ParsedPage) -> str:
    if parsed.fm:
        explicit = parsed.fm.get("summary", "").strip()
        if explicit:
            return _sanitize_summary(explicit)
    view = parsed.body if parsed.fm_error else parsed.evidentiary_view
    para_lines: list[str] = []
    for raw_line in view.splitlines():
        line = raw_line.strip()
        if not line:
            if para_lines:
                break
            continue
        if line.startswith(("#", "|", "---", "> [!")):
            if para_lines:
                break
            continue
        if line.startswith("- ") or line.startswith("* "):
            if para_lines:
                break
            line = line[2:].strip()
        para_lines.append(line)
    if para_lines:
        joined = " ".join(para_lines)
        if len(joined) > 280:
            cut = joined[:277].rsplit(" ", 1)[0]
            joined = (cut or joined[:277]) + "..."
        return _sanitize_summary(joined)
    if parsed.fm and parsed.fm.get("title", "").strip():
        return _sanitize_summary(parsed.fm["title"].strip())
    return parsed.path.stem


def _default_preamble(wiki_root: Path) -> str:
    lines = [
        "# Wiki Index",
        "",
        "Master list of all pages. Updated on every ingest, capture, or lint. One line per page.",
        "",
        "---",
        "",
        "## Core Files",
        "",
        "| File | Summary |",
        "|---|---|",
    ]
    for filename, desc in DEFAULT_CORE_SUMMARIES:
        if (wiki_root / filename).is_file():
            lines.append(f"| [{filename}]({filename}) | {desc} |")
    for meta in sorted(META_PAGES - {"index"}):
        filename = f"{meta}.md"
        if any(f == filename for f, _ in DEFAULT_CORE_SUMMARIES):
            continue
        if (wiki_root / filename).is_file():
            lines.append(f"| [{filename}]({filename}) | Governance page |")
    return "\n".join(lines)


def _parse_existing_index(
    text: str,
    folder_types: dict[str, str],
) -> tuple[str | None, list[str], dict[str, list[str]], dict[str, str]]:
    lines = text.splitlines()
    first_entity_heading_idx: int | None = None
    section_order: list[str] = []
    for idx, line in enumerate(lines):
        m = SECTION_HEADING_RE.match(line)
        if m and m.group(1) in folder_types:
            if first_entity_heading_idx is None:
                first_entity_heading_idx = idx
            if m.group(1) not in section_order:
                section_order.append(m.group(1))

    preamble: str | None = None
    if first_entity_heading_idx is not None:
        cut = first_entity_heading_idx
        while cut > 0 and lines[cut - 1].strip() == "":
            cut -= 1
        if cut > 0 and lines[cut - 1].strip() == "---":
            cut -= 1
        while cut > 0 and lines[cut - 1].strip() == "":
            cut -= 1
        if cut > 0:
            preamble = "\n".join(lines[:cut])

    order: dict[str, list[str]] = {folder: [] for folder in folder_types}
    summaries: dict[str, str] = {}
    for line in lines[first_entity_heading_idx or 0 :]:
        m = ENTITY_ROW_RE.match(line)
        if not m:
            continue
        rel, summary = m.group(1).strip(), m.group(2).strip()
        parts = rel.split("/")
        if len(parts) != 2 or parts[0] not in folder_types:
            continue
        if rel not in summaries:
            summaries[rel] = summary
            order[parts[0]].append(rel)
    return preamble, section_order, order, summaries


def build_index_markdown(
    repo_root: Path,
    *,
    summary_overrides: dict[str, str] | None = None,
) -> tuple[str, str, list[str], list[str], list[str]]:
    """Return `(rendered, existing, added, pruned, updated)`."""
    root = repo_root.resolve()
    wiki_root = root / "wiki"
    if not wiki_root.is_dir() or wiki_root.is_symlink():
        raise IndexRebuildError(f"missing or unsafe wiki/ directory under {root}")
    try:
        catalog_path = root / "_meta" / "entity-catalog.json"
        if not catalog_path.is_file() and (root / "scripts" / "entity-catalog.json").is_file():
            catalog_path = root / "scripts" / "entity-catalog.json"
        catalog = load_entity_catalog(catalog_path)
    except EntityCatalogError as exc:
        raise IndexRebuildError(str(exc)) from exc

    folder_types = catalog.folder_types
    try:
        resolve_repo_path(
            "wiki/index.md",
            repo_root=root,
            allowed_prefixes=("wiki",),
            mode=MAY_CREATE_FILE,
        )
    except RepoPathError as exc:
        raise IndexRebuildError(str(exc)) from exc

    index_path = wiki_root / "index.md"
    existing_text = ""
    if index_path.exists():
        if index_path.is_symlink() or not index_path.is_file():
            raise IndexRebuildError("wiki/index.md must be a regular file")
        existing_text = index_path.read_text(encoding="utf-8")

    preamble, existing_sections, existing_order, existing_summaries = _parse_existing_index(
        existing_text, folder_types
    )
    ordered_folders = [
        *existing_sections,
        *(entry.folder for entry in catalog.entries if entry.folder not in existing_sections),
    ]
    if preamble is None:
        preamble = _default_preamble(wiki_root)

    overrides: dict[str, str] = {}
    for raw_rel, raw_summary in (summary_overrides or {}).items():
        clean_rel = raw_rel.removeprefix("wiki/")
        parts = clean_rel.split("/")
        if len(parts) != 2 or parts[0] not in folder_types or not clean_rel.endswith(".md"):
            raise IndexRebuildError(
                f"--set-summary target must be <entity-folder>/<page>.md, got {raw_rel!r}"
            )
        try:
            resolve_repo_path(
                f"wiki/{clean_rel}",
                repo_root=root,
                allowed_prefixes=(f"wiki/{parts[0]}",),
                mode=EXISTING_FILE,
            )
        except RepoPathError as exc:
            raise IndexRebuildError(f"--set-summary target invalid: {exc}") from exc
        if not raw_summary.strip():
            raise IndexRebuildError(f"--set-summary for {clean_rel} must be nonempty")
        overrides[clean_rel] = _sanitize_summary(raw_summary)

    live_by_folder: dict[str, dict[str, ParsedPage]] = {f: {} for f in folder_types}
    all_live_rels: set[str] = set()
    for folder in ordered_folders:
        folder_dir = wiki_root / folder
        if not folder_dir.is_dir() or folder_dir.is_symlink():
            continue
        for entry in sorted(folder_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file() or entry.suffix != ".md":
                continue
            rel = f"{folder}/{entry.name}"
            parsed = ParsedPage(entry, entry.read_text(encoding="utf-8"))
            live_by_folder[folder][rel] = parsed
            all_live_rels.add(rel)

    added = sorted(all_live_rels - set(existing_summaries))
    pruned = sorted(set(existing_summaries) - all_live_rels)
    updated: list[str] = []

    blocks: list[str] = [preamble]
    for folder in ordered_folders:
        pages_map = live_by_folder[folder]
        if not pages_map:
            continue
        preserved = [rel for rel in existing_order[folder] if rel in pages_map]
        preserved_set = set(preserved)
        new_rels = [rel for rel in pages_map if rel not in preserved_set]
        new_rels.sort(
            key=lambda r: (
                (pages_map[r].fm or {}).get("updated", ""),
                (pages_map[r].fm or {}).get("created", ""),
                r,
            ),
            reverse=True,
        )
        ordered_rels = [*new_rels, *preserved]

        section_lines = [
            "",
            "---",
            "",
            f"## {folder}/",
            "",
            "| File | Summary |",
            "|---|---|",
        ]
        for rel in ordered_rels:
            parsed = pages_map[rel]
            fm_summary = (parsed.fm or {}).get("summary", "").strip()
            if rel in overrides:
                summary = overrides[rel]
            elif fm_summary:
                summary = _sanitize_summary(fm_summary)
            elif rel in existing_summaries:
                summary = existing_summaries[rel]
            else:
                summary = _extract_auto_summary(parsed)
            if rel in existing_summaries and summary != existing_summaries[rel]:
                updated.append(rel)
            filename = rel.split("/", 1)[1]
            section_lines.append(f"| [{filename}]({rel}) | {summary} |")
        blocks.append("\n".join(section_lines))

    rendered = "\n".join(blocks).rstrip("\n") + "\n"
    return rendered, existing_text, added, pruned, sorted(updated)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Target wiki checkout root (default: cwd).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify wiki/index.md is synchronized without writing.",
    )
    parser.add_argument(
        "--set-summary",
        nargs=2,
        action="append",
        default=[],
        metavar=("RELPATH", "SUMMARY"),
        help="Set or update one entity row summary (e.g. concepts/foo.md 'Summary text').",
    )
    args = parser.parse_args(argv)
    if args.check and args.set_summary:
        parser.error("--check and --set-summary cannot be combined")

    overrides = {rel: summary for rel, summary in args.set_summary}
    root = args.repo_root.resolve()

    try:
        if args.check:
            rendered, existing, added, pruned, updated = build_index_markdown(
                root, summary_overrides=overrides
            )
            if rendered == existing:
                print("wiki/index.md: synchronized")
                return 0
            details = []
            if added:
                details.append(f"missing={len(added)} ({', '.join(added[:5])})")
            if pruned:
                details.append(f"stale={len(pruned)} ({', '.join(pruned[:5])})")
            if updated:
                details.append(f"summary_drift={len(updated)} ({', '.join(updated[:5])})")
            if not details:
                details.append("formatting or duplicate-row drift")
            print("wiki/index.md: out of sync — " + "; ".join(details), file=sys.stderr)
            return 1

        lock_dir = root / "tmp"
        lock_dir.mkdir(exist_ok=True)
        with stable_lock(lock_dir / ".wiki-index.lock"):
            rendered, existing, added, pruned, updated = build_index_markdown(
                root, summary_overrides=overrides
            )
            changed = rendered != existing
            if changed:
                index_path = root / "wiki" / "index.md"
                target_mode = (
                    stat.S_IMODE(index_path.lstat().st_mode)
                    if index_path.exists()
                    else 0o644
                )
                atomic_replace_bytes(
                    index_path,
                    rendered.encode("utf-8"),
                    mode=target_mode,
                    root=root,
                )
            print(
                f"wiki/index.md: {'updated' if changed else 'unchanged'} "
                f"(added={len(added)}, pruned={len(pruned)}, updated={len(updated)})"
            )
            return 0
    except (IndexRebuildError, DurableFileError, OSError, UnicodeDecodeError) as exc:
        print(f"rebuild_index.py: {exc}", file=sys.stderr)
        return 1


__all__ = ["IndexRebuildError", "build_index_markdown", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
