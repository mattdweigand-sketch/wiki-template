# Capture — Decision or Experience

Use this workflow when the user says "capture decision [topic]" or "capture experience [topic]", or describes a decision they have made or an experience they lived through and want recorded. Both routes are first-class; capture early and liberally.

## Load / Skip

- **Load:** `wiki/domain.md`, `wiki/SCHEMA.md` (frontmatter), bounded catalog rows via `scripts/wiki-run python3 scripts/wiki_lookup.py index --query "<keywords>"` to check whether an existing page already owns the topic, and the specific entity pages the capture affects or connects to.
- **Skip:** full `wiki/index.md` or `wiki/glossary.md` loads, raw sources, and unrelated entity folders.

## Capture Preflight

Neither capture route requires `scripts/capture_gate.py` approval unless it is being applied as part of artifact promotion or analysis capture (the boundary statement lives in [Approval gate](../../AGENTS.md#approval-gate)). This workflow owns the quality of the record: which page owns it, what is worth preserving, and how it links.

## Steps

1. Check `scripts/wiki-run python3 scripts/wiki_lookup.py index --query "<keywords>"` and the relevant entity folder (`wiki/decisions/` for decisions; the best-fit folder for experiences) for an existing page that already owns the topic. Update that page when it exists; create a new page only when no current page fits. Use frontmatter from `wiki/SCHEMA.md`.
2. Capture, by route:
   - **Decision:** the decision made; the reasoning; alternatives rejected and why; the date; when to revisit (consider a `review_by` date, which enrolls it in the outcome-review loop); entities affected.
   - **Experience:** what happened; what was learned; what would be done differently; when it occurred; what it connects to.
3. Cross-link from affected or related entity pages back to this page.
4. Synchronize `wiki/index.md` via `scripts/wiki-run python3 scripts/rebuild_index.py --set-summary <folder/page.md> "<summary>"` (or frontmatter `summary:`).
5. Run `scripts/wiki-run python3 scripts/rebuild_referenced_by.py`. It applies changed generated sections with guarded per-page atomic writes. Rerun it after interruption until it reports no changes.
6. Run `scripts/wiki-run python3 scripts/lint.py --tier1`.
7. Append to `wiki/log.md`:

```text
## [YYYY-MM-DD] decision | <summary>     (or: experience | <summary>)
Page created/updated: <path>
Affects/Connects to: ...
Verification: rebuild_referenced_by.py, lint.py --tier1
```

8. Run `scripts/wiki-run python3 scripts/lint.py --tier1` once more. This final run proves the logged tree, not the pre-log tree.
