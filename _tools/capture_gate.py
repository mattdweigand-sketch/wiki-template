#!/usr/bin/env python3
"""Prepare, preview, or atomically apply one exact approved wiki capture proposal."""

from __future__ import annotations

import argparse
import base64
import json
import re
import stat
import sys
from pathlib import Path

from _durable_files import (
    DuplicateJsonKeyError,
    DurableFileError,
    SHA256_RE,
    atomic_write_batch,
    exclusive_write_bytes,
    is_strict_int,
    load_strict_json_text,
    read_regular_bytes,
    require_safe_parent,
    require_single_link_regular,
    sha256_bytes,
    stable_lock,
)
from _repo_paths import EXISTING_FILE, MAY_CREATE_FILE, RepoPathError, resolve_repo_path
from _wiki_parse import evidentiary_view
from capture_ledger import (
    ALLOWED_ROOT_FILES,
    ALLOWED_ROOT_PREFIXES,
    CAPTURE_APPLICATION_BOUNDARIES,
    CAPTURE_LEDGER_PATH,
    CAPTURE_POLICY_REL,
    CaptureLedgerIntegrityError,
    CapturePolicy,
    CapturePolicyError,
    append_application_to_ledger,
    approval_lock_path,
    capture_application_record,
    is_analyses_path,
    load_capture_policy,
    parse_and_find_application,
    validate_qualification_fields,
)
from wiki_registries import CatalogError, load_entity_catalog

PROPOSAL_FIELDS = frozenset({
    "schema_version", "capture_boundary", "purpose", "qualification",
    "primary_destination", "editable_scope", "targets",
})
PROPOSAL_TARGET_FIELDS = frozenset({
    "destination", "expected_preimage", "expected_preimage_mode",
    "staged_path", "postimage_sha256", "postimage_mode",
})
PREPARATION_INPUT_FIELDS = frozenset({
    "schema_version", "capture_boundary", "purpose", "qualification", "primary_destination", "targets",
})


class CaptureProposalError(ValueError):
    """The proposal does not name one safe, exact application."""


def canonical_json_bytes(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def _tmp_existing_path(root: Path, path: str) -> str:
    rel = resolve_repo_path(path, repo_root=root, allowed_prefixes=("tmp",), mode=EXISTING_FILE, resolved_root=root)
    require_safe_parent(root / rel, root=root)
    return rel


def _load_governed_folders(root: Path) -> frozenset[str]:
    catalog_path = root / "_meta/entity-catalog.json"
    try:
        require_single_link_regular(catalog_path, root=root)
        return frozenset(load_entity_catalog(catalog_path).folder_types)
    except (DurableFileError, CatalogError) as exc:
        raise CaptureProposalError(f"cannot validate entity folder: {exc}") from exc


def _check_destination_parent(
    root: Path, destination: str, *, governed_folders: frozenset[str] | None = None
) -> tuple[bool, frozenset[str] | None]:
    """Verify destination's parent is safe, allowing an absent one-level governed wiki folder."""
    dest_path = root / destination
    try:
        require_safe_parent(dest_path, root=root)
        return False, governed_folders
    except DurableFileError:
        parts = destination.split("/")
        if len(parts) != 3 or parts[0] != "wiki":
            raise
        if governed_folders is None:
            governed_folders = _load_governed_folders(root)
        if parts[1] not in governed_folders:
            raise
        parent = dest_path.parent
        require_safe_parent(parent, root=root)
        try:
            parent.lstat()
        except FileNotFoundError:
            return True, governed_folders
        except OSError as exc:
            raise DurableFileError(f"parent directory unreadable: {parent}: {exc}") from exc
        raise


def _preview_content(value: bytes) -> dict[str, str]:
    try:
        return {"content_utf8": value.decode("utf-8")}
    except UnicodeDecodeError:
        return {"bytes_base64": base64.b64encode(value).decode("ascii")}


def _validate_qualification(
    descriptor: dict[str, object], prepared_targets: list[dict[str, object]], policy: CapturePolicy
) -> None:
    boundary = descriptor["capture_boundary"]
    if errs := validate_qualification_fields(
        boundary,
        descriptor.get("qualification"),
        allowed_triggers=policy.promotion_triggers,
        min_synthesized_pages=policy.minimum_synthesized_pages,
    ):
        raise CaptureProposalError(errs[0])
    primary = str(descriptor["primary_destination"])
    new_analyses = [
        str(t["destination"])
        for t in prepared_targets
        if is_analyses_path(str(t["destination"])) and t["expected_preimage"] == "ABSENT"
    ]
    if new_analyses:
        if boundary != "analysis-capture":
            raise CaptureProposalError(
                "new analysis targets require analysis-capture; promotion may update only existing analysis pages"
            )
        if new_analyses != [primary]:
            raise CaptureProposalError(
                "one new analysis is allowed and must be primary; prepare separate proposals"
            )
    if boundary == "analysis-capture":
        if not is_analyses_path(primary):
            raise CaptureProposalError("analysis-capture primary destination must be under wiki/analyses/")
        primary_target = next(t for t in prepared_targets if t["destination"] == primary)
        try:
            prose = evidentiary_view(primary_target["postimage"].decode("utf-8"))  # type: ignore[union-attr]
        except UnicodeDecodeError as exc:
            raise CaptureProposalError("analysis-capture primary postimage must be UTF-8 text") from exc
        word_count = len(re.findall(r"\w+", prose))
        if word_count < policy.minimum_analysis_words:
            raise CaptureProposalError(
                f"analysis-capture requires at least {policy.minimum_analysis_words} prose words "
                f"(got {word_count}), {policy.minimum_synthesized_pages}+ declared synthesized pages, and life-context value"
            )


def _prepare_capture_descriptor(
    root: Path, descriptor_relative: str, descriptor_bytes: bytes, *, include_preview: bool = True
) -> dict[str, object]:
    policy = load_capture_policy(root / CAPTURE_POLICY_REL)
    try:
        descriptor = load_strict_json_text(descriptor_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, DuplicateJsonKeyError, RecursionError) as exc:
        raise CaptureProposalError(f"invalid proposal descriptor: {exc}") from exc
    if not isinstance(descriptor, dict) or set(descriptor) != PROPOSAL_FIELDS:
        raise CaptureProposalError("proposal descriptor has missing or unknown fields")
    try:
        canonical = canonical_json_bytes(descriptor)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CaptureProposalError(f"invalid proposal descriptor: {exc}") from exc
    if descriptor_bytes != canonical:
        raise CaptureProposalError("proposal descriptor must be canonical JSON with one trailing LF")
    if not is_strict_int(descriptor.get("schema_version")) or descriptor["schema_version"] != 2:
        raise CaptureProposalError("schema_version must be integer 2")
    boundary = descriptor.get("capture_boundary")
    if not isinstance(boundary, str) or boundary not in CAPTURE_APPLICATION_BOUNDARIES:
        raise CaptureProposalError(f"capture_boundary must be one of {sorted(CAPTURE_APPLICATION_BOUNDARIES)}")
    if not isinstance(descriptor.get("purpose"), str) or not descriptor["purpose"].strip():
        raise CaptureProposalError("purpose must be a non-empty string")

    scope = descriptor.get("editable_scope")
    if not isinstance(scope, list) or not scope or not all(isinstance(p, str) and p for p in scope) or scope != sorted(set(scope)):
        raise CaptureProposalError("editable_scope must be a non-empty sorted unique list")
    if CAPTURE_LEDGER_PATH in scope:
        raise CaptureProposalError(f"{CAPTURE_LEDGER_PATH} is a system output")
    governed_folders: frozenset[str] | None = None
    for dest in scope:
        resolved = resolve_repo_path(
            dest, repo_root=root, allowed_prefixes=ALLOWED_ROOT_PREFIXES,
            allowed_root_files=ALLOWED_ROOT_FILES, mode=MAY_CREATE_FILE, resolved_root=root,
        )
        _, governed_folders = _check_destination_parent(root, resolved, governed_folders=governed_folders)
    primary = descriptor.get("primary_destination")
    if not isinstance(primary, str) or primary not in scope:
        raise CaptureProposalError("primary_destination must name one editable_scope path")

    raw_targets = descriptor.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise CaptureProposalError("targets must be a non-empty list")
    prepared_targets: list[dict[str, object]] = []
    for idx, t in enumerate(raw_targets):
        if not isinstance(t, dict) or set(t) != PROPOSAL_TARGET_FIELDS:
            raise CaptureProposalError(f"targets[{idx}] has missing or unknown fields")
        dest, staged_path = t["destination"], t["staged_path"]
        if not isinstance(dest, str) or not isinstance(staged_path, str):
            raise CaptureProposalError(f"targets[{idx}] paths must be strings")
        staged_rel = _tmp_existing_path(root, staged_path)
        staged_bytes, staged_info = read_regular_bytes(root / staged_rel, root=root)
        assert staged_bytes is not None and staged_info is not None
        post_sha, post_mode = t["postimage_sha256"], t["postimage_mode"]
        if not isinstance(post_sha, str) or not SHA256_RE.fullmatch(post_sha):
            raise CaptureProposalError(f"targets[{idx}].postimage_sha256 is invalid")
        if sha256_bytes(staged_bytes) != post_sha:
            raise CaptureProposalError(f"staged postimage hash mismatch: {staged_rel}")
        if not is_strict_int(post_mode) or not 0 <= post_mode <= 0o7777:  # type: ignore[operator]
            raise CaptureProposalError(f"targets[{idx}].postimage_mode is invalid")
        if stat.S_IMODE(staged_info.st_mode) != post_mode:
            raise CaptureProposalError(f"staged postimage mode mismatch: {staged_rel}")
        expected, exp_mode = t["expected_preimage"], t["expected_preimage_mode"]
        if expected != "ABSENT" and (not isinstance(expected, str) or not SHA256_RE.fullmatch(expected)):
            raise CaptureProposalError(f"targets[{idx}].expected_preimage is invalid")
        if expected == "ABSENT":
            if exp_mode is not None:
                raise CaptureProposalError(f"targets[{idx}].expected_preimage_mode must be null for ABSENT")
        elif not is_strict_int(exp_mode) or not 0 <= exp_mode <= 0o7777:  # type: ignore[operator]
            raise CaptureProposalError(f"targets[{idx}].expected_preimage_mode is invalid")
        prepared_targets.append({
            "destination": dest, "expected_preimage": expected, "expected_preimage_mode": exp_mode,
            "staged_path": staged_rel, "postimage_sha256": post_sha, "postimage_mode": post_mode,
            "postimage": staged_bytes,
        })
    dests = [str(t["destination"]) for t in prepared_targets]
    if dests != sorted(set(dests)) or dests != scope:
        raise CaptureProposalError("target destinations must exactly match sorted editable_scope")
    _validate_qualification(descriptor, prepared_targets, policy)

    projection = {
        "descriptor": descriptor,
        "postimages": [
            {"destination": t["destination"], "bytes_base64": base64.b64encode(t["postimage"]).decode("ascii"), "mode": t["postimage_mode"]}  # type: ignore[arg-type]
            for t in prepared_targets
        ],
    }
    digest = sha256_bytes(canonical_json_bytes(projection))
    result: dict[str, object] = {
        "descriptor_path": descriptor_relative,
        "descriptor_bytes": descriptor_bytes,
        "descriptor": descriptor,
        "targets": prepared_targets,
        "authorization_digest": digest,
    }
    if include_preview:
        result["preview"] = {
            "result_code": "APPROVAL_REQUIRED",
            "authorization_digest": digest,
            "capture_boundary": boundary,
            "purpose": descriptor["purpose"],
            "qualification": descriptor["qualification"],
            "primary_destination": primary,
            "editable_scope": scope,
            "targets": [
                {
                    "destination": t["destination"], "expected_preimage": t["expected_preimage"],
                    "expected_preimage_mode": t["expected_preimage_mode"],
                    "postimage_sha256": t["postimage_sha256"], "postimage_mode": t["postimage_mode"],
                    **_preview_content(t["postimage"]),  # type: ignore[arg-type]
                }
                for t in prepared_targets
            ],
        }
    return result


def prepare_capture_proposal(repo_root: Path, descriptor_path: str, *, include_preview: bool = True) -> dict[str, object]:
    root = repo_root.resolve()
    rel = _tmp_existing_path(root, descriptor_path)
    data, _ = read_regular_bytes(root / rel, root=root)
    assert data is not None
    return _prepare_capture_descriptor(root, rel, data, include_preview=include_preview)


def create_capture_proposal(repo_root: Path, input_path: str, output_path: str) -> dict[str, object]:
    root = repo_root.resolve()
    input_rel = _tmp_existing_path(root, input_path)
    output_rel = resolve_repo_path(output_path, repo_root=root, allowed_prefixes=("tmp",), mode=MAY_CREATE_FILE, resolved_root=root)
    output = root / output_rel
    require_safe_parent(output, root=root)
    if output.exists() or output.is_symlink():
        raise CaptureProposalError(f"proposal output must be absent: {output_rel}")
    input_bytes, _ = read_regular_bytes(root / input_rel, root=root)
    assert input_bytes is not None
    try:
        choices = load_strict_json_text(input_bytes.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CaptureProposalError(f"invalid preparation input: {exc}") from exc
    if not isinstance(choices, dict) or set(choices) != PREPARATION_INPUT_FIELDS:
        raise CaptureProposalError("preparation input has missing or unknown fields")
    if not is_strict_int(choices["schema_version"]) or choices["schema_version"] != 1:
        raise CaptureProposalError("preparation input schema_version must be integer 1")
    targets = choices["targets"]
    if not isinstance(targets, list) or not targets:
        raise CaptureProposalError("preparation targets must be a nonempty list")

    prepared_targets: list[dict[str, object]] = []
    governed_folders: frozenset[str] | None = None
    for idx, t in enumerate(targets):
        if not isinstance(t, dict) or set(t) != {"destination", "staged_path"}:
            raise CaptureProposalError(f"preparation targets[{idx}] must contain only destination/staged_path")
        dest = resolve_repo_path(
            t["destination"], repo_root=root, allowed_prefixes=ALLOWED_ROOT_PREFIXES,
            allowed_root_files=ALLOWED_ROOT_FILES, mode=MAY_CREATE_FILE, resolved_root=root,
        )
        parent_missing, governed_folders = _check_destination_parent(root, dest, governed_folders=governed_folders)
        staged_rel = _tmp_existing_path(root, t["staged_path"])
        postimage, post_info = read_regular_bytes(root / staged_rel, root=root)
        if parent_missing:
            preimage, pre_info = None, None
        else:
            preimage, pre_info = read_regular_bytes(root / dest, allow_missing=True, root=root)
        assert postimage is not None and post_info is not None
        prepared_targets.append({
            "destination": dest, "staged_path": staged_rel,
            "expected_preimage": "ABSENT" if preimage is None else sha256_bytes(preimage),
            "expected_preimage_mode": None if pre_info is None else stat.S_IMODE(pre_info.st_mode),
            "postimage_sha256": sha256_bytes(postimage),
            "postimage_mode": stat.S_IMODE(post_info.st_mode),
        })
    prepared_targets.sort(key=lambda item: str(item["destination"]))
    proposal = {**choices, "schema_version": 2, "editable_scope": [t["destination"] for t in prepared_targets], "targets": prepared_targets}
    try:
        proposal_bytes = canonical_json_bytes(proposal)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CaptureProposalError(f"invalid preparation input: {exc}") from exc
    _prepare_capture_descriptor(root, output_rel, proposal_bytes, include_preview=False)
    try:
        exclusive_write_bytes(output, proposal_bytes, mode=0o600, root=root)
    except DurableFileError as exc:
        raise CaptureProposalError(f"cannot exclusively create proposal {output}: {exc}; retry with a fresh absent output path") from exc
    return {"result_code": "PREPARED", "proposal_path": output_rel}


def apply_capture_proposal(repo_root: Path, descriptor_path: str, approved_digest: str) -> dict[str, object]:
    root = repo_root.resolve()
    initial = prepare_capture_proposal(root, descriptor_path, include_preview=False)
    if approved_digest != initial["authorization_digest"]:
        raise CaptureProposalError(f"approved digest does not match current Authorization ID: {initial['authorization_digest']}")

    ledger_path = root / CAPTURE_LEDGER_PATH
    lock_path = approval_lock_path(ledger_path, repo_root=root)
    lock_path.parent.mkdir(mode=0o700, exist_ok=True)
    with stable_lock(lock_path):
        prepared = prepare_capture_proposal(root, descriptor_path, include_preview=False)
        digest = str(prepared["authorization_digest"])
        if approved_digest != digest:
            raise CaptureProposalError(f"approved digest does not match current Authorization ID: {digest}")
        descriptor, targets = prepared["descriptor"], prepared["targets"]
        assert isinstance(descriptor, dict) and isinstance(targets, list)
        ledger_bytes, ledger_info = read_regular_bytes(ledger_path, root=root)
        assert ledger_bytes is not None and ledger_info is not None
        _, prior = parse_and_find_application(ledger_bytes, digest, repo_root=root)

        governed_folders: frozenset[str] | None = None
        missing_parents: list[Path] = []
        states: dict[str, tuple[bytes | None, int | None]] = {}
        for t in targets:
            dest = str(t["destination"])
            parent_missing, governed_folders = _check_destination_parent(root, dest, governed_folders=governed_folders)
            if parent_missing:
                missing_parents.append((root / dest).parent)
                cur, info = None, None
            else:
                cur, info = read_regular_bytes(root / dest, allow_missing=True, root=root)
            states[dest] = (cur, stat.S_IMODE(info.st_mode) if info is not None else None)

        rec_targets = [
            {
                "path": t["destination"],
                "preimage_sha256": None if t["expected_preimage"] == "ABSENT" else t["expected_preimage"],
                "preimage_mode": t["expected_preimage_mode"],
                "postimage_sha256": t["postimage_sha256"],
                "postimage_mode": t["postimage_mode"],
            }
            for t in targets
        ]
        expected_rec = {
            "authorization_digest": digest, "capture_boundary": descriptor["capture_boundary"],
            "purpose": descriptor["purpose"], "qualification": descriptor["qualification"],
            "primary_destination": descriptor["primary_destination"],
            "editable_scope": descriptor["editable_scope"], "targets": rec_targets,
        }
        if prior is not None:
            if {k: prior.get(k) for k in expected_rec} == expected_rec and all(
                states[str(t["destination"])] == (t["postimage"], t["postimage_mode"]) for t in targets
            ):
                return {"result_code": "ALREADY_APPLIED", "authorization_digest": digest}
            raise CaptureProposalError("authorization ledger record exists but applied targets differ")

        exp_pre: dict[str, bytes | None] = {}
        exp_modes: dict[str, int | None] = {}
        outputs: dict[str, bytes] = {}
        out_modes: dict[str, int] = {}
        for t in targets:
            dest = str(t["destination"])
            cur, cur_mode = states[dest]
            exp = t["expected_preimage"]
            if (exp == "ABSENT" and cur is not None) or (exp != "ABSENT" and (cur is None or sha256_bytes(cur) != exp)):
                raise CaptureProposalError(f"destination preimage changed: {dest}")
            if cur_mode != t["expected_preimage_mode"]:
                raise CaptureProposalError(f"destination preimage mode changed: {dest}")
            exp_pre[dest], exp_modes[dest] = cur, cur_mode
            outputs[dest], out_modes[dest] = t["postimage"], int(t["postimage_mode"])

        record = capture_application_record(**expected_rec)
        projected = append_application_to_ledger(ledger_bytes, record, repo_root=root)
        lmode = stat.S_IMODE(ledger_info.st_mode)
        outputs[CAPTURE_LEDGER_PATH] = projected
        exp_pre[CAPTURE_LEDGER_PATH] = ledger_bytes
        exp_modes[CAPTURE_LEDGER_PATH] = lmode
        out_modes[CAPTURE_LEDGER_PATH] = lmode

        guards = {
            str(prepared["descriptor_path"]): prepared["descriptor_bytes"],
            **{str(t["staged_path"]): t["postimage"] for t in targets},
        }
        atomic_write_batch(
            root, outputs, expected_preimages=exp_pre, expected_preimage_modes=exp_modes,
            output_modes=out_modes, guard_preimages=guards,  # type: ignore[arg-type]
            create_parents=missing_parents or None,
        )
        return {"result_code": "APPLIED", "authorization_digest": digest, "targets": sorted(outputs)}


def _blocked(reason: str) -> int:
    print(f"CAPTURE GATE: BLOCKED\nReason: {reason}")
    return 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Prepare, preview, or apply one exact approved wiki capture proposal.")
    ap.add_argument("--prepare", help="Strict preparation input under tmp/.")
    ap.add_argument("--output", help="Absent tmp/ path for the prepared proposal.")
    ap.add_argument("--proposal", help="Canonical proposal under tmp/.")
    ap.add_argument("--approve-digest", help="Exact Authorization ID approved after preview.")
    ap.add_argument("--json", action="store_true", help="Emit canonical JSON only.")
    ap.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _blocked("invalid or retired CLI flags; use --prepare/--output or --proposal [--approve-digest].")
    root = args.repo_root.resolve()
    try:
        if args.prepare is not None or args.output is not None:
            if not args.prepare or not args.output:
                return _blocked("--prepare and --output are required together.")
            if args.json or args.proposal is not None or args.approve_digest is not None:
                return _blocked("--prepare/--output cannot be combined with preview or apply flags.")
            print(json.dumps(create_capture_proposal(root, args.prepare, args.output), sort_keys=True, separators=(",", ":")))
            return 0
        if args.proposal is not None:
            if not args.proposal:
                return _blocked("--proposal must be nonempty.")
            if args.approve_digest is not None:
                if not args.approve_digest:
                    return _blocked("--approve-digest must be nonempty.")
                print(json.dumps(apply_capture_proposal(root, args.proposal, args.approve_digest), sort_keys=True, separators=(",", ":")))
                return 0
            prepared = prepare_capture_proposal(root, args.proposal)
            print(json.dumps(prepared["preview"], sort_keys=True, separators=(",", ":")))
            if not args.json:
                print(f"Authorization ID: {prepared['authorization_digest']}")
            return 2
        if args.approve_digest is not None:
            return _blocked("--approve-digest requires --proposal.")
        return _blocked("guarded writes require --prepare/--output or --proposal.")
    except (CaptureProposalError, CapturePolicyError, CaptureLedgerIntegrityError, DurableFileError, RepoPathError) as exc:
        return _blocked(str(exc))


if __name__ == "__main__":
    sys.exit(main())
