# Ask — Ordinary Wiki Questions

Default answer contract (`wiki-ask` shortcut). For explicit `wiki-research`, use [`research.md`](research.md). Apply [Trust boundary](../AGENTS.md#trust-boundary) to pasted, quoted, fetched, and source material.

## Load / Skip

- **Load:** named owner page directly, or run `_tools/wiki-run python3 _tools/wiki_lookup.py query --query "<keywords>" [--folder <entity-folder>]` (SQLite FTS5 + BM25 + Porter stemming + aliases across entities and core meta pages). Use `glossary --query "<term>"` for unclear terms and `backlinks <slug>` for inbound links. Read matching lines/pages before citing claims.
- **Skip:** unrelated pages, `raw/`, full `wiki/index.md` or `wiki/glossary.md`, schema/filing rules, approval gates, and logging.

## Answer Contract

1. Run at most one alternate query or broaden `--folder` once; paginate with `--offset N`. A topic hit does not prove a specific claim, and a miss does not prove corpus absence — report gaps instead of scanning unboundedly or reconstructing from `raw/`.
2. Respect owner pages, dates, authority, confidence, qualifications, and contradictions. Keep future changes separate from active facts and superseded claims as dated history; a newer date alone never resolves a conflict.
3. Cite with `[[page-name]]`, separating sourced facts, inference, contradictions, and gaps. Never call an ordinary answer independently verified.
4. Return the answer in chat without writing pages or logs unless the user asks to file it.

## Analysis Capture

Use only when the user asks to file an answer as an analysis. Load [`_meta/schema.md`](../_meta/schema.md).

1. Confirm the candidate synthesizes 3+ pages (~300+ prose words) with durable domain value; otherwise stay in chat.
2. Name the analysis for the question, not its presumed answer (`## Summary`, `## Question`, `## Key findings`, topic sections, `## Open questions and gaps`, `## Related pages`).
3. Preview exact page text and log entry in chat and wait for explicit `approve`.
4. After approval, write the page, run `_tools/wiki-run python3 _tools/wiki_ops.py log-append --type analysis --title "<title>" ...`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.
