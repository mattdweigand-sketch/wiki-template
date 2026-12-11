#!/usr/bin/env python3
"""Read bounded catalog rows or entity-body excerpts for wiki navigation.

Owned by workflows/research/CONTEXT.md. No index, cache, or network writes.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from _repo_paths import resolve_repo_path, validate_repo_path_syntax
from _wiki_parse import (
    META_PAGES,
    authored_body_view,
    authored_prose_view,
    markdown_lines,
    section_spans,
    split_frontmatter,
)
from wiki_entity_catalog import load_entity_catalog


MAX_RESULTS = 12
MAX_OUTPUT_CHARS = 12000
MAX_EXCERPT_CHARS = 500


def _bounded_lookup_text(lines: list[str]) -> str:
    text = "\n".join(lines) + "\n"
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    note = "\n[Output truncated; narrow the query or open the indicated file lines.]\n"
    return text[:MAX_OUTPUT_CHARS - len(note)] + note


def _lookup_folders(repo_root: Path, folder: str, limit: int, offset: int) -> dict[str, str]:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")
    catalog_candidate = repo_root / "_meta/entity-catalog.json"
    if catalog_candidate.exists() or catalog_candidate.is_symlink():
        resolved = resolve_repo_path(
            "_meta/entity-catalog.json",
            repo_root=repo_root,
            allowed_prefixes=("_meta",),
        )
        folders = load_entity_catalog(repo_root / resolved).folder_types
    else:
        folders = load_entity_catalog().folder_types
    if folder and folder not in folders:
        raise ValueError(f"unknown entity folder: {folder}")
    return folders


def _catalog_text(repo_root: Path) -> str:
    relative = resolve_repo_path(
        "wiki/index.md", repo_root=repo_root, allowed_prefixes=("wiki",),
    )
    return (repo_root / relative).read_text(encoding="utf-8")


def _catalog_lines(catalog: str) -> list[str]:
    """Catalog lines without endings, split only at Markdown line endings."""
    return [line.rstrip("\r\n") for line in markdown_lines(catalog)]


def _catalog_rows(
    repo_root: Path, catalog: str, folders: dict[str, str], folder: str,
    *, include_meta: bool = False,
) -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for number, line in enumerate(_catalog_lines(catalog), 1):
        match = re.match(r"^\|.*?\]\(([^)]+\.md)\)", line)
        if not match:
            continue
        relative = match[1]
        # Validate the original spelling before Path can normalize traversal.
        validate_repo_path_syntax("wiki/" + relative, allowed_prefixes=("wiki",))
        parts = relative.split("/")
        entity = len(parts) > 1 and parts[0] in folders
        meta = len(parts) == 1 and Path(relative).stem in META_PAGES
        if not entity and not (include_meta and meta):
            continue
        if folder and (not entity or parts[0] != folder):
            continue
        prefix = "wiki/" + parts[0] if entity else "wiki"
        resolved = resolve_repo_path(
            "wiki/" + relative, repo_root=repo_root, allowed_prefixes=(prefix,),
        )
        if resolved not in seen:
            rows.append((number, line, resolved))
            seen.add(resolved)
    return rows


def _result_header(label: str, count: int, offset: int, returned: int) -> str:
    header = f"{label}: {count}; offset: {offset}; returned: {returned}."
    if offset + returned < count:
        header += f" Use --offset {offset + returned} for the next page."
    return header


def lookup_wiki_index(
    repo_root: Path, query: str = "", folder: str = "", *,
    limit: int = MAX_RESULTS, offset: int = 0,
) -> str:
    """Return matching authored catalog rows, or headings when no filter is given."""
    folders = _lookup_folders(repo_root, folder, limit, offset)
    catalog = _catalog_text(repo_root)
    words = query.casefold().split()
    if not words and not folder:
        matches = [
            f"wiki/index.md:{number}: {line}"
            for number, line in enumerate(_catalog_lines(catalog), 1)
            if line.startswith("## ")
        ]
    else:
        rows = _catalog_rows(repo_root, catalog, folders, folder, include_meta=True)
        matches = [
            f"wiki/index.md:{number}: {line}"
            for number, line, _ in rows
            if all(word in line.casefold() for word in words)
        ]
    selected = matches[offset:offset + limit]
    return _bounded_lookup_text([
        _result_header("Matches", len(matches), offset, len(selected)), *selected,
    ])


def _matching_excerpt(line: str, words: list[str]) -> str:
    """Keep an exact source window around the closest group of query matches."""
    if len(line) <= MAX_EXCERPT_CHARS:
        return line
    folded = line.casefold()
    # Casefold can expand characters. Map every folded offset back to source.
    offsets = [index for index, char in enumerate(line) for _ in char.casefold()]
    terms = set(words)
    hits = sorted(
        (offsets[match.start()], offsets[match.start() + len(word) - 1] + 1, word)
        for word in terms
        for match in re.finditer(r"(?=" + re.escape(word) + r")", folded)
    )
    latest: dict[str, tuple[int, int]] = {}
    best = (len(line) + 1, 0, len(line))
    for start, end, word in hits:
        latest[word] = (start, end)
        if len(latest) == len(terms):
            left = min(span[0] for span in latest.values())
            right = max(span[1] for span in latest.values())
            best = min(best, (right - left, left, right))
    width, left, _ = best
    padding = max(0, (MAX_EXCERPT_CHARS - width) // 2)
    start = max(0, min(left - padding, len(line) - MAX_EXCERPT_CHARS))
    end = start + MAX_EXCERPT_CHARS
    excerpt = line[start:end]
    missing = not all(word in excerpt.casefold() for word in terms)
    return (
        ("… " if start else "") + excerpt + (" …" if end < len(line) else "")
        + " [excerpt truncated]"
        + (" [some query terms omitted; open source line]" if missing else "")
    )


def lookup_wiki_content(
    repo_root: Path, query: str, folder: str = "", *,
    limit: int = MAX_RESULTS, offset: int = 0,
) -> str:
    """Search cataloged entity bodies and return bounded navigation excerpts."""
    words = query.casefold().split()
    if not words:
        raise ValueError("content lookup requires a nonempty query")
    folders = _lookup_folders(repo_root, folder, limit, offset)
    rows = _catalog_rows(repo_root, _catalog_text(repo_root), folders, folder)
    matches: list[str] = []
    for _, _, relative in rows:
        path = repo_root / relative
        try:
            text = path.read_text(encoding="utf-8")
            metadata, body = split_frontmatter(text)
            excluded = section_spans(text, "Referenced by", "Related pages")
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot search {relative}: {exc}") from exc
        title = (metadata or {}).get("title") or path.stem
        position = len(text) - len(body)
        number = text[:position].count("\n") + 1
        section = title
        # Mask fenced code and HTML comments so headings/decoy lines do not match,
        # while keeping inline backticked identifiers searchable in prose.
        heading_lines = markdown_lines(authored_body_view(body))
        prose_lines = markdown_lines(authored_prose_view(body))
        for line, heading_line, prose_line in zip(
            markdown_lines(body), heading_lines, prose_lines
        ):
            skip = any(start <= position < end for start, end in excluded)
            heading = re.match(r"^#{1,6}[ \t]+(.+?)\s*$", heading_line)
            if heading and not skip:
                raw_heading = re.match(r"^#{1,6}[ \t]+(.+?)\s*$", prose_line)
                heading_text = raw_heading[1] if raw_heading else heading[1]
                section = re.sub(r"[ \t]+#+[ \t]*$", "", heading_text)
            if not skip and all(word in prose_line.casefold() for word in words):
                excerpt = _matching_excerpt(line.rstrip("\r\n"), words)
                matches.append(f"{relative}:{number} | {title} | {section}\n  {excerpt}")
                break
            position += len(line)
            number += 1
    selected = matches[offset:offset + limit]
    return _bounded_lookup_text([
        _result_header("Matching pages", len(matches), offset, len(selected)),
        "Catalog order, not relevance rank. Excerpts are navigation aids. "
        "Read page authority, confidence, qualifications, and evidence before answering.",
        *selected,
    ])


def lookup_wiki_glossary(
    repo_root: Path, query: str = "", *,
    limit: int = MAX_RESULTS, offset: int = 0,
) -> str:
    """Search headed glossary definitions without loading all of wiki/glossary.md."""
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")
    relative = resolve_repo_path(
        "wiki/glossary.md",
        repo_root=repo_root,
        allowed_prefixes=("wiki",),
    )
    path = repo_root / relative
    text = path.read_text(encoding="utf-8")
    _metadata, body = split_frontmatter(text)
    line_offset = text[: len(text) - len(body)].count("\n") + 1

    raw_lines = markdown_lines(body)
    masked_lines = markdown_lines(authored_prose_view(body))
    entries: list[tuple[int, str, str, str, str]] = []
    section = "Glossary"
    current_term: str | None = None
    current_line = line_offset
    current_section = section
    current_raw: list[str] = []
    current_masked: list[str] = []

    def flush() -> None:
        if current_term is not None:
            raw_body = " ".join(s.strip() for s in current_raw if s.strip())
            masked_body = " ".join(s.strip() for s in current_masked if s.strip())
            entries.append((current_line, current_section, current_term, raw_body, masked_body))

    for idx, (raw_line, masked_line) in enumerate(zip(raw_lines, masked_lines)):
        lineno = line_offset + idx
        m_sec = re.match(r"^##[ \t]+(.+?)\s*$", masked_line)
        if m_sec:
            flush()
            current_term = None
            current_raw = []
            current_masked = []
            section = re.sub(r"[ \t]+#+[ \t]*$", "", m_sec.group(1)).strip()
            continue
        m_term = re.match(r"^###[ \t]+(.+?)\s*$", masked_line)
        if m_term:
            flush()
            current_term = re.sub(r"[ \t]+#+[ \t]*$", "", m_term.group(1)).strip()
            current_line = lineno
            current_section = section
            current_raw = []
            current_masked = []
            continue
        if current_term is not None:
            if masked_line.strip() == "---":
                flush()
                current_term = None
                current_raw = []
                current_masked = []
                continue
            current_raw.append(raw_line.rstrip("\r\n"))
            current_masked.append(masked_line.rstrip("\r\n"))
    flush()

    words = query.casefold().split()
    if not words:
        matches = [
            f"wiki/glossary.md:{lineno}: ### {term} ({sec})"
            for lineno, sec, term, _raw, _masked in entries
        ]
    else:
        matches = []
        for lineno, sec, term, raw_body, masked_body in entries:
            searchable = f"{term}\n{masked_body}".casefold()
            if all(word in searchable for word in words):
                folded_body = raw_body.casefold()
                body_words = [word for word in words if word in folded_body]
                if body_words:
                    excerpt = _matching_excerpt(raw_body, body_words)
                elif len(raw_body) > MAX_EXCERPT_CHARS:
                    excerpt = raw_body[:MAX_EXCERPT_CHARS] + " … [excerpt truncated]"
                else:
                    excerpt = raw_body
                matches.append(
                    f"wiki/glossary.md:{lineno} | {sec} | {term}\n  {excerpt}"
                )
    selected = matches[offset : offset + limit]
    return _bounded_lookup_text([
        _result_header("Glossary matches", len(matches), offset, len(selected)),
        *selected,
    ])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("index", "content", "glossary"):
        command = commands.add_parser(name)
        command.add_argument("--query", required=name == "content", default="")
        if name != "glossary":
            command.add_argument("--folder", default="")
        command.add_argument("--limit", type=int, default=MAX_RESULTS)
        command.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.command == "glossary":
            result = lookup_wiki_glossary(
                Path.cwd(), args.query, limit=args.limit, offset=args.offset,
            )
        else:
            lookup = lookup_wiki_index if args.command == "index" else lookup_wiki_content
            result = lookup(
                Path.cwd(), args.query, args.folder, limit=args.limit, offset=args.offset,
            )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(result, end="")
    return 0


__all__ = ["lookup_wiki_index", "lookup_wiki_content", "lookup_wiki_glossary"]


if __name__ == "__main__":
    raise SystemExit(main())
