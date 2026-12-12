#!/usr/bin/env python3
"""Rebuild generated ``## Referenced by`` sections for wiki entity pages."""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from _fs import atomic_write_bytes
from _wiki_parse import LINK_RE, ParsedPage, canonical_authored_text, get_entity_pages, section_spans

WIKI_ROOT = Path("wiki")


class RebuildError(RuntimeError):
    """A controlled read, transform, or write failure."""


def build_referenced_by_block(refs: dict[str, list[str]]) -> str:
    if not refs:
        return "## Referenced by\n\n_No inbound links yet._\n"
    lines = ["## Referenced by\n"]
    for label in sorted(refs):
        header = "**wiki/**" if label == "wiki root" else f"**{label}/**"
        lines.append(f"\n{header}  {', '.join(sorted(refs[label]))}\n")
    return "\n".join(lines) + "\n"


def render_page(authored_page: str, new_block: str, *, parsed: ParsedPage | None = None) -> str:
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


def rebuild_all(wiki_root: Path = WIKI_ROOT) -> tuple[dict[Path, str], dict[Path, int]]:
    pages = get_entity_pages(wiki_root)
    parsed_map: dict[Path, ParsedPage] = {}
    for p in pages:
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RebuildError(f"cannot read {p}: {exc}") from exc
        parsed = ParsedPage(p, text)
        if parsed.fm_error:
            raise RebuildError(f"malformed frontmatter in {p}: {parsed.fm_error}")
        parsed_map[p] = parsed

    reverse_index: dict[str, dict[str, list[Path]]] = {}
    for page, parsed in parsed_map.items():
        parts = page.relative_to(wiki_root).parts
        label = parts[0] if len(parts) > 1 else "wiki root"
        for slug in set(LINK_RE.findall(parsed.authored_link_view)):
            reverse_index.setdefault(slug, {}).setdefault(label, []).append(page)

    changed: dict[Path, str] = {}
    inbound_counts: dict[Path, int] = {}
    for page, parsed in parsed_map.items():
        refs_dd: defaultdict[str, list[str]] = defaultdict(list)
        for label, srcs in reverse_index.get(page.stem, {}).items():
            for src in srcs:
                if src != page:
                    refs_dd[label].append(f"[[{src.stem}]]")
        refs = {k: v for k, v in refs_dd.items() if v}
        inbound_counts[page] = sum(len(v) for v in refs.values())
        rendered = render_page(parsed.text, build_referenced_by_block(refs), parsed=parsed)
        if rendered == parsed.text:
            continue
        if len(section_spans(rendered, "Referenced by")) != 1:
            raise RebuildError(f"generated-section invariant failed for {page}")
        if canonical_authored_text(rendered) != canonical_authored_text(parsed.text):
            raise RebuildError(f"authored text changed while rendering {page}")
        changed[page] = rendered
    return changed, inbound_counts


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    if not WIKI_ROOT.exists():
        print(f"Error: 'wiki/' not found in {Path.cwd()}", file=sys.stderr)
        return 1
    try:
        changed, inbound_counts = rebuild_all(WIKI_ROOT)
        for page, text in sorted(changed.items()):
            atomic_write_bytes(page, text.encode("utf-8"), mode=0o644)
    except (RebuildError, OSError) as exc:
        print(f"Error: backlink rebuild failed: {exc}", file=sys.stderr)
        return 1
    print(f"Processed {len(inbound_counts)} pages; changed {len(changed)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
