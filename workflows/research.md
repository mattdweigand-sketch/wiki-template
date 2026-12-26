# Research — Claim-Verified Wiki Research

Use **only** when the user explicitly invokes `wiki-research`, `$wiki-research`, or `/wiki-research` (never inferred from importance or complexity).

## Load / Skip

- **Load:** candidate pages via `wiki_lookup.py query`, their cited source pages, only the `raw/` files cited by those sources, and provenance/citation rules in [`_meta/schema.md`](../_meta/schema.md).
- **Skip:** unrelated folders, unrelated raw files, and maintenance workflows outside evidence review.

## Steps

1. Define the question. Use [the same search](ask.md#load--skip) to narrow the page set. Expand only for named gaps.
2. Read selected pages, cited source pages, and their cited `raw/` files. Note contradictions, unsupported claims, and gaps before drafting.
3. Extract every citation-bearing line on the selected pages:
   ```bash
   _tools/wiki-run python3 _tools/wiki_sample.py --path wiki/<entity-folder>/<page>.md
   ```
4. Run [Claim Evidence Review](lint.md#claim-evidence-review) with fresh verifier subagents. Fix or exclude any flagged or unverified claims before drafting.
5. Draft only after verification passes, citing each supporting page and source inline.
6. Have a fresh reviewer verify the draft against the verified claims for support, scope, conflation, and citation fit.
7. Return only verified statements; remove or explicitly mark gaps, contradictions, and flagged claims.
8. If the user asks to file the result, use [Analysis Capture](ask.md#analysis-capture).
