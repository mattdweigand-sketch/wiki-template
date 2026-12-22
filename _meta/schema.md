# Wiki Schema & Authoring Reference

Authoring spec for entity pages, citations, cross-referencing, and approval gates. Read on demand when creating, editing, or auditing pages. Machine-checked enums live in `_meta/entity-catalog.json`, `_meta/schema-vocabularies.json`, `_meta/raw-buckets.json`, and `_meta/aliases.json` (sole machine authorities — never duplicate enum lists here).

## Frontmatter Contract

Entity pages under `wiki/<entity-type>/` require YAML frontmatter (copy [`_templates/entity.md`](../_templates/entity.md) or [`_templates/source.md`](../_templates/source.md)) followed by a leading `# <Title>` H1 heading matching YAML `title:`. The starter catalog ships four universal core types (`analyses`, `concepts`, `decisions`, `sources`) with folders created on demand; add domain-specific entity types to `_meta/entity-catalog.json` (and mirror them in `AGENTS.md`). Meta pages (`overview`, `glossary`, `index` at `wiki/` root; `domain`, `status`, `log`, `sourcing-queue`, `contradictions`, `synthesis` under `wiki/_maintenance/`) and generated shelf indexes (`wiki/<entity-type>/_index.md`) are exempt from entity frontmatter but still linted for broken links and stray tags.

- **Required keys:** `title`, `type` (matches folder per `_meta/entity-catalog.json`), `created` (`YYYY-MM-DD`), `updated` (`YYYY-MM-DD`), `sources` (list), `tags` (list), `confidence` (`high` | `medium` | `low` | `contested`).
- **Type-specific required keys:** `source_type` on `wiki/sources/` only; `agent_use_cases` (nonempty list) on all non-source entity pages.
- **Accepted `sources:` items:** existing `raw/...` path (directory owns its full regular-file closure; register via `_tools/wiki_provenance.py register --source wiki/sources/<slug>.md`), bare kebab-case slug matching a `wiki/sources/` page, `http(s)://` URL, or free text prefixed `experience:`, `web:`, `deliverable:`, or `source:`.
- **Optional keys:** `aliases` (list of alternate names/shorthand indexed by `wiki_lookup.py`), `summary` (overrides `wiki/index.md` row; otherwise auto-extracted up to 180 chars), `review_by` (`YYYY-MM-DD` outcome-review checkpoint; required when `authority_freshness: predictive`).
- **Optional authority metadata:** `authority_kind` (required whenever any other authority key is set), `authority_ref` (full repo-relative path, URL, or `source:` prose for `mixed`/`local-resource`), `authority_freshness` (`immutable-source`, `stable-meaning`, `current-state`, `event-log`, `predictive`, `deprecated`), `verify_before_action` (`true` | `false`), `last_verified` (`YYYY-MM-DD`). Write `authority_freshness` when differing from type defaults, on registered current-state owners, or when `predictive`/`deprecated`.

## Required Page Sections & Rules

- **Filenames:** lowercase kebab-case, no date prefix.
- **Structure:** (1) leading `# <Title>` H1 heading matching frontmatter `title:`, (2) one-line summary, (3) structured body (`<18 KB` authored body on non-source entities — distill rather than endlessly appending), (4) `## Open questions / gaps` (required on non-source entity pages), (5) `## Related pages`.
- **Confidence restatement:** When `confidence` is `low` or `contested`, restate it in the body; `contested` also requires a `## Disagreement` section naming sources on each side and a link to `[Contradictions](../_maintenance/contradictions.md)`.
- **Single-source current-state:** Keep volatile specifics (targets, prices, rates, dates, status, stages) on one owner page; other pages link the owner with stable pointers.

## Citations & Provenance

Append `(source: [<Source Title>](../sources/<source-slug>.md))` for specific facts (or `(sources: [A](../sources/a.md), [B](../sources/b.md))` for multiple sources); prefix opinions/inferences with `Inference:` or `Hypothesis:`.

1. **Quotes are verbatim or unmarked:** Quoted text attributed to a source must appear verbatim in that source; drop quotes or label synthesized framing (`own framing, synthesized from [Page](../folder/slug.md)`).
2. **Vague stays vague:** Preserve source uncertainty; never upgrade vague time/study references.
3. **Assembled lists are labeled:** Prefix synthesized cross-source enumerations with `Inference:`.
4. **Transcript attribution is raw-verified:** Follow [Transcript Evidence Rules](../workflows/ingest.md#transcript-evidence-rules) whenever speaker, exact wording, timestamp, sequence, or interaction direction matters.

## Cross-Referencing & Lookup

- Use standard relative Markdown links (`[Page Title](../folder/slug.md)`) for all internal links so every link resolves cleanly in GitHub, VS Code, Obsidian, and lint checks. Do not use `[[wikilinks]]` on live pages.
- In `## Related pages`, prefer typed labels from `_meta/schema-vocabularies.json` (`Supports`, `Contradicts`, `Depends on`, `Derived from`, `Part of`, `Related`) as `- Label: [Page Title](../folder/slug.md)`. Plain-text entries without links are valid for unwritten pages.
- Do **not** add `## Referenced by` blocks; `_tools/wiki_lookup.py backlinks <slug>` serves live inbound links from the SQLite index.
- Reciprocal link prompts: **Sources** ↔ Entity pages updated on ingest; **Concepts** ↔ Supporting sources, decisions, analyses; **Decisions** ↔ Affected concepts, analyses, domain entities; **Analyses** ↔ Synthesized pages and sources.
- Use `_tools/wiki-run python3 _tools/wiki_lookup.py query|glossary|backlinks` instead of reading full `wiki/index.md` or `wiki/glossary.md`.

## Source-Type Summary Focus

Choose the narrowest `source_type` governed by `_meta/schema-vocabularies.json`. Summaries should state what the source can support, what needs care, the main claims, and open gaps. A source page is an evidence map, not proof that every claim is true.

| `source_type` group | Emphasize | Treat with care |
|---|---|---|
| `book` / `course` / `help-doc` / `product-spec` | core thesis, models, scope, gaps | nuance lost in compression, version drift |
| `article` / `research` / `analyst-report` / `press` | main argument, methodology, caveats, publish date | longevity, external applicability |
| `podcast` / `video` / `call-transcript` | thesis, demonstrations, speaker context | spoken-word precision (raw-verify transcripts) |
| `conversation` / `notes` / `journal` / `slack-thread` | who said what, decisions, point-in-time state | memory drift, staleness |
| `board-doc` / `deck` / `exec-memo` / `strategy-doc` / `synthesis` | decisions, targets, framing, assumptions | aspirational claims vs verified outcomes |
| `crm-export` / `receipt` / `release-note` / `sales-battlecard` / `competitor-collateral` / `other` | exact facts, dates, metrics, factual core | inference beyond the artifact |

## Approval Gate Contract

Canonical contract for the three gated boundaries in [`AGENTS.md#approval-gate`](../AGENTS.md#approval-gate):

1. **Analysis capture:** new `wiki/analyses/` page synthesizing 3+ pages (~300+ prose words) with durable domain value.
2. **Artifact promotion:** reusable distinction, framework, open-question resolution, operating rule, reusable shared asset ([`_shared/README.md`](../_shared/README.md)), or owner-page update.
3. **Synthesis promotion:** reviewed synthesis drafts or graded confidence/status updates.

Before writing any gated change, preview the exact proposed page text or diff (including log entry) in chat and wait for explicit `approve`. After approval, write files, append via `_tools/wiki_ops.py log-append`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`. Git commit history is the durable audit log.

## Maintenance Entry Shapes

Canonical entry formats for live ledgers (kept here rather than duplicated inside human-facing pages):

- **Glossary (`wiki/glossary.md`):** `### <Term>` followed by `Type: domain-term | framework | principle | workflow-convention`, `Definition:` (1–2 sentences), `Source:` (`[Source Title](sources/<slug>.md)` or `experience: ...`), `Related:`.
- **Contradictions (`wiki/_maintenance/contradictions.md`):**
  - Open under `## Open`: `### [Status: open] <name>` with `Claim A:`, `Claim B:`, `Opened: YYYY-MM-DD`, `Why it matters:`, `Resolution needed:`.
  - Resolved under `## Resolved`: `### [Status: resolved] <name>` with `Opened:`, `Resolved:`, `Resolution:`, `Pages updated:`.
- **Sourcing queue (`wiki/_maintenance/sourcing-queue.md`):**
  - Open under matching priority heading: `### [Priority: high | medium | low] <summary>` with `Missing evidence:`, `Best source:`, `Blocks:`, `Status: open`.
  - Closed under `## Closed`: `### [Closed] <summary>` with `Resolved: YYYY-MM-DD`, `Source added:`, `Pages updated:`.
- **Synthesis run ledger (`wiki/_maintenance/synthesis.md`):** `### YYYY-MM-DD - <run name>` with `Inputs:`, `Drafts:`, `Approved:`, `Rejected:`, `Questions opened:`, `Questions closed:`, `Notes:`.
