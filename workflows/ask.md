# Ask

Use `wiki-ask` for ordinary questions. Use [research](research.md) only on an explicit `wiki-research` request. Apply the [trust boundary](../AGENTS.md#trust-boundary).

## Load / Skip

- **Load** the named owner page or run `_tools/wiki-run python3 -B _tools/wiki_lookup.py query --query "<keywords>" [--folder <entity-folder>]`. Use `glossary --query "<term>"` for unclear terms and `backlinks <slug>` for inbound links. For an exact filename or path lookup, run `rg --files wiki/ raw/ | rg -i "<name>"`.
- Search refreshes `tmp/wiki-search.sqlite` only when needed. For a request that forbids writes, add `--no-rebuild` before `query`, `glossary`, or `backlinks` and keep `-B`.
- **Skip** unrelated pages, `raw/` contents, full indexes and glossaries, filing rules, and logging.

## Answer Contract

1. Read the relevant lines and follow a cited page if needed. A `[partial match]` covers only some terms. Try one alternate query or broaden the folder once. Page with `--offset N`. Report gaps if support is missing.
2. For a named file or page, locate it with `rg --files` or `wiki_lookup.py query`. Show ambiguous choices rather than guessing. Leave `raw/` originals closed during ordinary Q&A; `wiki-research` remains manual-only.
3. Check the subject, date, status, units, and limits against the passage, including table headings and notes. Show the math and cite each input. Keep past and planned changes separate from current facts.
4. Answer in chat, citing supporting passages with clickable Markdown links (`[Title](wiki/<folder>/<slug>.md)` or page paths). Distinguish records, owner reports, inference, and conflicts. A newer date alone cannot settle a conflict. Write only for requested filing or corrections below.
5. When the user corrects a wrong or stale answer or flags a missed search, fix the owner page or add a missing alias in `_meta/aliases.json`. Optionally add or update the query in `_meta/lookup-benchmark.json`, then run `_tools/wiki-run python3 _tools/test_wiki.py --live-bench` and `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`. These fixes need no approval under `AGENTS.md`.

## Analysis Capture

Use only when the user asks to file an answer as an analysis. Load [`_meta/schema.md`](../_meta/schema.md).

1. Confirm the candidate synthesizes 3+ pages (~300+ prose words) with durable domain value; otherwise stay in chat.
2. Name the analysis for the question, not its presumed answer (`## Summary`, `## Question`, `## Key findings`, topic sections, `## Open questions and gaps`, `## Related pages`).
3. Preview exact page text and log entry in chat and wait for explicit `approve`.
4. After approval, write the page, run `_tools/wiki-run python3 _tools/wiki_ops.py log-append --type analysis --title "<title>" ...`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.
