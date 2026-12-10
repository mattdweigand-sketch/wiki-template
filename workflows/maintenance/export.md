# Wiki Export

Use this workflow when the user asks to export or back up the wiki.

## Load / Skip

- **Load:** nothing beyond this file (and [`connect.md`](connect.md) only when configuring an initial private rclone remote).
- **Skip:** wiki pages, raw files, and all other task files.

## Backup Contract

The backup is the only complete copy of gitignored `raw/` and `deliverables/` content. It includes every regular source file in the repo, including `.git/`, local settings, scratch files, and any existing backup receipt. Source hardlinks are included at each path. Empty directories and directory modes are preserved.

Only three root-relative runtime names are skipped. They are `tmp/wiki-export.zip`, `tmp/.wiki-export.zip.lock`, and `tmp/.wiki-export.zip.<32 lowercase hexadecimal characters>.tmp`. Other ZIPs, similar names, and matching names elsewhere remain included. Runtime entries must be single-link regular files. Old candidates are reported, retained, and excluded. The exporter removes only its own unchanged candidate. The stable lock remains after use.

The exporter refuses symlinks and special entries, and rejects receipt paths that alias reserved runtime names before runtime writes. Dry runs write nothing.

Source reads stream into a private candidate ZIP under `tmp/.wiki-export.zip.lock`. The same bytes supply each member's byte count and SHA-256. `BACKUP-MANIFEST.json` binds the sorted file set, file modes, every directory mode, UTC creation time, and the `scripts/raw-artifacts.json` hash. The candidate is finalized, synchronized, verified against source identities, and atomically installed with mode `0600`.

## Build and Optional Private Upload

Run a dry check without writing:

```bash
scripts/wiki-run python3 scripts/export_wiki.py --dry-run
```

Build and verify locally without uploading (the default when `--upload-target` is omitted):

```bash
scripts/wiki-run python3 scripts/export_wiki.py
scripts/wiki-run python3 scripts/restore_wiki.py verify tmp/wiki-export.zip
```

For an explicitly approved private off-device upload via `rclone`, pass `--upload-target <remote:path>` after confirming the destination is private (see [`connect.md`](connect.md)):

```bash
scripts/wiki-run python3 scripts/export_wiki.py \
  --upload-target <remote>:<private-path>/wiki-export.zip
```

The remote steps are:

```text
rclone copyto tmp/wiki-export.zip <remote>:<private-path>/wiki-export.zip
rclone lsl <remote>:<private-path>/wiki-export.zip
rclone md5sum <remote>:<private-path>/wiki-export.zip
```

The export lock covers inventory, replacement, upload verification, and receipt publication for cooperating exporters. Before copying, local bytes must match the installed archive's byte count and SHA-256. Remote size and MD5 must match those bytes before the receipt writer records the redacted proof.

Before replacement, a build failure leaves the prior archive unchanged. Upload or remote-proof failure keeps the local archive and old receipt. A receipt failure is reported separately from successful remote verification. A local-only build never advances remote-backup freshness.

## Restore

Restore only into an absent destination whose parent already exists:

```bash
scripts/wiki-run python3 scripts/restore_wiki.py restore tmp/wiki-export.zip /absent/destination
```

The restore verifies the full archive before extraction, stages into a temporary directory, preserves file and directory modes, runs Tier 1 in restored-tree mode, validates the entity catalog, approval ledger, wrapper parity, schema vocabulary, document reachability, and raw provenance, then installs the complete tree with an atomic no-overwrite rename. Any failure leaves no partial destination.

## New Machine

Use this order to rebuild a configured wiki on a clean machine from a private remote backup:

1. Install Python 3.13, `ripgrep`, `rclone`, and `git` (for example on macOS: `brew install python@3.13 ripgrep rclone git`).
2. Configure your private `rclone` remote on your own account (`rclone config`).
3. Clone the wiki repository into a temporary bootstrap folder (the Git clone has no `raw/` bytes, so it is only the bootstrap tooling) and download your backup archive:

   ```bash
   git clone <your-wiki-repo-url> ~/wiki-bootstrap
   mkdir -p ~/wiki-bootstrap/tmp
   rclone copyto <remote>:<private-path>/wiki-export.zip ~/wiki-bootstrap/tmp/wiki-export.zip
   ```

4. From `~/wiki-bootstrap`, verify the archive, then restore it into an absent destination. The archive includes `.git/`, so the restored tree is the full repository:

   ```bash
   scripts/wiki-run python3 scripts/restore_wiki.py verify tmp/wiki-export.zip
   scripts/wiki-run python3 scripts/restore_wiki.py restore tmp/wiki-export.zip ~/Repo/<your-wiki>
   ```

5. In `~/Repo/<your-wiki>`, confirm the hooks with `git config core.hooksPath`; set `git config core.hooksPath scripts/hooks` if needed. Run `git fetch origin`. If `origin/main` is ahead of the restored `main`, fast-forward with `git merge --ff-only origin/main`. Raw bytes added after the backup exist only on the old machine; `scripts/wiki-run python3 scripts/wiki_provenance.py live` names any that are missing.
6. Run `scripts/wiki-run python3 scripts/wiki_eval.py`. A pass records push proof for the current commit (see [`eval.md`](eval.md)). Then delete `~/wiki-bootstrap`.

## Receipt and Freshness

`scripts/backup-receipt.json` is local and gitignored. It is created only after an approved remote copy has matching size and content identity. It stores only the verification time, archive SHA-256, byte count, and an opaque destination hash. It stores no provider, account, path, URL, or credential.

Missing, stale, invalid, or future receipt state is advisory. `scripts/wiki-run python3 scripts/wiki_backup_receipt.py` reports it but does not block work.

## Privacy

The archive may contain private raw sources, local settings, deliverables, credentials, and Git history. Upload only to an explicitly user-approved private destination; never persist backup targets or credentials in tracked files.

Do not add a `wiki/log.md` entry. Leave `tmp/wiki-export.zip` in place unless the user asks to remove it.
