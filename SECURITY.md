# Security

This is a localhost MVP, not a certified enterprise DMS or DRM system.
Please report security issues privately through the repository's Security Advisories if enabled; do not post secrets or real documents in public issues.

Private files, passwords and keys must never be committed. `.env`, `.credentials.local`, `data/` and local caches are excluded from Git and Docker build contexts.
Do not expose the Compose stack to untrusted networks without hardening authentication, TLS, file scanning, resource limits and backups.

The application enforces object-level authorization for document views, downloads, writes and AI retrieval. ONLYOFFICE file access additionally requires a document-server JWT and a scoped, expiring URL. Save callbacks validate JWTs, session keys and download origins, and reject redirects.

Browser-side print or copy restrictions and DOM watermarks cannot prevent exfiltration of readable content.
