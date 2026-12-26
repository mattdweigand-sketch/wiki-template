#!/usr/bin/env python3
"""Export, verify, restore, and track private off-device backups of the wiki."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import IO, Any

from _fs import SHA256_RE, atomic_write_bytes, is_strict_int, load_json, sha256_bytes, sha256_file, validate_repo_path
from lint import run_tier1_lint
from wiki_provenance import is_forbidden_tracked_raw, load_manifest_raw_paths, validate_live_provenance

BACKUP_MANIFEST_NAME = "BACKUP-MANIFEST.json"
MANIFEST_SCHEMA_VERSION = 4
SUPPORTED_SCHEMA_VERSIONS = frozenset({3, 4})
EXPORT_ZIP_REL = "tmp/wiki-export.zip"
RAW_MANIFEST_REPO_PATH = "wiki/_state/raw-artifacts.json"
DEFAULT_RECEIPT_REL = Path("tmp/backup-receipt.json")
REQUIRED_FILES = frozenset({".gitignore", "AGENTS.md", "README.md"})
REQUIRED_PREFIXES = (
    ".agents/skills/", ".github/workflows/", ".git/", "_meta/", "_tools/",
    "deliverables/", "raw/", "wiki/", "wiki/_archive/", "wiki/_state/", "workflows/",
)
SKIP_DIRS = frozenset({"__pycache__", ".mypy_cache", ".ruff_cache"})
SKIP_COMPRESS_EXTS = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".heic", ".webp", ".gif", ".mp4", ".mov",
    ".m4a", ".mp3", ".zip", ".gz", ".bz2", ".xz", ".7z", ".docx", ".xlsx", ".pptx",
})
RCLONE_REMOTE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


class BackupError(RuntimeError):
    """Backup export, upload, verification, or restore failed."""


@dataclass(frozen=True)
class BackupReceipt:
    schema_version: int
    verified_at: str
    content_sha256: str
    byte_count: int
    destination: str
    raw_artifact_manifest_sha256: str | None = None
    git_head: str | None = None
    raw_count: int | None = None
    deliverables_count: int | None = None


@dataclass(frozen=True)
class ExportSnapshot:
    output: Path
    count_or_bytes: int
    sha256: str
    md5: str
    raw_count: int
    deliverables_count: int
    raw_artifact_manifest_sha256: str | None
    git_head: str | None


def parse_rclone_target(target: str) -> tuple[str, str] | None:
    if ":" not in target:
        return None
    remote, remote_path = target.split(":", 1)
    remote, remote_path = remote.strip(), remote_path.strip()
    if not remote or not remote_path or not RCLONE_REMOTE_RE.fullmatch(remote):
        return None
    return remote, remote_path


def _inventory(repo_root: Path, output: Path) -> tuple[list[tuple[str, Path]], list[tuple[str, int]]]:
    out_abs = output.resolve()
    files: list[tuple[str, Path]] = []
    dirs: list[tuple[str, int]] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        cur = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            dp = cur / d
            rel = dp.relative_to(repo_root).as_posix()
            if dp.is_symlink():
                raise BackupError(f"tree contains symlink: {rel}")
            if rel != "tmp" and (rel.startswith("raw/") or d not in SKIP_DIRS):
                dirs.append((rel, stat.S_IMODE(dp.lstat().st_mode) & 0o777))
                kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            p = cur / name
            rel = p.relative_to(repo_root).as_posix()
            if p.is_symlink():
                raise BackupError(f"tree contains symlink: {rel}")
            if p.resolve() == out_abs:
                continue
            if rel.startswith(("raw/", "deliverables/")) and name.casefold() == ".ds_store":
                continue
            if not p.is_file():
                raise BackupError(f"tree contains special file: {rel}")
            files.append((rel, p))
    return sorted(files), sorted(dirs)


def _is_placeholder_member(prefix: str, name: str) -> bool:
    low_base = PurePosixPath(name).name.casefold()
    if low_base in {".gitkeep", ".ds_store"}:
        return True
    if prefix == "raw/" and name.casefold() == "raw/readme.md":
        return True
    return prefix == "deliverables/" and name == "deliverables/_index.md"


def _check_coverage(names: list[str], *, require_raw_content: bool = False) -> list[str]:
    name_set = set(names)
    errs = [f"archive missing {req}" for req in sorted(REQUIRED_FILES) if req not in name_set]
    for pre in REQUIRED_PREFIXES:
        if pre == "raw/" and require_raw_content:
            has_content = any(n.startswith(pre) and not _is_placeholder_member(pre, n) for n in names)
        else:
            has_content = any(n.startswith(pre) for n in names)
        if not has_content:
            errs.append(f"archive missing {pre}")
    return errs


def _content_counts(names: list[str]) -> tuple[int, int]:
    raw_count = sum(1 for n in names if n.startswith("raw/") and not _is_placeholder_member("raw/", n))
    deliv_count = sum(1 for n in names if n.startswith("deliverables/") and not _is_placeholder_member("deliverables/", n))
    return raw_count, deliv_count


def _validate_structure(zf: zipfile.ZipFile) -> tuple[dict[str, Any], list[str], set[str]]:
    errors: list[str] = []
    infos = zf.infolist()
    names = [i.filename for i in infos]
    name_set = set(names)
    if len(names) != len(name_set):
        errors.append("duplicate archive member names")
    if len({n.casefold() for n in names}) != len(names):
        errors.append("archive contains case-colliding member names")
    for info in infos:
        try:
            validate_repo_path(info.filename)
        except ValueError:
            errors.append(f"unsafe archive member path: {info.filename!r}")
        if ((info.external_attr >> 16) & 0o170000) not in {0, 0o100000}:
            errors.append(f"symlink or special member not allowed: {info.filename}")
    if names.count(BACKUP_MANIFEST_NAME) != 1:
        return {}, [*errors, f"missing {BACKUP_MANIFEST_NAME}"], name_set
    manifest = json.loads(zf.read(BACKUP_MANIFEST_NAME).decode("utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("members"), list):
        return {}, [*errors, "manifest must be a JSON object with members list"], name_set
    sv = manifest.get("schema_version")
    if not is_strict_int(sv) or sv not in SUPPORTED_SCHEMA_VERSIONS:
        errors.append(f"unsupported manifest schema_version: {sv!r}")
    require_raw = False
    if RAW_MANIFEST_REPO_PATH in name_set:
        try:
            raw_mf = json.loads(zf.read(RAW_MANIFEST_REPO_PATH).decode("utf-8"))
            require_raw = isinstance(raw_mf, dict) and bool(raw_mf.get("artifacts"))
        except (KeyError, ValueError, UnicodeDecodeError):
            pass
    errors.extend(_check_coverage([n for n in names if n != BACKUP_MANIFEST_NAME], require_raw_content=require_raw))

    expected: list[str] = []
    for idx, m in enumerate(manifest["members"]):
        if (
            not isinstance(m, dict)
            or not isinstance(m.get("path"), str)
            or not is_strict_int(m.get("size"))
            or m["size"] < 0
            or not isinstance(m.get("sha256"), str)
            or not SHA256_RE.fullmatch(m["sha256"])
        ):
            errors.append(f"members[{idx}] has invalid path/size/sha256")
            continue
        if "mode" in m and (not is_strict_int(m["mode"]) or not 0 <= m["mode"] <= 0o777):
            errors.append(f"members[{idx}] has invalid mode: {m['mode']!r}")
        expected.append(m["path"])
        if m["path"] not in name_set:
            errors.append(f"member missing from archive: {m['path']}")
    if sorted(n for n in names if n != BACKUP_MANIFEST_NAME) != sorted(expected):
        errors.append("archive members do not match manifest")

    if (dirs := manifest.get("directories")) is not None:
        if not isinstance(dirs, list):
            errors.append("manifest directories must be a list")
        else:
            for idx, d in enumerate(dirs):
                if not isinstance(d, dict) or not isinstance(d.get("path"), str):
                    errors.append(f"directories[{idx}] must be an object with path")
                    continue
                if d["path"] != ".":
                    try:
                        validate_repo_path(d["path"])
                    except ValueError:
                        errors.append(f"unsafe directory path: {d['path']!r}")
                if "mode" in d and (not is_strict_int(d["mode"]) or not 0 <= d["mode"] <= 0o777):
                    errors.append(f"directories[{idx}] has invalid mode: {d['mode']!r}")
    return manifest, errors, name_set


def _stream_sha256(src: IO[bytes], dst: IO[bytes] | None = None) -> tuple[int, str]:
    digest, size = hashlib.sha256(), 0
    while chunk := src.read(1024 * 1024):
        if dst is not None:
            dst.write(chunk)
        digest.update(chunk)
        size += len(chunk)
    return size, digest.hexdigest()


def check_archive_integrity(archive: Path) -> tuple[dict[str, Any], list[str]]:
    """Inspect the ZIP and member digests without claiming the wiki can be restored."""
    try:
        with zipfile.ZipFile(archive) as zf:
            manifest, errors, name_set = _validate_structure(zf)
            for m in manifest.get("members", ()):
                if not isinstance(m, dict) or not isinstance(m.get("path"), str) or m["path"] not in name_set or not is_strict_int(m.get("size")) or not isinstance(m.get("sha256"), str):
                    continue
                with zf.open(m["path"]) as f:
                    if _stream_sha256(f) != (m["size"], m["sha256"]):
                        errors.append(f"member hash/size mismatch: {m['path']}")
            return manifest, errors
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        return {}, [f"cannot verify archive: {exc}"]


def verify_archive(archive: Path) -> tuple[dict[str, Any], list[str]]:
    """Require both intact bytes and a successful restore before reporting success."""
    manifest, errors = check_archive_integrity(archive)
    if not errors:
        try:
            with tempfile.TemporaryDirectory(prefix="wiki-verify-") as td:
                restore_archive(archive, Path(td) / "restored")
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
            errors.append(f"test restore failed: {exc}")
    return manifest, errors


def _build_export_snapshot(
    repo_root: Path,
    *,
    output: Path | None = None,
    dry_run: bool = False,
    shrink_receipt: Path | None = None,
) -> ExportSnapshot:
    root, out = repo_root.resolve(), (output or (repo_root.resolve() / EXPORT_ZIP_REL)).resolve()
    head_before = _git_head(root)
    items, dirs = _inventory(root, out)
    rel_names = [rel for rel, _ in items]
    require_raw = bool(load_manifest_raw_paths(root))
    if errs := _check_coverage(rel_names, require_raw_content=require_raw):
        raise BackupError("; ".join(errs))
    raw_count, deliv_count = _content_counts(rel_names)
    # Fail fast on disallowed files (.env, .DS_Store, etc.) and Tier-1 violations before writing/uploading
    t1 = run_tier1_lint(repo_root=root, provenance_view="live" if dry_run else "none")[0]
    if t1:
        raise BackupError("export Tier-1 lint failed: " + "; ".join(f"[{k}] {r}: {msg}" for k, r, msg in t1[:5]))
    if shrink_receipt is not None:
        _check_shrink_guard(shrink_receipt, raw_count, deliv_count)
    if dry_run:
        return ExportSnapshot(out, len(items), "", "", raw_count, deliv_count, None, head_before)

    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wiki-export.", suffix=".tmp", dir=out.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        os.close(fd)
        members: list[dict[str, Any]] = []
        verified_raw: dict[str, tuple[int, str]] = {}
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, src in items:
                zinfo = zipfile.ZipInfo(rel)
                zinfo.compress_type = zipfile.ZIP_STORED if PurePosixPath(rel).suffix.lower() in SKIP_COMPRESS_EXTS else zipfile.ZIP_DEFLATED
                mode = stat.S_IMODE(src.stat().st_mode) & 0o777
                zinfo.external_attr = (stat.S_IFREG | mode) << 16
                with src.open("rb") as f_in, zf.open(zinfo, "w", force_zip64=True) as f_out:
                    size, sha_hex = _stream_sha256(f_in, f_out)
                if is_forbidden_tracked_raw(rel):
                    verified_raw[rel] = (size, sha_hex)
                members.append({"path": rel, "size": size, "sha256": sha_hex, "mode": mode})
            raw_manifest_sha = next((m["sha256"] for m in members if m["path"] == RAW_MANIFEST_REPO_PATH), None)
            manifest = {
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "created_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "raw_artifact_manifest_sha256": raw_manifest_sha,
                "directories": [{"path": rel, "mode": mode} for rel, mode in dirs],
                "members": members,
            }
            zf.writestr(BACKUP_MANIFEST_NAME, json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")

        if prov_errs := validate_live_provenance(root, preverified_raw_digests=verified_raw):
            raise BackupError("raw provenance verification failed: " + "; ".join(prov_errs[:5]))
        if errs := verify_archive(tmp_path)[1]:
            raise BackupError("post-build verification failed: " + "; ".join(errs))
        head_after = _git_head(root)
        if head_before != head_after:
            raise BackupError("repository HEAD changed during export; rerun wiki-export")
        sha, md5, nbytes = hashlib.sha256(), hashlib.md5(), 0
        with tmp_path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                sha.update(chunk)
                md5.update(chunk)
                nbytes += len(chunk)
        os.replace(tmp_path, out)
        return ExportSnapshot(out, nbytes, sha.hexdigest(), md5.hexdigest(), raw_count, deliv_count, raw_manifest_sha, head_before)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def build_export(repo_root: Path, *, output: Path | None = None, dry_run: bool = False) -> tuple[Path, int, str, str]:
    snap = _build_export_snapshot(repo_root, output=output, dry_run=dry_run)
    return snap.output, snap.count_or_bytes, snap.sha256, snap.md5


def _run_rclone(rclone_bin: str, *args: str) -> str:
    try:
        proc = subprocess.run([rclone_bin, *args], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise BackupError(f"{rclone_bin!r} not found; install rclone before upload") from exc
    if proc.returncode != 0:
        raise BackupError(f"{rclone_bin} {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout.strip()


def ensure_google_drive_remote(remote: str, rclone_bin: str = "rclone") -> None:
    remotes = {line.split()[0].rstrip(":") for line in _run_rclone(rclone_bin, "listremotes").splitlines() if line.strip()}
    if remote in remotes:
        return
    print(f"rclone remote {remote!r} was not found; starting Google Drive auth.", flush=True)
    print("Credentials stay in your local rclone config, not in this repo.", flush=True)
    try:
        proc = subprocess.run([rclone_bin, "config", "create", remote, "drive", "config_is_local=true"], check=False)
    except FileNotFoundError as exc:
        raise BackupError(f"{rclone_bin!r} not found; install rclone before upload") from exc
    if proc.returncode != 0:
        raise BackupError(f"{rclone_bin} config create {remote} failed with exit {proc.returncode}")
    remotes = {line.split()[0].rstrip(":") for line in _run_rclone(rclone_bin, "listremotes").splitlines() if line.strip()}
    if remote not in remotes:
        raise BackupError(f"rclone remote {remote!r} was not created")


def _previous_backup_dir(target: str) -> str:
    parsed = parse_rclone_target(target)
    if parsed is None:
        raise BackupError("--upload-target must be an rclone path like remote:path/file.zip")
    remote, remote_path = parsed
    parent = PurePosixPath(remote_path.lstrip("/")).parent.as_posix()
    if parent in {"", ".", "/"}:
        return f"{remote}:backup-previous"
    return f"{remote}:{parent}-previous"


def verify_upload_destination(
    target: str,
    rclone_bin: str = "rclone",
    *,
    allowed_target: str | None = None,
    expected_drive_folder_id: str | None = None,
) -> None:
    """Optionally enforce an allowed destination and Google Drive root folder ID before upload."""
    parsed = parse_rclone_target(target)
    if parsed is None:
        raise BackupError("--upload-target must be an rclone path like remote:path/file.zip")
    if allowed_target and target != allowed_target:
        raise BackupError(
            f"refusing upload to {target!r}; only allowed destination {allowed_target!r} is permitted"
        )
    if not expected_drive_folder_id:
        return
    remote, remote_path = parsed
    path_parts = PurePosixPath(remote_path.lstrip("/")).parts
    if len(path_parts) < 2:
        raise BackupError("refusing upload: --expected-drive-folder-id requires a folder path like remote:folder/file.zip")
    folder_name = path_parts[0]
    remote_types: dict[str, str] = {}
    for line in _run_rclone(rclone_bin, "listremotes", "--long").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            remote_types[parts[0].rstrip(":")] = parts[1].strip().lower()
    if remote_types.get(remote) != "drive":
        raise BackupError(
            f"refusing upload: rclone remote {remote!r} must be type 'drive' "
            f"(observed {remote_types.get(remote)!r})"
        )
    try:
        entries = json.loads(_run_rclone(rclone_bin, "lsjson", f"{remote}:", "--dirs-only", "--max-depth", "1"))
    except ValueError as exc:
        raise BackupError(f"cannot parse rclone lsjson output for {remote}:") from exc
    if not isinstance(entries, list):
        raise BackupError(f"unexpected rclone lsjson payload for {remote}:")
    matched = [
        e for e in entries
        if isinstance(e, dict) and e.get("Name") == folder_name and e.get("IsDir") is True
    ]
    folder_ids = [str(e.get("ID", "")) for e in matched]
    if folder_ids != [expected_drive_folder_id]:
        raise BackupError(
            f"refusing upload: remote {remote!r} folder {folder_name!r} IDs {folder_ids!r} "
            f"must match expected Google Drive folder uniquely ({expected_drive_folder_id})"
        )


def upload_and_verify(
    archive: Path,
    target: str,
    expected_size: int,
    expected_md5: str,
    rclone_bin: str = "rclone",
    *,
    init_drive_remote: str | None = None,
    allowed_target: str | None = None,
    expected_drive_folder_id: str | None = None,
) -> None:
    parsed = parse_rclone_target(target)
    if parsed is None:
        raise BackupError("--upload-target must be an rclone path like remote:path/file.zip")
    remote = parsed[0]
    if init_drive_remote and init_drive_remote != remote:
        raise BackupError(f"--init-rclone-drive {init_drive_remote!r} does not match --upload-target remote {remote!r}")
    if allowed_target and target != allowed_target:
        raise BackupError(
            f"refusing upload to {target!r}; only allowed destination {allowed_target!r} is permitted"
        )
    if init_drive_remote:
        ensure_google_drive_remote(init_drive_remote, rclone_bin)
    verify_upload_destination(
        target, rclone_bin, allowed_target=allowed_target, expected_drive_folder_id=expected_drive_folder_id
    )
    prev_dir = _previous_backup_dir(target)
    _run_rclone(
        rclone_bin,
        "copyto",
        str(archive),
        target,
        "--backup-dir",
        prev_dir,
        "--suffix",
        "-previous",
        "--suffix-keep-extension",
    )
    sz = _run_rclone(rclone_bin, "lsl", target).splitlines()
    sz_parts = sz[0].split() if len(sz) == 1 else []
    try:
        remote_size = int(sz_parts[0])
    except (IndexError, ValueError) as exc:
        raise BackupError("remote size output was malformed") from exc
    if remote_size != expected_size:
        raise BackupError("remote size did not match local archive")
    md = _run_rclone(rclone_bin, "md5sum", target).splitlines()
    md_parts = md[0].split() if len(md) == 1 else []
    if not md_parts or md_parts[0].lower() != expected_md5:
        raise BackupError("remote MD5 did not match local archive")


def _git_head(repo_root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    head = proc.stdout.strip()
    return head if proc.returncode == 0 and head else None


def _commits_since(repo_root: Path, iso_utc: str) -> int:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-list", "--count", f"--since={iso_utc}", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return 0
    if proc.returncode != 0:
        return 0
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return 0


def write_receipt(
    receipt_path: Path,
    nbytes: int,
    content_sha256: str,
    destination: str,
    *,
    raw_artifact_manifest_sha256: str | None = None,
    git_head: str | None = None,
    raw_count: int | None = None,
    deliverables_count: int | None = None,
) -> BackupReceipt:
    receipt = BackupReceipt(
        1,
        datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        content_sha256,
        nbytes,
        "sha256:" + sha256_bytes(destination.encode("utf-8")),
        raw_artifact_manifest_sha256,
        git_head,
        raw_count,
        deliverables_count,
    )
    payload = {k: v for k, v in asdict(receipt).items() if v is not None}
    atomic_write_bytes(receipt_path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"), mode=0o600)
    return receipt


def _git_is_dirty(repo_root: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _live_content_counts(repo_root: Path) -> tuple[int, int]:
    counts: list[int] = []
    for folder in ("raw", "deliverables"):
        base = repo_root / folder
        prefix = f"{folder}/"
        if not base.is_dir() or base.is_symlink():
            counts.append(0)
            continue
        total = 0
        for dirpath, dirnames, filenames in os.walk(base):
            cur = Path(dirpath)
            dirnames[:] = [
                d for d in sorted(dirnames)
                if not (cur / d).is_symlink() and (folder == "raw" or d not in SKIP_DIRS)
            ]
            for name in sorted(filenames):
                p = cur / name
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(repo_root).as_posix()
                if not _is_placeholder_member(prefix, rel):
                    total += 1
        counts.append(total)
    return counts[0], counts[1]


def _check_shrink_guard(receipt_path: Path, raw_count: int, deliverables_count: int) -> None:
    """Refuse remote overwrite when append-only raw/ or deliverables/ counts drop below the previous receipt."""
    if not receipt_path.exists() and not receipt_path.is_symlink():
        return
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise BackupError("backup receipt is not a regular file; inspect or remove it, or pass --allow-shrink to override")
    try:
        data = load_json(receipt_path)
    except (OSError, ValueError) as exc:
        raise BackupError(
            f"backup receipt is unreadable or malformed ({exc}); inspect or remove it, or pass --allow-shrink to override"
        ) from exc
    if not isinstance(data, dict) or not is_strict_int(data.get("schema_version")) or data["schema_version"] != 1:
        raise BackupError(
            "backup receipt must be a valid schema_version=1 JSON object; inspect or remove it, or pass --allow-shrink to override"
        )
    for key in ("deliverables_count", "raw_count"):
        if key in data and (not is_strict_int(data[key]) or data[key] < 0):
            raise BackupError(
                f"backup receipt has invalid {key}; inspect or remove it, or pass --allow-shrink to override"
            )
    prev_deliv = data.get("deliverables_count")
    if is_strict_int(prev_deliv) and deliverables_count < prev_deliv:
        raise BackupError(
            f"deliverables count shrank from {prev_deliv} to {deliverables_count}; pass --allow-shrink to confirm"
        )
    prev_raw = data.get("raw_count")
    if is_strict_int(prev_raw) and raw_count < prev_raw:
        raise BackupError(f"raw count shrank from {prev_raw} to {raw_count}; pass --allow-shrink to confirm")


def _rmtree_writable(root: Path) -> None:
    for dirpath, dirnames, _ in os.walk(root):
        cur = Path(dirpath)
        os.chmod(cur, 0o700)
        dirnames[:] = [d for d in dirnames if not (cur / d).is_symlink()]
    shutil.rmtree(root, ignore_errors=True)


def restore_archive(archive: Path, destination: Path) -> None:
    """Verify structure, stream-extract + SHA-256 verify in one pass, run restored Tier-1 lint, then commit."""
    dest = destination.absolute()
    if dest.exists() or dest.is_symlink():
        raise BackupError(f"restore destination must be absent: {dest}")
    if not dest.parent.is_dir():
        raise BackupError(f"restore parent directory does not exist: {dest.parent}")
    try:
        zf = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(f"cannot open archive: {exc}") from exc

    staged = Path(tempfile.mkdtemp(prefix=f".{dest.name}.restore-", dir=dest.parent))
    try:
        with zf:
            manifest, errs, _ = _validate_structure(zf)
            if errs:
                raise BackupError("archive verification failed: " + "; ".join(errs))
            dirs = manifest.get("directories") or []
            for d in dirs:
                if d["path"] != ".":
                    staged.joinpath(*validate_repo_path(d["path"]).split("/")).mkdir(parents=True, exist_ok=True)
            verified_raw: dict[str, tuple[int, str]] = {}
            file_modes: list[tuple[Path, int]] = []
            for m in manifest["members"]:
                rel = validate_repo_path(m["path"])
                target = staged.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(rel) as src, target.open("wb") as out:
                    actual_size, actual_sha = _stream_sha256(src, out)
                if actual_size != m["size"] or actual_sha != m["sha256"]:
                    raise BackupError(f"extracted member mismatch: {rel}")
                if is_forbidden_tracked_raw(rel):
                    verified_raw[rel] = (actual_size, actual_sha)
                file_modes.append((target, int(m.get("mode", 0o644)) & 0o777))

        t1 = run_tier1_lint(repo_root=staged, provenance_view="restored", preverified_raw_digests=verified_raw)[0]
        if t1:
            raise BackupError("restored Tier-1 lint failed: " + "; ".join(f"[{k}] {r}: {msg}" for k, r, msg in t1[:5]))
        for target, mode in file_modes:
            os.chmod(target, mode)
        for d in sorted(dirs, key=lambda x: 0 if x["path"] == "." else len(x["path"].split("/")), reverse=True):
            if "mode" in d:
                os.chmod(staged if d["path"] == "." else staged.joinpath(*d["path"].split("/")), int(d["mode"]) & 0o777)
        if dest.exists() or dest.is_symlink():
            raise BackupError(f"restore destination appeared concurrently: {dest}")
        os.rename(staged, dest)
    except BaseException:
        if staged.exists():
            _rmtree_writable(staged)
        raise


def receipt_status(
    receipt_path: Path,
    max_age_days: int = 30,
    *,
    repo_root: Path | None = None,
) -> tuple[str, str]:
    if not receipt_path.is_file():
        return "not-configured", "no verified remote-backup receipt found"
    try:
        data = load_json(receipt_path)
        if not isinstance(data, dict) or not is_strict_int(data.get("schema_version")) or data["schema_version"] != 1:
            raise ValueError("invalid receipt object or schema_version")
        if not is_strict_int(data.get("byte_count")) or data["byte_count"] < 0:
            raise ValueError("invalid byte_count")
        dest_id = data.get("destination_id") or data.get("destination")
        if not isinstance(dest_id, str) or not dest_id.startswith("sha256:") or not SHA256_RE.fullmatch(dest_id[7:]):
            raise ValueError("invalid destination")
        ts, sha = data.get("verified_at"), data.get("content_sha256")
        if not isinstance(ts, str) or not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise ValueError("invalid verified_at or content_sha256")
        rec_manifest = data.get("raw_artifact_manifest_sha256")
        if rec_manifest is not None and (not isinstance(rec_manifest, str) or not SHA256_RE.fullmatch(rec_manifest)):
            raise ValueError("invalid raw_artifact_manifest_sha256")
        rec_head = data.get("git_head")
        if rec_head is not None and (not isinstance(rec_head, str) or not rec_head.strip()):
            raise ValueError("invalid git_head")
        for count_key in ("raw_count", "deliverables_count"):
            cval = data.get(count_key)
            if cval is not None and (not is_strict_int(cval) or cval < 0):
                raise ValueError(f"invalid {count_key}")
        verified = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "invalid", f"invalid backup receipt: {exc}"
    now = datetime.now(UTC)
    if verified > now:
        return "future", f"backup receipt is future-dated ({ts})"
    if (age := now - verified) > timedelta(days=max_age_days):
        return "stale", f"last verified backup is {age.days} day(s) old (threshold {max_age_days})"
    if repo_root is not None:
        root = repo_root.resolve()
        manifest_path = root / RAW_MANIFEST_REPO_PATH
        if manifest_path.is_file():
            cur_manifest = sha256_file(manifest_path)
            if rec_manifest is not None and cur_manifest != rec_manifest:
                return "outdated", f"raw artifact manifest changed since last verified backup ({ts}); run wiki-export"
        cur_head = _git_head(root)
        if rec_head is not None and cur_head is not None and cur_head != rec_head:
            return "outdated", f"repository HEAD changed since last verified backup ({ts}); run wiki-export"
        if rec_manifest is None and rec_head is None and _commits_since(root, ts) > 0:
            return "outdated", f"repository has commits since last verified backup ({ts}); run wiki-export"
        if _git_is_dirty(root):
            return "outdated", f"repository has uncommitted changes since last verified backup ({ts}); run wiki-export"
        rec_raw = data.get("raw_count")
        rec_deliv = data.get("deliverables_count")
        if rec_raw is not None or rec_deliv is not None:
            live_raw, live_deliv = _live_content_counts(root)
            if rec_raw is not None and live_raw != rec_raw:
                return "outdated", f"raw/ file count changed ({rec_raw} -> {live_raw}) since last verified backup ({ts}); run wiki-export"
            if rec_deliv is not None and live_deliv != rec_deliv:
                return "outdated", f"deliverables/ file count changed ({rec_deliv} -> {live_deliv}) since last verified backup ({ts}); run wiki-export"
    return "fresh", f"last verified remote backup: {ts}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    ex = sub.add_parser("export", help="Build, verify, and optionally upload tmp/wiki-export.zip.")
    ex.add_argument("--repo-root", type=Path, default=Path("."))
    ex.add_argument("--dry-run", action="store_true")
    ex.add_argument("--skip-upload", action="store_true")
    ex.add_argument("--upload-target", default="", help="Optional rclone destination remote:path/file.zip.")
    ex.add_argument("--allowed-upload-target", default="", help="Optional allowlisted rclone destination; refuses mismatches.")
    ex.add_argument("--expected-drive-folder-id", default="", help="Optional Google Drive root folder ID to verify uniquely before upload.")
    ex.add_argument("--init-rclone-drive", default="", help="Initialize Google Drive rclone remote before upload.")
    ex.add_argument("--rclone-bin", default="rclone")
    ex.add_argument("--receipt-path", type=Path, default=DEFAULT_RECEIPT_REL)
    ex.add_argument("--allow-shrink", action="store_true", help="Allow remote upload when raw or deliverables counts decrease from the prior receipt.")
    check = sub.add_parser("check", help="Test export and restore in temporary storage without publishing a backup.")
    check.add_argument("--repo-root", type=Path, default=Path("."))
    sub.add_parser("verify", help="Check archive integrity and test a temporary restore.").add_argument("archive", type=Path)
    rs = sub.add_parser("restore", help="Verify and restore archive into an absent directory.")
    rs.add_argument("archive", type=Path)
    rs.add_argument("destination", type=Path)
    st = sub.add_parser("status", help="Report freshness of the last verified remote backup.")
    st.add_argument("--receipt", "--receipt-path", dest="receipt", type=Path, default=DEFAULT_RECEIPT_REL)
    st.add_argument("--repo-root", type=Path, default=Path("."))
    st.add_argument("--max-age-days", type=int, default=30)

    args = ap.parse_args(argv)
    try:
        if args.command == "export":
            if (args.init_rclone_drive or args.allowed_upload_target or args.expected_drive_folder_id) and (
                args.skip_upload or not args.upload_target
            ):
                raise BackupError("--init-rclone-drive, --allowed-upload-target, and --expected-drive-folder-id require --upload-target without --skip-upload")
            if args.upload_target and not args.skip_upload:
                parsed = parse_rclone_target(args.upload_target)
                if parsed is None:
                    raise BackupError("--upload-target must be an rclone path like remote:path/file.zip")
                if args.init_rclone_drive and args.init_rclone_drive != parsed[0]:
                    raise BackupError(f"--init-rclone-drive {args.init_rclone_drive!r} does not match --upload-target remote {parsed[0]!r}")
                if args.allowed_upload_target and args.upload_target != args.allowed_upload_target:
                    raise BackupError(
                        f"refusing upload to {args.upload_target!r}; only allowed destination {args.allowed_upload_target!r} is permitted"
                    )
                if args.expected_drive_folder_id and len(PurePosixPath(parsed[1].lstrip("/")).parts) < 2:
                    raise BackupError("refusing upload: --expected-drive-folder-id requires a folder path like remote:folder/file.zip")
            root = args.repo_root.resolve()
            rpath = args.receipt_path if args.receipt_path.is_absolute() else root / args.receipt_path
            shrink_receipt = rpath if (args.upload_target and not args.skip_upload and not args.allow_shrink) else None
            snap = _build_export_snapshot(root, dry_run=args.dry_run, shrink_receipt=shrink_receipt)
            if args.dry_run:
                print(f"Export dry run: {snap.count_or_bytes} file(s) would be written to {snap.output}")
                print(f"Content counts: raw={snap.raw_count}, deliverables={snap.deliverables_count}")
                if args.upload_target and not args.skip_upload:
                    print(f"Private backup target (dry run only): {args.upload_target}")
                return 0
            print(f"Wiki export created: {snap.output}\nSize bytes: {snap.count_or_bytes}\nSHA-256: {snap.sha256}\nContent counts: raw={snap.raw_count}, deliverables={snap.deliverables_count}")
            if args.upload_target and not args.skip_upload:
                upload_and_verify(
                    snap.output,
                    args.upload_target,
                    snap.count_or_bytes,
                    snap.md5,
                    args.rclone_bin,
                    init_drive_remote=args.init_rclone_drive or None,
                    allowed_target=args.allowed_upload_target or None,
                    expected_drive_folder_id=args.expected_drive_folder_id or None,
                )
                rec = write_receipt(
                    rpath,
                    snap.count_or_bytes,
                    snap.sha256,
                    args.upload_target,
                    raw_artifact_manifest_sha256=snap.raw_artifact_manifest_sha256,
                    git_head=snap.git_head,
                    raw_count=snap.raw_count,
                    deliverables_count=snap.deliverables_count,
                )
                print(f"Private backup verified: {args.upload_target}\nVerified at: {rec.verified_at}")
        elif args.command == "check":
            with tempfile.TemporaryDirectory(prefix="wiki-check-") as td:
                _, size, _, _ = build_export(args.repo_root, output=Path(td) / "check.zip")
            print(f"Temporary export and restore passed ({size} bytes).")
        elif args.command == "verify":
            manifest, errs = verify_archive(args.archive)
            if errs:
                raise BackupError("; ".join(errs))
            print(f"Backup verified: {args.archive}\nMembers: {len(manifest['members'])}\nTemporary restore passed.")
        elif args.command == "restore":
            restore_archive(args.archive, args.destination)
            print(f"Wiki restored: {args.destination}")
        else:
            rpath = args.receipt if args.receipt.is_absolute() else args.repo_root.resolve() / args.receipt
            kind, msg = receipt_status(rpath, args.max_age_days, repo_root=args.repo_root.resolve())
            print(f"Backup state: {kind}\n{msg}")
        return 0
    except (BackupError, OSError, ValueError) as exc:
        print(f"backup.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
