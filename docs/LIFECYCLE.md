# Approvals, content differences, drafts and maintenance

## Approval workflow

Editors submit the current saved version to another active member who already
has read access. Self-approval is forbidden, including for administrators.
Only the assigned reviewer can approve/reject; rejection requires a reason.
The submitter, document owner or superuser may cancel a pending submission.
Permissions are checked again when a decision is submitted.

An active Office session must finish before submission. Pending review freezes
version writes, uploads, restores and Office editing. A unique database
constraint allows only one pending review per document. Decisions and submission
use a document row lock. Approval stays attached to the immutable version;
editing afterwards produces a new, unapproved version. This is a single-reviewer
internal workflow, not a public publishing gate or a multistage signature system.
Authorized readers can still read the document while it is under review.

## Content comparison

The version comparison page requires current read access to that document.
It compares Word paragraphs/table text/page-break counts, spreadsheet sheet
names and cell addresses/values/formulas, presentation slide text/tables, and
extracted PDF or plain text. Uploaded HTML is escaped in the diff.

This is content comparison, not a pixel/layout comparison. Images, formatting,
charts, macros and workbook external-link semantics are not compared. Limits:
10,000 lines per version, 2,000 characters per line; Excel 2,000 rows and 50
columns per sheet. Differences outside these limits may not appear.

## Private temporary drafts

`/drafts/` creates owner-only temporary text or uploaded-file drafts. Drafts do
not appear in the shared library, document search or AI retrieval. Text changes
autosave after one second, with a revision check to prevent stale overwrites.
Publishing waits for the current autosave, creates a formal document v1, then
removes the temporary draft. Uploaded Office/PDF drafts are published before
online editing. Text autosave is limited to 200 KB; uploaded files to 25 MB.

Cleanup uses successful `updated_at`, not opening/viewing/polling. Default:
**strictly older than seven days**, checked hourly. Exactly seven days is not
expired. Administrators can increase retention, with a minimum of seven days,
or disable automatic cleanup. Formal documents and all referenced historical
files are excluded regardless of age or archive status.

Expired metadata and a durable deletion queue are updated together. Failed
file deletions remain queued for retry. Old replaced draft files are also
queued. Unreferenced files in the dedicated `drafts/` directory are reclaimed
only after the retention period; referenced files are checked again before
deletion. No arbitrary directory or file path is accepted from web requests.

## Scheduler

The Compose `scheduler` service waits for the web health check, then polls every
30 seconds. Defaults: backup every 24 hours, retain seven backups, clean drafts
hourly. `/maintenance/` is superuser-only and provides policy controls, immediate
jobs, execution history, heartbeat, backup download and full-workspace restore.

A process lock prevents multiple workers from running jobs concurrently; a
separate short queue lock prevents duplicate queued work. Overdue schedules
create one catch-up run rather than replaying every missed interval. A crashed
running job is marked failed on restart; the maintenance gate is cleared.
Errors are visible and manual jobs can be queued again. Cleanup is idempotent.
Maintenance settings and job history are operational data, excluded from restore.

## Backup contents and restoration

Backups are private ZIP files in the separate `backups` Docker volume. Each
contains a JSON database snapshot, referenced file bytes and SHA-256 manifest.
Snapshots include groups, users (including password hashes), permissions,
documents, every version, grants, reviews, drafts and audit records. They exclude
login sessions, environment secrets, Office cache, Ollama models and deploy code.
Checksums detect corruption; they are not a signature against a malicious party
who can rewrite the entire archive. There is no archive encryption in this MVP.

Web requests share a filesystem lock; maintenance takes it exclusively and
shows a temporary HTTP 503 gate. This keeps application writes out of snapshots
and restores. Linux supports concurrent shared readers; Windows local development
serializes requests. Do not run ad-hoc database/file mutations during maintenance.
Backups contain the latest platform-persisted files, not unsent browser edits.

Restore is queued only by a superuser with an explicit form confirmation. It:

1. Validates the archive name, safe paths, migration/schema match, member set,
   sizes, model allowlist, referenced files and every checksum.
2. Refuses to run while any Office session is marked active.
3. Creates a complete pre-restore rescue backup.
4. Writes files into a new private storage generation, without overwriting live files.
5. Replaces business metadata in a database transaction, checks foreign keys,
   resets ID sequences, invalidates login sessions and rotates Office keys.
6. Queues old unreferenced files for reclamation. Failed database restoration
   rolls back and removes staged files; the rescue archive remains available.

Restore uses the same migration set as the running version. Restore an older
schema with the corresponding application version first, then upgrade normally.
New backups are fully verified before excess old ZIPs are pruned; pending restore
targets are protected from retention. A local Docker volume does not protect
against loss of the host disk: download/copy backups to independent storage.
Keep `.env` separately so the application can be redeployed after host loss.

## Operation and recovery drill

```sh
docker compose ps
docker compose logs --tail=50 scheduler
docker compose exec web python manage.py run_scheduler --once
```

For upgrades, stop `scheduler`, rebuild/start `web` (which applies migrations),
then restart the worker. Do not use `docker compose down -v` to stop the app.

To test an existing real archive without replacing the current workspace:

```sh
docker compose exec db createdb -U folio folio_recovery_drill_manual
# PowerShell: Get-Content -Raw scripts/recovery_drill.py | <following command>
docker compose exec -T -e POSTGRES_DB=folio_recovery_drill_manual web python manage.py shell < scripts/recovery_drill.py
docker compose exec db dropdb -U folio folio_recovery_drill_manual
```

The drill refuses a live/nonempty database, uses temporary isolated file storage,
restores a copy of the latest backup through the actual worker, checks every file
hash and model count, parses Office files, and checks restored sign-in/dashboard
access. It does not modify the source archive or production documents.
