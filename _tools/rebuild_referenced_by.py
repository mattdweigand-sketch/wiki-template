#!/usr/bin/env python3
"""Rebuild generated ``## Referenced by`` sections for wiki entity pages."""

from __future__ import annotations

import argparse
import stat
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from _durable_files import (
    DurableFileError,
    atomic_replace_bytes,
    fsync_directory,
    read_regular_bytes,
    sha256_bytes,
)
from _wiki_parse import (
    FrontmatterError,
    LINK_RE,
    ParsedPage,
    canonical_authored_text,
    get_entity_pages,
    section_spans,
)

WIKI_ROOT = Path("wiki")


class RebuildError(RuntimeError):
    """A controlled read, transform, or write failure."""


@dataclass(frozen=True)
class PageSnapshot:
    text: str
    sha256: str
    mode: int
    parsed: ParsedPage


def load_page_texts(all_pages: list[Path], *, repo_root: Path | None = None) -> dict[Path, PageSnapshot]:
    """Read every target safely and once as UTF-8 before any page is written."""
    snapshot: dict[Path, PageSnapshot] = {}
    for page in all_pages:
        try:
            content, info = read_regular_bytes(page, root=repo_root)
            assert content is not None and info is not None
            text = content.decode("utf-8")
            parsed = ParsedPage(page, text)
            if parsed.fm_error:
                raise RebuildError(f"malformed frontmatter in {page}: {parsed.fm_error}")
            snapshot[page] = PageSnapshot(text, sha256_bytes(content), stat.S_IMODE(info.st_mode), parsed)
        except (OSError, UnicodeError, FrontmatterError) as exc:
            raise RebuildError(f"cannot read {page} as UTF-8: {exc}") from exc
    return snapshot


def build_referenced_by_block(refs: dict[str, list[str]]) -> str:
    if not refs:
        return "## Referenced by\n\n_No inbound links yet._\n"
    lines = ["## Referenced by\n"]
    for label in sorted(refs):
        header = "**wiki/**" if label == "wiki root" else f"**{label}/**"
        lines.append(f"\n{header}  {', '.join(sorted(refs[label]))}\n")
    return "\n".join(lines) + "\n"


def render_page(authored_page: str, new_block: str, *, parsed: ParsedPage | None = None) -> str:
    """Purely replace, collapse, or insert the generated section in one page."""
    block = new_block.rstrip("\n") + "\n"
    generated = parsed.section_spans("Referenced by") if parsed is not None else section_spans(authored_page, "Referenced by")
    if generated:
        parts: list[str] = []
        last = 0
        for idx, (start, end) in enumerate(generated):
            parts.append(authored_page[last:start])
            if idx == 0:
                parts.append(block)
            last = end
        parts.append(authored_page[last:])
        rendered = "".join(parts)
        return rendered if rendered.endswith("\n") else rendered + "\n"

    related = parsed.section_spans("Related pages") if parsed is not None else section_spans(authored_page, "Related pages")
    if related:
        rel_start = related[0][0]
        if rel_start == 0:
            return block + authored_page
        return authored_page[:rel_start].rstrip("\n") + "\n\n" + block + authored_page[rel_start:]
    return authored_page.rstrip("\n") + "\n\n" + block


def build_plan(
    snapshot: dict[Path, PageSnapshot], wiki_root: Path = WIKI_ROOT
) -> tuple[dict[Path, str], dict[Path, int]]:
    """Compute changed outputs and inbound counts from the original snapshot (single mask pass)."""
    reverse_index: dict[str, dict[str, list[Path]]] = {}
    for page, item in snapshot.items():
        parts = page.relative_to(wiki_root).parts
        label = parts[0] if len(parts) > 1 else "wiki root"
        for slug in set(LINK_RE.findall(item.parsed.authored_link_view)):
            reverse_index.setdefault(slug, {}).setdefault(label, []).append(page)

    changed: dict[Path, str] = {}
    inbound_counts: dict[Path, int] = {}
    for page, item in snapshot.items():
        refs_dd: defaultdict[str, list[str]] = defaultdict(list)
        for label, pages in reverse_index.get(page.stem, {}).items():
            for src in pages:
                if src != page:
                    refs_dd[label].append(f"[[{src.stem}]]")
        refs = {k: v for k, v in refs_dd.items() if v}
        inbound_counts[page] = sum(len(v) for v in refs.values())
        rendered = render_page(item.text, build_referenced_by_block(refs), parsed=item.parsed)
        if rendered == item.text:
            continue
        try:
            rendered.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise RebuildError(f"rendered output is not UTF-8 encodable for {page}: {exc}") from exc
        if len(section_spans(rendered, "Referenced by")) != 1:
            raise RebuildError(f"generated-section invariant failed for {page}")
        if canonical_authored_text(rendered) != canonical_authored_text(item.text):
            raise RebuildError(f"authored text changed while rendering {page}")
        changed[page] = rendered
    return changed, inbound_counts


def apply_plan(
    changed_only: dict[Path, str],
    snapshot: dict[Path, PageSnapshot],
    *,
    repo_root: Path,
    fault: Callable[[str], None] | None = None,
) -> None:
    """Guard and atomically replace each changed generated page, syncing each parent once."""
    if not changed_only:
        return
    root = repo_root.resolve()
    touched_parents: dict[Path, None] = {}
    for index, (page, text) in enumerate(sorted(changed_only.items())):
        item = snapshot[page]
        if not (item.mode & stat.S_IWUSR):
            raise RebuildError(f"cannot write {page}: owner write permission is not set")
        rel = page.relative_to(root).as_posix() if page.is_absolute() else page.as_posix()
        target = root / rel
        if fault is not None:
            fault(f"before_page:{index}")
        try:
            atomic_replace_bytes(
                target, text.encode("utf-8"), mode=item.mode, expected_sha256=item.sha256, root=root, sync_parent=False
            )
        except DurableFileError as exc:
            raise RebuildError(str(exc)) from exc
        touched_parents[target.parent] = None
        if fault is not None:
            fault(f"after_page:{index}")
    for parent in touched_parents:
        try:
            fsync_directory(parent)
        except DurableFileError as exc:
            raise RebuildError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description="Rebuild generated Referenced by sections for entity pages.").parse_args(argv)
    if not WIKI_ROOT.exists():
        print(f"Error: 'wiki/' directory not found. Current directory: {Path.cwd()}", file=sys.stderr)
        return 1
    all_pages = get_entity_pages(WIKI_ROOT)
    print(f"Found {len(all_pages)} entity pages.")
    try:
        repo_root = Path.cwd().resolve()
        snapshot = load_page_texts(all_pages, repo_root=repo_root)
        changed, inbound_counts = build_plan(snapshot)
        apply_plan(changed, snapshot, repo_root=repo_root)
    except (RebuildError, ValueError) as exc:
        print(f"Error: backlink rebuild failed: {exc}", file=sys.stderr)
        return 1
    for page in all_pages:
        print(f"  {page}  ({inbound_counts[page]} inbound links)")
    print(f"\nDone. Processed {len(all_pages)} pages; changed {len(changed)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
