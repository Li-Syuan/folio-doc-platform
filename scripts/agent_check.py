"""One local check per task. Run as a CLI in a trusted checkout only."""

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITES = {
    "quick": (),
    "admin": (
        "workflows.test_operations",
        "workflows.test_governance",
        "workflows.test_agent_release",
        "workflows.test_agent_repair",
    ),
    "release": ("workflows.test_agent_release", "workflows.test_agent_repair"),
    "control": ("workflows.test_governance",),
    "routing": ("workflows.test_routing",),
    "forms": ("workflows",),
    "documents": ("documents",),
    "backup": ("documents.test_lifecycle",),
    "all": ("documents", "workflows"),
}


def configure(root):
    # Clear inherited deployment settings before Django (or a test child) imports them.
    for key in list(os.environ):
        if key.startswith(
            (
                "ORACLE_",
                "POSTGRES_",
                "DJANGO_",
                "ONLYOFFICE_",
                "FOLIO_",
                "UNITHELPER_",
                "UNIT_HELPER_",
            )
        ) or key in {
            "DB_VENDOR",
            "TRUST_PROXY",
            "ALLOWED_HOSTS",
            "CSRF_TRUSTED_ORIGINS",
            "BACKUP_ROOT",
            "OLLAMA_URL",
            "AI_MODEL",
            "APP_INTERNAL_URL",
        }:
            del os.environ[key]
    os.environ.update(
        DJANGO_SETTINGS_MODULE="config.settings",
        DJANGO_SECRET_KEY=secrets.token_urlsafe(48),
        TMPDIR=str(root),
        TMP=str(root),
        TEMP=str(root),
    )
    tempfile.tempdir = str(root)
    import django
    from django.conf import settings

    settings.DATABASES = {
        "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
    }
    settings.MEDIA_ROOT = root / "files"
    settings.PREVIEW_ROOT = settings.MEDIA_ROOT / "form_attachments"
    settings.STATIC_ROOT = root / "static"
    settings.BACKUP_ROOT = root / "backups"
    settings.MAINTENANCE_ROOT = root / "maintenance"
    django.setup()
    from django.db import connections

    db = connections["default"]
    if db.vendor != "sqlite" or db.settings_dict["NAME"] != ":memory:":
        raise RuntimeError("Agent checks require in-memory SQLite")
    print("DB sqlite :memory: | temporary storage", flush=True)


def javascript():
    node = shutil.which("node")
    if not node:
        raise SystemExit(
            "Missing Node.js. Install Node.js and repeat the same command."
        )
    for path in sorted(Path("static").glob("*.js")):
        subprocess.run([node, "--check", str(path)], check=True)
    tests = sorted(Path("scripts").glob("*.test.cjs"))
    if not tests:
        raise SystemExit("No JavaScript tests found")
    subprocess.run([node, "--test", *map(str, tests)], check=True)


def run(suite):
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="folio-check-") as tmp:
        configure(Path(tmp))
        from django.core.management import execute_from_command_line
        from django.db import connections

        try:
            commands = [
                ["check"],
                ["makemigrations", "--dry-run", "--check", "--noinput"],
            ]
            if SUITES[suite]:
                commands.append(["test", *SUITES[suite], "--noinput"])
            for args in commands:
                print(">", " ".join(args), flush=True)
                execute_from_command_line(["manage.py", *args])
            if suite == "all":
                javascript()
        finally:
            connections.close_all()
    print(f"PASS agent_check {suite}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=SUITES, nargs="?", default="quick")
    args = parser.parse_args()
    try:
        run(args.suite)
    except ModuleNotFoundError as exc:
        raise SystemExit(f"Missing {exc.name}. See README-AGENT.md for setup.") from exc
    except (Exception, SystemExit):
        print(f"FAIL agent_check {args.suite}", file=sys.stderr, flush=True)
        raise
