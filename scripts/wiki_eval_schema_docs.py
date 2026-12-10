#!/usr/bin/env python3
"""Regression checks for personal entity-catalog documentation parity."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from check_schema_doc_parity import _live_constants, schema_doc_parity_problems
from eval_lib import Results


REPO_ROOT = Path(__file__).resolve().parents[1]
results = Results()


def copy_fixture(root: Path) -> None:
    (root / "wiki").mkdir(parents=True)
    (root / "scripts").mkdir()
    for relative in ("AGENTS.md", "wiki/SCHEMA.md", "scripts/entity-catalog.json"):
        source = REPO_ROOT / relative
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def run_case(name: str, mutate, expected: str | None) -> None:
    with tempfile.TemporaryDirectory(prefix="wiki-schema-docs-") as directory:
        root = Path(directory)
        copy_fixture(root)
        if mutate is not None:
            mutate(root)
        problems = schema_doc_parity_problems(
            repo_root=root,
            constants=_live_constants(),
        )
        ok = not problems if expected is None else any(expected in item for item in problems)
        results.record(name, ok, "; ".join(problems))


run_case("clean-fixture-passes", None, None)
run_case(
    "missing-entity-folder-value-fires",
    lambda root: (root / "AGENTS.md").write_text(
        (root / "AGENTS.md").read_text(encoding="utf-8").replace(
            ", properties", "", 1
        ),
        encoding="utf-8",
    ),
    "entity-folders: enum drift",
)
run_case(
    "catalog-purpose-drift-fires",
    lambda root: (root / "wiki/SCHEMA.md").write_text(
        (root / "wiki/SCHEMA.md").read_text(encoding="utf-8").replace(
            "A synthesized answer, comparison, brief, or other durable output.",
            "Drifted purpose.",
            1,
        ),
        encoding="utf-8",
    ),
    "purpose drift",
)
run_case(
    "unknown-parity-marker-fires",
    lambda root: (root / "wiki/SCHEMA.md").write_text(
        (root / "wiki/SCHEMA.md").read_text(encoding="utf-8")
        + "\n<!-- parity:enum key=confidence -->\n",
        encoding="utf-8",
    ),
    "unknown parity marker key",
)

live_problems = schema_doc_parity_problems()
results.record("live-repo-passes", not live_problems, "; ".join(live_problems))

run_case(
    "known-marker-in-wrong-owner-fails",
    lambda root: (root / "wiki/SCHEMA.md").write_text(
        (root / "wiki/SCHEMA.md").read_text() + "\n<!-- parity:enum key=entity-folders -->\n**Entity types:** sources\n",
    ),
    "registered owner is AGENTS.md",
)

raise SystemExit(results.finish())
