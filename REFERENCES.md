# Wiki References

Stable reference material for the wiki maintainer. Consult when authoring pages, checking cross-reference conventions, or when a routed workflow calls for it. Not a routing file and not loaded on every session.

---

## Cross-Referencing Rules

Use `[[filename-without-extension]]` for all internal links.

In `## Related pages`, use typed relationship labels when the relationship is clear. `scripts/schema-vocabularies.json` is the sole authority for the labels and their meanings. The table below explains the current values but does not govern them.

| Label | Meaning |
|---|---|
| `Supports` | This page strengthens, evidences, or confirms the linked page |
| `Contradicts` | This page conflicts with or materially challenges the linked page |
| `Depends on` | This page requires the linked page to be understood or true |
| `Derived from` | This page was created from, generalized from, or synthesized out of the linked page |
| `Part of` | This page is a component of the linked larger system, project, or framework |
| `Related` | Meaningful connection, but no stronger typed relationship fits |

Format each item as `- Label: [[page]]`. Add or change labels only in `scripts/schema-vocabularies.json`; lint consumes that registry through `scripts/wiki_schema_vocabularies.py`. Existing untyped related links remain valid, but new or touched pages should prefer labels where they add signal.

When creating or updating a page, scan related pages for meaningful authored reciprocal links. Write those links only in `## Related pages`; never hand-edit `## Referenced by`, which `scripts/rebuild_referenced_by.py` regenerates. Specific authored-link prompts by entity type:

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

## Key Reference Files

| File | Purpose |
|---|---|
| `wiki/domain.md` | Context name, scope, and example questions for this configured wiki |
| `wiki/index.md` | Master catalog. For questions, use the selective loading rules in [the research contract](workflows/research/CONTEXT.md). Other workflows name their own index needs. |
| `wiki/SCHEMA.md` | Entity types, frontmatter spec, source-type templates — read when authoring any new page |
| `wiki/glossary.md` | Canonical term definitions — always use the glossary term, never a synonym |
| `wiki/design-notes.md` | Why the wiki is designed this way — read before proposing structural changes |
| `wiki/contradictions.md` | Open disagreements between sources — check before updating contested pages |
| `wiki/sourcing-queue.md` | Knowledge gaps and what sources would fill them |
| `wiki/overview.md` | Big-picture domain synthesis: read when a task needs broad context |
| `wiki/synthesis.md` | Synthesis orientation and run ledger — read only for the synthesis workflow; cite the underlying pages, never this ledger |

## Support Files

| File or folder | Purpose |
|---|---|
| `scripts/raw-buckets.json` | Canonical `raw/` bucket taxonomy; lint validates `raw/` subfolders against it. `raw/` source bytes stay local and untracked; complete off-device backups use `workflows/maintenance/export.md` |
| `scripts/raw-artifacts.json` | Canonical raw provenance registry binding governed raw paths to one source page, size, SHA-256, and capture date |
| `scripts/restore_wiki.py` | Verifies exact backup members, hashes, modes, and paths, restores into an absent staged tree, runs deterministic checks, then installs atomically without overwrite |
| `scripts/backup-receipt.json` | Gitignored, redacted proof of the last verified private remote backup. Missing or stale state is advisory |
| `scripts/lint-adjudications.json` | Settled Tier-2 lint judgments with reasons and dates; lint suppresses applicable entries, with recompile reviews bound to authored-page digests (`read_adjudications` in `scripts/wiki_lint_repository_checks.py`), and the `adjudication_dead` signal flags entries that no longer suppress anything |
| `scripts/current-state-owners.json` | Registry of current-state owner pages; drives the `status_drift` family of Tier-2 signals, Tier-1 validated |
| `scripts/home-records.json` | Optional registry for the record-isolation signal (recognition rules and consumer graph; disabled by default in a fresh clone), Tier-1 validated |
| `scripts/capture-policy.json` | Current analysis thresholds and promotion triggers, loaded by `scripts/capture_ledger.py`; historical ledger rules remain frozen by record schema |
| `scripts/capture-runs.jsonl` | Append-only logical approval ledger for analysis capture, artifact promotion, and reviewed synthesis promotion; installed through stable-lock atomic full-file replacement, never in-place append |
| `scripts/wiki-wrapper-contract.json` | Strict machine authority for generated shortcut wrappers. Render with `scripts/wiki-run python3 scripts/render_wiki_wrappers.py --render`, check parity with `--check` |
| `tmp/evidence-check/<run-id>/` | Disposable live-run evidence artifacts: exact sample manifest, one plant, verifier batches/prompts/verdicts, and validation (`scripts/wiki_evidence.py`). A logged hash is not replayable after cleanup |
| `scripts/fixtures/` | Fixture data for the live tooling evals (rebuild link-graph guards, lint checks) |
| `scripts/rebuild_index.py` | Preserves curated summaries and order in `wiki/index.md` while adding new pages, pruning deleted pages, and applying optional `summary:` frontmatter or `--set-summary` overrides |
| `scripts/wiki_lookup.py` | Read-only catalog (`index`), entity-body (`content`), and term (`glossary`) lookup, owned by the research contract, with folder filters, exact source windows, pagination, and bounded stdout |

Use `scripts/wiki-run python3 scripts/wiki_lookup.py index --query "<keywords>" --folder <entity-folder>` to select catalog rows, `content --query "<keywords>" [--folder <entity-folder>]` to search cataloged entity bodies, and `glossary --query "<keywords>"` to inspect headed definitions in `wiki/glossary.md` without loading the entire file. All three return at most 12 results per call, support `--offset N`, and cap stdout at 12,000 characters. Content returns one matching line per page in catalog order, with title, section, original one-based line, and an exact source window of up to 500 characters (`MAX_RESULTS`, `MAX_OUTPUT_CHARS`, and `MAX_EXCERPT_CHARS` in `scripts/wiki_lookup.py`).

Ellipses mark omitted edges. Truncation and omitted-query-term markers sit outside the source window. Narrow oversized output or open the indicated lines. Root pages, frontmatter, `Related pages`, `Referenced by`, code blocks, comments, and raw archives are excluded from body lookup. Named root pages remain direct navigation targets. Keep targeted `rg` for filenames and `agent_use_cases` navigation under the research contract. Matches are navigation aids, not evidence verification. Read the supporting page before answering.

## Durable File Boundary

`scripts/_durable_files.py` owns `O_NOFOLLOW` single-link regular-file checks, stable `flock` advisory locks, synced temp-file atomic replacements (`atomic_replace_bytes`), and multi-file atomic batches (`atomic_write_batch`) with preimage verification and rollback on failure. Capture application (`scripts/capture_gate.py`), log rotation (`scripts/rotate_log.py`), index rebuilds (`scripts/rebuild_index.py`), and backlink rebuilds (`scripts/rebuild_referenced_by.py`) share these primitives.

Compiled-page recompile review is handled through `/wiki-lint` and `workflows/maintenance/lint.md`. It is a Tier-2 review prompt, not a separate `/wiki-recompile` command and not an automatic page rewrite.

## Capture Boundary

The wiki separates deterministic capture approval from prose judgment. The gate's boundaries are stated canonically in the `AGENTS.md` Approval gate section; this file does not restate them.

- Workflow prose decides quality: what belongs in the page, which evidence matters, how links should be written, and how contradictions should be handled.
- Do not replace route-specific workflows with scripts unless the behavior is objectively checkable.

---

## Naming Disambiguation

`wiki/skills/` — entity pages about demonstrated capabilities in the configured domain (knowledge content, owned by the wiki).

`.agents/skills/` — generated shortcut wrappers pointing agents at canonical `workflows/`.

`workflows/` — vendor-neutral process files that tell any agent how to run wiki workflows, grouped into the `ingest/`, `research/`, and `maintenance/` workspaces.

These are different things. Do not confuse them.

---

## Instruction Loading Model (L0–L4)

The instruction and knowledge surfaces use five loading layers, defined by *when* they load relative to a task. This is a context-loading model, not an exhaustive directory inventory: scripts, governed data, raw inputs, `tmp/`, deliverables, and archived logs are loaded or written only when the selected workflow names them.

| Layer | When loaded | Files |
|---|---|---|
| **L0** | Always — orientation and routing | `AGENTS.md`, `wiki/domain.md`, and `CONTEXT.md` |
| **L1** | Route entry — selected by `CONTEXT.md` | `workflows/<workspace>/CONTEXT.md`, or `wiki/index.md` only for browsing |
| **L2** | Task workflow — selected by the route entry | `workflows/maintenance/*.md` and any task-specific workflow file named by the L1 route |
| **L3** | Per task — stable reference, loaded on demand | `REFERENCES.md`, `wiki/index.md`, `wiki/SCHEMA.md`, `wiki/glossary.md`, `wiki/primer.md`, `wiki/design-notes.md`, `wiki/contradictions.md`, `wiki/sourcing-queue.md`, `wiki/overview.md`, `wiki/synthesis.md` |
| **L4** | During work — content read or written | `wiki/log.md` (new entries), `wiki/<entity>/*.md` |

Loading principle: the Canonical operation section in `AGENTS.md` owns the load sequence; the selected workflow's Load / Skip list controls every operational file outside this instruction-and-knowledge model. `wiki/index.md`'s on-demand policy lives in its Key Reference Files row above.
