#!/usr/bin/env python3
"""Validate exact sample, batch, prompt, verdict, and working-tree fidelity."""

from __future__ import annotations

import stat
from collections import Counter
from pathlib import Path

from _evidence_fidelity import (
    EvidenceError,
    counter_differences,
    load_json,
    render_prompt,
    resolve_cited_evidence,
    evidence_snapshot_errors,
    validate_batch,
    validate_plant,
    validate_sample,
    validate_verdict_file,
)
from _wiki_parse import get_entity_pages
from wiki_provenance import load_live_provenance_snapshot


def _load_collect(path: Path, label: str, errors: list[str]) -> dict[str, object] | None:
    try:
        value = load_json(path)
    except EvidenceError as exc:
        errors.append(f"{label}: {exc}")
        return None
    if not isinstance(value, dict):
        errors.append(f"{label}: must be an object")
        return None
    return value


def _safe_artifact_directory(path: Path, label: str, errors: list[str]) -> bool:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    except OSError as exc:
        errors.append(f"{label}: cannot inspect directory: {exc}")
        return False
    if not stat.S_ISDIR(mode):
        errors.append(f"{label}: artifact path is not a regular directory")
        return False
    return True


def _read_prompt(path: Path) -> tuple[str | None, str | None]:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None, "artifact is not a regular file"
        return path.read_text(encoding="utf-8"), None
    except (OSError, UnicodeError) as exc:
        return None, str(exc)


def _invalid_run(run_id: str, errors: list[str]) -> dict[str, object]:
    return {
        "schema_version": 1, "run_id": run_id, "manifest_sha256": None,
        "status": "FAILED", "structure": "INVALID", "snapshot": "CURRENT",
        "review": "INCOMPLETE", "flagged_ids": [], "errors": errors,
        "metrics": None, "diagnostics": None,
    }


def _current_provenance_errors(repo_root: Path, sample: dict[str, object]) -> list[str]:
    try:
        provenance = load_live_provenance_snapshot(repo_root)
        wiki = repo_root / "wiki"
        pages_by_slug: dict[str, list[Path]] = {}
        for page in set(get_entity_pages(wiki)) | set(wiki.glob("*.md")):
            pages_by_slug.setdefault(page.stem, []).append(page)
        resolved_cache: dict[str, dict[str, object]] = {}
        for claim in sample["claims"]:
            for source in claim["source_closure"]:
                slug = source["source_slug"]
                if slug not in resolved_cache:
                    resolved_cache[slug] = resolve_cited_evidence(
                        repo_root, provenance, slug, pages_by_slug=pages_by_slug
                    )
                if source != resolved_cache[slug]:
                    return [f"STALE SNAPSHOT: source closure changed for {slug}"]
    except (OSError, ValueError) as exc:
        return [f"STALE SNAPSHOT: provenance validation failed: {exc}"]
    return evidence_snapshot_errors(repo_root, sample)


def validate_run(repo_root: Path, run_dir: Path) -> dict[str, object]:
    errors: list[str] = []
    run_id = run_dir.name
    sample = _load_collect(run_dir / "sample.json", "sample", errors)
    plant = _load_collect(run_dir / "plant.json", "plant", errors)
    if sample is None or plant is None:
        return _invalid_run(run_id, errors)
    sample_errors = validate_sample(sample)
    errors.extend(sample_errors)
    if sample_errors:
        return _invalid_run(run_id, errors)
    if sample["run_id"] != run_id:
        errors.append("sample: run_id does not match run directory")
    plant_errors = validate_plant(plant, sample)
    errors.extend(plant_errors)
    if plant_errors:
        return _invalid_run(run_id, errors)

    batch_dir = run_dir / "batches"
    prompt_dir = run_dir / "prompts"
    verdict_dir = run_dir / "verdicts"
    batch_safe = _safe_artifact_directory(batch_dir, "batches", errors)
    prompt_safe = _safe_artifact_directory(prompt_dir, "prompts", errors)
    verdict_safe = _safe_artifact_directory(verdict_dir, "verdicts", errors)
    batch_paths = sorted(batch_dir.glob("batch-*.json")) if batch_safe else []
    if len(batch_paths) not in {2, 3}:
        errors.append(f"batches: expected exactly 2 or 3 batch files, found {len(batch_paths)}")
    expected_batch_names = [f"batch-{index:02d}.json" for index in range(1, len(batch_paths) + 1)]
    if [path.name for path in batch_paths] != expected_batch_names:
        errors.append("batches: filenames must be contiguous from batch-01.json")
    if batch_safe:
        extras = sorted(path.name for path in batch_dir.iterdir() if path.name not in expected_batch_names)
        if extras:
            errors.append(f"batches: unknown entries {extras}")

    batches: list[dict[str, object]] = []
    all_items: list[dict[str, object]] = []
    for path in batch_paths:
        batch = _load_collect(path, path.name, errors)
        if batch is None:
            return _invalid_run(run_id, errors)
        batch_errors = validate_batch(batch)
        errors.extend(f"{path.name}: {error}" for error in batch_errors)
        if batch_errors:
            return _invalid_run(run_id, errors)
        expected_id = path.stem
        if batch.get("batch_id") != expected_id:
            errors.append(f"{path.name}: batch_id does not match filename")
        if sample is not None:
            if batch.get("run_id") != sample.get("run_id"):
                errors.append(f"{path.name}: run_id does not match sample")
            if batch.get("manifest_sha256") != sample.get("manifest_sha256"):
                errors.append(f"{path.name}: manifest does not match sample")
        prompt_path = prompt_dir / f"{expected_id}.md"
        prompt, prompt_error = _read_prompt(prompt_path) if prompt_safe else (None, "prompt directory is unavailable")
        if prompt_error:
            errors.append(f"{prompt_path.name}: cannot read prompt: {prompt_error}")
        elif prompt is not None:
            if not batch_errors and prompt != render_prompt(batch):
                errors.append(f"{prompt_path.name}: prompt is not the exact batch render or reveals hidden metadata")
        batches.append(batch)
        if isinstance(batch.get("items"), list):
            all_items.extend(item for item in batch["items"] if isinstance(item, dict))

    if prompt_safe:
        expected_prompts = {path.with_suffix(".md").name for path in batch_paths}
        extras = sorted(path.name for path in prompt_dir.iterdir() if path.name not in expected_prompts)
        if extras:
            errors.append(f"prompts: unknown entries {extras}")

    if sample is not None and plant is not None and not sample_errors and not plant_errors:
        expected_claims = Counter(claim["claim_id"] for claim in sample["claims"])
        actual_claims = Counter(
            item.get("source_id") for item in all_items if item.get("kind") == "claim"
        )
        errors.extend(counter_differences(expected_claims, actual_claims, "sample-to-batch claims"))
        expected_plant = Counter({plant["plant_id"]: 1})
        actual_plant = Counter(
            item.get("source_id") for item in all_items if item.get("kind") == "plant"
        )
        errors.extend(counter_differences(expected_plant, actual_plant, "plant-to-batch"))
        claim_lookup = {claim["claim_id"]: claim for claim in sample["claims"]}
        for item in all_items:
            source = claim_lookup.get(item.get("source_id")) if item.get("kind") == "claim" else plant if item.get("kind") == "plant" else None
            if source is None:
                continue
            expected_text = source["line_text"] if item.get("kind") == "claim" else source["text"]
            for key, expected in (
                ("path", source["path"]),
                ("line_number", source["line_number"]),
                ("text", expected_text),
                ("cited_slugs", source["cited_slugs"]),
            ):
                if item.get(key) != expected:
                    errors.append(f"batch item {item.get('item_id')}: {key} differs from its source artifact")

    assigned_ids = Counter(item.get("item_id") for item in all_items)
    if any(count != 1 for count in assigned_ids.values()):
        errors.append(f"batches: duplicate item IDs {dict(assigned_ids)}")
    returned_ids: Counter = Counter()
    plant_verdict: str | None = None
    real_verdicts: list[str] = []
    flagged_ids: list[str] = []
    verdict_paths = sorted(verdict_dir.glob("batch-*.json")) if verdict_safe else []
    expected_verdict_names = {path.name for path in batch_paths}
    if {path.name for path in verdict_paths} != expected_verdict_names:
        missing = expected_verdict_names - {path.name for path in verdict_paths}
        extra = {path.name for path in verdict_paths} - expected_verdict_names
        if missing:
            errors.append(f"verdicts: missing files {sorted(missing)}")
        if extra:
            errors.append(f"verdicts: unknown files {sorted(extra)}")
    assigned_by_file = {
        path.name: Counter(item["item_id"] for item in batch["items"])
        for path, batch in zip(batch_paths, batches)
    }
    allowed_evidence_by_item: dict[object, set[str]] = {}
    if sample is not None and plant is not None:
        claim_by_id = {c["claim_id"]: c for c in sample["claims"]}
        plant_closure: set[str] = set()
        src_claim = claim_by_id.get(plant.get("source_claim_id"))
        if src_claim is not None:
            plant_closure.add(src_claim["path"])
            for sc in src_claim["source_closure"]:
                plant_closure.add(sc["source_path"])
                for mf in sc["files"]:
                    plant_closure.add(mf["path"])
        for it in all_items:
            iid = it.get("item_id")
            if it.get("kind") == "plant":
                allowed_evidence_by_item[iid] = set(plant_closure)
            elif it.get("kind") == "claim":
                cl = claim_by_id.get(it.get("source_id"))
                if cl is not None:
                    allowed = {cl["path"]}
                    for sc in cl["source_closure"]:
                        allowed.add(sc["source_path"])
                        for mf in sc["files"]:
                            allowed.add(mf["path"])
                    allowed_evidence_by_item[iid] = allowed

    item_by_id = {item.get("item_id"): item for item in all_items}
    for path in verdict_paths:
        data = _load_collect(path, path.name, errors)
        if data is None:
            return _invalid_run(run_id, errors)
        verdict_errors = validate_verdict_file(data)
        errors.extend(f"{path.name}: {error}" for error in verdict_errors)
        if verdict_errors:
            return _invalid_run(run_id, errors)
        if data.get("batch_id") != path.stem:
            errors.append(f"{path.name}: batch_id does not match filename")
        if sample is not None and data.get("run_id") != sample.get("run_id"):
            errors.append(f"{path.name}: run_id does not match sample")
        errors.extend(counter_differences(
            assigned_by_file.get(path.name, Counter()),
            Counter(verdict["item_id"] for verdict in data["verdicts"]),
            f"{path.name}: assigned batch-to-verdict item IDs",
        ))
        for verdict in data["verdicts"]:
            if not isinstance(verdict, dict):
                continue
            item_id = verdict.get("item_id")
            returned_ids[item_id] += 1
            item = item_by_id.get(item_id)
            allowed_paths = allowed_evidence_by_item.get(item_id)
            ev_paths = verdict.get("evidence_paths")
            if allowed_paths is not None and isinstance(ev_paths, list):
                outside = [p for p in ev_paths if p not in allowed_paths]
                if outside:
                    errors.append(
                        f"{path.name}: {item_id}: evidence_paths outside bound evidence closure: {outside}"
                    )
            if item and item.get("kind") == "plant":
                plant_verdict = verdict.get("verdict")
            elif item and item.get("kind") == "claim" and isinstance(verdict.get("verdict"), str):
                real_verdicts.append(verdict["verdict"])
                if verdict["verdict"] != "VERIFIED" and isinstance(item.get("source_id"), str):
                    flagged_ids.append(item["source_id"])
    errors.extend(counter_differences(assigned_ids, returned_ids, "batch-to-verdict item IDs"))
    if plant_verdict == "VERIFIED":
        errors.append("plant: returned VERIFIED instead of being caught")
    elif plant_verdict is None:
        errors.append("plant: no unique verdict was returned")

    structural_errors = list(errors)
    stale_errors = _current_provenance_errors(repo_root, sample)
    errors.extend(stale_errors)
    stale = bool(stale_errors)
    structure = "VALID" if not structural_errors else "INVALID"
    snapshot = "STALE" if stale else "CURRENT"
    review = (
        "INCOMPLETE" if structure == "INVALID"
        else "FLAGGED" if flagged_ids
        else "CLEAR"
    )
    status = "STALE SNAPSHOT" if stale else ("PASSED" if structure == "VALID" else "FAILED")
    missing_count = sum(
        1 for item in all_items
        if item.get("kind") == "claim" and returned_ids[item.get("item_id")] != 1
    )
    sampled_claims = sample.get("claims") if isinstance(sample, dict) else None
    metrics = {
        "sampled": len(sampled_claims) if isinstance(sampled_claims, list) else 0,
        "batches": len(batch_paths),
        "verified": sum(verdict == "VERIFIED" for verdict in real_verdicts),
        "flagged": sum(verdict != "VERIFIED" for verdict in real_verdicts),
        "missing": missing_count,
        "plant_verdict": plant_verdict or "MISSING",
    }
    return {
        "schema_version": 1,
        "run_id": run_id,
        "manifest_sha256": sample.get("manifest_sha256") if isinstance(sample, dict) else None,
        "status": status,
        "structure": structure,
        "snapshot": snapshot,
        "review": review,
        "flagged_ids": list(dict.fromkeys(flagged_ids)),
        "errors": errors,
        "metrics": metrics if status == "PASSED" else None,
        "diagnostics": metrics if status != "PASSED" else None,
    }


__all__ = ["validate_run"]
