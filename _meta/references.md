# Wiki References

Stable factory reference material for the wiki maintainer. Consult when authoring pages, checking cross-reference conventions, or when a routed workflow calls for it. Not a routing file and not loaded on every session.

---

## Cross-Referencing Rules

Use `[[filename-without-extension]]` for all internal links.

In `## Related pages`, use typed relationship labels when the relationship is clear. `_meta/schema-vocabularies.json` is the sole authority for the labels and their meanings. The table below explains the current values but does not govern them.

| Label | Meaning |
|---|---|
| `Supports` | This page strengthens, evidences, or confirms the linked page |
| `Contradicts` | This page conflicts with or materially challenges the linked page |
| `Depends on` | This page requires the linked page to be understood or true |
| `Derived from` | This page was created from, generalized from, or synthesized out of the linked page |
| `Part of` | This page is a component of the linked larger system, project, or framework |
| `Related` | Meaningful connection, but no stronger typed relationship fits |

Format each item as `- Label: [[page]]`. Add or change labels only in `_meta/schema-vocabularies.json`; lint consumes that registry through `_tools/wiki_registries.py`. Existing untyped related links remain valid, but new or touched pages should prefer labels where they add signal.

When creating or updating a page, scan related pages for meaningful authored reciprocal links. Write those links only in `## Related pages`; never hand-edit `## Referenced by`, which `_tools/rebuild_referenced_by.py` regenerates. Specific authored-link prompts by entity type:

| Entity | Links to |
|---|---|
| Sources | Entity pages created or updated from the ingest |
| Concepts | Related concepts, decisions that apply them, and supporting sources |
| Decisions | Concepts, analyses, and domain entity pages they affect |
| Analyses | Underlying entity pages, decisions, and sources synthesized |
| Domain entity types | Source records, decisions, analyses, and owner pages that establish or consume current facts |

When stating a specific fact, append `(source: [[source-filename]])`. When stating an opinion or inference, prefix with `Inference:` or `Hypothesis:`.

---

## Bounded Lookup & Support Contracts

Full folder ownership lives in [`README.md`](../README.md#repo-structure) and core product files are listed in [`wiki/index.md`](../wiki/index.md). Key factory vs. corpus state contracts:

| Surface | Authority & Boundary |
|---|---|
| `_meta/` | Factory references ([`schema.md`](schema.md), [`design-notes.md`](design-notes.md), `references.md`) and static JSON schemas (`entity-catalog.json`, `schema-vocabularies.json`, `raw-buckets.json`, `wiki-wrapper-contract.json`). |
| `wiki/_state/` | Tracked per-corpus ledgers: `raw-artifacts.json` (provenance) and `lint-adjudications.json` (settled Tier-2 suppressions). |
| `wiki/_archive/` | Rotated historical slices of `wiki/log.md` (`_tools/rotate_log.py`) and archived historical records; never a live workflow route. |
| `tmp/` | Gitignored scratch (`tmp/backup-receipt.json`, `tmp/evidence-check/<run-id>/`, `tmp/wiki-export.zip`, `tmp/.ruff_cache/`, `tmp/.mypy_cache/`). |

Use `_tools/wiki-run python3 _tools/wiki_lookup.py index --query "<keywords>" --folder <entity-folder>` to select catalog rows under [the research contract](../workflows/research/CONTEXT.md), `content --query "<keywords>" [--folder <entity-folder>]` to search cataloged entity bodies, and `glossary --query "<keywords>"` to inspect headed definitions in `wiki/glossary.md` without loading the entire file. All three return at most 12 results per call, support `--offset N`, and cap stdout at 12,000 characters. Content ranks entity pages ahead of `sources/`, prioritizes title matches, falls back to partial matches when multi-word AND returns nothing, and returns one matching line per page with title, section, original one-based line, and an exact source window of up to 500 characters (`MAX_RESULTS`, `MAX_OUTPUT_CHARS`, and `MAX_EXCERPT_CHARS` in `_tools/wiki_lookup.py`).

Ellipses mark omitted edges. Truncation and omitted-query-term markers sit outside the source window. Narrow oversized output or open the indicated lines. Root pages, frontmatter, `Related pages`, `Referenced by`, code blocks, comments, and raw/log archives are excluded from body lookup. Named root pages remain direct navigation targets. Matches are navigation aids, not evidence verification: read the supporting page before answering.

## Approval Gate Contract

Canonical contract for the three gated boundaries (`analysis-capture`, `artifact-promotion`, `synthesis-promotion`):

1. Prepare the exact proposed page content or unified diff (including `wiki/index.md` and `wiki/log.md` updates).
2. Show the exact proposal in chat — listing every target file and why it qualifies — and wait for the user's explicit `approve`.
3. After approval, write the exact approved files, then run post-apply verification:

```bash
_tools/wiki-run python3 _tools/rebuild_index.py
_tools/wiki-run python3 _tools/rebuild_referenced_by.py
_tools/wiki-run python3 _tools/lint.py --tier1
```

New `wiki/analyses/` pages may only be created via `analysis-capture` (synthesizing 3+ pages with durable context value). Existing analyses may be updated via `artifact-promotion` or `synthesis-promotion`. Git commit history is the durable audit log.

---

## Atomic File & Capture Boundaries

`_tools/_fs.py` owns canonical repo-path containment (`validate_repo_path`, `resolve_repo_path`) and same-directory temp-file atomic writes (`atomic_write_bytes`). Log rotation (`_tools/rotate_log.py`), index rebuilds (`_tools/rebuild_index.py`), backlink rebuilds (`_tools/rebuild_referenced_by.py`), evidence runs (`_tools/wiki_evidence.py`), and backup receipts (`_tools/backup.py`) share these primitives.

Compiled-page recompile review is handled through `/wiki-lint` and [`workflows/maintenance/lint.md`](../workflows/maintenance/lint.md) as a Tier-2 review prompt, not an automatic page rewrite.

The wiki separates deterministic capture approval from prose judgment (canonical boundary: [`AGENTS.md`](../AGENTS.md#approval-gate)):

- Workflow prose decides quality: what belongs in the page, which evidence matters, how links should be written, and how contradictions should be handled.
- Do not replace route-specific workflows with scripts unless the behavior is objectively checkable.

---

## Naming Disambiguation

`.agents/skills/` — generated shortcut wrappers pointing agents at canonical `workflows/`.

`workflows/` — vendor-neutral process files that tell any agent how to run wiki workflows, grouped into the `ingest/`, `research/`, and `maintenance/` workspaces.

`wiki/<entity-folder>/` — domain knowledge pages created on demand for types registered in `_meta/entity-catalog.json`.

---

## Instruction Loading Model (L0–L4)

The instruction and knowledge surfaces use five loading layers, defined by *when* they load relative to a task. Scripts, governed data, raw inputs, `tmp/`, deliverables, and archived logs are loaded or written only when the selected workflow names them.

| Layer | When loaded | Files |
|---|---|---|
| **L0** | Always — orientation and routing | `AGENTS.md` and `wiki/domain.md` |
| **L1** | Route entry — selected by `AGENTS.md` | `workflows/<workspace>/CONTEXT.md` (or direct task workflow from `AGENTS.md`) |
| **L2** | Task workflow — selected by the route entry | `workflows/maintenance/*.md`, `workflows/research/*.md`, `workflows/ingest/CONTEXT.md` |
| **L3** | Per task — stable reference, loaded on demand | `_meta/references.md`, `workflows/ingest/transcript-evidence.md`, `_meta/schema.md`, `_meta/design-notes.md`, `wiki/index.md`, `wiki/glossary.md`, `wiki/primer.md`, `wiki/contradictions.md`, `wiki/sourcing-queue.md`, `wiki/overview.md`, `wiki/synthesis.md` |
| **L4** | During work — content read or written | `wiki/log.md` (new entries), `wiki/<entity>/*.md` |

Loading principle: the Canonical operation section in [`AGENTS.md`](../AGENTS.md#canonical-operation) owns the load sequence; the selected workflow's Load / Skip list controls every operational file outside this instruction-and-knowledge model.
