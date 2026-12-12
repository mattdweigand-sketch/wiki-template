#!/usr/bin/env python3
"""Consolidated eval suite for _tools/wiki_provenance.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_lib import SCRIPTS_DIR, git_run, init_git_repo, run_unittest
from _durable_files import sha256_bytes
import wiki_provenance as prov


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _manifest_json(entries: list[dict[str, object]]) -> str:
    return json.dumps({"schema_version": 1, "artifacts": entries}, sort_keys=True, separators=(",", ":")) + "\n"


def _seed_provenance_repo(root: Path) -> str:
    raw = b"raw provenance payload\n"
    _write(root / "raw/.gitkeep", "")
    _write(root / "raw/notes/item.md", raw.decode("utf-8"))
    _write(root / ".gitignore", "raw/*\n!raw/.gitkeep\n")
    _write(root / "_meta/raw-buckets.json", '{"description":"b","buckets":{"notes":"n"}}\n')
    _write(root / "wiki/_state/raw-artifacts.json", _manifest_json([
        {"captured_at": "2026-06-01", "source_slug": "item", "files": [{"path": "raw/notes/item.md", "sha256": sha256_bytes(raw), "size": len(raw)}]},
    ]))
    _write(root / "wiki/sources/item.md", "---\ntitle: Item\ntype: source\nsource_type: notes\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [raw/notes/item.md (original export)]\ntags: [t]\nconfidence: high\n---\nSummary.\n")
    sha = init_git_repo(root, "seed provenance")
    assert sha is not None
    return sha


class ProvenanceEvalTests(unittest.TestCase):
    _tpl_td: tempfile.TemporaryDirectory[str]
    _tpl_root: Path
    _base_sha: str

    @classmethod
    def setUpClass(cls) -> None:
        cls._tpl_td = tempfile.TemporaryDirectory(prefix="wiki-prov-tpl-")
        cls._tpl_root = Path(cls._tpl_td.name) / "repo"
        cls._base_sha = _seed_provenance_repo(cls._tpl_root)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tpl_td.cleanup()

    def _clone(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        td = tempfile.TemporaryDirectory(prefix="wiki-prov-case-")
        root = Path(td.name) / "repo"
        shutil.copytree(self._tpl_root, root)
        return td, root

    def test_live_valid_annotated_path_mutation_and_symlink_root(self) -> None:
        td, root = self._clone()
        try:
            # Annotated raw path ("raw/notes/item.md (original export)") resolves cleanly!
            self.assertEqual(prov.validate_live_provenance(root, verify_bytes=True), ())
            closure = prov.resolve_live_source_closure(root, "item")
            self.assertEqual(closure.files[0].path, "raw/notes/item.md")

            # Mutating raw bytes triggers digest mismatch.
            (root / "raw/notes/item.md").write_bytes(b"tampered bytes\n")
            errs = prov.validate_live_provenance(root, verify_bytes=True)
            self.assertTrue(any("sha256" in e or "size" in e for e in errs))

            # Symlinked raw/ root is rejected.
            real_raw = Path(td.name) / "external-raw"
            shutil.move(str(root / "raw"), str(real_raw))
            os.symlink(real_raw, root / "raw")
            sym_errs = prov.validate_live_provenance(root, verify_bytes=True)
            self.assertTrue(any("symlink" in e for e in sym_errs))
        finally:
            td.cleanup()

    def test_staged_isolation_and_tracked_raw_rejection(self) -> None:
        td, root = self._clone()
        try:
            # Working tree garbage in manifest must NOT fail staged check when index is clean.
            (root / "wiki/_state/raw-artifacts.json").write_text("{broken", encoding="utf-8")
            self.assertEqual(prov.validate_staged_provenance(root), ())

            # Staging a tracked raw/ file fails staged check (even with force-add).
            git_run(root, "add", "-f", "raw/notes/item.md")
            errs = prov.validate_staged_provenance(root)
            self.assertTrue(any("raw/notes/item.md" in e for e in errs))
        finally:
            td.cleanup()

    def test_ci_trusted_base_and_history_defects(self) -> None:
        td, root = self._clone()
        try:
            # Clean new commit passes CI provenance.
            _write(root / "wiki/concepts/note.md", "# Note\n")
            git_run(root, "add", "wiki/concepts/note.md")
            git_run(root, "commit", "-q", "-m", "add note")
            self.assertEqual(prov.validate_ci_provenance(root, self._base_sha), ())

            # Transient tracked raw file introduced then removed in history is still caught.
            _write(root / "raw/notes/secret.txt", "leaked")
            git_run(root, "add", "-f", "raw/notes/secret.txt")
            git_run(root, "commit", "-q", "-m", "oops add raw")
            git_run(root, "rm", "-q", "--cached", "raw/notes/secret.txt")
            git_run(root, "commit", "-q", "-m", "remove raw")
            ci_errs = prov.validate_ci_provenance(root, self._base_sha)
            self.assertTrue(any("raw/notes/secret.txt" in e for e in ci_errs))
        finally:
            td.cleanup()

    def test_ci_deletion_and_rebinding_blocked(self) -> None:
        td, root = self._clone()
        try:
            # Removing a committed manifest record is rejected by append-only provenance.
            _write(root / "wiki/_state/raw-artifacts.json", _manifest_json([]))
            git_run(root, "add", "wiki/_state/raw-artifacts.json")
            git_run(root, "commit", "-q", "-m", "drop manifest record")
            errs = prov.validate_ci_provenance(root, self._base_sha)
            self.assertTrue(any("item" in e for e in errs))
        finally:
            td.cleanup()

    def test_unborn_head_and_restored_provenance_and_cli(self) -> None:
        td = tempfile.TemporaryDirectory(prefix="wiki-prov-unborn-")
        try:
            unborn = Path(td.name) / "unborn"
            unborn.mkdir()
            init_git_repo(unborn, None)
            _write(unborn / "_meta/raw-buckets.json", '{"description":"b","buckets":{"notes":"n"}}\n')
            _write(unborn / "wiki/_state/raw-artifacts.json", _manifest_json([]))
            git_run(unborn, "add", "_meta/raw-buckets.json", "wiki/_state/raw-artifacts.json")
            self.assertEqual(prov.validate_staged_provenance(unborn), ())

            # Restored view validates manifest + source pages without git.
            res_root = Path(td.name) / "restored"
            shutil.copytree(self._tpl_root, res_root, ignore=shutil.ignore_patterns(".git"))
            self.assertEqual(prov.validate_restored_provenance(res_root), ())

            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "wiki_provenance.py"), "live", "--repo-root", str(self._tpl_root)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
        finally:
            td.cleanup()


if __name__ == "__main__":
    raise SystemExit(run_unittest())
