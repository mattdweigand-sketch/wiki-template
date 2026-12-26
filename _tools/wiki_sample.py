#!/usr/bin/env python3
"""Sample cited claim lines from entity pages for manual verifier review."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from _wiki import HEADING_RE, ParsedPage, extract_source_paths, get_entity_pages

_MD_LINK_TARGET = r"\[[^\[\]\r\n]+\]\(([^()\s#]+\.md)(?:#[^()\s]+)?\)"
_EXPLICIT_CITE_RE = re.compile(
    rf"\(\s*(?:[^()]*?[;,]\s*)?sources?:\s*(?P<links>(?:{_MD_LINK_TARGET})(?:\s*,\s*(?:{_MD_LINK_TARGET}))*)\s*\)",
    re.IGNORECASE,
)
_LINK_TARGET_RE = re.compile(_MD_LINK_TARGET)
_TABLE_SRC_RE = re.compile(r"\[[^\[\]\r\n]+\]\(((?:\.\./)?sources/[a-z0-9]+(?:-[a-z0-9]+)*\.md)(?:#[^()\s]+)?\)")


def _cited_targets(visible_line: str) -> list[str]:
    targets: list[str] = []
    for m in _EXPLICIT_CITE_RE.finditer(visible_line):
        targets.extend(_LINK_TARGET_RE.findall(m.group("links")))
    if visible_line.lstrip().startswith("|"):
        targets.extend(_TABLE_SRC_RE.findall(visible_line))
    return list(dict.fromkeys(targets))


def _resolve_citations(root: Path, page: Path, targets: list[str]) -> dict[str, list[str]]:
    resolved: dict[str, list[str]] = {}
    for raw_target in targets:
        cand = (page.parent / urllib.parse.unquote(raw_target)).resolve()
        if not cand.is_relative_to(root) or not cand.is_file():
            continue
        rel = cand.relative_to(root).as_posix()
        raws: list[str] = []
        if cand.parent == root / "wiki/sources":
            parsed = ParsedPage(cand, cand.read_text(encoding="utf-8"))
            for item in parsed.source_items:
                rpaths, _ = extract_source_paths(item, repo_root=root)
                raws.extend(rpaths)
        resolved[rel] = sorted(dict.fromkeys(raws))
    return resolved


def collect_cited_claims(repo_root: Path, *, paths: list[str] | None = None) -> list[dict[str, Any]]:
    root = repo_root.resolve()
    entity_pages = [p for p in get_entity_pages(root / "wiki") if p.parent.name != "sources"]
    by_rel = {p.relative_to(root).as_posix(): p for p in entity_pages}
    selected: list[Path]
    if paths is not None:
        selected = []
        seen: set[str] = set()
        for raw_p in paths:
            clean = raw_p.strip().removeprefix("./")
            if clean not in by_rel and f"wiki/{clean}" in by_rel:
                clean = f"wiki/{clean}"
            if clean not in by_rel:
                raise ValueError(f"path is not a non-source entity page: {raw_p!r}")
            if clean not in seen:
                seen.add(clean)
                selected.append(by_rel[clean])
    else:
        selected = entity_pages

    claims: list[dict[str, Any]] = []
    for page in selected:
        rel = page.relative_to(root).as_posix()
        parsed = ParsedPage(page, page.read_text(encoding="utf-8"))
        raw_lines = parsed.body.splitlines()
        masked_lines = parsed.masked_body.splitlines()
        in_related = False
        for offset, (raw, vis) in enumerate(zip(raw_lines, masked_lines, strict=True)):
            if m := HEADING_RE.match(vis):
                level = len(m.group(1))
                title = m.group(2).strip().casefold()
                if level == 2 and title == "related pages":
                    in_related = True
                    continue
                if in_related and level <= 2:
                    in_related = False
            if in_related:
                continue
            if targets := _cited_targets(vis.replace("\x00", " ")):
                sources = _resolve_citations(root, page, targets)
                claims.append({
                    "path": rel,
                    "line": parsed.body_start_line + offset,
                    "text": raw.strip(),
                    "sources": sources,
                })
    return claims


def sample_claims(
    repo_root: Path, *, count: int = 25, paths: list[str] | None = None, seed: int | None = None
) -> tuple[list[dict[str, Any]], int]:
    all_claims = collect_cited_claims(repo_root, paths=paths)
    if paths is not None:
        return all_claims, len(all_claims)
    rng = random.Random(seed)
    chosen = rng.sample(all_claims, min(count, len(all_claims)))
    return sorted(chosen, key=lambda c: (c["path"], c["line"])), len(all_claims)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--count", type=int, default=25)
    ap.add_argument("--path", action="append", dest="paths", help="Sample every cited line on this wiki page")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--repo-root", type=Path, default=Path.cwd())
    args = ap.parse_args(argv)
    if args.count < 1:
        ap.error("--count must be >= 1")
    try:
        sampled, total = sample_claims(args.repo_root, count=args.count, paths=args.paths, seed=args.seed)
    except ValueError as exc:
        print(f"wiki_sample.py: {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps({"population": total, "sampled": len(sampled), "claims": sampled}, indent=2))
        return 0
    print(f"Sampled {len(sampled)} of {total} cited claim lines:\n")
    for idx, c in enumerate(sampled, 1):
        print(f"{idx:2d}. {c['path']}:{c['line']}")
        print(f"    Claim: {c['text']}")
        for spath, raws in c["sources"].items():
            raw_note = f" -> {', '.join(raws)}" if raws else ""
            print(f"    Source: {spath}{raw_note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
