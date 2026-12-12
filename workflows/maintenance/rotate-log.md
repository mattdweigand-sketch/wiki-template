# Rotate Log

Use this workflow when `_tools/wiki-run python3 _tools/lint.py` reports `log_rotation_due`. Lint detects the oversized log; `_tools/wiki_ops.py rotate-log` performs the file surgery. Do not put rotation in a git hook, cron job, or autonomous commit path.

## Load / Skip

- **Load:** `wiki/log.md`, `_tools/wiki_ops.py`, and the `log_rotation_due` portion of `_tools/wiki-run python3 _tools/lint.py` output.
- **Skip:** wiki entity pages, raw sources, backlink rebuilds, and evidence checks. Log rotation does not change the authored entity graph.

## Steps

1. Confirm the signal:

   ```bash
   _tools/wiki-run python3 _tools/lint.py
   ```

2. Preview the cut:

   ```bash
   _tools/wiki-run python3 _tools/wiki_ops.py rotate-log --dry-run
   ```

   The default target is intentionally below the lint threshold so the signal clears with headroom. Use `--target-lines N` only when there is a concrete reason to keep more or less recent history live.

3. Rotate:

   ```bash
   _tools/wiki-run python3 _tools/wiki_ops.py rotate-log
   ```

   The script preserves every original log entry exactly once, cuts only at recognized non-fenced entry headers, computes both outputs before mutation, and writes the archive and live log via atomic temp-file replacement (`_tools/_fs.py`). It keeps at least the newest entry live and appends the maintenance entry itself.

4. Verify:

   ```bash
   _tools/wiki-run python3 _tools/wiki_eval.py --suite ops
   _tools/wiki-run python3 _tools/lint.py
   git diff --check
   ```

5. If the user explicitly asked for a commit, commit only the scoped files: `wiki/log.md` and the new `wiki/_archive/wiki-log/*.md`. Otherwise leave the validated rotation uncommitted and report the changed files. A routine rotation touches nothing else.

## Notes

- The archive file has no frontmatter because `wiki/_archive/` is outside the wiki entity corpus.
- Do not run `_tools/wiki_ops.py backlinks` (or `sync`) for this task unless another changed file actually alters authored wiki links. `wiki/log.md` is a meta page, and archived logs are not wiki pages.
- **Atomic writes:** `_tools/wiki_ops.py rotate-log` computes both outputs before mutation and installs the archive before atomically replacing `wiki/log.md` via `_tools/_fs.py`.
