#!/usr/bin/env python3
"""Typed production interface for exact evidence-fidelity runs."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence, cast

from _evidence_fidelity import (
    EvidenceError as EvidenceRunError,
    atomic_json,
    build_batches,
    build_sample_data,
    load_json,
    render_prompt,
    safe_run_dir,
)
from _evidence_validation import validate_run


EvidenceRunStatus = Literal["PASSED", "FAILED", "STALE SNAPSHOT"]
EvidenceStructure = Literal["VALID", "INVALID"]
EvidenceSnapshot = Literal["CURRENT", "STALE"]
EvidenceReview = Literal["CLEAR", "FLAGGED", "INCOMPLETE"]


@dataclass(frozen=True)
class EvidenceSampleManifest:
    run_dir: Path
    selected_count: int
    population_count: int
    manifest_sha256: str


@dataclass(frozen=True)
class EvidenceBatchPlan:
    run_dir: Path
    batch_count: int


@dataclass(frozen=True)
class EvidenceRunMetrics:
    sampled: int
    batches: int
    verified: int
    flagged: int
    missing: int
    plant_verdict: str


@dataclass(frozen=True)
class EvidenceRunValidation:
    run_id: str
    manifest_sha256: str | None
    status: EvidenceRunStatus
    structure: EvidenceStructure
    snapshot: EvidenceSnapshot
    review: EvidenceReview
    flagged_ids: tuple[str, ...]
    errors: tuple[str, ...]
    metrics: EvidenceRunMetrics | None
    diagnostics: EvidenceRunMetrics | None = None


def _required_int(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise EvidenceRunError(f"generated evidence payload has invalid {key}")
    return value


def _required_string(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise EvidenceRunError(f"generated evidence payload has invalid {key}")
    return value


def create_evidence_sample(
    repo_root: Path,
    run_id: str,
    requested_count: int = 25,
) -> EvidenceSampleManifest:
    """Create one OS-random, immutable evidence sample in a fresh run."""
    root = repo_root.resolve()
    payload = build_sample_data(root, run_id, requested_count)
    run_dir = safe_run_dir(root, f"tmp/evidence-check/{run_id}", create=True)
    sample_path = run_dir / "sample.json"
    if sample_path.exists() or sample_path.is_symlink():
        raise EvidenceRunError("sample.json already exists; use a fresh run-id")
    atomic_json(sample_path, payload)
    return EvidenceSampleManifest(
        run_dir=run_dir,
        selected_count=_required_int(payload, "selected_count"),
        population_count=_required_int(payload, "population_count"),
        manifest_sha256=_required_string(payload, "manifest_sha256"),
    )


def create_targeted_evidence_sample(
    repo_root: Path,
    run_id: str,
    page_paths: Sequence[str],
) -> EvidenceSampleManifest:
    """Create an immutable sample of every cited claim on exact entity pages."""
    root = repo_root.resolve()
    payload = build_sample_data(root, run_id, included_paths=page_paths)
    run_dir = safe_run_dir(root, f"tmp/evidence-check/{run_id}", create=True)
    sample_path = run_dir / "sample.json"
    if sample_path.exists() or sample_path.is_symlink():
        raise EvidenceRunError("sample.json already exists; use a fresh run-id")
    atomic_json(sample_path, payload)
    return EvidenceSampleManifest(
        run_dir=run_dir,
        selected_count=_required_int(payload, "selected_count"),
        population_count=_required_int(payload, "population_count"),
        manifest_sha256=_required_string(payload, "manifest_sha256"),
    )


def _write_batch_plan(run_dir: Path, batches: list[dict[str, object]]) -> None:
    if any(
        path.exists() or path.is_symlink()
        for path in (run_dir / "batches", run_dir / "prompts")
    ):
        raise EvidenceRunError(
            "batches or prompts already exist; use a fresh run or remove the incomplete run"
        )
    staging = Path(tempfile.mkdtemp(prefix=".batch-plan-", dir=run_dir))
    installed: list[Path] = []
    try:
        batch_dir = staging / "batches"
        prompt_dir = staging / "prompts"
        batch_dir.mkdir()
        prompt_dir.mkdir()
        for batch in batches:
            batch_id = _required_string(batch, "batch_id")
            atomic_json(batch_dir / f"{batch_id}.json", batch)
            (prompt_dir / f"{batch_id}.md").write_text(
                render_prompt(batch), encoding="utf-8"
            )
        os.replace(batch_dir, run_dir / "batches")
        installed.append(run_dir / "batches")
        os.replace(prompt_dir, run_dir / "prompts")
        installed.append(run_dir / "prompts")
    except OSError as exc:
        for path in reversed(installed):
            shutil.rmtree(path, ignore_errors=True)
        raise EvidenceRunError(f"cannot install complete batch plan: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def publish_evidence_batches(
    repo_root: Path,
    run_dir: Path,
    batch_count: int,
) -> EvidenceBatchPlan:
    """Publish staged batches and prompts; roll back caught installation errors.

    The two directory renames do not form a crash-atomic transaction.
    """
    root = repo_root.resolve()
    resolved_run = safe_run_dir(root, run_dir.as_posix())
    sample = cast(dict[str, object], load_json(resolved_run / "sample.json"))
    plant = cast(dict[str, object], load_json(resolved_run / "plant.json"))
    batches = build_batches(sample, plant, batch_count)
    _write_batch_plan(resolved_run, batches)
    return EvidenceBatchPlan(run_dir=resolved_run, batch_count=len(batches))


def validate_evidence_run(repo_root: Path, run_dir: Path) -> EvidenceRunValidation:
    """Validate exact artifacts and snapshot fidelity, then persist the result."""
    try:
        root = repo_root.resolve()
        resolved_run = safe_run_dir(root, run_dir.as_posix())
        result_path = resolved_run / "validation.json"
        try:
            existing = result_path.lstat()
        except FileNotFoundError:
            existing = None
        if existing is not None and not stat.S_ISREG(existing.st_mode):
            raise EvidenceRunError("validation result was not updated: destination is not a regular file")
        payload = validate_run(root, resolved_run)
        atomic_json(result_path, payload)
    except (OSError, UnicodeError) as exc:
        detail = str(exc).encode("utf-8", "backslashreplace").decode("utf-8")
        raise EvidenceRunError(f"validation result was not updated: {detail}") from exc
    raw_status = payload.get("status")
    if raw_status not in {"PASSED", "FAILED", "STALE SNAPSHOT"}:
        raise EvidenceRunError("evidence validation returned an invalid status")
    raw_errors = payload.get("errors")
    if not isinstance(raw_errors, list) or not all(
        isinstance(error, str) for error in raw_errors
    ):
        raise EvidenceRunError("evidence validation returned invalid errors")
    counts: dict[str, EvidenceRunMetrics | None] = {}
    for field in ("metrics", "diagnostics"):
        raw_metrics = payload.get(field)
        if not isinstance(raw_metrics, dict):
            counts[field] = None
            continue
        counts[field] = EvidenceRunMetrics(
            sampled=_required_int(raw_metrics, "sampled"),
            batches=_required_int(raw_metrics, "batches"),
            verified=_required_int(raw_metrics, "verified"),
            flagged=_required_int(raw_metrics, "flagged"),
            missing=_required_int(raw_metrics, "missing"),
            plant_verdict=_required_string(raw_metrics, "plant_verdict"),
        )
    manifest = payload.get("manifest_sha256")
    if manifest is not None and not isinstance(manifest, str):
        raise EvidenceRunError("evidence validation returned an invalid manifest hash")
    structure = payload.get("structure")
    snapshot = payload.get("snapshot")
    review = payload.get("review")
    flagged_ids = payload.get("flagged_ids")
    if structure not in {"VALID", "INVALID"}:
        raise EvidenceRunError("evidence validation returned an invalid structure")
    if snapshot not in {"CURRENT", "STALE"}:
        raise EvidenceRunError("evidence validation returned an invalid snapshot")
    if review not in {"CLEAR", "FLAGGED", "INCOMPLETE"}:
        raise EvidenceRunError("evidence validation returned an invalid review")
    if not isinstance(flagged_ids, list) or not all(
        isinstance(claim_id, str) for claim_id in flagged_ids
    ):
        raise EvidenceRunError("evidence validation returned invalid flagged_ids")
    return EvidenceRunValidation(
        run_id=_required_string(payload, "run_id"),
        manifest_sha256=manifest,
        status=cast(EvidenceRunStatus, raw_status),
        structure=cast(EvidenceStructure, structure),
        snapshot=cast(EvidenceSnapshot, snapshot),
        review=cast(EvidenceReview, review),
        flagged_ids=tuple(flagged_ids),
        errors=tuple(raw_errors),
        metrics=counts["metrics"],
        diagnostics=counts["diagnostics"],
    )


def parser() -> argparse.ArgumentParser:
    repo_default = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description="Create, batch, and validate claim-evidence runs.")
    sub = ap.add_subparsers(dest="command", required=True)

    sp_sample = sub.add_parser("sample", help="Create one random or exact-page evidence sample.")
    sp_sample.add_argument("--run-id", required=True)
    mode = sp_sample.add_mutually_exclusive_group()
    mode.add_argument("--count", type=int, default=None)
    mode.add_argument(
        "--path",
        action="append",
        dest="page_paths",
        help="Include every cited claim on this exact wiki entity page; repeat as needed.",
    )
    sp_sample.add_argument("--repo-root", type=Path, default=repo_default, help=argparse.SUPPRESS)

    sp_batches = sub.add_parser("batches", help="Build exact verifier batches and prompts.")
    sp_batches.add_argument("--run-dir", required=True, help="Canonical tmp/evidence-check/<run-id> path")
    sp_batches.add_argument("--batches", type=int, choices=(2, 3), required=True)
    sp_batches.add_argument("--repo-root", type=Path, default=repo_default, help=argparse.SUPPRESS)

    sp_verify = sub.add_parser("verify", help="Validate one completed evidence run.")
    sp_verify.add_argument("--run-dir", required=True, type=Path)
    sp_verify.add_argument("--repo-root", type=Path, default=repo_default, help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "sample":
            if args.page_paths:
                manifest = create_targeted_evidence_sample(
                    args.repo_root, args.run_id, args.page_paths
                )
            else:
                manifest = create_evidence_sample(
                    args.repo_root,
                    args.run_id,
                    25 if args.count is None else args.count,
                )
            relative = manifest.run_dir.relative_to(args.repo_root.resolve())
            print(
                f"Created {relative}/sample.json with {manifest.selected_count} claims; "
                f"manifest {manifest.manifest_sha256}"
            )
            return 0
        if args.command == "batches":
            plan = publish_evidence_batches(args.repo_root, Path(args.run_dir), args.batches)
            print(f"Built {plan.batch_count} exact verifier batches in {args.run_dir}")
            return 0
        validation = validate_evidence_run(args.repo_root, args.run_dir)
    except EvidenceRunError as exc:
        print(f"wiki_evidence.py: {exc}", file=sys.stderr)
        return 1

    if validation.status == "PASSED" and validation.review == "FLAGGED":
        print("Evidence run: VALID (FLAGGED claims require adjudication)")
    else:
        print(f"Evidence fidelity: {validation.status}")
    print(
        f"Structure: {validation.structure}; snapshot: {validation.snapshot}; "
        f"review: {validation.review}"
    )
    counts = validation.metrics or validation.diagnostics
    if counts is not None:
        label = "Counts" if validation.metrics is not None else "Diagnostics"
        print(
            f"{label}: sampled={counts.sampled} "
            f"verified={counts.verified} "
            f"flagged={counts.flagged} "
            f"missing={counts.missing} "
            f"plant={counts.plant_verdict}"
        )
    for claim_id in validation.flagged_ids:
        print(f"Flagged claim: {claim_id}")
    for error in validation.errors:
        print(f"- {error}")
    return 0 if validation.status == "PASSED" else 1


__all__ = [
    "EvidenceBatchPlan",
    "EvidenceRunError",
    "EvidenceRunMetrics",
    "EvidenceReview",
    "EvidenceSnapshot",
    "EvidenceStructure",
    "EvidenceRunStatus",
    "EvidenceRunValidation",
    "EvidenceSampleManifest",
    "create_evidence_sample",
    "create_targeted_evidence_sample",
    "main",
    "parser",
    "publish_evidence_batches",
    "validate_evidence_run",
]


if __name__ == "__main__":
    sys.exit(main())
