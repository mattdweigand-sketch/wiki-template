# Refresh the Sourcing Queue

Use this workflow when the user says "refresh sourcing queue". Re-prioritizes knowledge gaps based on recent ingests.

## Load / Skip

- **Load:** `wiki/sourcing-queue.md` and the last ~10 entries of `wiki/log.md` to see what recent ingests revealed.
- **Skip:** the full wiki, entity pages, and raw sources.

## Steps

1. Read `wiki/sourcing-queue.md`.
2. Re-prioritize based on what the latest ingests revealed.
3. For each priority gap, name the source most likely to fill it (document, conversation, reflection, experiment, or export).
4. Run `_tools/wiki-run python3 _tools/lint.py --tier1`.
5. Append to `wiki/log.md`:

```text
## [YYYY-MM-DD] refresh-sourcing-queue
Changes: ...
Verification: lint.py --tier1
```

6. Run `_tools/wiki-run python3 _tools/lint.py --tier1` once more. This final run proves the logged tree, not the pre-log tree.
