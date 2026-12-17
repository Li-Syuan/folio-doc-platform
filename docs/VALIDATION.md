# MVP validation — 2026-12-17

Environment: Windows / Docker Desktop, PostgreSQL 17, Django 5.2.20,
ONLYOFFICE Docs 9.2.1.8, Ollama 0.13.5, qwen2.5:1.5b.
Only synthetic demonstration files were used. No business documents or local
credentials are included in the repository.

## Automated checks

- 46 distinct Django tests passed on both SQLite and PostgreSQL.
- Three JavaScript tests cover the 28-minute warning, 30-minute deadline,
  resuming activity, synthetic events and view-only exclusion.
- Django system checks and migration drift checks passed.
- CI runs the Django suite against both databases plus the JavaScript tests.
  CI does not launch the full Office server or simulate a browser.

Backend checks include authentication, read/edit/download denial, expiry,
grant ownership, optimistic version conflicts, immutable history, upload/search,
CSRF, signed callback validation, callback SSRF rejection, private Office file
download authentication, presence, save errors, idempotent snapshots, manual
disconnect authorization, save-before-drop, refusal when save fails, live edit
revocation, and restoration. DOCX/XLSX/PPTX callback outputs are parsed as actual
Office files; the spreadsheet formula is preserved.

## Real Office browser checks

Two accounts (owner and a nonstaff editor) opened each of three synthetic files
at the same time. Both names appeared in the collaboration list. Each account
made a change and the other editor displayed the result:

| File | UI changes from two accounts | Persisted and reopened result |
| --- | --- | --- |
| Word DOCX | Each inserted a blank page | Three pages; two page breaks in saved DOCX |
| Excel XLSX | Each added a worksheet | Three worksheets in saved XLSX |
| PowerPoint PPTX | Each added a slide | Three slides in saved PPTX |

Force-save produced v2. Closing the session finalized v3. The saved files were
parsed independently with python-docx, openpyxl and python-pptx. A reader account
reopened all three with editing/printing/saving controls disabled. Backend
requests from that reader were denied for download, update, restore and drop.

The owner disconnected the second account from the Word session. That editor
showed an access/disconnection message and disabled editing. The owner and the
other documents remained connected. The second account could reopen and edit.

Restoring each original v1 produced a new v4 whose bytes matched v1 exactly;
earlier versions remained present. Replacement and restoration are blocked
while a co-editing session is active.

## Idle verification

The same Office enforcement and Folio warning code was exercised with a
90-second idle limit and 30-second warning. The browser displayed the countdown,
then disabled editing and showed disconnected status after inactivity. A second
run showed the warning disappear when the user operated the editor. Native
Office enforcement, rather than the platform's status polling, owns disconnects.
The final deployment uses 1,800 seconds / 120 seconds and a 10-second check.
The 30-minute boundary was simulated in JavaScript tests; a full 30-minute
wall-clock soak was not performed.

## Other MVP checks

- Login, six original demonstration files and the responsive dashboard loaded.
- Local AI answered which reviews are needed before publication and displayed
  retrieved source excerpts. This is a smoke test, not an accuracy benchmark.

## Limits of this validation

These are functional MVP checks, not exhaustive tests of every Office command.
Complex formatting fidelity, macros, external workbook links, large files,
enterprise-scale concurrency, offline recovery, real mobile devices and
off-host disaster recovery have not been validated. No claim of enterprise DRM or production
security certification is made. AI answers still require source verification.

Browser QA is local and manual; CI covers the platform and its integration
contracts, not the vendor's complete editor application.


## Lifecycle extension validation — 2026-12-17

- 21 new backend tests cover reviewer separation, pending-version freeze,
  read-only Office configurations during review, reject/cancel/stale decisions,
  revoked reviewer access, diff permission/XSS/formulas, draft privacy/autosave
  conflicts/publishing, exact seven-day cleanup boundary, orphan reclamation,
  retryable file deletion, maintenance permissions/CSRF, cross-process worker
  locking, backup corruption/path checks, rollback, retention and restart catch-up.
- The 46-test suite runs against SQLite and PostgreSQL, plus three existing
  Office idle JavaScript tests.
- Browser: created a private text draft, observed automatic saving, reloaded
  its saved content, published formal v1, submitted to reader, verified editing
  was frozen, switched accounts and approved v1. Owner then created v2 and the
  comparison page showed the added line; v1 retained its approval.
- Browser: maintenance page showed the worker heartbeat, automatic backup and
  cleanup successes, and accepted an immediate backup into the job queue.
- Real snapshot recovery: restored the actual ZIP into a separate PostgreSQL
  database with temporary file storage. All 23 referenced version files matched
  SHA-256, and the recovered 10 documents, 5 groups, 3 users, 6 grants, 1 review
  and 63 audit records matched snapshot counts. Word/Excel/PPT files parsed
  successfully and the recovered admin dashboard was accessible. The drill
  database and temporary storage were removed afterwards.
- Real scheduler restart: an overdue cleanup executed once, removed an
  eight-day-old synthetic draft and its physical file plus an old orphan,
  retained a one-day-old draft, and preserved all formal documents.

The recovery drill tests application-level backup/restore, not recovery of a
failed physical disk, encrypted archives or another application schema version.
