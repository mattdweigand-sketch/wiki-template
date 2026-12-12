#!/usr/bin/env python3
"""Fast fixture builder for wiki lint evals (non-git by default; opt-in git/provenance)."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from eval_lib import REPO_ROOT, git_run, init_git_repo
from _durable_files import sha256_bytes
from _wiki_parse import META_PAGES, get_entity_pages
import lint as lint_mod
from wiki_lint_core import WIKI_ROOT, load_adjudications
from wiki_lint_signals import run_tier2_lint

FIXTURE_ROOT = REPO_ROOT / "_tools" / "evals" / "fixtures" / "wiki-lint"
_TEMPLATES: dict[bool, Path] = {}


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _template(with_git: bool) -> Path:
    if with_git in _TEMPLATES:
        return _TEMPLATES[with_git]
    tmp = Path(tempfile.mkdtemp(prefix=f"wiki-lint-tpl-{'git' if with_git else 'nogit'}-"))
    atexit.register(lambda d=tmp: shutil.rmtree(d, ignore_errors=True))
    shutil.copytree(FIXTURE_ROOT, tmp, dirs_exist_ok=True)
    for fname in ("capture-policy.json", "entity-catalog.json", "schema-vocabularies.json"):
        shutil.copy2(REPO_ROOT / "_meta" / fname, tmp / "_meta" / fname)
    for d in ("raw", "raw/notes", "deliverables", "tmp"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    write_text(tmp / "raw/.gitkeep", "")
    write_text(tmp / "deliverables/.gitkeep", "")
    write_text(tmp / "wiki/glossary.md", "# Glossary\n\n### Canonical Term\nStable definition.\n")
    write_text(tmp / "wiki/log.md", "# Wiki Log\n\n## [2026-06-01] ingest | Initial fixture\nPages created: concepts/alpha.md\n")
    write_text(tmp / "wiki/sourcing-queue.md", "# Sourcing Queue\n\n<!-- lint:entity-count folder=concepts count=5 -->\n")
    if with_git:
        init_git_repo(tmp, "seed fixture")
    _TEMPLATES[with_git] = tmp
    return tmp


def make_fixture(*, with_git: bool = False) -> tuple[tempfile.TemporaryDirectory[str], Path]:
    td = tempfile.TemporaryDirectory(prefix="wiki-lint-case-")
    root = Path(td.name) / "repo"
    shutil.copytree(_template(with_git), root)
    return td, root


def sync_raw_manifest(root: Path, slug: str, raw_rel: str, *, captured_at: str = "2026-06-01", commit: bool = False) -> None:
    raw_bytes = (root / raw_rel).read_bytes()
    manifest = {
        "artifacts": [{"captured_at": captured_at, "files": [{"path": raw_rel, "sha256": sha256_bytes(raw_bytes), "size": len(raw_bytes)}], "source_slug": slug}],
        "schema_version": 1,
    }
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    write_text(root / "wiki/_state/raw-artifacts.json", payload)
    if commit:
        git_run(root, "add", "wiki/_state/raw-artifacts.json", f"wiki/sources/{slug}.md", "_meta/raw-buckets.json")
        git_run(root, "commit", "-q", "-m", f"register {slug}")


def run_lint_case(
    mutate: Callable[[Path], None] | None = None,
    *,
    tier2: bool = False,
    with_git: bool = False,
    provenance_view: str = "none",
) -> tuple[list[tuple[str, str, str]], dict[str, object]]:
    """Run Tier-1 (and optionally Tier-2) lint in-process on an isolated fixture copy."""
    td, root = make_fixture(with_git=with_git)
    old_cwd = Path.cwd()
    try:
        if mutate is not None:
            mutate(root)
        os.chdir(root)
        entity_pages = [p for p in get_entity_pages(WIKI_ROOT) if not p.is_symlink() and p.is_file()]
        valid_slugs = {p.stem for p in entity_pages} | META_PAGES | lint_mod._factory_rule_slugs()
        meta_texts: dict[str, str] = {}
        parsed_pages: dict = {}
        raw_adj: dict[str, object] = {}
        idx_t, idx_d, idx_f = lint_mod.parse_index_targets(meta_texts)
        t1, parsed_pages, meta_texts = lint_mod.run_tier1_lint(
            entity_pages, valid_slugs, idx_t, idx_d, idx_f,
            provenance_view=provenance_view, parsed_pages=parsed_pages,
            meta_texts=meta_texts, adjudications_out=raw_adj,
        )
        t2: dict[str, object] = {}
        if tier2:
            t2 = run_tier2_lint(
                entity_pages, load_adjudications(parsed_pages, raw_adjudications=raw_adj),
                parsed_pages=parsed_pages, meta_texts=meta_texts,
            )
        return t1, t2
    finally:
        os.chdir(old_cwd)
        td.cleanup()
