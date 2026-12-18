#!/usr/bin/env python3
"""Fast SQLite FTS5 wiki search (query, index, glossary, backlinks) with BM25 ranking."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from _fs import load_folder_types, resolve_repo_path, validate_repo_path
from _wiki_parse import (
    HEADING_RE,
    LINK_RE,
    META_PAGES,
    ParsedPage,
    markdown_lines,
    markdown_structure_view,
    mask_markdown,
)

MAX_RESULTS = 12
MAX_OUTPUT_CHARS = 12_000
MAX_EXCERPT_CHARS = 500
_SCHEMA_VERSION = "4"
_CACHE_REL = Path("tmp/wiki-search.sqlite")
_SEARCHABLE_META = frozenset({"overview", "contradictions", "sourcing-queue", "synthesis", "primer", "domain"})
_ROW_RE = re.compile(r"^\|.*?\]\(([^)]+\.md)\)\s*\|\s*(.*?)\s*\|$")
_TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")
_POSSESSIVE_RE = re.compile(r"([a-z0-9])['’]s\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset({
    "a", "about", "all", "am", "an", "and", "any", "are", "as", "at", "be", "been", "being",
    "but", "by", "can", "could", "did", "do", "does", "doing", "for", "from", "had", "has",
    "have", "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "no", "not", "of",
    "on", "or", "our", "out", "over", "should", "so", "some", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "to", "up", "us", "was", "we", "were",
    "what", "when", "where", "which", "who", "why", "will", "with", "would", "you", "your",
})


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


def _header(label: str, count: int, offset: int, returned: int) -> str:
    h = f"{label}: {count}; offset: {offset}; returned: {returned}."
    return h + (f" Use --offset {offset + returned} for the next page." if offset + returned < count else "")


def _tokenize(text: str, *, drop_stopwords: bool = True) -> list[str]:
    norm = _POSSESSIVE_RE.sub(r"\1", text.casefold())
    raw = _TOKEN_RE.findall(norm)
    if not raw:
        return []
    if not drop_stopwords:
        return raw
    kept = [t for t in raw if t not in _STOPWORDS]
    return kept or raw


def _load_alias_groups(repo_root: Path) -> list[list[str]]:
    path = repo_root / "_meta/aliases.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        groups = data.get("groups", []) if isinstance(data, dict) else []
        out: list[list[str]] = []
        for g in groups:
            if isinstance(g, list):
                cleaned = [str(item).strip().casefold() for item in g if str(item).strip()]
                if len(cleaned) >= 2:
                    out.append(cleaned)
        return out
    except (OSError, ValueError):
        return []


def _catalog_rows(
    root: Path, catalog: str, folders: dict[str, str], folder: str, *, include_meta: bool = False
) -> list[tuple[int, str, str, str]]:
    wiki_root = (root / "wiki").resolve()
    raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
    masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
    rows: list[tuple[int, str, str, str]] = []
    seen: set[str] = set()
    for num, (raw_line, masked_line) in enumerate(zip(raw_lines, masked_lines, strict=True), 1):
        if not (m := _ROW_RE.match(masked_line)):
            continue
        rm = _ROW_RE.match(raw_line)
        rel = rm.group(1) if rm else m.group(1)
        summary = rm.group(2).strip() if rm else m.group(2).strip()
        canon = validate_repo_path("wiki/" + rel, allowed_prefixes=("wiki",))
        parts = rel.split("/")
        entity = len(parts) > 1 and parts[0] in folders
        meta = len(parts) == 1 and Path(rel).stem in META_PAGES
        if (not entity and not (include_meta and meta)) or (folder and (not entity or parts[0] != folder)) or canon in seen:
            continue
        target = root / canon
        if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(wiki_root):
            raise ValueError(f"unsafe or missing catalog path: {canon}")
        rows.append((num, raw_line, canon, summary))
        seen.add(canon)
    return rows


def _parse_glossary_entries(repo_root: Path) -> list[tuple[int, str, str, str]]:
    gpath = repo_root / "wiki/glossary.md"
    if not gpath.is_file() or gpath.is_symlink():
        return []
    text = gpath.read_text(encoding="utf-8")
    parsed = ParsedPage(gpath, text)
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
    return entries


def _extract_sections(parsed: ParsedPage, title: str) -> list[tuple[str, int, int, str]]:
    sections: list[tuple[str, int, int, list[str]]] = []
    cur_heading = title
    cur_start: int | None = None
    cur_end = 1
    cur_lines: list[str] = []

    def flush() -> None:
        if cur_start is not None and cur_lines:
            sections.append((cur_heading, cur_start, cur_end, list(cur_lines)))
            cur_lines.clear()

    for ln, raw_line, vis_line in parsed.evidentiary_line_views():
        s = raw_line.rstrip("\r\n")
        if hm := HEADING_RE.match(vis_line.rstrip("\r\n")):
            flush()
            rm = HEADING_RE.match(s)
            cur_heading = _TRAILING_HASH_RE.sub("", (rm or hm).group(2)).strip()
            cur_start = ln
            cur_end = ln
        else:
            if cur_start is None:
                cur_start = ln
            cur_end = ln
            cur_lines.append(s)
    flush()
    return [(h, st, en, "\n".join(ls)) for h, st, en, ls in sections]


def _collect_watched_files(root: Path, folders: dict[str, str]) -> dict[str, tuple[int, int]]:
    watched: dict[str, tuple[int, int]] = {}
    wiki_root = root / "wiki"
    for p in (root / "_meta/aliases.json", wiki_root / "index.md", wiki_root / "glossary.md"):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            watched[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    for name in sorted(_SEARCHABLE_META):
        p = wiki_root / f"{name}.md"
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            watched[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    for folder in sorted(folders):
        fdir = wiki_root / folder
        if not fdir.is_dir() or fdir.is_symlink():
            continue
        for p in sorted(fdir.iterdir()):
            if not p.is_symlink() and p.is_file() and p.suffix == ".md":
                st = p.stat()
                watched[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    return watched


def _is_cache_fresh(db_path: Path, watched: dict[str, tuple[int, int]]) -> bool:
    if db_path.is_symlink() or not db_path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
            if not row or row[0] != _SCHEMA_VERSION:
                return False
            cached = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT rel, mtime_ns, size FROM files")}
            return cached == watched
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _rebuild_cache(root: Path, db_path: Path, folders: dict[str, str], watched: dict[str, tuple[int, int]]) -> None:
    if db_path.parent.is_symlink() or db_path.is_symlink():
        raise ValueError(f"symlink not permitted for search cache: {_CACHE_REL}")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(f".{db_path.name}.{os.getpid()}.tmp")
    if tmp_path.is_symlink():
        raise ValueError(f"symlink not permitted for search cache temp path: {tmp_path.name}")
    if tmp_path.exists():
        tmp_path.unlink()

    idx_path = root / "wiki/index.md"
    if idx_path.is_symlink():
        raise ValueError("symlink not permitted: wiki/index.md")
    catalog = idx_path.read_text(encoding="utf-8") if idx_path.is_file() else ""
    row_map: dict[str, tuple[int, str, str]] = {}
    if catalog:
        for num, raw_line, canon, summary in _catalog_rows(root, catalog, folders, "", include_meta=True):
            row_map[canon] = (num, raw_line, summary)

    conn = sqlite3.connect(tmp_path)
    try:
        conn.executescript(
            """
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;
            CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            CREATE TABLE files (rel TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL);
            CREATE TABLE docs (
                rel TEXT PRIMARY KEY,
                folder TEXT NOT NULL,
                stem TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                index_line_no INTEGER NOT NULL,
                index_raw TEXT NOT NULL,
                freshness TEXT NOT NULL,
                is_meta INTEGER NOT NULL,
                is_source INTEGER NOT NULL,
                is_deprecated INTEGER NOT NULL
            );
            CREATE VIRTUAL TABLE docs_fts USING fts5(
                rel UNINDEXED,
                stem,
                title,
                aliases,
                tags,
                use_cases,
                headings,
                summary,
                body,
                tokenize = 'porter unicode61'
            );
            CREATE TABLE sections (
                rel TEXT NOT NULL,
                idx INTEGER NOT NULL,
                heading TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                text TEXT NOT NULL,
                PRIMARY KEY (rel, idx)
            );
            CREATE VIRTUAL TABLE glossary_fts USING fts5(
                line_no UNINDEXED,
                section,
                term,
                body,
                tokenize = 'porter unicode61'
            );
            CREATE TABLE links (
                src_rel TEXT NOT NULL,
                src_folder TEXT NOT NULL,
                src_stem TEXT NOT NULL,
                dst_slug TEXT NOT NULL
            );
            CREATE INDEX idx_links_dst ON links(dst_slug);
            """
        )
        conn.execute("INSERT INTO meta(k, v) VALUES ('schema_version', ?)", (_SCHEMA_VERSION,))
        conn.executemany(
            "INSERT INTO files(rel, mtime_ns, size) VALUES (?, ?, ?)",
            [(rel, mt, sz) for rel, (mt, sz) in watched.items()],
        )

        # Build doc list: all entity pages + core searchable meta pages
        doc_rels: list[str] = []
        for rel in sorted(watched):
            if not rel.startswith("wiki/") or not rel.endswith(".md"):
                continue
            sub = rel[len("wiki/") :]
            parts = sub.split("/")
            if len(parts) == 2 and parts[0] in folders:
                doc_rels.append(rel)
            elif len(parts) == 1 and Path(sub).stem in _SEARCHABLE_META:
                doc_rels.append(rel)

        docs_rows: list[tuple[Any, ...]] = []
        fts_rows: list[tuple[Any, ...]] = []
        sec_rows: list[tuple[Any, ...]] = []
        link_rows: list[tuple[str, str, str, str]] = []

        for rel in doc_rels:
            path = root / rel
            text = path.read_text(encoding="utf-8")
            parsed = ParsedPage(path, text)
            fm = parsed.fm or {}
            stem = path.stem
            parts = rel[len("wiki/") :].split("/")
            is_meta = int(len(parts) == 1)
            folder = "wiki root" if is_meta else parts[0]
            is_source = int(folder == "sources")
            title = fm.get("title", "").strip() or stem
            idx_no, idx_raw, summary = row_map.get(rel, (0, "", fm.get("summary", "").strip()))
            freshness = fm.get("authority_freshness", "").strip().casefold()
            is_deprecated = int(freshness == "deprecated" or summary.casefold().startswith("superseded"))

            aliases = " ".join(parsed.fm_lists.get("aliases", ()))
            tags = " ".join(parsed.fm_lists.get("tags", ()))
            use_cases = " ".join(parsed.fm_lists.get("agent_use_cases", ()))
            sections = _extract_sections(parsed, title)
            headings = " ".join(h for h, _, _, _ in sections)
            body_text = "\n".join(t for _, _, _, t in sections)

            docs_rows.append((rel, folder, stem, title, summary, idx_no, idx_raw, freshness, is_meta, is_source, is_deprecated))
            fts_rows.append((rel, stem.replace("-", " "), title, aliases, tags, use_cases, headings, summary, body_text))
            for sidx, (h, st, en, stext) in enumerate(sections):
                sec_rows.append((rel, sidx, h, st, en, stext))
            for dst in set(LINK_RE.findall(parsed.authored_link_view)):
                if dst != stem and not dst.endswith("/"):
                    link_rows.append((rel, folder, stem, dst))

        conn.executemany(
            "INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            docs_rows,
        )
        conn.executemany(
            "INSERT INTO docs_fts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            fts_rows,
        )
        conn.executemany(
            "INSERT INTO sections VALUES (?, ?, ?, ?, ?, ?)",
            sec_rows,
        )
        conn.executemany(
            "INSERT INTO links VALUES (?, ?, ?, ?)",
            link_rows,
        )

        glossary_entries = _parse_glossary_entries(root)
        conn.executemany(
            "INSERT INTO glossary_fts(line_no, section, term, body) VALUES (?, ?, ?, ?)",
            glossary_entries,
        )
        conn.commit()
    except BaseException:
        conn.close()
        tmp_path.unlink(missing_ok=True)
        raise
    conn.close()
    os.replace(tmp_path, db_path)


def _open_db(root: Path, folders: dict[str, str]) -> sqlite3.Connection:
    db_path = root / _CACHE_REL
    if db_path.parent.is_symlink() or db_path.is_symlink():
        raise ValueError(f"symlink not permitted for search cache: {_CACHE_REL}")
    watched = _collect_watched_files(root, folders)
    if not _is_cache_fresh(db_path, watched):
        _rebuild_cache(root, db_path, folders, watched)
    return sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)


def _fts_term(phrase: str) -> str:
    toks = _TOKEN_RE.findall(phrase.casefold())
    if not toks:
        return ""
    if len(toks) == 1:
        t = toks[0]
        return f'("{t}" OR {t}*)' if len(t) >= 4 else f'"{t}"'
    return '"' + " ".join(toks) + '"'


def _build_term_groups(tokens: list[str], alias_groups: list[list[str]]) -> list[list[str]]:
    # Build lookup from normalized single token or bigram -> alias group
    phrase_map: dict[str, list[str]] = {}
    for g in alias_groups:
        for member in g:
            key = " ".join(_TOKEN_RE.findall(member))
            if key:
                phrase_map[key] = g

    groups: list[list[str]] = []
    i = 0
    n = len(tokens)
    while i < n:
        if i + 1 < n and (bg := f"{tokens[i]} {tokens[i + 1]}") in phrase_map:
            groups.append(phrase_map[bg])
            i += 2
            continue
        tok = tokens[i]
        if tok in phrase_map:
            groups.append(phrase_map[tok])
        else:
            groups.append([tok])
        i += 1
    return list({tuple(g): g for g in groups}.values())


def _groups_to_fts(groups: list[list[str]], *, operator: str) -> str:
    clauses: list[str] = []
    for g in groups:
        parts = [expr for member in g if (expr := _fts_term(member))]
        if parts:
            clauses.append("(" + " OR ".join(dict.fromkeys(parts)) + ")")
    return f" {operator} ".join(clauses)


def _select_section_snippet(
    conn: sqlite3.Connection, rel: str, title: str, groups: list[list[str]]
) -> tuple[int, int, str, str]:
    rows = conn.execute(
        "SELECT heading, start_line, end_line, text FROM sections WHERE rel = ? ORDER BY idx",
        (rel,),
    ).fetchall()
    if not rows:
        return 1, 1, title, title

    # Compile regexes for each term group (word-prefix match for fast snippet scoring)
    group_res = [
        [re.compile(rf"(?<![a-z0-9]){re.escape(m[: max(3, len(m) - 2)] if len(m) > 5 else m)}") for m in g if m]
        for g in groups
    ]

    def count_group_hits(blob: str) -> int:
        folded = blob.casefold()
        return sum(1 for rxs in group_res if any(rx.search(folded) for rx in rxs))

    best_sec = rows[0]
    best_score = (-1, -1, 0)
    for idx, (heading, st, en, text) in enumerate(rows):
        h_hits = count_group_hits(heading)
        t_hits = count_group_hits(f"{heading}\n{text}")
        sec_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        is_prose_lead = (
            idx == 0 and heading == title and bool(sec_lines) and not sec_lines[0].startswith(("|", "- ", "* ", "+ "))
        )
        eff_hits = t_hits + (
            1 if (is_prose_lead and h_hits >= 1 and t_hits > h_hits and t_hits + 1 < len(groups)) else 0
        )
        score = (eff_hits, h_hits, -st)
        if score > best_score:
            best_score = score
            best_sec = (heading, st, en, text)

    heading, st, en, text = best_sec
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return st, en, heading, heading

    best_idx = max(range(len(lines)), key=lambda i: count_group_hits(lines[i]))
    lead = lines[0]
    is_prose_lead = not lead.startswith(("|", "- ", "* ", "+ "))
    if best_idx > 0 and is_prose_lead:
        lead_budget = 260
        lead_part = lead if len(lead) <= lead_budget else lead[: lead_budget - 2].rstrip() + " …"
        tail_part = " ".join(lines[best_idx : min(len(lines), best_idx + 2)])
        sep = " … " if (best_idx > 1 and not lead_part.endswith("…")) else " "
        snippet = f"{lead_part}{sep}{tail_part}"
    else:
        lo = max(0, best_idx - 1)
        hi = min(len(lines), best_idx + 3)
        snippet = " ".join(lines[lo:hi])
    if len(snippet) > MAX_EXCERPT_CHARS:
        snippet = snippet[: MAX_EXCERPT_CHARS - 20].rstrip() + " … [excerpt truncated]"
    return st, en, heading, snippet


def _score_and_rank_docs(
    conn: sqlite3.Connection,
    query: str,
    folder: str,
    *,
    include_meta: bool,
    alias_groups: list[list[str]],
) -> tuple[list[dict[str, Any]], bool]:
    tokens = _tokenize(query, drop_stopwords=True)
    if not tokens:
        return [], False
    groups = _build_term_groups(tokens, alias_groups)
    and_expr = _groups_to_fts(groups, operator="AND")
    or_expr = _groups_to_fts(groups, operator="OR")

    where_parts = ["docs_fts MATCH ?"]
    base_params: list[Any] = []
    if folder:
        where_parts.append("d.folder = ?")
        base_params.append(folder)
    elif not include_meta:
        where_parts.append("d.is_meta = 0")
    where_sql = " AND ".join(where_parts)

    sql = (
        "SELECT d.rel, d.folder, d.stem, d.title, d.summary, d.index_line_no, d.index_raw, "
        "d.freshness, d.is_meta, d.is_source, d.is_deprecated, "
        "bm25(docs_fts, 0.0, 14.0, 12.0, 10.0, 7.0, 6.0, 5.0, 4.0, 1.0) AS rank_score "
        "FROM docs_fts JOIN docs d ON docs_fts.rel = d.rel "
        f"WHERE {where_sql} "
        "ORDER BY rank_score"
    )

    try:
        and_rows = conn.execute(sql, [and_expr, *base_params]).fetchall()
    except sqlite3.Error:
        and_rows = []
    and_rels = {row[0] for row in and_rows}
    raw_rows = list(and_rows)
    used_partial = False
    group_hits: dict[str, int] | None = None
    should_broaden = (not and_rows and len(groups) > 1) or (len(groups) >= 3 and len(and_rows) < 5)
    if should_broaden and or_expr:
        used_partial = not and_rows
        try:
            or_rows = conn.execute(sql, [or_expr, *base_params]).fetchall()
        except sqlite3.Error:
            or_rows = []
        or_extra = [row for row in or_rows if row[0] not in and_rels]
        if or_extra:
            group_hits = {}
            rel_sql = f"SELECT d.rel FROM docs_fts JOIN docs d ON docs_fts.rel = d.rel WHERE {where_sql}"
            for g in groups:
                g_expr = _groups_to_fts([g], operator="OR")
                if not g_expr:
                    continue
                try:
                    for (matched_rel,) in conn.execute(rel_sql, [g_expr, *base_params]).fetchall():
                        group_hits[matched_rel] = group_hits.get(matched_rel, 0) + 1
                except sqlite3.Error:
                    continue
            min_hits = 2 if and_rows else 1
            raw_rows.extend(row for row in or_extra if group_hits.get(row[0], 0) >= min_hits)

    norm_q = " ".join(tokens)
    token_set = set(tokens)
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in raw_rows:
        rel, fld, stem, title, summary, idx_no, idx_raw, freshness, is_meta, is_source, is_dep, raw_bm25 = row
        # FTS5 bm25() returns negative scores (more negative = better)
        score = max(0.01, -float(raw_bm25))
        if group_hits is not None:
            matched_groups = len(groups) if rel in and_rels else max(1, group_hits.get(rel, 1))
            cov = matched_groups / len(groups)
            score *= 0.15 + 0.85 * (cov * cov)
        stem_tokens = _TOKEN_RE.findall(stem.casefold())
        title_tokens = _TOKEN_RE.findall(_POSSESSIVE_RE.sub(r"\1", title.casefold()))
        stem_str = " ".join(stem_tokens)
        title_str = " ".join(title_tokens)
        combined_hdr = set(stem_tokens) | set(title_tokens)

        if norm_q == stem_str or norm_q == title_str:
            score *= 4.0
        elif token_set <= combined_hdr:
            score *= 2.4
        elif stem_tokens and set(stem_tokens) <= token_set:
            score *= 1.8
        elif hdr_hits := len(token_set & combined_hdr):
            score *= 1.0 + 0.45 * (hdr_hits / len(token_set))

        hdr_coverage = len(token_set & combined_hdr) / len(token_set)
        if is_dep:
            score *= 0.70 if (hdr_coverage >= 0.5 or (stem_tokens and set(stem_tokens) <= token_set)) else 0.22
        elif is_source and not folder:
            score *= 0.42
        elif is_meta:
            score *= 1.15
        elif freshness == "current-state":
            score *= 1.25

        scored.append((
            score,
            {
                "rel": rel,
                "folder": fld,
                "stem": stem,
                "title": title,
                "summary": summary,
                "index_line_no": idx_no,
                "index_raw": idx_raw,
                "is_meta": bool(is_meta),
                "is_source": bool(is_source),
                "groups": groups,
            },
        ))

    scored.sort(key=lambda item: (-item[0], item[1]["rel"]))
    return [item for _, item in scored], used_partial


def lookup_wiki_query(
    repo_root: Path, query: str, folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    """Unified FTS5 search across entity pages and core meta pages."""
    if not _tokenize(query, drop_stopwords=False):
        raise ValueError("query lookup requires a nonempty query")
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    alias_groups = _load_alias_groups(root)
    conn = _open_db(root, folders)
    try:
        docs, used_partial = _score_and_rank_docs(
            conn, query, folder, include_meta=not bool(folder), alias_groups=alias_groups
        )
        selected = docs[offset : offset + limit]
        lines = [
            _header("Matching pages", len(docs), offset, len(selected)),
            "Ranked via BM25+Porter FTS5 (entity & current-state owners prioritized over sources/deprecated).",
        ]
        if used_partial and docs:
            lines.append("No page matched all query terms; showing closest partial matches.")
        for doc in selected:
            st, en, heading, snippet = _select_section_snippet(conn, doc["rel"], doc["title"], doc["groups"])
            lines.append(f"{doc['rel']}:{st}-{en} | {doc['title']} | {heading}\n  {snippet}")
        return _bounded(lines)
    finally:
        conn.close()


def lookup_wiki_index(
    repo_root: Path, query: str = "", folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0
) -> str:
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    catalog = (root / resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",))).read_text("utf-8")
    if not query.strip():
        if not folder:
            raw_lines = [line.rstrip("\r\n") for line in markdown_lines(catalog)]
            masked_lines = [line.rstrip("\r\n") for line in markdown_lines(markdown_structure_view(catalog))]
            matches = [
                f"wiki/index.md:{n}: {r}"
                for n, (r, m) in enumerate(zip(raw_lines, masked_lines, strict=True), 1)
                if m.startswith("## ")
            ]
        else:
            matches = [
                f"wiki/index.md:{num}: {raw_line}"
                for num, raw_line, _, _ in _catalog_rows(root, catalog, folders, folder, include_meta=True)
            ]
        selected = matches[offset : offset + limit]
        return _bounded([_header("Matches", len(matches), offset, len(selected)), *selected])

    alias_groups = _load_alias_groups(root)
    conn = _open_db(root, folders)
    try:
        docs, _ = _score_and_rank_docs(
            conn, query, folder, include_meta=not bool(folder), alias_groups=alias_groups
        )
        matches = [
            f"wiki/index.md:{d['index_line_no']}: {d['index_raw']}"
            if d["index_raw"]
            else f"{d['rel']}: {d['title']} — {d['summary']}"
            for d in docs
        ]
        selected = matches[offset : offset + limit]
        return _bounded([_header("Matches", len(matches), offset, len(selected)), *selected])
    finally:
        conn.close()


def lookup_wiki_glossary(repo_root: Path, query: str = "", *, limit: int = MAX_RESULTS, offset: int = 0) -> str:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")
    root = repo_root.resolve()
    resolve_repo_path("wiki/glossary.md", repo_root=root, allowed_prefixes=("wiki",))
    if not query.strip():
        entries = _parse_glossary_entries(root)
        matches = [f"wiki/glossary.md:{ln}: ### {term} ({sec})" for ln, sec, term, _ in entries]
        selected = matches[offset : offset + limit]
        return _bounded([_header("Glossary matches", len(matches), offset, len(selected)), *selected])

    folders = load_folder_types(root)
    tokens = _tokenize(query, drop_stopwords=True)
    if not tokens:
        return _bounded([_header("Glossary matches", 0, offset, 0)])
    groups = _build_term_groups(tokens, _load_alias_groups(root))
    and_expr = _groups_to_fts(groups, operator="AND")
    or_expr = _groups_to_fts(groups, operator="OR")

    conn = _open_db(root, folders)
    try:
        sql = (
            "SELECT line_no, section, term, body, bm25(glossary_fts, 0.0, 2.0, 12.0, 1.0) AS score "
            "FROM glossary_fts WHERE glossary_fts MATCH ? ORDER BY score"
        )
        try:
            rows = conn.execute(sql, [and_expr]).fetchall()
        except sqlite3.Error:
            rows = []
        if not rows and len(groups) > 1 and or_expr:
            try:
                rows = conn.execute(sql, [or_expr]).fetchall()
            except sqlite3.Error:
                rows = []
        norm_q = " ".join(tokens)
        scored_gl: list[tuple[float, str]] = []
        for ln, sec, term, body, raw_score in rows:
            gscore = max(0.01, -float(raw_score))
            norm_term = " ".join(_TOKEN_RE.findall(term.casefold()))
            if norm_term == norm_q:
                gscore *= 4.0
            elif norm_q in norm_term:
                gscore *= 1.8
            exc = body if len(body) <= MAX_EXCERPT_CHARS else body[: MAX_EXCERPT_CHARS - 20].rstrip() + " … [excerpt truncated]"
            scored_gl.append((gscore, f"wiki/glossary.md:{ln} | {sec} | {term}\n  {exc}"))
        scored_gl.sort(key=lambda item: (-item[0], item[1]))
        matches = [entry for _, entry in scored_gl]
        selected = matches[offset : offset + limit]
        return _bounded([_header("Glossary matches", len(matches), offset, len(selected)), *selected])
    finally:
        conn.close()


def lookup_wiki_backlinks(repo_root: Path, slug: str) -> str:
    clean = Path(slug.strip().removesuffix(".md")).stem
    if not clean:
        raise ValueError("backlinks requires a nonempty page slug")
    root = repo_root.resolve()
    folders = load_folder_types(root)
    conn = _open_db(root, folders)
    try:
        rows = conn.execute(
            "SELECT src_folder, src_stem FROM links WHERE dst_slug = ? ORDER BY src_folder, src_stem",
            (clean,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return f"Backlinks for [[{clean}]]: 0.\n"
    by_folder: dict[str, list[str]] = {}
    for folder, src_stem in rows:
        by_folder.setdefault(folder, []).append(f"[[{src_stem}]]")
    lines = [f"Backlinks for [[{clean}]]: {len(rows)}."]
    for folder in sorted(by_folder):
        hdr = "wiki/" if folder == "wiki root" else f"{folder}/"
        lines.append(f"  {hdr}: {', '.join(by_folder[folder])}")
    return _bounded(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("query", "index", "glossary"):
        c = sub.add_parser(name)
        c.add_argument("--query", required=name == "query", default="")
        if name != "glossary":
            c.add_argument("--folder", default="")
        c.add_argument("--limit", type=int, default=MAX_RESULTS)
        c.add_argument("--offset", type=int, default=0)
    bl = sub.add_parser("backlinks")
    bl.add_argument("slug", help="Target wiki page slug (without .md)")
    args = ap.parse_args(argv)
    try:
        if args.command == "backlinks":
            res = lookup_wiki_backlinks(Path.cwd(), args.slug)
        elif args.command == "glossary":
            res = lookup_wiki_glossary(Path.cwd(), args.query, limit=args.limit, offset=args.offset)
        elif args.command == "index":
            res = lookup_wiki_index(Path.cwd(), args.query, args.folder, limit=args.limit, offset=args.offset)
        else:
            res = lookup_wiki_query(Path.cwd(), args.query, args.folder, limit=args.limit, offset=args.offset)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    print(res, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
