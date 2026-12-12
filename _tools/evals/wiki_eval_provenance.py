#!/usr/bin/env python3
"""Behavior tests for _tools/wiki_provenance.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from eval_lib import git_run, init_git_repo, run_unittest
from _fs import sha256_bytes
import wiki_provenance as wp


def _seed(root: Path) -> str:
    (root / "raw/notes").mkdir(parents=True)
    (root / "raw/notes/.gitkeep").write_text("", encoding="utf-8")
    raw_bytes = b"original raw evidence\n"
    (root / "raw/notes/item.md").write_bytes(raw_bytes)
    (root / "_meta").mkdir(parents=True)
    (root / "_meta/raw-buckets.json").write_text(
        json.dumps({"description": "b", "buckets": {"notes": "n"}}), encoding="utf-8"
    )
    (root / "wiki/_state").mkdir(parents=True)
    (root / "wiki/_state/raw-artifacts.json").write_text(
        json.dumps({
            "schema_version": 1,
            "artifacts": [{
                "captured_at": "2026-05-01",
                "source_slug": "item-one",
                "files": [{"path": "raw/notes/item.md", "size": len(raw_bytes), "sha256": sha256_bytes(raw_bytes)}],
            }],
        }, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    (root / "wiki/sources").mkdir(parents=True)
    (root / "wiki/sources/item-one.md").write_text(
        "---\ntitle: Item\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [raw/notes/item.md]\ntags: [t]\nconfidence: high\n---\nBody.\n",
        encoding="utf-8",
    )
    (root / ".gitignore").write_text("raw/*/*\n!raw/*/.gitkeep\n!raw/.gitkeep\n", encoding="utf-8")
    (root / "raw/.gitkeep").write_text("", encoding="utf-8")
    sha = init_git_repo(root)
    assert sha is not None
    return sha


class ProvenanceTests(unittest.TestCase):
    def test_clean_live_staged_and_ci_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            self.assertEqual(wp.validate_live_provenance(root), ())
            self.assertEqual(wp.validate_staged_provenance(root), ())
            self.assertEqual(wp.validate_ci_provenance(root, base), ())

    def test_detects_mutated_raw_bytes_and_unregistered_raw_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed(root)
            (root / "raw/notes/item.md").write_bytes(b"tampered!\n")
            issues = wp.validate_live_provenance(root)
            self.assertTrue(any("differs from manifest" in i for i in issues))

            (root / "raw/notes/extra.md").write_bytes(b"untracked\n")
            issues2 = wp.validate_live_provenance(root)
            self.assertTrue(any("absent from" in i for i in issues2))

    def test_blocks_tracked_raw_in_staged_ci_and_pre_push_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            git_run(root, "add", "-f", "raw/notes/item.md")
            staged = wp.validate_staged_provenance(root)
            self.assertTrue(any("must not be tracked" in i for i in staged))
            git_run(root, "commit", "-q", "-m", "leak raw")
            ci = wp.validate_ci_provenance(root, base)
            self.assertTrue(any("commit history" in i for i in ci))
            git_run(root, "rm", "--cached", "raw/notes/item.md")
            git_run(root, "commit", "-q", "-m", "untrack raw")
            head_sha = git_run(root, "rev-parse", "HEAD").stdout.strip()
            pp = wp.validate_pre_push(root, [f"refs/heads/main {head_sha} refs/heads/main {base}"])
            self.assertTrue(any("commit history" in i for i in pp))

    def test_blocks_deleting_accepted_artifact_from_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            (root / wp.MANIFEST_PATH).write_text('{"artifacts":[],"schema_version":1}\n', encoding="utf-8")
            issues = wp.validate_live_provenance(root)
            self.assertTrue(any("was deleted" in i for i in issues))
            git_run(root, "add", wp.MANIFEST_PATH)
            git_run(root, "commit", "-q", "-m", "drop artifact")
            ci = wp.validate_ci_provenance(root, base)
            self.assertTrue(any("was deleted" in i for i in ci))


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
