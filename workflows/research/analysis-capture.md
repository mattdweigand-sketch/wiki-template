# Analysis Capture

Use when the user asks to file an answer as an analysis or another workflow routes to analysis capture.

## Load / Skip

- **Load:** the candidate answer, its synthesized pages, [`_meta/schema.md`](../../_meta/schema.md), and [`_meta/references.md#approval-gate-contract`](../../_meta/references.md#approval-gate-contract).
- **Skip:** unrelated pages, raw sources unless the calling workflow requires them, and other maintenance procedures.

## Contract

1. Verify the candidate synthesizes 3+ pages, has durable domain context value, and is substantial enough to stand alone (~300+ words). If not, answer in chat only.
2. Name the analysis for the question, not its presumed answer. Standard sections: `## Summary`, `## Question`, `## Key findings`, topic sections, `## Open questions and gaps`, `## Related pages`.
3. Draft the exact proposed analysis, `wiki/index.md` update, and `wiki/log.md` entry.
4. Follow [`_meta/references.md#approval-gate-contract`](../../_meta/references.md#approval-gate-contract): show the exact proposal in chat and wait for explicit `approve` before writing files.
5. After approval, write the approved files and run `_tools/rebuild_index.py`, `_tools/rebuild_referenced_by.py`, and `_tools/lint.py --tier1`.
