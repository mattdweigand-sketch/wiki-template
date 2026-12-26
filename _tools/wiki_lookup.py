#!/usr/bin/env python3
"""Fast SQLite FTS5 wiki search (query, glossary, backlinks) with BM25 ranking."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from _fs import META_PAGES, SHELF_INDEX_NAME, find_meta_path, load_folder_types, resolve_repo_path
from _wiki_parse import (
    HEADING_RE,
    TRAILING_HASH_RE,
    ParsedPage,
    extract_leading_h1,
    extract_link_slugs,
    markdown_lines,
    mask_markdown,
)
from wiki_documents import (
    INTENTS,
    _non_fts_meta_pages,
    document_marker,
    document_notice,
    load_manifest_records,
    resolve_documents,
)

MAX_RESULTS = 12
MAX_OUTPUT_CHARS = 12_000
MAX_EXCERPT_CHARS = 500
_SCHEMA_VERSION = "11-meta-h1-titles"
_CACHE_REL = Path("tmp/wiki-search.sqlite")
_SEARCHABLE_META = frozenset({"overview", "contradictions", "sourcing-queue", "synthesis", "domain"})
_POSSESSIVE_RE = re.compile(r"([a-z0-9])['’]s\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_HL_TOKEN_RE = re.compile(r"\x01([^\x02]+)\x02")
_MD_LINK_LABEL_RE = re.compile(r"(?<!\!)\[([^\]]+)\]\([^)]+\)")
_STOPWORDS = frozenset({
    "a", "about", "all", "am", "an", "and", "any", "are", "as", "at", "be", "been", "being",
    "but", "by", "can", "could", "did", "do", "does", "doing", "for", "from", "had", "has",
    "have", "how", "i", "if", "in", "into", "is", "it", "its", "me", "my", "no", "not", "of",
    "on", "or", "our", "out", "over", "should", "so", "some", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "to", "up", "us", "was", "we", "were",
    "what", "when", "where", "which", "who", "why", "will", "with", "would", "you", "your",
})
_SCHEMA_SQL = """
PRAGMA journal_mode = OFF;
PRAGMA synchronous = OFF;
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE files (rel TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL);
CREATE TABLE docs (
    rel TEXT PRIMARY KEY, folder TEXT NOT NULL, stem TEXT NOT NULL, title TEXT NOT NULL,
    freshness TEXT NOT NULL, is_meta INTEGER NOT NULL, is_source INTEGER NOT NULL, is_deprecated INTEGER NOT NULL
);
CREATE VIRTUAL TABLE docs_fts USING fts5(
    rel UNINDEXED, stem, title, aliases, tags, use_cases, headings, summary, body, tokenize = 'porter unicode61'
);
CREATE VIRTUAL TABLE sections_fts USING fts5(
    rel UNINDEXED, idx UNINDEXED, start_line UNINDEXED, end_line UNINDEXED, heading, body, tokenize = 'porter unicode61'
);
CREATE VIRTUAL TABLE glossary_fts USING fts5(
    line_no UNINDEXED, section, term, body, tokenize = 'porter unicode61'
);
CREATE TABLE links (src_rel TEXT NOT NULL, src_folder TEXT NOT NULL, src_stem TEXT NOT NULL, dst_slug TEXT NOT NULL);
CREATE INDEX idx_links_dst ON links(dst_slug);
"""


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


def _fold_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).casefold()


def _tokenize(text: str, *, drop_stopwords: bool = True) -> list[str]:
    raw = _TOKEN_RE.findall(_POSSESSIVE_RE.sub(r"\1", _fold_text(text)))
    if not raw or not drop_stopwords:
        return raw
    return [t for t in raw if t not in _STOPWORDS] or raw


def _load_alias_groups(repo_root: Path) -> list[list[str]]:
    path = repo_root / "_meta/aliases.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        groups = data.get("groups", []) if isinstance(data, dict) else []
        return [
            cleaned
            for g in groups
            if isinstance(g, list) and len(cleaned := [_fold_text(str(x).strip()) for x in g if str(x).strip()]) >= 2
        ]
    except (OSError, ValueError):
        return []


def _parse_glossary_entries(repo_root: Path) -> list[tuple[int, str, str, str]]:
    gpath = repo_root / "wiki/glossary.md"
    if not gpath.is_file() or gpath.is_symlink():
        return []
    text = gpath.read_text(encoding="utf-8")
    parsed = ParsedPage(gpath, text)
    prefix_len = len(text) - len(parsed.body)
    line_offset = len(markdown_lines(text[:prefix_len])) + 1 if prefix_len else 1

    entries: list[tuple[int, str, str, str]] = []
    section, cur, cur_lines = "Glossary", None, []

    def flush() -> None:
        nonlocal cur
        if cur is not None:
            entries.append((cur[0], cur[1], cur[2], " ".join(s.strip() for s in cur_lines if s.strip())))
            cur = None
            cur_lines.clear()

    prose = mask_markdown(parsed.body, mask_frontmatter=False, mask_inline_code=False).replace("\x00", " ")
    for idx, line in enumerate(markdown_lines(prose)):
        s = line.rstrip("\r\n")
        if (h := HEADING_RE.match(s)) and len(h.group(1)) in {2, 3}:
            flush()
            heading = TRAILING_HASH_RE.sub("", h.group(2)).strip()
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
    cur_heading, cur_start, cur_end, cur_lines = title, None, 1, []

    def flush() -> None:
        if cur_start is not None and cur_lines:
            sections.append((cur_heading, cur_start, cur_end, list(cur_lines)))
            cur_lines.clear()

    for ln, raw_line, vis_line in parsed.evidentiary_line_views():
        s = raw_line.rstrip("\r\n")
        if hm := HEADING_RE.match(vis_line.rstrip("\r\n")):
            flush()
            cur_heading = TRAILING_HASH_RE.sub("", (HEADING_RE.match(s) or hm).group(2)).strip()
            cur_start = cur_end = ln
        else:
            cur_start = ln if cur_start is None else cur_start
            cur_end = ln
            cur_lines.append(s)
    flush()
    return [(h, st, en, "\n".join(ls)) for h, st, en, ls in sections]


def _collect_watched_files(root: Path, folders: dict[str, str]) -> dict[str, tuple[int, int]]:
    watched: dict[str, tuple[int, int]] = {}
    wiki_root = root / "wiki"
    if wiki_root.is_symlink() or not wiki_root.is_dir():
        raise ValueError("expected a local wiki directory")
    if (wiki_root / "_maintenance").is_symlink():
        raise ValueError("symlink not permitted for wiki/_maintenance")
    candidates = [find_meta_path(wiki_root, n, allow_legacy_root=True) for n in ("glossary", *sorted(_SEARCHABLE_META))]
    for folder in sorted(folders):
        fdir = wiki_root / folder
        if fdir.is_dir() and not fdir.is_symlink():
            candidates.extend(sorted(p for p in fdir.iterdir() if p.suffix == ".md" and p.name != SHELF_INDEX_NAME))
    for p in candidates:
        if p.is_file() and not p.is_symlink():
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
            return bool(row and row[0] == _SCHEMA_VERSION) and {
                r[0]: (r[1], r[2]) for r in conn.execute("SELECT rel, mtime_ns, size FROM files")
            } == watched
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _is_deprecated(parsed: ParsedPage) -> bool:
    """Check metadata and the first visible lines for a supersession notice."""
    fm = parsed.fm or {}
    if fm.get("authority_freshness", "").strip().casefold() == "deprecated":
        return True
    if fm.get("summary", "").lstrip("*_ ").casefold().startswith("superseded"):
        return True
    for _, _, visible in parsed.evidentiary_line_views():
        line = visible.replace("\0", " ").strip()
        if line.lstrip("#>*_- ").casefold().startswith("superseded"):
            return True
        if line and not HEADING_RE.match(line):
            break
    return False


def _populate_db(conn: sqlite3.Connection, root: Path, watched: dict[str, tuple[int, int]]) -> None:
    conn.executescript(_SCHEMA_SQL)
    conn.execute("INSERT INTO meta(k, v) VALUES ('schema_version', ?)", (_SCHEMA_VERSION,))
    conn.executemany("INSERT INTO files VALUES (?, ?, ?)", [(r, mt, sz) for r, (mt, sz) in watched.items()])

    docs_rows: list[tuple[Any, ...]] = []
    fts_rows: list[tuple[Any, ...]] = []
    sec_rows: list[tuple[Any, ...]] = []
    link_rows: list[tuple[str, str, str, str]] = []
    for rel in sorted(watched):
        if rel == "wiki/glossary.md":
            gpath = root / rel
            gparsed = ParsedPage(gpath, gpath.read_text(encoding="utf-8"))
            link_rows.extend(
                (rel, "wiki root", "glossary", dst)
                for dst in set(extract_link_slugs(gparsed.authored_link_view))
                if dst != "glossary" and not dst.endswith("/")
            )
            continue
        path = root / rel
        parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
        fm = parsed.fm or {}
        stem = path.stem
        parts = rel[len("wiki/") :].split("/")
        is_meta = int(len(parts) == 1 or parts[0] == "_maintenance")
        folder = "wiki root" if len(parts) == 1 else parts[0]
        title = fm.get("title", "").strip() or (extract_leading_h1(parsed) if is_meta else None) or stem
        summary = fm.get("summary", "").strip()
        freshness = fm.get("authority_freshness", "").strip().casefold()
        sections = _extract_sections(parsed, title)
        is_dep = int(_is_deprecated(parsed))
        docs_rows.append((rel, folder, stem, title, freshness, is_meta, int(folder == "sources"), is_dep))
        fts_rows.append((
            rel, stem.replace("-", " "), title,
            " ".join(parsed.fm_lists.get("aliases", ())),
            " ".join(parsed.fm_lists.get("tags", ())),
            " ".join(parsed.fm_lists.get("agent_use_cases", ())),
            " ".join(h for h, _, _, _ in sections), summary,
            "\n".join(t for _, _, _, t in sections),
        ))
        sec_rows.extend((rel, sidx, st, en, h, stext) for sidx, (h, st, en, stext) in enumerate(sections))
        link_rows.extend(
            (rel, folder, stem, dst)
            for dst in set(extract_link_slugs(parsed.authored_link_view))
            if dst != stem and not dst.endswith("/")
        )

    conn.executemany("INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?, ?, ?)", docs_rows)
    conn.executemany("INSERT INTO docs_fts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", fts_rows)
    conn.executemany("INSERT INTO sections_fts VALUES (?, ?, ?, ?, ?, ?)", sec_rows)
    conn.executemany("INSERT INTO links VALUES (?, ?, ?, ?)", link_rows)
    conn.executemany("INSERT INTO glossary_fts VALUES (?, ?, ?, ?)", _parse_glossary_entries(root))
    conn.commit()


def _rebuild_cache(root: Path, db_path: Path, watched: dict[str, tuple[int, int]]) -> None:
    if db_path.parent.is_symlink() or db_path.is_symlink():
        raise ValueError(f"symlink not permitted for search cache: {_CACHE_REL}")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=f".{db_path.name}.", suffix=".tmp", dir=db_path.parent)
    os.close(fd)
    tmp_path = Path(filename)
    try:
        with closing(sqlite3.connect(tmp_path)) as conn:
            _populate_db(conn, root, watched)
        os.replace(tmp_path, db_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _build_memory_db(root: Path, watched: dict[str, tuple[int, int]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    try:
        _populate_db(conn, root, watched)
    except BaseException:
        conn.close()
        raise
    return conn


def _open_db(root: Path, folders: dict[str, str], *, allow_rebuild: bool) -> sqlite3.Connection:
    db_path = root / _CACHE_REL
    if db_path.parent.is_symlink() or db_path.is_symlink():
        raise ValueError(f"symlink not permitted for search cache: {_CACHE_REL}")
    watched = _collect_watched_files(root, folders)
    if not _is_cache_fresh(db_path, watched):
        if not allow_rebuild:
            return _build_memory_db(root, watched)
        _rebuild_cache(root, db_path, watched)
    return sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)


def _fts_fetchall(conn: sqlite3.Connection, sql: str, params: Sequence[Any]) -> list[tuple[Any, ...]]:
    return conn.execute(sql, params).fetchall()


def _fts_term(phrase: str) -> str:
    toks = _TOKEN_RE.findall(_fold_text(phrase))
    if not toks:
        return ""
    if len(toks) == 1:
        t = toks[0]
        return f'("{t}" OR {t}*)' if len(t) >= 4 else f'"{t}"'
    return '"' + " ".join(toks) + '"'


def _build_term_groups(tokens: list[str], alias_groups: list[list[str]]) -> list[list[str]]:
    # Normalize each alias exactly like the query, then consume the longest match.
    phrase_map = {
        key: group for group in alias_groups for member in group if (key := tuple(_tokenize(member)))
    }
    lengths = sorted({len(key) for key in phrase_map}, reverse=True)
    groups: list[list[str]] = []
    i = 0
    while i < len(tokens):
        for size in lengths:
            if i + size <= len(tokens) and (group := phrase_map.get(tuple(tokens[i : i + size]))):
                groups.append(group)
                i += size
                break
        else:
            groups.append([tokens[i]])
            i += 1
    return list({tuple(g): g for g in groups}.values())


def _groups_to_fts(groups: list[list[str]], *, operator: str) -> str:
    clauses = [
        "(" + " OR ".join(dict.fromkeys(parts)) + ")"
        for g in groups
        if (parts := [expr for member in g if (expr := _fts_term(member))])
    ]
    return f" {operator} ".join(clauses)


def _select_section_snippets(
    conn: sqlite3.Connection, selected: list[dict[str, Any]], groups: list[list[str]]
) -> dict[str, tuple[int, int, str, str]]:
    if not selected:
        return {}
    rels = list(dict.fromkeys(str(doc["rel"]) for doc in selected))
    ph = ",".join("?" for _ in rels)
    by_rel: dict[str, list[tuple[int, str, int, int, str]]] = {}
    for rel, raw_idx, heading, st, en, body in conn.execute(
        f"SELECT rel, idx, heading, start_line, end_line, body FROM sections_fts WHERE rel IN ({ph}) ORDER BY rel, idx",
        rels,
    ):
        by_rel.setdefault(str(rel), []).append((int(raw_idx), str(heading), int(st), int(en), str(body)))
    if not by_rel:
        return {str(doc["rel"]): (1, 1, str(doc["title"]), str(doc["title"])) for doc in selected}

    h_hits: dict[tuple[str, int], int] = {}
    t_hits: dict[tuple[str, int], int] = {}
    sec_match_sql = (
        f"SELECT rel, idx, highlight(sections_fts, 4, char(1), char(2)) FROM sections_fts "
        f"WHERE rel IN ({ph}) AND sections_fts MATCH ?"
    )
    for g in groups:
        if not (g_expr := _groups_to_fts([g], operator="OR")):
            continue
        for rel, raw_idx, hl_heading in _fts_fetchall(conn, sec_match_sql, [*rels, g_expr]):
            key = (str(rel), int(raw_idx))
            t_hits[key] = t_hits.get(key, 0) + 1
            if "\x01" in str(hl_heading):
                h_hits[key] = h_hits.get(key, 0) + 1

    chosen: dict[str, tuple[int, str, int, int, str]] = {}
    for doc in selected:
        rel, title = str(doc["rel"]), str(doc["title"])
        if not (rows := by_rel.get(rel)):
            continue
        best_sec, best_score = rows[0], (-1, -1, 0)
        for pos, row in enumerate(rows):
            sidx, heading, st, _en, text = row
            hh, th = h_hits.get((rel, sidx), 0), t_hits.get((rel, sidx), 0)
            sec_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            is_prose_lead = (
                pos == 0 and heading == title and bool(sec_lines) and not sec_lines[0].startswith(("|", "- ", "* ", "+ "))
            )
            eff_hits = th + int(is_prose_lead and hh >= 1 and th > hh and th + 1 < len(groups))
            if (score := (eff_hits, hh, -st)) > best_score:
                best_score, best_sec = score, row
        chosen[rel] = best_sec

    hl_bodies: dict[str, str] = {}
    if chosen and (or_expr := _groups_to_fts(groups, operator="OR")):
        chosen_rels = list(chosen)
        c_ph = ",".join("?" for _ in chosen_rels)
        for rel, raw_idx, hl_body in _fts_fetchall(
            conn,
            f"SELECT rel, idx, highlight(sections_fts, 5, char(1), char(2)) FROM sections_fts "
            f"WHERE rel IN ({c_ph}) AND sections_fts MATCH ?",
            [*chosen_rels, or_expr],
        ):
            r = str(rel)
            if (c := chosen.get(r)) is not None and int(raw_idx) == c[0]:
                hl_bodies[r] = str(hl_body)

    out: dict[str, tuple[int, int, str, str]] = {}
    for doc in selected:
        rel, title = str(doc["rel"]), str(doc["title"])
        if (sec := chosen.get(rel)) is None:
            out[rel] = (1, 1, title, title)
            continue
        _sidx, heading, st, en, text = sec
        raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not raw_lines:
            out[rel] = (st, en, heading, heading)
            continue
        lines = [_MD_LINK_LABEL_RE.sub(r"\1", ln) for ln in raw_lines]
        best_idx = 0
        if (hl_raw := hl_bodies.get(rel)) is not None:
            hl_lines = [ln.strip() for ln in hl_raw.splitlines() if ln.strip()]
            if len(hl_lines) == len(raw_lines):
                best_idx = max(range(len(hl_lines)), key=lambda i: len(set(_HL_TOKEN_RE.findall(hl_lines[i].casefold()))))
        lead = lines[0]
        # Keep a long table row from hiding the matched value in the next one.
        if best_idx > 0 and lines[best_idx].startswith("|") and len(lines[best_idx - 1]) + len(lines[best_idx]) >= MAX_EXCERPT_CHARS:
            snippet = lines[best_idx]
        elif best_idx > 0 and not lead.startswith(("|", "- ", "* ", "+ ")):
            lead_part = lead if len(lead) <= 260 else lead[:258].rstrip() + " …"
            tail_part = " ".join(lines[best_idx : min(len(lines), best_idx + 2)])
            sep = " … " if (best_idx > 1 and not lead_part.endswith("…")) else " "
            snippet = f"{lead_part}{sep}{tail_part}"
        else:
            snippet = " ".join(lines[max(0, best_idx - 1) : min(len(lines), best_idx + 3)])
        if len(snippet) > MAX_EXCERPT_CHARS:
            snippet = snippet[: MAX_EXCERPT_CHARS - 20].rstrip() + " … [excerpt truncated]"
        out[rel] = (st, en, heading, snippet)
    return out


def _score_and_rank_docs(
    conn: sqlite3.Connection,
    query: str,
    folder: str,
    *,
    include_meta: bool,
    alias_groups: list[list[str]],
) -> tuple[list[dict[str, Any]], bool, list[list[str]]]:
    tokens = _tokenize(query, drop_stopwords=True)
    if not tokens:
        return [], False, []
    groups = _build_term_groups(tokens, alias_groups)
    and_expr = _groups_to_fts(groups, operator="AND")
    or_expr = _groups_to_fts(groups, operator="OR")
    if not and_expr:
        return [], False, groups

    where_parts, base_params = ["docs_fts MATCH ?"], []
    if folder:
        where_parts.append("d.folder = ?")
        base_params.append(folder)
    elif not include_meta:
        where_parts.append("d.is_meta = 0")
    where_sql = " AND ".join(where_parts)
    sql = (
        "SELECT d.rel, d.folder, d.stem, d.title, d.freshness, d.is_meta, d.is_source, d.is_deprecated, "
        "bm25(docs_fts, 0.0, 14.0, 12.0, 10.0, 7.0, 6.0, 5.0, 4.0, 1.0) AS rank_score "
        f"FROM docs_fts JOIN docs d ON docs_fts.rel = d.rel WHERE {where_sql} ORDER BY rank_score"
    )
    rel_sql = f"SELECT d.rel FROM docs_fts JOIN docs d ON docs_fts.rel = d.rel WHERE {where_sql}"

    and_rows = _fts_fetchall(conn, sql, [and_expr, *base_params])
    and_rels = {row[0] for row in and_rows}
    raw_rows = list(and_rows)
    used_partial = False
    group_hits: dict[str, int] | None = None
    group_exprs = [ge for g in groups if (ge := _groups_to_fts([g], operator="OR"))]

    if ((not and_rows and len(groups) > 1) or (len(groups) >= 3 and len(and_rows) < 5)) and or_expr:
        used_partial = not and_rows
        or_extra = [row for row in _fts_fetchall(conn, sql, [or_expr, *base_params]) if row[0] not in and_rels]
        if or_extra:
            group_hits = {}
            for g_expr in group_exprs:
                for (matched_rel,) in _fts_fetchall(conn, rel_sql, [g_expr, *base_params]):
                    group_hits[matched_rel] = group_hits.get(matched_rel, 0) + 1
            min_hits = 2 if and_rows else 1
            raw_rows.extend(row for row in or_extra if group_hits.get(row[0], 0) >= min_hits)
    if not raw_rows:
        return [], used_partial, groups

    cand_rels = {row[0] for row in raw_rows}
    hdr_hits: dict[str, int] = {}
    purpose_hits: dict[str, int] = {}
    for g_expr in group_exprs:
        for (matched_rel,) in _fts_fetchall(conn, rel_sql, [f"{{stem title aliases}}: {g_expr}", *base_params]):
            if matched_rel in cand_rels:
                hdr_hits[matched_rel] = hdr_hits.get(matched_rel, 0) + 1
        if len(groups) >= 3:
            for (matched_rel,) in _fts_fetchall(conn, rel_sql, [f"use_cases: {g_expr}", *base_params]):
                if matched_rel in cand_rels:
                    purpose_hits[matched_rel] = purpose_hits.get(matched_rel, 0) + 1

    norm_q = " ".join(tokens)
    expanded_tokens = {tok for g in groups for m in g for tok in _TOKEN_RE.findall(_fold_text(m))}
    n_groups = len(groups)
    # Short titles can also name a topic covered by a current owner.
    short_topic = n_groups == 2 and any(
        freshness == "current-state" and not (is_meta or is_source or is_dep)
        for _, _, _, _, freshness, is_meta, is_source, is_dep, _ in and_rows
    )
    scored: list[tuple[float, dict[str, Any]]] = []
    for rel, fld, stem, title, freshness, is_meta, is_source, is_dep, raw_bm25 in raw_rows:
        score = max(0.01, -float(raw_bm25))
        matched_groups = n_groups
        if group_hits is not None:
            if rel not in and_rels:
                matched_groups = max(1, group_hits.get(rel, 1))
            cov = matched_groups / n_groups
            score *= 0.15 + 0.85 * (cov * cov)
        # For longer questions, favor a page whose stated purpose covers
        # every matched concept over scattered mentions in the body.
        if matched_groups >= 2 and purpose_hits.get(rel) == matched_groups:
            score *= 1.5
        stem_tokens = _TOKEN_RE.findall(_fold_text(stem))
        title_tokens = _TOKEN_RE.findall(_POSSESSIVE_RE.sub(r"\1", _fold_text(title)))
        hh = hdr_hits.get(rel, 0)
        hdr_coverage = hh / n_groups
        stem_covered = bool(stem_tokens) and set(stem_tokens) <= expanded_tokens
        title_covered = bool(title_tokens) and set(title_tokens) <= expanded_tokens

        if not (is_source and not folder):
            if norm_q in {" ".join(stem_tokens), " ".join(title_tokens)} or (
                hh == n_groups and (stem_covered or title_covered)
            ):
                score *= 4.0
            elif hh == n_groups:
                score *= 2.4
            elif stem_covered:
                score *= 1.8

        if is_dep:
            score *= 0.70 if (hdr_coverage >= 0.5 or stem_covered) else 0.22
        if is_source and not folder:
            if is_dep or n_groups < 2 or short_topic or _fold_text(query.strip()) != _fold_text(title.strip()):
                score *= 0.42
        elif not is_dep:
            if is_meta:
                score *= 1.15
            elif freshness == "current-state":
                score *= 1.25
        scored.append((score, {"rel": rel, "folder": fld, "stem": stem, "title": title, "historical": bool(is_dep), "partial": rel not in and_rels}))

    scored.sort(key=lambda item: (-item[0], item[1]["rel"]))
    return [item for _, item in scored], used_partial, groups


class LookupSession:
    """Reusable read-only lookup handle for batch document/query verification."""

    def __init__(self, repo_root: Path, *, allow_rebuild: bool = True) -> None:
        self.root = repo_root.resolve()
        self.folders = _folders(self.root, "", MAX_RESULTS, 0)
        self.conn = _open_db(self.root, self.folders, allow_rebuild=allow_rebuild)
        try:
            self.aliases = _load_alias_groups(self.root)
            self.manifest_records = load_manifest_records(self.root)
            self.extra_meta = _non_fts_meta_pages(self.root)
        except BaseException:
            self.conn.close()
            raise

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> LookupSession:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def query(self, query: str, folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0, intent: str = "general") -> str:
        if not query.strip():
            raise ValueError("query lookup requires a nonempty query")
        _folders(self.root, folder, limit, offset)
        return _run_lookup_query(
            self.root, self.conn, query, folder, limit=limit, offset=offset, intent=intent,
            aliases=self.aliases, manifest_records=self.manifest_records, extra_meta=self.extra_meta,
        )


def _run_lookup_query(
    root: Path,
    conn: sqlite3.Connection,
    query: str,
    folder: str,
    *,
    limit: int,
    offset: int,
    intent: str,
    aliases: list[list[str]],
    manifest_records: list[dict[str, Any]] | None = None,
    extra_meta: list[dict[str, Any]] | None = None,
) -> str:
    exact = resolve_documents(
        root, conn, query, folder, intent, manifest_records=manifest_records, extra_meta=extra_meta
    )
    if exact is None:
        docs, used_partial, groups = _score_and_rank_docs(
            conn, query, folder, include_meta=not bool(folder), alias_groups=aliases
        )
    else:
        docs, used_partial = exact, False
        groups = _build_term_groups(_tokenize(query), aliases)
    selected = docs[offset : offset + limit]
    snippets = _select_section_snippets(conn, selected, groups)
    lines = [
        _header("Matching pages", len(docs), offset, len(selected)),
        document_notice(len(docs), intent) if exact is not None else
        "Ranked via BM25+Porter FTS5 (entity & current-state owners prioritized over sources/deprecated).",
    ]
    if used_partial and selected:
        lines.append("No page matched all query terms. Showing closest partial matches.")
    for doc in selected:
        st, en, heading, snippet = snippets[doc["rel"]]
        marker = document_marker(doc) + (" [partial match]" if doc["partial"] else "")
        lines.append(f"{doc['rel']}:{st}-{en} | {doc['title']} | {heading}{marker}\n  {snippet}")
    return _bounded(lines)


def lookup_wiki_query(
    repo_root: Path, query: str, folder: str = "", *, limit: int = MAX_RESULTS, offset: int = 0,
    intent: str = "general", allow_rebuild: bool = True,
) -> str:
    """Unified FTS5 search across entity pages and core meta pages."""
    if not query.strip():
        raise ValueError("query lookup requires a nonempty query")
    root = repo_root.resolve()
    folders = _folders(root, folder, limit, offset)
    conn = _open_db(root, folders, allow_rebuild=allow_rebuild)
    try:
        return _run_lookup_query(
            root, conn, query, folder, limit=limit, offset=offset, intent=intent,
            aliases=_load_alias_groups(root),
        )
    finally:
        conn.close()


def lookup_wiki_glossary(
    repo_root: Path, query: str = "", *, limit: int = MAX_RESULTS, offset: int = 0, allow_rebuild: bool = True,
) -> str:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset must be nonnegative")
    root = repo_root.resolve()
    resolve_repo_path("wiki/glossary.md", repo_root=root, allowed_prefixes=("wiki",))
    if not query.strip():
        matches = [f"wiki/glossary.md:{ln}: ### {term} ({sec})" for ln, sec, term, _ in _parse_glossary_entries(root)]
        selected = matches[offset : offset + limit]
        return _bounded([_header("Glossary matches", len(matches), offset, len(selected)), *selected])

    tokens = _tokenize(query, drop_stopwords=True)
    if not tokens:
        return _bounded([_header("Glossary matches", 0, offset, 0)])
    groups = _build_term_groups(tokens, _load_alias_groups(root))
    and_expr, or_expr = _groups_to_fts(groups, operator="AND"), _groups_to_fts(groups, operator="OR")
    if not and_expr:
        return _bounded([_header("Glossary matches", 0, offset, 0)])
    conn = _open_db(root, load_folder_types(root), allow_rebuild=allow_rebuild)
    try:
        sql = "SELECT line_no, section, term, body, bm25(glossary_fts, 0.0, 2.0, 12.0, 1.0) AS score FROM glossary_fts WHERE glossary_fts MATCH ? ORDER BY score"
        rows = _fts_fetchall(conn, sql, [and_expr])
        partial = not rows and len(groups) > 1 and bool(or_expr)
        if partial:
            rows = _fts_fetchall(conn, sql, [or_expr])
        marker = " | [partial match]" if partial else ""
        norm_q = " ".join(tokens)
        scored_gl: list[tuple[float, str]] = []
        for ln, sec, term, body, raw_score in rows:
            gscore = max(0.01, -float(raw_score))
            norm_term = " ".join(_TOKEN_RE.findall(_fold_text(term)))
            gscore *= 4.0 if norm_term == norm_q else (1.8 if norm_q in norm_term else 1.0)
            exc = body if len(body) <= MAX_EXCERPT_CHARS else body[: MAX_EXCERPT_CHARS - 20].rstrip() + " … [excerpt truncated]"
            scored_gl.append((gscore, f"wiki/glossary.md:{ln} | {sec} | {term}{marker}\n  {exc}"))
        scored_gl.sort(key=lambda item: (-item[0], item[1]))
        matches = [entry for _, entry in scored_gl]
        selected = matches[offset : offset + limit]
        return _bounded([_header("Glossary matches", len(matches), offset, len(selected)), *selected])
    finally:
        conn.close()


def lookup_wiki_backlinks(repo_root: Path, slug: str, *, allow_rebuild: bool = True) -> str:
    clean = Path(slug.strip().removesuffix(".md")).stem
    if not clean:
        raise ValueError("backlinks requires a nonempty page slug")
    root = repo_root.resolve()
    conn = _open_db(root, load_folder_types(root), allow_rebuild=allow_rebuild)
    try:
        meta_path = find_meta_path(root / "wiki", clean, allow_legacy_root=True) if clean in META_PAGES else None
        is_meta = meta_path is not None and meta_path.is_file() and not meta_path.is_symlink()
        if not is_meta and conn.execute("SELECT 1 FROM docs WHERE stem = ? LIMIT 1", (clean,)).fetchone() is None:
            raise ValueError(f"unknown wiki page slug: {clean}")
        rows = conn.execute("SELECT src_folder, src_stem FROM links WHERE dst_slug = ? ORDER BY src_folder, src_stem", (clean,)).fetchall()
    finally:
        conn.close()
    if not rows:
        return f"Backlinks for [[{clean}]]: 0.\n"
    by_folder: dict[str, list[str]] = {}
    for folder, src_stem in rows:
        by_folder.setdefault(folder, []).append(f"[[{src_stem}]]")
    lines = [f"Backlinks for [[{clean}]]: {len(rows)}."]
    lines.extend(f"  {'wiki/' if f == 'wiki root' else f'{f}/'}: {', '.join(by_folder[f])}" for f in sorted(by_folder))
    return _bounded(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-rebuild", action="store_true", help="Use the current index or rebuild in memory without writing it.")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("query", "glossary"):
        c = sub.add_parser(name)
        c.add_argument("--query", required=name == "query", default="")
        if name == "query":
            c.add_argument("--folder", default="")
            c.add_argument("--intent", choices=INTENTS, default="general")
        c.add_argument("--limit", type=int, default=MAX_RESULTS)
        c.add_argument("--offset", type=int, default=0)
        c.add_argument("--repo-root", type=Path, default=Path.cwd())
    bl = sub.add_parser("backlinks")
    bl.add_argument("slug", help="Target wiki page slug (without .md)")
    bl.add_argument("--repo-root", type=Path, default=Path.cwd())
    for command in sub.choices.values():
        command.add_argument("--no-rebuild", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    root = args.repo_root.resolve()
    allow_rebuild = not args.no_rebuild
    try:
        if args.command == "backlinks":
            res = lookup_wiki_backlinks(root, args.slug, allow_rebuild=allow_rebuild)
        elif args.command == "glossary":
            res = lookup_wiki_glossary(root, args.query, limit=args.limit, offset=args.offset, allow_rebuild=allow_rebuild)
        else:
            res = lookup_wiki_query(
                root, args.query, args.folder, limit=args.limit, offset=args.offset, intent=args.intent, allow_rebuild=allow_rebuild,
            )
    except sqlite3.Error as exc:
        ap.error(f"search index error ({exc}); delete {_CACHE_REL} and retry")
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    print(res, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
