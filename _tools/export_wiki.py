#!/usr/bin/env python3
"""Build and verify a complete private backup of one local wiki tree."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from _durable_files import (
    DurableFileError,
    fsync_directory,
    require_safe_parent,
    stable_lock,
)
from _strict_json import DuplicateJsonKeyError, reject_duplicate_json_keys
from wiki_backup_receipt import (
    DEFAULT_BACKUP_RECEIPT_PATH,
    BackupReceiptError,
    record_verified_backup,
)


REQUIRED_FILES = {
    ".gitignore",
    "AGENTS.md",
    "LICENSE",
    "README.md",
}
REQUIRED_PREFIXES = (
    ".agents/skills/",
    ".github/workflows/",
    ".git/",
    "_meta/",
    "_tools/",
    "deliverables/",
    "raw/",
    "wiki/",
    "wiki/_archive/",
    "wiki/_state/",
    "workflows/",
)
BACKUP_MANIFEST_NAME = "BACKUP-MANIFEST.json"
BACKUP_MANIFEST_FIELDS = {
    "schema_version", "created_at", "members", "raw_artifact_manifest_sha256",
}
BACKUP_MANIFEST_FIELDS_V3 = BACKUP_MANIFEST_FIELDS | {"directories"}
BACKUP_MANIFEST_SCHEMA_VERSION = 3
SUPPORTED_BACKUP_MANIFEST_SCHEMA_VERSIONS = frozenset({1, 2, 3})
BACKUP_MEMBER_FIELDS_V1 = {"path", "size", "sha256"}
BACKUP_MEMBER_FIELDS_V2 = {"path", "size", "sha256", "mode"}
BACKUP_DIRECTORY_FIELDS_V3 = {"path", "mode"}
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
EXPORT_ZIP_NAME = "wiki-export.zip"
EXPORT_ZIP_REPO_PATH = "tmp/wiki-export.zip"
EXPORT_LOCK_REPO_PATH = "tmp/.wiki-export.zip.lock"
EXPORT_CANDIDATE_RE = re.compile(r"tmp/\.wiki-export\.zip\.[0-9a-f]{32}\.tmp\Z")
RCLONE_REMOTE_RE = re.compile(r"[A-Za-z0-9_.-]+\Z")


@dataclass(frozen=True)
class VerifiedArchive:
    """Byte count and digests of the verified installed archive."""

    byte_count: int
    content_sha256: str
    content_md5: str = ""


@dataclass(frozen=True)
class VerifiedUpload:
    byte_count: int
    content_sha256: str


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Build and verify a complete private wiki backup.")
    p.add_argument("--repo-root", default=".", help="Repository root to export.")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="List how many files would be exported without writing the zip.",
    )
    p.add_argument(
        "--skip-upload",
        action="store_true",
        help="Build and verify locally without uploading via rclone.",
    )
    p.add_argument(
        "--upload-target",
        help=(
            "Optional private rclone backup destination for the verified zip, "
            "for example gdrive:wiki-exports/wiki-export.zip. Local-only when omitted."
        ),
    )
    p.add_argument(
        "--init-rclone-drive",
        metavar="REMOTE",
        help=(
            "Create this rclone Google Drive remote if missing before copying the "
            "private backup. Requires --upload-target using the same remote."
        ),
    )
    p.add_argument(
        "--rclone-bin",
        default="rclone",
        help="rclone executable used for private remote backup.",
    )
    p.add_argument(
        "--receipt-path",
        type=Path,
        default=DEFAULT_BACKUP_RECEIPT_PATH,
        help="Local gitignored receipt updated only after remote copy verifies.",
    )
    return p


def _runtime_path(relative: str) -> bool:
    return relative in {EXPORT_ZIP_REPO_PATH, EXPORT_LOCK_REPO_PATH} or bool(
        EXPORT_CANDIDATE_RE.fullmatch(relative)
    )


def _entry_signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory_signature(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_mode


def _inventory(
    repo_root: Path, output: Path
) -> tuple[dict[str, os.stat_result], dict[str, os.stat_result]]:
    root_info = repo_root.lstat()
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise DurableFileError(f"repository root is not a real directory: {repo_root}")
    files: dict[str, os.stat_result] = {}
    directories = {".": root_info}
    pending = [repo_root]
    while pending:
        parent = pending.pop()
        for entry in sorted(os.scandir(parent), key=lambda e: e.name):
            path = parent / entry.name
            relative = path.relative_to(repo_root).as_posix()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise DurableFileError(f"tree contains symlink: {relative}")
            if _runtime_path(relative) or path == output:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise DurableFileError(
                        f"runtime path must be a single-link regular file: {relative}"
                    )
                continue
            if stat.S_ISDIR(info.st_mode):
                directories[relative] = info
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                files[relative] = info
            else:
                raise DurableFileError(f"tree contains special entry: {relative}")
    return dict(sorted(files.items())), dict(sorted(directories.items()))


def export_files(repo_root: Path, output: Path | None = None) -> list[Path]:
    """Inventory regular files without following links or reading runtime files."""
    root = repo_root.resolve()
    out = Path(os.path.abspath(output)) if output is not None else root / EXPORT_ZIP_REPO_PATH
    files, _ = _inventory(root, out)
    return [root / relative for relative in files]


def zip_path(repo_root: Path, output_dir: str = "tmp") -> Path:
    return repo_root / output_dir / EXPORT_ZIP_NAME


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"


def _stream_source(
    path: Path, before: os.stat_result, destination: BinaryIO
) -> tuple[int, str]:
    """Stream one verified regular file into the ZIP member without whole-file buffering."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or _entry_signature(opened) != _entry_signature(before):
            raise DurableFileError(f"source changed while opening: {path}")
        count = 0
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                written = destination.write(view)
                if written is None or written <= 0:
                    raise DurableFileError("zero-progress ZIP member write")
                view = view[written:]
            count += len(chunk)
            digest.update(chunk)
        current = path.lstat()
        if (
            count != before.st_size
            or _entry_signature(os.fstat(fd)) != _entry_signature(before)
            or _entry_signature(current) != _entry_signature(before)
        ):
            raise DurableFileError(f"source changed while reading: {path}")
        return count, digest.hexdigest()
    finally:
        os.close(fd)


def _manifest(
    members: list[dict[str, object]], directories: dict[str, os.stat_result]
) -> dict[str, object]:
    return {
        "schema_version": BACKUP_MANIFEST_SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "members": members,
        "directories": [
            {"path": path, "mode": stat.S_IMODE(info.st_mode)}
            for path, info in directories.items()
        ],
        "raw_artifact_manifest_sha256": next(
            (
                m["sha256"]
                for m in members
                if m["path"] in {"wiki/_state/raw-artifacts.json", "scripts/raw-artifacts.json"}
            ),
            None,
        ),
    }


def _hash_stream(stream: BinaryIO) -> tuple[int, str, str]:
    stream.seek(0)
    sha256, md5, size = hashlib.sha256(), hashlib.md5(), 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        sha256.update(chunk)
        md5.update(chunk)
    return size, sha256.hexdigest(), md5.hexdigest()


def _ensure_output_directory(output: Path) -> None:
    parent = output.parent
    if not parent.exists() and not parent.is_symlink():
        parent.mkdir(mode=0o700, exist_ok=True)
        fsync_directory(parent.parent)
    require_safe_parent(output)


def build_zip(repo_root: Path, output: Path, files: list[Path]) -> VerifiedArchive:
    """Stream, verify once, and atomically publish a candidate archive."""
    root = repo_root.resolve()
    output = Path(os.path.abspath(output))
    _ensure_output_directory(output)
    inventory, directories = _inventory(root, output)
    if {Path(os.path.abspath(p)).relative_to(root).as_posix() for p in files} != set(inventory):
        raise DurableFileError("source membership changed after inventory")

    try:
        prior_info = output.lstat()
    except FileNotFoundError:
        prior_sig = None
    else:
        if stat.S_ISLNK(prior_info.st_mode) or not stat.S_ISREG(prior_info.st_mode) or prior_info.st_nlink != 1:
            raise DurableFileError(f"existing archive is not a single-link regular file: {output}")
        prior_sig = _entry_signature(prior_info)

    candidate = output.parent / f".{output.name}.{secrets.token_hex(16)}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(candidate, flags, 0o600)
    installed = False
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w+b", closefd=False) as stream:
            members = []
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for relative, info in inventory.items():
                    member_info = zipfile.ZipInfo(relative)
                    member_info.compress_type = zipfile.ZIP_DEFLATED
                    member_info.external_attr = (stat.S_IFREG | stat.S_IMODE(info.st_mode)) << 16
                    with zf.open(member_info, "w", force_zip64=True) as destination:
                        size, digest = _stream_source(root / relative, info, destination)
                    members.append(
                        {"path": relative, "size": size, "sha256": digest, "mode": stat.S_IMODE(info.st_mode)}
                    )
                manifest_info = zipfile.ZipInfo(BACKUP_MANIFEST_NAME)
                manifest_info.compress_type = zipfile.ZIP_DEFLATED
                manifest_info.external_attr = 0o100600 << 16
                zf.writestr(manifest_info, _canonical_json_bytes(_manifest(members, directories)))
            stream.flush()
            os.fsync(fd)
            manifest, errors = verify_backup_archive(stream)
            if manifest is None or errors:
                raise DurableFileError("candidate verification failed: " + "; ".join(errors))
            size, content_sha256, content_md5 = _hash_stream(stream)

        current_files, current_dirs = _inventory(root, output)
        if (
            {k: _entry_signature(v) for k, v in current_files.items()}
            != {k: _entry_signature(v) for k, v in inventory.items()}
            or {k: _directory_signature(v) for k, v in current_dirs.items()}
            != {k: _directory_signature(v) for k, v in directories.items()}
        ):
            raise DurableFileError("source tree changed before publication")

        try:
            now_prior = output.lstat()
        except FileNotFoundError:
            now_sig = None
        else:
            now_sig = _entry_signature(now_prior)
        if now_sig != prior_sig:
            raise DurableFileError("destination changed before publication")

        os.replace(candidate, output)
        installed = True
        fsync_directory(output.parent)
        return VerifiedArchive(size, content_sha256, content_md5)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        phase = "new archive may be installed" if installed else "previous archive preserved by this export"
        raise DurableFileError(f"export failed ({phase}): {exc}") from exc
    finally:
        os.close(fd)
        if not installed:
            try:
                os.unlink(candidate)
            except OSError:
                pass


def validate_names(names: list[str]) -> list[str]:
    errors: list[str] = []
    name_set = set(names)
    for required in sorted(REQUIRED_FILES):
        if required not in name_set:
            errors.append(f"archive does not contain {required}")
    for prefix in REQUIRED_PREFIXES:
        if not any(name.startswith(prefix) for name in names):
            errors.append(f"archive does not contain {prefix}")
    return errors


def _safe_backup_member_name(name: object) -> bool:
    if (
        not isinstance(name, str)
        or not name
        or name.endswith("/")
        or "\\" in name
        or "\x00" in name
        or re.match(r"^[A-Za-z]:", name)
    ):
        return False
    path = PurePosixPath(name)
    return (
        not path.is_absolute()
        and path.as_posix() == name
        and all(part not in {"", ".", ".."} for part in path.parts)
    )


def verify_backup_archive(output: Path | BinaryIO) -> tuple[dict[str, object] | None, list[str]]:
    """Verify archive safety plus exact member paths, bytes, and permission modes."""
    errors: list[str] = []
    try:
        if isinstance(output, BinaryIO) or hasattr(output, "seek"):
            output.seek(0)  # type: ignore[union-attr]
        with zipfile.ZipFile(output) as zf:
            infos = zf.infolist()
            names = [info.filename for info in infos]
            infos_by_name = {info.filename: info for info in infos}
            if len(names) != len(set(names)):
                errors.append("archive contains duplicate member names")
            if EXPORT_ZIP_REPO_PATH in names:
                errors.append(f"archive contains nested output path: {EXPORT_ZIP_REPO_PATH}")
            unsafe = [name for name in names if not _safe_backup_member_name(name)]
            if unsafe:
                errors.append(f"archive contains unsafe member names: {unsafe}")
            casefolded = [name.casefold() for name in names]
            if len(casefolded) != len(set(casefolded)):
                errors.append("archive contains case-colliding member names")
            for info in infos:
                mode = (info.external_attr >> 16) & 0xFFFF
                file_type = mode & 0o170000
                if info.flag_bits & 0x1:
                    errors.append(f"archive member is encrypted: {info.filename}")
                if file_type not in {0, 0o100000}:
                    errors.append(f"archive contains symlink or special member: {info.filename}")
            if names.count(BACKUP_MANIFEST_NAME) != 1:
                errors.append("archive must contain exactly one BACKUP-MANIFEST.json")
                return None, errors
            manifest_bytes = zf.read(BACKUP_MANIFEST_NAME)
            try:
                manifest = json.loads(
                    manifest_bytes.decode("utf-8"),
                    object_pairs_hook=reject_duplicate_json_keys,
                )
            except (UnicodeDecodeError, json.JSONDecodeError, DuplicateJsonKeyError) as exc:
                return None, [*errors, f"backup manifest is invalid JSON: {exc}"]
            if not isinstance(manifest, dict):
                errors.append("backup manifest must be an object")
                return None, errors
            if manifest_bytes != _canonical_json_bytes(manifest):
                errors.append("backup manifest is not canonical JSON")
            schema_version = manifest.get("schema_version")
            if (
                not isinstance(schema_version, int)
                or isinstance(schema_version, bool)
                or schema_version not in SUPPORTED_BACKUP_MANIFEST_SCHEMA_VERSIONS
            ):
                errors.append("backup manifest schema_version must be a supported integer")
                return None, errors
            expected_manifest_fields = (
                BACKUP_MANIFEST_FIELDS_V3 if schema_version == 3 else BACKUP_MANIFEST_FIELDS
            )
            if set(manifest) != expected_manifest_fields:
                errors.append("backup manifest has missing or unknown fields")
                return None, errors
            member_fields = (
                BACKUP_MEMBER_FIELDS_V2 if schema_version in {2, 3} else BACKUP_MEMBER_FIELDS_V1
            )
            created_at = manifest.get("created_at")
            if not isinstance(created_at, str):
                errors.append("backup manifest created_at must be a string")
            else:
                try:
                    datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                except ValueError:
                    errors.append("backup manifest created_at must be ISO-8601 parseable")
            members = manifest.get("members")
            if not isinstance(members, list):
                errors.append("backup manifest members must be a list")
                return None, errors
            member_paths: list[str] = []
            for index, member in enumerate(members):
                if not isinstance(member, dict) or set(member) != member_fields:
                    errors.append(f"backup manifest members[{index}] has invalid fields")
                    continue
                path = member.get("path")
                size = member.get("size")
                digest = member.get("sha256")
                permission_mode = member.get("mode")
                if not _safe_backup_member_name(path) or path == BACKUP_MANIFEST_NAME:
                    errors.append(f"backup manifest members[{index}].path is unsafe")
                    continue
                member_paths.append(path)
                if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                    errors.append(f"backup manifest members[{index}].size is invalid")
                if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                    errors.append(f"backup manifest members[{index}].sha256 is invalid")
                if schema_version in {2, 3}:
                    if (
                        not isinstance(permission_mode, int)
                        or isinstance(permission_mode, bool)
                        or not 0 <= permission_mode <= 0o7777
                    ):
                        errors.append(f"backup manifest members[{index}].mode is invalid")
                    elif path in infos_by_name:
                        archived_mode = stat.S_IMODE(
                            (infos_by_name[path].external_attr >> 16) & 0xFFFF
                        )
                        if permission_mode != archived_mode:
                            errors.append(f"archive member mode does not match manifest: {path}")
                if path in infos_by_name:
                    count = 0
                    member_digest = hashlib.sha256()
                    with zf.open(path) as member_stream:
                        for chunk in iter(lambda: member_stream.read(1024 * 1024), b""):
                            count += len(chunk)
                            member_digest.update(chunk)
                    if count != size or member_digest.hexdigest() != digest:
                        errors.append(f"archive member does not match manifest: {path}")
            if member_paths != sorted(set(member_paths)):
                errors.append("backup manifest member paths must be sorted and unique")
            archive_members = sorted(name for name in names if name != BACKUP_MANIFEST_NAME)
            if archive_members != member_paths:
                errors.append("archive member set does not match backup manifest")
            if schema_version == 3:
                directories = manifest.get("directories")
                if not isinstance(directories, list):
                    errors.append("backup manifest directories must be a list")
                    return None, errors
                directory_paths: list[str] = []
                for index, directory in enumerate(directories):
                    if not isinstance(directory, dict) or set(directory) != BACKUP_DIRECTORY_FIELDS_V3:
                        errors.append(f"backup manifest directories[{index}] has invalid fields")
                        continue
                    path = directory.get("path")
                    permission_mode = directory.get("mode")
                    if path != "." and not _safe_backup_member_name(path):
                        errors.append(f"backup manifest directories[{index}].path is unsafe")
                        continue
                    directory_paths.append(path)
                    if (
                        not isinstance(permission_mode, int)
                        or isinstance(permission_mode, bool)
                        or not 0 <= permission_mode <= 0o7777
                    ):
                        errors.append(f"backup manifest directories[{index}].mode is invalid")
                if directory_paths != sorted(set(directory_paths)):
                    errors.append("backup manifest directory paths must be sorted and unique")
            raw_sha = manifest.get("raw_artifact_manifest_sha256")
            if raw_sha is not None and (
                not isinstance(raw_sha, str) or not SHA256_RE.fullmatch(raw_sha)
            ):
                errors.append("raw_artifact_manifest_sha256 must be null or lowercase SHA-256")
            canonical_raw = next(
                (
                    m
                    for m in members
                    if isinstance(m, dict)
                    and m.get("path") == "wiki/_state/raw-artifacts.json"
                ),
                None,
            )
            legacy_raw = next(
                (
                    m
                    for m in members
                    if isinstance(m, dict)
                    and m.get("path") == "scripts/raw-artifacts.json"
                ),
                None,
            )
            if canonical_raw is not None and legacy_raw is not None:
                errors.append(
                    "archive must not contain both wiki/_state/raw-artifacts.json and legacy scripts/raw-artifacts.json"
                )
            if (
                "_meta/raw-buckets.json" in member_paths
                and "scripts/raw-buckets.json" in member_paths
            ):
                errors.append(
                    "archive must not contain both _meta/raw-buckets.json and legacy scripts/raw-buckets.json"
                )
            raw_member = canonical_raw if canonical_raw is not None else legacy_raw
            expected_raw_sha = raw_member.get("sha256") if raw_member is not None else None
            if raw_sha != expected_raw_sha:
                errors.append("raw artifact manifest hash does not match its member")
    except (OSError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        return None, [f"cannot verify backup archive: {exc}"]
    return (manifest if not errors else None), errors


def parse_rclone_target(target: str) -> tuple[str, str] | None:
    if ":" not in target:
        return None
    remote, remote_path = target.split(":", 1)
    remote = remote.strip()
    remote_path = remote_path.strip()
    if not remote or not remote_path or not RCLONE_REMOTE_RE.fullmatch(remote):
        return None
    return remote, remote_path


def rclone_remote_name(target: str) -> str | None:
    parsed = parse_rclone_target(target)
    return parsed[0] if parsed is not None else None


def run_rclone(rclone_bin: str, args: list[str]) -> tuple[bool, str, list[str]]:
    cmd = [rclone_bin, *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False, "", [f"{rclone_bin!r} was not found; install rclone before upload"]
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        return False, proc.stdout, [f"{' '.join(cmd)} failed: {detail}"]
    return True, proc.stdout, []


def run_rclone_interactive(rclone_bin: str, args: list[str]) -> tuple[bool, list[str]]:
    cmd = [rclone_bin, *args]
    try:
        proc = subprocess.run(cmd, check=False)
    except FileNotFoundError:
        return False, [f"{rclone_bin!r} was not found; install rclone before upload"]
    if proc.returncode != 0:
        return False, [f"{' '.join(cmd)} failed with exit {proc.returncode}"]
    return True, []


def list_rclone_remotes(rclone_bin: str) -> tuple[set[str] | None, list[str]]:
    ok, stdout, errors = run_rclone(rclone_bin, ["listremotes"])
    if not ok:
        return None, errors
    return {line.strip().rstrip(":") for line in stdout.splitlines() if line.strip()}, []


def ensure_google_drive_remote(remote: str, rclone_bin: str) -> tuple[bool, list[str]]:
    remotes, errors = list_rclone_remotes(rclone_bin)
    if remotes is None:
        return False, errors
    if remote in remotes:
        return True, []
    print(f"rclone remote {remote!r} was not found; starting Google Drive auth.", flush=True)
    print(
        "Follow the browser or terminal prompts from rclone. Credentials stay "
        "in your local rclone config, not in this repo.",
        flush=True,
    )
    ok, errors = run_rclone_interactive(
        rclone_bin, ["config", "create", remote, "drive", "config_is_local=true"]
    )
    if not ok:
        return False, errors
    remotes, errors = list_rclone_remotes(rclone_bin)
    if remotes is None:
        return False, errors
    if remote not in remotes:
        return False, [f"rclone remote {remote!r} was not created"]
    return True, []


def parse_rclone_lsl_size(stdout: str) -> tuple[int | None, list[str]]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        return None, [f"expected one remote listing line, got {len(lines)}"]
    try:
        return int(lines[0].split(maxsplit=1)[0]), []
    except ValueError:
        return None, [f"remote listing did not start with a byte count: {lines[0]}"]


def parse_rclone_md5(stdout: str) -> tuple[str | None, list[str]]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        return None, [f"expected one remote md5sum line, got {len(lines)}"]
    value = lines[0].split(maxsplit=1)[0].lower()
    if len(value) != 32 or any(char not in "0123456789abcdef" for char in value):
        return None, [f"remote md5sum did not start with an MD5 hash: {lines[0]}"]
    return value, []


def upload_rclone(
    output: Path,
    target: str,
    rclone_bin: str = "rclone",
    *,
    verified_archive: VerifiedArchive,
    init_drive_remote: str | None = None,
) -> tuple[VerifiedUpload | None, list[str]]:
    remote = rclone_remote_name(target)
    if remote is None:
        return None, ["--upload-target must be an rclone path like remote:path/file.zip"]
    if init_drive_remote and init_drive_remote != remote:
        return None, [
            f"--init-rclone-drive {init_drive_remote!r} does not match "
            f"--upload-target remote {remote!r}"
        ]
    try:
        info = output.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None, [f"archive is not a single-link regular file: {output}"]
        before_sig = _entry_signature(info)
        with output.open("rb") as f:
            size, sha256, expected_md5 = _hash_stream(f)
        if (size, sha256) != (verified_archive.byte_count, verified_archive.content_sha256):
            return None, ["local archive differs from installed verification proof"]
    except FileNotFoundError:
        return None, [f"{output} was not created"]
    except OSError as exc:
        return None, [f"cannot verify local archive before upload: {exc}"]

    if init_drive_remote:
        ok, errors = ensure_google_drive_remote(init_drive_remote, rclone_bin)
        if not ok:
            return None, errors

    ok, _, errors = run_rclone(rclone_bin, ["copyto", str(output), target])
    if not ok:
        return None, errors
    ok, stdout, errors = run_rclone(rclone_bin, ["lsl", target])
    if not ok:
        return None, errors
    remote_size, parse_errors = parse_rclone_lsl_size(stdout)
    if parse_errors:
        return None, parse_errors
    if remote_size != verified_archive.byte_count:
        return None, [
            f"remote size {remote_size} did not match local size {verified_archive.byte_count}"
        ]
    ok, stdout, errors = run_rclone(rclone_bin, ["md5sum", target])
    if not ok:
        return None, errors
    remote_md5, parse_errors = parse_rclone_md5(stdout)
    if parse_errors:
        return None, parse_errors
    if remote_md5 != expected_md5:
        return None, [f"remote md5 {remote_md5} did not match local md5 {expected_md5}"]
    try:
        after_info = output.lstat()
    except OSError as exc:
        return None, [f"local archive changed during remote verification: {exc}"]
    if _entry_signature(after_info) != before_sig:
        return None, ["local archive changed during remote verification"]
    return VerifiedUpload(verified_archive.byte_count, verified_archive.content_sha256), []


def _validate_receipt_destination(repo_root: Path, receipt_path: Path) -> None:
    for normalized in (Path(os.path.abspath(receipt_path)), receipt_path.resolve()):
        try:
            relative = normalized.relative_to(repo_root).as_posix()
        except ValueError:
            continue
        if _runtime_path(relative):
            raise ValueError(
                "--receipt-path must differ from the export archive path and reserved runtime paths"
            )


def _complete_export(
    repo_root: Path, output: Path, receipt_path: Path, args: argparse.Namespace
) -> int:
    files = export_files(repo_root, output)
    errors = validate_names([path.relative_to(repo_root).as_posix() for path in files])
    if errors:
        raise DurableFileError("required export coverage failed: " + "; ".join(errors))
    for entry in os.scandir(output.parent):
        candidate_rel = (output.parent / entry.name).relative_to(repo_root).as_posix()
        if EXPORT_CANDIDATE_RE.fullmatch(candidate_rel):
            print(f"Stale candidate retained and excluded: {output.parent / entry.name}", file=sys.stderr)
    verified_archive = build_zip(repo_root, output, files)
    print(f"Wiki export created: {output}")
    print(f"Files included: {len(files)}")
    print(f"Size bytes: {verified_archive.byte_count}")
    if args.upload_target and not args.skip_upload:
        target = args.upload_target
        proof, errors = upload_rclone(
            output,
            target,
            args.rclone_bin,
            verified_archive=verified_archive,
            init_drive_remote=args.init_rclone_drive,
        )
        if proof is None:
            print("Private off-device backup copy failed; remote replacement may have happened:")
            for error in errors:
                print(f"- {error}")
            print(f"Local zip remains: {output}")
            return 1
        print(f"Private off-device backup verified: {target}")
        try:
            receipt = record_verified_backup(
                output,
                target,
                receipt_path,
                verified_content_sha256=proof.content_sha256,
                verified_byte_count=proof.byte_count,
            )
        except (BackupReceiptError, OSError) as exc:
            print(f"Verified backup receipt failed: {exc}", file=sys.stderr)
            return 1
        print(f"Backup receipt updated: {receipt_path}")
        print(f"Verified at: {receipt.verified_at}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.init_rclone_drive and (args.skip_upload or not args.upload_target):
        print("Error: --init-rclone-drive requires --upload-target without --skip-upload.", file=sys.stderr)
        return 2
    if args.upload_target and not args.skip_upload:
        remote = rclone_remote_name(args.upload_target)
        if remote is None:
            print(
                "Error: --upload-target must be an rclone path like remote:path/file.zip.",
                file=sys.stderr,
            )
            return 2
        if args.init_rclone_drive and args.init_rclone_drive != remote:
            print(
                f"Error: --init-rclone-drive {args.init_rclone_drive!r} does not "
                f"match --upload-target remote {remote!r}.",
                file=sys.stderr,
            )
            return 2
    try:
        repo_root = Path(args.repo_root).resolve()
        output = zip_path(repo_root, "tmp")
        receipt_path = args.receipt_path
        if not receipt_path.is_absolute():
            receipt_path = repo_root / receipt_path
        _validate_receipt_destination(repo_root, receipt_path)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}.", file=sys.stderr)
        return 2
    try:
        if args.dry_run:
            files = export_files(repo_root, output)
            errors = validate_names([path.relative_to(repo_root).as_posix() for path in files])
            print(f"Export dry run: {len(files)} file(s) would be written to {output}")
            print("Required export coverage: " + ("yes" if not errors else "no"))
            if args.upload_target and not args.skip_upload:
                print(f"Private backup target (dry run only): {args.upload_target}")
            for error in errors:
                print(f"- {error}")
            return 0 if not errors else 1
        _ensure_output_directory(output)
        with stable_lock(repo_root / EXPORT_LOCK_REPO_PATH):
            return _complete_export(repo_root, output, receipt_path, args)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f"Wiki export refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
