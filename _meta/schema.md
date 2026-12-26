# Wiki Schema & Authoring Reference

Authoring spec for entity pages, citations, cross-referencing, and approval gates. Read on demand when creating, editing, or auditing pages. Machine-checked enums live in `_meta/entity-catalog.json`, `_meta/schema-vocabularies.json`, `_meta/raw-buckets.json`, and `_meta/aliases.json`.

## Frontmatter Contract

Entity pages under `wiki/<entity-type>/` require YAML frontmatter (copy [`_templates/entity.md`](../_templates/entity.md) or [`_templates/source.md`](../_templates/source.md)) followed by a leading `# <Title>` H1 heading matching YAML `title:`. The starter catalog ships four universal core types (`analyses`, `concepts`, `decisions`, `sources`) with folders created on demand; add domain-specific entity types to `_meta/entity-catalog.json` (and mirror them in `AGENTS.md`). The three pages at `wiki/` (`overview`, `glossary`, `index`) and the five in `wiki/_maintenance/` (`domain`, `contradictions`, `sourcing-queue`, `synthesis`, `log`) are exempt from entity frontmatter. Lint checks all live pages (outside the activity log) for broken links and stray tool tags.

- **Required keys:** `title`, `type` (matches folder per `_meta/entity-catalog.json`), `created` (`YYYY-MM-DD`), `updated` (`YYYY-MM-DD`), `sources` (list), `tags` (list), `confidence` (`high` | `medium` | `low`).
- **Type-specific required keys:** `source_type` on `wiki/sources/` only; `agent_use_cases` (nonempty list) on all non-source entity pages.
- **Accepted `sources:` items:** existing `raw/<bucket>/...` path on disk, bare kebab-case slug matching a `wiki/sources/` page, existing `wiki/.../*.md` path, `http(s)://` URL, or free text prefixed `experience:`, `web:`, `deliverable:`, or `source:`.
- **Optional keys:** `aliases` (alternate names indexed by `wiki_lookup.py`), `summary` (overrides `wiki/index.md` row; otherwise auto-extracted up to 180 chars), `review_by` (`YYYY-MM-DD` outcome-review checkpoint), `authority_freshness` (`current-state` | `deprecated`, optional ranking hint for `wiki_lookup.py`).

## Required Page Sections & Rules

- **Filenames:** lowercase kebab-case, no date prefix.
- **Structure:** (1) leading `# <Title>` H1 heading matching frontmatter `title:`, (2) one-line summary, (3) concise body (distill rather than endlessly appending), (4) `## Open questions / gaps` (required on non-source entity pages), (5) `## Related pages`.
- **Confidence restatement:** When `confidence` is `low`, restate it in the body. Track open disagreements in [Contradictions](../wiki/_maintenance/contradictions.md).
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
2. **Artifact promotion:** reusable distinction, framework, open-question resolution, operating rule, owner-page update, or reusable shared asset ([`_shared/README.md`](../_shared/README.md)).
3. **Synthesis promotion:** reviewed synthesis drafts or graded confidence/status updates.

Before writing any gated change, preview the exact proposed page text or diff (including log entry) in chat and wait for explicit `approve`. After approval, write files, append via `_tools/wiki_ops.py log-append`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`. Git commit history is the durable audit log.

## Maintenance Entry Shapes

### Glossary

```
### Term
**Type:** mental-model | domain-term | framework | principle | discipline | concept | strategy-positioning | wiki-convention
**Definition:** one or two sentences, no hedging.
**Source:** [Source Title](sources/<slug>.md) or experience: brief description
**Related:** [Page Title](<folder>/<slug>.md), [Page Title](<folder>/<slug>.md)
```

### Sourcing queue

```
### [Priority] Gap description
**What's missing:** specific claim or understanding that's absent
**Best source to fill it:** book, conversation, reflection, experiment, raw document
**Blocks:** [Page Title](../<folder>/<slug>.md) — what wiki page this would unlock or improve
```

### Contradictions

```
### [Status: open | resolved] Short description
**Claim A:** "quote or paraphrase" — source: [Source Title](../sources/<slug>.md)
**Claim B:** "quote or paraphrase" — source: [Source Title](../sources/<slug>.md)
**Opened:** YYYY-MM-DD
**Resolution:** what was decided and why (resolved), or interim handling while the entry stays open (optional)
**Resolved:** YYYY-MM-DD
```

### Synthesis

```
### YYYY-MM-DD - <run name>
**Inputs:** pages and logs consulted
**Approved:** promoted summaries or page updates (or "No change")
**Notes:** open questions or deferred candidates
```
