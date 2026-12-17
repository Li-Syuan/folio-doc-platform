# Office collaboration

Folio uses one ONLYOFFICE document key for the complete active editing session.
Fast co-editing and autosave are enabled for DOCX, XLSX and PPTX. Separate user
accounts keep their own Office identity, even when viewing the same document.

## Controls

- Document details and the editor sidebar show collaborators, the latest
  platform version and the time at which a signed save callback completed.
- `要求儲存至平台` requests a force-save. An accepted command is not reported as
  a completed save. If no callback is confirmed within 60 seconds, the UI asks
  the user to keep the editor open and retry.
- Owners and superusers can disconnect one account's existing connections to
  that document. Other documents and collaborators are unaffected. Reopening
  the document is allowed; this operation does not revoke the grant.
- A force-save is requested before disconnecting. Client-only changes that
  never reached Office cannot be guaranteed recoverable.
- Revoking edit through Folio's grant form disconnects that user's active
  editing connections first. If Office refuses, the grant remains unchanged.
- Restoring history creates a new version. Uploading a replacement or restoring
  while an Office session is active returns 409, preventing overwrite races.

## Idle policy

The container startup script sets Office's native `sessionidle` to `30m`,
`sessionclosecommand` to `2m`, and the abandoned-session check to every 10 seconds.
The native editor tracks activity inside its own cross-origin iframe. A small
Folio script installed in all three editor entrypoints shows a visible countdown
after 28 minutes without keyboard or pointer activity. It does not send keepalive
requests or enforce disconnection; Office remains authoritative. The stock Office
session warning is an internal activity check, not a visible two-minute warning.
The startup script updates both HTML and its gzip copy. Revalidate this integration
when upgrading the pinned Office image. Folio's
5-second status polling does not count as editor activity. Scheduling may add
up to a check interval to warning/disconnection timing.

## HTTP interfaces

All platform mutations require a logged-in user and CSRF token.

| Endpoint under `/documents/<uuid>/` | Method | Authorization |
| --- | --- | --- |
| `office/status/` | GET | Read document |
| `office/save/` | POST | Edit document |
| `office/drop/` (`user` form field) | POST | Owner or superuser |
| `restore/<version>/` (`revision` form field) | POST | Edit, no active Office session |

Status returns `users`, `busy`, `revision`, `saved_at`, `error`, `can_manage`.
Office failures return 503 for commands, conflicting state returns 409, and
permission failures return 403. The signed server callback remains exempt from
CSRF; JWT signature, operation, document key and file-download origin are checked.

## Persistence and failure behavior

Callback statuses 1/4 update session presence; 2/6 persist snapshots; 3/7 expose
save failures. Final saves rotate the document key. Identical saved bytes and
repeated final callbacks are idempotent. The audit records the last editor
reported by Office; this is not a per-keystroke authorship history.

Callbacks are session-scoped rather than dependent on one browser user's login.
Previously authorized session changes can finish saving after that user leaves
or is disconnected. A late callback for a replaced key cannot overwrite a new
document session. Closed editors that never connected can be recovered after
90 seconds when Office's `info` command confirms that the key does not exist.

The management database migration only adds fields. No original document or
version is deleted. User files, database volumes and environment secrets are
excluded from Git.
