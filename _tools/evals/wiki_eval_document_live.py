#!/usr/bin/env python3
"""Check exact document retrieval against the local pages and file registry."""

from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path

from eval_lib import REPO_ROOT
from _fs import META_PAGES, find_meta_path, load_json, resolve_repo_path
from _wiki_parse import ParsedPage, extract_leading_h1, get_entity_pages
from wiki_documents import is_document_path
from wiki_lookup import LookupSession

# The visible result must identify both the owning wiki page and the original.
type Target = tuple[str, str]
type Cases = dict[str, dict[str, str]]


def _inventory(root: Path) -> tuple[Cases, dict[str, set[Target]]]:
    cases: Cases = defaultdict(dict)
    targets: dict[str, set[Target]] = defaultdict(set)

    def add(kind: str, query: str, page: str, raw: str = "", *, meta: bool = False) -> None:
        key = query.casefold()
        # Searchable meta pages can collide, but never create cases for an empty template.
        if not meta:
            cases[kind][key] = query
        targets[key].add((page, raw))

    def add_page(path: Path, *, meta: bool) -> None:
        page = resolve_repo_path(path.relative_to(root).as_posix(), repo_root=root, allowed_prefixes=("wiki",))
        parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
        add("page path", page, page, meta=meta)
        add("page filename", path.name, page, meta=meta)
        add("page slug", path.stem, page, meta=meta)
        title = (parsed.fm or {}).get("title", "").strip() or (extract_leading_h1(parsed) if meta else None) or path.stem
        # A path always identifies the file, even if another page uses it as a title.
        if not is_document_path(title.casefold()):
            add("page title", title, page, meta=meta)

    for path in get_entity_pages(root / "wiki"):
        add_page(path, meta=False)
    for name in sorted(META_PAGES):
        path = find_meta_path(root / "wiki", name, allow_legacy_root=True)
        if path.is_file() and not path.is_symlink():
            add_page(path, meta=True)

    manifest = resolve_repo_path("wiki/_state/raw-artifacts.json", repo_root=root, allowed_prefixes=("wiki",))
    for art in load_json(root / manifest)["artifacts"]:
        owner = f"wiki/sources/{art['source_slug']}.md"
        for member in art["files"]:
            raw = member["path"]
            add("original path", raw, owner, raw)
            add("original filename", Path(raw).name, owner, raw)
    return cases, targets


def _check(session: LookupSession, query: str, intent: str, expected: set[Target]) -> bool:
    notice = "Ambiguous" if len(expected) > 1 else "Exact document"
    if intent == "originals":
        notice = "Registered originals"
    found: list[Target] = []
    for offset in range(0, len(expected), 5):
        text = session.query(query, limit=5, offset=offset, intent=intent)
        lines = text.splitlines()
        if not any(line.startswith(notice) for line in lines):
            return False
        for line in lines:
            if line.startswith("wiki/"):
                raw = line.removesuffix(" [historical]").partition(" [registered: ")[2].removesuffix("]")
                found.append((line.split(":", 1)[0], raw))
    return len(found) == len(expected) and set(found) == expected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    root = parser.parse_args(argv).repo_root.resolve()
    cases, targets = _inventory(root)
    if not cases:
        print("Document checks skipped. No pages or registered files yet.")
        return 0

    failures = 0
    with LookupSession(root) as session:
        for kind, queries in cases.items():
            for ambiguous in (False, True):
                selected = [(key, q) for key, q in queries.items() if (len(targets[key]) > 1) == ambiguous]
                if not selected:
                    continue
                misses = [i for i, (key, q) in enumerate(selected, 1) if not _check(session, q, "document", targets[key])]
                label = "ambiguous" if ambiguous else "unique"
                print(f"{kind} ({label}) {len(selected) - len(misses)}/{len(selected)}")
                if misses:
                    print("  Failed case numbers (first 10)", misses[:10])
                    failures += len(misses)
        owners: dict[str, set[Target]] = defaultdict(set)
        for key in cases.get("original path", {}):
            for page, path in targets[key]:
                owners[page].add((page, path))
        if owners:
            passed = sum(_check(session, page, "originals", files) for page, files in owners.items())
            print(f"source originals {passed}/{len(owners)}")
            failures += len(owners) - passed
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
