#!/usr/bin/env python3
"""Verify or restore an exact v3 wiki backup into an absent directory."""

from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

from _durable_files import fsync_directory
from _repo_paths import registry_relpath
from check_document_reachability import document_reachability_problems
from export_wiki import verify_backup_archive
from render_wiki_wrappers import ContractError, render_all
from wiki_registries import (
    CatalogError,
    SchemaVocabularyError,
    load_entity_catalog,
    load_wiki_schema_vocabularies,
)


class RestoreError(RuntimeError):
    """A backup could not be restored safely and exactly."""


def _install_directory_exclusive(source: Path, destination: Path) -> None:
    """Atomically rename a directory while refusing a concurrently created target."""
    lib = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin" and hasattr(lib, "renamex_np"):
        op = lib.renamex_np
        op.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        rc = op(src, dst, 0x00000004)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(lib, "renameat2"):
        op = lib.renameat2
        op.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rc = op(-100, src, -100, dst, 0x1)  # RENAME_NOREPLACE
    else:
        raise RestoreError("this platform lacks an atomic no-replace directory rename")
    if rc != 0:
        err = ctypes.get_errno()
        if err in {errno.EEXIST, errno.ENOTEMPTY}:
            raise RestoreError(f"restore destination appeared before install: {destination}")
        raise RestoreError(f"atomic restore install failed: {os.strerror(err)}")


def _walk_restored_tree(root: Path) -> tuple[list[str], list[str], list[str]]:
    """Single-pass walk returning (regular_files, directories, unsafe_entries)."""
    files: list[str] = []
    dirs: list[str] = ["."]
    unsafe: list[str] = []
    stack = [root]
    while stack:
        cur = stack.pop()
        for entry in os.scandir(cur):
            path = Path(entry.path)
            rel = path.relative_to(root).as_posix()
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                unsafe.append(f"restored tree contains unexpected symlink: {rel}")
            elif stat.S_ISDIR(info.st_mode):
                dirs.append(rel)
                stack.append(path)
            elif stat.S_ISREG(info.st_mode):
                files.append(rel)
            else:
                unsafe.append(f"restored tree contains special file: {rel}")
    return sorted(files), ["."] + sorted(d for d in dirs if d != "."), sorted(unsafe)


def verify_restored_wiki_tree(root: Path, manifest: dict[str, object]) -> list[str]:
    """Recheck restored bytes, modes, registries, Tier 1, ledger, wrappers, and reachability."""
    errors: list[str] = []
    if manifest.get("schema_version") != 3 or isinstance(manifest.get("schema_version"), bool):
        return ["exact restore requires backup manifest schema version 3"]
    # Run cheap registry checks first before hashing the entire restored tree.
    try:
        load_entity_catalog(root / registry_relpath("entity-catalog.json"))
    except CatalogError as exc:
        errors.append(f"restored entity catalog check failed: {exc}")
    try:
        load_wiki_schema_vocabularies(root / registry_relpath("schema-vocabularies.json"))
    except SchemaVocabularyError as exc:
        errors.append(f"restored schema vocabulary check failed: {exc}")
    if errors:
        return errors

    members = manifest.get("members")
    directories = manifest.get("directories")
    if not isinstance(members, list) or not isinstance(directories, list):
        return ["backup manifest members or directories are unavailable"]

    actual_files, actual_dirs, unsafe_entries = _walk_restored_tree(root)
    errors.extend(unsafe_entries)

    expected_paths: list[str] = []
    verified_raw: dict[str, tuple[int, str]] = {}
    for member in members:
        if not isinstance(member, dict) or not isinstance(member.get("path"), str):
            errors.append("backup manifest contains an invalid restored member")
            continue
        rel = member["path"]
        expected_paths.append(rel)
        path = root.joinpath(*rel.split("/"))
        try:
            info = path.lstat()
        except OSError:
            errors.append(f"restored member is missing or unsafe: {rel}")
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            errors.append(f"restored member is missing or unsafe: {rel}")
            continue
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if info.st_size != member.get("size") or digest != member.get("sha256"):
            errors.append(f"restored member does not match manifest: {rel}")
        if stat.S_IMODE(info.st_mode) != member.get("mode"):
            errors.append(f"restored member mode does not match manifest: {rel}")
        if rel.startswith("raw/"):
            verified_raw[rel] = (info.st_size, digest)
    if actual_files != expected_paths:
        errors.append("restored member set does not match manifest")

    expected_dirs: list[str] = []
    for directory in directories:
        if not isinstance(directory, dict) or not isinstance(directory.get("path"), str):
            errors.append("backup manifest contains an invalid restored directory")
            continue
        rel = directory["path"]
        expected_dirs.append(rel)
        path = root if rel == "." else root.joinpath(*rel.split("/"))
        try:
            info = path.lstat()
        except OSError:
            errors.append(f"restored directory is missing or unsafe: {rel}")
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            errors.append(f"restored directory is missing or unsafe: {rel}")
        elif stat.S_IMODE(info.st_mode) != directory.get("mode"):
            errors.append(f"restored directory mode does not match manifest: {rel}")
    if actual_dirs != expected_dirs:
        errors.append("restored directory set does not match manifest")
    if errors:
        return errors

    # Run trusted repository checks in-process (zero subprocess spawns or __pycache__ writes).
    import capture_ledger
    import lint

    old_cwd = Path.cwd()
    try:
        os.chdir(root)
        tier1_failures, _pages, _meta = lint.run_tier1_lint(
            provenance_view="restored", preverified_raw_digests=verified_raw
        )
    finally:
        os.chdir(old_cwd)
    if tier1_failures:
        errors.append(
            "restored Tier 1 check failed: "
            + "; ".join(f"[{k}] {rel}: {msg}" for k, rel, msg in tier1_failures[:5])
        )

    ledger_path = root / "wiki/_state/capture-runs.jsonl"
    ledger_problems = capture_ledger.validate_capture_ledger_file(ledger_path, repo_root=root)
    if ledger_problems:
        errors.append("restored capture ledger check failed: " + "; ".join(ledger_problems[:5]))

    try:
        wrapper_problems = render_all(root, check=True)
    except ContractError as exc:
        wrapper_problems = [str(exc)]
    if wrapper_problems:
        errors.append("restored wrapper parity check failed: " + "; ".join(wrapper_problems[:5]))

    errors.extend(
        f"restored document reachability check failed: {p}" for p in document_reachability_problems(root)
    )
    return errors


def _rmtree_writable(root: Path) -> None:
    stack = [root]
    while stack:
        cur = stack.pop()
        if cur.is_symlink():
            continue
        os.chmod(cur, 0o700)
        for entry in cur.iterdir():
            if not entry.is_symlink() and entry.is_dir():
                stack.append(entry)
    shutil.rmtree(root)


def restore_backup_archive(archive: Path, destination: Path) -> None:
    """Verify, stage, reverify, and atomically install one absent restore tree."""
    archive = archive.resolve(strict=True)
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise RestoreError(f"restore destination must be absent: {destination}")
    parent = destination.parent
    if not parent.is_dir() or parent.is_symlink():
        raise RestoreError(f"restore destination parent must be an existing real directory: {parent}")
    destination = parent.resolve(strict=True) / destination.name
    manifest, errors = verify_backup_archive(archive)
    if manifest is None:
        raise RestoreError("backup verification failed: " + "; ".join(errors))
    if manifest.get("schema_version") != 3:
        raise RestoreError("exact restore requires backup manifest schema version 3")

    staged = Path(tempfile.mkdtemp(prefix=f".{destination.name}.restore-", dir=parent))
    try:
        with zipfile.ZipFile(archive) as zf:
            members = manifest["members"]
            directories = manifest["directories"]
            assert isinstance(members, list) and isinstance(directories, list)
            for d in directories:
                target_dir = staged if d["path"] == "." else staged.joinpath(*d["path"].split("/"))
                target_dir.mkdir(parents=True, exist_ok=True)
            for m in members:
                rel, pmode = m["path"], m["mode"]
                target = staged.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(target, flags, pmode)
                try:
                    os.fchmod(fd, pmode)
                    with zf.open(rel, "r") as src, os.fdopen(fd, "wb", closefd=False) as out:
                        shutil.copyfileobj(src, out, length=1024 * 1024)
                        out.flush()
                        os.fsync(fd)
                finally:
                    os.close(fd)
            for d in sorted(directories, key=lambda x: 0 if x["path"] == "." else len(x["path"].split("/")), reverse=True):
                target_dir = staged if d["path"] == "." else staged.joinpath(*d["path"].split("/"))
                fsync_directory(target_dir)
                os.chmod(target_dir, d["mode"])
        if restored_errors := verify_restored_wiki_tree(staged, manifest):
            raise RestoreError("; ".join(restored_errors))
        _install_directory_exclusive(staged, destination)
        fsync_directory(parent)
    except Exception:
        if staged.exists():
            _rmtree_writable(staged)
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify or restore an exact wiki backup.")
    sub = ap.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify", help="Verify archive safety and exact members.")
    v.add_argument("archive", type=Path)
    r = sub.add_parser("restore", help="Restore into an absent destination directory.")
    r.add_argument("archive", type=Path)
    r.add_argument("destination", type=Path)
    args = ap.parse_args(argv)
    try:
        if args.command == "verify":
            manifest, errors = verify_backup_archive(args.archive)
            if manifest is None:
                raise RestoreError("; ".join(errors))
            print(f"Backup verified: {args.archive}\nMembers: {len(manifest['members'])}")
            return 0
        restore_backup_archive(args.archive, args.destination)
        print(f"Wiki restored: {args.destination}")
        return 0
    except (OSError, RestoreError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f"Restore failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
