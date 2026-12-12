# Wiki References

Stable factory reference for the wiki maintainer. Consult when authoring pages, checking cross-reference conventions, or when a routed workflow calls for it.

## Cross-Referencing Rules

- Use `[[filename-without-extension]]` for internal links.
- In `## Related pages`, format typed links as `- Label: [[page]]` using labels governed by `_meta/schema-vocabularies.json` (`Supports`, `Contradicts`, `Depends on`, `Derived from`, `Part of`, `Related`). Untyped links remain valid; prefer labels where they add signal.
- Never hand-edit `## Referenced by`; `_tools/wiki_ops.py sync` (or `backlinks`) regenerates it.
- Reciprocal authored-link prompts: **Sources** ↔ created/updated entity pages; **Concepts** ↔ related concepts, decisions, sources; **Decisions** ↔ concepts, analyses, affected domain entities; **Analyses** ↔ synthesized entities, decisions, sources; **Domain types** ↔ source records, decisions, analyses, owner pages.
- Append `(source: [[source-filename]])` for specific facts; prefix opinions/inferences with `Inference:` or `Hypothesis:`.

## Surface Ownership & Bounded Lookup

| Surface | Authority & Boundary |
|---|---|
| `_meta/` | Factory references ([`schema.md`](schema.md), [`design-notes.md`](design-notes.md), `references.md`) and static JSON registries (`entity-catalog.json`, `schema-vocabularies.json`, `raw-buckets.json`). |
| `_templates/` | Copy-ready authoring stamps (`entity.md`, `source.md`). |
| `wiki/_state/` | Tracked per-corpus ledgers: `raw-artifacts.json` (provenance) and `lint-adjudications.json` (settled Tier-2 suppressions). |
| `wiki/_archive/` | Rotated `wiki/log.md` slices (`_tools/wiki_ops.py rotate-log`) and archived historical records; never a live workflow route. |
| `tmp/` | Gitignored scratch (`backup-receipt.json`, `evidence-check/<run-id>/`, `wiki-export.zip`, linter caches). |

Use `_tools/wiki-run python3 _tools/wiki_lookup.py` instead of loading full `wiki/index.md` or `wiki/glossary.md`:
- `index --query "<keywords>" [--folder <entity-folder>]` — ranked catalog rows (word-prefix/whole-word matching).
- `content --query "<keywords>" [--folder <entity-folder>]` — ranked entity excerpts covering titles, `tags`, `agent_use_cases`, and prose (excludes frontmatter boilerplate, related links, backlinks, and `raw/`).
- `glossary --query "<keywords>"` — headed definitions in `wiki/glossary.md`.

Bounds (`MAX_RESULTS` = 12, `MAX_OUTPUT_CHARS` = 12,000, `MAX_EXCERPT_CHARS` = 500) live in `_tools/wiki_lookup.py`, with `--offset N` pagination. Matches locate pages; read the supporting page before citing claims.

## Approval Gate Contract

Canonical contract for the three gated boundaries (`analysis-capture`, `artifact-promotion`, `synthesis-promotion`; see [`AGENTS.md#approval-gate`](../AGENTS.md#approval-gate)):

1. **Analysis capture:** new `wiki/analyses/` page only when synthesizing 3+ pages (~300+ prose words) with durable domain context value.
2. **Artifact promotion:** only when adding a reusable distinction, ranking/framework, open-question resolution, future-agent behavior rule, or existing-page update.
3. **Synthesis promotion:** only reviewed synthesis drafts or graded confidence/status updates.

Before writing any gated change, present the exact proposed page text or unified diff (including `wiki/index.md` and `wiki/log.md` updates) in chat and wait for the user's explicit `approve`. After approval, write the exact approved files and run:

```bash
_tools/wiki-run python3 _tools/wiki_ops.py sync --lint
```

Git commit history is the durable audit log.

## Naming & Loading Model (L0–L4)

- `.agents/skills/` — thin shortcut skill pointers into `workflows/`.
- `workflows/` — vendor-neutral task contracts (`ingest/`, `research/`, `maintenance/`).
- `wiki/<entity-folder>/` — domain knowledge pages created on demand for types registered in `_meta/entity-catalog.json`.

Loading layers (owned by [`AGENTS.md#routing`](../AGENTS.md#routing)): **L0** `AGENTS.md` + `wiki/domain.md`; **L1** routed `workflows/<workspace>/CONTEXT.md` (or direct task workflow); **L2** specific task file under `workflows/`; **L3** on-demand references (`_meta/*`, `_templates/*`, `wiki/primer.md`, `wiki/overview.md`, `wiki/contradictions.md`, `wiki/sourcing-queue.md`, `wiki/synthesis.md`); **L4** touched `wiki/<entity>/*.md` and `wiki/log.md`.
