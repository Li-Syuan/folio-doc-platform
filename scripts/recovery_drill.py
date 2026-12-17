"""Run via manage.py shell against a NEW folio_recovery_drill_* DB/schema.

Reads the latest real backup, restores a private copy into temporary storage,
then checks every restored file. Never accepts the live database name.
"""

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import zipfile
from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.test import Client, override_settings
from django.contrib.auth.models import User
from documents import maintenance
from documents.models import MaintenancePolicy, MaintenanceJob, Document, Version

identifier = (
    connection.settings_dict["USER"]
    if connection.vendor == "oracle"
    else connection.settings_dict["NAME"]
)
assert identifier.startswith("folio_recovery_drill_")
assert not connection.introspection.table_names(), "Drill requires an empty database"
source = maintenance.backup_path(maintenance.list_backups()[0]["name"])
with tempfile.TemporaryDirectory(prefix="folio-recovery-drill-") as folder:
    root = Path(folder)
    backups = root / "backups"
    backups.mkdir()
    shutil.copyfile(source, backups / source.name)
    with override_settings(
        MEDIA_ROOT=root / "files",
        BACKUP_ROOT=backups,
        MAINTENANCE_ROOT=root / "locks",
        PREVIEW_ROOT=root / "files/form_attachments",
    ):
        call_command("migrate", verbosity=0)
        records = maintenance.validate_backup(source.name)
        MaintenancePolicy.objects.create(backup_enabled=False, cleanup_enabled=False)
        job = MaintenanceJob.objects.create(
            kind="restore",
            backup_name=source.name,
            requested_by="isolated recovery drill",
        )
        maintenance.run_tick()
        job.refresh_from_db()
        assert job.status == "success", job.result
        counts = {}
        for label in maintenance.LABELS:
            expected = sum(r["model"] == label for r in records)
            actual = apps.get_model(label).objects.count()
            assert expected == actual, label
            counts[label] = actual
        with zipfile.ZipFile(backups / source.name) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            checked = 0
            for record in records:
                if record["model"] in maintenance.FILE_MODELS:
                    obj = apps.get_model(record["model"]).objects.get(pk=record["pk"])
                    field = maintenance.FILE_MODELS[record["model"]]
                    with getattr(obj, field).open("rb") as stream:
                        assert (
                            hashlib.file_digest(stream, "sha256").hexdigest()
                            == manifest["sha256"]["files/" + record["fields"][field]]
                        )
                    checked += 1
        formats = set()
        for v in Version.objects.all():
            with v.file.open("rb") as stream:
                suffix = Path(v.filename).suffix.lower()
                if suffix == ".docx":
                    from docx import Document as Word

                    Word(stream)
                elif suffix == ".xlsx":
                    from openpyxl import load_workbook

                    book = load_workbook(stream, read_only=True)
                    book.close()
                elif suffix == ".pptx":
                    from pptx import Presentation

                    Presentation(stream)
                formats.add(suffix)
        assert not Document.objects.filter(office_busy=True).exists()
        admin = User.objects.filter(is_active=True, is_superuser=True).first()
        client = Client()
        client.force_login(admin)
        assert client.get("/").status_code == 200
        assert client.get("/reviews/").status_code == 200
        assert client.get("/forms/").status_code == 200
        from workflows.models import FormRecord, FormCell
        from workflows.services import event_digest

        assert not FormCell.objects.exclude(lock_token=None).exists()
        for form in FormRecord.objects.all():
            previous = ""
            for event in form.events.all():
                assert event.previous_hash == previous
                assert event.digest == event_digest(event)
                previous = event.digest
        print(
            json.dumps(
                {
                    "result": "PASS",
                    "counts": counts,
                    "files_sha256_verified": checked,
                    "formats": sorted(formats),
                    "restored_login_and_dashboard": "PASS",
                }
            )
        )
