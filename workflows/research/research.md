# Wiki Research

Use this workflow only when the user explicitly invokes `wiki-research`, `$wiki-research`, or `/wiki-research`. It is not the default for important or complex questions.

## Load / Skip

- **Load:** `wiki/domain.md`, `wiki/primer.md`, bounded catalog rows via `_tools/wiki-run python3 _tools/wiki_lookup.py index --query "<keywords>"`, the pages needed for the question, their cited source pages, only the raw files in those sources' verified closure, `workflows/maintenance/evidence-review.md`, and the citation and provenance rules in `_meta/schema.md`.
- **Skip:** unrelated entity folders, unrelated raw files, and maintenance workflows other than the evidence-review instructions.

## Steps

1. Define the question and exact page set. Start narrow. Expand only when a named gap requires it.
2. Read those pages, cited source pages, and only their raw closure. Record contradictions, unsupported claims, and missing evidence before drafting.
3. Build an exact-page evidence sample that includes every citation-bearing authored line using the supported explicit source tags from those pages. Ordinary navigation links and natural-language attribution without those tags are outside this sample.

   ```bash
   _tools/wiki-run python3 _tools/wiki_evidence.py sample \
     --run-id YYYYMMDD-HHMMSS \
     --path wiki/<entity-folder>/<page>.md \
     --path wiki/<entity-folder>/<other-page>.md
   ```

4. Pass `tmp/evidence-check/<run-id>/` to [Claim Evidence Review](../maintenance/evidence-review.md). That shared procedure owns the hidden plant, batches, verifiers, validation, and adjudication. A stale, incomplete, or invalid run blocks drafting a verified answer. If failed plant calibration or a stale snapshot requires a fresh run, rebuild with the same exact page set under a new run ID and record the reason. Repair malformed or incomplete artifacts without expanding scope.
5. Draft after the run passes. Bind every returned statement to one or more verified claim IDs. Put page and source citations beside the statement.
6. Give the draft and named claims to a fresh reviewer. The reviewer checks support, scope, conflation, citation fit, and flagged source claims.
7. Return only statements marked `VERIFIED`. Remove or mark gaps, contradictions, and flagged claims.
8. If the user asks to file the result, follow [Saving an Analysis](CONTEXT.md#saving-an-analysis).
