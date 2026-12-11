#!/usr/bin/env python3
"""Prepare, preview, or atomically apply one exact approved wiki capture proposal."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import stat
import sys
from pathlib import Path

from _durable_files import (
    DurableFileError,
    atomic_write_batch,
    read_regular_bytes,
    require_safe_parent,
    require_single_link_regular,
    sha256_bytes,
    stable_lock,
)
from _repo_paths import EXISTING_FILE, MAY_CREATE_FILE, RepoPathError, resolve_repo_path
from _strict_json import DuplicateJsonKeyError, reject_duplicate_json_keys
from _wiki_parse import evidentiary_view
from capture_ledger import (
    ALLOWED_ROOT_FILES,
    ALLOWED_ROOTS,
    CAPTURE_APPLICATION_BOUNDARIES,
    CAPTURE_POLICY_REL,
    CaptureLedgerIntegrityError,
    CapturePolicy,
    CapturePolicyError,
    QUALIFICATION_FIELDS,
    append_application_to_ledger,
    approval_lock_path,
    capture_application_record,
    is_analyses_path,
    is_strict_int,
    load_capture_policy,
    parse_and_find_application,
)
from wiki_entity_catalog import EntityCatalogError, load_entity_catalog


PROPOSAL_FIELDS = {
    "schema_version",
    "capture_boundary",
    "purpose",
    "qualification",
    "primary_destination",
    "editable_scope",
    "targets",
}
PROPOSAL_TARGET_FIELDS = {
    "destination",
    "expected_preimage",
    "expected_preimage_mode",
    "staged_path",
    "postimage_sha256",
    "postimage_mode",
}
PREPARATION_INPUT_FIELDS = {
    "schema_version",
    "capture_boundary",
    "purpose",
    "qualification",
    "primary_destination",
    "targets",
}
CAPTURE_LEDGER_PATH = "wiki/_state/capture-runs.jsonl"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class CaptureProposalError(ValueError):
    """The proposal does not name one safe, exact application."""


def canonical_json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        .encode("utf-8")
        + b"\n"
    )


def _tmp_existing_path(root: Path, path: str) -> str:
    relative = resolve_repo_path(
        path, repo_root=root, allowed_prefixes=("tmp",), mode=EXISTING_FILE
    )
    require_safe_parent(root / relative, root=root)
    return relative


def _load_governed_folders(root: Path) -> frozenset[str]:
    catalog_path = root / "_meta/entity-catalog.json"
    try:
        require_single_link_regular(catalog_path, root=root)
        return frozenset(load_entity_catalog(catalog_path).folder_types)
    except (DurableFileError, EntityCatalogError) as exc:
        raise CaptureProposalError(f"cannot validate entity folder: {exc}") from exc


def _check_destination_parent(
    root: Path,
    destination: str,
    *,
    governed_folders: frozenset[str] | None = None,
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
            raise DurableFileError(
                f"parent directory unreadable: {parent}: {exc}"
            ) from exc
        raise


def _preview_content(value: bytes) -> dict[str, str]:
    try:
        return {"content_utf8": value.decode("utf-8")}
    except UnicodeDecodeError:
        return {"bytes_base64": base64.b64encode(value).decode("ascii")}


def _validate_qualification(
    descriptor: dict[str, object],
    prepared_targets: list[dict[str, object]],
    policy: CapturePolicy,
) -> None:
    boundary = descriptor["capture_boundary"]
    qualification = descriptor.get("qualification")
    if not isinstance(qualification, dict) or set(qualification) != QUALIFICATION_FIELDS:
        raise CaptureProposalError("qualification fields differ from the contract")
    synthesized = qualification.get("synthesized_pages")
    life_context = qualification.get("life_context")
    triggers = qualification.get("triggers")
    reviewed = qualification.get("reviewed_synthesis")
    if not is_strict_int(synthesized) or synthesized < 0:
        raise CaptureProposalError("qualification.synthesized_pages must be a non-negative integer")
    if not isinstance(life_context, bool):
        raise CaptureProposalError("qualification.life_context must be boolean")
    if (
        not isinstance(triggers, list)
        or not all(isinstance(item, str) and item in policy.promotion_triggers for item in triggers)
        or triggers != sorted(set(triggers))
    ):
        raise CaptureProposalError("qualification.triggers must be a sorted unique valid list")
    if not isinstance(reviewed, bool):
        raise CaptureProposalError("qualification.reviewed_synthesis must be boolean")

    primary = str(descriptor["primary_destination"])
    new_analyses = [
        str(target["destination"])
        for target in prepared_targets
        if is_analyses_path(str(target["destination"]))
        and target["expected_preimage"] == "ABSENT"
    ]
    if new_analyses:
        if boundary != "analysis-capture":
            raise CaptureProposalError(
                "new analysis targets require analysis-capture; "
                "promotion may update only existing analysis pages"
            )
        if len(new_analyses) != 1 or new_analyses[0] != primary:
            raise CaptureProposalError(
                "one new analysis is allowed and must be primary; prepare separate proposals"
            )
    primary_target = next(
        target for target in prepared_targets if target["destination"] == primary
    )
    if boundary == "analysis-capture":
        if not is_analyses_path(primary):
            raise CaptureProposalError("analysis-capture primary destination must be under wiki/analyses/")
        try:
            prose = evidentiary_view(primary_target["postimage"].decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise CaptureProposalError("analysis-capture primary postimage must be UTF-8 text") from exc
        word_count = len(re.findall(r"\w+", prose))
        if (
            word_count < policy.minimum_analysis_words
            or synthesized < policy.minimum_synthesized_pages
            or life_context is not True
        ):
            raise CaptureProposalError(
                f"analysis-capture requires at least {policy.minimum_analysis_words} prose words "
                f"(got {word_count}), {policy.minimum_synthesized_pages}+ declared synthesized pages, "
                "and life-context value"
            )
    elif boundary == "artifact-promotion":
        if not triggers:
            raise CaptureProposalError("artifact-promotion requires at least one promotion trigger")
    elif boundary == "synthesis-promotion":
        if reviewed is not True:
            raise CaptureProposalError("synthesis-promotion requires reviewed_synthesis true")


def _prepare_capture_descriptor(
    root: Path, descriptor_relative: str, descriptor_bytes: bytes
) -> dict[str, object]:
    policy = load_capture_policy(root / CAPTURE_POLICY_REL)
    try:
        descriptor = json.loads(
            descriptor_bytes.decode("utf-8"),
            object_pairs_hook=reject_duplicate_json_keys,
        )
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
        raise CaptureProposalError(
            f"capture_boundary must be one of {sorted(CAPTURE_APPLICATION_BOUNDARIES)}"
        )
    if not isinstance(descriptor.get("purpose"), str) or not descriptor["purpose"].strip():
        raise CaptureProposalError("purpose must be a non-empty string")

    scope = descriptor.get("editable_scope")
    if (
        not isinstance(scope, list)
        or not scope
        or not all(isinstance(path, str) and path for path in scope)
        or scope != sorted(set(scope))
    ):
        raise CaptureProposalError("editable_scope must be a non-empty sorted unique list")
    if CAPTURE_LEDGER_PATH in scope:
        raise CaptureProposalError(f"{CAPTURE_LEDGER_PATH} is a system output")
    governed_folders: frozenset[str] | None = None
    for destination in scope:
        resolved_dest = resolve_repo_path(
            destination,
            repo_root=root,
            allowed_prefixes=tuple(prefix.rstrip("/") for prefix in ALLOWED_ROOTS),
            allowed_root_files=ALLOWED_ROOT_FILES,
            mode=MAY_CREATE_FILE,
        )
        _parent_missing, governed_folders = _check_destination_parent(
            root, resolved_dest, governed_folders=governed_folders
        )
    primary = descriptor.get("primary_destination")
    if not isinstance(primary, str) or primary not in scope:
        raise CaptureProposalError("primary_destination must name one editable_scope path")

    raw_targets = descriptor.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise CaptureProposalError("targets must be a non-empty list")
    prepared_targets: list[dict[str, object]] = []
    for index, target in enumerate(raw_targets):
        if not isinstance(target, dict) or set(target) != PROPOSAL_TARGET_FIELDS:
            raise CaptureProposalError(f"targets[{index}] has missing or unknown fields")
        destination = target.get("destination")
        staged_path = target.get("staged_path")
        if not isinstance(destination, str) or not isinstance(staged_path, str):
            raise CaptureProposalError(f"targets[{index}] paths must be strings")
        staged_relative = _tmp_existing_path(root, staged_path)
        staged_bytes, staged_info = read_regular_bytes(root / staged_relative, root=root)
        assert staged_bytes is not None and staged_info is not None
        postimage_sha = target.get("postimage_sha256")
        if not isinstance(postimage_sha, str) or not SHA256_RE.fullmatch(postimage_sha):
            raise CaptureProposalError(f"targets[{index}].postimage_sha256 is invalid")
        if sha256_bytes(staged_bytes) != postimage_sha:
            raise CaptureProposalError(f"staged postimage hash mismatch: {staged_relative}")
        postimage_mode = target.get("postimage_mode")
        if not is_strict_int(postimage_mode) or not 0 <= postimage_mode <= 0o7777:
            raise CaptureProposalError(f"targets[{index}].postimage_mode is invalid")
        if stat.S_IMODE(staged_info.st_mode) != postimage_mode:
            raise CaptureProposalError(f"staged postimage mode mismatch: {staged_relative}")
        expected = target.get("expected_preimage")
        if expected != "ABSENT" and (
            not isinstance(expected, str) or not SHA256_RE.fullmatch(expected)
        ):
            raise CaptureProposalError(f"targets[{index}].expected_preimage is invalid")
        expected_mode = target.get("expected_preimage_mode")
        if expected == "ABSENT":
            if expected_mode is not None:
                raise CaptureProposalError(
                    f"targets[{index}].expected_preimage_mode must be null for ABSENT"
                )
        elif not is_strict_int(expected_mode) or not 0 <= expected_mode <= 0o7777:
            raise CaptureProposalError(f"targets[{index}].expected_preimage_mode is invalid")
        prepared_targets.append(
            {
                "destination": destination,
                "expected_preimage": expected,
                "expected_preimage_mode": expected_mode,
                "staged_path": staged_relative,
                "postimage_sha256": postimage_sha,
                "postimage_mode": postimage_mode,
                "postimage": staged_bytes,
            }
        )
    destinations = [str(target["destination"]) for target in prepared_targets]
    if destinations != sorted(set(destinations)) or destinations != scope:
        raise CaptureProposalError("target destinations must exactly match sorted editable_scope")
    _validate_qualification(descriptor, prepared_targets, policy)

    projection = {
        "descriptor": descriptor,
        "postimages": [
            {
                "destination": target["destination"],
                "bytes_base64": base64.b64encode(target["postimage"]).decode("ascii"),
                "mode": target["postimage_mode"],
            }
            for target in prepared_targets
        ],
    }
    digest = sha256_bytes(canonical_json_bytes(projection))
    return {
        "descriptor_path": descriptor_relative,
        "descriptor_bytes": descriptor_bytes,
        "descriptor": descriptor,
        "targets": prepared_targets,
        "authorization_digest": digest,
        "preview": {
            "result_code": "APPROVAL_REQUIRED",
            "authorization_digest": digest,
            "capture_boundary": boundary,
            "purpose": descriptor["purpose"],
            "qualification": descriptor["qualification"],
            "primary_destination": primary,
            "editable_scope": scope,
            "targets": [
                {
                    "destination": target["destination"],
                    "expected_preimage": target["expected_preimage"],
                    "expected_preimage_mode": target["expected_preimage_mode"],
                    "postimage_sha256": target["postimage_sha256"],
                    "postimage_mode": target["postimage_mode"],
                    **_preview_content(target["postimage"]),
                }
                for target in prepared_targets
            ],
        },
    }


def prepare_capture_proposal(repo_root: Path, descriptor_path: str) -> dict[str, object]:
    """Validate canonical proposal bytes and bind every exact staged postimage."""
    root = repo_root.resolve()
    descriptor_relative = _tmp_existing_path(root, descriptor_path)
    descriptor_bytes, _ = read_regular_bytes(root / descriptor_relative, root=root)
    assert descriptor_bytes is not None
    return _prepare_capture_descriptor(root, descriptor_relative, descriptor_bytes)


def _create_proposal_exclusively(path: Path, content: bytes, *, root: Path) -> None:
    require_safe_parent(path, root=root)
    fd = -1
    try:
        fd = os.open(
            path,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        view = memoryview(content)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("zero-progress proposal write")
            view = view[written:]
        os.fsync(fd)
    except OSError as exc:
        raise CaptureProposalError(
            f"cannot exclusively create proposal {path}: {exc}; "
            "retry with a fresh absent output path"
        ) from exc
    finally:
        if fd >= 0:
            os.close(fd)


def create_capture_proposal(
    repo_root: Path, input_path: str, output_path: str
) -> dict[str, object]:
    """Create one absent tmp/ proposal from strict preparation input."""
    root = repo_root.resolve()
    input_relative = _tmp_existing_path(root, input_path)
    output_relative = resolve_repo_path(
        output_path, repo_root=root, allowed_prefixes=("tmp",), mode=MAY_CREATE_FILE
    )
    output = root / output_relative
    require_safe_parent(output, root=root)
    try:
        output.lstat()
    except FileNotFoundError:
        pass
    else:
        raise CaptureProposalError(f"proposal output must be absent: {output_relative}")
    input_bytes, _ = read_regular_bytes(root / input_relative, root=root)
    assert input_bytes is not None
    try:
        choices = json.loads(input_bytes.decode("utf-8"), object_pairs_hook=reject_duplicate_json_keys)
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
    for index, target in enumerate(targets):
        if not isinstance(target, dict) or set(target) != {"destination", "staged_path"}:
            raise CaptureProposalError(
                f"preparation targets[{index}] must contain only destination/staged_path"
            )
        destination = resolve_repo_path(
            target["destination"],
            repo_root=root,
            allowed_prefixes=tuple(prefix.rstrip("/") for prefix in ALLOWED_ROOTS),
            allowed_root_files=ALLOWED_ROOT_FILES,
            mode=MAY_CREATE_FILE,
        )
        destination_path = root / destination
        parent_missing, governed_folders = _check_destination_parent(
            root, destination, governed_folders=governed_folders
        )
        staged_relative = _tmp_existing_path(root, target["staged_path"])
        postimage, post_info = read_regular_bytes(root / staged_relative, root=root)
        if parent_missing:
            preimage, pre_info = None, None
        else:
            preimage, pre_info = read_regular_bytes(destination_path, allow_missing=True, root=root)
        assert postimage is not None and post_info is not None
        prepared_targets.append(
            {
                "destination": destination,
                "staged_path": staged_relative,
                "expected_preimage": "ABSENT" if preimage is None else sha256_bytes(preimage),
                "expected_preimage_mode": None if pre_info is None else stat.S_IMODE(pre_info.st_mode),
                "postimage_sha256": sha256_bytes(postimage),
                "postimage_mode": stat.S_IMODE(post_info.st_mode),
            }
        )
    prepared_targets.sort(key=lambda item: str(item["destination"]))
    proposal = {
        **choices,
        "schema_version": 2,
        "editable_scope": [target["destination"] for target in prepared_targets],
        "targets": prepared_targets,
    }
    try:
        proposal_bytes = canonical_json_bytes(proposal)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CaptureProposalError(f"invalid preparation input: {exc}") from exc
    _prepare_capture_descriptor(root, output_relative, proposal_bytes)
    _create_proposal_exclusively(output, proposal_bytes, root=root)
    return {"result_code": "PREPARED", "proposal_path": output_relative}


def apply_capture_proposal(
    repo_root: Path,
    descriptor_path: str,
    approved_digest: str,
) -> dict[str, object]:
    """Apply exact approved targets and append one ledger record atomically under lock."""
    root = repo_root.resolve()
    # Check admission before creating any sidecar lockfile on invalid requests.
    initial = prepare_capture_proposal(root, descriptor_path)
    if approved_digest != initial["authorization_digest"]:
        raise CaptureProposalError(
            f"approved digest does not match current Authorization ID: {initial['authorization_digest']}"
        )

    ledger_path = root / CAPTURE_LEDGER_PATH
    lock_path = approval_lock_path(ledger_path, repo_root=root)
    lock_path.parent.mkdir(mode=0o700, exist_ok=True)
    with stable_lock(lock_path):
        prepared = prepare_capture_proposal(root, descriptor_path)
        digest = str(prepared["authorization_digest"])
        if approved_digest != digest:
            raise CaptureProposalError(
                f"approved digest does not match current Authorization ID: {digest}"
            )
        descriptor = prepared["descriptor"]
        targets = prepared["targets"]
        assert isinstance(descriptor, dict) and isinstance(targets, list)
        ledger_bytes, ledger_info = read_regular_bytes(ledger_path, root=root)
        assert ledger_bytes is not None and ledger_info is not None
        _validation, prior = parse_and_find_application(ledger_bytes, digest, repo_root=root)

        governed_folders: frozenset[str] | None = None
        missing_parents: list[Path] = []
        target_states: dict[str, tuple[bytes | None, int | None]] = {}
        for target in targets:
            destination = str(target["destination"])
            parent_missing, governed_folders = _check_destination_parent(
                root, destination, governed_folders=governed_folders
            )
            if parent_missing:
                missing_parents.append((root / destination).parent)
                current, current_info = None, None
            else:
                current, current_info = read_regular_bytes(
                    root / destination, allow_missing=True, root=root
                )
            current_mode = stat.S_IMODE(current_info.st_mode) if current_info is not None else None
            target_states[destination] = (current, current_mode)

        record_targets = [
            {
                "path": target["destination"],
                "preimage_sha256": (
                    None
                    if target["expected_preimage"] == "ABSENT"
                    else target["expected_preimage"]
                ),
                "preimage_mode": target["expected_preimage_mode"],
                "postimage_sha256": target["postimage_sha256"],
                "postimage_mode": target["postimage_mode"],
            }
            for target in targets
        ]
        expected_record = {
            "authorization_digest": digest,
            "capture_boundary": descriptor["capture_boundary"],
            "purpose": descriptor["purpose"],
            "qualification": descriptor["qualification"],
            "primary_destination": descriptor["primary_destination"],
            "editable_scope": descriptor["editable_scope"],
            "targets": record_targets,
        }
        if prior is not None:
            comparable = {key: prior.get(key) for key in expected_record}
            outputs_match = all(
                target_states[str(target["destination"])]
                == (target["postimage"], target["postimage_mode"])
                for target in targets
            )
            if comparable == expected_record and outputs_match:
                return {"result_code": "ALREADY_APPLIED", "authorization_digest": digest}
            raise CaptureProposalError("authorization ledger record exists but applied targets differ")

        expected_preimages: dict[str, bytes | None] = {}
        expected_preimage_modes: dict[str, int | None] = {}
        outputs: dict[str, bytes] = {}
        output_modes: dict[str, int] = {}
        for target in targets:
            destination = str(target["destination"])
            current, current_mode = target_states[destination]
            expected = target["expected_preimage"]
            if expected == "ABSENT":
                if current is not None:
                    raise CaptureProposalError(f"destination preimage changed: {destination}")
            elif current is None or sha256_bytes(current) != expected:
                raise CaptureProposalError(f"destination preimage changed: {destination}")
            if current_mode != target["expected_preimage_mode"]:
                raise CaptureProposalError(f"destination preimage mode changed: {destination}")
            expected_preimages[destination] = current
            expected_preimage_modes[destination] = current_mode
            outputs[destination] = target["postimage"]
            output_modes[destination] = int(target["postimage_mode"])

        record = capture_application_record(**expected_record)
        projected_ledger = append_application_to_ledger(
            ledger_bytes, record, repo_root=root
        )
        ledger_mode = stat.S_IMODE(ledger_info.st_mode)
        outputs[CAPTURE_LEDGER_PATH] = projected_ledger
        expected_preimages[CAPTURE_LEDGER_PATH] = ledger_bytes
        expected_preimage_modes[CAPTURE_LEDGER_PATH] = ledger_mode
        output_modes[CAPTURE_LEDGER_PATH] = ledger_mode

        guard_preimages = {
            str(prepared["descriptor_path"]): prepared["descriptor_bytes"],
            **{str(target["staged_path"]): target["postimage"] for target in targets},
        }
        atomic_write_batch(
            root,
            outputs,
            expected_preimages=expected_preimages,
            expected_preimage_modes=expected_preimage_modes,
            output_modes=output_modes,
            guard_preimages=guard_preimages,
            create_parents=missing_parents or None,
        )
        return {
            "result_code": "APPLIED",
            "authorization_digest": digest,
            "targets": sorted(outputs),
        }


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        description="Prepare, preview, or apply one exact approved wiki capture proposal."
    )
    command.add_argument("--prepare", help="Strict preparation input under tmp/.")
    command.add_argument("--output", help="Absent tmp/ path for the prepared proposal.")
    command.add_argument("--proposal", help="Canonical proposal under tmp/.")
    command.add_argument("--approve-digest", help="Exact Authorization ID approved after preview.")
    command.add_argument("--json", action="store_true", help="Emit canonical JSON only.")
    command.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    return command


def blocked(reason: str) -> int:
    print("CAPTURE GATE: BLOCKED")
    print(f"Reason: {reason}")
    return 3


def main(argv: list[str] | None = None) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        return blocked("invalid or retired CLI flags; use --prepare/--output or --proposal [--approve-digest].")
    root = args.repo_root.resolve()
    try:
        if args.prepare is not None or args.output is not None:
            if not args.prepare or not args.output:
                return blocked("--prepare and --output are required together.")
            if args.json or args.proposal is not None or args.approve_digest is not None:
                return blocked("--prepare/--output cannot be combined with preview or apply flags.")
            payload = create_capture_proposal(root, args.prepare, args.output)
            print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
            return 0
        if args.proposal:
            if args.approve_digest:
                payload = apply_capture_proposal(root, args.proposal, args.approve_digest)
                print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
                return 0
            prepared = prepare_capture_proposal(root, args.proposal)
            print(json.dumps(prepared["preview"], sort_keys=True, separators=(",", ":")))
            if not args.json:
                print(f"Authorization ID: {prepared['authorization_digest']}")
            return 2
        if args.approve_digest:
            return blocked("--approve-digest requires --proposal.")
        return blocked("guarded writes require --prepare/--output or --proposal.")
    except (
        CaptureProposalError,
        CapturePolicyError,
        CaptureLedgerIntegrityError,
        DurableFileError,
        RepoPathError,
    ) as exc:
        return blocked(str(exc))


__all__ = [
    "CAPTURE_LEDGER_PATH",
    "CaptureProposalError",
    "apply_capture_proposal",
    "canonical_json_bytes",
    "create_capture_proposal",
    "prepare_capture_proposal",
]


if __name__ == "__main__":
    sys.exit(main())
