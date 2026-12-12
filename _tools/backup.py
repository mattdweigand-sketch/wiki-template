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
from typing import Any

from _fs import SHA256_RE, atomic_write_bytes, is_strict_int, load_json, sha256_bytes, sha256_file, validate_repo_path

BACKUP_MANIFEST_NAME = "BACKUP-MANIFEST.json"
MANIFEST_SCHEMA_VERSION = 4
EXPORT_ZIP_REL = "tmp/wiki-export.zip"
RAW_MANIFEST_REPO_PATH = "wiki/_state/raw-artifacts.json"
DEFAULT_RECEIPT_REL = Path("tmp/backup-receipt.json")
REQUIRED_FILES = frozenset({".gitignore", "AGENTS.md", "LICENSE", "README.md"})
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
            if d in SKIP_DIRS:
                continue
            dirs.append((rel, stat.S_IMODE(dp.lstat().st_mode) & 0o777))
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            p = cur / name
            rel = p.relative_to(repo_root).as_posix()
            if p.is_symlink():
                raise BackupError(f"tree contains symlink: {rel}")
            if (
                rel in {EXPORT_ZIP_REL, ".git/wiki-raw-stat-cache.json"}
                or p.resolve() == out_abs
                or (rel.startswith("tmp/.wiki-export.") and rel.endswith(".tmp"))
            ):
                continue
            if p.is_file():
                files.append((rel, p))
            else:
                raise BackupError(f"tree contains special file: {rel}")
    return sorted(files), sorted(dirs)


def _check_coverage(names: list[str]) -> list[str]:
    name_set = set(names)
    errs = [f"archive missing {req}" for req in sorted(REQUIRED_FILES) if req not in name_set]
    errs.extend(f"archive missing {pre}" for pre in REQUIRED_PREFIXES if not any(n.startswith(pre) for n in names))
    return errs


def verify_archive(archive: Path) -> tuple[dict[str, Any], list[str]]:
    """Verify zip safety, required coverage, manifest shape, modes, and every member's SHA-256."""
    errors: list[str] = []
    try:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            names = [i.filename for i in infos]
            if len(names) != len(set(names)):
                errors.append("duplicate archive member names")
            if len({n.casefold() for n in names}) != len(names):
                errors.append("archive contains case-colliding member names")
            for info in infos:
                try:
                    validate_repo_path(info.filename)
                except ValueError:
                    errors.append(f"unsafe archive member path: {info.filename!r}")
                mode = (info.external_attr >> 16) & 0xFFFF
                if (mode & 0o170000) not in {0, 0o100000}:
                    errors.append(f"symlink or special member not allowed: {info.filename}")
            if names.count(BACKUP_MANIFEST_NAME) != 1:
                return {}, [*errors, f"missing {BACKUP_MANIFEST_NAME}"]
            manifest = json.loads(zf.read(BACKUP_MANIFEST_NAME).decode("utf-8"))
            if not isinstance(manifest, dict):
                return {}, [*errors, "manifest must be a JSON object"]
            members = manifest.get("members")
            if not isinstance(members, list):
                return {}, [*errors, "manifest missing members list"]
            errors.extend(_check_coverage([n for n in names if n != BACKUP_MANIFEST_NAME]))

            expected_paths: list[str] = []
            for idx, m in enumerate(members):
                if not isinstance(m, dict):
                    errors.append(f"members[{idx}] must be an object")
                    continue
                rel, size, digest = m.get("path"), m.get("size"), m.get("sha256")
                if not isinstance(rel, str) or not is_strict_int(size) or size < 0 or not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                    errors.append(f"members[{idx}] has invalid path/size/sha256")
                    continue
                if "mode" in m and (not is_strict_int(m["mode"]) or not 0 <= m["mode"] <= 0o777):
                    errors.append(f"members[{idx}] has invalid mode: {m['mode']!r}")
                expected_paths.append(rel)
                if rel not in names:
                    errors.append(f"member missing from archive: {rel}")
                    continue
                count, md = 0, hashlib.sha256()
                with zf.open(rel) as f:
                    while chunk := f.read(1024 * 1024):
                        count += len(chunk)
                        md.update(chunk)
                if count != size or md.hexdigest() != digest:
                    errors.append(f"member hash/size mismatch: {rel}")
            if sorted(n for n in names if n != BACKUP_MANIFEST_NAME) != sorted(expected_paths):
                errors.append("archive members do not match manifest")

            dirs = manifest.get("directories")
            if dirs is not None:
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
            return manifest, errors
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        return {}, [f"cannot verify archive: {exc}"]


def build_export(repo_root: Path, *, output: Path | None = None, dry_run: bool = False) -> tuple[Path, int, str, str]:
    root = repo_root.resolve()
    out = (output or (root / EXPORT_ZIP_REL)).resolve()
    items, dirs = _inventory(root, out)
    if errs := _check_coverage([rel for rel, _ in items]):
        raise BackupError("; ".join(errs))
    if dry_run:
        return out, len(items), "", ""

    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wiki-export.", suffix=".tmp", dir=out.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        os.close(fd)
        members: list[dict[str, Any]] = []
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, src in items:
                ext = PurePosixPath(rel).suffix.lower()
                zinfo = zipfile.ZipInfo(rel)
                zinfo.compress_type = zipfile.ZIP_STORED if ext in SKIP_COMPRESS_EXTS else zipfile.ZIP_DEFLATED
                mode = stat.S_IMODE(src.stat().st_mode) & 0o777
                zinfo.external_attr = (stat.S_IFREG | mode) << 16
                digest = hashlib.sha256()
                size = 0
                with src.open("rb") as f_in, zf.open(zinfo, "w", force_zip64=True) as f_out:
                    while chunk := f_in.read(1024 * 1024):
                        f_out.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                members.append({"path": rel, "size": size, "sha256": digest.hexdigest(), "mode": mode})
            raw_sha = next((m["sha256"] for m in members if m["path"] == RAW_MANIFEST_REPO_PATH), None)
            manifest = {
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "created_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "raw_artifact_manifest_sha256": raw_sha,
                "directories": [{"path": rel, "mode": mode} for rel, mode in dirs],
                "members": members,
            }
            zf.writestr(BACKUP_MANIFEST_NAME, json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")

        _, errs = verify_archive(tmp_path)
        if errs:
            raise BackupError("post-build verification failed: " + "; ".join(errs))
        sha, md5, nbytes = hashlib.sha256(), hashlib.md5(), 0
        with tmp_path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                sha.update(chunk)
                md5.update(chunk)
                nbytes += len(chunk)
        os.replace(tmp_path, out)
        return out, nbytes, sha.hexdigest(), md5.hexdigest()
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _run_rclone(rclone_bin: str, *args: str) -> str:
    try:
        proc = subprocess.run([rclone_bin, *args], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise BackupError(f"{rclone_bin!r} not found; install rclone before upload") from exc
    if proc.returncode != 0:
        raise BackupError(f"{rclone_bin} {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout.strip()


def ensure_google_drive_remote(remote: str, rclone_bin: str = "rclone") -> None:
    remotes = {line.strip().rstrip(":") for line in _run_rclone(rclone_bin, "listremotes").splitlines() if line.strip()}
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
    remotes = {line.strip().rstrip(":") for line in _run_rclone(rclone_bin, "listremotes").splitlines() if line.strip()}
    if remote not in remotes:
        raise BackupError(f"rclone remote {remote!r} was not created")


def upload_and_verify(
    archive: Path,
    target: str,
    expected_size: int,
    expected_md5: str,
    rclone_bin: str = "rclone",
    *,
    init_drive_remote: str | None = None,
) -> None:
    parsed = parse_rclone_target(target)
    if parsed is None:
        raise BackupError("--upload-target must be an rclone path like remote:path/file.zip")
    remote = parsed[0]
    if init_drive_remote and init_drive_remote != remote:
        raise BackupError(f"--init-rclone-drive {init_drive_remote!r} does not match --upload-target remote {remote!r}")
    if init_drive_remote:
        ensure_google_drive_remote(init_drive_remote, rclone_bin)

    _run_rclone(rclone_bin, "copyto", str(archive), target)
    size_out = _run_rclone(rclone_bin, "lsl", target).splitlines()
    if len(size_out) != 1 or int(size_out[0].split()[0]) != expected_size:
        raise BackupError("remote size did not match local archive")
    md5_out = _run_rclone(rclone_bin, "md5sum", target).splitlines()
    if len(md5_out) != 1 or md5_out[0].split()[0].lower() != expected_md5:
        raise BackupError("remote MD5 did not match local archive")


def write_receipt(receipt_path: Path, nbytes: int, content_sha256: str, destination: str) -> BackupReceipt:
    receipt = BackupReceipt(
        schema_version=1,
        verified_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        content_sha256=content_sha256,
        byte_count=nbytes,
        destination="sha256:" + sha256_bytes(destination.encode("utf-8")),
    )
    payload = (json.dumps(asdict(receipt), indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(receipt_path, payload, mode=0o600)
    return receipt


def _rmtree_writable(root: Path) -> None:
    for dirpath, dirnames, _ in os.walk(root):
        cur = Path(dirpath)
        os.chmod(cur, 0o700)
        dirnames[:] = [d for d in dirnames if not (cur / d).is_symlink()]
    shutil.rmtree(root, ignore_errors=True)


def restore_archive(archive: Path, destination: Path) -> None:
    dest = destination.absolute()
    if dest.exists() or dest.is_symlink():
        raise BackupError(f"restore destination must be absent: {dest}")
    if not dest.parent.is_dir():
        raise BackupError(f"restore parent directory does not exist: {dest.parent}")
    manifest, errs = verify_archive(archive)
    if errs:
        raise BackupError("archive verification failed: " + "; ".join(errs))

    staged = Path(tempfile.mkdtemp(prefix=f".{dest.name}.restore-", dir=dest.parent))
    try:
        dirs = manifest.get("directories") or []
        for d in dirs:
            if d["path"] == ".":
                continue
            rel_d = validate_repo_path(d["path"])
            staged.joinpath(*rel_d.split("/")).mkdir(parents=True, exist_ok=True)

        verified_raw: dict[str, tuple[int, str]] = {}
        file_modes: list[tuple[Path, int]] = []
        with zipfile.ZipFile(archive) as zf:
            for m in manifest["members"]:
                rel = validate_repo_path(m["path"])
                target = staged.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(rel) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
                actual_sha = sha256_file(target)
                actual_size = target.stat().st_size
                if actual_size != m["size"] or actual_sha != m["sha256"]:
                    raise BackupError(f"extracted member mismatch: {rel}")
                if rel.startswith("raw/") and not rel.endswith("/.gitkeep") and rel != "raw/README.md":
                    verified_raw[rel] = (actual_size, actual_sha)
                file_modes.append((target, int(m.get("mode", 0o644)) & 0o777))

        import lint
        from render_wiki_wrappers import sync_wrappers

        old_cwd = Path.cwd()
        try:
            os.chdir(staged)
            t1, _, _ = lint.run_tier1_lint(provenance_view="restored", preverified_raw_digests=verified_raw)
        finally:
            os.chdir(old_cwd)
        if t1:
            raise BackupError("restored Tier-1 lint failed: " + "; ".join(f"[{k}] {r}: {msg}" for k, r, msg in t1[:5]))
        if w_errs := sync_wrappers(staged, check=True):
            raise BackupError("restored wrapper check failed: " + "; ".join(w_errs[:5]))

        for target, mode in file_modes:
            os.chmod(target, mode)
        for d in sorted(dirs, key=lambda x: 0 if x["path"] == "." else len(x["path"].split("/")), reverse=True):
            if "mode" in d:
                target_d = staged if d["path"] == "." else staged.joinpath(*d["path"].split("/"))
                os.chmod(target_d, int(d["mode"]) & 0o777)

        if dest.exists() or dest.is_symlink():
            raise BackupError(f"restore destination appeared concurrently: {dest}")
        os.rename(staged, dest)
    except BaseException:
        if staged.exists():
            _rmtree_writable(staged)
        raise


def receipt_status(receipt_path: Path, max_age_days: int = 30) -> tuple[str, str]:
    if not receipt_path.is_file():
        return "not-configured", "no verified remote-backup receipt found"
    try:
        data = load_json(receipt_path)
        if not isinstance(data, dict):
            raise ValueError("receipt must be a JSON object")
        ts = str(data["verified_at"])
        sha = str(data["content_sha256"])
        if not SHA256_RE.fullmatch(sha):
            raise ValueError("invalid content_sha256")
        verified = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "invalid", f"invalid backup receipt: {exc}"
    now = datetime.now(UTC)
    if verified > now:
        return "future", f"backup receipt is future-dated ({ts})"
    age = now - verified
    if age > timedelta(days=max_age_days):
        return "stale", f"last verified backup is {age.days} day(s) old (threshold {max_age_days})"
    return "fresh", f"last verified remote backup: {ts}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    ex = sub.add_parser("export", help="Build, verify, and optionally upload tmp/wiki-export.zip.")
    ex.add_argument("--repo-root", type=Path, default=Path("."))
    ex.add_argument("--dry-run", action="store_true")
    ex.add_argument("--skip-upload", action="store_true")
    ex.add_argument("--upload-target", default="", help="Optional rclone destination remote:path/file.zip.")
    ex.add_argument("--init-rclone-drive", default="", help="Initialize Google Drive rclone remote before upload.")
    ex.add_argument("--rclone-bin", default="rclone")
    ex.add_argument("--receipt-path", type=Path, default=DEFAULT_RECEIPT_REL)

    vr = sub.add_parser("verify", help="Verify backup archive integrity.")
    vr.add_argument("archive", type=Path)

    rs = sub.add_parser("restore", help="Verify and restore archive into an absent directory.")
    rs.add_argument("archive", type=Path)
    rs.add_argument("destination", type=Path)

    st = sub.add_parser("status", help="Report freshness of the last verified remote backup.")
    st.add_argument("--receipt", "--receipt-path", dest="receipt", type=Path, default=DEFAULT_RECEIPT_REL)
    st.add_argument("--max-age-days", type=int, default=30)

    args = ap.parse_args(argv)
    try:
        if args.command == "export":
            if args.init_rclone_drive and (args.skip_upload or not args.upload_target):
                raise BackupError("--init-rclone-drive requires --upload-target without --skip-upload")
            if args.upload_target and not args.skip_upload:
                parsed = parse_rclone_target(args.upload_target)
                if parsed is None:
                    raise BackupError("--upload-target must be an rclone path like remote:path/file.zip")
                if args.init_rclone_drive and args.init_rclone_drive != parsed[0]:
                    raise BackupError(
                        f"--init-rclone-drive {args.init_rclone_drive!r} does not match "
                        f"--upload-target remote {parsed[0]!r}"
                    )
            root = args.repo_root.resolve()
            out, count_or_bytes, sha, md5 = build_export(root, dry_run=args.dry_run)
            if args.dry_run:
                print(f"Export dry run: {count_or_bytes} file(s) would be written to {out}")
                if args.upload_target and not args.skip_upload:
                    print(f"Private backup target (dry run only): {args.upload_target}")
                return 0
            print(f"Wiki export created: {out}\nSize bytes: {count_or_bytes}\nSHA-256: {sha}")
            if args.upload_target and not args.skip_upload:
                upload_and_verify(
                    out,
                    args.upload_target,
                    count_or_bytes,
                    md5,
                    args.rclone_bin,
                    init_drive_remote=args.init_rclone_drive or None,
                )
                rpath = args.receipt_path if args.receipt_path.is_absolute() else root / args.receipt_path
                rec = write_receipt(rpath, count_or_bytes, sha, args.upload_target)
                print(f"Private backup verified: {args.upload_target}\nVerified at: {rec.verified_at}")
            return 0
        if args.command == "verify":
            manifest, errs = verify_archive(args.archive)
            if errs:
                raise BackupError("; ".join(errs))
            print(f"Backup verified: {args.archive}\nMembers: {len(manifest['members'])}")
            return 0
        if args.command == "restore":
            restore_archive(args.archive, args.destination)
            print(f"Wiki restored: {args.destination}")
            return 0
        kind, msg = receipt_status(args.receipt, args.max_age_days)
        print(f"Backup state: {kind}\n{msg}")
        return 0
    except (BackupError, OSError, ValueError) as exc:
        print(f"backup.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
