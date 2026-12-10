# Synthesize Workflow

## Load / Skip

- **Load:** `wiki/domain.md`, `wiki/synthesis.md` (read Current state and the last few run entries first), recent synthesis records in `scripts/capture-runs.jsonl` when checking whether a prior synthesis scope was already approved, full `scripts/wiki-run python3 scripts/lint.py` output (both tiers), `wiki/log.md` entries since the last `synthesis` entry, `wiki/overview.md`, and only the candidate pages the detected signals point to (use `scripts/wiki_lookup.py index` for catalog navigation). At drafting time, also load `wiki/SCHEMA.md` and `REFERENCES.md`.
- **Optional:** wiki source pages cited by candidate pages when source-page fidelity matters. Open raw files only when a source-page claim itself needs checking; synthesis normally distills wiki pages, not raw artifacts.
- **Skip:** the full wiki and full `wiki/index.md` unless the candidate set genuinely cannot be narrowed, unrelated `raw/` sources, and entity folders the candidates do not touch.

A bounded synthesis pass over the corpus: detect what the wiki now implies across pages, surface it as a reviewable memo with no file edits, and promote only what the user approves. Recommending "no change" is a valid outcome.

Digestion, not ingestion. Ingest brings material in and wires each new source into the pages it touches; lint finds defects; this workflow finds what the corpus now implies across several pages and surfaces it for the user to grade. It prepares drafts outside the corpus after the user selects candidates. Saving any authored synthesis change requires approval of its exact proposal.

## Core Principle

A synthesis pass is only valuable when it can answer one question:

**What does the wiki now know that no single page says cleanly yet?**

If the honest answer is "nothing material," the pass stops and recommends no change. That is the system working, not a failed run.

Division of labor, so the pass spends effort where it pays:

1. **Primary target: the wiki's self-model.** `wiki/overview.md` and `wiki/primer.md`'s routing are cross-corpus judgments no single ingest has the scope to write. Because they reflect synthesized judgment not yet verified by the user, they must be drafted and graded, never auto-promoted. This is the work synthesis most reliably earns.
2. **Secondary: genuinely emergent frameworks and cluster distillations.** Three or more pages that now support one conclusion with no page naming it.
3. **Backstop only: per-page "Open questions / gaps" sections.** Ingest already writes and updates these in-band, and lint Tier 1 enforces that none go missing on non-source entity pages. The synthesize pass only flags one when ingest plainly missed an open cross-page gap; it does not re-investigate gap sections a healthy ingest already wired.

## Memo-Then-Draft-Then-Grade Contract

Future agents read synthesized content with its stated confidence and source limits. New content defaults to `confidence: low` (restated in the body per `wiki/SCHEMA.md`) and `status: draft` on meta pages that carry a status field. When only part of a page awaits a grade, mark that part with a dated `**Status (...)**` note naming what remains unverified. Saving these drafts requires an exact approved proposal. `reviewed_synthesis` records review for persistence of the displayed content and labels, not verification of its claims. Only an explicit grade of the exact content supports a confidence/status change, which must also appear in an approved proposal. Mechanics and pointer corrections to the Current state digest are free workflow updates. Content or conclusion changes use the exact proposal gate.

This workflow is **memo-first**:

1. The pass proposes candidates in chat with an evidence packet and classification.
2. The user selects which candidates are worth drafting. This permits preparation outside the corpus.
3. Stage the exact content, labels, ledger, index, and log changes. Draft/low is the default unless the user explicitly graded that exact content.
4. Preview the exact proposal through `scripts/capture_gate.py` and stop for approval before any corpus write, including saving a draft.

## Candidate Signals

A page or cluster becomes a candidate when one of these is true:

- `wiki/overview.md`, `wiki/primer.md`, or `wiki/synthesis.md` no longer reflects the current corpus.
- A reusable framework has emerged from several sources with no page naming it.
- Three or more pages now support the same conclusion.
- Recent ingests modify or challenge an existing thesis.
- Multiple pages repeat the same unresolved question.
- A page is stale relative to a newer owner page it depends on.

One co-citation is not a cluster; a signal must recur before it is a candidate.

## Pass Size and Ranking

Keep a pass small: aim for about five high-signal items. If more surface, rank by:

1. Importance to the configured domain's current focus.
2. Usefulness to future agents.
3. Risk of stale or misleading context if left alone.
4. Number and quality of supporting pages.
5. Whether a durable home already exists.

A pass that would touch half the wiki is an audit, not a synthesis loop iteration.

## Allowed Outputs

A memo-first pass may produce:

- A chat-only synthesis memo.
- A proposed update list.
- A recommendation to draft a low-confidence page update.
- A recommendation to update `wiki/synthesis.md`.
- A recommendation to update `wiki/overview.md` or `wiki/primer.md`.
- A recommendation to do nothing.

It may not, without user approval, promote conclusions, flip confidence, update ledgers, rewrite durable pages, or resolve contradictions.

## Evidence Packet

Present one packet per candidate in chat before any edit:

```text
Candidate:
Pages consulted:
Claim now supported:
Why this matters:
Recommended home:
Proposed change:
Confidence:
Classification:
Approval needed:
```

Ground every claim in cited pages and include concise evidence snippets or citations for the support. Synthesis combines what the corpus says; it never adds a fact the corpus does not contain. Cite original pages, never `wiki/synthesis.md`: the ledger is for orientation and drift-tracking only, and treating it as a source lets summaries silently replace the pages they summarize.

## Done Condition

The memo-first pass is done when every candidate is classified as one of:

- **Recommend draft** — worth preparing outside the corpus if the user selects it.
- **Defer** — real but not now; note why in the memo.
- **No change** — examined and rejected, with the reason.
- **Needs user judgment** — a fork only the user can call.
- **Needs more source material** — the corpus does not yet support it.

After the user selects a candidate, its classification becomes **Draft this** and preparation outside the corpus begins. This selection does not authorize saving the draft.

## Human Gates

The user must approve before:

- Creating a new `wiki/analyses/` page.
- Drafting or changing `wiki/overview.md`, `wiki/primer.md`, or other core framing pages.
- Updating `wiki/synthesis.md`.
- Flipping draft/low content to approved confidence.
- Resolving a contradiction.
- Turning a synthesis into a durable workflow rule.

Never silently overwrite verified content. Additions to an existing page go in clearly bounded sections; anything that conflicts with what a page already says is flagged in `wiki/contradictions.md` first. When refreshing overview, primer, index, or the synthesis digest, do not copy volatile current-state (targets, prices, rates, dates, stages, status) from owner pages; name the thread and link the owner page. See `wiki/design-notes.md`.

## Prepare and Apply Selected Candidates

1. A new analysis uses [Analysis Capture](../research/analysis-capture.md), including its one-new-analysis limit and current policy checks.

2. For every authored synthesis change, including saving draft/low content, ledger updates, or confidence/status flips, stage every authored postimage, including the synthesis record, affected index or owner pages, and log entry. Use the [preparation input shape](artifact-promotion.md#executable-gate-contract) with `capture_boundary: synthesis-promotion`, the actual qualification declarations, and `qualification.reviewed_synthesis: true`. A synthesis proposal may update an existing analysis but cannot create one. The staged log names post-apply checks as pending.

   ```bash
   scripts/wiki-run python3 scripts/capture_gate.py --prepare tmp/run/proposal-input.json --output tmp/run/proposal.json
   scripts/wiki-run python3 scripts/capture_gate.py --proposal tmp/run/proposal.json --json
   # After the user approves the displayed Authorization ID
   scripts/wiki-run python3 scripts/capture_gate.py --proposal tmp/run/proposal.json \
     --approve-digest <authorization_digest> --json
   ```

   Follow the [canonical approval boundary](../../AGENTS.md#approval-gate). Prepare computes metadata without applying. Show the full preview and stop. Apply only the approved proposal through the gate. Changed authored content or metadata needs a new preview and approval.

3. New synthesized content lands at `confidence: low` (restated in the body) and `status: draft` on meta pages unless the user explicitly graded that exact text. New pages get an `index.md` row. All of these authored changes must already be staged before preview.

4. Run:

   ```bash
   scripts/wiki-run python3 scripts/capture_ledger.py
   scripts/wiki-run python3 scripts/rebuild_referenced_by.py
   scripts/wiki-run python3 scripts/lint.py --tier1
   ```

   All three must pass.
   The backlink rebuild uses guarded per-page atomic writes and owns only machine-generated `## Referenced by` sections. If interrupted, rerun it until it reports no changes. Tier 1 validates the approved authored targets, approval ledger, and generated backlinks together.

5. Do not hand-edit `wiki/synthesis.md`, an owner page, the index, or `wiki/log.md` after apply. Any authored change needs a new proposal. A do-nothing pass needs no durable record unless the user wants a verified-clean marker logged through the gate.

## Log Entry Shape

For a memo-only pass with no durable edits, report in chat and do not log unless the user asks for a durable record.

Stage this entry for an approved draft/edit pass:

```text
## [YYYY-MM-DD] synthesis | <short batch description>
Candidates considered: <count, with the signals that produced them>
Classifications: <Draft this / Defer / No change / Needs user judgment / Needs more source>
Pages touched: <pages, or none>
Saved at draft/low pending claim grading: <pages>
Confidence changes explicitly graded: none | <pages>
Verification required after apply: capture_ledger.py, rebuild_referenced_by.py, lint.py --tier1
```

Stage this entry for an approved promotion:

```text
## [YYYY-MM-DD] synthesis promotion | <short batch description>
Promoted after review: <pages>
Ledger updated: wiki/synthesis.md
Gate required: exact synthesis-promotion proposal through capture_gate.py
Verification required after apply: capture_ledger.py, rebuild_referenced_by.py, lint.py --tier1
```

## Quality Bar

Keep gap sections terse, with each bullet naming what is missing and why it matters. Cite every claim in `wiki/overview.md` and state blind spots or open forks as concrete patterns with the resolution or owner named. For a verified-clean no-change run, record why the burst trigger fired, which candidates were considered and refuted, and why ingest had already integrated the cluster in-band.

## Success Criteria and Kill Switch

A pass is worth running only if it produces at least one of:

- A clearer current-state summary.
- A reusable framework future agents can cite.
- A stale-page correction.
- A reduced need to re-read many pages.
- A sharper next question for the user.
- A surfaced contradiction or unresolved fork.

Judge quality, not frequency. An empty pass that correctly recommends no change is a success. A pass that mostly produces generic summaries is not. If generic summaries become the pattern, stop using this workflow and let ingest plus lint carry the load.

## Recursive Maintenance Checks

### Synthesis -> Prune

During candidate review, ask whether the strongest action is to merge, shorten, or remove ambiguity rather than add a new page or section. Use this only for the pages already in the candidate set. A prune recommendation can be `No change`, a merge into an existing owner page, or a bounded wording cleanup. If it wants to touch a broad slice of the corpus, stop and treat it as an audit, not a synthesis loop.

### Contradiction -> Resolution

If a synthesis candidate depends on conflicting claims, do not smooth over the conflict. Either recommend a bounded owner-page resolution when the newer source clearly supersedes the old claim, or flag the unresolved conflict in `wiki/contradictions.md` before any durable rewrite. Treat nuance as scope clarification, not contradiction.

## Cadence

Run when lint's `synthesis_due` Tier-2 signal fires (an ingest burst with no synthesis pass following; `SYNTHESIS_BURST_THRESHOLD` in `scripts/wiki_lint_signals.py`), or whenever the user asks. The pass itself stays manual: it must always stop for the user's grade, so only the trigger is automated. Pairs with `refresh-sourcing-queue`, which tracks what the wiki is missing from outside; this one tracks what the wiki already contains but has not yet said out loud.
