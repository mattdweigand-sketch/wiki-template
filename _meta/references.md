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

Format each item as `- Label: [[page]]`. Add or change labels only in `_meta/schema-vocabularies.json`; lint consumes that registry through `_tools/wiki_schema_vocabularies.py`. Existing untyped related links remain valid, but new or touched pages should prefer labels where they add signal.

When creating or updating a page, scan related pages for meaningful authored reciprocal links. Write those links only in `## Related pages`; never hand-edit `## Referenced by`, which `_tools/rebuild_referenced_by.py` regenerates. Specific authored-link prompts by entity type:

| Entity | Links to |
|---|---|
| Skills | Projects or systems that used them |
| Projects | Skills used, people, teams, or initiatives involved |
| Decisions | Goals, projects, products, or relationships they affect |
| People | Teams, projects, customers, or decisions shared |
| Learnings | Source experience or document that generated them |
| Goals | Decisions, metrics, and projects that advance them |
| Properties / Systems | Source records, decisions, analyses, and owner pages that establish or consume current operating facts |
| Sources | Entity pages created or updated from the ingest |

When stating a specific fact, append `(source: [[source-filename]])`. When stating an opinion or inference, prefix with `Inference:` or `Hypothesis:`.

---

## Bounded Lookup & Support Contracts

Full folder ownership lives in [`README.md`](../README.md#repo-structure) and core product files are listed in [`wiki/index.md`](../wiki/index.md). Key factory vs. corpus state contracts:

| Surface | Authority & Boundary |
|---|---|
| `_meta/` | Factory references ([`schema.md`](schema.md), [`design-notes.md`](design-notes.md), `references.md`) and static JSON schemas/policies (`entity-catalog.json`, `schema-vocabularies.json`, `capture-policy.json`, `raw-buckets.json`, `document-reachability.json`, `wiki-wrapper-contract.json`). |
| `wiki/_state/` | Tracked per-corpus ledgers: `raw-artifacts.json` (provenance), `capture-runs.jsonl` (append-only approval ledger replaced atomically under lock), and `lint-adjudications.json` (settled Tier-2 suppressions). |
| `wiki/_archive/` | Rotated historical slices of `wiki/log.md` (`_tools/rotate_log.py`); never a live workflow route. |
| `tmp/` | Gitignored scratch and runtime locks (`tmp/.capture-runs.lock`, `tmp/.wiki-index.lock`, `tmp/backup-receipt.json`, `tmp/evidence-check/<run-id>/`, `tmp/wiki-export.zip`). |

Use `_tools/wiki-run python3 _tools/wiki_lookup.py index --query "<keywords>" --folder <entity-folder>` to select catalog rows under [the research contract](../workflows/research/CONTEXT.md), `content --query "<keywords>" [--folder <entity-folder>]` to search cataloged entity bodies, and `glossary --query "<keywords>"` to inspect headed definitions in `wiki/glossary.md` without loading the entire file. All three return at most 12 results per call, support `--offset N`, and cap stdout at 12,000 characters. Content returns one matching line per page in catalog order, with title, section, original one-based line, and an exact source window of up to 500 characters (`MAX_RESULTS`, `MAX_OUTPUT_CHARS`, and `MAX_EXCERPT_CHARS` in `_tools/wiki_lookup.py`).

Ellipses mark omitted edges. Truncation and omitted-query-term markers sit outside the source window. Narrow oversized output or open the indicated lines. Root pages, frontmatter, `Related pages`, `Referenced by`, code blocks, comments, and raw/log archives are excluded from body lookup. Named root pages remain direct navigation targets. Matches are navigation aids, not evidence verification: read the supporting page before answering.

## Approval Gate Contract

Canonical contract for the three gated boundaries (`analysis-capture`, `artifact-promotion`, `synthesis-promotion`). Thresholds and trigger names live in `_meta/capture-policy.json`.

Stage every authored postimage (including `wiki/index.md` and `wiki/log.md`, noting post-apply checks as pending) under `tmp/<run>/`. Write a preparation input JSON:

```json
{
  "schema_version": 1,
  "capture_boundary": "artifact-promotion",
  "purpose": "Short reason",
  "qualification": {
    "synthesized_pages": 0,
    "life_context": false,
    "triggers": ["reusable_distinction"],
    "reviewed_synthesis": false
  },
  "primary_destination": "wiki/concepts/example.md",
  "targets": [
    {"destination": "wiki/concepts/example.md", "staged_path": "tmp/run/example.md"}
  ]
}
```

Run prepare, show the full preview, stop for the user's exact approval of the displayed Authorization ID (content, modes, scope, qualification, preimages), then apply and verify:

```bash
_tools/wiki-run python3 _tools/capture_gate.py --prepare tmp/run/proposal-input.json --output tmp/run/proposal.json
_tools/wiki-run python3 _tools/capture_gate.py --proposal tmp/run/proposal.json --json
# After the user approves the displayed Authorization ID:
_tools/wiki-run python3 _tools/capture_gate.py --proposal tmp/run/proposal.json --approve-digest <authorization_digest> --json
_tools/wiki-run python3 _tools/capture_ledger.py
_tools/wiki-run python3 _tools/rebuild_referenced_by.py
_tools/wiki-run python3 _tools/lint.py --tier1
```

New `wiki/analyses/` pages may only be created via `analysis-capture` (one new analysis per proposal, as `primary_destination`). Existing analyses may be updated via `artifact-promotion` or `synthesis-promotion`. Do not hand-edit files after apply.

---

## Durable File & Capture Boundaries

`_tools/_durable_files.py` owns `O_NOFOLLOW` single-link regular-file checks, stable `flock` advisory locks, synced temp-file atomic replacements (`atomic_replace_bytes`), and multi-file atomic batches (`atomic_write_batch`) with preimage verification and rollback on failure. Capture application (`_tools/capture_gate.py`), log rotation (`_tools/rotate_log.py`), index rebuilds (`_tools/rebuild_index.py`), and backlink rebuilds (`_tools/rebuild_referenced_by.py`) share these primitives.

Compiled-page recompile review is handled through `/wiki-lint` and [`workflows/maintenance/lint.md`](../workflows/maintenance/lint.md) as a Tier-2 review prompt, not an automatic page rewrite.

The wiki separates deterministic capture approval from prose judgment (canonical boundary: [`AGENTS.md`](../AGENTS.md#approval-gate)):

- Workflow prose decides quality: what belongs in the page, which evidence matters, how links should be written, and how contradictions should be handled.
- Do not replace route-specific workflows with scripts unless the behavior is objectively checkable.

---

## Naming Disambiguation

`wiki/skills/` — entity pages about demonstrated capabilities in the configured domain (knowledge content, owned by the wiki).

`.agents/skills/` — generated shortcut wrappers pointing agents at canonical `workflows/`.

`workflows/` — vendor-neutral process files that tell any agent how to run wiki workflows, grouped into the `ingest/`, `research/`, and `maintenance/` workspaces.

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
