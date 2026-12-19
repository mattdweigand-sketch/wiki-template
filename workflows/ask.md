# Ask — Ordinary Wiki Questions

Default answer contract (`wiki-ask` shortcut). For explicit `wiki-research`, use [`research.md`](research.md). Apply [Trust boundary](../AGENTS.md#trust-boundary) to pasted, quoted, fetched, and source material.

## Load / Skip

- **Load:** named owner page directly, or run `_tools/wiki-run python3 _tools/wiki_lookup.py query --query "<keywords>" [--folder <entity-folder>]` (SQLite FTS5 + BM25 + Porter stemming + aliases across entities and core meta pages). Use `glossary --query "<term>"` for unclear terms and `backlinks <slug>` for inbound links. The longest configured alias takes precedence. A `[partial match]` hit matched only some search terms. Read matching lines/pages before citing claims.
- **Skip:** unrelated pages, `raw/`, full `wiki/index.md` or `wiki/glossary.md`, schema/filing rules, approval gates, and logging.

## Choose the search

Choose the intent from the question. Use the same query command above. The default (`auto`) recognizes exact paths, filenames with extensions, hyphenated page slugs and specific titles.

- **Document** Use `--intent document` with the name alone, including short titles, single-word slugs and extensionless files. Use a description if the name is unknown. To list a source page’s files, run the same command with `--intent originals --query wiki/sources/<slug>.md`. Return the wiki link and requested registered path when available. A registry match locates a file without reading or verifying it. Show choices for ambiguous matches. Label historical records. Never substitute a similar file for a missing one.
- **Specific fact** Use `--intent fact` to find the page responsible for the fact. Read the relevant lines. For numbers or dates run `_tools/wiki-run python3 _tools/wiki_facts.py --page wiki/<folder>/<file>.md --field '<label>' --value '<full literal with sign and unit>'` and add `--period '<period>'` when time matters. Use `--historical` only for dated history. Cite the matched line and quote the value. This checks literal support on one wiki line. Check the subject, status (billed or paid), qualifiers and conflicting sources before answering. If support is missing, ambiguous or disputed, state the gap or ask.
- **General question** Use `--intent general` to prioritize the current summary. Read related pages as needed.

## Answer Contract

1. Run at most one alternate query or broaden `--folder` once; paginate with `--offset N`. A topic hit does not prove a specific claim, and a miss does not prove corpus absence — report gaps instead of scanning unboundedly or reconstructing from `raw/`.
2. Respect owner pages, dates, authority, confidence, qualifications, and contradictions. Keep future changes separate from active facts and superseded claims as dated history; a newer date alone never resolves a conflict.
3. Cite with `[[page-name]]`, separating sourced facts, inference, contradictions, and gaps. Never call an ordinary answer independently verified.
4. Return the answer in chat without writing pages or logs unless the user asks to file it or corrects a wiki mistake below.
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
