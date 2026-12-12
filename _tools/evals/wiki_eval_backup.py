#!/usr/bin/env python3
"""Behavior tests for _tools/backup.py (export, verify, restore, status, rclone flags)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from eval_lib import REPO_ROOT, init_git_repo, run_unittest
from _fs import sha256_bytes
import backup
import render_wiki_wrappers


def _seed_exportable_repo(root: Path) -> None:
    (root / ".gitignore").write_text("raw/*/*\n!raw/*/.gitkeep\n!raw/.gitkeep\ntmp/\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (root / "README.md").write_text("# Readme\n", encoding="utf-8")
    (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text("name: ci\n", encoding="utf-8")
    (root / "deliverables").mkdir()
    (root / "deliverables/.gitkeep").write_text("", encoding="utf-8")
    (root / "_tools").mkdir()
    (root / "_tools/.gitkeep").write_text("", encoding="utf-8")
    (root / "workflows/ingest").mkdir(parents=True)
    (root / "workflows/ingest/CONTEXT.md").write_text("# Ingest\n", encoding="utf-8")
    (root / "_meta").mkdir(parents=True)
    for reg in ("entity-catalog.json", "schema-vocabularies.json"):
        shutil.copy2(REPO_ROOT / "_meta" / reg, root / "_meta" / reg)
    (root / "_meta/raw-buckets.json").write_text(
        json.dumps({"description": "b", "buckets": {"notes": "n"}}), encoding="utf-8"
    )
    (root / "_meta/wiki-wrapper-contract.json").write_text(
        json.dumps({
            "schema_version": 3,
            "description": "wrappers",
            "shortcuts": {
                "wiki-ingest": {
                    "name": "wiki-ingest",
                    "workflow_refs": ["workflows/ingest/CONTEXT.md"],
                    "script_hint": None,
                    "codex_description": "Ingest",
                    "authorization": "none",
                }
            },
        }),
        encoding="utf-8",
    )
    render_wiki_wrappers.sync_wrappers(root, check=False)
    (root / "raw/notes").mkdir(parents=True)
    (root / "raw/notes/.gitkeep").write_text("", encoding="utf-8")
    raw_bytes = b"private raw note\n"
    (root / "raw/notes/note.md").write_bytes(raw_bytes)
    (root / "wiki/_archive").mkdir(parents=True)
    (root / "wiki/_archive/.gitkeep").write_text("", encoding="utf-8")
    (root / "wiki/_state").mkdir(parents=True)
    (root / "wiki/_state/raw-artifacts.json").write_text(
        json.dumps({
            "schema_version": 1,
            "artifacts": [{
                "captured_at": "2026-05-01",
                "source_slug": "note-src",
                "files": [{"path": "raw/notes/note.md", "size": len(raw_bytes), "sha256": sha256_bytes(raw_bytes)}],
            }],
        }, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    (root / "wiki/_state/lint-adjudications.json").write_text('{"accepted_orphans": []}\n', encoding="utf-8")
    (root / "wiki/domain.md").write_text("---\nstatus: configured\n---\n# Domain\n", encoding="utf-8")
    (root / "wiki/sources").mkdir(parents=True)
    (root / "wiki/sources/note-src.md").write_text(
        "---\ntitle: Note\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [raw/notes/note.md]\ntags: [t]\nconfidence: high\n---\nSummary.\n",
        encoding="utf-8",
    )
    (root / "wiki/index.md").write_text(
        "# Index\n\n| File | Summary |\n|---|---|\n| [note-src.md](sources/note-src.md) | Note |\n",
        encoding="utf-8",
    )
    init_git_repo(root)


class BackupTests(unittest.TestCase):
    def test_export_verify_restore_roundtrip_and_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            src = base / "repo"
            src.mkdir()
            _seed_exportable_repo(src)

            zip_file, nbytes, sha, _md5 = backup.build_export(src)
            self.assertTrue(zip_file.is_file())
            manifest, errs = backup.verify_archive(zip_file)
            self.assertEqual(errs, [])
            self.assertGreater(len(manifest["members"]), 5)

            dest = base / "restored"
            backup.restore_archive(zip_file, dest)
            self.assertEqual((dest / "raw/notes/note.md").read_bytes(), b"private raw note\n")
            with self.assertRaises(backup.BackupError):
                backup.restore_archive(zip_file, dest)

            rpath = base / "receipt.json"
            backup.write_receipt(rpath, nbytes, sha, "gdrive:wiki-exports/wiki-export.zip")
            kind, _ = backup.receipt_status(rpath)
            self.assertEqual(kind, "fresh")

    def test_empty_dirs_preserved_v3_root_compat_and_symlink_dir_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            src = base / "repo"
            src.mkdir()
            _seed_exportable_repo(src)
            (src / "_meta/raw-buckets.json").write_text(
                json.dumps({"description": "b", "buckets": {"notes": "n", "empty-bucket": "e"}}), encoding="utf-8"
            )
            (src / "raw/empty-bucket").mkdir()
            zip_file, _, _, _ = backup.build_export(src)
            v3_zip = base / "v3.zip"
            with zipfile.ZipFile(zip_file, "r") as zin, zipfile.ZipFile(v3_zip, "w") as zout:
                for info in zin.infolist():
                    data = zin.read(info.filename)
                    if info.filename == backup.BACKUP_MANIFEST_NAME:
                        mf = json.loads(data.decode("utf-8"))
                        mf["directories"] = [{"path": ".", "mode": 0o755}, *mf["directories"]]
                        data = (json.dumps(mf, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
                    zout.writestr(info, data)
            dest = base / "restored"
            backup.restore_archive(v3_zip, dest)
            self.assertTrue((dest / "raw/empty-bucket").is_dir())

            outside = base / "outside"
            outside.mkdir()
            (src / "deliverables/linked-dir").symlink_to(outside)
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)
            (src / "deliverables/linked-dir").unlink()

            os.mkfifo(src / "deliverables/test.fifo")
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)

    def test_rejects_corrupted_member_incomplete_archive_bad_mode_zip_slip_and_bad_rclone_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            bad_zip = base / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
                zf.writestr(backup.BACKUP_MANIFEST_NAME, json.dumps({"members": []}))
            _, errs = backup.verify_archive(bad_zip)
            self.assertTrue(any("unsafe archive member path" in e for e in errs))
            self.assertTrue(any("archive missing AGENTS.md" in e for e in errs))

            tampered = base / "tampered.zip"
            with zipfile.ZipFile(tampered, "w") as zf:
                zf.writestr("a.txt", "actual")
                zf.writestr(
                    backup.BACKUP_MANIFEST_NAME,
                    json.dumps({"members": [{"path": "a.txt", "size": 6, "sha256": "0" * 64, "mode": 0o4755}]}),
                )
            _, errs2 = backup.verify_archive(tampered)
            self.assertTrue(any("mismatch" in e for e in errs2))
            self.assertTrue(any("invalid mode" in e for e in errs2))

            self.assertEqual(backup.main(["export", "--dry-run", "--init-rclone-drive", "gdrive"]), 1)
            self.assertEqual(
                backup.main(["export", "--dry-run", "--upload-target", "other:x.zip", "--init-rclone-drive", "gdrive"]),
                1,
            )
            bad_receipt = base / "bad-receipt.json"
            bad_receipt.write_text("[]\n", encoding="utf-8")
            kind, _ = backup.receipt_status(bad_receipt)
            self.assertEqual(kind, "invalid")


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
