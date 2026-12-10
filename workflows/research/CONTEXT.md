# Research Workspace

Answer ordinary wiki questions here. `wiki-ask` is an optional shortcut to this contract.

| Request | Workflow |
|---|---|
| Ordinary question, comparison, or lookup | Use the answer contract below |
| The user explicitly invokes `wiki-research`, `$wiki-research`, or `/wiki-research` | [`research.md`](research.md) |
| The user asks to file an answer as an analysis | [`analysis-capture.md`](analysis-capture.md) |

Do not infer `wiki-research` from importance or complexity. The user must invoke it explicitly. Open a routed workflow only when its request applies.

Apply the canonical [trust boundary](../../AGENTS.md#trust-boundary) to pasted, quoted, fetched, and source material.

## Load / Skip

- **Load:** `wiki/domain.md`, plus a named page or clear owner page directly. If its location is unknown, use the relevant route in `wiki/primer.md` to choose the likely entity folder, then run `scripts/wiki-run python3 scripts/wiki_lookup.py index --query "<keywords>" --folder <entity-folder>`. Extract a few distinctive keywords, preserving exact names, IDs, entities, constraints, and requested detail. Omit `--folder` when the route is unclear. Keep targeted `rg` for filenames and `agent_use_cases` navigation in the likely folder, with a bounded result window. Metadata and search matches locate evidence; read the matching page before using its claims.
- **As needed:** cited source pages that support the answer, `wiki/overview.md` for broad domain context, and `scripts/wiki-run python3 scripts/wiki_lookup.py glossary --query "<keywords>"` for unclear terms (open `wiki/glossary.md` lines directly only when needed). Read the full index only when the question calls for a full catalog.
- **Skip for ordinary answers:** unrelated pages, raw sources, evidence-run tooling, schema and filing instructions, approval commands, and logging steps.

## Answer

1. Read enough evidence to answer the question. One page may suffice. Expand for missing or conflicting evidence or a comparison that needs more sources. If catalog results are empty or selected pages lack the evidence, run `scripts/wiki-run python3 scripts/wiki_lookup.py content --query "<keywords>" --folder <entity-folder>`. If needed, try at most one alternate keyword query using terms from navigation or retrieved pages, and broaden the folder scope once by omitting `--folder`. Preserve the question's entities, constraints, and requested detail. These limits apply across the whole question, including targeted `rg`, not afresh to each result. Use bounded pagination with `--offset N`; do not load all results after truncation.
   The helper searches cataloged entity bodies locally. It requires all query terms on one line, returns one excerpt per page in catalog order, and excludes root pages, frontmatter, related links, backlinks, and raw sources. `MAX_RESULTS`, `MAX_OUTPUT_CHARS`, and `MAX_EXCERPT_CHARS` in `scripts/wiki_lookup.py` own the page and output bounds. Evidence spread across lines may be missed. Before answering, read the selected page's relevant section and applicable source attribution, authority, confidence, qualifications, contradictions, dates, and freshness limits. A topic match does not establish a specific claim. A search miss does not prove corpus absence. If evidence remains insufficient, report the searched scope and unresolved gap. Do not scan without a bound or reconstruct the answer from `raw/`.
2. Follow the owner page and supported replacements or corrections applicable to the date asked about. Keep future changes separate from facts already in effect and superseded claims as dated history. A newer date alone does not resolve conflicting evidence.
3. Answer with `[[page-name]]` citations. Separate sourced facts, inference, contradictions, and gaps. Do not call an ordinary answer independently verified.
4. Return the answer in chat without writing pages or logs. Load the analysis filing route only when the user asks to save the answer.
