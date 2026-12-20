"""Resolve named wiki pages and registered originals without reading raw content."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from _fs import KEBAB_RE, resolve_repo_path, validate_repo_path
from wiki_provenance import MANIFEST_PATH, _parse_manifest_bytes

INTENTS = ("auto", "general", "document", "originals")


def _originals(root: Path, key: str, *, owner: str = "") -> list[tuple[str, str]]:
    """Return every matching (owner, path), including repeated basenames under one owner."""
    manifest = root / MANIFEST_PATH
    if (root / "wiki").is_symlink() or manifest.parent.is_symlink() or manifest.is_symlink():
        raise ValueError("symlink not permitted for document registry")
    if not manifest.exists():
        return []
    resolve_repo_path(MANIFEST_PATH, repo_root=root, allowed_prefixes=("wiki",))
    records, errors = _parse_manifest_bytes(manifest.read_bytes())
    if errors:
        raise ValueError(errors[0])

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


def is_document_path(key: str) -> bool:
    return key.startswith(("wiki/", "raw/", "/", "./", "../")) or "\\" in key


def resolve_documents(
    root: Path, conn: sqlite3.Connection, query: str, folder: str, intent: str,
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
    originals = [] if folder not in ("", "sources") else _originals(root, key, owner=owner)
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
