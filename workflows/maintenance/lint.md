# Lint the Wiki

Use when the user says "lint the wiki". Invoking `/wiki-lint` or `wiki-lint` authorizes the full workflow including Step 3's verifier-agent evidence check (skip Step 3 only if the user says "deterministic lint only", "no subagents", or "skip evidence check", and note that in the report).

## Load / Skip

- **Load:** [Claim Evidence Review](evidence-review.md) for Step 3, wiki pages as needed, `wiki/contradictions.md`, `wiki/sourcing-queue.md`, and [ingest Step 3](../ingest/CONTEXT.md#step-3--update-existing-pages) for Step 2. Verifier agents may read only raw files cited by their assigned claims.
- **Skip:** unrelated `raw/` sources and other workflow sections.

## Steps

1. Run the deterministic linter from the repo root:

   ```bash
   _tools/wiki-run python3 _tools/lint.py
   ```

   - **Tier 1** exits non-zero on failure; fix all Tier-1 failures (not judgment calls).
   - **Tier 2** (`TIER2_SIGNALS` in `_tools/lint_signals.py`) is a ranked review worklist. Add links only when editorially meaningful. Add entries to `wiki/_state/lint-adjudications.json` only after the user confirms a durable no-change (with reason + date; `reviewed_recompile_candidates` binds `compiled_sha256` and `source_sha256` of `canonical_authored_text`).
   - Signal handling: `unconsumed_sources` → link from owner page or adjudicate; `recompile_candidates` → classify as No change / Small update / Recompile / Contradiction / False positive; `glossary_volatile_status` → rewrite as dated fact or delegate to owner page; `review_due` → grade via [review](review.md); `log_rotation_due` → [rotate-log](rotate-log.md).

2. Judgment-only checks the script does not attempt:
   - Contradictions between pages (flag in `wiki/contradictions.md` before changing claims)
   - Superseded claims still presented as current (follow [ingest Step 3](../ingest/CONTEXT.md#step-3--update-existing-pages))
   - Concepts mentioned repeatedly without their own page, or inconsistent terminology

3. Sampled claim-evidence check (explicit source tags on authored evidentiary lines):
   ```bash
   _tools/wiki-run python3 _tools/wiki_evidence.py sample --run-id YYYYMMDD-HHMMSS
   ```
   Pass `tmp/evidence-check/<run-id>/` to [Claim Evidence Review](evidence-review.md). A failed plant or stale snapshot permits a fresh sample under a new run ID (record the reason).

4. Propose Tier-2 and judgment fixes; apply approved fixes, then update `wiki/contradictions.md` and `wiki/sourcing-queue.md`.
5. Leave other runs' scratch files alone; never delete `deliverables/`.
6. Append to `wiki/log.md`:

```text
## [YYYY-MM-DD] lint
Issues found: ...
Fixes applied: ...
Reviewed/no-change: ...
Evidence check: run <id>; manifest <sha256>; sampled N; batches B; flagged M; fixed K; rejected R; plant <verdict>; fidelity passed; replayable: no
Contradictions opened/closed: ...
```

7. Sync and verify the logged tree:
   ```bash
   _tools/wiki-run python3 _tools/wiki_ops.py sync
   _tools/wiki-run python3 _tools/lint.py
   ```
8. Optional cleanup may remove only this run's `tmp/evidence-check/<run-id>/` after validation, logging, and final lint.

Precision `K/M` grades Step 3 over time; if false positives dominate across 3+ runs, retune or retire Step 3.
