#!/usr/bin/env python3
"""Read bounded catalog rows or entity-body excerpts for wiki navigation."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from _repo_paths import resolve_repo_path, validate_repo_path_syntax
from _wiki_parse import (
    HEADING_RE,
    META_PAGES,
    authored_body_view,
    authored_prose_view,
    markdown_lines,
    markdown_structure_view,
    section_spans,
    split_frontmatter,
)
from wiki_registries import load_entity_catalog

MAX_RESULTS = 12
MAX_OUTPUT_CHARS = 12000
MAX_EXCERPT_CHARS = 500
_ROW_RE = re.compile(r"^\|.*?\]\(([^)]+\.md)\)")
_TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")


def _bounded_lookup_text(lines: list[str]) -> str:
    text = "\n".join(lines) + "\n"
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    note = "\n[Output truncated; narrow the query or open the indicated file lines.]\n"
    return text[: MAX_OUTPUT_CHARS - len(note)] + note


def _validate_bounds(limit: int, offset: int) -> None:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")


def _lookup_folders(repo_root: Path, folder: str, limit: int, offset: int) -> dict[str, str]:
    _validate_bounds(limit, offset)
    catalog_candidate = repo_root / "_meta/entity-catalog.json"
    if catalog_candidate.exists() or catalog_candidate.is_symlink():
        resolved = resolve_repo_path(
            "_meta/entity-catalog.json",
            repo_root=repo_root,
            allowed_prefixes=("_meta",),
            resolved_root=repo_root,
        )
        folders = load_entity_catalog(repo_root / resolved).folder_types
    else:
        folders = load_entity_catalog().folder_types
    if folder and folder not in folders:
        raise ValueError(f"unknown entity folder: {folder}")
    return folders


def _catalog_text(root: Path) -> str:
    rel = resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",), resolved_root=root)
    return (root / rel).read_text(encoding="utf-8")


def _catalog_rows(
    root: Path, catalog: str, folders: dict[str, str], folder: str, *, include_meta: bool = False
) -> list[tuple[int, str, str]]:
    raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
    masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
    rows: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    scope_cache: dict[str, Path | None] = {}
    for number, (raw_line, masked_line) in enumerate(zip(raw_lines, masked_lines), 1):
        match = _ROW_RE.match(masked_line)
        if not match:
            continue
        raw_match = _ROW_RE.match(raw_line)
        relative = raw_match[1] if raw_match else match[1]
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
            "wiki/" + relative, repo_root=root, allowed_prefixes=(prefix,),
            resolved_root=root, scope_cache=scope_cache,
        )
        if resolved not in seen:
            rows.append((number, raw_line, resolved))
            seen.add(resolved)
    return rows


def _result_header(label: str, count: int, offset: int, returned: int) -> str:
    header = f"{label}: {count}; offset: {offset}; returned: {returned}."
    if offset + returned < count:
        header += f" Use --offset {offset + returned} for the next page."
    return header


def lookup_wiki_index(
    repo_root: Path, query: str = "", folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    """Return matching authored catalog rows, or headings when no filter is given."""
    root = repo_root.resolve()
    folders = _lookup_folders(root, folder, limit, offset)
    catalog = _catalog_text(root)
    words = query.casefold().split()
    if not words and not folder:
        raw_lines = [l.rstrip("\r\n") for l in markdown_lines(catalog)]
        masked_lines = [l.rstrip("\r\n") for l in markdown_lines(markdown_structure_view(catalog))]
        matches = [
            f"wiki/index.md:{num}: {raw}"
            for num, (raw, masked) in enumerate(zip(raw_lines, masked_lines), 1)
            if masked.startswith("## ")
        ]
    else:
        rows = _catalog_rows(root, catalog, folders, folder, include_meta=True)
        matches = [
            f"wiki/index.md:{num}: {line}"
            for num, line, _ in rows
            if all(w in line.casefold() for w in words)
        ]
    selected = matches[offset : offset + limit]
    return _bounded_lookup_text([_result_header("Matches", len(matches), offset, len(selected)), *selected])


def _matching_excerpt(line: str, words: list[str]) -> str:
    """Keep an exact source window around the closest group of query matches."""
    if len(line) <= MAX_EXCERPT_CHARS:
        return line
    folded = line.casefold()
    offsets = [idx for idx, ch in enumerate(line) for _ in ch.casefold()]
    terms = set(words)
    hits = sorted(
        (offsets[m.start()], offsets[m.start() + len(w) - 1] + 1, w)
        for w in terms
        for m in re.finditer(r"(?=" + re.escape(w) + r")", folded)
    )
    latest: dict[str, tuple[int, int]] = {}
    best = (len(line) + 1, 0, len(line))
    for start, end, w in hits:
        latest[w] = (start, end)
        if len(latest) == len(terms):
            left = min(s[0] for s in latest.values())
            right = max(s[1] for s in latest.values())
            best = min(best, (right - left, left, right))
    width, left, _ = best
    padding = max(0, (MAX_EXCERPT_CHARS - width) // 2)
    start = max(0, min(left - padding, len(line) - MAX_EXCERPT_CHARS))
    end = start + MAX_EXCERPT_CHARS
    excerpt = line[start:end]
    missing = not all(w in excerpt.casefold() for w in terms)
    return (
        ("… " if start else "") + excerpt + (" …" if end < len(line) else "")
        + " [excerpt truncated]"
        + (" [some query terms omitted; open source line]" if missing else "")
    )


def lookup_wiki_content(
    repo_root: Path, query: str, folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    """Search cataloged entity bodies and return bounded navigation excerpts."""
    words = query.casefold().split()
    if not words:
        raise ValueError("content lookup requires a nonempty query")
    root = repo_root.resolve()
    folders = _lookup_folders(root, folder, limit, offset)
    rows = _catalog_rows(root, _catalog_text(root), folders, folder)
    matches: list[str] = []
    for _, _, relative in rows:
        path = root / relative
        try:
            text = path.read_text(encoding="utf-8")
            metadata, body = split_frontmatter(text)
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot search {relative}: {exc}") from exc
        # Fast pre-filter: skip masking/section-scanning pages missing any query word.
        folded_body = body.casefold()
        if not all(w in folded_body for w in words):
            continue
        excluded = section_spans(text, "Referenced by", "Related pages")
        title = (metadata or {}).get("title") or path.stem
        position = len(text) - len(body)
        number = len(markdown_lines(text[:position])) + 1 if position else 1
        section = title
        heading_lines = markdown_lines(authored_body_view(body))
        prose_lines = markdown_lines(authored_prose_view(body))
        for raw_line, h_line, p_line in zip(markdown_lines(body), heading_lines, prose_lines):
            skip = any(s <= position < e for s, e in excluded)
            h_match = HEADING_RE.match(h_line.rstrip("\r\n"))
            if h_match and not skip:
                p_match = HEADING_RE.match(p_line.rstrip("\r\n"))
                section = _TRAILING_HASH_RE.sub("", (p_match or h_match).group(2)).strip()
            if not skip and all(w in p_line.casefold() for w in words):
                excerpt = _matching_excerpt(p_line.rstrip("\r\n"), words)
                matches.append(f"{relative}:{number} | {title} | {section}\n  {excerpt}")
                break
            position += len(raw_line)
            number += 1
    selected = matches[offset : offset + limit]
    return _bounded_lookup_text([
        _result_header("Matching pages", len(matches), offset, len(selected)),
        "Catalog order, not relevance rank. Excerpts are navigation aids. "
        "Read page authority, confidence, qualifications, and evidence before answering.",
        *selected,
    ])


def lookup_wiki_glossary(
    repo_root: Path, query: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    """Search headed glossary definitions without loading all of wiki/glossary.md."""
    _validate_bounds(limit, offset)
    root = repo_root.resolve()
    rel = resolve_repo_path("wiki/glossary.md", repo_root=root, allowed_prefixes=("wiki",), resolved_root=root)
    text = (root / rel).read_text(encoding="utf-8")
    _, body = split_frontmatter(text)
    prefix_len = len(text) - len(body)
    line_offset = len(markdown_lines(text[:prefix_len])) + 1 if prefix_len else 1

    entries: list[tuple[int, str, str, str]] = []
    section = "Glossary"
    cur: tuple[int, str, str, list[str]] | None = None

    def flush() -> None:
        nonlocal cur
        if cur is not None:
            entries.append((cur[0], cur[1], cur[2], " ".join(s.strip() for s in cur[3] if s.strip())))
            cur = None

    for idx, masked_line in enumerate(markdown_lines(authored_prose_view(body))):
        stripped = masked_line.rstrip("\r\n")
        h = HEADING_RE.match(stripped)
        if h and len(h.group(1)) == 2:
            flush()
            section = _TRAILING_HASH_RE.sub("", h.group(2)).strip()
        elif h and len(h.group(1)) == 3:
            flush()
            cur = (line_offset + idx, section, _TRAILING_HASH_RE.sub("", h.group(2)).strip(), [])
        elif cur is not None:
            if stripped.strip() == "---":
                flush()
            else:
                cur[3].append(stripped)
    flush()

    words = query.casefold().split()
    if not words:
        matches = [f"wiki/glossary.md:{ln}: ### {term} ({sec})" for ln, sec, term, _ in entries]
    else:
        matches = []
        for ln, sec, term, masked_body in entries:
            if all(w in f"{term}\n{masked_body}".casefold() for w in words):
                folded_body = masked_body.casefold()
                body_words = [w for w in words if w in folded_body]
                if body_words:
                    excerpt = _matching_excerpt(masked_body, body_words)
                elif len(masked_body) > MAX_EXCERPT_CHARS:
                    excerpt = masked_body[:MAX_EXCERPT_CHARS] + " … [excerpt truncated]"
                else:
                    excerpt = masked_body
                matches.append(f"wiki/glossary.md:{ln} | {sec} | {term}\n  {excerpt}")
    selected = matches[offset : offset + limit]
    return _bounded_lookup_text([_result_header("Glossary matches", len(matches), offset, len(selected)), *selected])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("index", "content", "glossary"):
        c = sub.add_parser(name)
        c.add_argument("--query", required=name == "content", default="")
        if name != "glossary":
            c.add_argument("--folder", default="")
        c.add_argument("--limit", type=int, default=MAX_RESULTS)
        c.add_argument("--offset", type=int, default=0)
    args = ap.parse_args(argv)
    try:
        if args.command == "glossary":
            result = lookup_wiki_glossary(Path.cwd(), args.query, limit=args.limit, offset=args.offset)
        else:
            fn = lookup_wiki_index if args.command == "index" else lookup_wiki_content
            result = fn(Path.cwd(), args.query, args.folder, limit=args.limit, offset=args.offset)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    print(result, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
