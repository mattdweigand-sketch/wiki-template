#!/usr/bin/env python3
"""Behavior tests for _tools/backup.py (export, verify, restore, upload, receipt status)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import shutil
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from eval_lib import REPO_ROOT, init_git_repo, run_unittest
from _fs import sha256_bytes
import backup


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
    (root / "workflows").mkdir(parents=True)
    (root / "workflows/ingest.md").write_text("# Ingest\n", encoding="utf-8")
    (root / ".agents/skills/wiki-ingest").mkdir(parents=True)
    (root / ".agents/skills/wiki-ingest/SKILL.md").write_text(
        '---\nname: wiki-ingest\ndescription: "Ingest"\n---\nFollow `AGENTS.md` and `workflows/ingest.md`.\n',
        encoding="utf-8",
    )
    (root / "_meta").mkdir(parents=True)
    for reg in ("entity-catalog.json", "schema-vocabularies.json"):
        shutil.copy2(REPO_ROOT / "_meta" / reg, root / "_meta" / reg)
    (root / "_meta/raw-buckets.json").write_text(
        json.dumps({"description": "b", "buckets": {"notes": "n"}}), encoding="utf-8"
    )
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
    (root / "wiki/_maintenance").mkdir(parents=True)
    (root / "wiki/_maintenance/domain.md").write_text("---\nstatus: configured\n---\n# Domain\n", encoding="utf-8")
    (root / "wiki/sources").mkdir(parents=True)
    (root / "wiki/sources/note-src.md").write_text(
        "---\ntitle: Note\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [raw/notes/note.md]\ntags: [t]\nconfidence: high\n---\n\n# Note\n\nSummary.\n",
        encoding="utf-8",
    )
    (root / "wiki/index.md").write_text(
        "# Index\n\n| File | Summary |\n|---|---|\n| [note-src.md](sources/note-src.md) | Note |\n",
        encoding="utf-8",
    )
    init_git_repo(root)


def _replace_reviews(archive: Path, output: Path, payload: bytes) -> None:
    """Reproduce earlier review registries without changing unrelated archive members."""
    rel = "wiki/_state/lint-adjudications.json"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(output, "w") as dest:
        for entry in src.infolist():
            data = src.read(entry)
            if entry.filename == rel:
                data = payload
            elif entry.filename == backup.BACKUP_MANIFEST_NAME:
                manifest = json.loads(data)
                member = next(m for m in manifest["members"] if m["path"] == rel)
                member.update(size=len(payload), sha256=sha256_bytes(payload))
                data = json.dumps(manifest).encode()
            dest.writestr(entry, data)


class BackupTests(unittest.TestCase):
    def test_wiki_export_default_uses_a_private_target_placeholder(self) -> None:
        prefix = "_tools/wiki-run python3 _tools/backup.py export"
        for path in (".agents/skills/wiki-export/SKILL.md", "workflows/maintain.md"):
            with self.subTest(path=path):
                text = (REPO_ROOT / path).read_text(encoding="utf-8")
                commands = [part for part in text.split("`") if part.startswith(prefix)]
                self.assertTrue(commands, "Missing default export command")
                self.assertEqual(
                    shlex.split(commands[0]),
                    [*prefix.split(), "--upload-target", "<remote>:<private-path>/wiki-export.zip"],
                )

    def test_retired_reviews_are_restore_only_and_byte_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "repo"
            root.mkdir()
            _seed_exportable_repo(root)
            archive = backup.build_export(root)[0]
            old = base / "old.zip"
            page = "sources/note-src.md"
            review = {"reason": "reviewed", "date": "2026-05-02"}
            payload = json.dumps({
                "hub_pages": [{**review, "page": page}],
                "reviewed_confidence_low": [{**review, "page": page}],
                "skipped_crossref_pairs": [{**review, "pair": [page, page]}],
                "reviewed_near_duplicates": [{**review, "pair": [page, page]}],
            }).encode()
            _replace_reviews(archive, old, payload)
            self.assertEqual(backup.verify_archive(old)[1], [])
            backup.restore_archive(old, base / "restored")
            rel = "wiki/_state/lint-adjudications.json"
            self.assertEqual((base / "restored" / rel).read_bytes(), payload)
            (root / rel).write_bytes(payload)
            with self.assertRaisesRegex(backup.BackupError, "unknown category"):
                backup.build_export(root)

    def test_verify_rejects_unrestorable_reviews_even_with_matching_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "repo"
            root.mkdir()
            _seed_exportable_repo(root)
            archive = backup.build_export(root)[0]
            bad = base / "bad.zip"
            review = {"reason": "reviewed", "date": "2026-05-02"}
            for data, message in (
                ({"other_key": []}, "unknown category"),
                ({"hub_pages": [review]}, "string page"),
                ({"reviewed_near_duplicates": [{**review, "pair": ["x"]}]}, "2-item string pair"),
                ({"reviewed_confidence_low": [{**review, "page": "absent.md"}]}, "adjudication-stale"),
            ):
                with self.subTest(message=message):
                    _replace_reviews(archive, bad, json.dumps(data).encode())
                    self.assertIn(message, " ".join(backup.verify_archive(bad)[1]))
                    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(backup.main(["verify", str(bad)]), 1)

    def test_check_does_not_replace_local_archive_or_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_exportable_repo(root)
            (root / "tmp").mkdir()
            paths = [root / backup.EXPORT_ZIP_REL, root / backup.DEFAULT_RECEIPT_REL]
            for p in paths:
                p.write_bytes(b"existing")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(backup.main(["check", "--repo-root", str(root)]), 0)
            self.assertCountEqual((root / "tmp").iterdir(), paths)
            for p in paths:
                self.assertEqual(p.read_bytes(), b"existing")

    def test_export_verify_restore_roundtrip_upload_and_receipt_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            src = base / "repo"
            src.mkdir()
            _seed_exportable_repo(src)

            # Root tmp/ scratch is excluded, while nested deliverables/tmp/ is preserved
            (src / "tmp/evidence-check/run-1").mkdir(parents=True)
            (src / "tmp/evidence-check/run-1/sample.json").write_text("{}\n", encoding="utf-8")
            (src / "tmp/backup-receipt.json").write_text("{}\n", encoding="utf-8")
            (src / "deliverables/tmp").mkdir(parents=True)
            (src / "deliverables/tmp/nested.txt").write_text("keep nested tmp\n", encoding="utf-8")

            zip_file, nbytes, sha, md5 = backup.build_export(src)
            self.assertTrue(zip_file.is_file())
            manifest, errs = backup.verify_archive(zip_file)
            self.assertEqual(errs, [])
            self.assertGreater(len(manifest["members"]), 5)
            member_paths = {m["path"] for m in manifest["members"]}
            self.assertFalse(any(p.startswith("tmp/") for p in member_paths))
            self.assertIn("deliverables/tmp/nested.txt", member_paths)

            # Disallowed .env or tampered raw bytes must fail export BEFORE overwriting existing archive
            prior_bytes = zip_file.read_bytes()
            (src / ".env").write_text("SECRET=123\n", encoding="utf-8")
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)
            self.assertEqual(zip_file.read_bytes(), prior_bytes)
            (src / ".env").unlink()

            (src / "raw/notes/note.md").write_bytes(b"tampered raw bytes\n")
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)
            self.assertEqual(zip_file.read_bytes(), prior_bytes)
            (src / "raw/notes/note.md").write_bytes(b"private raw note\n")

            dest = base / "restored"
            backup.restore_archive(zip_file, dest)
            self.assertTrue((dest / "wiki/_maintenance/domain.md").is_file())
            self.assertEqual((dest / "raw/notes/note.md").read_bytes(), b"private raw note\n")
            with self.assertRaises(backup.BackupError):
                backup.restore_archive(zip_file, dest)

            fake_rclone = base / "fake-rclone"
            fake_rclone.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                "  listremotes) echo \"gdrive:\" ;;\n"
                "  copyto) exit 0 ;;\n"
                f'  lsl) echo "{nbytes} 2026-12-12 00:00:00.000000000 wiki-export.zip" ;;\n'
                f'  md5sum) echo "{md5}  wiki-export.zip" ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            fake_rclone.chmod(stat.S_IRWXU)
            target = "gdrive:wiki-exports/wiki-export.zip"
            backup.upload_and_verify(zip_file, target, nbytes, md5, str(fake_rclone), init_drive_remote="gdrive")
            with self.assertRaises(backup.BackupError):
                backup.upload_and_verify(zip_file, target, nbytes + 1, md5, str(fake_rclone))

            bad_rclone = base / "bad-rclone"
            bad_rclone.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                "  copyto) exit 0 ;;\n"
                '  lsl) echo "not-a-number 2026-12-12" ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            bad_rclone.chmod(stat.S_IRWXU)
            with self.assertRaises(backup.BackupError):
                backup.upload_and_verify(zip_file, target, nbytes, md5, str(bad_rclone))

            rpath = base / "receipt.json"
            backup.write_receipt(rpath, nbytes, sha, target)
            self.assertEqual(backup.receipt_status(rpath)[0], "fresh")
            legacy_rpath = base / "legacy-receipt.json"
            legacy_data = json.loads(rpath.read_text("utf-8"))
            legacy_data["destination_id"] = legacy_data.pop("destination")
            legacy_rpath.write_text(json.dumps(legacy_data), encoding="utf-8")
            self.assertEqual(backup.receipt_status(legacy_rpath)[0], "fresh")

    def test_legacy_restores_empty_dirs_registries_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            src = base / "repo"
            src.mkdir()
            _seed_exportable_repo(src)
            (src / "LICENSE").unlink()
            cat = json.loads((src / "_meta/entity-catalog.json").read_text("utf-8"))
            cat["types"].append({"folder": "labs", "type": "lab"})
            (src / "_meta/entity-catalog.json").write_text(json.dumps(cat), encoding="utf-8")
            (src / "wiki/labs").mkdir()
            (src / "wiki/labs/exp-one.md").write_text(
                "---\ntitle: Exp\ntype: lab\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [note-src]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - x\n---\n\n"
                "# Exp\n\nBody.\n\n## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            (src / "wiki/index.md").write_text(
                "# Index\n\n| File | Summary |\n|---|---|\n"
                "| [note-src.md](sources/note-src.md) | Note |\n"
                "| [exp-one.md](labs/exp-one.md) | Exp |\n",
                encoding="utf-8",
            )
            (src / "_meta/raw-buckets.json").write_text(
                json.dumps({"description": "b", "buckets": {"notes": "n", "empty-bucket": "e"}}), encoding="utf-8"
            )
            (src / "raw/empty-bucket").mkdir()
            zip_file, _, _, _ = backup.build_export(src)

            for version in (3, 4):
                legacy_zip = base / f"v{version}.zip"
                with zipfile.ZipFile(zip_file, "r") as zin, zipfile.ZipFile(legacy_zip, "w") as zout:
                    for info in zin.infolist():
                        data = zin.read(info.filename)
                        if info.filename == backup.BACKUP_MANIFEST_NAME:
                            mf = json.loads(data.decode("utf-8"))
                            mf["schema_version"] = version
                            if version == 3:
                                mf["directories"] = [{"path": ".", "mode": 0o755}, *mf["directories"]]
                            for m in mf["members"]:
                                if m["path"] == "wiki/_maintenance/domain.md":
                                    m["path"] = "wiki/domain.md"
                            mf["directories"] = [d for d in mf["directories"] if d["path"] != "wiki/_maintenance"]
                            data = (json.dumps(mf, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
                        out_name = "wiki/domain.md" if info.filename == "wiki/_maintenance/domain.md" else info.filename
                        zout.writestr(out_name, data)
                dest = base / f"restored-{version}"
                backup.restore_archive(legacy_zip, dest)
                self.assertTrue((dest / "raw/empty-bucket").is_dir())
                self.assertTrue((dest / "wiki/labs/exp-one.md").is_file())
                self.assertTrue((dest / "wiki/domain.md").is_file())

            outside = base / "outside"
            outside.mkdir()
            (src / "deliverables/linked-dir").symlink_to(outside)
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)
            (src / "deliverables/linked-dir").unlink()

            os.mkfifo(src / "deliverables/test.fifo")
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)

    def test_rejects_corrupted_member_zip_slip_bad_mode_rclone_flags_and_bad_receipts(self) -> None:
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
                    json.dumps({"schema_version": 99, "members": [{"path": "a.txt", "size": 6, "sha256": "0" * 64, "mode": 0o4755}]}),
                )
            _, errs2 = backup.verify_archive(tampered)
            self.assertTrue(any("mismatch" in e for e in errs2))
            self.assertTrue(any("invalid mode" in e for e in errs2))
            self.assertTrue(any("schema_version" in e for e in errs2))

            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(backup.main(["export", "--dry-run", "--init-rclone-drive", "gdrive"]), 1)
                self.assertEqual(
                    backup.main(["export", "--dry-run", "--upload-target", "other:x.zip", "--init-rclone-drive", "gdrive"]),
                    1,
                )

            rp = base / "bad-receipt.json"
            for bad_payload in (
                "[]\n",
                json.dumps({"schema_version": True, "verified_at": "2026-12-12T00:00:00Z", "content_sha256": "a" * 64, "byte_count": 10, "destination": "sha256:" + "b" * 64}),
                json.dumps({"schema_version": 999, "verified_at": "2026-12-12T00:00:00Z", "content_sha256": "a" * 64, "byte_count": 10, "destination": "sha256:" + "b" * 64}),
                json.dumps({"schema_version": 1, "verified_at": "2026-12-12T00:00:00Z", "content_sha256": "a" * 64, "byte_count": -5, "destination": "sha256:" + "b" * 64}),
                json.dumps({"schema_version": 1, "verified_at": "2026-12-12T00:00:00Z", "content_sha256": "a" * 64, "byte_count": 5}),
            ):
                rp.write_text(bad_payload, encoding="utf-8")
                self.assertEqual(backup.receipt_status(rp)[0], "invalid")

    def test_shared_assets_included_in_backup_restore_and_symlinks_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            src = base / "repo"
            src.mkdir()
            _seed_exportable_repo(src)

            readme_bytes = b"# Shared Assets\n\nSee [Palette](visuals/palette.txt).\n"
            palette_bytes = b"primary=#112233\naccent=#445566\n"
            (src / "_shared/visuals").mkdir(parents=True)
            (src / "_shared/README.md").write_bytes(readme_bytes)
            (src / "_shared/visuals/palette.txt").write_bytes(palette_bytes)

            zip_file, _, _, _ = backup.build_export(src)
            manifest, errs = backup.verify_archive(zip_file)
            self.assertEqual(errs, [])
            member_paths = {m["path"] for m in manifest["members"]}
            self.assertIn("_shared/README.md", member_paths)
            self.assertIn("_shared/visuals/palette.txt", member_paths)

            dest = base / "restored"
            backup.restore_archive(zip_file, dest)
            self.assertEqual((dest / "_shared/README.md").read_bytes(), readme_bytes)
            self.assertEqual((dest / "_shared/visuals/palette.txt").read_bytes(), palette_bytes)

            prior_bytes = zip_file.read_bytes()
            (src / "_shared/visuals/link.txt").symlink_to(src / "_shared/visuals/palette.txt")
            with self.assertRaises(backup.BackupError):
                backup.build_export(src)
            self.assertEqual(zip_file.read_bytes(), prior_bytes)


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
