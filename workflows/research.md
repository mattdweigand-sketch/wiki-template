# Research — Claim-Verified Wiki Research

Use **only** when the user explicitly invokes `wiki-research`, `$wiki-research`, or `/wiki-research` (never inferred from importance or complexity).

## Load / Skip

- **Load:** candidate pages via `wiki_lookup.py query`, their cited source pages, only the `raw/` files in those sources' verified closure, and provenance/citation rules in [`_meta/schema.md`](../_meta/schema.md).
- **Skip:** unrelated folders, unrelated raw files, and maintenance workflows outside evidence review.

## Steps

1. Define the question. Use [the same search](ask.md#choose-the-search) to narrow the page set. Expand only for named gaps. Search and literal checks never replace the independent review below.
2. Read selected pages, cited source pages, and their raw closure. Note contradictions, unsupported claims, and gaps before drafting.
3. Build an exact-page evidence sample covering every citation-bearing authored line:
   ```bash
   _tools/wiki-run python3 _tools/wiki_evidence.py sample \
     --run-id YYYYMMDD-HHMMSS --path wiki/<entity-folder>/<page>.md
   ```
4. Run [Claim Evidence Review](lint.md#claim-evidence-review) on `tmp/evidence-check/<run-id>/`. Any stale, incomplete, or invalid run blocks drafting; rebuild under a fresh run ID if needed.
5. Draft only after the run passes, binding every statement to verified claim IDs with inline page/source citations.
6. Have a fresh reviewer verify the draft against the named claims for support, scope, conflation, citation fit, and flagged claims.
7. Return only `VERIFIED` statements; remove or explicitly mark gaps, contradictions, and flagged claims.
8. If the user asks to file the result, use [Analysis Capture](ask.md#analysis-capture).
