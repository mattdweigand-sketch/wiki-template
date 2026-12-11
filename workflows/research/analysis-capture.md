# Analysis Capture

Use when the user asks to file an answer as an analysis or another workflow routes to analysis capture.

## Load / Skip

- **Load:** the candidate answer, its synthesized pages, [`_meta/schema.md`](../../_meta/schema.md), and [`_meta/references.md#approval-gate-contract`](../../_meta/references.md#approval-gate-contract).
- **Skip:** unrelated pages, raw sources unless the calling workflow requires them, and other maintenance procedures.

## Contract

1. Verify the candidate meets `_meta/capture-policy.json` thresholds (word count, synthesized page count, durable domain context value). If not, answer in chat only.
2. Name the analysis for the question, not its presumed answer. Standard sections: `## Summary`, `## Question`, `## Key findings`, topic sections, `## Open questions and gaps`, `## Related pages`.
3. Stage the new analysis, `wiki/index.md` row, and `wiki/log.md` entry (noting post-apply checks as pending) under `tmp/<run>/`.
4. Follow [`_meta/references.md#approval-gate-contract`](../../_meta/references.md#approval-gate-contract) with `capture_boundary: "analysis-capture"`, actual `synthesized_pages`, `life_context: true`, `triggers: []`, and `reviewed_synthesis: false`. Only one new analysis may be included and it must be `primary_destination`.
5. Include `wiki/log.md` as an approved target only when filing an analysis or recording a requested query; do not append after apply.
