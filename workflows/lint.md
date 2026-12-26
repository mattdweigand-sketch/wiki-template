# Lint — Deterministic, Judgment, and Claim Evidence Checks

Use when the user asks to lint the wiki (`/wiki-lint`). Invoking `wiki-lint` authorizes Step 3's verifier-agent evidence check (skip Step 3 only if the user says "deterministic lint only", "no subagents", or "skip evidence check", and note that in the report).

## Load / Skip

- **Load:** wiki pages as needed, `wiki/_maintenance/contradictions.md#open` by default (check `#resolved` only when a clash matches), `wiki/_maintenance/sourcing-queue.md`, and [Ingest Step 4](ingest.md#steps) for superseded claims. Verifier agents may read only raw files cited by their assigned claims.
- **Skip:** unrelated `raw/` sources and other workflow files.

## Steps

1. **Deterministic lint:** Run `_tools/wiki-run python3 _tools/lint.py` (always verifies full raw SHA-256 digests).
   - Run `_tools/wiki-run python3 _tools/wiki_evidence.py check` to trace citation chains and report old review results that no longer match the checkout. Fix live errors before sampling. Keep prior reviews for history. A clean chain alone does not prove the claim.
   - For a stale review, match the prior claims to their current lines. Use `sample --run-id <new-id> --line <page>:<number>` with one `--line` per claim. Record removed claims separately and rerun the independent review. Use two batches for a single claim. Skip sampling when there are no claims.
   - **Tier 1** exits non-zero; fix all Tier-1 failures. A `stale-path` finding names the file and line of a missing repo path in operational guidance. Check plain text and command examples as well as links.
   - **Tier 2** (`TIER2_SIGNALS` in `_tools/lint_signals.py`) is a ranked review worklist. Adjudicate durable no-changes in `wiki/_state/lint-adjudications.json` only after the user confirms (with `reason` + `date`; `reviewed_recompile_candidates` binds `compiled_sha256` and `source_sha256`, and `reviewed_stale_owner_links` binds `dependent_sha256` and `owner_sha256` of `canonical_authored_text`).
   - Signal routes: `unconsumed_sources` -> link from owner page or adjudicate; `recompile_candidates` -> classify (No change / Small update / Recompile / Contradiction / False positive); `stale_owner_links` -> update stale present-tense claims on the dependent page or adjudicate; `bloated_entities` -> distill or adjudicate; `glossary_volatile_status` -> rewrite as dated fact or delegate to owner; `review_due` -> [Outcome Review](maintain.md#outcome-review); `log_rotation_due` -> [Rotate Log](maintain.md#rotate-log); `synthesis_due` -> [Synthesize](maintain.md#synthesize); `adjudication_dead` -> prune or refresh digest in `wiki/_state/lint-adjudications.json`; `quote_mismatch` -> verify against source and fix or adjudicate; `orphans` -> link from an owner page or adjudicate; `uncited` -> add source citation or label as `Inference:` / `Hypothesis:`.
2. **Judgment checks:** Contradictions between pages (flag in `wiki/_maintenance/contradictions.md` before changing claims), superseded claims presented as current, repeated concepts lacking a page, or inconsistent terminology.
3. **Sampled claim-evidence check:**
   ```bash
   _tools/wiki-run python3 _tools/wiki_evidence.py sample --run-id YYYYMMDD-HHMMSS
   ```
   Run [Claim Evidence Review](#claim-evidence-review) below on `tmp/evidence-check/<run-id>/`.
4. Propose Tier-2 and judgment fixes; apply approved fixes, then update `wiki/_maintenance/contradictions.md` and `wiki/_maintenance/sourcing-queue.md`. Leave other runs' scratch files alone; never delete `deliverables/`.
5. Log, sync, and re-verify:
   ```bash
   _tools/wiki-run python3 _tools/wiki_ops.py log-append --type lint --title "Wiki lint" \
     --field "Issues found: ..." --field "Fixes applied: ..." --field "Reviewed/no-change: ..." \
     --field "Evidence check: run <id>; manifest <sha256>; sampled N; batches B; flagged M; fixed K; rejected R; plant <verdict>; fidelity passed; replayable: no" \
     --field "Contradictions opened/closed: ..."
   _tools/wiki-run python3 _tools/wiki_ops.py sync --lint
   ```
   Optional cleanup may remove only this run's `tmp/evidence-check/<run-id>/` afterward. Precision `K/M` grades Step 3 over time.

## Claim Evidence Review

Used by Step 3 above and by [`research.md`](research.md). Orchestrator never judges its own claims; dispatch fresh verifier contexts whose output is untrusted under [Trust boundary](../AGENTS.md#trust-boundary). Verifiers check support, overextension, conflation, and mismatch per [Citations & Provenance](../_meta/schema.md#citations--provenance) and [Transcript Evidence Rules](ingest.md#transcript-evidence-rules) (wrong speaker/direction -> `MISMATCH`; wrong timestamp -> `MISMATCH`/`NOT-FOUND`; weaker wording/fewer independent voices -> `OVEREXTENDED`; merged speakers -> `CONFLATED`; unestablished attribution -> `NOT-FOUND`).

1. Pick one sampled `claim_id` from `sample.json` and build 2–3 batches with one hidden overstated paraphrase plant (`--plant-claim` + `--plant-text`, which writes `plant.json` deterministically; never write the plant to a wiki page or reveal it to verifiers), then dispatch each `prompts/batch-NN.md` to one fresh verifier writing strict JSON to `verdicts/batch-NN.json`:
   ```bash
   _tools/wiki-run python3 _tools/wiki_evidence.py batches \
     --run-dir tmp/evidence-check/YYYYMMDD-HHMMSS --batches 3 \
     --plant-claim <claim-id> --plant-text "<overstated paraphrase>"
   ```
2. Validate before trusting counts (`STALE SNAPSHOT`, missed plant, altered prompts, or malformed verdicts invalidate the run):
   ```bash
   _tools/wiki-run python3 _tools/wiki_evidence.py verify --run-dir tmp/evidence-check/YYYYMMDD-HHMMSS
   ```
3. Adjudicate valid-run flags with the user: fix confirmed defects (without hedge inflation), count rejected flags as false positives, and record durable quote-shaped false positives in `wiki/_state/lint-adjudications.json`.
