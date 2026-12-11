#!/usr/bin/env python3
"""Shared fixture runner for the focused lint regression suites.

Guards lint's checks against going vacuous: the page registries in
wiki_lint_page_checks, the runner in wiki_lint_tier1, and TIER2_SIGNALS
in wiki_lint_signals own the checks. Each check gets a seeded violation
that must fire. Adjudication and suppression get positive and negative cases. A check that cannot fail is indistinguishable from no check;
these suites exist so a future lint edit cannot silently disarm one.

Runs against the fixture mini-wiki in _tools/evals/fixtures/wiki-lint/, copied to
a system temp directory per case. Writes nothing inside the repo.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "_tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "_tools"))

import lint as lint_module  # noqa: E402
from _wiki_parse import META_PAGES, frontmatter_block, get_entity_pages  # noqa: E402
from wiki_lint_contract import FOLDER_TYPE  # noqa: E402
from wiki_lint_frontmatter import source_items, source_repo_references  # noqa: E402
from wiki_provenance import build_backfill_manifest  # noqa: E402

LINT = REPO_ROOT / "_tools" / "lint.py"
FIXTURE = REPO_ROOT / "_tools" / "evals" / "fixtures" / "wiki-lint"

results: list[tuple[str, bool]] = []
_TEMPLATE_DIR: tempfile.TemporaryDirectory[str] | None = None


def _template_root() -> Path:
    global _TEMPLATE_DIR
    if _TEMPLATE_DIR is None:
        _TEMPLATE_DIR = tempfile.TemporaryDirectory(prefix="wiki-lint-template-")
        atexit.register(_TEMPLATE_DIR.cleanup)
        tmpl = Path(_TEMPLATE_DIR.name)
        shutil.copytree(FIXTURE / "wiki", tmpl / "wiki")
        shutil.copytree(FIXTURE / "_meta", tmpl / "_meta")
        shutil.copy2(REPO_ROOT / "_meta/capture-policy.json", tmpl / "_meta/capture-policy.json")
        for folder in FOLDER_TYPE:
            (tmpl / "wiki" / folder).mkdir(parents=True, exist_ok=True)
        (tmpl / "raw" / "notes").mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=tmpl, check=True)
        subprocess.run(["git", "config", "maintenance.auto", "false"], cwd=tmpl, check=True)
        subprocess.run(["git", "config", "gc.auto", "0"], cwd=tmpl, check=True)
        subprocess.run(["git", "add", "."], cwd=tmpl, check=True)
        subprocess.run(
            [
                "git", "-c", "user.name=Wiki Lint Eval",
                "-c", "user.email=wiki-lint-eval@example.invalid",
                "commit", "-q", "-m", "fixture baseline",
            ],
            cwd=tmpl,
            check=True,
        )
    return Path(_TEMPLATE_DIR.name)


def copy_fixture(root: Path) -> None:
    """Materialize the fixture mini-wiki (wiki/ + _meta/ + .git) under `root`."""
    shutil.copytree(_template_root(), root, dirs_exist_ok=True)


def sync_fixture_provenance(root: Path) -> None:
    """Bind seeded raw files before cases that test a different lint rule."""
    raw_files = sorted(
        path.relative_to(root).as_posix()
        for path in (root / "raw").rglob("*")
        if path.is_file() and path.name != ".gitkeep"
    )
    owned = set()
    for page in sorted((root / "wiki" / "sources").glob("*.md")):
        block = frontmatter_block(page.read_text(encoding="utf-8"))
        for item in source_items(block):
            references, _errors = source_repo_references(item, repo_root=root)
            for kind, reference in references:
                if kind != "raw":
                    continue
                candidate = root / reference
                if candidate.is_dir():
                    owned.update(
                        child.relative_to(root).as_posix()
                        for child in candidate.rglob("*") if child.is_file()
                    )
                elif candidate.is_file():
                    owned.add(reference)
    unowned = sorted(set(raw_files) - owned)
    if unowned:
        gamma = root / "wiki" / "sources" / "gamma.md"
        text = gamma.read_text(encoding="utf-8")
        line = next(line for line in text.splitlines() if line.startswith("sources:"))
        current = source_items(line)
        replacement = "sources: [" + ", ".join(
            json.dumps(item) for item in [*current, *unowned]
        ) + "]"
        gamma.write_text(text.replace(line, replacement, 1), encoding="utf-8")
    manifest, issues = build_backfill_manifest(root)
    assert manifest is not None and not issues, "; ".join(issues)
    (root / "wiki" / "_state" / "raw-artifacts.json").write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def run_case(
    name: str,
    mutate: Optional[Callable[[Path], object]],
    args: tuple[str, ...] = ("--tier1",),
    expect_code: int = 0,
    expect: tuple[str, ...] = (),
    absent: tuple[str, ...] = (),
    *,
    sync_provenance: bool = False,
) -> None:
    """Copy the fixture, apply `mutate(root)`, run lint, assert on output."""
    with tempfile.TemporaryDirectory(prefix="wiki-lint-eval-") as td:
        root = Path(td)
        copy_fixture(root)
        if mutate:
            mutate(root)
        if sync_provenance:
            sync_fixture_provenance(root)
        prev_cwd = os.getcwd()
        prev_argv = sys.argv
        buf_out, buf_err = io.StringIO(), io.StringIO()
        try:
            os.chdir(root)
            sys.argv = [str(LINT), *args]
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                try:
                    returncode = lint_module.main()
                except SystemExit as exc:
                    returncode = exc.code if isinstance(exc.code, int) else 1
        finally:
            os.chdir(prev_cwd)
            sys.argv = prev_argv
        output = buf_out.getvalue() + buf_err.getvalue()
        ok = returncode == expect_code
        for marker in expect:
            ok = ok and marker in output
        for marker in absent:
            ok = ok and marker not in output
        results.append((name, ok))
        if not ok:
            print(f"FAIL {name}")
            print(f"  exit {returncode} (expected {expect_code})")
            for marker in expect:
                if marker not in output:
                    print(f"  missing: {marker!r}")
            for marker in absent:
                if marker in output:
                    print(f"  unexpected: {marker!r}")
        else:
            print(f"PASS {name}")


def append(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.write_text(p.read_text() + text)


def add_index_row(root: Path, relative_path: str, summary: str) -> None:
    """Add one fixture page row to the compiled index."""
    append(
        root,
        "wiki/index.md",
        f"| [{Path(relative_path).name}]({relative_path}) | {summary} |\n",
    )


def edit(root: Path, rel: str, old: str, new: str) -> None:
    p = root / rel
    t = p.read_text()
    assert old in t, f"fixture drift: {old!r} not in {rel}"
    p.write_text(t.replace(old, new, 1))


def write_adjudications(root: Path, **kwargs: object) -> None:
    base = {"accepted_orphans": [], "hub_pages": [], "skipped_crossref_pairs": [],
            "reviewed_confidence_low": [], "reviewed_near_duplicates": [],
            "reviewed_status_drift": [], "reviewed_recompile_candidates": [],
            "reviewed_home_record_isolation": [], "reviewed_quotes": [],
            "reviewed_authority_missing": [], "reviewed_glossary_volatile": [],
            "reviewed_unconsumed_sources": []}
    base.update(kwargs)
    (root / "wiki" / "_state" / "lint-adjudications.json").write_text(json.dumps(base))


def write_current_state_owners(root: Path, owners: list[str]) -> None:
    (root / "wiki" / "_state" / "current-state-owners.json").write_text(json.dumps(owners))


def write_home_registry(root: Path, **updates: object) -> None:
    path = root / "wiki" / "_state" / "home-records.json"
    data = json.loads(path.read_text())
    data.update(updates)
    path.write_text(json.dumps(data))


def register_home_records(root: Path, **updates: object) -> None:
    """Update the fixture home-record registry without changing other fields."""
    write_home_registry(root, **updates)


def write_raw_buckets(root: Path, value: object) -> None:
    (root / "_meta" / "raw-buckets.json").write_text(json.dumps(value))


def write_sourcing_queue(root: Path, *markers: str) -> None:
    """Replace the fixture sourcing queue with exact count markers."""
    (root / "wiki/sourcing-queue.md").write_text(
        "# Sourcing Queue\n\n" + "\n".join(markers) + "\n"
    )


def seed_raw_path_with_spaces(root: Path) -> None:
    raw_rel = "raw/notes/Source File (Final).txt"
    raw_path = root / raw_rel
    raw_path.write_text("raw fixture\n", encoding="utf-8")
    edit(
        root,
        "wiki/sources/gamma.md",
        'sources: ["experience: lint eval fixture"]',
        f'sources: ["{raw_rel}"]',
    )
    manifest = {
        "schema_version": 1,
        "artifacts": [{
            "source_slug": "gamma",
            "captured_at": "2026-06-01",
            "files": [{
                "path": raw_rel,
                "size": raw_path.stat().st_size,
                "sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(),
            }],
        }],
    }
    (root / "wiki" / "_state" / "raw-artifacts.json").write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )


def add_source_profile(root: Path, name: str) -> None:
    """Add an indexed source with alpha/beta's three-link co-citation profile."""
    path = root / "wiki" / "sources" / f"{name}.md"
    path.write_text(
        f'---\ntitle: "{name.replace("-", " ").title()}"\ntype: source\n'
        'created: 2026-06-01\nupdated: 2026-06-01\n'
        'sources: ["experience: lint eval fixture"]\ntags: [fixture]\n'
        'confidence: medium\nsource_type: notes\nagent_use_cases:\n'
        '  - lint eval fixture\n---\n\n'
        'Source profile fixture for cross-reference detector precision.\n\n'
        '## Related pages\n\n'
        '- [[delta-one]]\n- [[delta-two]]\n- [[delta-three]]\n'
    )
    append(root, "wiki/index.md",
           f"| [{name}.md](sources/{name}.md) | Source profile fixture |\n")


def add_authority(root: Path, rel: str, *lines: str) -> None:
    p = root / rel
    t = p.read_text()
    marker = "confidence: medium\n"
    assert marker in t, f"fixture drift: no confidence marker in {rel}"
    p.write_text(t.replace(marker, marker + "\n".join(lines) + "\n", 1))


def fail_prerequisite(
    name: str,
    detail: str,
    *,
    sink: Optional[list[tuple[str, bool]]] = None,
    emit: bool = True,
) -> None:
    """Record an unavailable eval prerequisite as a real failed case."""
    target = results if sink is None else sink
    target.append((name, False))
    if emit:
        print(f"FAIL {name} ({detail})")


def finish_lint_eval() -> int:
    """Print this suite result count and return its exit code."""
    print()
    failed = [name for name, ok in results if not ok]
    print(f"Summary: {len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0
