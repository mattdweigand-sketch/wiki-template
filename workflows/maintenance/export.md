# Wiki Export

Use when the user asks to export, back up, or restore the wiki.

## Load / Skip

- **Load:** nothing beyond this file (and [`connect.md`](connect.md) only when configuring an initial private `rclone` remote).
- **Skip:** wiki pages, raw files, and all other task files.

## Backup & Optional Private Upload

The backup ZIP is the only complete copy of gitignored `raw/` and `deliverables/` (plus `.git/`, local settings, and `BACKUP-MANIFEST.json` binding all file/directory modes, SHA-256s, and the `wiki/_state/raw-artifacts.json` hash). Only `tmp/wiki-export.zip`, `tmp/.wiki-export.zip.lock`, and `tmp/.wiki-export.zip.<32 hex>.tmp` are excluded. Symlinks and special files are refused.

- **Dry run (writes nothing):** `_tools/wiki-run python3 _tools/export_wiki.py --dry-run`
- **Local build + verify (default when `--upload-target` is omitted; never updates remote freshness):**
  ```bash
  _tools/wiki-run python3 _tools/export_wiki.py
  _tools/wiki-run python3 _tools/restore_wiki.py verify tmp/wiki-export.zip
  ```
- **Private off-device upload (only with an explicitly user-approved private destination; see [`connect.md`](connect.md)):**
  ```bash
  _tools/wiki-run python3 _tools/export_wiki.py \
    --upload-target <remote>:<private-path>/wiki-export.zip
  ```
  Builds/verifies `tmp/wiki-export.zip` (mode `0600`), uploads via `rclone copyto`, verifies remote size (`rclone lsl`) and MD5 (`rclone md5sum`), and updates local gitignored `tmp/backup-receipt.json` (opaque destination hash only; no credentials or paths). Pass `--init-rclone-drive <remote>` when creating a new Google Drive remote in the same run.
- **Check receipt freshness (advisory):** `_tools/wiki-run python3 _tools/wiki_backup_receipt.py`

## Restore & New Machine

Restore only into an absent destination whose parent exists (verifies full archive, modes, Tier-1 in restored-tree mode, registries, wrapper parity, reachability, and raw provenance before atomic install):

```bash
_tools/wiki-run python3 _tools/restore_wiki.py restore tmp/wiki-export.zip /absent/destination
```

**New machine bootstrap:**
1. Install Python 3.13, `ripgrep`, `rclone`, and `git`, then configure your private `rclone` remote (`rclone config`).
2. Clone bootstrap tooling and fetch archive:
   ```bash
   git clone <your-wiki-repo-url> ~/wiki-bootstrap
   mkdir -p ~/wiki-bootstrap/tmp
   rclone copyto <remote>:<private-path>/wiki-export.zip ~/wiki-bootstrap/tmp/wiki-export.zip
   ```
3. From `~/wiki-bootstrap`, verify and restore:
   ```bash
   _tools/wiki-run python3 _tools/restore_wiki.py verify tmp/wiki-export.zip
   _tools/wiki-run python3 _tools/restore_wiki.py restore tmp/wiki-export.zip ~/Repo/<your-wiki>
   ```
4. In `~/Repo/<your-wiki>`: ensure `git config core.hooksPath _tools/hooks`, run `git fetch origin && git merge --ff-only origin/main`, run `_tools/wiki-run python3 _tools/wiki_provenance.py live` and `_tools/wiki-run python3 _tools/wiki_eval.py`, then remove `~/wiki-bootstrap`.

## Privacy & Logging

The archive may contain private raw sources, local settings, deliverables, credentials, and Git history. Upload only to an explicitly user-approved private destination; never persist backup targets or credentials in tracked files. Do not add a `wiki/log.md` entry; leave `tmp/wiki-export.zip` in place unless asked to remove it.
