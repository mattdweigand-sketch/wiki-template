#!/usr/bin/env python3
"""Verify every operational Markdown document is routed from a declared root."""

from __future__ import annotations

import json
import re
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from _durable_files import DuplicateJsonKeyError, is_strict_int, load_strict_json
from _repo_paths import registry_relpath
from _wiki_parse import FrontmatterError, markdown_structure_view

MANIFEST_FIELDS = {
    "schema_version",
    "description",
    "roots",
    "operational_directories",
    "excluded_directories",
    "standalone_documents",
}
# Support one level of balanced parentheses in link targets (e.g. doc(1).md).
MARKDOWN_LINK_RE = re.compile(r"(?<!\!)\[(?:\\.|[^\[\]])*\]\(((?:[^()\s]|\([^()\s]*\))+)(?:\s[^)]*)?\)")
URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


class ReachabilityError(ValueError):
    """The reachability manifest is missing, unreadable, or invalid."""


@dataclass(frozen=True)
class ReachabilityManifest:
    roots: tuple[str, ...]
    operational_directories: tuple[str, ...]
    excluded_directories: tuple[str, ...]
    standalone_documents: tuple[str, ...]


def _path_list(value: object, label: str, *, markdown: bool) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ReachabilityError(f"{label} must be a list of nonempty strings")
    paths = tuple(value)
    if len(set(paths)) != len(paths):
        raise ReachabilityError(f"{label} must not contain duplicates")
    for p in paths:
        parsed = PurePosixPath(p)
        if parsed.is_absolute() or ".." in parsed.parts or parsed.as_posix() != p:
            raise ReachabilityError(f"{label} contains noncanonical path {p!r}")
        if markdown and parsed.suffix.lower() != ".md":
            raise ReachabilityError(f"{label} path must end in .md: {p!r}")
    return paths


def load_reachability_manifest(repo_root: Path, path: Path | None = None) -> ReachabilityManifest:
    manifest_path = repo_root / registry_relpath("document-reachability.json") if path is None else path
    try:
        raw = load_strict_json(manifest_path)
    except DuplicateJsonKeyError as exc:
        raise ReachabilityError(f"duplicate JSON key {exc.key!r}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReachabilityError(f"cannot read document reachability manifest: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != MANIFEST_FIELDS:
        raise ReachabilityError("reachability manifest fields differ from the contract")
    if not is_strict_int(raw.get("schema_version")) or raw.get("schema_version") != 1:
        raise ReachabilityError("reachability schema_version must be integer 1")
    desc = raw.get("description")
    if not isinstance(desc, str) or not desc.strip():
        raise ReachabilityError("reachability description must be a nonempty string")
    roots = _path_list(raw.get("roots"), "roots", markdown=True)
    operational = _path_list(raw.get("operational_directories"), "operational_directories", markdown=False)
    if not roots or not operational:
        raise ReachabilityError("roots and operational_directories must not be empty")
    return ReachabilityManifest(
        roots=roots,
        operational_directories=operational,
        excluded_directories=_path_list(raw.get("excluded_directories"), "excluded_directories", markdown=False),
        standalone_documents=_path_list(raw.get("standalone_documents"), "standalone_documents", markdown=True),
    )


def _under(relative: str, directories: tuple[str, ...]) -> bool:
    path = PurePosixPath(relative)
    return any(path == PurePosixPath(d) or PurePosixPath(d) in path.parents for d in directories)


def _linked_markdown_paths(root: Path, source: Path) -> tuple[list[str], list[str]]:
    linked: list[str] = []
    problems: list[str] = []
    src_rel = source.relative_to(root).as_posix()
    try:
        text = source.read_text(encoding="utf-8")
        visible = markdown_structure_view(text)
    except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
        return [], [f"cannot read routed document {src_rel}: {exc}"]
    for match in MARKDOWN_LINK_RE.finditer(visible):
        target = text[match.start(1) : match.end(1)].strip().strip("<>")
        if not target or target.startswith("#") or URI_SCHEME_RE.match(target):
            continue
        without_anchor = target.split("#", 1)[0].split("?", 1)[0]
        if not without_anchor:
            continue
        candidate = (source.parent / without_anchor).resolve()
        try:
            relative = candidate.relative_to(root).as_posix()
        except ValueError:
            problems.append(f"local Markdown target escapes repository: {src_rel} -> {target}")
            continue
        if candidate.suffix.lower() != ".md":
            continue
        if not candidate.is_file():
            problems.append(f"missing local Markdown target: {src_rel} -> {target}")
            continue
        linked.append(relative)
    return linked, problems


def document_reachability_problems(repo_root: Path) -> list[str]:
    root = repo_root.resolve()
    try:
        manifest = load_reachability_manifest(root)
    except ReachabilityError as exc:
        return [str(exc)]
    problems: list[str] = []
    for rel in manifest.roots + manifest.standalone_documents:
        if not (root / rel).is_file():
            problems.append(f"declared document is missing: {rel}")
    for directory in manifest.operational_directories:
        if not (root / directory).is_dir():
            problems.append(f"operational directory is missing: {directory}")
    if problems:
        return sorted(problems)

    reachable: set[str] = set()
    queue = deque(manifest.roots)
    while queue:
        rel = queue.popleft()
        if rel in reachable or _under(rel, manifest.excluded_directories):
            continue
        reachable.add(rel)
        linked, link_problems = _linked_markdown_paths(root, root / rel)
        problems.extend(link_problems)
        queue.extend(p for p in linked if p not in reachable)

    for standalone in manifest.standalone_documents:
        _, link_problems = _linked_markdown_paths(root, root / standalone)
        problems.extend(link_problems)

    operational = {
        p.relative_to(root).as_posix()
        for d in manifest.operational_directories
        for p in (root / d).rglob("*.md")
        if not _under(p.relative_to(root).as_posix(), manifest.excluded_directories)
    }
    for rel in sorted(operational - reachable - set(manifest.standalone_documents)):
        problems.append(f"unreachable operational document: {rel}")
    return sorted(set(problems))


def main() -> int:
    problems = document_reachability_problems(Path.cwd().resolve())
    if problems:
        print("Document reachability failed:")
        for p in problems:
            print(f"- {p}")
        return 1
    print("Operational Markdown documents are reachable from declared entry points.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
