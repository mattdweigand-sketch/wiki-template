#!/usr/bin/env python3
"""Regression checks for prompt-artifact ownership and review clocks."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import copy
from datetime import date
from pathlib import Path

from eval_lib import Results
from wiki_prompt_artifacts import (
    load_prompt_artifact_registry,
    prompt_artifact_registry_errors,
    prompt_artifact_reviews_due,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
results = Results()
registry = load_prompt_artifact_registry(REPO_ROOT / "_meta/prompt-artifacts.json")

results.record(
    "live-prompt-artifact-registry-is-valid-and-complete",
    not prompt_artifact_registry_errors(registry, repo_root=REPO_ROOT),
)
clock_registry = {
    "collections": [
        {"artifact_id": "short-review", "last_reviewed": "2026-08-25", "review_interval_days": 90},
        {"artifact_id": "long-review", "last_reviewed": "2026-08-25", "review_interval_days": 180},
    ],
}
results.record(
    "fresh-review-clock-is-not-due",
    not prompt_artifact_reviews_due(clock_registry, as_of=date(2026, 8, 25)),
)
results.record(
    "expired-review-clock-is-due",
    prompt_artifact_reviews_due(clock_registry, as_of=date(2027, 8, 25))
    == ["long-review", "short-review"],
)

missing = copy.deepcopy(registry)
missing["collections"][-1]["paths"].pop()
results.record(
    "missing-workflow-coverage-fails",
    any(
        "prompt path coverage differs" in error
        for error in prompt_artifact_registry_errors(missing, repo_root=REPO_ROOT)
    ),
)

missing_wrapper = copy.deepcopy(registry)
missing_wrapper["collections"][0]["paths"].pop(0)
results.record(
    "missing-generated-wrapper-coverage-fails",
    any(
        "prompt path coverage differs" in error
        for error in prompt_artifact_registry_errors(missing_wrapper, repo_root=REPO_ROOT)
    ),
)

unknown_trigger = copy.deepcopy(registry)
unknown_trigger["review_triggers"] = ["model-change"]
results.record(
    "missing-harness-review-trigger-fails",
    any(
        "review_triggers" in error
        for error in prompt_artifact_registry_errors(unknown_trigger, repo_root=REPO_ROOT)
    ),
)

raise SystemExit(results.finish())
