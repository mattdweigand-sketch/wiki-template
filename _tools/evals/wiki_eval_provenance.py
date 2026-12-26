#!/usr/bin/env python3
"""Behavior tests for _tools/wiki_provenance.py."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from eval_lib import git_run, init_git_repo, run_unittest
from _fs import sha256_bytes
import wiki_provenance as wp


def _seed(root: Path) -> str:
    (root / "raw/notes").mkdir(parents=True)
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
    (root / ".gitignore").write_text("raw/*\n!raw/.gitkeep\n", encoding="utf-8")
    (root / "raw/.gitkeep").write_text("", encoding="utf-8")
    sha = init_git_repo(root)
    assert sha is not None
    return sha


class ProvenanceTests(unittest.TestCase):
    def test_clean_live_staged_ci_and_targeted_snapshot_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            self.assertEqual(wp.validate_live_provenance(root), ())
            self.assertEqual(wp.validate_staged_provenance(root), ())
            self.assertEqual(wp.validate_ci_provenance(root, base), ())
            snap = wp.load_live_provenance_snapshot(root, target_slugs={"item-one"})
            self.assertIn("item-one", snap.source_closures)

    def test_unified_tracked_raw_policy(self) -> None:
        self.assertFalse(wp.is_forbidden_tracked_raw("raw/.gitkeep"))
        self.assertFalse(wp.is_forbidden_tracked_raw("raw/notes/.gitkeep"))
        self.assertFalse(wp.is_forbidden_tracked_raw("raw/README.md"))
        self.assertFalse(wp.is_forbidden_tracked_raw("raw/readme.md"))
        self.assertTrue(wp.is_forbidden_tracked_raw("raw/notes/secret.pdf"))

    def test_detects_mutated_raw_bytes_and_unregistered_raw_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed(root)
            (root / "raw/notes/item.md").write_bytes(b"tampered!\n")
            self.assertTrue(any("differs from manifest" in i for i in wp.validate_live_provenance(root)))
            (root / "raw/notes/extra.md").write_bytes(b"untracked\n")
            self.assertTrue(any("absent from" in i for i in wp.validate_live_provenance(root)))

    def test_blocks_tracked_raw_in_staged_ci_and_pre_push_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            git_run(root, "add", "-f", "raw/notes/item.md")
            self.assertTrue(any("must not be tracked" in i for i in wp.validate_staged_provenance(root)))
            git_run(root, "commit", "-q", "-m", "leak raw")
            self.assertTrue(any("commit history" in i for i in wp.validate_ci_provenance(root, base)))
            git_run(root, "rm", "--cached", "raw/notes/item.md")
            git_run(root, "commit", "-q", "-m", "untrack raw")
            head_sha = git_run(root, "rev-parse", "HEAD").stdout.strip()
            pp = wp.validate_pre_push(root, [f"refs/heads/main {head_sha} refs/heads/main {base}"], check_live=False)
            self.assertTrue(any("commit history" in i for i in pp))

    def test_blocks_deleting_accepted_artifact_from_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            (root / wp.MANIFEST_PATH).write_text('{"artifacts":[],"schema_version":1}\n', encoding="utf-8")
            self.assertTrue(any("was deleted" in i for i in wp.validate_live_provenance(root)))
            git_run(root, "add", wp.MANIFEST_PATH)
            git_run(root, "commit", "-q", "-m", "drop artifact")
            self.assertTrue(any("was deleted" in i for i in wp.validate_ci_provenance(root, base)))

    def test_targeted_snapshot_enforces_monotonic_and_containment_and_batch_rejects_newline_slug(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "repo"
            root.mkdir()
            _seed(root)
            rebound = b"rebound raw content\n"
            (root / "raw/notes/item.md").write_bytes(rebound)
            (root / wp.MANIFEST_PATH).write_text(
                json.dumps({
                    "schema_version": 1,
                    "artifacts": [{
                        "captured_at": "2026-05-01",
                        "source_slug": "item-one",
                        "files": [{"path": "raw/notes/item.md", "size": len(rebound), "sha256": sha256_bytes(rebound)}],
                    }],
                }),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                wp.load_live_provenance_snapshot(root, target_slugs={"item-one"})

            outside = base / "outside"
            outside.mkdir()
            (outside / "item.md").write_bytes(b"secret\n")
            (root / "raw/notes/item.md").unlink()
            (root / "raw/notes").rmdir()
            (root / "raw/notes").symlink_to(outside)
            with self.assertRaises(ValueError):
                wp.load_live_provenance_snapshot(root, target_slugs={"item-one"})

            (root / wp.MANIFEST_PATH).write_text(
                json.dumps({
                    "schema_version": 1,
                    "artifacts": [
                        {"captured_at": "2026-05-01", "source_slug": "bad\nslug", "files": [{"path": "raw/notes/item.md", "size": 1, "sha256": "a" * 64}]},
                        {"captured_at": "2026-05-01", "source_slug": "item-one", "files": [{"path": "raw/notes/item.md", "size": len(b"original raw evidence\n"), "sha256": sha256_bytes(b"original raw evidence\n")}]},
                    ],
                }),
                encoding="utf-8",
            )
            git_run(root, "add", wp.MANIFEST_PATH)
            staged = wp.validate_staged_provenance(root)
            self.assertTrue(any("must be kebab-case" in i for i in staged))
            self.assertFalse(any("wiki/sources/item-one.md: missing" in i for i in staged))

    def test_register_source_artifact_and_full_hash_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed(root)
            extra = b"second raw artifact payload\n"
            second = root / "raw/notes/second.md"
            second.write_bytes(extra)
            (root / "wiki/sources/item-two.md").write_text(
                "---\ntitle: Item Two\ntype: source\nsource_type: notes\ncreated: 2026-05-02\nupdated: 2026-05-02\n"
                "sources: [raw/notes/second.md]\ntags: [t]\nconfidence: high\n---\nBody.\n",
                encoding="utf-8",
            )
            entry = wp.register_source_artifact(root, "wiki/sources/item-two.md")
            self.assertEqual(entry["source_slug"], "item-two")
            self.assertEqual(entry["captured_at"], "2026-05-02")
            # Manifest is written as canonical multi-line sorted JSON
            manifest_text = (root / wp.MANIFEST_PATH).read_text(encoding="utf-8")
            self.assertGreater(len(manifest_text.splitlines()), 10)
            self.assertEqual(manifest_text, json.dumps(json.loads(manifest_text), indent=2, sort_keys=True) + "\n")
            self.assertEqual(wp.validate_live_provenance(root), ())
            # Same-size 1-byte mutation with preserved mtime is caught (no stale mtime+size cache blind spot)
            st = second.stat()
            second.write_bytes(b"Second raw artifact payload\n")
            os.utime(second, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertTrue(any("differs from manifest" in i for i in wp.validate_live_provenance(root)))

            # Duplicate raw file across slugs is rejected
            (root / "wiki/sources/item-dup.md").write_text(
                "---\ntitle: Dup\ntype: source\nsource_type: notes\ncreated: 2026-05-03\nupdated: 2026-05-03\n"
                "sources: [raw/notes/item.md]\ntags: [t]\nconfidence: high\n---\nBody.\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                wp.register_source_artifact(root, "wiki/sources/item-dup.md")

            # Non-artifact .gitkeep is rejected
            (root / "raw/notes/.gitkeep").write_bytes(b"")
            (root / "wiki/sources/item-keep.md").write_text(
                "---\ntitle: Keep\ntype: source\nsource_type: notes\ncreated: 2026-05-03\nupdated: 2026-05-03\n"
                "sources: [raw/notes/.gitkeep]\ntags: [t]\nconfidence: high\n---\nBody.\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                wp.register_source_artifact(root, "wiki/sources/item-keep.md")

            # HEAD monotonicity holds even if working-tree manifest dropped the slug
            (root / wp.MANIFEST_PATH).write_text('{"artifacts":[],"schema_version":1}\n', encoding="utf-8")
            (root / "raw/notes/item.md").write_bytes(b"changed accepted raw bytes\n")
            with self.assertRaises(ValueError):
                wp.register_source_artifact(root, "wiki/sources/item-one.md")

    def test_pre_push_blocks_manifest_deletion_remote_raw_leak_and_corrupt_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            base = _seed(root)
            (root / wp.MANIFEST_PATH).write_text('{"artifacts":[],"schema_version":1}\n', encoding="utf-8")
            git_run(root, "add", wp.MANIFEST_PATH)
            git_run(root, "commit", "-q", "-m", "drop manifest entry")
            head_sha = git_run(root, "rev-parse", "HEAD").stdout.strip()
            pp_del = wp.validate_pre_push(root, [f"refs/heads/main {head_sha} refs/heads/main {base}"], check_live=False)
            self.assertTrue(any("was deleted" in i for i in pp_del))

            git_run(root, "reset", "--hard", base)
            git_run(root, "add", "-f", "raw/notes/item.md")
            git_run(root, "commit", "-q", "-m", "leak on branch")
            leak_sha = git_run(root, "rev-parse", "HEAD").stdout.strip()
            git_run(root, "update-ref", "refs/remotes/origin/leaked", leak_sha)
            pp_new = wp.validate_pre_push(
                root, [f"refs/heads/new-branch {leak_sha} refs/heads/new-branch {'0' * 40}"], check_live=False
            )
            self.assertTrue(any("commit history" in i for i in pp_new))

            git_run(root, "reset", "--hard", base)
            git_run(root, "update-ref", "-d", "refs/remotes/origin/leaked")
            (root / wp.MANIFEST_PATH).write_text("{corrupt\n", encoding="utf-8")
            git_run(root, "add", wp.MANIFEST_PATH)
            git_run(root, "commit", "-q", "-m", "corrupt manifest")
            bad_sha = git_run(root, "rev-parse", "HEAD").stdout.strip()
            pp_no_rem = wp.validate_pre_push(
                root, [f"refs/heads/fresh {bad_sha} refs/heads/fresh {'0' * 40}"], check_live=False
            )
            self.assertTrue(any("invalid JSON" in i for i in pp_no_rem))


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
