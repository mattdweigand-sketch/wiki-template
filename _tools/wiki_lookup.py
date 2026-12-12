#!/usr/bin/env python3
"""Search wiki index, entity bodies, or glossary with relevance ranking and bounded output."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from _fs import resolve_repo_path, validate_repo_path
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
MAX_OUTPUT_CHARS = 12_000
MAX_EXCERPT_CHARS = 500
_ROW_RE = re.compile(r"^\|.*?\]\(([^)]+\.md)\)")
_TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")


def _bounded(lines: list[str]) -> str:
    text = "\n".join(lines) + "\n"
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    note = "\n[Output truncated; narrow the query or open the indicated file lines.]\n"
    return text[: MAX_OUTPUT_CHARS - len(note)] + note


def _validate_bounds(limit: int, offset: int) -> None:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")


def _folders(repo_root: Path, folder: str, limit: int, offset: int) -> dict[str, str]:
    _validate_bounds(limit, offset)
    cpath = repo_root / "_meta/entity-catalog.json"
    folders = load_entity_catalog(cpath if cpath.is_file() else None).folder_types
    if folder and folder not in folders:
        raise ValueError(f"unknown entity folder: {folder}")
    return folders


def _catalog_rows(
    root: Path, catalog: str, folders: dict[str, str], folder: str, *, include_meta: bool = False
) -> list[tuple[int, str, str]]:
    raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
    masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
    rows: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for num, (raw_line, masked_line) in enumerate(zip(raw_lines, masked_lines, strict=True), 1):
        m = _ROW_RE.match(masked_line)
        if not m:
            continue
        rm = _ROW_RE.match(raw_line)
        rel = rm.group(1) if rm else m.group(1)
        validate_repo_path("wiki/" + rel, allowed_prefixes=("wiki",))
        parts = rel.split("/")
        entity = len(parts) > 1 and parts[0] in folders
        meta = len(parts) == 1 and Path(rel).stem in META_PAGES
        if not entity and not (include_meta and meta):
            continue
        if folder and (not entity or parts[0] != folder):
            continue
        resolved = resolve_repo_path("wiki/" + rel, repo_root=root, allowed_prefixes=("wiki",))
        if resolved not in seen:
            rows.append((num, raw_line, resolved))
            seen.add(resolved)
    return rows


def _header(label: str, count: int, offset: int, returned: int) -> str:
    h = f"{label}: {count}; offset: {offset}; returned: {returned}."
    return h + (f" Use --offset {offset + returned} for the next page." if offset + returned < count else "")


def _matching_excerpt(line: str, words: list[str]) -> str:
    if len(line) <= MAX_EXCERPT_CHARS:
        return line
    folded = line.casefold()
    pos = min((folded.find(w) for w in words if w in folded), default=0)
    start = max(0, min(pos - MAX_EXCERPT_CHARS // 4, len(line) - MAX_EXCERPT_CHARS))
    end = start + MAX_EXCERPT_CHARS
    return ("… " if start else "") + line[start:end] + (" …" if end < len(line) else "") + " [excerpt truncated]"


def _entity_priority(rel: str, folder_filter: str) -> int:
    """Rank non-source entity pages ahead of raw source summaries unless filtering sources/."""
    if folder_filter:
        return 0
    return 1 if rel.startswith("wiki/sources/") else 0


def lookup_wiki_index(
    repo_root: Path, query: str = "", folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    catalog = (root / resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
    words = query.casefold().split()
    if not words and not folder:
        raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
        masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
        matches = [
            f"wiki/index.md:{num}: {raw}"
            for num, (raw, m) in enumerate(zip(raw_lines, masked_lines, strict=True), 1)
            if m.startswith("## ")
        ]
    else:
        rows = _catalog_rows(root, catalog, folders, folder, include_meta=True)
        scored: list[tuple[tuple[int, int, int, int], str]] = []
        for idx, (num, line, rel) in enumerate(rows):
            low = line.casefold()
            hit_count = sum(1 for w in words if w in low)
            if words and hit_count < len(words):
                continue
            stem_hits = sum(1 for w in words if w in Path(rel).stem.casefold())
            scored.append(((_entity_priority(rel, folder), -stem_hits, -hit_count, idx), f"wiki/index.md:{num}: {line}"))
        if not scored and len(words) > 1:
            for idx, (num, line, rel) in enumerate(rows):
                low = line.casefold()
                hit_count = sum(1 for w in words if w in low)
                if hit_count:
                    stem_hits = sum(1 for w in words if w in Path(rel).stem.casefold())
                    scored.append(((_entity_priority(rel, folder), -hit_count, -stem_hits, idx), f"wiki/index.md:{num}: {line}"))
        scored.sort(key=lambda item: item[0])
        matches = [text for _, text in scored]
    selected = matches[offset : offset + limit]
    return _bounded([_header("Matches", len(matches), offset, len(selected)), *selected])


def lookup_wiki_content(
    repo_root: Path, query: str, folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    words = query.casefold().split()
    if not words:
        raise ValueError("content lookup requires a nonempty query")
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    catalog = (root / resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
    rows = _catalog_rows(root, catalog, folders, folder)

    exact: list[tuple[tuple[int, int, int], str]] = []
    partial: list[tuple[tuple[int, int, int, int], str]] = []
    for idx, (_, _, rel) in enumerate(rows):
        path = root / rel
        text = path.read_text(encoding="utf-8")
        meta, body = split_frontmatter(text)
        title = (meta or {}).get("title") or path.stem
        coarse = f"{path.stem}\n{title}\n{body}".casefold()
        if not any(w in coarse for w in words):
            continue

        excluded = section_spans(text, "Referenced by", "Related pages")
        pos = len(text) - len(body)
        num = len(markdown_lines(text[:pos])) + 1 if pos else 1
        section = title
        prose_entries: list[tuple[int, str, str]] = []
        for raw_line, h_line, p_line in zip(
            markdown_lines(body),
            markdown_lines(authored_body_view(body)),
            markdown_lines(authored_prose_view(body)),
            strict=True,
        ):
            skip = any(s <= pos < e for s, e in excluded)
            if not skip:
                if hm := HEADING_RE.match(h_line.rstrip("\r\n")):
                    pm = HEADING_RE.match(p_line.rstrip("\r\n"))
                    section = _TRAILING_HASH_RE.sub("", (pm or hm).group(2)).strip()
                prose_entries.append((num, section, p_line.rstrip("\r\n")))
            pos += len(raw_line)
            num += 1

        title_blob = f"{path.stem}\n{title}".casefold()
        prose_blob = "\n".join(line for _, _, line in prose_entries).casefold()
        searchable = f"{title_blob}\n{prose_blob}"
        matched_words = [w for w in words if w in searchable]
        if not matched_words:
            continue
        is_exact = len(matched_words) == len(words)
        if not is_exact and len(words) == 1:
            continue

        title_hit = int(all(w in title_blob for w in matched_words))
        best_line: tuple[int, str, str, int] | None = None
        first_prose: tuple[int, str, str] | None = None
        for ln, sec, line in prose_entries:
            if first_prose is None and line.strip() and not line.lstrip().startswith("#"):
                first_prose = (ln, sec, line)
            lc = sum(1 for w in matched_words if w in line.casefold())
            if lc and (best_line is None or lc > best_line[3]):
                best_line = (ln, sec, _matching_excerpt(line, matched_words), lc)
                if lc == len(words):
                    break

        if best_line is not None:
            ln, sec, exc, _ = best_line
        elif title_hit:
            ln, sec, exc = (first_prose[0], first_prose[1], _matching_excerpt(first_prose[2], matched_words)) if first_prose else (1, title, title)
        else:
            continue
        entry = f"{rel}:{ln} | {title} | {sec}\n  {exc}"
        prio = _entity_priority(rel, folder)
        if is_exact:
            exact.append(((prio, -title_hit, idx), entry))
        else:
            partial.append(((prio, -len(matched_words), -title_hit, idx), entry))

    ranked = [e for _, e in sorted(exact, key=lambda x: x[0])]
    fallback_note: list[str] = []
    if not ranked and partial:
        ranked = [e for _, e in sorted(partial, key=lambda x: x[0])]
        fallback_note = ["No page matched all query terms; showing closest partial matches."]
    selected = ranked[offset : offset + limit]
    return _bounded([
        _header("Matching pages", len(ranked), offset, len(selected)),
        "Ranked with entity pages before source summaries and title matches prioritized. "
        "Read page authority, confidence, and evidence before answering.",
        *fallback_note,
        *selected,
    ])


def lookup_wiki_glossary(
    repo_root: Path, query: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    _validate_bounds(limit, offset)
    root = repo_root.resolve()
    text = (root / resolve_repo_path("wiki/glossary.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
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

    for idx, line in enumerate(markdown_lines(authored_prose_view(body))):
        s = line.rstrip("\r\n")
        if h := HEADING_RE.match(s):
            if len(h.group(1)) == 2:
                flush()
                section = _TRAILING_HASH_RE.sub("", h.group(2)).strip()
            elif len(h.group(1)) == 3:
                flush()
                cur = (line_offset + idx, section, _TRAILING_HASH_RE.sub("", h.group(2)).strip(), [])
        elif cur is not None:
            if s.strip() == "---":
                flush()
            else:
                cur[3].append(s)
    flush()

    words = query.casefold().split()
    if not words:
        matches = [f"wiki/glossary.md:{ln}: ### {term} ({sec})" for ln, sec, term, _ in entries]
    else:
        matches = [
            f"wiki/glossary.md:{ln} | {sec} | {term}\n  {_matching_excerpt(mbody, [w for w in words if w in mbody.casefold()] or words)}"
            for ln, sec, term, mbody in entries
            if all(w in f"{term}\n{mbody}".casefold() for w in words)
        ]
    selected = matches[offset : offset + limit]
    return _bounded([_header("Glossary matches", len(matches), offset, len(selected)), *selected])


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
