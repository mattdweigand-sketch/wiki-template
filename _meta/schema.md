# Wiki Schema Reference

Reference spec for entity types, page format, and source-type summary guidance. `AGENTS.md` and the workflow router point here for bulky reference content; this file is read on demand when authoring or auditing pages.

---

## Entity Types

<!-- parity:catalog key=entity-catalog -->
<!-- parity:enum key=entity-table-folders -->
| Type | Location | Purpose | Review date | Authority freshness | Verification |
|---|---|---|---|---|---|
| **Analysis** | `wiki/analyses/` | A synthesized answer, comparison, brief, or other durable output. | optional | contextual | when-authority-requires |
| **Competitor** | `wiki/competitors/` | A competing vendor, alternative, or substitute and its positioning. | optional | stable-meaning | when-authority-requires |
| **Concept** | `wiki/concepts/` | An idea, term, framework, or mental model used in the configured domain. | optional | stable-meaning | when-authority-requires |
| **Customer** | `wiki/customers/` | A named customer or segment, its use cases, relationship, and risks. | optional | current-state | when-authority-requires |
| **Decision** | `wiki/decisions/` | A decision, its reasoning, rejected alternatives, and outcome-review checkpoint. | optional | contextual | when-authority-requires |
| **Feature** | `wiki/features/` | A specific capability and the jobs or workflows it supports. | optional | stable-meaning | when-authority-requires |
| **Goal** | `wiki/goals/` | An active objective with success criteria, status, blockers, and a dated outcome review. | optional | current-state | before-consequential-action |
| **Health** | `wiki/health/` | A health protocol, experiment, practice, or current context; not medical advice. | optional | current-state | before-consequential-action |
| **Initiative** | `wiki/initiatives/` | A strategic program or bet that may coordinate several projects. | optional | contextual | when-authority-requires |
| **Investment** | `wiki/investments/` | An investment thesis, position, current view, risks, and open questions; not financial advice. | optional | current-state | before-consequential-action |
| **Learning** | `wiki/learnings/` | A durable lesson tied to evidence or lived experience. | optional | stable-meaning | when-authority-requires |
| **Metric** | `wiki/metrics/` | A measurement definition, formula, owner, and observed values. | optional | current-state | when-authority-requires |
| **Partner** | `wiki/partners/` | A vendor, integration partner, channel partner, or collaborator. | optional | current-state | when-authority-requires |
| **Person** | `wiki/people/` | An individual, collaborator, stakeholder, or role in the configured domain. | optional | stable-meaning | when-authority-requires |
| **Persona** | `wiki/personas/` | A user or buyer archetype with goals, pain points, and authority. | optional | stable-meaning | when-authority-requires |
| **Policy** | `wiki/policies/` | A binding rule, its scope, authority, exceptions, and review expectations. | optional | current-state | when-authority-requires |
| **Process** | `wiki/processes/` | An operational procedure with triggers, inputs, steps, outputs, owners, and exceptions. | optional | current-state | when-authority-requires |
| **Product** | `wiki/products/` | An offering, its positioning, users, and core jobs. | optional | stable-meaning | when-authority-requires |
| **Project** | `wiki/projects/` | Bounded work with a concrete output, completion condition, status, and lessons. | optional | contextual | when-authority-requires |
| **Property** | `wiki/properties/` | A property owner manual covering systems, status, maintenance, vendors, and records. | optional | current-state | before-consequential-action |
| **Skill** | `wiki/skills/` | A demonstrated capability, proficiency, and the evidence behind it. | optional | stable-meaning | when-authority-requires |
| **Source** | `wiki/sources/` | A summary of one raw artifact and what that evidence supports. | optional | immutable-source | when-authority-requires |
| **System** | `wiki/systems/` | A technical or operational dependency with ownership, interfaces, and failure modes. | optional | current-state | when-authority-requires |
| **Team** | `wiki/teams/` | An organizational group with responsibilities and interfaces. | optional | current-state | when-authority-requires |

---

## Page Format

Every entity page (any page inside a `wiki/<entity-type>/` folder) must have this YAML frontmatter. Meta pages at the `wiki/` root (domain, index, log, overview, glossary, primer, sourcing-queue, contradictions, synthesis) and factory references under `_meta/` (`schema.md`, `references.md`, `design-notes.md`) are exempt from this frontmatter contract and may carry their own lightweight frontmatter, with a descriptive `type` outside the entity enum (for example `domain`, `meta`, or `primer`). `_tools/lint.py` enforces the per-page frontmatter contract on entity pages only, while `wiki/` meta pages still receive meta-level checks (dangling links, stray tags, status-note parsing).

The parity-marker comments shown in this reference are doc-tooling markers, not page template content. Omit them when authoring page frontmatter.

```yaml
---
title: <page title>
<!-- parity:enum key=entity-type -->
type: analysis | competitor | concept | customer | decision | feature | goal | health | initiative | investment | learning | metric | partner | person | persona | policy | process | product | project | property | skill | source | system | team
created: YYYY-MM-DD
updated: YYYY-MM-DD
sources: [provenance list — see the accepted forms below]
source_type: <value from _meta/schema-vocabularies.json>  # SOURCE PAGES ONLY
tags: [relevant tags]
confidence: <value from _meta/schema-vocabularies.json>
agent_use_cases:
  - <e.g., "surfacing what is known about a topic before starting work">
  - <e.g., "identifying relevant past decisions before making a new one">
---
```

`source_type` is required on pages in `wiki/sources/` and omitted elsewhere. `agent_use_cases` is required on every entity page except `sources/`; meta pages are exempt because they sit outside the entity frontmatter contract.

`sources:` accepts, per item: a `raw/` path (must exist on disk), a bare kebab-case slug (must name a `wiki/sources/` page), a URL, or free-text provenance prefixed `experience`, `web`, `deliverable`, or `source` followed by a colon or space (for example `experience: <brief description>`). On source pages, raw paths also define ownership for `wiki/_state/raw-artifacts.json`. A directory path owns its complete regular-file closure. Each raw artifact has exactly one source-page owner. `_tools/lint.py` and `_tools/wiki_provenance.py` check the machine-checkable rules.

Optional fields:

- `summary: <one-line catalog summary>` overrides the `wiki/index.md` summary row when `_tools/rebuild_index.py` runs (when omitted, existing curated summaries in `wiki/index.md` are preserved and new pages default to their first prose paragraph).
- `review_by: YYYY-MM-DD` opts a page into outcome review. Ordinary decisions, goals, analyses, and other types enroll by judgment under `_meta/entity-catalog.json`. An explicitly predictive page must have a review date. `_tools/review_due.py` and lint's `review_due` signal list dates due today or earlier. The [review workflow](../workflows/maintenance/review.md) records outcomes and advances or clears the date. After a prediction resolves, choose an appropriate existing nonpredictive freshness value before removing its date. Preserve the authority kind and reference unless new evidence requires a change.

Optional authority metadata:

- `authority_kind: <value from _meta/schema-vocabularies.json>`
- `authority_ref: <repo-relative path, URL, or short prose for mixed/local-resource>`
- `authority_freshness: <value from _meta/schema-vocabularies.json>`
- `verify_before_action: true | false`
- `last_verified: YYYY-MM-DD`

`sources:` is provenance: what evidence produced the page. `authority_*` is current truth: what an agent should trust or re-check before acting on volatile claims. Adoption is incremental; these fields are optional, but `authority_kind` is required whenever any other authority field is present.

`authority_ref` always uses full repo-relative paths or URLs, never the bare-slug shorthand accepted by `sources:`. Use `raw/...` for raw artifacts, `wiki/sources/name.md` for source pages, `wiki/<folder>/name.md` for owner pages, `http://` or `https://` for external authority, and `source:` prose only for mixed/local-resource cases where one deterministic path is not enough.

Freshness defaults guide authoring; lint does not infer them. Note that `contextual` in the Entity Types catalog table above means no single default freshness is presumed for `analyses/`, `decisions/`, `initiatives/`, or `projects/` — `contextual` is a catalog-only marker in `_meta/entity-catalog.json`, not an allowed frontmatter value in `_meta/schema-vocabularies.json`. Write `authority_freshness` only when the page differs from its type default, is a registered current-state owner, or is explicitly predictive/deprecated.

| authority_freshness | Default for |
|---|---|
| `immutable-source` | `sources/` pages |
| `stable-meaning` | `concepts/`, `competitors/`, `features/`, `learnings/`, `people/`, `personas/`, `products/`, `skills/`, settled `decisions/`, completed `projects/` |
| `current-state` | registered current-state owners; live `customers/`, `goals/`, `health/`, `investments/`, `metrics/`, `partners/`, `policies/`, `processes/`, `properties/`, `systems/`, `teams/`, active `projects/` pages |
| `event-log` | ledger-style pages where newest dated entry matters |
| `predictive` | opt-in forward-looking `analyses/`, `initiatives/`, or `decisions/`; requires `review_by` |
| `deprecated` | no default; always explicit |

Source page example (`raw-source` authority; `authority_freshness` stays omitted because `immutable-source` is the `sources/` type default):

```yaml
type: source
source_type: notes
sources: [raw/documents/architecture-walkthrough.md]
authority_kind: raw-source
authority_ref: raw/documents/architecture-walkthrough.md
```

Compiled page pointing at a source-page authority:

```yaml
type: concept
sources: [architecture-walkthrough]
authority_kind: source-page
authority_ref: wiki/sources/architecture-walkthrough.md
```

Current-state owner example:

```yaml
type: system
authority_kind: mixed
authority_ref: "source: raw operational records, source pages, and owner-verified status notes"
authority_freshness: current-state
verify_before_action: true
last_verified: 2026-09-01
```

Followed by:

1. **One-line summary** (used in `index.md` and in agent-retrieved snippets)
2. **Body** — structured with headers, lists, and tables
3. **Open questions / gaps** section — what remains unknown. Required on every non-source entity page (Tier-1 linted: `open-questions`); optional on source pages (include it when the source left real unknowns, e.g. paywalled or preview-only material).
4. **Related pages** section — `[[wiki-page-name]]` links, typed with relationship labels when the relationship is clear. Plain-text entries without `[[ ]]` are permitted for pages that do not exist yet (e.g. `- Billing Migration Plan (page to create)`) or for de-linked terms kept deliberately as prose; they carry no graph edge.

**Filenames:** kebab-case, no date prefix. Page titles in frontmatter may be title-cased.

**Citations:** When stating a specific fact, append `(source: [[source-filename]])`. When stating an opinion or inference, prefix with `Inference:` or `Hypothesis:`.

Four provenance rules:

1. **Quotes are verbatim or unmarked.** Text inside quotation marks attributed to a source must appear in that source word for word. If you compressed or synthesized it, drop the quotation marks or label it ("own framing, synthesized from `[[page]]`").
2. **Vague stays vague.** If the source says "a recent study" or "last month", do not upgrade it to a named or dated reference. Convert relative dates to absolute only with hedging that preserves the source's own uncertainty.
3. **Assembled lists are labeled.** An enumeration compiled from points scattered across a source is synthesis, not extraction. Prefix with `Inference:` or state that the list is synthesized.
4. **Transcript attribution is raw-verified.** When a claim depends on who spoke, exact wording, a timestamp, dialogue sequence, or interaction direction, verify it against the raw transcript rather than relying only on a source-page summary. Preserve unavailable or ambiguous speaker/timestamp information instead of inferring it. Follow `workflows/ingest/transcript-evidence.md`.

## Related Page Labels

In `## Related pages`, prefer a typed label (`Supports`, `Contradicts`, `Depends on`, `Derived from`, `Part of`, `Related`) when the relationship is clear. `_meta/schema-vocabularies.json` is the sole machine authority, and [references.md](references.md) documents each label's meaning. Use plain `- [[page]]` only when a label would add noise; `_tools/rebuild_referenced_by.py` reads embedded `[[page]]` links either way.

**Live current-state:** Do not restate volatile specifics for a changing thread (target, price, status, dates, rates, stage, model state) across pages. Put those values on the owner page, register the owner in `wiki/_state/current-state-owners.json`, and let other pages link the owner with stable pointer language. See [design-notes.md](design-notes.md) for the single-source current-state convention.

---

## Source Summaries

Choose the narrowest `source_type` governed by `_meta/schema-vocabularies.json`. Summaries should state what the source can support, what needs care, the main claims, and open gaps. A source page is an evidence map, not proof that every source claim is true.

---

## Confidence Values

The allowed values are governed by `_meta/schema-vocabularies.json`. These bullets explain how to use the current values:

- `high` — multiple sources agree, or a primary authoritative source (direct experience, primary research, or official record)
- `medium` — single solid source, or strong inference from consistent signals
- `low` — speculation, early hypothesis, or a single off-hand mention
- `contested` — sources or experiences actively disagree; page records both positions and links to `wiki/contradictions.md`

When confidence is `low` or `contested`, restate it in the page body. For `contested`, include a `## Disagreement` section naming sources on each side.
