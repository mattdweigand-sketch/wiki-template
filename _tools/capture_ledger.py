#!/usr/bin/env python3
"""Policy, validation, and record rendering for wiki/_state/capture-runs.jsonl."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from _durable_files import (
    SHA256_RE,
    is_strict_int,
    load_strict_json_text,
    read_regular_bytes,
    sha256_bytes,
)
from _repo_paths import RepoPathError, validate_repo_path_syntax

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = Path("wiki/_state/capture-runs.jsonl")
CAPTURE_LEDGER_PATH = "wiki/_state/capture-runs.jsonl"
CAPTURE_POLICY_REL = Path("_meta/capture-policy.json")
ANALYSES_PREFIX = "wiki/analyses/"

ALLOWED_ROOT_PREFIXES = ("wiki", "_meta", "_tools", "workflows", ".agents")
ALLOWED_ROOT_FILES = frozenset({"AGENTS.md", "README.md"})
LEGACY_LEDGER_ALLOWED_PREFIXES = ALLOWED_ROOT_PREFIXES + ("scripts", ".claude")
LEGACY_LEDGER_ALLOWED_ROOT_FILES = ALLOWED_ROOT_FILES | {"CLAUDE.md", "GEMINI.md", "CONTEXT.md", "REFERENCES.md"}
APPROVAL_RECORD_TYPES = frozenset({"capture_approval", "synthesis_approval", "capture_application"})
LEGACY_RECORD_TYPES = frozenset({"capture_approval", "synthesis_approval"})
CAPTURE_APPLICATION_BOUNDARIES = frozenset({"analysis-capture", "artifact-promotion", "synthesis-promotion"})
QUALIFICATION_FIELDS = frozenset({"synthesized_pages", "life_context", "triggers", "reviewed_synthesis"})
CAPTURE_POLICY_FIELDS = frozenset({
    "schema_version", "description", "minimum_analysis_words", "minimum_synthesized_pages", "promotion_triggers",
})
APPLICATION_FIELDS = frozenset({
    "record_type", "schema_version", "application_status", "applied_at", "authorization_digest",
    "capture_boundary", "purpose", "qualification", "primary_destination", "editable_scope", "targets",
})
IDENTITY_EXCLUDE_FIELDS = frozenset({"approved_at", "applied_at", "run_id", "word_count_source", "word_count_path"})
TRIGGER_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*\Z")
ISO_TZ_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\Z")


class CapturePolicyError(ValueError):
    """The current capture admission policy is missing or malformed."""


class CaptureLedgerIntegrityError(ValueError):
    """The mixed approval ledger or candidate application is invalid."""

    def __init__(self, failures: str | list[str] | tuple[str, ...]) -> None:
        self.failures = (failures,) if isinstance(failures, str) else tuple(failures)
        super().__init__("capture ledger integrity check failed: " + "; ".join(self.failures))


@dataclass(frozen=True)
class CapturePolicy:
    minimum_analysis_words: int
    minimum_synthesized_pages: int
    promotion_triggers: tuple[str, ...]


@dataclass(frozen=True)
class LegacyPrefix:
    """Exact identity of the ledger's leading schema-1 bytes."""

    lines: int
    size: int
    sha256: str


# The clean template ledger begins with its exact 1-line schema header; legacy
# schema-1 approvals are rejected everywhere after line 1.
FROZEN_LEGACY_PREFIX = LegacyPrefix(
    lines=1,
    size=134,
    sha256="5c9afcaac101029a94e6ca85c2dfaeae092faf2b38c41b37c36d3bdf317a407e",
)


@dataclass(frozen=True)
class LedgerValidation:
    errors: tuple[str, ...]
    approval_count: int
    approvals: tuple[tuple[int, dict[str, object]], ...]


def is_nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_analyses_path(path: str) -> bool:
    low = path.lower()
    return low.startswith(ANALYSES_PREFIX) or low == ANALYSES_PREFIX.rstrip("/")


def approval_lock_path(ledger_path: Path, *, repo_root: Path | None = None) -> Path:
    if repo_root is not None:
        return Path(repo_root) / "tmp" / f".{ledger_path.stem}.lock"
    if len(ledger_path.parts) >= 3 and ledger_path.parts[-3:-1] == ("wiki", "_state"):
        return ledger_path.parents[2] / "tmp" / f".{ledger_path.stem}.lock"
    return ledger_path.with_name(f".{ledger_path.stem}.lock")


def load_capture_policy(path: Path | None = None) -> CapturePolicy:
    target = path if path is not None else (REPO_ROOT / CAPTURE_POLICY_REL)
    try:
        content, _ = read_regular_bytes(target)
        assert content is not None
        payload = load_strict_json_text(content.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise CapturePolicyError(f"cannot read capture policy: {exc}") from exc
    if not isinstance(payload, dict) or set(payload) != CAPTURE_POLICY_FIELDS:
        raise CapturePolicyError("capture policy fields differ from the contract")
    if not is_strict_int(payload["schema_version"]) or payload["schema_version"] != 1:
        raise CapturePolicyError("capture policy schema_version must be integer 1")
    if not is_nonempty_string(payload["description"]):
        raise CapturePolicyError("capture policy description must be nonempty")
    for field in ("minimum_analysis_words", "minimum_synthesized_pages"):
        if not is_strict_int(payload[field]) or payload[field] < 1:  # type: ignore[operator]
            raise CapturePolicyError(f"capture policy {field} must be a positive integer")
    triggers = payload["promotion_triggers"]
    if (
        not isinstance(triggers, list)
        or not triggers
        or not all(isinstance(v, str) and TRIGGER_NAME_RE.fullmatch(v) for v in triggers)
        or len(triggers) != len(set(triggers))
    ):
        raise CapturePolicyError("capture policy promotion_triggers must be unique nonempty snake-case names")
    return CapturePolicy(payload["minimum_analysis_words"], payload["minimum_synthesized_pages"], tuple(triggers))  # type: ignore[arg-type]


def _valid_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not ISO_TZ_TS_RE.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def validate_qualification_fields(
    boundary: object,
    qualification: object,
    *,
    allowed_triggers: tuple[str, ...] | None = None,
    min_synthesized_pages: int = 1,
) -> list[str]:
    """Validate qualification contract shared by capture_gate and capture_ledger."""
    if not isinstance(qualification, dict) or set(qualification) != QUALIFICATION_FIELDS:
        return ["qualification fields differ from the contract"]
    errors: list[str] = []
    syn, life, trigs, rev = (
        qualification["synthesized_pages"],
        qualification["life_context"],
        qualification["triggers"],
        qualification["reviewed_synthesis"],
    )
    if not is_strict_int(syn) or syn < 0:  # type: ignore[operator]
        errors.append("qualification.synthesized_pages must be a non-negative integer")
    if not isinstance(life, bool):
        errors.append("qualification.life_context must be boolean")
    if (
        not isinstance(trigs, list)
        or not all(
            isinstance(t, str)
            and (t in allowed_triggers if allowed_triggers is not None else bool(TRIGGER_NAME_RE.fullmatch(t)))
            for t in trigs
        )
        or trigs != sorted(set(trigs))
    ):
        errors.append("qualification.triggers must be a sorted unique valid list")
    if not isinstance(rev, bool):
        errors.append("qualification.reviewed_synthesis must be boolean")
    if boundary == "analysis-capture" and not (is_strict_int(syn) and syn >= min_synthesized_pages and life is True):  # type: ignore[operator]
        errors.append(f"analysis-capture must synthesize {min_synthesized_pages}+ pages and have life-context value")
    if boundary == "artifact-promotion" and not trigs:
        errors.append("artifact-promotion requires at least one promotion trigger")
    if boundary == "synthesis-promotion" and rev is not True:
        errors.append("synthesis-promotion requires reviewed_synthesis true")
    return errors


def validate_capture_application(record: object, *, repo_root: Path | None = None) -> list[str]:
    """Validate frozen schema-2/3 capture_application records without coupling to live FS state."""
    _ = repo_root
    if not isinstance(record, dict):
        return ["capture application must be an object"]
    errors: list[str] = []
    if set(record) != APPLICATION_FIELDS:
        errors.append("capture application has missing or unknown fields")
    if record.get("record_type") != "capture_application":
        errors.append("record_type must be capture_application")
    ver = record.get("schema_version")
    if not is_strict_int(ver) or ver not in {2, 3}:
        errors.append("capture application must have schema_version 2 or 3")
    if record.get("application_status") != "applied":
        errors.append("application_status must be applied")
    if not _valid_timestamp(record.get("applied_at")):
        errors.append("applied_at must be ISO-8601 parseable with timezone")
    digest = record.get("authorization_digest")
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        errors.append("authorization_digest must be lowercase SHA-256")
    boundary = record.get("capture_boundary")
    if not isinstance(boundary, str) or boundary not in CAPTURE_APPLICATION_BOUNDARIES:
        errors.append(f"capture_boundary must be one of {sorted(CAPTURE_APPLICATION_BOUNDARIES)}")
    if not is_nonempty_string(record.get("purpose")):
        errors.append("purpose must be a non-empty string")

    errors.extend(validate_qualification_fields(boundary, record.get("qualification")))

    scope = record.get("editable_scope")
    if not isinstance(scope, list) or not scope or not all(is_nonempty_string(i) for i in scope) or scope != sorted(set(scope)):
        errors.append("editable_scope must be a non-empty sorted unique path list")
        scope = []
    primary = record.get("primary_destination")
    if primary not in scope:
        errors.append("primary_destination must be included in editable_scope")
    for item in scope:
        if item == CAPTURE_LEDGER_PATH:
            errors.append(f"{CAPTURE_LEDGER_PATH} is a system output")
            continue
        try:
            validate_repo_path_syntax(
                item,
                allowed_prefixes=LEGACY_LEDGER_ALLOWED_PREFIXES,
                allowed_root_files=LEGACY_LEDGER_ALLOWED_ROOT_FILES,
            )
        except RepoPathError:
            errors.append(f"editable_scope path is outside the capture boundary: {item!r}")
    if boundary == "analysis-capture" and (not isinstance(primary, str) or not is_analyses_path(primary)):
        errors.append("analysis-capture primary destination must be under wiki/analyses/")

    targets = record.get("targets")
    target_paths: list[str] = []
    if not isinstance(targets, list) or not targets:
        errors.append("targets must be a non-empty list")
    else:
        expected_fields = {"path", "preimage_sha256", "postimage_sha256"} | ({"preimage_mode", "postimage_mode"} if ver == 3 else set())
        new_analyses: list[str] = []
        for idx, t in enumerate(targets):
            if not isinstance(t, dict) or set(t) != expected_fields:
                errors.append(f"targets[{idx}] has invalid fields")
                continue
            tpath, pre, post = t.get("path"), t.get("preimage_sha256"), t.get("postimage_sha256")
            if not is_nonempty_string(tpath):
                errors.append(f"targets[{idx}].path must be non-empty")
            else:
                target_paths.append(str(tpath))
                if is_analyses_path(str(tpath)) and pre is None:
                    new_analyses.append(str(tpath))
            if pre is not None and (not isinstance(pre, str) or not SHA256_RE.fullmatch(pre)):
                errors.append(f"targets[{idx}].preimage_sha256 is invalid")
            if not isinstance(post, str) or not SHA256_RE.fullmatch(post):
                errors.append(f"targets[{idx}].postimage_sha256 is invalid")
            if ver == 3:
                pre_m, post_m = t.get("preimage_mode"), t.get("postimage_mode")
                if pre is None:
                    if pre_m is not None:
                        errors.append(f"targets[{idx}].preimage_mode must be null")
                elif not is_strict_int(pre_m) or not 0 <= pre_m <= 0o7777:  # type: ignore[operator]
                    errors.append(f"targets[{idx}].preimage_mode is invalid")
                if not is_strict_int(post_m) or not 0 <= post_m <= 0o7777:  # type: ignore[operator]
                    errors.append(f"targets[{idx}].postimage_mode is invalid")
        if new_analyses and (boundary != "analysis-capture" or new_analyses != [primary]):
            errors.append("new analysis targets require analysis-capture with the new analysis as primary_destination")
    if target_paths != sorted(set(target_paths)) or target_paths != scope:
        errors.append("target paths must exactly match sorted editable_scope")
    return errors


def legacy_prefix_errors(content: bytes, prefix: LegacyPrefix) -> list[str]:
    if prefix.size == 0 and prefix.lines == 0:
        return []
    if len(content) < prefix.size:
        return [f"approval ledger is shorter than the frozen legacy prefix ({len(content)} < {prefix.size} bytes)"]
    head = content[: prefix.size]
    errors: list[str] = []
    if not head.endswith(b"\n") or head.count(b"\n") != prefix.lines:
        errors.append(f"frozen legacy prefix boundary mismatch: expected {prefix.lines} complete lines in {prefix.size} bytes")
    if sha256_bytes(head) != prefix.sha256:
        errors.append("frozen legacy prefix bytes changed")
    return errors


def validate_capture_ledger_text(
    text: str, *, repo_root: Path | None = None, legacy_prefix: LegacyPrefix = FROZEN_LEGACY_PREFIX
) -> LedgerValidation:
    """Validate frozen legacy prefix plus all appended capture_application JSONL records."""
    if text == "":
        return LedgerValidation(("expected exactly one schema record, found 0",), 0, ())
    if not text.strip():
        return LedgerValidation(("ledger is nonempty but contains only whitespace",), 0, ())
    raw_bytes = text.encode("utf-8")
    prefix_errs = legacy_prefix_errors(raw_bytes, legacy_prefix)
    errors = list(prefix_errs)
    if not text.endswith("\n"):
        errors.append("ledger must end with a trailing LF")

    # Fast path: when the SHA-256-pinned frozen prefix matches byte-for-byte,
    # skip re-parsing its immutable leading line(s).
    if legacy_prefix.size > 0 and not prefix_errs:
        tail = raw_bytes[legacy_prefix.size :].decode("utf-8")
        lines = tail.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        start_line = legacy_prefix.lines + 1
        schema_count = 1
        approval_count = legacy_prefix.lines - 1
    else:
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        start_line = 1
        schema_count = 0
        approval_count = 0

    approvals: list[tuple[int, dict[str, object]]] = []
    seen_identities: set[str] = set()
    seen_digests: set[str] = set()
    for line_no, line in enumerate(lines, start=start_line):
        if not line.strip():
            errors.append(f"line {line_no}: blank lines are not allowed")
            continue
        try:
            rec = load_strict_json_text(line)
        except (ValueError, RecursionError) as exc:
            errors.append(f"line {line_no}: invalid JSON: {getattr(exc, 'msg', str(exc))}")
            continue
        if not isinstance(rec, dict):
            errors.append(f"line {line_no}: record must be a JSON object")
            continue
        rtype = rec.get("record_type")
        if rtype == "schema":
            schema_count += 1
            if line_no != 1:
                errors.append(f"line {line_no}: schema record must be the first line")
            if not is_strict_int(rec.get("schema_version")) or rec["schema_version"] != 1:
                errors.append(f"line {line_no}: schema record must have schema_version 1")
            if not is_nonempty_string(rec.get("description")):
                errors.append(f"line {line_no}: schema record must have a description")
            continue
        if not isinstance(rtype, str) or rtype not in APPROVAL_RECORD_TYPES:
            errors.append(f"line {line_no}: unsupported record_type {rtype!r}")
            continue
        approval_count += 1
        if rtype in LEGACY_RECORD_TYPES:
            if line_no > legacy_prefix.lines:
                errors.append(f"line {line_no}: {rtype} records are frozen; new legacy approvals are rejected")
        else:
            errors.extend(f"line {line_no}: {err}" for err in validate_capture_application(rec, repo_root=repo_root))
        identity = json.dumps({k: v for k, v in rec.items() if k not in IDENTITY_EXCLUDE_FIELDS}, sort_keys=True, separators=(",", ":"))
        if identity in seen_identities:
            errors.append(f"line {line_no}: duplicate approval record")
        seen_identities.add(identity)
        approvals.append((line_no, rec))
        digest = rec.get("authorization_digest")
        if isinstance(digest, str):
            if digest in seen_digests:
                errors.append(f"line {line_no}: duplicate capture application authorization_digest")
            seen_digests.add(digest)

    if schema_count != 1:
        errors.append(f"expected exactly one schema record, found {schema_count}")
    return LedgerValidation(tuple(errors), approval_count, tuple(approvals))


def validate_capture_ledger_file(path: Path, *, repo_root: Path | None = None) -> list[str]:
    errors, _ = validate_capture_ledger(path, repo_root=repo_root)
    return errors


def validate_capture_ledger(path: Path, *, repo_root: Path | None = None) -> tuple[list[str], int]:
    try:
        content, _ = read_regular_bytes(path)
        assert content is not None
        text = content.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"cannot read {path}: {exc}"], 0
    inferred_root = repo_root
    if inferred_root is None:
        resolved = path.resolve()
        if len(resolved.parts) >= 3 and resolved.parts[-3:-1] == ("wiki", "_state"):
            inferred_root = resolved.parents[2]
    result = validate_capture_ledger_text(text, repo_root=inferred_root)
    return list(result.errors), result.approval_count


def capture_application_record(
    *,
    authorization_digest: str,
    capture_boundary: str,
    purpose: str,
    qualification: dict[str, object],
    primary_destination: str,
    editable_scope: list[str],
    targets: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "record_type": "capture_application",
        "schema_version": 3,
        "application_status": "applied",
        "applied_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "authorization_digest": authorization_digest,
        "capture_boundary": capture_boundary,
        "purpose": purpose,
        "qualification": qualification,
        "primary_destination": primary_destination,
        "editable_scope": editable_scope,
        "targets": targets,
    }


def parse_and_find_application(
    ledger_bytes: bytes, authorization_digest: str, *, repo_root: Path
) -> tuple[LedgerValidation, dict[str, object] | None]:
    try:
        text = ledger_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CaptureLedgerIntegrityError(f"capture ledger is not valid UTF-8: {exc}") from exc
    validation = validate_capture_ledger_text(text, repo_root=repo_root)
    if validation.errors:
        raise CaptureLedgerIntegrityError(validation.errors)
    prior = next(
        (
            rec
            for _, rec in validation.approvals
            if rec.get("record_type") == "capture_application"
            and rec.get("authorization_digest") == authorization_digest
        ),
        None,
    )
    return validation, prior


def append_application_to_ledger(ledger_bytes: bytes, record: dict[str, object], *, repo_root: Path) -> bytes:
    if ledger_bytes and not ledger_bytes.endswith(b"\n"):
        raise CaptureLedgerIntegrityError("existing ledger bytes must end with LF")
    if problems := validate_capture_application(record, repo_root=repo_root):
        raise CaptureLedgerIntegrityError([f"candidate: {p}" for p in problems])
    line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return ledger_bytes + line + b"\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate wiki/_state/capture-runs.jsonl.")
    ap.add_argument("path", nargs="?", default=str(DEFAULT_LEDGER), help="JSONL approval ledger to validate.")
    ap.add_argument("--repo-root", type=Path, default=None)
    args = ap.parse_args(argv)
    errors, count = validate_capture_ledger(Path(args.path), repo_root=args.repo_root)
    if errors:
        print("Approval ledger validation failed:")
        for err in errors:
            print(f"- {err}")
        return 1
    print(f"Approval ledger validation passed: {count} approved record(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
