# Lint the Wiki

Use this workflow when the user says "lint the wiki" or invokes `wiki-lint`.

## Load / Skip

- **Load:** `wiki/domain.md`, [Claim Evidence Review](evidence-review.md) for Step 3, and all wiki pages — lint is the one task that legitimately needs breadth — plus `wiki/contradictions.md` and `wiki/sourcing-queue.md`. For Step 2, also load [ingest Step 3](../ingest/CONTEXT.md#step-3--update-existing-pages). During the evidence check in Step 3, verifier agents may also load only the raw files cited by sampled claims.
- **Skip:** unrelated `raw/` sources and other workflow sections.

## Steps

Lint is split by enforcement tier. Machine-checkable rules run as a deterministic script; only the rules that need genuine judgment are read by the agent.

Invoking `/wiki-lint` or `wiki-lint` is an explicit request to run this full workflow, including the verifier-agent evidence check in Step 3. Do not ask for separate confirmation before using those verifier agents. If the user says "deterministic lint only", "no subagents", or "skip evidence check", skip Step 3 and say so in the final report.

1. Run the deterministic linter from the repo root:

   ```bash
   scripts/wiki-run python3 scripts/lint.py
   ```

   **Tier 1** exits non-zero on any failure. `TIER1_PATH_CHECKS` and `TIER1_PAGE_CHECKS` in `scripts/wiki_lint_page_checks.py` and the runner in `scripts/wiki_lint_tier1.py` enumerate it. Fix Tier-1 failures; they are not judgment calls. **Tier 2** is a ranked worklist; `TIER2_SIGNALS` in `scripts/wiki_lint_signals.py` enumerates it and the report labels each signal. Signals without a subsection below are self-explanatory from their label; only categories governed by `read_adjudications` in `scripts/wiki_lint_repository_checks.py` accept adjudication suppressions, whereas self-clearing signals (such as `sourcing_queue_count_drift`, `log_rotation_due`, `owner_status_missing`, `owner_self_drift`, `authority_owner_mismatch`, `uncited`, `thin`, `review_due`, `synthesis_due`, and `adjudication_dead`) clear when the underlying page or maintenance task is addressed.

   Add links only when the relationship is editorially meaningful, whatever the score. Leave weak candidates unresolved and log them as reviewed/no-change.

   Do not promote a Tier-2 signal to Tier 1 because the risk feels important. Promote only after at least two reviewed maintenance cycles show high precision, false positives are structural enough to suppress or model as owned data, and each finding has a deterministic fix. `status_drift`, `recompile_candidates`, and broad citation-support checks stay Tier 2 by default. Machine-checkable shape and reference failures can gate sooner: malformed proof/config, invalid adjudication entries, impossible authority refs, predictive authority without `review_by`, and source pages marked as current-state authority.

   ### Adjudications

   `scripts/lint-adjudications.json` silently suppresses findings, so add an entry only after the user has reviewed the candidate and called it a durable no-change. Record the reason and date; remove an entry to re-open it. One-off or uncertain verdicts stay in the log only. `adjudication_dead` lists entries that suppressed nothing this run: prune them, or keep them deliberately when the candidate is expected to return. Dormant-by-design categories (`hub_pages`, `reviewed_status_drift`) are excluded from that report.

   `reviewed_recompile_candidates` entries are revision-specific: record `compiled_sha256` and `source_sha256`, each the SHA-256 of `canonical_authored_text(page_text).encode("utf-8")` from `scripts/_wiki_parse.py`. Either digest changing ends suppression. Legacy entries with neither digest suppress nothing; do not fill their digests without a new review.

   ### Record-isolation and unconsumed-source candidates

   `home_record_isolation` (when enabled in `scripts/home-records.json` for a structured property or operations record set) and `unconsumed_sources` (sources no non-source, non-meta entity page cites with an authored link) both mean a source was filed but never integrated. Treat each hit as a prompt to wire one editorially meaningful `[[link]]` from the right owner page, not to force a weak link. Durable standalones go under `reviewed_home_record_isolation` or `reviewed_unconsumed_sources`; `accepted_orphans` entries are suppressed automatically.

   ### Current-state drift candidates

   `status_drift` flags pages older than a newer dated `**Status (...)**` or `**Status note (...)**` on a registered owner in `scripts/current-state-owners.json`. Source pages are never the stale side. Register an owner only when it single-sources an evolving fact through a dated Status note it keeps current. Do not register settled records or bump fake dates; retire an owner when it stops evolving.

   Classify each pair as:
   - **Historical:** leave as-is; optionally adjudicate under `reviewed_status_drift`.
   - **Current summary:** narrow-edit the stale summary into a pointer to the owner page.
   - **Pointer/catalog row:** keep only stable page-description language; remove volatile values.
   - **Contradiction:** flag in `wiki/contradictions.md` before changing content.

   Pairs are directional: `[stale surface, newer owner page]`. This is a date proxy: it misses stale prose on pages bumped for unrelated reasons and cannot see `index.md`, so sweep index rows with `rg` during maintenance.

   ### Authority metadata candidates

   `authority_missing` flags high-confidence pages without `authority_kind`. Backfill the smallest useful metadata, or adjudicate under `reviewed_authority_missing`. Add metadata only where it changes future agent behavior (current-state owners, dated Status pages, `review_by` pages, predictive analyses, and actionable operational, goal, investment, health, or property pages). Do not use `authority_kind: none` to quiet a prompt. Resolve `authority_owner_mismatch` by registering the owner, changing the authority ref, or pointing the page at itself.

   ### Compiled-page recompile candidates

   `recompile_candidates` flags compiled non-source pages whose authored source links point to newer source pages. Classify each as **No change**, **Small update**, **Recompile**, **Contradiction**, or **False positive**. Use source pages first; open raw files only when the source page is insufficient, wording matters, or the source page looks suspect. Pairs are directional: `[compiled non-source page, newer source page]`.

   ### Glossary volatile-status candidates

   `glossary_volatile_status` flags glossary entries with volatile status language (`VOLATILE_STATUS_RE` in `scripts/wiki_lint_contract.py`), which `status_drift` cannot see. Rewrite as a **dated fact** ("issued 2026-06-30") or **delegate** to the owner page. Adjudicate under `reviewed_glossary_volatile` only for definitional usage ("ARR not yet recognized" defines CARR). Never adjudicate a status claim that is merely true today.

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
      scripts/wiki-run python3 scripts/wiki_evidence.py sample --run-id YYYYMMDD-HHMMSS
      ```

   2. Inspect `tmp/evidence-check/<run-id>/sample.json`, then pass that exact run directory to [Claim Evidence Review](evidence-review.md). Keep adjudicated claims in the sample's accounting. If the corpus has zero citation-bearing lines yet, record `sampled 0` and skip verifier dispatch.
   3. A failed plant or stale snapshot permits a fresh random sample under a new run ID. Record the reason. Fix malformed or incomplete artifacts before trusting any counts. Keep the sample size, hidden plant, and verifier rules unchanged.
4. Propose fixes for Tier-2 candidates and the judgment checks, and ask which ones to apply. Tier-1 failures are not optional. Residual Tier-2 candidates are acceptable when they have been reviewed and the relationship is too weak, duplicated, under-sourced, or already represented well enough to leave a compiled page unchanged.
5. After applying fixes, update `wiki/contradictions.md` and `wiki/sourcing-queue.md`.
6. Rebuild the catalog and auto-generated inbound-link sections from the repo root:

   ```bash
   scripts/wiki-run python3 scripts/rebuild_index.py
   scripts/wiki-run python3 scripts/rebuild_referenced_by.py
   ```

   This regenerates every page's `## Referenced by` block from one immutable authored-page snapshot, then applies changed pages with guarded per-page atomic writes. Run it after link fixes so orphan and asymmetric-link findings are reflected. Rerun after interruption until it reports no changes.
7. Re-run `scripts/wiki-run python3 scripts/lint.py` and confirm Tier 1 is clean before finishing.
8. Leave other runs' scratch files alone. A workflow owns only the scratch paths it created. `deliverables/` accumulates by design under `AGENTS.md`; do not delete its contents for age or staleness. Tier 1 requires top-level deliverable files to live inside clearly labeled subfolders.
9. Append to `wiki/log.md`:

```text
## [YYYY-MM-DD] lint
Issues found: ...
Fixes applied: ...
Reviewed/no-change: ...
Evidence check: run <id>; manifest <sha256>; sampled N; batches B; flagged M; fixed K; rejected R; plant <verdict>; fidelity passed; replayable: no
Contradictions opened/closed: ...
```

10. Run `scripts/wiki-run python3 scripts/lint.py --tier1` once more. This final run proves the logged tree, not the pre-log tree.

11. Optional cleanup may remove only this run's exact `tmp/evidence-check/<run-id>/` directory, after successful evidence validation, logging, and final lint. Keep pending proposals, other runs, and retained export ZIPs untouched.

The evidence-check line is the check grading itself: `K/M` is precision, computable by grepping the log. The manifest proves the in-run artifact set only while `tmp/evidence-check/<run-id>/` exists; the log preserves counts and a manifest hash, not the exact historical sample. After optional run cleanup the run is non-replayable, and a later run cannot retroactively validate missing or failed historical evidence. If false positives dominate across three or more runs, retune the verifier contract. A zero-flag streak alone never retires it; only a failed plant or bad precision does.
