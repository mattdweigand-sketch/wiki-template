# Refresh the Sourcing Queue

Use this workflow when the user says "refresh sourcing queue". Re-prioritizes knowledge gaps based on recent ingests.

## Load / Skip

- **Load:** `wiki/sourcing-queue.md` and the last ~10 entries of `wiki/log.md` to see what recent ingests revealed.
- **Skip:** the full wiki, entity pages, and raw sources.

## Steps

1. Read `wiki/sourcing-queue.md`.
2. Re-prioritize based on what the latest ingests revealed.
3. Whenever you state an entity-folder count in `wiki/sourcing-queue.md`, add or update the matching marker: `<!-- lint:entity-count folder=X count=N -->`.
4. For each priority gap, name the source most likely to fill it (document, conversation, reflection, experiment, or export).
5. Run `scripts/wiki-run python3 scripts/lint.py --tier1` — it validates the count markers this workflow writes.
6. Append to `wiki/log.md`:

```text
## [YYYY-MM-DD] refresh-sourcing-queue
Changes: ...
Verification: lint.py --tier1
```

7. Run `scripts/wiki-run python3 scripts/lint.py --tier1` once more. This final run proves the logged tree, not the pre-log tree.
