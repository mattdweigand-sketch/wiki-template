#!/usr/bin/env python3
"""Behavioral regression eval for complete exact-manifest wiki backup and restore."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch
import unittest

from eval_lib import EvalTestCase, active_results

import export_wiki
import restore_wiki
from wiki_provenance import resolve_restored_source_closure

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPORT = REPO_ROOT / "_tools" / "export_wiki.py"
RESTORE = REPO_ROOT / "_tools" / "restore_wiki.py"

results = active_results


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description="Run wiki export regression checks.")
    command.add_argument(
        "--profile",
        choices=("private-corpus", "portable"),
        default="private-corpus",
        help="Run the full private restore check or only checks valid without private raw bytes.",
    )
    return command

PROFILE = "portable"


def write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def fake_rclone(
    root: Path,
    *,
    target: str = "gdrive:wiki-exports/wiki-export.zip",
    size_delta: int = 0,
    corrupt: bool = False,
    allow_drive_init: bool = False,
) -> Path:
    path = root / "rclone"
    path.write_text(
        f"""#!{sys.executable}
import hashlib
import pathlib
import sys

here = pathlib.Path(sys.argv[0]).parent
configured = here / "configured-remotes.txt"
config_calls = here / "config-calls.txt"
remote_zip = here / "remote.zip"
target = {target!r}
size_delta = {size_delta}
command = sys.argv[1] if len(sys.argv) > 1 else ""

def remote_names():
    if not configured.exists():
        return []
    return [line.strip() for line in configured.read_text().splitlines() if line.strip()]

if command == "listremotes":
    for remote in remote_names():
        print(remote + ":")
elif command == "config":
    if not {allow_drive_init!r} or len(sys.argv) != 6 or sys.argv[2:6] != ["create", "gdrive", "drive", "config_is_local=true"]:
        config_calls.write_text("unexpected config call")
        sys.exit(2)
    config_calls.write_text((config_calls.read_text() if config_calls.exists() else "") + "x")
    names = remote_names()
    if "gdrive" not in names:
        names.append("gdrive")
    configured.write_text("\\n".join(names) + "\\n")
elif command == "copyto":
    if len(sys.argv) != 4 or sys.argv[3] != target:
        print("unexpected copyto args", file=sys.stderr)
        sys.exit(2)
    data = pathlib.Path(sys.argv[2]).read_bytes()
    if {corrupt!r}:
        data = data[::-1]
    remote_zip.write_bytes(data)
elif command == "lsl":
    if len(sys.argv) != 3 or sys.argv[2] != target:
        print("unexpected lsl args", file=sys.stderr)
        sys.exit(2)
    if not remote_zip.exists():
        print("remote missing", file=sys.stderr)
        sys.exit(3)
    print(f"{{remote_zip.stat().st_size + size_delta}} 2026-07-08 00:00:00.000000000 wiki-export.zip")
elif command == "md5sum":
    if len(sys.argv) != 3 or sys.argv[2] != target:
        print("unexpected md5sum args", file=sys.stderr)
        sys.exit(2)
    if not remote_zip.exists():
        print("remote missing", file=sys.stderr)
        sys.exit(3)
    print(f"{{hashlib.md5(remote_zip.read_bytes()).hexdigest()}}  wiki-export.zip")
else:
    print("unexpected command", file=sys.stderr)
    sys.exit(2)
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def rewrite_archive(source: Path, target: Path, mutation: str) -> None:
    with zipfile.ZipFile(source) as original:
        entries = [(info, original.read(info.filename)) for info in original.infolist()]
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as rewritten:
        for info, content in entries:
            if mutation == "missing" and info.filename == "README.md":
                continue
            if mutation == "changed" and info.filename == "README.md":
                content += b"changed"
            if mutation == "zip-mode" and info.filename == "_tools/wiki_eval.py":
                info.external_attr = 0o100644 << 16
            if info.filename == export_wiki.BACKUP_MANIFEST_NAME and mutation in {
                "manifest-mode",
                "legacy-v1",
            }:
                manifest = json.loads(content)
                if mutation == "manifest-mode":
                    member = next(
                        item for item in manifest["members"] if item["path"] == "README.md"
                    )
                    member["mode"] ^= 0o100
                else:
                    manifest["schema_version"] = 1
                    manifest.pop("directories", None)
                    for member in manifest["members"]:
                        member.pop("mode")
                content = (
                    json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
                ).encode("utf-8")
            if mutation == "duplicate-manifest-key" and info.filename == export_wiki.BACKUP_MANIFEST_NAME:
                content = b'{"schema_version":1,' + content[1:]
            rewritten.writestr(info, content)
        if mutation == "extra":
            rewritten.writestr("unexpected.txt", b"extra")
        elif mutation == "duplicate":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                rewritten.writestr("README.md", b"duplicate")
        elif mutation == "traversal":
            rewritten.writestr("../escape.txt", b"escape")
        elif mutation == "absolute":
            rewritten.writestr("/escape.txt", b"escape")
        elif mutation == "windows-absolute":
            rewritten.writestr("C:/escape.txt", b"escape")
        elif mutation == "case-collision":
            rewritten.writestr("agents.md", b"collision")
        elif mutation == "symlink":
            link = zipfile.ZipInfo("unsafe-link")
            link.external_attr = 0o120777 << 16
            rewritten.writestr(link, b"README.md")
        elif mutation == "special":
            special = zipfile.ZipInfo("unsafe-fifo")
            special.external_attr = 0o010666 << 16
            rewritten.writestr(special, b"")


def small_export_fixture(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for relative in export_wiki.REQUIRED_FILES:
        write(root / relative)
    for prefix in export_wiki.REQUIRED_PREFIXES:
        write(root / prefix / "fixture.txt")
    (root / "tmp").mkdir(exist_ok=True)
    write(root / "payload.txt", "source bytes")


def run_export_main(root: Path, *options: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with (
        patch.object(sys, "argv", ["export_wiki.py", "--repo-root", str(root), *options]),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
    ):
        try:
            code = export_wiki.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


class ExportTests(EvalTestCase):
    def test_suite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-export-eval-") as td:
            root = Path(td)
            required_files = sorted(export_wiki.REQUIRED_FILES)
            for rel in required_files:
                write(root / rel)
            for rel in [
                ".agents/skills/wiki-ingest/SKILL.md",
                ".github/workflows/wiki-ci.yml",
                "raw/README.md",
                "raw/.gitkeep",
                "raw/customer-research/source.txt",
                "raw/customer-research/source.zip",
                "raw/customer-research/wiki-export-2026-06-24.zip",
                "_meta/raw-buckets.json",
                "_meta/schema.md",
                "_tools/lint.py",
                "_tools/wiki_eval.py",
                "wiki/index.md",
                "wiki/_state/raw-artifacts.json",
                "workflows/maintenance/export.md",
                ".env",
                ".agents/local-state.json",
                ".git/config",
                "wiki/_archive/wiki-log/fixture.md",
                "deliverables/output/file.txt",
                "deliverables/wiki-export-2026-06-22.zip",
                "tmp/scratch.txt",
                "tmp/wiki-export-2026-06-23.zip",
                "wiki/.DS_Store",
            ]:
                write(root / rel)
            (root / "_tools/wiki_eval.py").chmod(0o755)

            dry = subprocess.run(
                [sys.executable, str(EXPORT), "--repo-root", str(root), "--dry-run"],
                text=True,
                capture_output=True,
                check=False,
            )
            results.record(
                "dry-run-verifies-template-coverage",
                dry.returncode == 0 and "Required export coverage: yes" in dry.stdout,
                dry.stdout + dry.stderr,
            )

            build = subprocess.run(
                [sys.executable, str(EXPORT), "--repo-root", str(root), "--skip-upload"],
                text=True,
                capture_output=True,
                check=False,
            )
            zip_path = root / "tmp" / "wiki-export.zip"
            names: set[str] = set()
            if zip_path.exists():
                with zipfile.ZipFile(zip_path) as zf:
                    names = set(zf.namelist())
            manifest, archive_errors = export_wiki.verify_backup_archive(zip_path)
            results.record(
                "synthetic-archive-is-valid-before-mutations",
                manifest is not None and not archive_errors,
                repr(archive_errors),
            )
            results.record(
                "export-does-not-require-retired-claude-wrappers",
                build.returncode == 0
                and "CLAUDE.md" not in names
                and not any(name.startswith(".claude/commands/") for name in names),
            )

            mutation_results = {}
            for mutation in (
                "changed",
                "missing",
                "extra",
                "duplicate",
                "traversal",
                "absolute",
                "windows-absolute",
                "case-collision",
                "symlink",
                "special",
                "duplicate-manifest-key",
                "manifest-mode",
                "zip-mode",
            ):
                mutated = root / f"{mutation}.zip"
                rewrite_archive(zip_path, mutated, mutation)
                checked, errors = export_wiki.verify_backup_archive(mutated)
                mutation_results[mutation] = checked is None and bool(errors)
            results.record(
                "backup-verifier-rejects-changed-missing-extra-unsafe-and-mode-tampering",
                all(mutation_results.values()),
                repr(mutation_results),
            )

            results.record(
                "build-includes-all-recovery-state-except-exact-output",
                build.returncode == 0
                and all(rel in names for rel in required_files)
                and "tmp/wiki-export.zip" not in names
                and "tmp/wiki-export-2026-06-23.zip" in names
                and "deliverables/wiki-export-2026-06-22.zip" in names
                and "raw/customer-research/source.zip" in names,
            )

            nested = root / "nested.zip"
            shutil.copyfile(zip_path, nested)
            with zipfile.ZipFile(nested, "a") as zf:
                zf.writestr(export_wiki.EXPORT_ZIP_REPO_PATH, "nested export")
            nested_manifest, nested_errors = export_wiki.verify_backup_archive(nested)
            results.record(
                "verify-rejects-nested-export-path",
                nested_manifest is None and any("nested output path" in e for e in nested_errors),
                repr(nested_errors),
            )

            def write_archive_with_extra_member(
                source_zip: Path, destination_zip: Path, rel_path: str, payload: bytes
            ) -> None:
                with zipfile.ZipFile(source_zip) as original, zipfile.ZipFile(
                    destination_zip, "w", compression=zipfile.ZIP_DEFLATED
                ) as rewritten:
                    for info in original.infolist():
                        content = original.read(info.filename)
                        if info.filename == export_wiki.BACKUP_MANIFEST_NAME:
                            updated = json.loads(content)
                            parent_dir = Path(rel_path).parent.as_posix()
                            if parent_dir != "." and not any(
                                d.get("path") == parent_dir for d in updated["directories"]
                            ):
                                updated["directories"].append({"path": parent_dir, "mode": 0o755})
                            updated["members"].append(
                                {
                                    "path": rel_path,
                                    "size": len(payload),
                                    "sha256": hashlib.sha256(payload).hexdigest(),
                                    "mode": 0o644,
                                }
                            )
                            content = (
                                json.dumps(updated, sort_keys=True, separators=(",", ":")) + "\n"
                            ).encode("utf-8")
                        rewritten.writestr(info, content)
                    extra_info = zipfile.ZipInfo(rel_path)
                    extra_info.external_attr = (stat.S_IFREG | 0o644) << 16
                    rewritten.writestr(extra_info, payload)

            dual_manifest_zip = root / "dual-manifest.zip"
            write_archive_with_extra_member(
                zip_path,
                dual_manifest_zip,
                "scripts/raw-artifacts.json",
                b'{"artifacts":[],"schema_version":1}\n',
            )
            dual_manifest_res, dual_manifest_errors = export_wiki.verify_backup_archive(dual_manifest_zip)
            results.record(
                "verify-rejects-dual-raw-artifact-manifests",
                dual_manifest_res is None
                and any(
                    "archive must not contain both wiki/_state/raw-artifacts.json and legacy scripts/raw-artifacts.json"
                    in err
                    for err in dual_manifest_errors
                ),
                repr(dual_manifest_errors),
            )

            dual_buckets_zip = root / "dual-buckets.zip"
            write_archive_with_extra_member(
                zip_path,
                dual_buckets_zip,
                "scripts/raw-buckets.json",
                b'{"buckets":[],"schema_version":1}\n',
            )
            dual_buckets_res, dual_buckets_errors = export_wiki.verify_backup_archive(dual_buckets_zip)
            results.record(
                "verify-rejects-dual-raw-buckets",
                dual_buckets_res is None
                and any(
                    "archive must not contain both _meta/raw-buckets.json and legacy scripts/raw-buckets.json"
                    in err
                    for err in dual_buckets_errors
                ),
                repr(dual_buckets_errors),
            )

            # Verify CLI subcommand `restore_wiki.py verify` works directly on synthetic archive.
            verify_cli = subprocess.run(
                [sys.executable, str(RESTORE), "verify", str(zip_path)],
                capture_output=True,
                text=True,
            )
            results.record(
                "restore-cli-verify-subcommand-passes",
                verify_cli.returncode == 0 and "Backup verified:" in verify_cli.stdout,
                verify_cli.stdout + verify_cli.stderr,
            )

            # Fast synthetic negative restore cases (no 500 MB private corpus copy needed!).
            legacy_archive = root / "legacy-v1.zip"
            rewrite_archive(zip_path, legacy_archive, "legacy-v1")
            legacy_manifest, legacy_errors = export_wiki.verify_backup_archive(legacy_archive)
            legacy_dest = root / "legacy-v1-restored"
            try:
                restore_wiki.restore_backup_archive(legacy_archive, legacy_dest)
            except restore_wiki.RestoreError as exc:
                legacy_rejected = (
                    "requires backup manifest schema version 3" in str(exc)
                    and not legacy_dest.exists()
                )
            else:
                legacy_rejected = False
            results.record(
                "version-1-backup-verifies-but-cannot-claim-exact-restore",
                legacy_manifest is not None
                and not legacy_errors
                and legacy_manifest["schema_version"] == 1
                and legacy_rejected,
            )

            existing_dest = root / "existing-dest"
            existing_dest.mkdir()
            try:
                restore_wiki.restore_backup_archive(zip_path, existing_dest)
            except restore_wiki.RestoreError as exc:
                existing_rejected = "must be absent" in str(exc)
            else:
                existing_rejected = False
            results.record("restore-refuses-existing-destination", existing_rejected)

            failed_dest = root / "failed-restore"
            try:
                restore_wiki.restore_backup_archive(root / "changed.zip", failed_dest)
            except restore_wiki.RestoreError:
                failed_cleanly = not failed_dest.exists()
            else:
                failed_cleanly = False
            results.record("failed-restore-leaves-no-partial-destination", failed_cleanly)

            raced_dest = root / "raced-restore"

            def create_competing_destination(_staged, _manifest):
                raced_dest.mkdir()
                (raced_dest / "owner.txt").write_text("third party", encoding="utf-8")
                return []

            try:
                with patch.object(
                    restore_wiki, "verify_restored_wiki_tree", side_effect=create_competing_destination
                ):
                    restore_wiki.restore_backup_archive(zip_path, raced_dest)
            except restore_wiki.RestoreError:
                race_preserved = (raced_dest / "owner.txt").read_text(encoding="utf-8") == "third party"
            else:
                race_preserved = False
            results.record("restore-never-overwrites-concurrent-destination", race_preserved)

        with tempfile.TemporaryDirectory(prefix="wiki-export-symlink-eval-") as td:
            root = Path(td)
            outside = root.parent / f"{root.name}-outside.txt"
            outside.write_text("outside", encoding="utf-8")
            (root / "escape-link").symlink_to(outside)
            proc = subprocess.run(
                [sys.executable, str(EXPORT), "--repo-root", str(root), "--dry-run"],
                text=True,
                capture_output=True,
                check=False,
            )
            results.record(
                "export-rejects-symlink-tree",
                proc.returncode == 1 and "symlink" in proc.stderr,
                proc.stderr,
            )
            outside.unlink()

        with tempfile.TemporaryDirectory(prefix="wiki-export-upload-eval-") as td:
            root = Path(td)
            out = root / "wiki-export.zip"
            data = b"backup"
            out.write_bytes(data)
            proof = export_wiki.VerifiedArchive(
                len(data), hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
            )

            rclone = fake_rclone(root)
            ok, errors = export_wiki.upload_rclone(
                out, "gdrive:wiki-exports/wiki-export.zip", str(rclone), verified_archive=proof
            )
            results.record(
                "upload-rclone-copyto-and-size-verifies",
                bool(ok) and (root / "remote.zip").read_bytes() == data,
                repr(errors),
            )
            results.record("upload-rclone-never-configures-remotes", not (root / "config-calls.txt").exists())

            # Optional --upload-target accepts valid rclone targets, initializes Drive when requested,
            # and rejects malformed rclone paths before writing.
            custom_rclone = fake_rclone(root, target="custom-remote:backups/wiki.zip")
            custom_ok, custom_err = export_wiki.upload_rclone(
                out, "custom-remote:backups/wiki.zip", str(custom_rclone), verified_archive=proof
            )
            init_rclone = fake_rclone(root, allow_drive_init=True)
            init_ok, init_err = export_wiki.upload_rclone(
                out,
                "gdrive:wiki-exports/wiki-export.zip",
                str(init_rclone),
                verified_archive=proof,
                init_drive_remote="gdrive",
            )
            init_second_ok, _ = export_wiki.upload_rclone(
                out,
                "gdrive:wiki-exports/wiki-export.zip",
                str(init_rclone),
                verified_archive=proof,
                init_drive_remote="gdrive",
            )
            bad_target_ok, bad_target_err = export_wiki.upload_rclone(
                out, "missing-colon.zip", str(custom_rclone), verified_archive=proof
            )
            cli_bad_target = subprocess.run(
                [sys.executable, str(EXPORT), "--repo-root", str(root), "--upload-target", "missing-colon.zip"],
                capture_output=True,
                text=True,
                check=False,
            )
            results.record(
                "upload-target-and-drive-init-contract",
                bool(custom_ok)
                and not custom_err
                and bool(init_ok)
                and not init_err
                and bool(init_second_ok)
                and (root / "config-calls.txt").read_text(encoding="utf-8") == "x"
                and bad_target_ok is None
                and any("rclone path" in e for e in bad_target_err)
                and cli_bad_target.returncode == 2,
                repr((custom_err, init_err, bad_target_err, cli_bad_target.returncode)),
            )

            bad_size_rclone = fake_rclone(root, size_delta=1)
            ok_sz, err_sz = export_wiki.upload_rclone(
                out, "gdrive:wiki-exports/wiki-export.zip", str(bad_size_rclone), verified_archive=proof
            )
            results.record(
                "upload-rclone-rejects-size-mismatch",
                not ok_sz and any("did not match local size" in e for e in err_sz),
            )

            ok_miss, err_miss = export_wiki.upload_rclone(
                out, "gdrive:wiki-exports/wiki-export.zip", str(root / "missing-rclone"), verified_archive=proof
            )
            results.record(
                "upload-rclone-requires-rclone",
                not ok_miss and any("not found" in e for e in err_miss),
            )

            corrupt_rclone = fake_rclone(root, corrupt=True)
            ok_md5, err_md5 = export_wiki.upload_rclone(
                out, "gdrive:wiki-exports/wiki-export.zip", str(corrupt_rclone), verified_archive=proof
            )
            results.record(
                "upload-rclone-rejects-same-size-content-mismatch",
                not ok_md5 and any("did not match local md5" in e for e in err_md5),
            )

            out.write_bytes(b"tamper")
            with patch.object(export_wiki, "run_rclone") as rclone_mock:
                uploaded, tamper_errs = export_wiki.upload_rclone(
                    out, "gdrive:wiki-exports/wiki-export.zip", verified_archive=proof
                )
            results.record(
                "changed-archive-rejected-before-copy",
                uploaded is None and not rclone_mock.called and bool(tamper_errs),
            )

        with tempfile.TemporaryDirectory(prefix="wiki-export-members-") as td:
            root = Path(td).resolve()
            small_export_fixture(root)
            output = root / export_wiki.EXPORT_ZIP_REPO_PATH
            orphan = root / ("tmp/.wiki-export.zip." + "a" * 32 + ".tmp")
            orphan.write_bytes(b"crashed candidate")
            (root / "tmp/.wiki-export.zip.lock").write_bytes(b"")
            included = [
                "tmp/.wiki-export.zip.B" + "a" * 31 + ".tmp",
                "tmp/.wiki-export.zip.abc.tmp",
                "tmp/other.zip",
                "raw/.wiki-export.zip." + "a" * 32 + ".tmp",
                ".env",
                "tmp/backup-receipt.json",
                "deliverables/private.txt",
            ]
            for relative in included:
                write(root / relative)
            (root / "empty/deep").mkdir(parents=True)
            (root / "empty/deep").chmod(0o750)
            (root / "payload.txt").chmod(0o640)
            os.link(root / "payload.txt", root / "hardlink.txt")
            files = export_wiki.export_files(root)
            proof = export_wiki.build_zip(root, output, files)
            manifest, errors = export_wiki.verify_backup_archive(output)
            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
                links = archive.read("payload.txt") == archive.read("hardlink.txt") == b"source bytes"
            results.record("manifest-member-bytes-and-modes-verify", not errors and manifest is not None, repr(errors))
            for relative in included:
                results.record("source-included-" + relative, relative in names)
            results.record("source-hardlinks-preserve-both-paths-and-bytes", links)
            for relative in (
                export_wiki.EXPORT_ZIP_REPO_PATH,
                export_wiki.EXPORT_LOCK_REPO_PATH,
                orphan.relative_to(root).as_posix(),
            ):
                results.record("runtime-excluded-" + relative, relative not in names)
            results.record("orphan-unchanged", orphan.read_bytes() == b"crashed candidate")
            results.record(
                "empty-directory-mode-preserved",
                manifest is not None and {"path": "empty/deep", "mode": 0o750} in manifest["directories"],
            )
            results.record(
                "installed-archive-matches-retained-proof-and-private-mode",
                proof.byte_count == output.stat().st_size
                and proof.content_sha256 == hashlib.sha256(output.read_bytes()).hexdigest()
                and stat.S_IMODE(output.stat().st_mode) == 0o600,
            )

        with tempfile.TemporaryDirectory(prefix="wiki-export-preserve-regression-") as td:
            root = Path(td).resolve()
            small_export_fixture(root)
            output = root / export_wiki.EXPORT_ZIP_REPO_PATH
            output.write_bytes(b"previous")
            files = export_wiki.export_files(root, output)
            try:
                with patch.object(zipfile.ZipFile, "writestr", side_effect=OSError("manifest write failed")):
                    export_wiki.build_zip(root, output, files)
            except OSError:
                failed = True
            else:
                failed = False
            results.record(
                "zip-write-failure-preserves-prior-archive",
                failed
                and output.read_bytes() == b"previous"
                and not list((root / "tmp").glob(".wiki-export.zip.*.tmp")),
            )

        for collision in (
            "tmp/wiki-export.zip",
            "tmp/.wiki-export.zip.lock",
            "tmp/.wiki-export.zip." + "c" * 32 + ".tmp",
            "tmp/../tmp/.wiki-export.zip.lock",
        ):
            with tempfile.TemporaryDirectory(prefix="wiki-export-receipt-collision-") as td:
                root = Path(td).resolve()
                small_export_fixture(root)
                (root / "tmp").rmdir()
                code, _stdout, _stderr = run_export_main(root, "--receipt-path", collision)
                results.record(
                    f"receipt-runtime-collision-{collision}-has-no-writes",
                    code == 2 and not (root / "tmp").exists(),
                )

        with tempfile.TemporaryDirectory(prefix="wiki-export-new-directory-sync-") as td:
            root = Path(td).resolve()
            small_export_fixture(root)
            (root / "tmp").rmdir()
            code, _stdout, _stderr = run_export_main(root, "--dry-run")
            results.record("dry-run-does-not-create-output-directory", code == 0 and not (root / "tmp").exists())

        with tempfile.TemporaryDirectory(prefix="wiki-restore-legacy-layout-") as td:
            import rebuild_index
            import render_wiki_wrappers

            root = Path(td).resolve()
            legacy_src = root / "legacy-source"
            legacy_src.mkdir()
            for top in ("AGENTS.md", "README.md", "LICENSE", ".gitignore"):
                shutil.copy2(REPO_ROOT / top, legacy_src / top)
            for folder in (".agents", ".github", "workflows"):
                shutil.copytree(REPO_ROOT / folder, legacy_src / folder)
            for raw_file in list((REPO_ROOT / "raw").rglob(".gitkeep")) + [REPO_ROOT / "raw" / "README.md"]:
                if raw_file.exists():
                    dest_raw = legacy_src / raw_file.relative_to(REPO_ROOT)
                    dest_raw.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(raw_file, dest_raw)
            shutil.copytree(
                REPO_ROOT / "wiki",
                legacy_src / "wiki",
                ignore=shutil.ignore_patterns("_state", "_archive", "__pycache__"),
            )
            shutil.copytree(REPO_ROOT / "wiki" / "_archive", legacy_src / "archive")
            (legacy_src / "scripts").mkdir()
            for item in (REPO_ROOT / "_tools").iterdir():
                if item.name in {"__pycache__", "evals"}:
                    continue
                dest = legacy_src / "scripts" / item.name
                if item.is_dir():
                    shutil.copytree(item, dest, ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    shutil.copy2(item, dest)
            for item in (REPO_ROOT / "_meta").glob("*.json"):
                shutil.copy2(item, legacy_src / "scripts" / item.name)
            for item in (REPO_ROOT / "wiki" / "_state").iterdir():
                shutil.copy2(item, legacy_src / "scripts" / item.name)
            ref_text = (REPO_ROOT / "_meta" / "references.md").read_text(encoding="utf-8")
            for src_tok, dst_tok in (
                ("(../", "("),
                ("(design-notes.md", "(wiki/design-notes.md"),
                ("(schema.md", "(wiki/SCHEMA.md"),
            ):
                ref_text = ref_text.replace(src_tok, dst_tok)
            write(legacy_src / "REFERENCES.md", ref_text)
            schema_text = (REPO_ROOT / "_meta" / "schema.md").read_text(encoding="utf-8").replace(
                "(references.md", "(../REFERENCES.md"
            )
            write(legacy_src / "wiki" / "SCHEMA.md", schema_text)
            design_text = (REPO_ROOT / "_meta" / "design-notes.md").read_text(encoding="utf-8").replace(
                "(references.md", "(../REFERENCES.md"
            )
            write(legacy_src / "wiki" / "design-notes.md", design_text)
            write(
                legacy_src / "CONTEXT.md",
                "# Context\n\n"
                "- [AGENTS](AGENTS.md)\n"
                "- [Schema](wiki/SCHEMA.md)\n"
                "- [Design notes](wiki/design-notes.md)\n"
                "- [Domain](wiki/domain.md)\n"
                "- [Index](wiki/index.md)\n"
                "- [Overview](wiki/overview.md)\n"
                "- [Glossary](wiki/glossary.md)\n"
                "- [Primer](wiki/primer.md)\n"
                "- [Log](wiki/log.md)\n"
                "- [Sourcing queue](wiki/sourcing-queue.md)\n"
                "- [Contradictions](wiki/contradictions.md)\n"
                "- [Synthesis](wiki/synthesis.md)\n",
            )
            legacy_rewrites = (
                ("../../_meta/references.md", "../../REFERENCES.md"),
                ("../../_meta/schema.md", "../../wiki/SCHEMA.md"),
                ("../../_meta/design-notes.md", "../../wiki/design-notes.md"),
                ("../_meta/references.md", "../REFERENCES.md"),
                ("../_meta/schema.md", "../wiki/SCHEMA.md"),
                ("../_meta/design-notes.md", "../wiki/design-notes.md"),
                ("_meta/references.md", "REFERENCES.md"),
                ("_meta/schema.md", "wiki/SCHEMA.md"),
                ("_meta/design-notes.md", "wiki/design-notes.md"),
                ("_tools/", "scripts/"),
                ("wiki/_state/", "scripts/"),
                ("_meta/", "scripts/"),
                ("wiki/_archive/", "archive/"),
            )
            for text_path in (
                list(legacy_src.glob("*.md"))
                + list((legacy_src / "wiki").rglob("*.md"))
                + list((legacy_src / "workflows").rglob("*.md"))
                + list((legacy_src / "scripts").glob("*.json"))
            ):
                content = text_path.read_text(encoding="utf-8")
                for new_token, old_token in legacy_rewrites:
                    content = content.replace(new_token, old_token)
                text_path.write_text(content, encoding="utf-8")
            legacy_contract = render_wiki_wrappers.load_contract(
                legacy_src, Path("scripts/wiki-wrapper-contract.json")
            )
            for rel_wrap, wrap_bytes in render_wiki_wrappers.expected_wrappers(
                legacy_contract,
                contract_rel="scripts/wiki-wrapper-contract.json",
                legacy=True,
            ).items():
                render_wiki_wrappers.atomic_write(legacy_src / rel_wrap, wrap_bytes)
            reach_path = legacy_src / "scripts" / "document-reachability.json"
            reach_data = json.loads(reach_path.read_text(encoding="utf-8"))
            reach_data["roots"] = ["AGENTS.md", "CONTEXT.md", "README.md"]
            reach_data["operational_directories"] = ["workflows", "wiki"]
            reach_data["excluded_directories"] = ["archive"]
            reach_data["standalone_documents"] = ["REFERENCES.md"]
            reach_path.write_text(json.dumps(reach_data, indent=2) + "\n", encoding="utf-8")
            legacy_adj_path = legacy_src / "scripts" / "lint-adjudications.json"
            legacy_adj = json.loads(legacy_adj_path.read_text(encoding="utf-8"))
            legacy_adj["reviewed_status_drift"] = [
                {
                    "pair": ["concepts/legacy-rule-note.md", "sources/legacy.md"],
                    "date": "2026-08-22",
                    "reason": "legacy status drift suppression",
                }
            ]
            legacy_adj["reviewed_home_record_isolation"] = [
                {
                    "page": "concepts/legacy-rule-note.md",
                    "date": "2026-08-22",
                    "reason": "legacy home record suppression",
                }
            ]
            legacy_adj["reviewed_authority_missing"] = [
                {
                    "page": "concepts/legacy-rule-note.md",
                    "date": "2026-08-22",
                    "reason": "legacy authority missing suppression",
                }
            ]
            legacy_adj_path.write_text(json.dumps(legacy_adj, indent=2) + "\n", encoding="utf-8")
            write(
                legacy_src / "wiki" / "concepts" / "legacy-rule-note.md",
                "---\n"
                "title: Legacy Rule Note\n"
                "type: concept\n"
                "created: 2026-08-22\n"
                "updated: 2026-08-22\n"
                "sources: []\n"
                "tags: [rules]\n"
                "confidence: high\n"
                "agent_use_cases: [rules]\n"
                "authority_kind: local-resource\n"
                "authority_ref: scripts/capture-policy.json\n"
                "authority_freshness: stable-meaning\n"
                "verify_before_action: false\n"
                "last_verified: 2026-08-22\n"
                "---\n\n"
                "Repository pages use typed frontmatter and capture admission gates. (source: [[SCHEMA]])\n\n"
                "## Open questions / gaps\n\n"
                "- None.\n",
            )
            rendered_index, *_ = rebuild_index.build_index_markdown(legacy_src)
            write(legacy_src / "wiki" / "index.md", rendered_index)
            legacy_zip = root / "legacy-layout-v3.zip"
            legacy_files = export_wiki.export_files(legacy_src, legacy_zip)
            export_wiki.build_zip(legacy_src, legacy_zip, legacy_files)
            legacy_restored = root / "legacy-layout-restored"
            restore_wiki.restore_backup_archive(legacy_zip, legacy_restored)
            results.record(
                "legacy-v3-pre-icm-layout-backup-restores-cleanly",
                (legacy_restored / "wiki" / "SCHEMA.md").is_file()
                and (legacy_restored / "wiki" / "design-notes.md").is_file()
                and (legacy_restored / "wiki" / "concepts" / "legacy-rule-note.md").is_file()
                and (legacy_restored / "scripts" / "raw-artifacts.json").is_file()
                and (legacy_restored / "REFERENCES.md").is_file(),
            )

        if PROFILE == "portable":
            results.record("portable-profile-excludes-private-corpus-restore", True)
            return

        with tempfile.TemporaryDirectory(prefix="wiki-restore-eval-") as td:
            root = Path(td)
            archive = root / "backup.zip"
            files = export_wiki.export_files(REPO_ROOT)
            export_wiki.build_zip(REPO_ROOT, archive, files)
            manifest, archive_errors = export_wiki.verify_backup_archive(archive)
            results.record(
                "backup-manifest-v3-binds-file-and-directory-modes",
                manifest is not None
                and not archive_errors
                and manifest["schema_version"] == 3
                and all(isinstance(member.get("mode"), int) for member in manifest["members"])
                and all(isinstance(directory.get("mode"), int) for directory in manifest["directories"])
                and export_wiki.BACKUP_MANIFEST_NAME not in {m["path"] for m in manifest["members"]}
                and manifest["raw_artifact_manifest_sha256"]
                == hashlib.sha256((REPO_ROOT / "wiki/_state/raw-artifacts.json").read_bytes()).hexdigest(),
                repr(archive_errors),
            )

            raw_manifest = json.loads((REPO_ROOT / "wiki/_state/raw-artifacts.json").read_text(encoding="utf-8"))
            live_artifacts = raw_manifest.get("artifacts", [])
            sample_slug = str(live_artifacts[0]["source_slug"]) if live_artifacts else None

            destination = root / "restored"
            commands: list[list[str]] = []
            real_run = subprocess.run

            def offline_run(command: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
                commands.append([str(part) for part in command])
                return real_run(command, *args, **kwargs)

            with patch.object(restore_wiki.subprocess, "run", side_effect=offline_run):
                restore_wiki.restore_backup_archive(archive, destination)
            exact_pairs = ["wiki/_state/raw-artifacts.json", "wiki/index.md", "wiki/domain.md"]
            if sample_slug is not None:
                exact_pairs.append(f"wiki/sources/{sample_slug}.md")
            results.record(
                "valid-restore-is-byte-and-mode-exact-and-passes-deterministic-checks",
                all((destination / path).read_bytes() == (REPO_ROOT / path).read_bytes() for path in exact_pairs)
                and all(
                    stat.S_IMODE((destination / path).stat().st_mode)
                    == stat.S_IMODE((REPO_ROOT / path).stat().st_mode)
                    for path in (
                        "README.md",
                        "LICENSE",
                        "_tools/capture_gate.py",
                        "_tools/hooks/pre-commit",
                        "_tools/wiki_eval.py",
                    )
                )
                and all(
                    stat.S_IMODE((destination / path).stat().st_mode)
                    == stat.S_IMODE((REPO_ROOT / path).stat().st_mode)
                    for path in ("_tools", "_meta", "wiki", ".github")
                )
                and stat.S_IMODE(destination.stat().st_mode) == stat.S_IMODE(REPO_ROOT.stat().st_mode)
                and (destination / ".git").exists() == (REPO_ROOT / ".git").exists()
                and any(
                    Path(command[1]).name == "render_wiki_wrappers.py"
                    and "--repo-root" in command
                    for command in commands
                    if len(command) > 1
                )
                and all(
                    "git" not in Path(command[0]).name and "rclone" not in Path(command[0]).name
                    for command in commands
                ),
                repr(commands),
            )

            if sample_slug is not None:
                closure = resolve_restored_source_closure(destination, sample_slug)
                closure_ok = (
                    closure.source_path == f"wiki/sources/{sample_slug}.md"
                    and bool(closure.files)
                    and all(
                        (destination / member.path).read_bytes() == (REPO_ROOT / member.path).read_bytes()
                        for member in closure.files
                    )
                )
            else:
                # Clean template corpus has 0 live raw artifacts: verify full raw-source closure
                # round-trip on a seeded clone of the restored repository.
                seeded = root / "seeded-source"
                shutil.copytree(destination, seeded)
                raw_rel = "raw/documents/export-source.txt"
                raw_bytes = b"synthetic private raw source bytes\n"
                write(seeded / raw_rel, raw_bytes.decode("utf-8"))
                write(
                    seeded / "wiki/sources/export-source.md",
                    "---\n"
                    "title: Export Source\n"
                    "type: source\n"
                    "created: 2026-08-22\n"
                    "updated: 2026-08-22\n"
                    f"sources: [{raw_rel}]\n"
                    "source_type: notes\n"
                    "tags: [export]\n"
                    "confidence: high\n"
                    "---\n\n"
                    "Synthetic export source.\n",
                )
                write(
                    seeded / "wiki/index.md",
                    (seeded / "wiki/index.md").read_text(encoding="utf-8")
                    + "\n## sources/\n\n| File | Summary |\n|---|---|\n"
                    "| [export-source.md](sources/export-source.md) | Synthetic source |\n",
                )
                seeded_manifest = {
                    "schema_version": 1,
                    "artifacts": [
                        {
                            "source_slug": "export-source",
                            "captured_at": "2026-08-22",
                            "files": [
                                {
                                    "path": raw_rel,
                                    "size": len(raw_bytes),
                                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                }
                            ],
                        }
                    ],
                }
                write(
                    seeded / "wiki/_state/raw-artifacts.json",
                    json.dumps(seeded_manifest, sort_keys=True, separators=(",", ":")) + "\n",
                )
                seeded_zip = root / "seeded-backup.zip"
                export_wiki.build_zip(seeded, seeded_zip, export_wiki.export_files(seeded))
                seeded_restored = root / "seeded-restored"
                restore_wiki.restore_backup_archive(seeded_zip, seeded_restored)
                closure = resolve_restored_source_closure(seeded_restored, "export-source")
                closure_ok = (
                    closure.source_path == "wiki/sources/export-source.md"
                    and len(closure.files) == 1
                    and (seeded_restored / closure.files[0].path).read_bytes() == raw_bytes
                )
            results.record(
                "restore-preserves-raw-source-citation-closure",
                closure_ok,
            )

            def _manifest_with_member(base_manifest: dict[str, object], rel_path: str, payload: bytes) -> dict[str, object]:
                updated = dict(base_manifest)
                updated["members"] = [
                    (
                        {**member, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
                        if isinstance(member, dict) and member.get("path") == rel_path
                        else member
                    )
                    for member in base_manifest["members"]  # type: ignore[index]
                ]
                return updated

            # Validate staged schema-vocabularies and entity-catalog check directly on the already-restored tree!
            assert manifest is not None
            vocabularies_path = destination / "_meta/schema-vocabularies.json"
            orig_vocab = vocabularies_path.read_bytes()
            vocabularies = json.loads(orig_vocab.decode("utf-8"))
            vocabularies["source_types"] = []
            broken_vocab_bytes = json.dumps(vocabularies).encode("utf-8")
            vocabularies_path.write_bytes(broken_vocab_bytes)
            broken_vocab_errors = restore_wiki.verify_restored_wiki_tree(
                destination,
                _manifest_with_member(manifest, "_meta/schema-vocabularies.json", broken_vocab_bytes),
            )
            vocabularies_path.write_bytes(orig_vocab)
            results.record(
                "restore-validates-schema-vocabularies-against-staged-tree",
                any("schema vocabulary" in err for err in broken_vocab_errors),
                repr(broken_vocab_errors),
            )

            catalog_path = destination / "_meta/entity-catalog.json"
            orig_cat = catalog_path.read_bytes()
            broken_cat_bytes = b'{"invalid": true}'
            catalog_path.write_bytes(broken_cat_bytes)
            broken_cat_errors = restore_wiki.verify_restored_wiki_tree(
                destination,
                _manifest_with_member(manifest, "_meta/entity-catalog.json", broken_cat_bytes),
            )
            catalog_path.write_bytes(orig_cat)
            results.record(
                "restore-validates-entity-catalog-against-staged-tree",
                any("entity catalog" in err for err in broken_cat_errors),
                repr(broken_cat_errors),
            )

            # Verify backup & restore of a derived wiki with a custom domain entity folder
            # (not in the host 4-type template catalog) passes lint --restored-tree.
            custom_wiki = root / "custom-domain-wiki"
            shutil.copytree(destination, custom_wiki)
            custom_cat = json.loads((custom_wiki / "_meta/entity-catalog.json").read_text(encoding="utf-8"))
            custom_cat["types"].append(
                {
                    "folder": "projects",
                    "type": "project",
                    "purpose": "Bounded work with a concrete output.",
                    "review_date": "optional",
                    "authority_freshness": "contextual",
                    "verification": "when-authority-requires",
                }
            )
            write(
                custom_wiki / "_meta/entity-catalog.json",
                json.dumps(custom_cat, indent=2) + "\n",
            )
            write(
                custom_wiki / "AGENTS.md",
                (custom_wiki / "AGENTS.md").read_text(encoding="utf-8").replace(
                    "analyses, concepts, decisions, sources",
                    "analyses, concepts, decisions, projects, sources",
                    1,
                ),
            )
            write(
                custom_wiki / "_meta/schema.md",
                (custom_wiki / "_meta/schema.md").read_text(encoding="utf-8")
                .replace(
                    "| **Source** | `wiki/sources/`",
                    "| **Project** | `wiki/projects/` | Bounded work with a concrete output. | optional | contextual | when-authority-requires |\n"
                    "| **Source** | `wiki/sources/`",
                    1,
                )
                .replace(
                    "type: analysis | concept | decision | source",
                    "type: analysis | concept | decision | project | source",
                    1,
                ),
            )
            write(
                custom_wiki / "wiki/projects/launch.md",
                "---\n"
                "title: Launch\n"
                "type: project\n"
                "created: 2026-12-11\n"
                "updated: 2026-12-11\n"
                'sources: ["experience: restore eval"]\n'
                "tags: [project]\n"
                "confidence: medium\n"
                "agent_use_cases:\n"
                "  - Track custom domain project\n"
                "---\n\n"
                "Custom domain project page.\n\n"
                "## Open questions / gaps\n\n"
                "- None.\n",
            )
            write(
                custom_wiki / "wiki/index.md",
                (custom_wiki / "wiki/index.md").read_text(encoding="utf-8")
                + "\n## projects/\n\n| File | Summary |\n|---|---|\n"
                "| [launch.md](projects/launch.md) | Custom domain project |\n",
            )
            custom_zip = root / "custom-domain-backup.zip"
            export_wiki.build_zip(custom_wiki, custom_zip, export_wiki.export_files(custom_wiki))
            custom_restored = root / "custom-domain-restored"
            restore_wiki.restore_backup_archive(custom_zip, custom_restored)
            results.record(
                "restore-supports-custom-domain-entity-catalog",
                (custom_restored / "wiki/projects/launch.md").is_file()
                and (custom_restored / "_meta/entity-catalog.json").is_file(),
            )


if __name__ == "__main__":
    args, remaining = parser().parse_known_args()
    PROFILE = args.profile
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)
