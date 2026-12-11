# Synthesize Workflow

## Load / Skip

- **Load:** `wiki/synthesis.md` (Current state + recent entries), `_tools/wiki-run python3 _tools/lint.py` output, `wiki/log.md` entries since the last `synthesis` entry, `wiki/overview.md`, and only the candidate pages signals point to (via `wiki_lookup.py index`). At drafting time, also load [`_meta/schema.md`](../../_meta/schema.md) and [`_meta/references.md`](../../_meta/references.md).
- **Skip:** full wiki, full `wiki/index.md`, unrelated `raw/` sources, and untouched entity folders. Open raw files only if a source-page claim itself looks suspect.

A bounded, memo-first synthesis pass: surface what the wiki now implies across pages with no file edits, and persist only what the user approves through the gate. Recommending **no change** is a valid, successful outcome.

## Core Question & Targets

**What does the wiki now know that no single page says cleanly yet?**

1. **Primary:** `wiki/overview.md` and `wiki/primer.md` routing.
2. **Secondary:** emergent frameworks or conclusions supported by 3+ pages with no page naming them.
3. **Backstop only:** per-page gap sections only when ingest plainly missed them.

Aim for ~5 high-signal candidates ranked by relevance to the configured domain (`wiki/domain.md`), future-agent utility, staleness risk, and supporting-page count.

## Candidate Signals & Classifications

Candidate signals: stale `overview.md`/`primer.md`/`synthesis.md`; emergent 3+ page framework; recent ingests challenging an existing thesis; recurring unresolved question; or stale page relative to a newer owner page. (One co-citation is not a cluster.)

Classify every candidate in chat using this packet:

```text
Candidate:
Pages consulted:
Claim now supported:
Why this matters:
Recommended home:
Proposed change:
Confidence:
Classification: Recommend draft | Defer | No change | Needs user judgment | Needs more source material
Approval needed:
```

Cite underlying pages, never `wiki/synthesis.md`. During review, prefer pruning/merging ambiguity over adding pages, and never smooth over contradictions — resolve clearly superseded claims narrowly or flag unresolved conflicts in `wiki/contradictions.md` first. Never copy volatile current-state (targets, prices, rates, dates, stages, model status) from owner pages into overview/primer/index; name the thread and link the owner page.

## Memo → Draft → Grade → Gate

1. **Memo:** present packets in chat with zero file edits.
2. **Select:** the user picks candidates to draft (**Draft this**). Selection permits staging outside the corpus, not saving.
3. **Stage:** new synthesized content defaults to `confidence: low` (restated in body per `_meta/schema.md`) and `status: draft` on meta pages unless the user explicitly graded that exact text. Include `wiki/synthesis.md`, `wiki/index.md`, and `wiki/log.md` (naming post-apply checks as pending) as staged postimages.
4. **Gate & Verify:**
   - New `wiki/analyses/` page: follow [Analysis Capture](../research/analysis-capture.md).
   - All other authored synthesis writes (including saving draft/low content, ledger updates, or graded confidence/status flips): follow [`_meta/references.md#approval-gate-contract`](../../_meta/references.md#approval-gate-contract) with `capture_boundary: "synthesis-promotion"` and `qualification.reviewed_synthesis: true`.
   - Do not hand-edit files after apply. A memo-only / do-nothing pass needs no log entry unless the user asks.

## Log Entry Shapes

Staged entry for an approved draft/edit pass:

```text
## [YYYY-MM-DD] synthesis | <short batch description>
Candidates considered: <count and signals>
Classifications: <counts>
Pages touched: <pages, or none>
Saved at draft/low pending claim grading: <pages>
Confidence changes explicitly graded: none | <pages>
Verification required after apply: capture_ledger.py, rebuild_referenced_by.py, lint.py --tier1
```

Staged entry for an approved promotion:

```text
## [YYYY-MM-DD] synthesis promotion | <short batch description>
Promoted after review: <pages>
Ledger updated: wiki/synthesis.md
Gate required: exact synthesis-promotion proposal through capture_gate.py
Verification required after apply: capture_ledger.py, rebuild_referenced_by.py, lint.py --tier1
```

## Cadence & Kill Switch

Run when lint's `synthesis_due` signal fires (`SYNTHESIS_BURST_THRESHOLD` in `_tools/wiki_lint_signals.py`) or when the user asks. If passes devolve into generic summaries rather than clearer framing, sharper questions, or surfaced contradictions, stop running this workflow and let ingest + lint carry the load.
