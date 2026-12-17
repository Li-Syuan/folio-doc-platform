"""Configure native idle enforcement and add a visible in-editor warning."""

import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

idle = int(os.environ.get("FOLIO_IDLE_SECONDS", "1800"))
warning = int(os.environ.get("FOLIO_WARNING_SECONDS", "120"))
if not 0 < warning < idle:
    raise ValueError("Require 0 < warning < idle")
config = Path("/etc/onlyoffice/documentserver/default.json")
data = json.loads(config.read_text())
expire = data["services"]["CoAuthoring"]["expire"]
expire.update(
    sessionidle=f"{idle}s",
    sessionclosecommand=f"{warning}s",
    documentsCron="*/10 * * * * *",
)
config.write_text(json.dumps(data, indent=2))
apps = Path("/var/www/onlyoffice/documentserver/web-apps/apps")
source = Path("/folio-office-idle.js")
shutil.copyfile(source, apps / "common/main/lib/folio-idle.js")
digest = hashlib.sha256(source.read_bytes()).hexdigest()[:12]
tag = (
    f'<script id="folio-idle-script" src="../../common/main/lib/folio-idle.js?v={digest}" '
    f'data-idle-seconds="{idle}" data-warning-seconds="{warning}"></script>'
)
for editor in ("documenteditor", "spreadsheeteditor", "presentationeditor"):
    for path in (apps / editor / "main").glob("index*.html"):
        html = re.sub(
            r'<script id="folio-idle-script"[^>]*></script>\s*', "", path.read_text()
        )
        if "</body>" not in html:
            raise ValueError(f"Missing editor body: {path}")
        html = html.replace("</body>", tag + "\n</body>")
        path.write_text(html)
        # Nginx may serve precompressed entrypoints instead of the HTML file.
        if path.with_suffix(".html.gz").exists():
            path.with_suffix(".html.gz").write_bytes(gzip.compress(html.encode()))
