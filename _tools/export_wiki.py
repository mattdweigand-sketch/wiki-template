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
    DuplicateJsonKeyError,
    DurableFileError,
    SHA256_RE,
    fsync_directory,
    is_strict_int,
    load_strict_json_text,
    require_safe_parent,
    stable_lock,
)
from wiki_backup_receipt import DEFAULT_BACKUP_RECEIPT_PATH, BackupReceiptError, record_verified_backup

REQUIRED_FILES = frozenset({".gitignore", "AGENTS.md", "LICENSE", "README.md"})
REQUIRED_PREFIXES = (
    ".agents/skills/", ".github/workflows/", ".git/", "_meta/", "_tools/",
    "deliverables/", "raw/", "wiki/", "wiki/_archive/", "wiki/_state/", "workflows/",
)
RAW_MANIFEST_REPO_PATH = "wiki/_state/raw-artifacts.json"
BACKUP_MANIFEST_NAME = "BACKUP-MANIFEST.json"
BACKUP_MANIFEST_SCHEMA_VERSION = 3
BACKUP_MANIFEST_FIELDS = frozenset({"schema_version", "created_at", "members", "directories", "raw_artifact_manifest_sha256"})
BACKUP_MEMBER_FIELDS = frozenset({"path", "size", "sha256", "mode"})
BACKUP_DIRECTORY_FIELDS = frozenset({"path", "mode"})
EXPORT_ZIP_NAME = "wiki-export.zip"
EXPORT_ZIP_REPO_PATH = "tmp/wiki-export.zip"
EXPORT_LOCK_REPO_PATH = "tmp/.wiki-export.zip.lock"
EXPORT_CANDIDATE_RE = re.compile(r"tmp/\.wiki-export\.zip\.[0-9a-f]{32}\.tmp\Z")
STAT_CACHE_TMP_RE = re.compile(r"\.git/\.wiki-raw-stat-cache\.json\.[0-9a-f]+\.tmp\Z")
RCLONE_REMOTE_RE = re.compile(r"[A-Za-z0-9_.-]+\Z")
ALREADY_COMPRESSED_EXTS = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".heic", ".webp", ".gif", ".mp4", ".mov",
    ".m4a", ".mp3", ".zip", ".gz", ".bz2", ".xz", ".7z", ".docx", ".xlsx", ".pptx",
})


@dataclass(frozen=True)
class VerifiedArchive:
    byte_count: int
    content_sha256: str
    content_md5: str = ""
    file_sig: tuple[int, ...] | None = None


@dataclass(frozen=True)
class VerifiedUpload:
    byte_count: int
    content_sha256: str
    file_sig: tuple[int, ...] | None = None


def _runtime_path(relative: str) -> bool:
    return (
        relative in {EXPORT_ZIP_REPO_PATH, EXPORT_LOCK_REPO_PATH, ".git/wiki-raw-stat-cache.json"}
        or bool(EXPORT_CANDIDATE_RE.fullmatch(relative))
        or bool(STAT_CACHE_TMP_RE.fullmatch(relative))
    )


def _entry_sig(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _inventory(repo_root: Path, output: Path) -> tuple[dict[str, os.stat_result], dict[str, os.stat_result]]:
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
            rel = path.relative_to(repo_root).as_posix()
            try:
                info = path.lstat()
            except FileNotFoundError:
                if _runtime_path(rel) or entry.name == "__pycache__":
                    continue
                raise
            if stat.S_ISLNK(info.st_mode):
                raise DurableFileError(f"tree contains symlink: {rel}")
            if stat.S_ISDIR(info.st_mode) and entry.name == "__pycache__":
                continue
            if _runtime_path(rel) or path == output:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise DurableFileError(f"runtime path must be a single-link regular file: {rel}")
                continue
            if stat.S_ISDIR(info.st_mode):
                directories[rel] = info
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                files[rel] = info
            else:
                raise DurableFileError(f"tree contains special entry: {rel}")
    return dict(sorted(files.items())), dict(sorted(directories.items()))


def export_files(repo_root: Path, output: Path | None = None) -> list[Path]:
    root = repo_root.resolve()
    out = Path(os.path.abspath(output)) if output is not None else root / EXPORT_ZIP_REPO_PATH
    files, _ = _inventory(root, out)
    return [root / rel for rel in files]


def zip_path(repo_root: Path, output_dir: str = "tmp") -> Path:
    return repo_root / output_dir / EXPORT_ZIP_NAME


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"


def _stream_source(path: Path, before: os.stat_result, dest: BinaryIO) -> tuple[int, str]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or _entry_sig(opened) != _entry_sig(before):
            raise DurableFileError(f"source changed while opening: {path}")
        count = 0
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1024 * 1024):
            view = memoryview(chunk)
            while view:
                written = dest.write(view)
                if written is None or written <= 0:
                    raise DurableFileError("zero-progress ZIP member write")
                view = view[written:]
            count += len(chunk)
            digest.update(chunk)
        if (
            count != before.st_size
            or _entry_sig(os.fstat(fd)) != _entry_sig(before)
            or _entry_sig(path.lstat()) != _entry_sig(before)
        ):
            raise DurableFileError(f"source changed while reading: {path}")
        return count, digest.hexdigest()
    finally:
        os.close(fd)


def _hash_stream(stream: BinaryIO) -> tuple[int, str, str]:
    stream.seek(0)
    sha256, md5, size = hashlib.sha256(), hashlib.md5(), 0
    while chunk := stream.read(1024 * 1024):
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
        prior_sig = _entry_sig(prior_info)

    candidate = output.parent / f".{output.name}.{secrets.token_hex(16)}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(candidate, flags, 0o600)
    installed = False
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w+b", closefd=False) as stream:
            members = []
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rel, info in inventory.items():
                    ext = PurePosixPath(rel).suffix.lower()
                    ctype = zipfile.ZIP_STORED if ext in ALREADY_COMPRESSED_EXTS else zipfile.ZIP_DEFLATED
                    zinfo = zipfile.ZipInfo(rel)
                    zinfo.compress_type = ctype
                    zinfo.external_attr = (stat.S_IFREG | stat.S_IMODE(info.st_mode)) << 16
                    with zf.open(zinfo, "w", force_zip64=True) as dest:
                        size, digest = _stream_source(root / rel, info, dest)
                    members.append({"path": rel, "size": size, "sha256": digest, "mode": stat.S_IMODE(info.st_mode)})
                manifest_obj = {
                    "schema_version": BACKUP_MANIFEST_SCHEMA_VERSION,
                    "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                    "members": members,
                    "directories": [{"path": p, "mode": stat.S_IMODE(i.st_mode)} for p, i in directories.items()],
                    "raw_artifact_manifest_sha256": next(
                        (m["sha256"] for m in members if m["path"] == RAW_MANIFEST_REPO_PATH), None
                    ),
                }
                minfo = zipfile.ZipInfo(BACKUP_MANIFEST_NAME)
                minfo.compress_type = zipfile.ZIP_DEFLATED
                minfo.external_attr = 0o100600 << 16
                zf.writestr(minfo, _canonical_json_bytes(manifest_obj))
            stream.flush()
            os.fsync(fd)
            manifest, errors = verify_backup_archive(stream)
            if manifest is None or errors:
                raise DurableFileError("candidate verification failed: " + "; ".join(errors))
            size, content_sha256, content_md5 = _hash_stream(stream)

        cur_files, cur_dirs = _inventory(root, output)
        if (
            {k: _entry_sig(v) for k, v in cur_files.items()} != {k: _entry_sig(v) for k, v in inventory.items()}
            or {k: (v.st_dev, v.st_ino, v.st_mode) for k, v in cur_dirs.items()}
            != {k: (v.st_dev, v.st_ino, v.st_mode) for k, v in directories.items()}
        ):
            raise DurableFileError("source tree changed before publication")

        try:
            now_sig: tuple[int, ...] | None = _entry_sig(output.lstat())
        except FileNotFoundError:
            now_sig = None
        if now_sig != prior_sig:
            raise DurableFileError("destination changed before publication")

        os.replace(candidate, output)
        installed = True
        fsync_directory(output.parent)
        return VerifiedArchive(size, content_sha256, content_md5, _entry_sig(output.lstat()))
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
    name_set = set(names)
    errors = [f"archive does not contain {req}" for req in sorted(REQUIRED_FILES) if req not in name_set]
    errors.extend(f"archive does not contain {pre}" for pre in REQUIRED_PREFIXES if not any(n.startswith(pre) for n in names))
    return errors


def _safe_member_name(name: object) -> bool:
    if not isinstance(name, str) or not name or name.endswith("/") or "\\" in name or "\x00" in name or re.match(r"^[A-Za-z]:", name):
        return False
    p = PurePosixPath(name)
    return not p.is_absolute() and p.as_posix() == name and all(part not in {"", ".", ".."} for part in p.parts)


def verify_backup_archive(output: Path | BinaryIO) -> tuple[dict[str, object] | None, list[str]]:
    """Verify v3 archive safety plus exact member paths, bytes, and permission modes."""
    errors: list[str] = []
    try:
        if hasattr(output, "seek"):
            output.seek(0)  # type: ignore[union-attr]
        with zipfile.ZipFile(output) as zf:
            infos = zf.infolist()
            names = [i.filename for i in infos]
            by_name = {i.filename: i for i in infos}
            if len(names) != len(set(names)):
                errors.append("archive contains duplicate member names")
            if EXPORT_ZIP_REPO_PATH in names:
                errors.append(f"archive contains nested output path: {EXPORT_ZIP_REPO_PATH}")
            if unsafe := [n for n in names if not _safe_member_name(n)]:
                errors.append(f"archive contains unsafe member names: {unsafe}")
            if len({n.casefold() for n in names}) != len(names):
                errors.append("archive contains case-colliding member names")
            for info in infos:
                mode = (info.external_attr >> 16) & 0xFFFF
                if info.flag_bits & 0x1:
                    errors.append(f"archive member is encrypted: {info.filename}")
                if (mode & 0o170000) not in {0, 0o100000}:
                    errors.append(f"archive contains symlink or special member: {info.filename}")
            if names.count(BACKUP_MANIFEST_NAME) != 1:
                return None, [*errors, "archive must contain exactly one BACKUP-MANIFEST.json"]
            manifest_bytes = zf.read(BACKUP_MANIFEST_NAME)
            try:
                manifest = load_strict_json_text(manifest_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, DuplicateJsonKeyError) as exc:
                return None, [*errors, f"backup manifest is invalid JSON: {exc}"]
            if not isinstance(manifest, dict):
                return None, [*errors, "backup manifest must be an object"]
            if manifest_bytes != _canonical_json_bytes(manifest):
                errors.append("backup manifest is not canonical JSON")
            if not is_strict_int(manifest.get("schema_version")) or manifest.get("schema_version") != BACKUP_MANIFEST_SCHEMA_VERSION:
                return None, [*errors, f"backup manifest schema_version must be integer {BACKUP_MANIFEST_SCHEMA_VERSION}"]
            if set(manifest) != BACKUP_MANIFEST_FIELDS:
                return None, [*errors, "backup manifest has missing or unknown fields"]
            created_at = manifest["created_at"]
            try:
                if not isinstance(created_at, str):
                    raise ValueError
                datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            except ValueError:
                errors.append("backup manifest created_at must be ISO-8601 parseable")
            members = manifest["members"]
            if not isinstance(members, list):
                return None, [*errors, "backup manifest members must be a list"]

            member_paths: list[str] = []
            for idx, m in enumerate(members):
                if not isinstance(m, dict) or set(m) != BACKUP_MEMBER_FIELDS:
                    errors.append(f"backup manifest members[{idx}] has invalid fields")
                    continue
                path, size, digest, pmode = m["path"], m["size"], m["sha256"], m["mode"]
                if not _safe_member_name(path) or path == BACKUP_MANIFEST_NAME:
                    errors.append(f"backup manifest members[{idx}].path is unsafe")
                    continue
                member_paths.append(path)
                if not is_strict_int(size) or size < 0:  # type: ignore[operator]
                    errors.append(f"backup manifest members[{idx}].size is invalid")
                if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                    errors.append(f"backup manifest members[{idx}].sha256 is invalid")
                if not is_strict_int(pmode) or not 0 <= pmode <= 0o7777:  # type: ignore[operator]
                    errors.append(f"backup manifest members[{idx}].mode is invalid")
                elif path in by_name and pmode != stat.S_IMODE((by_name[path].external_attr >> 16) & 0xFFFF):
                    errors.append(f"archive member mode does not match manifest: {path}")
                if path in by_name:
                    count, md = 0, hashlib.sha256()
                    with zf.open(path) as ms:
                        while chunk := ms.read(1024 * 1024):
                            count += len(chunk)
                            md.update(chunk)
                    if count != size or md.hexdigest() != digest:
                        errors.append(f"archive member does not match manifest: {path}")
            if member_paths != sorted(set(member_paths)):
                errors.append("backup manifest member paths must be sorted and unique")
            if sorted(n for n in names if n != BACKUP_MANIFEST_NAME) != member_paths:
                errors.append("archive member set does not match backup manifest")

            dirs = manifest["directories"]
            if not isinstance(dirs, list):
                return None, [*errors, "backup manifest directories must be a list"]
            dir_paths: list[str] = []
            for idx, d in enumerate(dirs):
                if not isinstance(d, dict) or set(d) != BACKUP_DIRECTORY_FIELDS:
                    errors.append(f"backup manifest directories[{idx}] has invalid fields")
                    continue
                dp, dm = d["path"], d["mode"]
                if dp != "." and not _safe_member_name(dp):
                    errors.append(f"backup manifest directories[{idx}].path is unsafe")
                    continue
                dir_paths.append(dp)
                if not is_strict_int(dm) or not 0 <= dm <= 0o7777:  # type: ignore[operator]
                    errors.append(f"backup manifest directories[{idx}].mode is invalid")
            if dir_paths != sorted(set(dir_paths)):
                errors.append("backup manifest directory paths must be sorted and unique")

            raw_sha = manifest["raw_artifact_manifest_sha256"]
            if raw_sha is not None and (not isinstance(raw_sha, str) or not SHA256_RE.fullmatch(raw_sha)):
                errors.append("raw_artifact_manifest_sha256 must be null or lowercase SHA-256")
            raw_member = next((m for m in members if isinstance(m, dict) and m.get("path") == RAW_MANIFEST_REPO_PATH), None)
            if raw_sha != (raw_member.get("sha256") if raw_member is not None else None):
                errors.append("raw artifact manifest hash does not match its member")
    except (OSError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        return None, [f"cannot verify backup archive: {exc}"]
    return (manifest if not errors else None), errors


def parse_rclone_target(target: str) -> tuple[str, str] | None:
    if ":" not in target:
        return None
    remote, remote_path = target.split(":", 1)
    remote, remote_path = remote.strip(), remote_path.strip()
    if not remote or not remote_path or not RCLONE_REMOTE_RE.fullmatch(remote):
        return None
    return remote, remote_path


def rclone_remote_name(target: str) -> str | None:
    parsed = parse_rclone_target(target)
    return parsed[0] if parsed is not None else None


def _run_rclone(rclone_bin: str, args: list[str]) -> tuple[bool, str, list[str]]:
    try:
        proc = subprocess.run([rclone_bin, *args], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False, "", [f"{rclone_bin!r} was not found; install rclone before upload"]
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        return False, proc.stdout, [f"{rclone_bin} {' '.join(args)} failed: {detail}"]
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
    ok, stdout, errors = _run_rclone(rclone_bin, ["listremotes"])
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


def _parse_single_token(stdout: str, label: str) -> tuple[str | None, list[str]]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        return None, [f"expected one remote {label} line, got {len(lines)}"]
    return lines[0].split(maxsplit=1)[0], []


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
        before_sig = _entry_sig(info)
        if verified_archive.file_sig == before_sig and verified_archive.content_md5 and info.st_size == verified_archive.byte_count:
            expected_md5 = verified_archive.content_md5
        else:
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

    ok, _, errors = _run_rclone(rclone_bin, ["copyto", str(output), target])
    if not ok:
        return None, errors
    ok, stdout, errors = _run_rclone(rclone_bin, ["lsl", target])
    if not ok:
        return None, errors
    tok, errs = _parse_single_token(stdout, "listing")
    if errs or tok is None:
        return None, errs
    try:
        remote_size = int(tok)
    except ValueError:
        return None, [f"remote listing did not start with a byte count: {tok}"]
    if remote_size != verified_archive.byte_count:
        return None, [f"remote size {remote_size} did not match local size {verified_archive.byte_count}"]

    ok, stdout, errors = _run_rclone(rclone_bin, ["md5sum", target])
    if not ok:
        return None, errors
    tok, errs = _parse_single_token(stdout, "md5sum")
    if errs or tok is None:
        return None, errs
    remote_md5 = tok.lower()
    if len(remote_md5) != 32 or any(c not in "0123456789abcdef" for c in remote_md5):
        return None, [f"remote md5sum did not start with an MD5 hash: {tok}"]
    if remote_md5 != expected_md5:
        return None, [f"remote md5 {remote_md5} did not match local md5 {expected_md5}"]
    try:
        if _entry_sig(output.lstat()) != before_sig:
            return None, ["local archive changed during remote verification"]
    except OSError as exc:
        return None, [f"local archive changed during remote verification: {exc}"]
    return VerifiedUpload(verified_archive.byte_count, verified_archive.content_sha256, before_sig), []


def _validate_receipt_destination(repo_root: Path, receipt_path: Path) -> None:
    for norm in (Path(os.path.abspath(receipt_path)), receipt_path.resolve()):
        try:
            rel = norm.relative_to(repo_root).as_posix()
        except ValueError:
            continue
        if _runtime_path(rel):
            raise ValueError("--receipt-path must differ from the export archive path and reserved runtime paths")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build and verify a complete private wiki backup.")
    p.add_argument("--repo-root", default=".", help="Repository root to export.")
    p.add_argument("--dry-run", action="store_true", help="Count files without writing the zip.")
    p.add_argument("--skip-upload", action="store_true", help="Build and verify locally without rclone upload.")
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
    p.add_argument("--rclone-bin", default="rclone", help="rclone executable used for private remote backup.")
    p.add_argument("--receipt-path", type=Path, default=DEFAULT_BACKUP_RECEIPT_PATH)
    args = p.parse_args(argv)
    if args.init_rclone_drive and (args.skip_upload or not args.upload_target):
        print("Error: --init-rclone-drive requires --upload-target without --skip-upload.", file=sys.stderr)
        return 2
    if args.upload_target and not args.skip_upload:
        remote = rclone_remote_name(args.upload_target)
        if remote is None:
            print("Error: --upload-target must be an rclone path like remote:path/file.zip.", file=sys.stderr)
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
        receipt_path = args.receipt_path if args.receipt_path.is_absolute() else repo_root / args.receipt_path
        _validate_receipt_destination(repo_root, receipt_path)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}.", file=sys.stderr)
        return 2
    try:
        if args.dry_run:
            files = export_files(repo_root, output)
            errors = validate_names([f.relative_to(repo_root).as_posix() for f in files])
            print(f"Export dry run: {len(files)} file(s) would be written to {output}")
            print("Required export coverage: " + ("yes" if not errors else "no"))
            if args.upload_target and not args.skip_upload:
                print(f"Private backup target (dry run only): {args.upload_target}")
            for err in errors:
                print(f"- {err}")
            return 0 if not errors else 1
        _ensure_output_directory(output)
        with stable_lock(repo_root / EXPORT_LOCK_REPO_PATH):
            files = export_files(repo_root, output)
            if errors := validate_names([f.relative_to(repo_root).as_posix() for f in files]):
                raise DurableFileError("required export coverage failed: " + "; ".join(errors))
            for entry in os.scandir(output.parent):
                rel = (output.parent / entry.name).relative_to(repo_root).as_posix()
                if EXPORT_CANDIDATE_RE.fullmatch(rel):
                    print(f"Stale candidate retained and excluded: {output.parent / entry.name}", file=sys.stderr)
            verified = build_zip(repo_root, output, files)
            print(f"Wiki export created: {output}\nFiles included: {len(files)}\nSize bytes: {verified.byte_count}")
            if args.upload_target and not args.skip_upload:
                target = args.upload_target
                proof, errors = upload_rclone(
                    output, target, args.rclone_bin, verified_archive=verified,
                    init_drive_remote=args.init_rclone_drive,
                )
                if proof is None:
                    print("Private off-device backup copy failed; remote replacement may have happened:")
                    for err in errors:
                        print(f"- {err}")
                    print(f"Local zip remains: {output}")
                    return 1
                print(f"Private off-device backup verified: {target}")
                try:
                    receipt = record_verified_backup(
                        output, target, receipt_path,
                        verified_content_sha256=proof.content_sha256,
                        verified_byte_count=proof.byte_count,
                        verified_sig=proof.file_sig,
                    )
                except (BackupReceiptError, OSError) as exc:
                    print(f"Verified backup receipt failed: {exc}", file=sys.stderr)
                    return 1
                print(f"Backup receipt updated: {receipt_path}\nVerified at: {receipt.verified_at}")
            return 0
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f"Wiki export refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
