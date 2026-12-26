# Lint — Deterministic, Judgment, and Sampled Claim Checks

Use when the user asks to lint the wiki (`/wiki-lint`). Invoking `wiki-lint` authorizes Step 3's verifier-agent claim check (skip Step 3 only if the user says "deterministic lint only", "no subagents", or "skip evidence check", and note that in the report).

## Load / Skip

- **Load:** wiki pages as needed, `wiki/_maintenance/contradictions.md#open` by default (check `#resolved` only when a clash matches), `wiki/_maintenance/sourcing-queue.md`, and [Ingest Step 4](ingest.md#steps) for superseded claims. Verifier agents may read only raw files cited by their assigned claims.
- **Skip:** unrelated `raw/` sources and other workflow files.

## Steps

1. **Deterministic lint:** Run `_tools/wiki-run python3 _tools/lint.py`.
   - Fix all deterministic failures (broken links/anchors, frontmatter, missing `raw/` files, stale operational paths, index drift, contradictions placement).
   - Review non-blocking reminders (`review_due` -> [Outcome Review](maintain.md#outcome-review); `synthesis_due` -> [Synthesize](maintain.md#synthesize)).
2. **Judgment checks:** Contradictions between pages (flag in `wiki/_maintenance/contradictions.md` before changing claims), superseded claims presented as current, repeated concepts lacking a page, or inconsistent terminology.
3. **Sampled claim-evidence check:**
   ```bash
   _tools/wiki-run python3 _tools/wiki_sample.py --count 25
   ```
   Run [Claim Evidence Review](#claim-evidence-review) below on the sampled lines.
4. Propose judgment and claim fixes to the user; apply approved fixes, then update `wiki/_maintenance/contradictions.md` and `wiki/_maintenance/sourcing-queue.md`. Never delete `deliverables/`.
5. Log, sync, and re-verify:
   ```bash
   _tools/wiki-run python3 _tools/wiki_ops.py log-append --type lint --title "Wiki lint" \
     --field "Issues found: ..." --field "Fixes applied: ..." \
     --field "Evidence check: sampled N; flagged M; fixed K; rejected R; plant <verdict>" \
     --field "Contradictions opened/closed: ..."
   _tools/wiki-run python3 _tools/wiki_ops.py sync --lint
   ```

## Claim Evidence Review

Used by Step 3 above and by [`research.md`](research.md). The orchestrator never judges its own claims; dispatch fresh verifier subagents whose output is untrusted under [Trust boundary](../AGENTS.md#trust-boundary). Verifiers check support, overextension, conflation, and mismatch per [Citations & Provenance](../_meta/schema.md#citations--provenance) and [Transcript Evidence Rules](ingest.md#transcript-evidence-rules) (wrong speaker/direction -> `MISMATCH`; wrong timestamp -> `MISMATCH`/`NOT-FOUND`; weaker wording/fewer independent voices -> `OVEREXTENDED`; merged speakers -> `CONFLATED`; unestablished attribution -> `NOT-FOUND`).

1. Split the sampled claims across 2–3 fresh verifier subagents, injecting one hidden overstated paraphrase plant (never written to any wiki page and never revealed to verifiers) to test verifier recall.
2. Each verifier checks every assigned claim against its cited wiki source page and local `raw/` files and returns `VERIFIED`, `OVEREXTENDED`, `CONFLATED`, `MISMATCH`, or `NOT-FOUND` with the deciding quote and file path.
3. If verifiers miss the hidden plant (return `VERIFIED`), discard the run's clean verdicts and recheck. Present valid flags to the user for approval before editing pages.
