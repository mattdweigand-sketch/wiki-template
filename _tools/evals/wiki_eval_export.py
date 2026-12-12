#!/usr/bin/env python3
"""Consolidated eval suite for export_wiki.py, restore_wiki.py, and wiki_backup_receipt.py."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from eval_lib import REPO_ROOT, SCRIPTS_DIR, init_git_repo, run_unittest
from _durable_files import sha256_bytes
import export_wiki as exp
import restore_wiki as rst
import wiki_backup_receipt as br

PROFILE = "full"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _seed_exportable_repo(root: Path) -> None:
    # Minimal complete repo satisfying export REQUIRED_FILES/REQUIRED_PREFIXES AND restore_wiki checks.
    raw = b"raw export note\n"
    _write(root / ".gitignore", "raw/*\n!raw/.gitkeep\ntmp/*\n")
    _write(root / "LICENSE", "MIT\n")
    _write(
        root / "README.md",
        "# Wiki\n\nSee [AGENTS.md](AGENTS.md), [workflows/ask.md](workflows/ask.md), and [_meta/schema.md](_meta/schema.md).\n\n"
        "| `/wiki-ask` | Ask |\n",
    )
    _write(
        root / "AGENTS.md",
        "# AGENTS\n\nSee [README.md](README.md), [workflows/ask.md](workflows/ask.md), and [_meta/schema.md](_meta/schema.md).\n\n"
        "<!-- wrapper-names:start -->\n`wiki-ask`\n<!-- wrapper-names:end -->\n",
    )
    _write(root / ".github/workflows/wiki-ci.yml", "name: CI\n")
    _write(root / "deliverables/.gitkeep", "")
    _write(root / "raw/.gitkeep", "")
    _write(root / "raw/notes/src-a.md", raw.decode("utf-8"))
    _write(root / "workflows/ask.md", "# Ask\n")
    _write(root / "_tools/noop.py", "#!/usr/bin/env python3\n")
    (root / "_meta").mkdir(parents=True, exist_ok=True)
    (root / "wiki/_state").mkdir(parents=True, exist_ok=True)
    _write(root / "wiki/_archive/.gitkeep", "")
    for fname in ("capture-policy.json", "entity-catalog.json", "schema-vocabularies.json"):
        shutil.copy2(REPO_ROOT / "_meta" / fname, root / "_meta" / fname)
    shutil.copy2(REPO_ROOT / "wiki/_state/capture-runs.jsonl", root / "wiki/_state/capture-runs.jsonl")
    _write(root / "_meta/raw-buckets.json", '{"description":"b","buckets":{"notes":"n"}}\n')
    _write(root / "_meta/schema.md", "# Schema\n")
    _write(root / "_meta/document-reachability.json", json.dumps({
        "schema_version": 1, "description": "Reachability",
        "roots": ["AGENTS.md", "README.md"], "operational_directories": ["workflows"],
        "excluded_directories": [".agents", "deliverables", "raw", "wiki"],
        "standalone_documents": ["_meta/schema.md"],
    }) + "\n")
    _write(root / "_meta/wiki-wrapper-contract.json", json.dumps({
        "schema_version": 3, "description": "Generated wrappers; canonical behavior lives in workflows/.",
        "shortcuts": {"wiki-ask": {
            "name": "wiki-ask", "workflow_refs": ["workflows/ask.md"], "script_hint": None,
            "codex_description": "Ask", "authorization": "none",
        }},
    }) + "\n")
    _write(root / "wiki/_state/lint-adjudications.json", "{}\n")
    manifest = {
        "schema_version": 1,
        "artifacts": [{"captured_at": "2026-06-01", "source_slug": "src-a", "files": [{"path": "raw/notes/src-a.md", "sha256": sha256_bytes(raw), "size": len(raw)}]}],
    }
    _write(root / "wiki/_state/raw-artifacts.json", json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
    _write(root / "wiki/domain.md", "---\nstatus: configured\n---\n# Domain\n")
    _write(root / "wiki/index.md", "# Wiki Index\n\n## Concepts\n| Page | Summary |\n|---|---|\n| [alpha.md](concepts/alpha.md) | Alpha |\n\n## Sources\n| Page | Summary |\n|---|---|\n| [src-a.md](sources/src-a.md) | Src A |\n")
    _write(root / "wiki/glossary.md", "# Glossary\n\n### Term\nDefinition.\n")
    _write(root / "wiki/log.md", "# Wiki Log\n\n## [2026-06-01] ingest | Src A\n")
    _write(root / "wiki/sourcing-queue.md", "# Sourcing Queue\n")
    _write(root / "wiki/sources/src-a.md", "---\ntitle: Src A\ntype: source\nsource_type: notes\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [raw/notes/src-a.md]\ntags: [t]\nconfidence: high\n---\nSummary A.\n")
    _write(root / "wiki/concepts/alpha.md", "---\ntitle: Alpha\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [src-a]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\nAlpha cites [[src-a]].\n\n## Open questions\nNone.\n")
    # Render exact wrapper for parity.
    import render_wiki_wrappers as rww
    rww.render_all(root, check=False)
    init_git_repo(root, "seed exportable wiki")


class ExportRestoreReceiptTests(unittest.TestCase):
    _tpl_td: tempfile.TemporaryDirectory[str]
    _tpl_root: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls._tpl_td = tempfile.TemporaryDirectory(prefix="wiki-exp-tpl-")
        cls._tpl_root = Path(cls._tpl_td.name) / "repo"
        _seed_exportable_repo(cls._tpl_root)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tpl_td.cleanup()

    def _clone(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        td = tempfile.TemporaryDirectory(prefix="wiki-exp-case-")
        root = Path(td.name) / "repo"
        shutil.copytree(self._tpl_root, root)
        return td, root

    def test_export_verify_restore_roundtrip_and_runtime_exclusions(self) -> None:
        td, root = self._clone()
        try:
            # Regression: transient stat-cache & __pycache__ must be ignored cleanly (no race with lint).
            _write(root / ".git/wiki-raw-stat-cache.json", "{}")
            _write(root / "_tools/__pycache__/foo.pyc", "x")
            _write(root / "raw/notes/photo.jpg", "fakejpg")
            out_zip = root / "tmp/wiki-export.zip"
            verified = exp.build_zip(root, out_zip, exp.export_files(root, out_zip))
            manifest, errs = exp.verify_backup_archive(out_zip)
            self.assertEqual(errs, [])
            self.assertIsNotNone(manifest)
            self.assertEqual(verified.byte_count, out_zip.stat().st_size)
            self.assertEqual(len(verified.content_md5), 32)
            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertNotIn(".git/wiki-raw-stat-cache.json", names)
                self.assertFalse(any("__pycache__" in n for n in names))
                # Already-compressed extensions use ZIP_STORED for speed.
                self.assertEqual(zf.getinfo("raw/notes/photo.jpg").compress_type, zipfile.ZIP_STORED)

            # Remove photo.jpg from raw before restoring a clean repo (since photo.jpg wasn't in manifest).
            (root / "raw/notes/photo.jpg").unlink()
            exp.build_zip(root, out_zip, exp.export_files(root, out_zip))
            dest = Path(td.name) / "restored"
            rst.restore_backup_archive(out_zip, dest)
            self.assertTrue((dest / "wiki/concepts/alpha.md").is_file())
            self.assertEqual((dest / "raw/notes/src-a.md").read_text(encoding="utf-8"), "raw export note\n")
        finally:
            td.cleanup()

    def test_archive_tamper_and_restored_tree_symlink_rejection(self) -> None:
        td, root = self._clone()
        try:
            out_zip = root / "tmp/wiki-export.zip"
            exp.build_zip(root, out_zip, exp.export_files(root, out_zip))

            # Tamper one member -> verify returns errors.
            bad_zip = Path(td.name) / "tampered.zip"
            with zipfile.ZipFile(out_zip, "r") as src, zipfile.ZipFile(bad_zip, "w") as dst:
                for info in src.infolist():
                    data = b"tampered" if info.filename == "README.md" else src.read(info.filename)
                    dst.writestr(info, data)
            mf_bad, errs_bad = exp.verify_backup_archive(bad_zip)
            self.assertIsNone(mf_bad)
            self.assertTrue(any("README.md" in e for e in errs_bad), errs_bad)

            # Regression: unexpected symlink in restored tree fails verify_restored_wiki_tree.
            dest = Path(td.name) / "restored"
            rst.restore_backup_archive(out_zip, dest)
            with zipfile.ZipFile(out_zip, "r") as zf:
                manifest = json.loads(zf.read(exp.BACKUP_MANIFEST_NAME).decode("utf-8"))
            os.symlink(dest / "README.md", dest / "evil-link")
            sym_errs = rst.verify_restored_wiki_tree(dest, manifest)
            self.assertTrue(any("symlink" in e or "evil-link" in e for e in sym_errs), sym_errs)
            (dest / "evil-link").unlink()

            # Regression (S1): unexpected wiki-* wrapper in restored backup fails restore_backup_archive.
            _write(root / ".agents/skills/wiki-rogue/SKILL.md", "---\nname: wiki-rogue\ndescription: x\n---\n")
            rogue_zip = Path(td.name) / "rogue-wrapper.zip"
            exp.build_zip(root, rogue_zip, exp.export_files(root, rogue_zip))
            with self.assertRaises(rst.RestoreError) as rogue_ctx:
                rst.restore_backup_archive(rogue_zip, Path(td.name) / "rogue-dest")
            self.assertIn("wrapper parity", str(rogue_ctx.exception))
            shutil.rmtree(root / ".agents/skills/wiki-rogue")

            # Archive safety matrix (S9): assert specific safety error substring for every defect.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                for label, mut, expected_sub in (
                    ("zipslip", lambda z: z.writestr("../escape.txt", b"x"), "unsafe member names"),
                    ("nested", lambda z: z.writestr(exp.EXPORT_ZIP_REPO_PATH, b"x"), "nested output path"),
                    ("dup", lambda z: (z.writestr("a.txt", b"1"), z.writestr("a.txt", b"2")), "duplicate member names"),
                    ("case", lambda z: (z.writestr("A.txt", b"1"), z.writestr("a.txt", b"2")), "case-colliding member names"),
                ):
                    zp = Path(td.name) / f"{label}.zip"
                    with zipfile.ZipFile(zp, "w") as z:
                        mut(z)
                    errs = exp.verify_backup_archive(zp)[1]
                    self.assertTrue(any(expected_sub in e for e in errs), f"{label}: {errs}")
            # Symlink member & encrypted flag bit (patch general-purpose bit 0x1 directly in ZIP headers).
            zp_sym = Path(td.name) / "symlink.zip"
            with zipfile.ZipFile(zp_sym, "w") as z:
                zi = zipfile.ZipInfo("x.txt")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(zi, b"x")
            errs_sym = exp.verify_backup_archive(zp_sym)[1]
            self.assertTrue(any("symlink or special member" in e for e in errs_sym), f"symlink: {errs_sym}")

            zp_enc = Path(td.name) / "enc.zip"
            with zipfile.ZipFile(zp_enc, "w") as z:
                z.writestr("x.txt", b"x")
            raw_zip = bytearray(zp_enc.read_bytes())
            lfh = raw_zip.index(b"PK\x03\x04")
            cdh = raw_zip.index(b"PK\x01\x02")
            raw_zip[lfh + 6] |= 0x01
            raw_zip[cdh + 8] |= 0x01
            zp_enc.write_bytes(bytes(raw_zip))
            errs_enc = exp.verify_backup_archive(zp_enc)[1]
            self.assertTrue(any("encrypted" in e for e in errs_enc), f"enc: {errs_enc}")

            # Restore safety: refuses existing dest, exclusive-install race, corrupted catalog, and cleans up staged dir.
            with self.assertRaises(rst.RestoreError):
                rst.restore_backup_archive(out_zip, dest)
            staged_dir = Path(td.name) / "staged-race"
            staged_dir.mkdir()
            with self.assertRaises(rst.RestoreError):
                rst._install_directory_exclusive(staged_dir, dest)
            # Corrupted entity-catalog.json fails restore and leaves no `.restore-*` temp dir behind.
            (root / "_meta/entity-catalog.json").write_text("{broken", encoding="utf-8")
            bad_cat_zip = Path(td.name) / "badcat.zip"
            exp.build_zip(root, bad_cat_zip, exp.export_files(root, bad_cat_zip))
            before_tmp = set(Path(td.name).iterdir())
            with self.assertRaises(rst.RestoreError):
                rst.restore_backup_archive(bad_cat_zip, Path(td.name) / "should-not-exist")
            self.assertEqual(set(Path(td.name).iterdir()), before_tmp)
        finally:
            td.cleanup()

    def test_upload_rclone_and_backup_receipt_lifecycle(self) -> None:
        td, root = self._clone()
        try:
            out_zip = root / "tmp/wiki-export.zip"
            verified = exp.build_zip(root, out_zip, exp.export_files(root, out_zip))
            target = "gdrive:wiki-exports/wiki-export.zip"

            # Fake rclone binary returning matching size (`lsl`) and MD5 (`md5sum`).
            fake_rclone = Path(td.name) / "rclone"
            fake_rclone.write_text(
                f"#!/usr/bin/env python3\nimport os, sys\n"
                f"if sys.argv[1] == 'listremotes': print('gdrive:')\n"
                f"if sys.argv[1] == 'copyto': sys.exit(0)\n"
                f"if sys.argv[1] == 'lsl': print(os.environ.get('FAKE_SIZE', '{verified.byte_count}') + ' 2026-06-15 12:00:00.000000000 wiki-export.zip')\n"
                f"if sys.argv[1] == 'md5sum': print(os.environ.get('FAKE_MD5', '{verified.content_md5}') + '  wiki-export.zip')\n",
                encoding="utf-8",
            )
            fake_rclone.chmod(0o755)
            up, up_errs = exp.upload_rclone(out_zip, target, str(fake_rclone), verified_archive=verified, init_drive_remote="gdrive")
            self.assertEqual(up_errs, [])
            self.assertIsNotNone(up)
            assert up is not None
            self.assertEqual(up.content_sha256, verified.content_sha256)

            # Negative upload guards: bad target syntax, mismatched init remote, size mismatch, MD5 mismatch, local tamper.
            self.assertTrue(exp.upload_rclone(out_zip, "no-colon-target", str(fake_rclone), verified_archive=verified)[1])
            self.assertTrue(exp.upload_rclone(out_zip, target, str(fake_rclone), verified_archive=verified, init_drive_remote="other")[1])
            old_env = os.environ.copy()
            try:
                os.environ["FAKE_SIZE"] = "1"
                self.assertTrue(exp.upload_rclone(out_zip, target, str(fake_rclone), verified_archive=verified)[1])
                os.environ.pop("FAKE_SIZE", None)
                os.environ["FAKE_MD5"] = "0" * 32
                self.assertTrue(exp.upload_rclone(out_zip, target, str(fake_rclone), verified_archive=verified)[1])
            finally:
                os.environ.clear()
                os.environ.update(old_env)
            tampered_copy = Path(td.name) / "tampered-up.zip"
            tampered_copy.write_bytes(b"corrupted")
            self.assertTrue(exp.upload_rclone(tampered_copy, target, str(fake_rclone), verified_archive=verified)[1])

            # Receipt recording, 0o600 mode, destination redaction, freshness states, and symlink rejection.
            receipt_path = root / "tmp/backup-receipt.json"
            now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
            rec = br.record_verified_backup(
                out_zip, "gdrive:secret-bucket/wiki-export.zip", receipt_path,
                verified_at=now, verified_content_sha256=verified.content_sha256,
                verified_byte_count=verified.byte_count, verified_sig=verified.file_sig,
            )
            self.assertEqual(stat.S_IMODE(receipt_path.stat().st_mode), 0o600)
            self.assertNotIn("secret-bucket", receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(rec.content_sha256, verified.content_sha256)
            self.assertEqual(br.backup_freshness(receipt_path, now=now + timedelta(days=2), max_age_days=7).kind, "fresh")
            self.assertEqual(br.backup_freshness(receipt_path, now=now + timedelta(days=10), max_age_days=7).kind, "stale")
            self.assertEqual(br.backup_freshness(receipt_path, now=now - timedelta(days=1), max_age_days=7).kind, "future")
            self.assertEqual(br.backup_freshness(Path(td.name) / "missing.json", now=now).kind, "not-configured")

            # Symlink archive rejected when recording receipt.
            sym_zip = Path(td.name) / "sym.zip"
            os.symlink(out_zip, sym_zip)
            with self.assertRaises(br.BackupReceiptError):
                br.record_verified_backup(
                    sym_zip, "gdrive:x", receipt_path, verified_at=now,
                    verified_content_sha256=verified.content_sha256, verified_byte_count=verified.byte_count,
                )
        finally:
            td.cleanup()

    def test_live_dry_run_smoke(self) -> None:
        if PROFILE == "portable":
            return
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "export_wiki.py"), "--dry-run"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Export dry run:", proc.stdout)


def main(argv: list[str] | None = None) -> int:
    global PROFILE
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", choices=("full", "portable"), default="full")
    args = ap.parse_args(argv)
    PROFILE = args.profile
    return run_unittest()


if __name__ == "__main__":
    raise SystemExit(main())
