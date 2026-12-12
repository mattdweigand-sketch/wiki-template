# Maintenance Workspace

Initial domain setup, optional repository and backup connection, wiki hygiene, tooling evals, artifact promotion, first-person capture, corpus synthesis, and export. Load this router, then open only the one task file the work calls for. Do not pull every task file into context. `wiki-setup` and `wiki-capture` are shortcuts for tasks in this workspace, not separate workflows.

Skill wrapper verification runs automatically in `_tools/lint.py` and `_tools/wiki_eval.py`; open [`eval.md`](eval.md) for tooling eval work.

The approval gate covers exactly three boundaries (canonical statement: [Approval gate](../../AGENTS.md#approval-gate)); of the tasks below, only artifact promotion and synthesis promotion cross it.

## Route Table

| Task | Open |
|---|---|
| Configure a fresh clone's domain | [`setup.md`](setup.md) |
| Connect GitHub or a private backup destination | [`connect.md`](connect.md) |
| Audit root documents, workflow routing, or `CONTEXT.md` files for drift | [`audit-docs.md`](audit-docs.md) |
| Lint the wiki | [`lint.md`](lint.md) |
| Rotate `wiki/log.md` when `log_rotation_due` fires | [`rotate-log.md`](rotate-log.md) |
| Run the wiki tooling evals | [`eval.md`](eval.md) |
| Promote an artifact | [`artifact-promotion.md`](artifact-promotion.md) |
| Capture a decision or an experience | [`capture.md`](capture.md) |
| Refresh the sourcing queue | [Refresh the Sourcing Queue](#refresh-the-sourcing-queue) below |
| Synthesize the corpus | [`synthesize.md`](synthesize.md) |
| Grade dated predictions/decisions against outcomes | [`review.md`](review.md) |
| Export a complete private backup of the corpus | [`export.md`](export.md) |

Each task file opens with its own Load / Skip list — follow it instead of pulling the whole wiki into context.

## Refresh the Sourcing Queue

1. Load `wiki/sourcing-queue.md`, recent `wiki/log.md` entries, and `rg -n -A 5 "^##+ Open [Qq]uestions" wiki/` (skip `raw/` and unrelated workflows).
2. Remove gaps already answered by recent ingests, add high-signal recurring gaps surfaced by `Open questions / gaps` sections or unanswered queries, and keep items prioritized by impact to the configured domain (`wiki/domain.md`).
3. Update `wiki/sourcing-queue.md`, append a brief `maintenance` entry to `wiki/log.md`, and run `_tools/wiki-run python3 _tools/lint.py --tier1`.
