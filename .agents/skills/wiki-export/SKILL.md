---
name: wiki-export
description: "Back up the wiki's private raw/ and deliverables/ folders to its confirmed private rclone destination. Use when the user says /wiki-export, wiki-export, export the wiki, back up the wiki, or wants a private backup."
---

# Wiki Export

Follow `AGENTS.md` and the Export & Restore section of `workflows/maintain.md`.

Invoking this skill requests syncing gitignored `raw/` and `deliverables/` to the confirmed private destination. Honor explicit `--dry-run`, `status`, and `restore` requests without uploading.

Use only the exact private rclone destination approved for this wiki (via `--target`, `WIKI_BACKUP_TARGET`, or gitignored `tmp/backup-config.json`). If unknown, ask for it. Never borrow another wiki's destination.

`_tools/wiki-run python3 _tools/backup.py sync --target '<remote>:<private-folder>'`

Report success only after this run prints `Private backup synced`.
