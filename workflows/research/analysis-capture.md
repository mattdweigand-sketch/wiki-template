# Analysis Capture

Use when the user asks to file an answer as an analysis or another canonical workflow routes to analysis capture.

## Load / Skip

- **Load:** the candidate answer, its synthesized pages, the citation rules in `_meta/schema.md`, and the policy and proposal references below.
- **Skip:** unrelated pages, raw sources unless the calling workflow requires them, and other maintenance procedures.

The [approval rule](../../AGENTS.md#approval-gate) requires a substantial synthesis with durable domain-context value. [capture-policy.json](../../_meta/capture-policy.json) owns the current word and page thresholds.

Stage every authored postimage, including the analysis, index row, and log entry. Use the [preparation input shape](../maintenance/artifact-promotion.md#executable-gate-contract) with `capture_boundary: analysis-capture`, the actual `synthesized_pages` count, `life_context: true` (indicating durable domain-context value), `triggers: []`, and `reviewed_synthesis: false`. Only one new analysis may be included and it must be primary. Index and log sidecars are allowed. Counts and durable-context value are declarations for the user to review.

```bash
_tools/wiki-run python3 _tools/capture_gate.py --prepare tmp/run/proposal-input.json --output tmp/run/proposal.json
_tools/wiki-run python3 _tools/capture_gate.py --proposal tmp/run/proposal.json --json
# After the user approves the displayed Authorization ID
_tools/wiki-run python3 _tools/capture_gate.py --proposal tmp/run/proposal.json \
  --approve-digest <authorization_digest> --json
```

Preparation computes hashes, modes, and scope and creates only the new proposal. Show the full preview and stop for approval. Apply through the gate. After apply, run `_tools/wiki-run python3 _tools/capture_ledger.py`, `_tools/wiki-run python3 _tools/rebuild_referenced_by.py`, and `_tools/wiki-run python3 _tools/lint.py --tier1`. The rebuild owns generated backlinks. All authored changes must be approved targets. The staged log names post-apply checks as pending.

If the filing test fails, answer in chat only. Include `wiki/log.md` as an approved target only when an analysis will be filed or the user asked for a durable query record. Do not append to it after apply.

Name an analysis for the question, not its presumed answer. A filed analysis normally uses `## Summary`, `## Question`, `## Key findings`, topic sections as needed, `## Open questions / gaps`, and `## Related pages`.
