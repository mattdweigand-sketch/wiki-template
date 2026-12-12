#!/usr/bin/env python3
"""Destination-neutral receipts for verified private off-device backups."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from _durable_files import (
    DuplicateJsonKeyError,
    DurableFileError,
    SHA256_RE,
    atomic_replace_bytes,
    is_strict_int,
    load_strict_json_text,
    read_regular_bytes,
    require_safe_parent,
    require_single_link_regular,
    sha256_bytes,
    stable_lock,
)

DEFAULT_BACKUP_RECEIPT_PATH = Path("tmp/backup-receipt.json")
UTC_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
RECEIPT_FIELDS = frozenset({"schema_version", "verified_at", "content_sha256", "byte_count", "destination_id"})


class BackupReceiptError(ValueError):
    """A backup receipt is malformed or cannot be persisted safely."""


@dataclass(frozen=True)
class VerifiedBackupReceipt:
    schema_version: int
    verified_at: str
    content_sha256: str
    byte_count: int
    destination_id: str


BackupFreshnessKind = Literal["not-configured", "invalid", "future", "stale", "fresh"]


@dataclass(frozen=True)
class BackupFreshness:
    kind: BackupFreshnessKind
    message: str
    receipt: VerifiedBackupReceipt | None


def _parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not UTC_TIMESTAMP_RE.fullmatch(value):
        raise BackupReceiptError("verified_at must be UTC YYYY-MM-DDTHH:MM:SSZ")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise BackupReceiptError("verified_at is not a real UTC timestamp") from exc


def load_backup_receipt(path: Path) -> VerifiedBackupReceipt:
    try:
        content, _ = read_regular_bytes(path)
        assert content is not None
        raw = load_strict_json_text(content.decode("utf-8"))
    except DuplicateJsonKeyError as exc:
        raise BackupReceiptError(f"duplicate JSON key {exc.key!r}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupReceiptError(f"unreadable JSON: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != RECEIPT_FIELDS:
        raise BackupReceiptError("receipt fields do not match schema version 1")
    if not is_strict_int(raw["schema_version"]) or raw["schema_version"] != 1:
        raise BackupReceiptError("schema_version must equal 1")
    _parse_timestamp(raw["verified_at"])
    if not isinstance(raw["content_sha256"], str) or not SHA256_RE.fullmatch(raw["content_sha256"]):
        raise BackupReceiptError("content_sha256 must be 64 lowercase hex characters")
    if not is_strict_int(raw["byte_count"]) or raw["byte_count"] < 0:  # type: ignore[operator]
        raise BackupReceiptError("byte_count must be a nonnegative integer")
    dest_id = raw["destination_id"]
    if not isinstance(dest_id, str) or not dest_id.startswith("sha256:") or not SHA256_RE.fullmatch(dest_id[7:]):
        raise BackupReceiptError("destination_id must be a redacted sha256 identifier")
    return VerifiedBackupReceipt(1, raw["verified_at"], raw["content_sha256"], raw["byte_count"], dest_id)  # type: ignore[arg-type]


def _verify_archive_regular(archive: Path, expected_size: int, expected_sha256: str, expected_sig: tuple[int, ...] | None) -> None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(archive, flags)
    except OSError as exc:
        raise BackupReceiptError(f"cannot open archive safely: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BackupReceiptError("archive is not a single-link regular file")
        sig = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if expected_sig is not None and sig == expected_sig and info.st_size == expected_size:
            return
        with os.fdopen(fd, "rb", closefd=False) as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if info.st_size != expected_size or digest != expected_sha256:
            raise BackupReceiptError("local archive changed after remote verification")
    finally:
        os.close(fd)


def record_verified_backup(
    archive: Path,
    destination: str,
    receipt_path: Path = DEFAULT_BACKUP_RECEIPT_PATH,
    verified_at: datetime | None = None,
    *,
    verified_content_sha256: str,
    verified_byte_count: int,
    verified_sig: tuple[int, ...] | None = None,
) -> VerifiedBackupReceipt:
    """Stamp only the exact local bytes bound by completed remote verification."""
    moment = verified_at or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise BackupReceiptError("verified_at must be timezone-aware")
    if not SHA256_RE.fullmatch(verified_content_sha256):
        raise BackupReceiptError("verified_content_sha256 must be lowercase SHA-256")
    if not is_strict_int(verified_byte_count) or verified_byte_count < 0:
        raise BackupReceiptError("verified_byte_count must be a nonnegative integer")
    _verify_archive_regular(archive, verified_byte_count, verified_content_sha256, verified_sig)
    receipt = VerifiedBackupReceipt(
        schema_version=1,
        verified_at=moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        content_sha256=verified_content_sha256,
        byte_count=verified_byte_count,
        destination_id="sha256:" + sha256_bytes(destination.encode("utf-8")),
    )
    payload = (json.dumps(asdict(receipt), indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        parent = receipt_path.parent
        if not parent.exists() and not parent.is_symlink() and parent.name == "tmp":
            require_safe_parent(parent)
            parent.mkdir(mode=0o700, exist_ok=True)
        require_safe_parent(receipt_path)
        with stable_lock(receipt_path.with_name(f".{receipt_path.name}.lock")):
            require_single_link_regular(receipt_path, allow_missing=True)
            current, _ = read_regular_bytes(receipt_path, allow_missing=True)
            atomic_replace_bytes(
                receipt_path,
                payload,
                mode=0o600,
                expected_sha256=sha256_bytes(current) if current is not None else None,
            )
    except (OSError, DurableFileError) as exc:
        raise BackupReceiptError(f"could not write receipt: {exc}") from exc
    return receipt


def backup_freshness(
    path: Path = DEFAULT_BACKUP_RECEIPT_PATH, *, now: datetime | None = None, max_age_days: int = 30
) -> BackupFreshness:
    if max_age_days < 0:
        raise ValueError("max_age_days must be nonnegative")
    if not path.exists() and not path.is_symlink():
        return BackupFreshness("not-configured", "no verified remote-backup receipt is configured", None)
    try:
        receipt = load_backup_receipt(path)
        verified = _parse_timestamp(receipt.verified_at)
    except BackupReceiptError as exc:
        return BackupFreshness("invalid", f"backup receipt is invalid: {exc}", None)
    if now is not None and now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if verified > current:
        return BackupFreshness("future", f"backup receipt is future-dated ({receipt.verified_at})", receipt)
    age = current - verified
    if age > timedelta(days=max_age_days):
        return BackupFreshness("stale", f"last verified remote backup is {age.days} day(s) old (threshold {max_age_days})", receipt)
    return BackupFreshness("fresh", f"last verified remote backup: {receipt.verified_at}", receipt)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Report verified remote-backup state.")
    ap.add_argument("--receipt", "--receipt-path", dest="receipt", type=Path, default=DEFAULT_BACKUP_RECEIPT_PATH)
    ap.add_argument("--max-age-days", type=int, default=30)
    args = ap.parse_args(argv)
    try:
        state = backup_freshness(args.receipt, max_age_days=args.max_age_days)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"Backup state: {state.kind}\n{state.message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
