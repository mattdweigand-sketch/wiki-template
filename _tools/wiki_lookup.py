#!/usr/bin/env python3
"""Lean SQLite FTS5 wiki search (query, glossary, backlinks)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Any

from _wiki import (
    HEADING_RE,
    MAINTENANCE_META_PAGES,
    META_PAGES,
    TRAILING_HASH_RE,
    ParsedPage,
    extract_link_slugs,
    get_entity_pages,
    load_folder_types,
    mask_markdown,
)

MAX_RESULTS = 12
MAX_OUTPUT_CHARS = 12_000
MAX_EXCERPT_CHARS = 500
SCHEMA_VERSION = "12-lean"
CACHE_REL = Path("tmp/wiki-search.sqlite")
SEARCHABLE_META = frozenset({"overview", "contradictions", "sourcing-queue", "synthesis", "domain"})

_POSSESSIVE_RE = re.compile(r"([a-z0-9])['’]s\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MD_LINK_LABEL_RE = re.compile(r"(?<!\!)\[([^\]]+)\]\([^)]+\)")
_HL_RE = re.compile(r"\x01([^\x02]+)\x02")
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


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def _tokenize(text: str) -> list[str]:
    raw = _TOKEN_RE.findall(_POSSESSIVE_RE.sub(r"\1", _fold(text)))
    return [t for t in raw if t not in _STOPWORDS] or raw


def _load_aliases(root: Path) -> list[list[str]]:
    path = root / "_meta/aliases.json"
    if not path.is_file():
        return []
    groups = json.loads(path.read_text(encoding="utf-8")).get("groups", [])
    return [[_fold(str(x).strip()) for x in g if str(x).strip()] for g in groups if isinstance(g, list) and len(g) >= 2]


def _extract_sections(parsed: ParsedPage, title: str) -> list[tuple[str, int, int, str]]:
    sections: list[tuple[str, int, int, list[str]]] = []
    cur_h, cur_st, cur_en, cur_ls = title, None, parsed.body_start_line, []
    in_related = False

    def flush() -> None:
        if cur_st is not None and cur_ls:
            sections.append((cur_h, cur_st, cur_en, list(cur_ls)))
            cur_ls.clear()

    raw_lines = parsed.body.splitlines()
    masked_lines = parsed.masked_body.splitlines()
    for offset, (raw, vis) in enumerate(zip(raw_lines, masked_lines, strict=True)):
        ln = parsed.body_start_line + offset
        if hm := HEADING_RE.match(vis):
            level = len(hm.group(1))
            heading = TRAILING_HASH_RE.sub("", (HEADING_RE.match(raw) or hm).group(2)).strip()
            if level == 2 and heading.casefold() == "related pages":
                flush()
                in_related = True
                continue
            if in_related and level <= 2:
                in_related = False
            if not in_related:
                flush()
                cur_h, cur_st, cur_en = heading, ln, ln
        elif not in_related and vis.strip("\x00 "):
            if cur_st is None:
                cur_st = ln
            cur_en = ln
            cur_ls.append(raw)
    flush()
    return [(h, st, en, "\n".join(ls)) for h, st, en, ls in sections]


def _parse_glossary(root: Path) -> list[tuple[int, str, str, str]]:
    gpath = root / "wiki/glossary.md"
    if not gpath.is_file():
        return []
    parsed = ParsedPage(gpath, gpath.read_text(encoding="utf-8"))
    prose = mask_markdown(parsed.body, mask_inline_code=False).replace("\x00", " ")
    entries: list[tuple[int, str, str, str]] = []
    section, cur, buf = "Glossary", None, []

    def flush() -> None:
        nonlocal cur
        if cur is not None:
            entries.append((cur[0], cur[1], cur[2], " ".join(s.strip() for s in buf if s.strip())))
            cur = None
            buf.clear()

    for idx, line in enumerate(prose.splitlines()):
        if (h := HEADING_RE.match(line)) and len(h.group(1)) in {2, 3}:
            flush()
            heading = TRAILING_HASH_RE.sub("", h.group(2)).strip()
            if len(h.group(1)) == 2:
                section = heading
            else:
                cur = (parsed.body_start_line + idx, section, heading)
        elif cur is not None:
            if line.strip() == "---":
                flush()
            else:
                buf.append(line)
    flush()
    return entries


def _is_deprecated(parsed: ParsedPage) -> bool:
    fm = parsed.fm or {}
    if fm.get("authority_freshness", "").strip().casefold() == "deprecated":
        return True
    for line in parsed.body.splitlines():
        s = line.strip()
        if not s or HEADING_RE.match(s):
            continue
        return s.lstrip("*_>- ").casefold().startswith("superseded")
    return False


def _watched_files(root: Path) -> dict[str, tuple[int, int]]:
    wiki = root / "wiki"
    watched: dict[str, tuple[int, int]] = {}
    for name in ("glossary", *sorted(SEARCHABLE_META)):
        rel = f"wiki/_maintenance/{name}.md" if name in MAINTENANCE_META_PAGES else f"wiki/{name}.md"
        p = root / rel
        if p.is_file():
            st = p.stat()
            watched[rel] = (st.st_mtime_ns, st.st_size)
    if wiki.is_dir():
        with os.scandir(wiki) as it:
            for d in it:
                if not d.is_dir() or d.name == "_maintenance" or d.name.startswith("."):
                    continue
                with os.scandir(d.path) as sub:
                    for entry in sub:
                        if entry.name.endswith(".md") and entry.is_file():
                            st = entry.stat()
                            watched[f"wiki/{d.name}/{entry.name}"] = (st.st_mtime_ns, st.st_size)
    return watched


def _populate_db(conn: sqlite3.Connection, root: Path, watched: dict[str, tuple[int, int]]) -> None:
    conn.executescript(_SCHEMA_SQL)
    conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.executemany("INSERT INTO files VALUES (?, ?, ?)", [(r, mt, sz) for r, (mt, sz) in watched.items()])
    docs_rows, fts_rows, sec_rows, link_rows = [], [], [], []
    for rel in sorted(watched):
        path = root / rel
        parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
        parts = rel[len("wiki/") :].split("/")
        folder = "wiki root" if len(parts) == 1 else parts[0]
        stem = path.stem
        for dst in set(extract_link_slugs(parsed.masked_body.replace("\x00", " "))):
            if dst != stem:
                link_rows.append((rel, folder, stem, dst))
        if rel == "wiki/glossary.md":
            continue
        fm = parsed.fm or {}
        is_meta = int(len(parts) == 1 or parts[0] == "_maintenance")
        title = fm.get("title", "").strip() or parsed.leading_h1() or stem
        freshness = fm.get("authority_freshness", "").strip().casefold()
        sections = _extract_sections(parsed, title)
        docs_rows.append((rel, folder, stem, title, freshness, is_meta, int(folder == "sources"), int(_is_deprecated(parsed))))
        fts_rows.append((
            rel, stem.replace("-", " "), title,
            " ".join(parsed.fm_lists.get("aliases", ())),
            " ".join(parsed.fm_lists.get("tags", ())),
            " ".join(parsed.fm_lists.get("agent_use_cases", ())),
            " ".join(h for h, _, _, _ in sections),
            fm.get("summary", "").strip(),
            "\n".join(t for _, _, _, t in sections),
        ))
        sec_rows.extend((rel, i, st, en, h, t) for i, (h, st, en, t) in enumerate(sections))
    conn.executemany("INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?, ?, ?)", docs_rows)
    conn.executemany("INSERT INTO docs_fts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", fts_rows)
    conn.executemany("INSERT INTO sections_fts VALUES (?, ?, ?, ?, ?, ?)", sec_rows)
    conn.executemany("INSERT INTO links VALUES (?, ?, ?, ?)", link_rows)
    conn.executemany("INSERT INTO glossary_fts VALUES (?, ?, ?, ?)", _parse_glossary(root))
    conn.commit()


def _open_db(root: Path, *, allow_rebuild: bool) -> sqlite3.Connection:
    db_path = root / CACHE_REL
    watched = _watched_files(root)
    if db_path.is_file():
        try:
            conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
            row = conn.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
            if row and row[0] == SCHEMA_VERSION and {
                r[0]: (r[1], r[2]) for r in conn.execute("SELECT rel, mtime_ns, size FROM files")
            } == watched:
                return conn
            conn.close()
        except sqlite3.Error:
            pass
    if not allow_rebuild:
        conn = sqlite3.connect(":memory:")
        _populate_db(conn, root, watched)
        return conn
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wiki-search.", suffix=".tmp", dir=db_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with closing(sqlite3.connect(tmp_path)) as conn:
            _populate_db(conn, root, watched)
        os.replace(tmp_path, db_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)


def _fts_term(phrase: str) -> str:
    toks = _TOKEN_RE.findall(_fold(phrase))
    if not toks:
        return ""
    if len(toks) == 1:
        t = toks[0]
        return f'("{t}" OR {t}*)' if len(t) >= 4 else f'"{t}"'
    return '"' + " ".join(toks) + '"'


def _term_groups(tokens: list[str], aliases: list[list[str]]) -> list[list[str]]:
    pmap = {key: g for g in aliases for m in g if (key := tuple(_tokenize(m)))}
    lengths = sorted({len(k) for k in pmap}, reverse=True)
    groups: list[list[str]] = []
    i = 0
    while i < len(tokens):
        for size in lengths:
            if i + size <= len(tokens) and (g := pmap.get(tuple(tokens[i : i + size]))):
                groups.append(g)
                i += size
                break
        else:
            groups.append([tokens[i]])
            i += 1
    return list({tuple(g): g for g in groups}.values())


def _groups_expr(groups: list[list[str]], op: str) -> str:
    parts = ["(" + " OR ".join(dict.fromkeys(e for m in g if (e := _fts_term(m)))) + ")" for g in groups]
    return f" {op} ".join(p for p in parts if p != "()")


def _select_snippets(
    conn: sqlite3.Connection, selected: list[dict[str, Any]], groups: list[list[str]]
) -> dict[str, tuple[int, int, str, str]]:
    if not selected:
        return {}
    rels = [str(doc["rel"]) for doc in selected]
    ph = ",".join("?" for _ in rels)
    by_rel: dict[str, list[tuple[int, str, int, int, str]]] = {}
    for rel, idx, heading, st, en, body in conn.execute(
        f"SELECT rel, idx, heading, start_line, end_line, body FROM sections_fts WHERE rel IN ({ph}) ORDER BY rel, idx",
        rels,
    ):
        by_rel.setdefault(str(rel), []).append((int(idx), str(heading), int(st), int(en), str(body)))

    hits: dict[tuple[str, int], int] = {}
    h_hits: dict[tuple[str, int], int] = {}
    sql_match = (
        f"SELECT rel, idx, highlight(sections_fts, 4, char(1), char(2)) FROM sections_fts "
        f"WHERE rel IN ({ph}) AND sections_fts MATCH ?"
    )
    for g in groups:
        if not (expr := _groups_expr([g], "OR")):
            continue
        for rel, idx, hl_h in conn.execute(sql_match, [*rels, expr]):
            key = (str(rel), int(idx))
            hits[key] = hits.get(key, 0) + 1
            if "\x01" in str(hl_h):
                h_hits[key] = h_hits.get(key, 0) + 1

    chosen: dict[str, tuple[int, str, int, int, str]] = {}
    for doc in selected:
        rel, title = str(doc["rel"]), str(doc["title"])
        rows = by_rel.get(rel)
        if not rows:
            continue
        best_row, best_score = rows[0], (-1, -1, 0)
        for pos, row in enumerate(rows):
            idx, heading, st, _en, body = row
            th, hh = hits.get((rel, idx), 0), h_hits.get((rel, idx), 0)
            sec_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
            is_prose_lead = (
                pos == 0 and heading == title and bool(sec_lines) and not sec_lines[0].startswith(("|", "- ", "* ", "+ "))
            )
            eff = th + int(is_prose_lead and hh >= 1 and th > hh and th + 1 < len(groups))
            if (score := (eff, hh, -st)) > best_score:
                best_score, best_row = score, row
        chosen[rel] = best_row

    hl_bodies: dict[str, str] = {}
    if chosen and (or_expr := _groups_expr(groups, "OR")):
        crels = list(chosen)
        cph = ",".join("?" for _ in crels)
        for rel, idx, hl_body in conn.execute(
            f"SELECT rel, idx, highlight(sections_fts, 5, char(1), char(2)) FROM sections_fts "
            f"WHERE rel IN ({cph}) AND sections_fts MATCH ?",
            [*crels, or_expr],
        ):
            r = str(rel)
            if (c := chosen.get(r)) is not None and int(idx) == c[0]:
                hl_bodies[r] = str(hl_body)

    out: dict[str, tuple[int, int, str, str]] = {}
    for doc in selected:
        rel, title = str(doc["rel"]), str(doc["title"])
        if (sec := chosen.get(rel)) is None:
            out[rel] = (1, 1, title, title)
            continue
        _idx, heading, st, en, body = sec
        raw_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if not raw_lines:
            out[rel] = (st, en, heading, heading)
            continue
        clean_lines = [_MD_LINK_LABEL_RE.sub(r"\1", ln) for ln in raw_lines]
        best_line = 0
        if (hl_raw := hl_bodies.get(rel)) is not None:
            hl_lines = [ln.strip() for ln in hl_raw.splitlines() if ln.strip()]
            if len(hl_lines) == len(clean_lines):
                best_line = max(range(len(hl_lines)), key=lambda i: len(set(_HL_RE.findall(hl_lines[i].casefold()))))
        lead = clean_lines[0]
        if best_line > 0 and clean_lines[best_line].startswith("|") and len(clean_lines[best_line - 1]) + len(clean_lines[best_line]) >= MAX_EXCERPT_CHARS:
            exc = clean_lines[best_line]
        elif best_line > 0 and not lead.startswith(("|", "- ", "* ", "+ ")):
            lead_part = lead if len(lead) <= 260 else lead[:258].rstrip() + " …"
            tail_part = " ".join(clean_lines[best_line : best_line + 2])
            sep = " … " if (best_line > 1 and not lead_part.endswith("…")) else " "
            exc = f"{lead_part}{sep}{tail_part}"
        else:
            exc = " ".join(clean_lines[max(0, best_line - 1) : best_line + 3])
        if len(exc) > MAX_EXCERPT_CHARS:
            exc = exc[: MAX_EXCERPT_CHARS - 20].rstrip() + " … [excerpt truncated]"
        out[rel] = (st, en, heading, exc)
    return out


def _bounded(lines: list[str]) -> str:
    text = "\n".join(lines) + "\n"
    return text if len(text) <= MAX_OUTPUT_CHARS else text[: MAX_OUTPUT_CHARS - 60] + "\n[Output truncated; narrow query.]\n"


def _query_with_conn(
    conn: sqlite3.Connection,
    query: str,
    folder: str,
    aliases: list[list[str]],
    *,
    limit: int,
    offset: int,
) -> str:
    tokens = _tokenize(query)
    groups = _term_groups(tokens, aliases)
    and_expr, or_expr = _groups_expr(groups, "AND"), _groups_expr(groups, "OR")
    if not and_expr:
        return "Matching pages: 0; offset: 0; returned: 0.\n"

    where = "docs_fts MATCH ?" + (" AND d.folder = ?" if folder else "")
    base_params: list[Any] = [folder] if folder else []
    sql = (
        "SELECT d.rel, d.stem, d.title, d.freshness, d.is_meta, d.is_source, d.is_deprecated, "
        "bm25(docs_fts, 0.0, 14.0, 12.0, 10.0, 7.0, 6.0, 5.0, 4.0, 1.0) AS score "
        f"FROM docs_fts JOIN docs d ON docs_fts.rel = d.rel WHERE {where} ORDER BY score"
    )
    rel_sql = f"SELECT d.rel FROM docs_fts JOIN docs d ON docs_fts.rel = d.rel WHERE {where}"
    and_rows = conn.execute(sql, [and_expr, *base_params]).fetchall()
    and_rels = {r[0] for r in and_rows}
    rows = list(and_rows)
    group_hits: dict[str, int] = {}
    group_exprs = [ge for g in groups if (ge := _groups_expr([g], "OR"))]

    if (not and_rows or (len(groups) >= 3 and len(and_rows) < 5)) and len(groups) > 1 and or_expr:
        extra = [r for r in conn.execute(sql, [or_expr, *base_params]).fetchall() if r[0] not in and_rels]
        if extra:
            for ge in group_exprs:
                for (rel,) in conn.execute(rel_sql, [ge, *base_params]):
                    group_hits[rel] = group_hits.get(rel, 0) + 1
            min_hits = 2 if and_rows else 1
            rows.extend(r for r in extra if group_hits.get(r[0], 0) >= min_hits)
    if not rows:
        return "Matching pages: 0; offset: 0; returned: 0.\n"

    cand_rels = {r[0] for r in rows}
    hdr_hits: dict[str, int] = {}
    purpose_hits: dict[str, int] = {}
    for ge in group_exprs:
        for (rel,) in conn.execute(rel_sql, [f"{{stem title aliases}}: {ge}", *base_params]):
            if rel in cand_rels:
                hdr_hits[rel] = hdr_hits.get(rel, 0) + 1
        if len(groups) >= 3:
            for (rel,) in conn.execute(rel_sql, [f"use_cases: {ge}", *base_params]):
                if rel in cand_rels:
                    purpose_hits[rel] = purpose_hits.get(rel, 0) + 1

    norm_q = " ".join(tokens)
    q_fold = _fold(query.strip())
    expanded_tokens = {tok for g in groups for m in g for tok in _TOKEN_RE.findall(_fold(m))}
    n_groups = len(groups)
    ranked: list[tuple[float, dict[str, Any]]] = []
    for rel, stem, title, freshness, is_meta, is_source, is_dep, bm25_val in rows:
        score = max(1e-9, -float(bm25_val))
        partial = rel not in and_rels
        matched_groups = max(1, group_hits.get(rel, 1)) if partial else n_groups
        if partial:
            cov = matched_groups / n_groups
            score *= 0.15 + 0.85 * cov * cov
        if matched_groups >= 2 and purpose_hits.get(rel) == matched_groups:
            score *= 1.5
        stem_tokens = _TOKEN_RE.findall(_fold(stem))
        title_tokens = _TOKEN_RE.findall(_POSSESSIVE_RE.sub(r"\1", _fold(title)))
        hh = hdr_hits.get(rel, 0)
        stem_covered = bool(stem_tokens) and set(stem_tokens) <= expanded_tokens
        title_covered = bool(title_tokens) and set(title_tokens) <= expanded_tokens
        exact_title = q_fold == _fold(title.strip()) or norm_q in {" ".join(stem_tokens), " ".join(title_tokens)}

        if exact_title:
            score *= 4.0
        elif not (is_source and not folder):
            if hh == n_groups and (stem_covered or title_covered):
                score *= 4.0
            elif hh == n_groups:
                score *= 2.4
            elif stem_covered:
                score *= 1.8
        if is_dep:
            score *= 0.70 if (hh / n_groups >= 0.5 or stem_covered) else 0.25
        if is_source and not folder and not exact_title:
            score *= 0.42
        elif not is_dep and (freshness == "current-state" or is_meta):
            score *= 1.25 if freshness == "current-state" else 1.15
        ranked.append((score, {"rel": rel, "title": title, "historical": bool(is_dep), "partial": partial}))

    ranked.sort(key=lambda item: (-item[0], item[1]["rel"]))
    docs = [d for _, d in ranked]
    page = docs[offset : offset + limit]
    snippets = _select_snippets(conn, page, groups)
    lines = [f"Matching pages: {len(docs)}; offset: {offset}; returned: {len(page)}."]
    if not and_rows and page:
        lines.append("Showing closest partial matches.")
    for doc in page:
        st, en, heading, exc = snippets[doc["rel"]]
        tags = (" [historical]" if doc["historical"] else "") + (" [partial match]" if doc["partial"] else "")
        lines.append(f"{doc['rel']}:{st}-{en} | {doc['title']} | {heading}{tags}\n  {exc}")
    return _bounded(lines)


def lookup_query(
    repo_root: Path,
    query: str,
    folder: str = "",
    *,
    limit: int = MAX_RESULTS,
    offset: int = 0,
    allow_rebuild: bool = True,
    conn: sqlite3.Connection | None = None,
    aliases: list[list[str]] | None = None,
) -> str:
    root = repo_root.resolve()
    if folder and folder not in load_folder_types(root):
        raise ValueError(f"unknown entity folder: {folder}")
    if not query.strip() or not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError("query must be nonempty, limit 1..12, offset >= 0")
    alias_groups = _load_aliases(root) if aliases is None else aliases
    if conn is not None:
        return _query_with_conn(conn, query, folder, alias_groups, limit=limit, offset=offset)
    with closing(_open_db(root, allow_rebuild=allow_rebuild)) as local_conn:
        return _query_with_conn(local_conn, query, folder, alias_groups, limit=limit, offset=offset)


def lookup_glossary(
    repo_root: Path,
    query: str = "",
    *,
    limit: int = MAX_RESULTS,
    offset: int = 0,
    allow_rebuild: bool = True,
    conn: sqlite3.Connection | None = None,
    aliases: list[list[str]] | None = None,
) -> str:
    if not 1 <= limit <= MAX_RESULTS or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_RESULTS} and offset >= 0")
    root = repo_root.resolve()
    if not query.strip():
        all_rows = [f"wiki/glossary.md:{ln}: ### {term} ({sec})" for ln, sec, term, _ in _parse_glossary(root)]
        sel = all_rows[offset : offset + limit]
        return _bounded([f"Glossary matches: {len(all_rows)}; offset: {offset}; returned: {len(sel)}.", *sel])
    tokens = _tokenize(query)
    groups = _term_groups(tokens, _load_aliases(root) if aliases is None else aliases)
    and_expr, or_expr = _groups_expr(groups, "AND"), _groups_expr(groups, "OR")
    if not and_expr:
        return "Glossary matches: 0; offset: 0; returned: 0.\n"
    sql = "SELECT line_no, section, term, body, bm25(glossary_fts, 0.0, 2.0, 12.0, 1.0) AS s FROM glossary_fts WHERE glossary_fts MATCH ? ORDER BY s"

    def _run(c: sqlite3.Connection) -> list[tuple[Any, ...]]:
        res = c.execute(sql, [and_expr]).fetchall()
        return res if (res or len(groups) <= 1 or not or_expr) else c.execute(sql, [or_expr]).fetchall()

    if conn is not None:
        rows = _run(conn)
    else:
        with closing(_open_db(root, allow_rebuild=allow_rebuild)) as local_conn:
            rows = _run(local_conn)
    norm_q = " ".join(tokens)
    q_fold = _fold(query.strip())
    scored: list[tuple[float, str]] = []
    for ln, sec, term, body, raw_s in rows:
        gscore = max(1e-9, -float(raw_s))
        norm_term = " ".join(_TOKEN_RE.findall(_POSSESSIVE_RE.sub(r"\1", _fold(term))))
        if q_fold == _fold(term.strip()) or norm_term == norm_q:
            gscore *= 4.0
        elif f" {norm_q} " in f" {norm_term} ":
            gscore *= 1.8
        scored.append((gscore, f"wiki/glossary.md:{ln} | {sec} | {term}\n  {body[:MAX_EXCERPT_CHARS]}"))
    scored.sort(key=lambda item: (-item[0], item[1]))
    sel = [entry for _, entry in scored[offset : offset + limit]]
    return _bounded([f"Glossary matches: {len(scored)}; offset: {offset}; returned: {len(sel)}.", *sel])


def lookup_backlinks(repo_root: Path, slug: str, *, allow_rebuild: bool = True) -> str:
    clean = Path(slug.strip().removesuffix(".md")).stem
    if not clean:
        raise ValueError("backlinks requires a page slug")
    root = repo_root.resolve()
    with closing(_open_db(root, allow_rebuild=allow_rebuild)) as conn:
        exists = clean in META_PAGES or conn.execute("SELECT 1 FROM docs WHERE stem = ? LIMIT 1", (clean,)).fetchone() is not None
        if not exists:
            raise ValueError(f"unknown wiki page slug: {clean}")
        rows = conn.execute("SELECT src_folder, src_stem FROM links WHERE dst_slug = ? ORDER BY src_folder, src_stem", (clean,)).fetchall()
    if not rows:
        return f"Backlinks for {clean}: 0.\n"
    by_folder: dict[str, list[str]] = {}
    for folder, src_stem in rows:
        by_folder.setdefault(folder, []).append(src_stem)
    lines = [f"Backlinks for {clean}: {len(rows)}."]
    lines.extend(f"  {'wiki/' if f == 'wiki root' else f'{f}/'}: {', '.join(by_folder[f])}" for f in sorted(by_folder))
    return _bounded(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-rebuild", action="store_true", help="Do not write tmp/wiki-search.sqlite")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("query", "glossary"):
        p = sub.add_parser(name)
        p.add_argument("--query", required=name == "query", default="")
        if name == "query":
            p.add_argument("--folder", default="")
        p.add_argument("--limit", type=int, default=MAX_RESULTS)
        p.add_argument("--offset", type=int, default=0)
        p.add_argument("--repo-root", type=Path, default=Path.cwd())
        p.add_argument("--no-rebuild", action="store_true", default=argparse.SUPPRESS)
    bl = sub.add_parser("backlinks")
    bl.add_argument("slug")
    bl.add_argument("--repo-root", type=Path, default=Path.cwd())
    bl.add_argument("--no-rebuild", action="store_true", default=argparse.SUPPRESS)

    args = ap.parse_args(argv)
    allow_rebuild = not args.no_rebuild
    try:
        if args.command == "query":
            out = lookup_query(args.repo_root, args.query, args.folder, limit=args.limit, offset=args.offset, allow_rebuild=allow_rebuild)
        elif args.command == "glossary":
            out = lookup_glossary(args.repo_root, args.query, limit=args.limit, offset=args.offset, allow_rebuild=allow_rebuild)
        else:
            out = lookup_backlinks(args.repo_root, args.slug, allow_rebuild=allow_rebuild)
    except (OSError, ValueError, sqlite3.Error) as exc:
        ap.error(str(exc))
    print(out, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
