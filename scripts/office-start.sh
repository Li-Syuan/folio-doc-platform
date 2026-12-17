#!/bin/bash
set -eu
# Use the document server's own activity tracking inside its editor iframe.
# Parent-window timers cannot reliably observe cross-origin editor activity.
python3 /folio-configure-office.py
exec /app/ds/run-document-server.sh
