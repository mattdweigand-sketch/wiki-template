#!/usr/bin/env python3
"""Search wiki index, entity bodies, or glossary with word-boundary ranking and bounded output."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from _fs import load_folder_types, resolve_repo_path, validate_repo_path
from _wiki_parse import HEADING_RE, META_PAGES, ParsedPage, markdown_lines, markdown_structure_view, mask_markdown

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


def _folders(repo_root: Path, folder: str, limit: int, offset: int) -> dict[str, str]:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")
    folders = load_folder_types(repo_root)
    if folder and folder not in folders:
        raise ValueError(f"unknown entity folder: {folder}")
    return folders


def _compile_terms(words: list[str]) -> list[tuple[re.Pattern[str], re.Pattern[str]]]:
    return [(re.compile(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])"), re.compile(rf"(?<![a-z0-9]){re.escape(w)}")) for w in words]


def _catalog_rows(root: Path, catalog: str, folders: dict[str, str], folder: str, *, include_meta: bool = False) -> list[tuple[int, str, str]]:
    wiki_root = (root / "wiki").resolve()
    raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
    masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
    rows: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for num, (raw_line, masked_line) in enumerate(zip(raw_lines, masked_lines, strict=True), 1):
        if not (m := _ROW_RE.match(masked_line)):
            continue
        rm = _ROW_RE.match(raw_line)
        rel = rm.group(1) if rm else m.group(1)
        canon = validate_repo_path("wiki/" + rel, allowed_prefixes=("wiki",))
        parts = rel.split("/")
        entity = len(parts) > 1 and parts[0] in folders
        meta = len(parts) == 1 and Path(rel).stem in META_PAGES
        if (not entity and not (include_meta and meta)) or (folder and (not entity or parts[0] != folder)) or canon in seen:
            continue
        target = root / canon
        if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(wiki_root):
            raise ValueError(f"unsafe or missing catalog path: {canon}")
        rows.append((num, raw_line, canon))
        seen.add(canon)
    return rows


def _header(label: str, count: int, offset: int, returned: int) -> str:
    h = f"{label}: {count}; offset: {offset}; returned: {returned}."
    return h + (f" Use --offset {offset + returned} for the next page." if offset + returned < count else "")


def _excerpt(line: str, prefix_res: list[re.Pattern[str]]) -> str:
    if len(line) <= MAX_EXCERPT_CHARS:
        return line
    folded = line.casefold()
    pos = min((m.start() for rx in prefix_res if (m := rx.search(folded))), default=0)
    start = max(0, min(pos - MAX_EXCERPT_CHARS // 4, len(line) - MAX_EXCERPT_CHARS))
    end = start + MAX_EXCERPT_CHARS
    return ("… " if start else "") + line[start:end] + (" …" if end < len(line) else "") + " [excerpt truncated]"


def _prio(rel: str, folder: str) -> int:
    return 0 if folder else int(rel.startswith("wiki/sources/"))


def lookup_wiki_index(repo_root: Path, query: str = "", folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0) -> str:
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    catalog = (root / resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
    words = query.casefold().split()
    if not words and not folder:
        raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
        masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
        matches = [f"wiki/index.md:{n}: {r}" for n, (r, m) in enumerate(zip(raw_lines, masked_lines, strict=True), 1) if m.startswith("## ")]
    else:
        terms = _compile_terms(words)
        exact: list[tuple[tuple[int, int, int, int], str]] = []
        partial: list[tuple[tuple[int, int, int, int, int], str]] = []
        for idx, (num, line, rel) in enumerate(_catalog_rows(root, catalog, folders, folder, include_meta=True)):
            low, stem = line.casefold(), Path(rel).stem.casefold()
            pre_hits = sum(1 for _, pre in terms if pre.search(low))
            if words and not pre_hits:
                continue
            wh_hits = sum(1 for wh, _ in terms if wh.search(low))
            st_hits = sum(1 for _, pre in terms if pre.search(stem))
            row = f"wiki/index.md:{num}: {line}"
            if not words or pre_hits == len(words):
                exact.append(((_prio(rel, folder), -st_hits, -wh_hits, idx), row))
            elif len(words) > 1:
                partial.append(((_prio(rel, folder), -pre_hits, -wh_hits, -st_hits, idx), row))
        matches = (
            [t for _, t in sorted(exact, key=lambda x: x[0])]
            if exact
            else [t for _, t in sorted(partial, key=lambda x: x[0])]
        )
    selected = matches[offset : offset + limit]
    return _bounded([_header("Matches", len(matches), offset, len(selected)), *selected])


def lookup_wiki_content(repo_root: Path, query: str, folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0) -> str:
    words = query.casefold().split()
    if not words:
        raise ValueError("content lookup requires a nonempty query")
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    catalog = (root / resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
    terms = _compile_terms(words)
    exact: list[tuple[tuple[int, int, int, int], str]] = []
    partial: list[tuple[tuple[int, int, int, int, int], str]] = []

    for idx, (_, _, rel) in enumerate(_catalog_rows(root, catalog, folders, folder)):
        path = root / rel
        text = path.read_text(encoding="utf-8")
        if not any(w in f"{path.stem}\n{text}".casefold() for w in words):
            continue
        parsed = ParsedPage(path, text)
        title = (parsed.fm or {}).get("title") or path.stem
        meta_blob = f"{path.stem}\n{title}\n{' '.join(parsed.fm_lists.get('tags', ()))}\n{' '.join(parsed.fm_lists.get('agent_use_cases', ()))}".casefold()

        section = title
        prose: list[tuple[int, str, str]] = []
        for ln, raw_line, vis_line in parsed.evidentiary_line_views():
            s = raw_line.rstrip("\r\n")
            if hm := HEADING_RE.match(vis_line.rstrip("\r\n")):
                rm = HEADING_RE.match(s)
                section = _TRAILING_HASH_RE.sub("", (rm or hm).group(2)).strip()
            prose.append((ln, section, s))

        searchable = f"{meta_blob}\n" + "\n".join(line for _, _, line in prose).casefold()
        matched = [(wh, pre) for wh, pre in terms if pre.search(searchable)]
        is_exact = len(matched) == len(words)
        if not matched or (not is_exact and len(words) == 1):
            continue
        wh_hits = sum(1 for wh, _ in matched if wh.search(searchable))
        meta_hit = int(all(pre.search(meta_blob) for _, pre in matched))
        pre_res = [pre for _, pre in matched]

        best: tuple[int, str, str, int] | None = None
        first_p: tuple[int, str, str] | None = None
        for ln, sec, line in prose:
            if first_p is None and line.strip() and not line.lstrip().startswith("#"):
                first_p = (ln, sec, line)
            if (lc := sum(1 for pre in pre_res if pre.search(line.casefold()))) and (best is None or lc > best[3]):
                best = (ln, sec, _excerpt(line, pre_res), lc)
                if lc == len(words):
                    break
        if best is not None:
            ln, sec, exc, _ = best
        elif meta_hit:
            ln, sec, exc = (first_p[0], first_p[1], _excerpt(first_p[2], pre_res)) if first_p else (1, title, title)
        else:
            continue
        entry = f"{rel}:{ln} | {title} | {sec}\n  {exc}"
        if is_exact:
            exact.append(((_prio(rel, folder), -meta_hit, -wh_hits, idx), entry))
        else:
            partial.append(((_prio(rel, folder), -len(matched), -wh_hits, -meta_hit, idx), entry))

    ranked = [e for _, e in sorted(exact, key=lambda x: x[0])]
    note: list[str] = []
    if not ranked and partial:
        ranked = [e for _, e in sorted(partial, key=lambda x: x[0])]
        note = ["No page matched all query terms; showing closest partial matches."]
    selected = ranked[offset : offset + limit]
    return _bounded([
        _header("Matching pages", len(ranked), offset, len(selected)),
        "Ranked with entity pages before source summaries and title/tag/use-case matches prioritized. "
        "Read page authority, confidence, and evidence before answering.",
        *note, *selected,
    ])


def lookup_wiki_glossary(repo_root: Path, query: str = "", *, limit: int = MAX_RESULTS, offset: int = 0) -> str:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")
    root = repo_root.resolve()
    text = (root / resolve_repo_path("wiki/glossary.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
    parsed = ParsedPage(root / "wiki/glossary.md", text)
    prefix_len = len(text) - len(parsed.body)
    line_offset = len(markdown_lines(text[:prefix_len])) + 1 if prefix_len else 1

    entries: list[tuple[int, str, str, str]] = []
    section = "Glossary"
    cur: tuple[int, str, str] | None = None
    cur_lines: list[str] = []

    def flush() -> None:
        nonlocal cur
        if cur is not None:
            entries.append((cur[0], cur[1], cur[2], " ".join(s.strip() for s in cur_lines if s.strip())))
            cur = None
            cur_lines.clear()

    prose = mask_markdown(parsed.body, mask_frontmatter=False, mask_inline_code=False).replace("\x00", " ")
    for idx, line in enumerate(markdown_lines(prose)):
        s = line.rstrip("\r\n")
        if h := HEADING_RE.match(s):
            if len(h.group(1)) in {2, 3}:
                flush()
                heading = _TRAILING_HASH_RE.sub("", h.group(2)).strip()
                if len(h.group(1)) == 2:
                    section = heading
                else:
                    cur = (line_offset + idx, section, heading)
        elif cur is not None:
            if s.strip() == "---":
                flush()
            else:
                cur_lines.append(s)
    flush()

    words = query.casefold().split()
    if not words:
        matches = [f"wiki/glossary.md:{ln}: ### {term} ({sec})" for ln, sec, term, _ in entries]
    else:
        pre_res = [pre for _, pre in _compile_terms(words)]
        matches = [
            f"wiki/glossary.md:{ln} | {sec} | {term}\n  {_excerpt(body, pre_res)}"
            for ln, sec, term, body in entries
            if all(pre.search(f"{term}\n{body}".casefold()) for pre in pre_res)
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
            res = lookup_wiki_glossary(Path.cwd(), args.query, limit=args.limit, offset=args.offset)
        else:
            fn = lookup_wiki_index if args.command == "index" else lookup_wiki_content
            res = fn(Path.cwd(), args.query, args.folder, limit=args.limit, offset=args.offset)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    print(res, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
