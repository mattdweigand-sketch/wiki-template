# Lint the Wiki

Use this workflow when the user says "lint the wiki".

## Load / Skip

- **Load:** [Claim Evidence Review](evidence-review.md) for Step 3 and all wiki pages — lint is the one task that legitimately needs breadth — plus `wiki/contradictions.md` and `wiki/sourcing-queue.md`. For Step 2, also load [ingest Step 3](../ingest/CONTEXT.md#step-3--update-existing-pages). During the evidence check in Step 3, verifier agents may also load only the raw files cited by sampled claims.
- **Skip:** unrelated `raw/` sources and other workflow sections.

## Steps

Lint is split by enforcement tier. Machine-checkable rules run as a deterministic script; only the rules that need genuine judgment are read by the agent.

Invoking `/wiki-lint` or `wiki-lint` is an explicit request to run this full workflow, including the verifier-agent evidence check in Step 3. Do not ask for separate confirmation before using those verifier agents. If the user says "deterministic lint only", "no subagents", or "skip evidence check", skip Step 3 and say so in the final report.

1. Run the deterministic linter from the repo root:

   ```bash
   _tools/wiki-run python3 _tools/lint.py
   ```

   **Tier 1** exits non-zero on any failure (`_tools/wiki_lint_page_checks.py` and `_tools/wiki_lint_tier1.py`). Fix Tier-1 failures; they are not judgment calls. **Tier 2** is a ranked worklist (`TIER2_SIGNALS` in `_tools/wiki_lint_signals.py`). Only categories governed by `read_adjudications` in `_tools/wiki_lint_repository_checks.py` accept adjudication suppressions; self-clearing signals (`sourcing_queue_count_drift`, `log_rotation_due`, `uncited`, `thin`, `review_due`, `synthesis_due`, `adjudication_dead`) clear when the underlying page or maintenance task is addressed.

   Add links only when the relationship is editorially meaningful, whatever the score. Leave weak candidates unresolved and log them as reviewed/no-change.

   ### Adjudications

   `wiki/_state/lint-adjudications.json` silently suppresses findings, so add an entry only after the user has reviewed the candidate and called it a durable no-change. Record the reason and date; remove an entry to re-open it. `adjudication_dead` lists entries that suppressed nothing this run (`hub_pages` is excluded). `reviewed_recompile_candidates` entries are revision-specific (`compiled_sha256` and `source_sha256` of `canonical_authored_text`); either digest changing ends suppression.

   ### Unconsumed sources

   `unconsumed_sources` flags source pages no non-source entity page cites with an authored link. Wire one editorially meaningful `[[link]]` from the right owner page, or adjudicate durable standalones under `reviewed_unconsumed_sources` (`accepted_orphans` are suppressed automatically).

   ### Compiled-page recompile candidates

   `recompile_candidates` flags compiled non-source pages whose authored source links point to newer source pages. Classify each as **No change**, **Small update**, **Recompile**, **Contradiction**, or **False positive**. Use source pages first; open raw files only when wording matters or the source page looks suspect.

   ### Glossary volatile-status candidates

   `glossary_volatile_status` flags glossary entries with volatile status language (`VOLATILE_STATUS_RE` in `_tools/wiki_lint_contract.py`). Rewrite as a **dated fact** or **delegate** to the owner page. Adjudicate under `reviewed_glossary_volatile` only for definitional usage.

   ### Outcome reviews

   `review_due` lists pages whose `review_by` has passed. Grade them through [review](review.md).

2. Read the pages to assess the judgment-only checks the script deliberately does not attempt:
   - Contradictions between pages (flag in `wiki/contradictions.md` before changing anything)
   - Superseded or corrected claims still presented as current, including missed updates and unclear history notes. Confirm the change from evidence and follow [ingest's replacement rule](../ingest/CONTEXT.md#step-3--update-existing-pages). Preserve accurate dated history. This is agent judgment, not a script verdict based on age.
   - Concepts mentioned but lacking their own page
   - Terms used inconsistently, where the right canonical term is a judgment call
3. Run the evidence check over citation-bearing authored lines with supported explicit source tags. This checks citation support, including transcript attribution, through independent verifiers. It does not find every natural-language attribution.

   1. Choose a fresh run ID, then build a sample. The script sorts the current population, generates an OS-random seed, samples up to 25 without replacement, and records working-tree file and line hashes. Production has no seed override.

      ```bash
      _tools/wiki-run python3 _tools/wiki_evidence.py sample --run-id YYYYMMDD-HHMMSS
      ```

   2. Inspect `tmp/evidence-check/<run-id>/sample.json`, then pass that exact run directory to [Claim Evidence Review](evidence-review.md). Keep adjudicated claims in the sample's accounting.
   3. A failed plant or stale snapshot permits a fresh random sample under a new run ID. Record the reason. Fix malformed or incomplete artifacts before trusting any counts. Keep the sample size, hidden plant, and verifier rules unchanged.
4. Propose fixes for Tier-2 candidates and the judgment checks, and ask which ones to apply. Tier-1 failures are not optional. Residual Tier-2 candidates are acceptable when they have been reviewed and the relationship is too weak, duplicated, under-sourced, or already represented well enough to leave a compiled page unchanged.
5. After applying fixes, update `wiki/contradictions.md` and `wiki/sourcing-queue.md`.
6. Rebuild indexes and backlinks, append the log entry, then run final lint:

   ```bash
   _tools/wiki-run python3 _tools/rebuild_index.py
   _tools/wiki-run python3 _tools/rebuild_referenced_by.py
   ```

7. Leave other runs' scratch files alone; never delete `deliverables/` contents for age or staleness.
8. Append to `wiki/log.md`:

```text
## [YYYY-MM-DD] lint
Issues found: ...
Fixes applied: ...
Reviewed/no-change: ...
Evidence check: run <id>; manifest <sha256>; sampled N; batches B; flagged M; fixed K; rejected R; plant <verdict>; fidelity passed; replayable: no
Contradictions opened/closed: ...
```

9. Run `_tools/wiki-run python3 _tools/lint.py` and confirm Tier 1 is clean on the logged tree.
10. Optional cleanup may remove only this run's exact `tmp/evidence-check/<run-id>/` directory after successful validation, logging, and final lint.

The evidence-check line is the check grading itself: K/M is precision, computable by grepping the log. The manifest proves the in-run artifact set only while `tmp/evidence-check/<run-id>/` exists; the log preserves counts and a manifest hash, not the exact historical sample. After optional run cleanup the run is non-replayable, and a later run cannot retroactively validate missing or failed historical evidence. If false positives dominate across three or more runs, retune the verifier contract or retire step 3. A zero-flag streak alone never retires it; only a failed plant or bad precision does.
