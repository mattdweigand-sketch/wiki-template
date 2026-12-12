#!/usr/bin/env python3
"""Verify schema documentation stays in parity with _meta/entity-catalog.json."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from _wiki_parse import _context_mask
from wiki_registries import CatalogError, EntityTypeSpec, load_entity_catalog

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DOC = "_meta/schema.md"
CATALOG_REL = "_meta/entity-catalog.json"
SITES = (
    ("entity-folders", "AGENTS.md", "FOLDER_TYPE_KEYS", "inline-list"),
    ("entity-table-folders", SCHEMA_DOC, "FOLDER_TYPE_KEYS", "table-location"),
    ("entity-type", SCHEMA_DOC, "FOLDER_TYPE_VALUES", "pipe-enum"),
)
CATALOG_MARKER = "<!-- parity:catalog key=entity-catalog -->"
MARKER_RE = re.compile(r"<!--\s*parity:enum\s+key=(?P<key>[a-z0-9]+(?:-[a-z0-9]+)*)\s*-->")
COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
PIPE_ENUM_RE = re.compile(r"^(?P<field>[A-Za-z_][A-Za-z0-9_-]*):\s*(?P<values>.+)$")
FOLDER_RE = re.compile(r"wiki/([a-z0-9]+(?:-[a-z0-9]+)*)/")
DIVIDER_RE = re.compile(r":?-{3,}:?")
CATALOG_HEADERS = ["type", "location", "purpose", "review date", "authority freshness", "verification"]


def _markdown_files(repo_root: Path) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "--", "*.md"],
            check=True,
            capture_output=True,
            text=True,
        )
        return sorted(line for line in proc.stdout.splitlines() if line)
    except (OSError, subprocess.CalledProcessError):
        return sorted(
            p.relative_to(repo_root).as_posix()
            for p in repo_root.rglob("*.md")
            if ".git" not in p.relative_to(repo_root).parts
        )


def _clean_token(token: str) -> str:
    token = token.strip().replace("\\`", "`").replace("**", "")
    while len(token) >= 2 and token[0] == token[-1] == "`":
        token = token[1:-1].strip()
    return token


def _first_nonblank_after(lines: list[str], idx: int) -> str | None:
    for line in lines[idx + 1 :]:
        if line.strip():
            return line
    return None


def _table_rows_after(lines: list[str], idx: int) -> tuple[list[list[str]] | None, str | None]:
    start = None
    for i in range(idx + 1, len(lines)):
        s = lines[i].strip()
        if not s or COMMENT_RE.fullmatch(s):
            continue
        if s.startswith("|"):
            start = i
            break
        return None, "expected a markdown table after marker"
    if start is None:
        return None, "expected a markdown table after marker"
    table_lines = []
    for line in lines[start:]:
        if not line.strip().startswith("|"):
            break
        table_lines.append(line)
    rows = [[_clean_token(c) for c in line.strip().strip("|").split("|")] for line in table_lines]
    if len(rows) < 3:
        return None, "markdown table must include header, divider, and data rows"
    return rows, None


def _is_divider(row: list[str]) -> bool:
    return all(DIVIDER_RE.fullmatch(c.strip()) for c in row)


def _extract_values(mode: str, lines: list[str], idx: int) -> tuple[set[str] | None, str | None]:
    if mode == "pipe-enum":
        line = _first_nonblank_after(lines, idx)
        if line is None:
            return None, "expected a non-blank pipe-enum line after marker"
        s = line.strip()
        if s.startswith("- "):
            s = s[2:].strip()
        s = s.replace("\\`", "`").strip()
        if s.startswith("`") and s.endswith("`"):
            s = s[1:-1].strip()
        m = PIPE_ENUM_RE.match(s.split("#", 1)[0].strip())
        if not m or "|" not in m.group("values"):
            return None, "expected '<field>: v1 | v2 | ...' after marker"
        vals = {_clean_token(p) for p in m.group("values").split("|") if _clean_token(p)}
        return (vals, None) if vals else (None, "pipe-enum line yielded no values")
    if mode == "inline-list":
        line = _first_nonblank_after(lines, idx)
        if line is None:
            return None, "expected an inline list after marker"
        m = re.match(r"\*\*[^*]+:\*\*\s*(?P<values>.+)$", line.strip())
        if not m:
            return None, "expected bold-prefix comma-separated inline list after marker"
        vals = {_clean_token(p) for p in m.group("values").split(",") if _clean_token(p)}
        return (vals, None) if vals else (None, "inline list yielded no values")
    if mode == "table-location":
        rows, err = _table_rows_after(lines, idx)
        if err or rows is None:
            return None, err
        header = [c.lower() for c in rows[0]]
        if "location" not in header:
            return None, "table header has no Location column"
        loc = header.index("location")
        vals: set[str] = set()
        for row in rows[1:]:
            if _is_divider(row):
                continue
            if len(row) <= loc:
                return None, "table row is missing the Location column"
            m = FOLDER_RE.search(row[loc])
            if not m:
                return None, f"Location cell lacks wiki/<folder>/ value: {row[loc]!r}"
            vals.add(m.group(1))
        return (vals, None) if vals else (None, "table Location column yielded no folder values")
    return None, f"unknown extraction mode {mode!r}"


def _catalog_row(e: EntityTypeSpec) -> tuple[str, ...]:
    return (e.type_name, e.folder, e.purpose, e.review_date, e.authority_freshness, e.verification)


def _catalog_table_problems(repo_root: Path, catalog_entries: tuple[EntityTypeSpec, ...] | None) -> list[str]:
    if catalog_entries is None:
        return []
    try:
        lines = (repo_root / SCHEMA_DOC).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return [f"{SCHEMA_DOC}: entity-catalog: cannot read catalog table: {exc}"]
    markers = [i for i, line in enumerate(lines) if line.strip() == CATALOG_MARKER]
    if len(markers) != 1:
        msg = "missing parity marker" if not markers else f"duplicate parity marker ({len(markers)} occurrences)"
        return [f"{SCHEMA_DOC}: entity-catalog: {msg}"]
    rows, err = _table_rows_after(lines, markers[0])
    if err or rows is None:
        return [f"{SCHEMA_DOC}: entity-catalog: extraction failure: {err}"]
    if [c.lower() for c in rows[0]] != CATALOG_HEADERS:
        return [f"{SCHEMA_DOC}: entity-catalog: table header differs from the contract"]

    documented: dict[str, tuple[str, ...]] = {}
    problems: list[str] = []
    for row in rows[1:]:
        if _is_divider(row):
            continue
        if len(row) != len(CATALOG_HEADERS):
            problems.append(f"{SCHEMA_DOC}: entity-catalog: table row has {len(row)} columns instead of {len(CATALOG_HEADERS)}")
            continue
        m = FOLDER_RE.search(row[1])
        if not m:
            problems.append(f"{SCHEMA_DOC}: entity-catalog: Location cell lacks wiki/<folder>/ value: {row[1]!r}")
            continue
        folder = m.group(1)
        if folder in documented:
            problems.append(f"{SCHEMA_DOC}: entity-catalog: duplicate row for {folder}")
            continue
        documented[folder] = (_clean_token(row[0]).lower(), folder, row[2], row[3], row[4], row[5])

    expected = {e.folder: _catalog_row(e) for e in catalog_entries}
    for folder in sorted(set(expected) - set(documented)):
        problems.append(f"{SCHEMA_DOC}: entity-catalog: missing row for {folder}")
    for folder in sorted(set(documented) - set(expected)):
        problems.append(f"{SCHEMA_DOC}: entity-catalog: extra row for {folder}")
    for folder in sorted(set(expected) & set(documented)):
        for i, col in enumerate(CATALOG_HEADERS):
            if expected[folder][i] != documented[folder][i]:
                problems.append(
                    f"{SCHEMA_DOC}: entity-catalog: {folder} {col} drift; "
                    f"expected {expected[folder][i]!r}, got {documented[folder][i]!r}"
                )
    return problems


def _unmasked_comments(text: str) -> list[str]:
    if "parity" not in text.lower():
        return []
    masked = _context_mask(text, frontmatter="none", mask_comments=False, mask_inline_code=False)
    return COMMENT_RE.findall(masked)


def schema_doc_parity_problems(
    repo_root: Path = REPO_ROOT,
    constants: dict | None = None,
) -> list[str]:
    """Check marked doc enumerations and catalog table against _meta/entity-catalog.json."""
    problems: list[str] = []
    catalog_entries: tuple[EntityTypeSpec, ...] | None = None
    try:
        catalog = load_entity_catalog(repo_root / CATALOG_REL)
        catalog_entries = catalog.entries
        live_consts = {
            "FOLDER_TYPE_KEYS": set(catalog.folder_types),
            "FOLDER_TYPE_VALUES": set(catalog.folder_types.values()),
        }
    except CatalogError as exc:
        if constants is None:
            return [f"{CATALOG_REL}: cannot validate catalog parity: {exc}"]
        live_consts = {}

    constant_sets = live_consts if constants is None else {k: set(v) for k, v in constants.items()}
    registry = {key: (file_name, const, mode) for key, file_name, const, mode in SITES}
    registered_files = sorted({file_name for _, file_name, _, _ in SITES})

    for file_name in _markdown_files(repo_root):
        if file_name in registered_files:
            continue
        try:
            text = (repo_root / file_name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for comment in _unmasked_comments(text):
            if "parity" in comment.lower() and "enum" in comment.lower():
                problems.append(f"{file_name}: unregistered parity enum marker: {comment.strip()}")

    lines_by_file: dict[str, list[str]] = {}
    markers_by_file: dict[str, dict[str, list[int]]] = {}
    for file_name in registered_files:
        try:
            text = (repo_root / file_name).read_text(encoding="utf-8")
        except FileNotFoundError:
            problems.append(f"{file_name}: registered schema-doc parity file missing")
            continue
        except UnicodeDecodeError as exc:
            problems.append(f"{file_name}: not valid UTF-8: {exc}")
            continue
        lines = text.splitlines()
        lines_by_file[file_name] = lines
        markers: dict[str, list[int]] = {}
        for i, line in enumerate(lines):
            m = MARKER_RE.fullmatch(line.strip())
            if m:
                key = m.group("key")
                if key not in registry:
                    problems.append(f"{file_name}: {key}: unknown parity marker key")
                elif registry[key][0] != file_name:
                    problems.append(f"{file_name}: {key}: registered owner is {registry[key][0]}")
                markers.setdefault(key, []).append(i)
        for comment in _unmasked_comments(text):
            if not MARKER_RE.fullmatch(comment.strip()) and "parity" in comment.lower() and "enum" in comment.lower():
                problems.append(f"{file_name}: malformed parity enum marker: {comment.strip()}")
        markers_by_file[file_name] = markers

    for key, file_name, const_name, mode in SITES:
        if file_name not in lines_by_file:
            continue
        markers = markers_by_file.get(file_name, {}).get(key, [])
        if len(markers) != 1:
            msg = "missing parity marker" if not markers else f"duplicate parity marker ({len(markers)} occurrences)"
            problems.append(f"{file_name}: {key}: {msg}")
            continue
        if const_name not in constant_sets:
            problems.append(f"{file_name}: {key}: missing checker constant {const_name}")
            continue
        vals, err = _extract_values(mode, lines_by_file[file_name], markers[0])
        if err or vals is None:
            problems.append(f"{file_name}: {key}: extraction failure for {mode}: {err}")
            continue
        expected = constant_sets[const_name]
        if missing := expected - vals:
            problems.append(f"{file_name}: {key}: enum drift missing-from-doc: {', '.join(sorted(missing))}")
        if extra := vals - expected:
            problems.append(f"{file_name}: {key}: enum drift extra-in-doc: {', '.join(sorted(extra))}")

    problems.extend(_catalog_table_problems(repo_root, catalog_entries))
    return problems


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    problems = schema_doc_parity_problems()
    if problems:
        print("Schema-doc parity problems found:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("Schema documentation matches the entity catalog.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
