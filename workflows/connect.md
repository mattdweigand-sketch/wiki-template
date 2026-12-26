---
name: wiki-connect
description: Optionally connect a clone to its GitHub repository and a private rclone backup destination.
---

# Connect GitHub and Private Backup

Use this workflow only when the user explicitly requests connection help or accepts the optional handoff from `wiki-setup`. GitHub and off-device backup are independent and optional. Run only the section the user accepted.

## Load / Skip

- **Load:** Git state through the commands below. For backup, also load [`maintain.md#export--restore`](maintain.md#export--restore) and `_tools/wiki-run python3 _tools/backup.py sync --help`.
- **Skip:** wiki entity pages, raw source contents, unrelated workflows, and credential files.

## Authority and Privacy

- Read-only inspection does not authorize remote creation, remote changes, authentication, pushes, or uploads.
- Before an external change, show the exact account, repository or backup target, visibility where relevant, and command. Obtain explicit approval for that exact action.
- Never put GitHub tokens, rclone credentials, repository URLs, backup targets, Google Drive folder IDs, or account identifiers in tracked wiki files. Git remotes belong in local `.git/config`. Authentication belongs in the user's GitHub or rclone configuration. Optional local backup defaults belong in env vars (`WIKI_BACKUP_TARGET`, `WIKI_BACKUP_DRIVE_FOLDER_ID`) or gitignored `tmp/backup-config.json`.
- A backup contains local `raw/` and `deliverables/` files. Require confirmation that the exact destination is private before uploading.
- On authentication, command, verification, or partial-success failure, stop. Do not choose another account, repository, destination, protocol, or visibility as a fallback.

## GitHub Repository

1. Inspect without writing:

   ```bash
   git branch --show-current
   git status --short
   git remote -v
   git config core.hooksPath
   ```

   Ensure repository hooks are enabled with `git config core.hooksPath _tools/hooks`.

2. Ask for the exact desired GitHub repository when it cannot be inferred from a user-provided URL. If creation is needed, confirm the authenticated GitHub account, repository name, and visibility. Default to private only as a proposal. Do not create it without approval.
3. Classify the current state:
   - If `origin` already names the desired repository, make no remote change.
   - If no `origin` exists, propose `git remote add origin <URL>`.
   - If `origin` names the template or another repository and `upstream` is unused, preserve it by proposing `git remote rename origin upstream`, then `git remote add origin <URL>`.
   - If `upstream` already exists, stop and ask which unused name should preserve the old `origin`. Do not overwrite, delete, or repoint either remote silently.
4. Before pushing a committed revision, verify a clean tree passes the pre-push checks (`_tools/wiki-run python3 -B _tools/test_wiki.py && _tools/wiki-run python3 -B _tools/lint.py --tier1 && _tools/wiki-run python3 -B _tools/wiki_ops.py sync --check`; `_tools/hooks/pre-push` runs these automatically on push). Show the exact remote mutation and push commands. After approval, run only those commands. Creating a repository with `gh repo create` requires separate approval of the exact account, name, and visibility.
5. After a push, verify the branch and all three commit identities:

   ```bash
   git rev-parse HEAD
   git rev-parse '@{upstream}'
   git ls-remote --heads origin <branch>
   ```

   Report success only when the local, tracking, and remote branch SHAs match. A failed or unavailable remote check is a limit, not success.

## Private Off-Device Backup

1. Ask for the exact private rclone target (`<remote>:<private-folder>`) dedicated to this wiki, and (for Google Drive) whether to pin its root folder ID (`--drive-folder-id` / `WIKI_BACKUP_DRIVE_FOLDER_ID`). Never persist targets or folder IDs in tracked files.
2. Confirm that `rclone` is installed. For a new Google Drive remote, configure it locally (credentials stay in local rclone config, never in this repository):

   ```bash
   rclone config create <remote> drive config_is_local=true
   ```

   Other providers use an existing rclone remote configured outside the wiki.
3. Optionally save the approved target (and optional `drive_folder_id`) in gitignored `tmp/backup-config.json` (or export `WIKI_BACKUP_TARGET` and `WIKI_BACKUP_DRIVE_FOLDER_ID` in the shell) so future runs can omit `--target`.
4. Before running a live sync, show the exact target and confirm it is private. Preview with `--dry-run` first, then run:

   ```bash
   _tools/wiki-run python3 _tools/backup.py sync --target '<remote>:<private-folder>' --dry-run
   _tools/wiki-run python3 _tools/backup.py sync --target '<remote>:<private-folder>'
   ```

   Pass `--allow-empty` only when `raw/` or `deliverables/` is intentionally empty on an initial backup.
5. Confirm the command prints `Private backup synced`, then run `_tools/wiki-run python3 _tools/backup.py status`. Report the exact approved target, receipt state, and any failure.

## Report

Report each connection separately. Include inspected state, exact approved mutations or uploads, verification results, files changed, and anything deferred. State when no action was needed. Do not expose credential values.
