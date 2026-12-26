#!/usr/bin/env python3
"""Incremental private off-device backup of raw/ and deliverables/ via rclone."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from _wiki import atomic_write_text, load_json

ENV_TARGET = "WIKI_BACKUP_TARGET"
ENV_DRIVE_FOLDER_ID = "WIKI_BACKUP_DRIVE_FOLDER_ID"
CONFIG_REL = Path("tmp/backup-config.json")
RECEIPT_REL = Path("tmp/backup-receipt.json")
FOLDERS = ("raw", "deliverables")
IGNORED_FILES = frozenset({".gitkeep", ".ds_store"})
RCLONE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class BackupError(RuntimeError):
    """Backup sync, restore, or verification failed."""


def _run_rclone(rclone_bin: str, *args: str) -> str:
    try:
        proc = subprocess.run([rclone_bin, *args], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise BackupError(f"{rclone_bin!r} not found; install rclone") from exc
    if proc.returncode != 0:
        raise BackupError(f"{rclone_bin} {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout.strip()


def parse_remote_base(target: str) -> tuple[str, str, str, str]:
    """Parse '<remote>:<folder>' into (remote, clean_path, remote_base, previous_base)."""
    raw = target.strip()
    if ":" not in raw:
        raise BackupError(f"backup target must be '<remote>:<folder>', got {target!r}")
    remote, raw_path = raw.split(":", 1)
    if not RCLONE_REMOTE_RE.fullmatch(remote):
        raise BackupError(f"invalid rclone remote name {remote!r}")
    if raw_path.startswith("/") or "\\" in raw_path or any(ch in raw_path for ch in "\r\n\x00"):
        raise BackupError(f"invalid remote folder path in target {target!r}")
    stripped = raw_path.rstrip("/")
    parts = stripped.split("/") if stripped else []
    if not parts or any(not p or p in {".", ".."} or p != p.strip() for p in parts):
        raise BackupError(f"backup target must include a valid folder path, got {target!r}")
    clean_path = "/".join(parts)
    return remote, clean_path, f"{remote}:{clean_path}", f"{remote}:{clean_path}-previous"


def _load_local_config(path: Path, *, explicit: bool) -> dict[str, str]:
    if not path.is_file():
        if explicit:
            raise BackupError(f"backup config not found: {path}")
        return {}
    try:
        data = load_json(path)
    except (OSError, ValueError) as exc:
        raise BackupError(f"unreadable backup config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise BackupError(f"malformed backup config {path}: expected JSON object")
    if unknown := sorted(set(data) - {"target", "drive_folder_id"}):
        raise BackupError(f"malformed backup config {path}: unknown key(s): {', '.join(unknown)}")
    out: dict[str, str] = {}
    for key in ("target", "drive_folder_id"):
        if key in data and data[key] is not None:
            if not isinstance(data[key], str):
                raise BackupError(f"malformed backup config {path}: {key!r} must be a string")
            if val := data[key].strip():
                out[key] = val
    return out


def _same_target(raw: str, expected_base: str) -> bool:
    try:
        return parse_remote_base(raw)[2] == expected_base
    except BackupError:
        return False


def resolve_backup_config(
    repo_root: Path,
    *,
    target: str | None = None,
    drive_folder_id: str | None = None,
    config_path: Path | None = None,
    require_target: bool = True,
) -> tuple[str | None, str | None]:
    """Resolve (target, optional drive_folder_id) from CLI > env > local gitignored config."""
    cfg_file = config_path if config_path is not None else (repo_root.resolve() / CONFIG_REL)
    cfg = _load_local_config(cfg_file, explicit=config_path is not None)

    cli_target = (target or "").strip()
    env_target = os.environ.get(ENV_TARGET, "").strip()
    cfg_target = cfg.get("target", "")

    if cli_target:
        chosen_target = cli_target
    elif env_target:
        chosen_target = env_target
    elif cfg_target:
        chosen_target = cfg_target
    else:
        if require_target:
            raise BackupError(
                f"backup target not configured; pass --target <remote>:<folder>, set {ENV_TARGET}, "
                f"or create gitignored {CONFIG_REL}"
            )
        return None, None

    _, _, remote_base, _ = parse_remote_base(chosen_target)

    env_id = os.environ.get(ENV_DRIVE_FOLDER_ID, "").strip()
    cfg_id = cfg.get("drive_folder_id", "")
    if drive_folder_id is not None:
        chosen_id: str | None = drive_folder_id.strip() or None
    elif env_id and (not env_target or _same_target(env_target, remote_base)):
        chosen_id = env_id
    elif cfg_id and (not cfg_target or _same_target(cfg_target, remote_base)):
        chosen_id = cfg_id
    else:
        chosen_id = None

    return remote_base, chosen_id


def verify_remote(
    remote: str,
    clean_path: str,
    *,
    drive_folder_id: str | None = None,
    rclone_bin: str = "rclone",
) -> None:
    """Confirm the rclone remote exists, and optionally pin its Google Drive folder ID."""
    types: dict[str, str] = {}
    for line in _run_rclone(rclone_bin, "listremotes", "--long").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            types[parts[0].rstrip(":")] = parts[1].strip().lower()
    if remote not in types:
        raise BackupError(f"rclone remote {remote!r} not found in rclone config")
    if not drive_folder_id:
        return
    if types.get(remote) != "drive":
        raise BackupError(
            f"rclone remote {remote!r} must be type 'drive' when drive_folder_id is set (got {types.get(remote)!r})"
        )
    posix = PurePosixPath(clean_path)
    parent = posix.parent.as_posix()
    leaf = posix.name
    ls_base = f"{remote}:" if parent in {"", "."} else f"{remote}:{parent}"
    try:
        entries = json.loads(_run_rclone(rclone_bin, "lsjson", ls_base, "--dirs-only", "--max-depth", "1"))
    except ValueError as exc:
        raise BackupError("cannot parse rclone lsjson output") from exc
    matched = [
        str(e.get("ID", ""))
        for e in (entries if isinstance(entries, list) else [])
        if isinstance(e, dict) and e.get("Name") == leaf and e.get("IsDir") is True
    ]
    if matched != [drive_folder_id]:
        raise BackupError(
            f"refusing backup: {remote}:{clean_path} IDs {matched!r} do not uniquely match {drive_folder_id}"
        )


def count_folder_files(repo_root: Path, folder: str) -> int:
    base = repo_root / folder
    if not base.is_dir():
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(base):
        if folder != "raw":
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        cur = Path(dirpath)
        for name in filenames:
            low = name.casefold()
            if low in IGNORED_FILES:
                continue
            if folder == "raw" and cur == base and low == "readme.md":
                continue
            total += 1
    return total


def _load_receipt(receipt_path: Path) -> tuple[dict[str, object], dict[str, int]] | None:
    """Return receipt data and validated counts, or None only for a missing receipt."""
    try:
        mode = receipt_path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise ValueError("receipt must be a regular file")
    data = load_json(receipt_path)
    if not isinstance(data, dict):
        raise ValueError("receipt must be a JSON object")
    counts = {}
    for folder in FOLDERS:
        count = _strict_nonneg_int(data.get(f"{folder}_count"))
        if count is None:
            raise ValueError(f"receipt requires a nonnegative integer {folder}_count")
        counts[folder] = count
    return data, counts


def _check_shrink(receipt_path: Path, counts: dict[str, int], *, allow_shrink: bool) -> None:
    try:
        receipt = _load_receipt(receipt_path)
    except (OSError, ValueError) as exc:
        raise BackupError(f"unreadable receipt {receipt_path}: {exc}") from exc
    if receipt is None or allow_shrink:
        return
    _, previous = receipt
    for folder, cur in counts.items():
        prev = previous[folder]
        if cur < prev:
            raise BackupError(f"{folder}/ shrank from {prev} to {cur} files; pass --allow-shrink to override")


def sync_backup(
    repo_root: Path,
    *,
    target: str | None = None,
    drive_folder_id: str | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    allow_shrink: bool = False,
    allow_empty: bool = False,
    rclone_bin: str = "rclone",
) -> tuple[str, dict[str, int]]:
    root = repo_root.resolve()
    resolved_target, folder_id = resolve_backup_config(
        root, target=target, drive_folder_id=drive_folder_id, config_path=config_path, require_target=True
    )
    assert resolved_target is not None
    remote, clean_path, remote_base, previous_base = parse_remote_base(resolved_target)

    counts = {f: count_folder_files(root, f) for f in FOLDERS}
    for f, n in counts.items():
        if n == 0 and not allow_empty:
            raise BackupError(
                f"{f}/ has 0 files; restore before syncing so the remote backup is never wiped "
                f"(or pass --allow-empty if {f}/ is intentionally empty)"
            )
    receipt_path = root / RECEIPT_REL
    _check_shrink(receipt_path, counts, allow_shrink=allow_shrink)
    verify_remote(remote, clean_path, drive_folder_id=folder_id, rclone_bin=rclone_bin)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ")
    for f in FOLDERS:
        cmd = [
            "sync", str(root / f), f"{remote_base}/{f}",
            "--backup-dir", f"{previous_base}/{stamp}/{f}",
            "--exclude", ".DS_Store", "--exclude", ".gitkeep",
        ]
        if f == "raw":
            cmd.extend(["--exclude", "/README.md"])
        else:
            cmd.extend(["--exclude", "__pycache__/**"])
        if dry_run:
            cmd.append("--dry-run")
        _run_rclone(rclone_bin, *cmd)
    if not dry_run:
        payload = {
            "schema_version": 2,
            "synced_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "destination": remote_base,
            "raw_count": counts["raw"],
            "deliverables_count": counts["deliverables"],
        }
        atomic_write_text(receipt_path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode=0o600)
    return remote_base, counts


def restore_backup(
    repo_root: Path,
    *,
    target: str | None = None,
    drive_folder_id: str | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    rclone_bin: str = "rclone",
) -> str:
    root = repo_root.resolve()
    resolved_target, folder_id = resolve_backup_config(
        root, target=target, drive_folder_id=drive_folder_id, config_path=config_path, require_target=True
    )
    assert resolved_target is not None
    remote, clean_path, remote_base, _ = parse_remote_base(resolved_target)
    verify_remote(remote, clean_path, drive_folder_id=folder_id, rclone_bin=rclone_bin)
    for f in FOLDERS:
        if not dry_run:
            (root / f).mkdir(parents=True, exist_ok=True)
        cmd = [
            "copy", f"{remote_base}/{f}", str(root / f),
            "--exclude", ".DS_Store", "--exclude", ".gitkeep",
        ]
        if f == "raw":
            cmd.extend(["--exclude", "/README.md"])
        else:
            cmd.extend(["--exclude", "__pycache__/**"])
        if dry_run:
            cmd.append("--dry-run")
        _run_rclone(rclone_bin, *cmd)
    return remote_base


def _strict_nonneg_int(val: object) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else None


def backup_status(
    repo_root: Path,
    *,
    max_age_days: int = 30,
    target: str | None = None,
    config_path: Path | None = None,
) -> tuple[str, str]:
    root = repo_root.resolve()
    expected_base, _ = resolve_backup_config(
        root, target=target, config_path=config_path, require_target=False
    )
    receipt_path = root / RECEIPT_REL
    live = {f: count_folder_files(root, f) for f in FOLDERS}
    try:
        receipt = _load_receipt(receipt_path)
        if receipt is None:
            return "not-configured", f"no backup receipt found (local raw={live['raw']}, deliverables={live['deliverables']})"
        data, counts = receipt
        ts = data.get("synced_at") if data.get("schema_version") == 2 else data.get("verified_at")
        if not isinstance(ts, str) or not ts:
            raise ValueError("receipt missing timestamp")
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (OSError, ValueError, TypeError) as exc:
        return "invalid", f"invalid backup receipt: {exc}"
    if data.get("schema_version") != 2 or not data.get("synced_at"):
        return "outdated", f"receipt is from legacy ZIP format ({ts}); run backup.py sync to seed incremental backup"
    dest = data.get("destination")
    if not isinstance(dest, str):
        return "invalid", "invalid backup receipt: missing destination"
    try:
        _, _, dest_base, _ = parse_remote_base(dest)
    except BackupError:
        return "invalid", f"invalid backup receipt destination: {dest!r}"
    if expected_base is not None and dest_base != expected_base:
        return "outdated", f"receipt destination ({dest_base}) differs from configured target ({expected_base}); run backup.py sync"
    age = datetime.now(UTC) - when
    if age > timedelta(days=max_age_days):
        return "stale", f"last backup {ts} ({age.days}d old > {max_age_days}d)"
    for f in FOLDERS:
        prev = counts[f]
        if prev != live[f]:
            return "outdated", f"{f}/ changed ({prev} -> {live[f]}) since {ts}; run backup.py sync"
    return "fresh", f"last backup {ts} to {dest_base} (raw={live['raw']}, deliverables={live['deliverables']})"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    sy = sub.add_parser("sync", help="Incrementally sync raw/ and deliverables/ to the configured private rclone target")
    sy.add_argument("--target", default=None, help=f"rclone destination '<remote>:<folder>' (or env {ENV_TARGET})")
    sy.add_argument("--drive-folder-id", default=None, help=f"Optional Google Drive folder ID pin (or env {ENV_DRIVE_FOLDER_ID})")
    sy.add_argument("--config", type=Path, default=None, help=f"Local gitignored JSON config (default {CONFIG_REL})")
    sy.add_argument("--dry-run", action="store_true")
    sy.add_argument("--allow-shrink", action="store_true")
    sy.add_argument("--allow-empty", action="store_true", help="Allow syncing when raw/ or deliverables/ has 0 files")
    sy.add_argument("--rclone-bin", default="rclone")
    sy.add_argument("--repo-root", type=Path, default=Path.cwd())

    rs = sub.add_parser("restore", help="Copy raw/ and deliverables/ from the configured private rclone target")
    rs.add_argument("--target", default=None, help=f"rclone destination '<remote>:<folder>' (or env {ENV_TARGET})")
    rs.add_argument("--drive-folder-id", default=None, help=f"Optional Google Drive folder ID pin (or env {ENV_DRIVE_FOLDER_ID})")
    rs.add_argument("--config", type=Path, default=None, help=f"Local gitignored JSON config (default {CONFIG_REL})")
    rs.add_argument("--dry-run", action="store_true")
    rs.add_argument("--rclone-bin", default="rclone")
    rs.add_argument("--repo-root", type=Path, default=Path.cwd())

    st = sub.add_parser("status", help="Check local backup freshness and file counts")
    st.add_argument("--target", default=None, help=f"Expected rclone destination (or env {ENV_TARGET})")
    st.add_argument("--config", type=Path, default=None, help=f"Local gitignored JSON config (default {CONFIG_REL})")
    st.add_argument("--max-age-days", type=int, default=30)
    st.add_argument("--repo-root", type=Path, default=Path.cwd())

    args = ap.parse_args(argv)
    try:
        if args.command == "sync":
            dest, counts = sync_backup(
                args.repo_root,
                target=args.target,
                drive_folder_id=args.drive_folder_id,
                config_path=args.config,
                dry_run=args.dry_run,
                allow_shrink=args.allow_shrink,
                allow_empty=args.allow_empty,
                rclone_bin=args.rclone_bin,
            )
            prefix = "Dry run passed" if args.dry_run else "Private backup synced"
            print(f"{prefix}: {dest} (raw={counts['raw']}, deliverables={counts['deliverables']})")
        elif args.command == "restore":
            dest = restore_backup(
                args.repo_root,
                target=args.target,
                drive_folder_id=args.drive_folder_id,
                config_path=args.config,
                dry_run=args.dry_run,
                rclone_bin=args.rclone_bin,
            )
            print(f"{'Restore dry run' if args.dry_run else 'Restored'} raw/ and deliverables/ from {dest}")
        else:
            state, msg = backup_status(
                args.repo_root, max_age_days=args.max_age_days, target=args.target, config_path=args.config
            )
            print(f"Backup state: {state}\n{msg}")
        return 0
    except (BackupError, OSError, ValueError) as exc:
        print(f"backup.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
