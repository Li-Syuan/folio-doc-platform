# Configurable approval validation

- In an isolated browser workspace, a designer configured a two-person parallel stage, a manager stage above 500000, a one-minute deadline, a scoped delegation, a numeric mapping from an approved purchase request and a price × quantity formula. Simulation selected only the first stage at 500000 and both at 500002.
- Opening a new record copied 250001. Saving a quantity of 2 recalculated 500002. Two scheduler executions after the deadline produced one reminder per active reviewer and none for the manager. A delegate, the second reviewer and the manager completed the synthetic record in order. The manager deadline began only after both first-stage approvals.
- `workflows/test_routing.py` covers concurrent signing, expiry, revocation, task identity, calculation rollback, condition selection, access checks, repeated reminders and a restore with a partially signed stage and active delegation. SQLite skips the row-lock race tests.

# Dynamic form studio validation

- The isolated browser exercise used synthetic data. A designer enabled the line-stop condition, checked required fields, added and moved a field, attached a visibility rule and published a seven-field V2. An existing six-field V1 record retained its original layout. Reloading preserved both selected checkboxes. The inline reader displayed the second watermarked page at 125% zoom using a two-page image fixture.
- `workflows/test_studio.py` exercises designer access, stale publication, nested rules, hidden-cell writes, active leases, conditional requirements, revalidation at approval, attachment authorization and backup contents. The restore test in `workflows/tests.py` also checks a dynamic schema, restored choices and the active conditional field.
- `scripts/forms.test.cjs` covers multi-choice serialization and the reload required when another participant adds an attachment. The Windows lock regression in `documents/test_lifecycle.py` checks that a blocking request waits until its peer releases the lock.
- No physical second computer, endpoint capture protection or production Notes exports were part of the studio exercise.

# Oracle / Notes forms validation — 2026-12-17

This section supersedes the older PostgreSQL-only baseline below. All samples are synthetic.

- 63 Django tests on Oracle Free 23 and SQLite (SQLite skips the two real concurrency tests). Oracle includes simultaneous lock acquisition and concurrent writes to different cells.
- Six JavaScript tests cover Office idle warnings and form idle/revoked-lock recovery, including preservation of unsaved text across polling and explicit re-entry.
- Live two-account HTTPS flow through Caddy on the container network: same-cell 409, independent-cell saves, manual disconnect/re-entry, self-approval denial, stale-revision rejection, final approval freeze/reopen.
- Real DOCX, XLSX, PPTX and PDF raster conversion; user-specific JPEG watermarks, no-store, anonymous denial and original-download 403. Corrupt DOCX is rejected after format validation (LibreOffice otherwise guessed it as plain text).
- Live synthetic DXL preview/import preserves UNID, unmapped fields and original source; no genuine Notes export has been supplied.
- Actual UI: login, form workspace, acquire/edit/save a cell, new version, and watermarked Word attachment. Corrected CSS overriding the hidden attribute and enlarged fallback-font watermark.
- Full real-data backup restored into a separate Oracle schema: 11 documents, 33 versions, 4 attachments, 1 form, 6 cells, 38 form audit events; 38 stored files matched SHA-256. Login, document/review/form workspaces and the complete form audit hash chain passed. The drill did not roll back the live platform.
- Recovery exposed datetime microsecond truncation in Django's JSON encoder. Snapshots now preserve full precision, tests check the restored chain, and validation rejects a mismatched chain before applying a restore. Intermediate development backups made before this fix are not evidence of successful audit recovery.
- Existing PG data was migrated to Oracle. The original PG database and original documents volume remain available separately; the Oracle deployment uses its own files volume.
- CI now runs SQLite, legacy PostgreSQL, real Oracle Free, and actual isolated LibreOffice/Poppler conversion. It does not emulate 20 years or a corporate network/endpoint product. Check the exact commit in GitHub Actions for remote status.

## Explicitly not accepted yet

- Windows listens on the requested LAN IP, but host connections to 8443 were denied/refused. Adding the narrow firewall rule failed with Windows Access Denied. No successful second physical computer test is claimed. Run the administrator script and complete the client acceptance in `ORACLE-LAN.md`.
- TLS testing used the private container route (`connect_host_override: gateway`) with the exported CA and certificate hostname verification enabled. It proves the app/proxy flow, not Windows LAN reachability.
- Production Oracle version, true DXL layout/formula/ACL/attachment compatibility, company CA/SSO, endpoint DLP/VDI, offsite WORM backups, large-dataset capacity and RPO/RTO remain deployment acceptance tasks.

Local detailed smoke report (ignored): `data/lan/validation.json`. Reproduce with `scripts/lan_smoke.py`; credentials are environment inputs and never part of reports. Recovery uses `scripts/recovery_drill.py`, which refuses the live schema.

---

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
