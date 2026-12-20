---
name: wiki-export
description: "Back up the wiki to its confirmed private destination by default. Use when the user says /wiki-export, wiki-export, export the wiki, back up the wiki, or wants a complete verified private backup."
---

# Wiki Export

Follow `AGENTS.md` and the Export & Restore section of `workflows/maintain.md`.

Invoking this skill requests a verified upload. Honor explicit local-only, dry-run, check, verify, status and restore requests without uploading.

For the default export, replace the entire placeholder with the exact private target the user approved for this wiki. If unknown, ask for it. Never borrow another wiki's destination.

`_tools/wiki-run python3 _tools/backup.py export --upload-target '<remote>:<private-path>/wiki-export.zip'`

Report success only after this run confirms remote verification.
