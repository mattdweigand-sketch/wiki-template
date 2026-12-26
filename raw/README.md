# raw/

Source artifacts live here, organized by source type. Drop a file into the right subfolder with a kebab-case filename, then run the `wiki-ingest` workflow to triage, summarize, and link it into `wiki/`.

`raw/` is immutable. Never edit a file already here. New sources append; existing files stay as the canonical artifact that wiki citations point back to.

Source artifacts stay on the local machine and must never be committed. Git tracks this guide, the raw bucket taxonomy, `.gitkeep` placeholders, and `wiki/sources/` summaries, never private source bytes. `_tools/hooks/pre-commit` and `_tools/lint.py` enforce this. Use `wiki-export` (`_tools/backup.py sync`) for private off-device backups via `rclone`.

## Subfolders

[`_meta/raw-buckets.json`](../_meta/raw-buckets.json) is the sole tracked taxonomy. `_tools/lint.py --tier1` verifies that every `raw/` subfolder is registered there. Read the registry to choose a destination, and update the registry alongside tracked bucket placeholders if a different source taxonomy fits better.
