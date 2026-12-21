# Ask

Use `wiki-ask` for ordinary questions. Use [research](research.md) only on an explicit `wiki-research` request. Apply the [trust boundary](../AGENTS.md#trust-boundary).

## Load / Skip

- **Load** the named owner page or run `_tools/wiki-run python3 -B _tools/wiki_lookup.py query --query "<keywords>" [--folder <entity-folder>]`. Ordinary `query` (default, `--intent general`, or legacy `--intent auto`) is always ranked and never scans the raw registry. The longest alias wins. Use `glossary --query "<term>"` for unclear terms and `backlinks <slug>` for inbound links.
- Search refreshes the local index only when needed. For a request that forbids writes, add `--no-rebuild` before `query`, `glossary` or `backlinks` and keep `-B`.
- **Skip** unrelated pages, `raw/`, full indexes and glossaries, filing rules and logging.

## Answer Contract

1. Read the relevant lines and follow a cited page if needed. A `[partial match]` covers only some terms. Try one alternate query or broaden the folder once. Page with `--offset N`. Report gaps if support is missing.
2. For a named file or page, extract the name or path yourself and run `--intent document --query "<name>"` with the name alone (honoring `--folder` when scoped). Use `--intent originals` with a source page path to list registered files. Show ambiguous choices and never silently substitute another file. On a miss for a partial title or when a name hides the topic, try one ranked `--intent general` fallback across all shelves (omit `--folder`). Read and cite the supporting passages: a topic hit is not proof of a named file, a miss is not proof of absence, and a registered path proves neither availability nor contents. Leave originals closed.
3. Check the subject, date, status, units and limits against the passage, including table headings and notes. Show the math and cite each input. Keep past and planned changes separate from current facts.
4. Answer in chat with clickable Markdown citations (`[Title](wiki/<folder>/<slug>.md)` or page paths). Distinguish records, owner reports, inference and conflicts. A newer date alone cannot settle a conflict. Never claim independent verification. Write only for requested filing or corrections below.
5. **Correction and miss loop.** When the user corrects a wrong or stale answer or flags a missed search, fix the owner page’s summary or status, or add a missing alias in `_meta/aliases.json`. Then record and verify the fix. No approval gate applies under `AGENTS.md`.
   - If `_meta/lookup-benchmark.json` is missing, create it with the first real entry below. If it exists, preserve all entries and other fields.
   - Append one object to `queries` with `mode` (`query` or `glossary`), `query` (the triggering question) and `expected` (a nonempty list of repo paths or glossary terms). For a stale or wrong excerpt, include `expected_snippet` as a nonempty list of stable facts to match.
   - Run `_tools/wiki-run python3 _tools/evals/wiki_eval_lookup.py --live-bench --strict` and `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.

## Analysis Capture

Use only when the user asks to file an answer as an analysis. Load [`_meta/schema.md`](../_meta/schema.md).

1. Confirm the candidate synthesizes 3+ pages (~300+ prose words) with durable domain value; otherwise stay in chat.
2. Name the analysis for the question, not its presumed answer (`## Summary`, `## Question`, `## Key findings`, topic sections, `## Open questions and gaps`, `## Related pages`).
3. Preview exact page text and log entry in chat and wait for explicit `approve`.
4. After approval, write the page, run `_tools/wiki-run python3 _tools/wiki_ops.py log-append --type analysis --title "<title>" ...`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.
