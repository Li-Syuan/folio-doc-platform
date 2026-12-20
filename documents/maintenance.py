"""Portable application snapshots and an idempotent maintenance queue.

The worker holds the workspace lock across these operations. The web process
cannot mutate metadata or files while a snapshot or restore is in progress.
"""

import hashlib
import json
import re
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from django.apps import apps
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core import serializers
from django.core.files.storage import default_storage
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from .maintenance_lock import lock
from .models import (
    BackupArchive,
    Document,
    Draft,
    FileDeletion,
    MaintenanceJob,
    MaintenancePolicy,
)

LABELS = [
    "auth.group",
    "auth.user",
    "documents.document",
    "documents.version",
    "documents.grant",
    "documents.review",
    "documents.draft",
    "documents.audit",
    "workflows.formtemplate",
    "workflows.dxlimport",
    "workflows.formrecord",
    "workflows.formcell",
    "workflows.formapproval",
    "workflows.delegation",
    "workflows.formevent",
    "workflows.attachment",
    "workflows.controlrevision",
    "workflows.departure",
    "workflows.agentrequest",
]
FILE_MODELS = {
    "documents.version": "file",
    "documents.draft": "file",
    "workflows.dxlimport": "source",
    "workflows.attachment": "original",
}

BACKUP_RE = re.compile(r"folio-\d{8}T\d{6}-[a-f0-9]{12}\.zip\Z")


class PreciseJSONEncoder(DjangoJSONEncoder):
    def default(self, value):
        # Django's default JSON encoder truncates datetime microseconds. Audit
        # digests cover the full timestamp, so snapshots must preserve it exactly.
        if isinstance(value, datetime):
            return value.isoformat()
        return super().default(value)


def storage_name(name):
    path = PurePosixPath(name)
    if (
        not name
        or "\\" in name
        or ":" in name
        or path.is_absolute()
        or ".." in path.parts
        or path.parts[0]
        not in ("versions", "drafts", "restored", "dxl", "form_attachments")
    ):
        raise ValueError("Invalid stored file path")
    resolved = (Path(settings.MEDIA_ROOT) / name).resolve()
    if not resolved.is_relative_to(Path(settings.MEDIA_ROOT).resolve()):
        raise ValueError("Stored path escapes media root")
    return name


def backup_path(name):
    if not BACKUP_RE.fullmatch(name):
        raise ValueError("Invalid backup name")
    root = Path(settings.BACKUP_ROOT).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Backup outside private directory")
    return path


def schema():
    return sorted(
        f"{app}:{name}"
        for app, name in MigrationRecorder.Migration.objects.values_list("app", "name")
    )


def references():
    return {
        name
        for model, field in FILE_MODELS.items()
        for name in apps.get_model(model).objects.values_list(field, flat=True)
        if name
    }


def pin_backup(name, reason):
    with backup_path(name).open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    keep_until = (
        None
        if Document.objects.filter(legal_hold=True).exists()
        else timezone.localdate() + timedelta(days=365 * 20 + 5)
    )
    BackupArchive.objects.get_or_create(
        backup_name=name,
        defaults={"sha256": digest, "reason": reason, "keep_until": keep_until},
    )


def verify_archives():
    for archive in BackupArchive.objects.all():
        with backup_path(archive.backup_name).open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != archive.sha256:
                raise ValueError("長期封存完整性校驗失敗：" + archive.backup_name)


def create_backup():
    root = Path(settings.BACKUP_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    name = f"folio-{timezone.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:12]}.zip"
    target = backup_path(name)
    partial = target.with_suffix(".partial")
    hashes = {}
    try:
        with (
            transaction.atomic(),
            zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive,
        ):
            objects = [
                obj
                for label in LABELS
                for obj in apps.get_model(label).objects.order_by("pk")
            ]
            snapshot = serializers.serialize(
                "json", objects, use_natural_foreign_keys=True, cls=PreciseJSONEncoder
            ).encode()
            archive.writestr("snapshot.json", snapshot)
            hashes["snapshot.json"] = hashlib.sha256(snapshot).hexdigest()
            for name_in_storage in sorted(references()):
                storage_name(name_in_storage)
                with default_storage.open(name_in_storage, "rb") as source:
                    data = source.read()
                entry = "files/" + name_in_storage
                archive.writestr(entry, data)
                hashes[entry] = hashlib.sha256(data).hexdigest()
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "format": 1,
                        "schema": schema(),
                        "created_at": timezone.now().isoformat(),
                        "sha256": hashes,
                    }
                ),
            )
        partial.replace(target)
        return target.name
    finally:
        partial.unlink(missing_ok=True)


def validate_backup(name):
    path = backup_path(name)
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if (
            len(infos) != len(set(i.filename for i in infos))
            or sum(i.file_size for i in infos) > 10 * 1024**3
        ):
            raise ValueError("Duplicate entries or backup exceeds 10 GiB")
        for required in ("snapshot.json", "manifest.json"):
            if archive.getinfo(required).file_size > 50 * 1024**2:
                raise ValueError("Backup metadata too large")
        manifest = json.loads(archive.read("manifest.json"))
        current_schema = schema()
        compatible = [current_schema]
        # These revisions add defaulted fields or new, initially empty tables.
        for migration in (
            "workflows:0006_agent_release",
            "workflows:0005_governance",
            "workflows:0004_approval_routing",
        ):
            if migration in compatible[-1]:
                compatible.append([x for x in compatible[-1] if x != migration])
        if manifest.get("format") != 1 or manifest.get("schema") not in compatible:
            raise ValueError("Backup schema does not match this installation")
        hashes = manifest["sha256"]
        if set(archive.namelist()) != set(hashes) | {"manifest.json"}:
            raise ValueError("Incomplete backup manifest")
        for entry, expected in hashes.items():
            if entry != "snapshot.json":
                if not entry.startswith("files/"):
                    raise ValueError("Unexpected backup member")
                storage_name(entry[6:])
            with archive.open(entry) as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest != expected:
                raise ValueError("Backup checksum mismatch")
        records = json.loads(archive.read("snapshot.json"))
        expected_files = set()
        keys = set()
        for record in records:
            if record["model"] not in LABELS or (record["model"], record["pk"]) in keys:
                raise ValueError("Unexpected model or duplicate record")
            keys.add((record["model"], record["pk"]))
            if record["model"] in FILE_MODELS:
                expected_files.add(
                    "files/"
                    + storage_name(record["fields"][FILE_MODELS[record["model"]]])
                )
        if expected_files != set(hashes) - {"snapshot.json"}:
            raise ValueError("Referenced files do not match backup")
        from django.utils.dateparse import parse_datetime

        from workflows.models import FormEvent
        from workflows.services import event_digest

        chains = {}
        events = sorted(
            (r for r in records if r["model"] == "workflows.formevent"),
            key=lambda r: r["pk"],
        )
        for row in events:
            fields = row["fields"].copy()
            fields["record_id"] = fields.pop("record")
            fields["created_at"] = parse_datetime(fields["created_at"])
            event = FormEvent(**fields)
            previous = chains.get(str(event.record_id), "")
            if event.previous_hash != previous or event.digest != event_digest(event):
                raise ValueError(
                    "Form audit chain mismatch; backup rejected before restore"
                )
            chains[str(event.record_id)] = event.digest
        return records


def restore_backup(name):
    records = validate_backup(name)
    if apps.get_model("workflows.ReleaseState").objects.exclude(phase="stable").exists():
        raise ValueError("請等待部署或程式回復完成")
    if Document.objects.filter(office_busy=True).exists():
        raise ValueError("請先關閉所有 Office 編輯器並等待回存，再執行還原。")
    if (
        apps.get_model("workflows.FormCell")
        .objects.filter(lock_until__gt=timezone.now())
        .exists()
    ):
        raise ValueError("請先儲存並釋放所有表單欄位，再執行還原。")
    rescue = create_backup()
    pin_backup(rescue, "pre-restore")
    old_files = references()
    prefix = "restored/" + uuid.uuid4().hex + "/"
    staged = []
    try:
        with zipfile.ZipFile(backup_path(name)) as archive:
            mapping = {}
            for record in records:
                if record["model"] in FILE_MODELS:
                    original = record["fields"][FILE_MODELS[record["model"]]]
                    if original not in mapping:
                        # Keep each restore generation separate; never overwrite live files.
                        dest = (
                            prefix + uuid.uuid4().hex + PurePosixPath(original).suffix
                        )
                        with archive.open("files/" + original) as source:
                            from django.core.files import File

                            mapping[original] = default_storage.save(dest, File(source))
                        staged.append(mapping[original])
                    record["fields"][FILE_MODELS[record["model"]]] = mapping[original]
                elif record["model"] == "workflows.formcell":
                    record["fields"].update(
                        lock_user=None,
                        lock_session="",
                        lock_client="",
                        lock_token=None,
                        lock_until=None,
                    )
                elif record["model"] == "workflows.agentrequest":
                    if record["fields"]["state"] in ("queued", "running", "ready", "approved", "deploying"):
                        record["fields"].update(
                            state="cancelled", result="已還原備份，請重新提案", tested="", run_id=""
                        )
                elif record["model"] == "documents.document":
                    record["fields"].update(
                        office_key=str(uuid.uuid4()),
                        office_busy=False,
                        office_users=[],
                        office_editors=[],
                        office_opened_at=None,
                        office_error="",
                    )
        with transaction.atomic():
            # Clear dependent rows first; operational jobs/policy remain intact.
            for label in reversed(LABELS):
                apps.get_model(label).objects.all().delete()
            FileDeletion.objects.all().delete()
            Session.objects.all().delete()
            for item in serializers.deserialize("json", json.dumps(records)):
                item.save()
            connection.check_constraints()
            from django.core.management.color import no_style

            for sql in connection.ops.sequence_reset_sql(
                no_style(), [apps.get_model(x) for x in LABELS]
            ):
                with connection.cursor() as cursor:
                    cursor.execute(sql)
            for name in old_files:
                FileDeletion.objects.get_or_create(name=name)
        return f"已還原 {name}；還原前備份：{rescue}。請重新登入。"
    except Exception:
        for name_in_storage in staged:
            default_storage.delete(name_in_storage)
        raise


def cleanup_drafts(days=7, dry_run=False):
    if days < 7:
        raise ValueError("草稿保留天數不可少於 7 天")
    cutoff = timezone.now() - timedelta(days=days)
    expired = Draft.objects.filter(updated_at__lt=cutoff)
    count = expired.count()
    referenced = references()
    orphaned = []
    draft_root = Path(settings.MEDIA_ROOT) / "drafts"
    for candidate in draft_root.rglob("*") if draft_root.exists() else []:
        if candidate.is_file() and not candidate.is_symlink():
            name = candidate.relative_to(Path(settings.MEDIA_ROOT)).as_posix()
            storage_name(name)
            if (
                name not in referenced
                and default_storage.get_modified_time(name) < cutoff
            ):
                orphaned.append(name)
    if dry_run:
        return f"預計清理 {count} 份逾 {days} 天未更新的暫存草稿及 {len(orphaned)} 個遺留暫存檔"
    with transaction.atomic():
        for draft in expired.select_for_update():
            FileDeletion.objects.get_or_create(name=draft.file.name)
            draft.delete()
        for name in orphaned:
            FileDeletion.objects.get_or_create(name=name)
    removed = 0
    for item in FileDeletion.objects.all():
        storage_name(item.name)
        if item.name in references():
            continue
        default_storage.delete(item.name)
        item.delete()
        removed += 1
    return f"清理 {count} 份暫存草稿，回收 {removed} 個檔案；正式文件與歷史版本不受影響"


def list_backups():
    root = Path(settings.BACKUP_ROOT)
    return [
        {"name": p.name, "size": p.stat().st_size, "modified": p.stat().st_mtime}
        for p in sorted(
            root.glob("folio-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        if BACKUP_RE.fullmatch(p.name) and not p.is_symlink()
    ]


def run_tick():
    # At most one scheduler/CLI invocation can claim a job at a time.
    with lock("scheduler", blocking=False):
        flag = Path(settings.MAINTENANCE_ROOT) / "active"
        flag.unlink(missing_ok=True)
        (Path(settings.MAINTENANCE_ROOT) / "heartbeat").touch()
        MaintenanceJob.objects.filter(status="running").update(
            status="failed",
            result="前次工作程序中斷，請重新執行。",
            finished_at=timezone.now(),
        )
        policy, _ = MaintenancePolicy.objects.get_or_create(pk=1)
        now = timezone.now()
        for kind, enabled, due, delta in [
            (
                "backup",
                policy.backup_enabled,
                policy.next_backup_at,
                timedelta(hours=policy.backup_hours),
            ),
            (
                "cleanup",
                policy.cleanup_enabled,
                policy.next_cleanup_at,
                timedelta(hours=1),
            ),
        ]:
            if enabled and due <= now:
                with lock("queue"):
                    if not MaintenanceJob.objects.filter(
                        kind=kind, status__in=["pending", "running"]
                    ).exists():
                        MaintenanceJob.objects.create(kind=kind)
                setattr(
                    policy,
                    "next_backup_at" if kind == "backup" else "next_cleanup_at",
                    now + delta,
                )
        policy.save(update_fields=["next_backup_at", "next_cleanup_at"])
        job = (
            MaintenanceJob.objects.filter(status="pending")
            .order_by("created_at")
            .first()
        )
        if not job:
            from workflows.routing import send_reminders

            with lock(exclusive=False):
                send_reminders()
            return False
        job.status = "running"
        job.started_at = now
        job.save()
        flag.write_text(job.kind)
        try:
            with lock():
                if job.kind == "backup":
                    job.backup_name = create_backup()
                    validate_backup(job.backup_name)
                    job.result = "備份完成並通過校驗：" + job.backup_name
                    if not BackupArchive.objects.filter(
                        reason=f"annual:{timezone.now().year}"
                    ).exists():
                        pin_backup(job.backup_name, f"annual:{timezone.now().year}")
                    verify_archives()
                    # Retention only runs after a new verified backup succeeds.
                    protected = set(
                        MaintenanceJob.objects.filter(
                            kind="restore", status__in=["pending", "running"]
                        ).values_list("backup_name", flat=True)
                    )
                    protected.update(
                        BackupArchive.objects.filter(
                            keep_until__gte=timezone.localdate()
                        ).values_list("backup_name", flat=True)
                    )
                    protected.update(
                        BackupArchive.objects.filter(
                            keep_until__isnull=True
                        ).values_list("backup_name", flat=True)
                    )
                    for old in list_backups()[max(2, policy.backup_keep) :]:
                        if old["name"] not in protected:
                            backup_path(old["name"]).unlink()
                elif job.kind == "restore":
                    job.result = restore_backup(job.backup_name)
                elif job.kind == "cleanup":
                    job.result = cleanup_drafts(policy.draft_days)
                else:
                    raise ValueError("Unknown maintenance job")
                job.status = "success"
        except Exception as error:
            job.status = "failed"
            job.result = f"{type(error).__name__}: {error}"[:1000]
        finally:
            job.finished_at = timezone.now()
            job.save()
            flag.unlink(missing_ok=True)
        return True
