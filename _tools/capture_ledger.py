#!/usr/bin/env python3
"""Policy, validation, and record rendering for wiki/_state/capture-runs.jsonl."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from _durable_files import read_regular_bytes
from _repo_paths import MAY_CREATE_FILE, RepoPathError, resolve_repo_path
from _strict_json import reject_duplicate_json_keys


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = Path("wiki/_state/capture-runs.jsonl")
CAPTURE_POLICY_REL = Path("_meta/capture-policy.json")
ANALYSES_PREFIX = "wiki/analyses/"

ALLOWED_ROOTS = ("wiki/", "_meta/", "_tools/", "workflows/", ".agents/")
ALLOWED_ROOT_FILES = {"AGENTS.md", "README.md"}
LEGACY_LEDGER_ALLOWED_ROOTS = ALLOWED_ROOTS + ("scripts/", ".claude/")
LEGACY_LEDGER_ALLOWED_ROOT_FILES = ALLOWED_ROOT_FILES | {"CLAUDE.md", "GEMINI.md", "CONTEXT.md", "REFERENCES.md"}
APPROVAL_RECORD_TYPES = frozenset(
    {"capture_approval", "synthesis_approval", "capture_application"}
)
LEGACY_RECORD_TYPES = frozenset({"capture_approval", "synthesis_approval"})
CAPTURE_APPLICATION_BOUNDARIES = frozenset(
    {"analysis-capture", "artifact-promotion", "synthesis-promotion"}
)
QUALIFICATION_FIELDS = {
    "synthesized_pages", "life_context", "triggers", "reviewed_synthesis",
}
CAPTURE_POLICY_FIELDS = {
    "schema_version", "description", "minimum_analysis_words",
    "minimum_synthesized_pages", "promotion_triggers",
}
FROZEN_APPLICATION_PROMOTION_TRIGGERS = frozenset({
    "reusable_distinction", "ranking_or_framework", "open_question_resolution",
    "future_agent_behavior", "existing_page_update",
})
FROZEN_APPLICATION_MINIMUM_SYNTHESIZED_PAGES = 3
IDENTITY_EXCLUDE_FIELDS = {
    "approved_at", "applied_at", "run_id", "word_count_source", "word_count_path",
}
CAPTURE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TRIGGER_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*\Z")


class CapturePolicyError(ValueError):
    """The current capture admission policy is missing or malformed."""


class CaptureLedgerIntegrityError(ValueError):
    """The mixed approval ledger or candidate application is invalid."""

    def __init__(self, failures: str | list[str] | tuple[str, ...]) -> None:
        normalized = (failures,) if isinstance(failures, str) else tuple(failures)
        self.failures = normalized
        super().__init__("capture ledger integrity check failed: " + "; ".join(normalized))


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
class ValidatedApprovalLine:
    record: dict[str, object]
    line_no: int


@dataclass(frozen=True)
class LedgerValidation:
    errors: tuple[str, ...]
    approval_count: int
    approvals: tuple[ValidatedApprovalLine, ...]


def is_nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_analyses_path(path: str) -> bool:
    lowered = path.lower()
    return lowered.startswith(ANALYSES_PREFIX) or lowered == ANALYSES_PREFIX.rstrip("/")


def approval_lock_path(ledger_path: Path, *, repo_root: Path | None = None) -> Path:
    if repo_root is not None:
        return Path(repo_root) / "tmp" / f".{ledger_path.stem}.lock"
    if len(ledger_path.parts) >= 3 and ledger_path.parts[-3:-1] == ("wiki", "_state"):
        return ledger_path.parents[2] / "tmp" / f".{ledger_path.stem}.lock"
    return ledger_path.with_name(f".{ledger_path.stem}.lock")


def load_capture_policy(path: Path | None = None) -> CapturePolicy:
    """Load the current capture admission policy JSON."""
    target = path if path is not None else (REPO_ROOT / CAPTURE_POLICY_REL)
    try:
        content, _ = read_regular_bytes(target)
        assert content is not None
        payload = json.loads(content.decode("utf-8"), object_pairs_hook=reject_duplicate_json_keys)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise CapturePolicyError(f"cannot read capture policy: {exc}") from exc
    if not isinstance(payload, dict) or set(payload) != CAPTURE_POLICY_FIELDS:
        raise CapturePolicyError("capture policy fields differ from the contract")
    if not is_strict_int(payload["schema_version"]) or payload["schema_version"] != 1:
        raise CapturePolicyError("capture policy schema_version must be integer 1")
    if not is_nonempty_string(payload["description"]):
        raise CapturePolicyError("capture policy description must be nonempty")
    for field in ("minimum_analysis_words", "minimum_synthesized_pages"):
        value = payload[field]
        if not is_strict_int(value) or value < 1:
            raise CapturePolicyError(f"capture policy {field} must be a positive integer")
    triggers = payload["promotion_triggers"]
    if (
        not isinstance(triggers, list) or not triggers
        or not all(isinstance(v, str) and TRIGGER_NAME_RE.fullmatch(v) for v in triggers)
        or len(triggers) != len(set(triggers))
    ):
        raise CapturePolicyError("capture policy promotion_triggers must be unique nonempty snake-case names")
    return CapturePolicy(
        minimum_analysis_words=payload["minimum_analysis_words"],
        minimum_synthesized_pages=payload["minimum_synthesized_pages"],
        promotion_triggers=tuple(triggers),
    )


def _valid_timestamp(value: object) -> bool:
    if not is_nonempty_string(value):
        return False
    assert isinstance(value, str)
    normalized = value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(normalized)
    except ValueError:
        return False
    return True


def validate_capture_application(
    record: object, *, repo_root: Path | None = None
) -> list[str]:
    """Validate frozen schema-2/3 capture_application records."""
    if not isinstance(record, dict):
        return ["capture application must be an object"]
    fields = {
        "record_type", "schema_version", "application_status", "applied_at",
        "authorization_digest", "capture_boundary", "purpose", "qualification",
        "primary_destination", "editable_scope", "targets",
    }
    errors: list[str] = []
    if set(record) != fields:
        errors.append("capture application has missing or unknown fields")
    if record.get("record_type") != "capture_application":
        errors.append("record_type must be capture_application")
    schema_version = record.get("schema_version")
    if not is_strict_int(schema_version) or schema_version not in {2, 3}:
        errors.append("capture application must have schema_version 2 or 3")
    if record.get("application_status") != "applied":
        errors.append("application_status must be applied")
    if not _valid_timestamp(record.get("applied_at")):
        errors.append("applied_at must be ISO-8601 parseable")
    digest = record.get("authorization_digest")
    if not isinstance(digest, str) or not CAPTURE_SHA256_RE.fullmatch(digest):
        errors.append("authorization_digest must be lowercase SHA-256")
    boundary = record.get("capture_boundary")
    if not isinstance(boundary, str) or boundary not in CAPTURE_APPLICATION_BOUNDARIES:
        errors.append(f"capture_boundary must be one of {sorted(CAPTURE_APPLICATION_BOUNDARIES)}")
    if not is_nonempty_string(record.get("purpose")):
        errors.append("purpose must be a non-empty string")

    qualification = record.get("qualification")
    if not isinstance(qualification, dict) or set(qualification) != QUALIFICATION_FIELDS:
        errors.append("qualification fields differ from the contract")
        qualification = {}
    synthesized = qualification.get("synthesized_pages")
    life_context = qualification.get("life_context")
    triggers = qualification.get("triggers")
    reviewed = qualification.get("reviewed_synthesis")
    if not is_strict_int(synthesized) or synthesized < 0:
        errors.append("qualification.synthesized_pages must be a non-negative integer")
    if not isinstance(life_context, bool):
        errors.append("qualification.life_context must be boolean")
    if (
        not isinstance(triggers, list)
        or not all(isinstance(item, str) and item in FROZEN_APPLICATION_PROMOTION_TRIGGERS for item in triggers)
        or triggers != sorted(set(triggers))
    ):
        errors.append("qualification.triggers must be a sorted unique valid list")
    if not isinstance(reviewed, bool):
        errors.append("qualification.reviewed_synthesis must be boolean")
    if boundary == "analysis-capture" and not (
        is_strict_int(synthesized)
        and synthesized >= FROZEN_APPLICATION_MINIMUM_SYNTHESIZED_PAGES
        and life_context is True
    ):
        errors.append("analysis-capture must synthesize 3+ pages and have life-context value")
    if boundary == "artifact-promotion" and not triggers:
        errors.append("artifact-promotion requires at least one promotion trigger")
    if boundary == "synthesis-promotion" and reviewed is not True:
        errors.append("synthesis-promotion requires reviewed_synthesis true")

    scope = record.get("editable_scope")
    if (
        not isinstance(scope, list) or not scope
        or not all(is_nonempty_string(item) for item in scope)
        or scope != sorted(set(scope))
    ):
        errors.append("editable_scope must be a non-empty sorted unique path list")
        scope = []
    primary = record.get("primary_destination")
    if primary not in scope:
        errors.append("primary_destination must be included in editable_scope")
    root = (repo_root or REPO_ROOT).resolve()
    for item in scope:
        try:
            resolve_repo_path(
                item,
                repo_root=root,
                allowed_prefixes=tuple(prefix.rstrip("/") for prefix in LEGACY_LEDGER_ALLOWED_ROOTS),
                allowed_root_files=LEGACY_LEDGER_ALLOWED_ROOT_FILES,
                mode=MAY_CREATE_FILE,
            )
        except RepoPathError:
            errors.append(f"editable_scope path is outside the capture boundary: {item!r}")
    if boundary == "analysis-capture" and (
        not isinstance(primary, str) or not is_analyses_path(primary)
    ):
        errors.append("analysis-capture primary destination must be under wiki/analyses/")

    targets = record.get("targets")
    target_paths: list[str] = []
    if not isinstance(targets, list) or not targets:
        errors.append("targets must be a non-empty list")
    else:
        for index, target in enumerate(targets):
            expected_fields = {"path", "preimage_sha256", "postimage_sha256"}
            if schema_version == 3:
                expected_fields |= {"preimage_mode", "postimage_mode"}
            if not isinstance(target, dict) or set(target) != expected_fields:
                errors.append(f"targets[{index}] has invalid fields")
                continue
            tpath = target.get("path")
            if not is_nonempty_string(tpath):
                errors.append(f"targets[{index}].path must be non-empty")
            else:
                target_paths.append(str(tpath))
            preimage = target.get("preimage_sha256")
            postimage = target.get("postimage_sha256")
            if preimage is not None and (not isinstance(preimage, str) or not CAPTURE_SHA256_RE.fullmatch(preimage)):
                errors.append(f"targets[{index}].preimage_sha256 is invalid")
            if not isinstance(postimage, str) or not CAPTURE_SHA256_RE.fullmatch(postimage):
                errors.append(f"targets[{index}].postimage_sha256 is invalid")
            if schema_version == 3:
                pre_mode = target.get("preimage_mode")
                post_mode = target.get("postimage_mode")
                if preimage is None:
                    if pre_mode is not None:
                        errors.append(f"targets[{index}].preimage_mode must be null")
                elif not is_strict_int(pre_mode) or not 0 <= pre_mode <= 0o7777:
                    errors.append(f"targets[{index}].preimage_mode is invalid")
                if not is_strict_int(post_mode) or not 0 <= post_mode <= 0o7777:
                    errors.append(f"targets[{index}].postimage_mode is invalid")
    if target_paths != sorted(set(target_paths)) or target_paths != scope:
        errors.append("target paths must exactly match sorted editable_scope")
    return errors


def _json_nesting_exceeds(value: object, maximum_depth: int = 128) -> bool:
    pending: list[tuple[object, int]] = [(value, 0)]
    while pending:
        current, depth = pending.pop()
        if depth > maximum_depth:
            return True
        if isinstance(current, dict):
            pending.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            pending.extend((item, depth + 1) for item in current)
    return False


def _approval_identity(record: dict[str, object]) -> str:
    filtered = {k: v for k, v in record.items() if k not in IDENTITY_EXCLUDE_FIELDS}
    return json.dumps(filtered, sort_keys=True, separators=(",", ":"))


def validate_ledger_text(
    text: str,
    record_types: set[str] | frozenset[str],
    validate_record: Callable[[dict[str, object]], list[str]],
) -> LedgerValidation:
    """Validate structural and record-level JSONL invariants."""
    if text == "":
        return LedgerValidation(("expected exactly one schema record, found 0",), 0, ())
    if not text.strip():
        return LedgerValidation(("ledger is nonempty but contains only whitespace",), 0, ())
    errors: list[str] = []
    if not text.endswith("\n"):
        errors.append("ledger must end with a trailing LF")

    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()

    approvals: list[ValidatedApprovalLine] = []
    seen_identities: set[str] = set()
    seen_digests: set[str] = set()
    schema_count = 0
    approval_count = 0
    for line_no, line in enumerate(lines, start=1):
        if not line.strip():
            errors.append(f"line {line_no}: blank lines are not allowed")
            continue
        try:
            record = json.loads(line, object_pairs_hook=reject_duplicate_json_keys)
        except (ValueError, RecursionError) as exc:
            detail = getattr(exc, "msg", str(exc))
            errors.append(f"line {line_no}: invalid JSON: {detail}")
            continue
        if _json_nesting_exceeds(record):
            errors.append(f"line {line_no}: invalid JSON: maximum nesting depth exceeded")
            continue
        if not isinstance(record, dict):
            errors.append(f"line {line_no}: record must be a JSON object")
            continue

        record_type = record.get("record_type")
        if record_type == "schema":
            schema_count += 1
            if line_no != 1:
                errors.append(f"line {line_no}: schema record must be the first line")
            if not is_strict_int(record.get("schema_version")) or record["schema_version"] != 1:
                errors.append(f"line {line_no}: schema record must have schema_version 1")
            if not is_nonempty_string(record.get("description")):
                errors.append(f"line {line_no}: schema record must have a description")
            continue
        if not isinstance(record_type, str) or record_type not in record_types:
            errors.append(f"line {line_no}: unsupported record_type {record_type!r}")
            continue

        approval_count += 1
        errors.extend(f"line {line_no}: {err}" for err in validate_record(record))
        try:
            identity = _approval_identity(record)
        except (TypeError, ValueError, RecursionError) as exc:
            errors.append(f"line {line_no}: approval identity is not canonicalizable: {exc}")
        else:
            if identity in seen_identities:
                errors.append(f"line {line_no}: duplicate approval record")
            seen_identities.add(identity)
        approvals.append(ValidatedApprovalLine(record=record, line_no=line_no))
        digest = record.get("authorization_digest")
        if isinstance(digest, str):
            if digest in seen_digests:
                errors.append(f"line {line_no}: duplicate capture application authorization_digest")
            seen_digests.add(digest)

    if schema_count != 1:
        errors.append(f"expected exactly one schema record, found {schema_count}")
    return LedgerValidation(tuple(errors), approval_count, tuple(approvals))


def legacy_prefix_errors(content: bytes, prefix: LegacyPrefix) -> list[str]:
    if len(content) < prefix.size:
        return [
            f"approval ledger is shorter than the frozen legacy prefix "
            f"({len(content)} < {prefix.size} bytes)"
        ]
    head = content[: prefix.size]
    errors: list[str] = []
    if not head.endswith(b"\n") or head.count(b"\n") != prefix.lines:
        errors.append(
            f"frozen legacy prefix boundary mismatch: expected {prefix.lines} "
            f"complete lines in the first {prefix.size} bytes"
        )
    if hashlib.sha256(head).hexdigest() != prefix.sha256:
        errors.append("frozen legacy prefix bytes changed")
    return errors


def validate_approval(
    record: object, *, repo_root: Path | None = None
) -> list[str]:
    if not isinstance(record, dict):
        return ["approval record must be an object"]
    if record.get("record_type") in LEGACY_RECORD_TYPES:
        return []
    if record.get("record_type") == "capture_application":
        return validate_capture_application(record, repo_root=repo_root)
    return [f"unsupported record_type {record.get('record_type')!r}"]


def validate_capture_ledger_text(
    text: str,
    *,
    repo_root: Path | None = None,
    legacy_prefix: LegacyPrefix = FROZEN_LEGACY_PREFIX,
) -> LedgerValidation:
    """Single validation entry point for CLI and capture_gate callers."""
    errors = legacy_prefix_errors(text.encode("utf-8"), legacy_prefix)
    result = validate_ledger_text(
        text,
        APPROVAL_RECORD_TYPES,
        lambda record: validate_approval(record, repo_root=repo_root),
    )
    errors.extend(result.errors)
    errors.extend(
        f"line {item.line_no}: {item.record.get('record_type')} records are frozen; "
        "new legacy approvals are rejected"
        for item in result.approvals
        if item.record.get("record_type") in LEGACY_RECORD_TYPES
        and item.line_no > legacy_prefix.lines
    )
    return LedgerValidation(tuple(errors), result.approval_count, result.approvals)


def validate_capture_ledger(
    path: Path, *, repo_root: Path | None = None
) -> tuple[list[str], int]:
    try:
        content, _ = read_regular_bytes(path)
    except OSError as exc:
        return [f"cannot read {path}: {exc}"], 0
    assert content is not None
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"{path} is not valid UTF-8: {exc}"], 0
    inferred_root = repo_root
    if inferred_root is None:
        resolved = path.resolve()
        if len(resolved.parts) >= 3 and resolved.parts[-3:-1] == ("wiki", "_state"):
            inferred_root = resolved.parents[2]
        elif resolved.parent.name == "scripts":
            inferred_root = resolved.parent.parent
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
        "applied_at": (
            datetime.now(timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        ),
        "authorization_digest": authorization_digest,
        "capture_boundary": capture_boundary,
        "purpose": purpose,
        "qualification": qualification,
        "primary_destination": primary_destination,
        "editable_scope": editable_scope,
        "targets": targets,
    }


def parse_and_find_application(
    ledger_bytes: bytes,
    authorization_digest: str,
    *,
    repo_root: Path,
) -> tuple[LedgerValidation, dict[str, object] | None]:
    """Validate existing ledger bytes once and locate any matching prior application."""
    try:
        text = ledger_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CaptureLedgerIntegrityError(f"capture ledger is not valid UTF-8: {exc}") from exc
    validation = validate_capture_ledger_text(text, repo_root=repo_root)
    if validation.errors:
        raise CaptureLedgerIntegrityError(validation.errors)
    matches = [
        item.record
        for item in validation.approvals
        if item.record.get("record_type") == "capture_application"
        and item.record.get("authorization_digest") == authorization_digest
    ]
    if len(matches) > 1:
        raise CaptureLedgerIntegrityError("capture ledger repeats one authorization digest")
    return validation, (matches[0] if matches else None)


def append_application_to_ledger(
    ledger_bytes: bytes,
    record: dict[str, object],
    *,
    repo_root: Path,
) -> bytes:
    """Validate candidate record and append one canonical JSONL line."""
    problems = validate_capture_application(record, repo_root=repo_root)
    if problems:
        raise CaptureLedgerIntegrityError([f"candidate: {p}" for p in problems])
    line = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return ledger_bytes + line + b"\n"


def render_capture_application_ledger(
    ledger_bytes: bytes,
    record: dict[str, object],
    *,
    repo_root: Path,
) -> bytes:
    """Validate existing ledger bytes, append one candidate record, and verify result."""
    sep = b"" if (not ledger_bytes or ledger_bytes.endswith(b"\n")) else b"\n"
    projected = append_application_to_ledger(ledger_bytes + sep, record, repo_root=repo_root)
    try:
        projected_text = projected.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CaptureLedgerIntegrityError(f"capture ledger is not valid UTF-8: {exc}") from exc
    validation = validate_capture_ledger_text(projected_text, repo_root=repo_root)
    if validation.errors:
        raise CaptureLedgerIntegrityError(validation.errors)
    return projected


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate wiki/_state/capture-runs.jsonl.")
    ap.add_argument(
        "path",
        nargs="?",
        default=str(DEFAULT_LEDGER),
        help="JSONL approval ledger to validate.",
    )
    ap.add_argument("--repo-root", type=Path, default=None)
    args = ap.parse_args(argv)
    errors, approval_count = validate_capture_ledger(Path(args.path), repo_root=args.repo_root)
    if errors:
        print("Approval ledger validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"Approval ledger validation passed: {approval_count} approved record(s)")
    return 0


__all__ = [
    "ALLOWED_ROOT_FILES",
    "ALLOWED_ROOTS",
    "ANALYSES_PREFIX",
    "APPROVAL_RECORD_TYPES",
    "CAPTURE_APPLICATION_BOUNDARIES",
    "CAPTURE_POLICY_REL",
    "CaptureLedgerIntegrityError",
    "CapturePolicy",
    "CapturePolicyError",
    "DEFAULT_LEDGER",
    "FROZEN_LEGACY_PREFIX",
    "LedgerValidation",
    "LegacyPrefix",
    "QUALIFICATION_FIELDS",
    "append_application_to_ledger",
    "approval_lock_path",
    "capture_application_record",
    "is_analyses_path",
    "is_nonempty_string",
    "is_strict_int",
    "legacy_prefix_errors",
    "load_capture_policy",
    "parse_and_find_application",
    "render_capture_application_ledger",
    "validate_approval",
    "validate_capture_application",
    "validate_capture_ledger",
    "validate_capture_ledger_text",
    "validate_ledger_text",
]


if __name__ == "__main__":
    sys.exit(main())
