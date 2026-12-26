"""Resolve named wiki pages and registered originals without reading raw content."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from _fs import KEBAB_RE, META_PAGES, find_meta_path, resolve_repo_path, validate_repo_path
from _wiki_parse import ParsedPage, extract_leading_h1
from wiki_provenance import MANIFEST_PATH, _parse_manifest_bytes

INTENTS = ("auto", "general", "document", "originals")
_NON_FTS_META = frozenset({"glossary", "index", "log", "status"}) & META_PAGES


def load_manifest_records(root: Path) -> list[dict[str, Any]]:
    manifest = root / MANIFEST_PATH
    if (root / "wiki").is_symlink() or manifest.parent.is_symlink() or manifest.is_symlink():
        raise ValueError("symlink not permitted for document registry")
    if not manifest.exists():
        return []
    resolve_repo_path(MANIFEST_PATH, repo_root=root, allowed_prefixes=("wiki",))
    records, errors = _parse_manifest_bytes(manifest.read_bytes())
    if errors:
        raise ValueError(errors[0])
    return records


def _originals(
    root: Path, key: str, *, owner: str = "", manifest_records: list[dict[str, Any]] | None = None
) -> list[tuple[str, str]]:
    """Return every matching (owner, path), including repeated basenames under one owner."""
    records = load_manifest_records(root) if manifest_records is None else manifest_records
    found: list[tuple[str, str]] = []
    for record in records:
        slug = record.get("source_slug") if isinstance(record, dict) else None
        if not isinstance(slug, str) or not KEBAB_RE.fullmatch(slug) or not isinstance(record.get("files"), list):
            raise ValueError(f"invalid document record in {MANIFEST_PATH}")
        if owner and slug != owner:
            continue
        for member in record["files"]:
            path = member.get("path") if isinstance(member, dict) else None
            if not isinstance(path, str):
                raise ValueError(f"invalid document path in {MANIFEST_PATH}")
            if not owner and key not in (path.casefold(), path.rsplit("/", 1)[-1].casefold()):
                continue
            validate_repo_path(path, allowed_prefixes=("raw",))
            if not path.isprintable() or path.count("/") < 2:
                raise ValueError("invalid registered path")
            target = root
            for part in path.split("/"):
                target /= part
                if target.is_symlink():
                    raise ValueError("symlink not permitted in registered path")
            found.append((f"wiki/sources/{slug}.md", path))
    return found


def _non_fts_meta_pages(root: Path) -> list[dict[str, Any]]:
    wiki_root = root / "wiki"
    if not wiki_root.is_dir() or wiki_root.is_symlink():
        return []
    out: list[dict[str, Any]] = []
    for name in sorted(_NON_FTS_META):
        path = find_meta_path(wiki_root, name, allow_legacy_root=True)
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        parts = rel[len("wiki/") :].split("/")
        folder = "wiki root" if len(parts) == 1 else parts[0]
        try:
            parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
            title = (parsed.fm or {}).get("title", "").strip() or extract_leading_h1(parsed) or path.stem
        except (OSError, UnicodeDecodeError):
            title = path.stem
        out.append({
            "rel": rel,
            "folder": folder,
            "stem": path.stem,
            "title": title,
            "freshness": "",
            "is_meta": True,
            "is_source": False,
            "is_deprecated": False,
            "partial": False,
            "historical": False,
            "raw_path": None,
        })
    return out


def is_document_path(key: str) -> bool:
    return key.startswith(("wiki/", "raw/", "/", "./", "../")) or "\\" in key


def resolve_documents(
    root: Path,
    conn: sqlite3.Connection,
    query: str,
    folder: str,
    intent: str,
    *,
    manifest_records: list[dict[str, Any]] | None = None,
    extra_meta: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """Return strict exact matches for document/originals intents, or None for ranked search."""
    if intent not in INTENTS:
        raise ValueError(f"unknown query intent: {intent}")
    if intent in ("auto", "general"):
        return None
    key = query.strip().casefold()
    path_like = is_document_path(key)
    owner = ""
    if intent == "originals":
        owner = key.removeprefix("wiki/sources/").removesuffix(".md")
        if not KEBAB_RE.fullmatch(owner) or folder not in ("", "sources"):
            return []
    originals = [] if folder not in ("", "sources") else _originals(root, key, owner=owner, manifest_records=manifest_records)
    wanted = {src for src, _ in originals}
    pages: dict[str, dict[str, Any]] = {}
    hits: list[dict[str, Any]] = []
    rows = conn.cursor()
    rows.row_factory = sqlite3.Row
    for row in rows.execute("SELECT * FROM docs WHERE ? = '' OR folder = ?", (folder, folder)):
        rel = row["rel"]
        name = rel.rsplit("/", 1)[-1].casefold()
        exact = not owner and (
            key in (rel.casefold(), name, row["stem"].casefold())
            or (not path_like and key == row["title"].casefold())
        )
        if not exact and rel not in wanted:
            continue
        page = dict(row)
        page.update(partial=False, historical=bool(row["is_deprecated"]), raw_path=None)
        page["is_source"] = bool(row["is_source"])
        page["is_meta"] = bool(row["is_meta"])
        pages[rel] = page
        if exact:
            hits.append(page)
    if not owner and not folder:
        meta_pages = _non_fts_meta_pages(root) if extra_meta is None else extra_meta
        for page in meta_pages:
            rel = str(page["rel"])
            if rel in pages:
                continue
            name = rel.rsplit("/", 1)[-1].casefold()
            if key in (rel.casefold(), name, str(page["stem"]).casefold()) or (
                not path_like and key == str(page["title"]).casefold()
            ):
                pages[rel] = dict(page)
                hits.append(pages[rel])
    for source, path in originals:
        if source not in pages:
            raise ValueError(f"missing registered owner: {source}")
        hits.append({**pages[source], "raw_path": path})
    return sorted(hits, key=lambda h: (bool(h["raw_path"]), h["historical"], h["rel"], h["raw_path"] or ""))


def document_notice(count: int, intent: str = "document") -> str:
    if intent == "originals":
        return "Registered originals for this source." if count else "No registered originals found."
    if not count:
        return (
            "No exact document found. For a partial title or topic, try a ranked "
            "--intent general query across all shelves (omit --folder)."
        )
    guidance = " Use --intent originals with a source page path to list its files."
    if count > 1:
        return "Ambiguous document name. Choose a full path." + guidance
    return "Exact document match." + guidance


def document_marker(doc: dict[str, Any]) -> str:
    registered = f" [registered: {doc['raw_path']}]" if doc.get("raw_path") else ""
    return registered + (" [historical]" if doc.get("historical") else "")
