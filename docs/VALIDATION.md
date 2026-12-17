# MVP validation — 2026-12-17

Environment: Windows / Docker Desktop, Linux containers, PostgreSQL 17,
Django 5.2.20, ONLYOFFICE Docs 9.2.1, Ollama 0.13.5, qwen2.5:1.5b.

## Completed

- `manage.py check`: no issues.
- 15 automated tests passed in the Compose web container against PostgreSQL.
- Browser login and six synthetic documents loaded successfully.
- Word document opened in ONLYOFFICE with an editable toolbar.
- Inserted a blank page via the Word UI, saved it, and observed a new version in Folio while v1 remained available.
- Asked the local AI which reviews are required before publishing a document; it answered technical and quality review and displayed retrieved source excerpts.
- Dashboard screenshot inspected at a narrow desktop width; the statistics adapted to two columns.

The automated tests cover login enforcement, object access, download and edit denial,
expiry, grant ownership, conflicting saves, immutable previous versions, upload and search,
CSRF, unsigned callbacks, callback SSRF rejection, signed saves, public-to-internal Office URL mapping,
and document-server authentication on private file reads.

## Not established by these checks

- Simultaneous multi-user Office editing, Excel/PowerPoint end-to-end save, large-file load and long-running sessions.
- Mobile device usability or performance at enterprise scale.
- Resistance to copying or screenshots, enterprise DRM, production security certification or backup recovery.
- General AI accuracy. The model is small and its answers require source verification.

Only synthetic demonstration files were used. No private business documents were published.
