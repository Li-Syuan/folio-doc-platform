import io
import tempfile
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from . import tests as base_tests
from .models import (
    Document,
    Review,
    Draft,
    Grant,
    FileDeletion,
    MaintenancePolicy,
    MaintenanceJob,
)
from .services import save_version
from .lifecycle import projection
from . import maintenance


def read_file(field):
    with field.open("rb") as source:
        return source.read()


TEST_SETTINGS = dict(
    OFFICE_SECRET="test-only-secret-at-least-32-characters",
    MEDIA_ROOT=tempfile.mkdtemp(),
    BACKUP_ROOT=tempfile.mkdtemp(),
    MAINTENANCE_ROOT=tempfile.mkdtemp(),
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)


@override_settings(**TEST_SETTINGS)
class LifecycleTests(TestCase):
    setUp = base_tests.PlatformTests.setUp

    def test_maintenance_gate_and_scheduler_process_lock(self):
        import subprocess
        import sys
        from django.conf import settings
        from .maintenance_lock import lock

        flag = Path(settings.MAINTENANCE_ROOT) / "active"
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("backup")
        try:
            self.assertEqual(self.client.get("/").status_code, 503)
            self.assertEqual(self.client.get("/health/").status_code, 200)
        finally:
            flag.unlink()
        script = """
import sys
from django.conf import settings
settings.MAINTENANCE_ROOT=sys.argv[1]
from documents.maintenance_lock import lock
try:
 with lock("scheduler", blocking=False): pass
except OSError: sys.exit(75)
"""
        with lock("scheduler"):
            child = subprocess.run(
                [sys.executable, "-c", script, str(settings.MAINTENANCE_ROOT)],
                capture_output=True,
                timeout=10,
            )
        self.assertEqual(child.returncode, 75, child.stderr.decode())

    def test_cleanup_removes_old_unreferenced_draft_files_only(self):
        import os
        from django.core.files.storage import default_storage

        name = default_storage.save("drafts/orphan.md", ContentFile(b"orphan"))
        timestamp = (timezone.now() - timedelta(days=8)).timestamp()
        os.utime(default_storage.path(name), (timestamp, timestamp))
        active = Draft(owner=self.owner, title="active", filename="d.md")
        active.file.save("active.md", ContentFile(b"active"))
        os.utime(default_storage.path(active.file.name), (timestamp, timestamp))
        maintenance.cleanup_drafts()
        self.assertFalse(default_storage.exists(name))
        self.assertTrue(default_storage.exists(active.file.name))

    def test_blocking_lock_waits_for_another_request(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from threading import Event
        from django.conf import settings
        from .maintenance_lock import lock

        started = Event()

        def acquire():
            started.set()
            with lock("contention"):
                return True

        (Path(settings.MAINTENANCE_ROOT) / "contention.lock").write_bytes(b"0")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with lock("contention"):
                contender = pool.submit(acquire)
                self.assertTrue(started.wait(3))
                with self.assertRaises(TimeoutError):
                    contender.result(timeout=0.2)
            self.assertTrue(contender.result(timeout=5))

    def test_pending_review_opens_office_read_only(self):
        from docx import Document as Word

        data = io.BytesIO()
        Word().save(data)
        save_version(self.doc, data.getvalue(), "review.docx", self.owner)
        self.submit()
        response = self.client.get(f"/documents/{self.doc.pk}/editor/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["config"]["document"]["permissions"]["edit"])
        self.assertEqual(response.context["config"]["editorConfig"]["mode"], "view")

    def submit(self):
        self.client.force_login(self.owner)
        return self.client.post(
            f"/documents/{self.doc.pk}/review/",
            {"reviewer": self.reader.pk, "revision": self.doc.revision},
        )

    def test_review_freezes_version_and_approval_is_version_specific(self):
        self.assertEqual(self.submit().status_code, 302)
        review = Review.objects.get()
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/update/", {"revision": 1, "text": "bypass"}
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/restore/1/", {"revision": 1}
            ).status_code,
            409,
        )
        with self.assertRaises(ValidationError):
            save_version(self.doc, b"bypass", "guide.md", self.owner)
        self.client.force_login(self.reader)
        url = f"/documents/{self.doc.pk}/review/{review.pk}/"
        self.assertEqual(self.client.post(url, {"action": "approved"}).status_code, 302)
        self.assertEqual(self.client.post(url, {"action": "approved"}).status_code, 409)
        self.doc.refresh_from_db()
        save_version(self.doc, b"new content", "guide.md", self.owner)
        review.refresh_from_db()
        self.assertEqual(review.version.number, 1)
        self.assertEqual(self.doc.revision, 2)

    def test_review_requires_separation_and_read_access(self):
        self.client.force_login(self.owner)
        url = f"/documents/{self.doc.pk}/review/"
        for reviewer in (self.owner, self.outsider):
            self.assertEqual(
                self.client.post(
                    url, {"reviewer": reviewer.pk, "revision": 1}
                ).status_code,
                400,
            )
        self.submit()
        r = Review.objects.get()
        self.assertEqual(
            self.client.post(f"{url}{r.pk}/", {"action": "approved"}).status_code, 403
        )
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.post(f"{url}{r.pk}/", {"action": "approved"}).status_code, 403
        )
        self.assertNotContains(self.client.get("/reviews/"), "Test")

    def test_review_reject_cancel_duplicate_and_stale(self):
        self.assertEqual(self.submit().status_code, 302)
        self.assertEqual(self.submit().status_code, 409)
        r = Review.objects.get()
        self.client.force_login(self.reader)
        url = f"/documents/{self.doc.pk}/review/{r.pk}/"
        self.assertEqual(self.client.post(url, {"action": "rejected"}).status_code, 400)
        self.assertEqual(
            self.client.post(
                url, {"action": "rejected", "note": "請補上驗證結果"}
            ).status_code,
            302,
        )
        self.assertEqual(self.submit().status_code, 302)
        r = Review.objects.filter(status="pending").get()
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/review/{r.pk}/", {"action": "cancelled"}
            ).status_code,
            302,
        )
        self.doc.office_busy = True
        self.doc.save()
        self.assertEqual(self.submit().status_code, 409)

    def test_reviewer_revoked_access_cannot_approve(self):
        self.submit()
        r = Review.objects.get()
        self.reader.groups.clear()
        self.client.force_login(self.reader)
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/review/{r.pk}/", {"action": "approved"}
            ).status_code,
            403,
        )

    def test_diff_is_permission_scoped_and_escapes_html(self):
        save_version(
            self.doc, b"<script>alert(1)</script>\nchanged", "guide.md", self.owner
        )
        url = f"/documents/{self.doc.pk}/compare/?from=1&to=2"
        self.client.force_login(self.reader)
        r = self.client.get(url)
        self.assertContains(r, "+&lt;script&gt;")
        self.assertNotContains(r, "<script>alert(1)</script>")
        self.assertEqual(
            self.client.get(f"/documents/{self.doc.pk}/compare/?from=999").status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f"/documents/{self.doc.pk}/compare/?from=bad").status_code,
            400,
        )
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_diff_projects_word_excel_formulas_and_ppt(self):
        from docx import Document as Word
        from openpyxl import Workbook
        from pptx import Presentation

        word = Word()
        word.add_paragraph("Word test")
        word.add_page_break()
        book = Workbook()
        book.active["A1"] = "=SUM(1,2)"
        ppt = Presentation()
        slide = ppt.slides.add_slide(ppt.slide_layouts[0])
        slide.shapes.title.text = "PPT test"
        for obj, ext, expected in [
            (word, "docx", "Word test"),
            (book, "xlsx", "=SUM(1,2)"),
            (ppt, "pptx", "PPT test"),
        ]:
            out = io.BytesIO()
            obj.save(out)
            v = save_version(self.doc, out.getvalue(), "content." + ext, self.owner)
            self.assertIn(expected, "\n".join(projection(v)))

    def test_draft_privacy_autosave_conflict_and_publish(self):
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                "/drafts/create/", {"title": "Private", "text": "first"}
            ).status_code,
            302,
        )
        d = Draft.objects.get()
        original = d.file.name
        first_update = d.updated_at
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(f"/drafts/{d.pk}/").status_code, 404)
        self.assertEqual(
            self.client.post(
                f"/drafts/{d.pk}/save/", {"revision": 1, "text": "attack"}
            ).status_code,
            404,
        )
        self.assertNotContains(self.client.get("/drafts/"), "Private")
        self.client.force_login(self.owner)
        self.client.get(f"/drafts/{d.pk}/")
        d.refresh_from_db()
        self.assertEqual(d.updated_at, first_update)
        self.assertEqual(
            self.client.post(
                f"/drafts/{d.pk}/save/", {"revision": 1, "text": "second"}
            ).json()["revision"],
            2,
        )
        self.assertEqual(
            self.client.post(
                f"/drafts/{d.pk}/save/", {"revision": 1, "text": "stale"}
            ).status_code,
            409,
        )
        self.assertTrue(FileDeletion.objects.filter(name=original).exists())
        self.assertEqual(
            self.client.post(
                f"/drafts/{d.pk}/publish/", {"revision": 1, "department": self.group.pk}
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(
                f"/drafts/{d.pk}/publish/", {"revision": 2, "department": self.group.pk}
            ).status_code,
            302,
        )
        self.assertFalse(Draft.objects.filter(pk=d.pk).exists())
        doc = Document.objects.get(title="Private")
        self.assertEqual(doc.versions.first().text, "second")
        maintenance.cleanup_drafts()
        self.assertTrue(
            doc.versions.first().file.storage.exists(doc.versions.first().file.name)
        )

    def test_draft_uploaded_office_file_and_validation(self):
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                "/drafts/create/",
                {"title": "bad", "file": SimpleUploadedFile("bad.docx", b"not a zip")},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/drafts/create/", {"title": "too big", "text": "x" * 200001}
            ).status_code,
            400,
        )
        from openpyxl import Workbook

        output = io.BytesIO()
        Workbook().save(output)
        self.assertEqual(
            self.client.post(
                "/drafts/create/",
                {
                    "title": "sheet",
                    "file": SimpleUploadedFile("sheet.xlsx", output.getvalue()),
                },
            ).status_code,
            302,
        )
        d = Draft.objects.get()
        self.assertEqual(self.client.get(f"/drafts/{d.pk}/").status_code, 200)
        self.assertEqual(
            self.client.post(
                f"/drafts/{d.pk}/save/", {"revision": 1, "text": "bad"}
            ).status_code,
            400,
        )

    def test_cleanup_only_expired_drafts_and_retries_failed_file_deletion(self):
        now = timezone.now()
        for title, age in [("expired", 8), ("boundary", 7), ("recent", 1)]:
            d = Draft(owner=self.owner, title=title, filename="d.md")
            d.file.save(title + ".md", ContentFile(b"draft"))
            Draft.objects.filter(pk=d.pk).update(updated_at=now - timedelta(days=age))
        expired = Draft.objects.get(title="expired")
        name = expired.file.name
        with patch("documents.maintenance.timezone.now", return_value=now):
            self.assertIn("1 份", maintenance.cleanup_drafts(dry_run=True))
            self.assertEqual(Draft.objects.count(), 3)
            with patch(
                "documents.maintenance.default_storage.delete",
                side_effect=OSError("disk error"),
            ):
                with self.assertRaises(OSError):
                    maintenance.cleanup_drafts()
            self.assertTrue(FileDeletion.objects.filter(name=name).exists())
            maintenance.cleanup_drafts()
        self.assertEqual(Draft.objects.count(), 2)
        self.assertFalse(expired.file.storage.exists(name))
        self.assertTrue(
            self.doc.versions.first().file.storage.exists(
                self.doc.versions.first().file.name
            )
        )
        with self.assertRaises(ValueError):
            maintenance.cleanup_drafts(6)

    def test_maintenance_admin_only_and_input_validation(self):
        self.client.force_login(self.reader)
        for url in [
            "/maintenance/",
            "/maintenance/policy/",
            "/maintenance/queue/",
            "/maintenance/backups/no.zip/",
        ]:
            method = (
                self.client.post
                if url.endswith(("policy/", "queue/"))
                else self.client.get
            )
            self.assertEqual(method(url).status_code, 403)
        self.owner.is_superuser = True
        self.owner.save()
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                "/maintenance/policy/",
                {"backup_hours": 0, "backup_keep": 1, "draft_days": 1},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/maintenance/queue/",
                {"kind": "restore", "backup": "../../bad.zip", "confirm": "還原"},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/maintenance/queue/", {"kind": "backup"}).status_code, 302
        )
        self.assertEqual(
            self.client.post("/maintenance/queue/", {"kind": "backup"}).status_code, 302
        )
        self.assertEqual(MaintenanceJob.objects.filter(kind="backup").count(), 1)

    def test_csrf_protects_new_mutations(self):
        from django.test import Client

        c = Client(enforce_csrf_checks=True)
        c.force_login(self.owner)
        for url in [
            "/drafts/create/",
            "/maintenance/queue/",
            f"/documents/{self.doc.pk}/review/",
        ]:
            self.assertEqual(c.post(url).status_code, 403)


@override_settings(**TEST_SETTINGS)
class BackupSchedulerTests(TransactionTestCase):
    setUp = base_tests.PlatformTests.setUp

    def test_backup_restores_files_users_grants_reviews_drafts_and_sequences(self):
        Grant.objects.create(document=self.doc, user=self.reader, edit=True)
        Review.objects.create(
            document=self.doc,
            version=self.doc.versions.first(),
            submitted_by=self.owner,
            reviewer=self.reader,
            status="approved",
        )
        d = Draft(owner=self.owner, title="pending work", filename="d.md")
        d.file.save("backup.md", ContentFile(b"draft text"))
        name = maintenance.create_backup()
        self.assertTrue(maintenance.validate_backup(name))
        before = read_file(self.doc.versions.first().file)
        save_version(self.doc, b"newer", "guide.md", self.owner)
        self.owner.set_password("changed")
        self.owner.save()
        result = maintenance.restore_backup(name)
        self.assertIn("還原前備份", result)
        self.doc.refresh_from_db()
        self.owner.refresh_from_db()
        self.assertEqual(self.doc.revision, 1)
        self.assertEqual(read_file(self.doc.versions.first().file), before)
        self.assertTrue(self.owner.check_password("Testing-only-123"))
        self.assertTrue(Grant.objects.get().edit)
        self.assertEqual(Review.objects.get().status, "approved")
        self.assertEqual(read_file(Draft.objects.get().file), b"draft text")
        self.assertFalse(self.doc.office_busy)
        self.assertEqual(
            save_version(self.doc, b"after restore", "guide.md", self.owner).number, 2
        )
        self.assertTrue(User.objects.create_user("after-restore").pk)
        maintenance.cleanup_drafts()
        self.assertTrue(
            self.doc.versions.first().file.storage.exists(
                self.doc.versions.first().file.name
            )
        )

    def test_corrupt_backup_and_path_traversal_are_rejected_without_mutation(self):
        name = maintenance.create_backup()
        path = maintenance.backup_path(name)
        with zipfile.ZipFile(path) as z:
            entries = {n: z.read(n) for n in z.namelist()}
        entries["snapshot.json"] = b"[]"
        with zipfile.ZipFile(path, "w") as z:
            for n, data in entries.items():
                z.writestr(n, data)
        with self.assertRaises(ValueError):
            maintenance.restore_backup(name)
        self.assertEqual(Document.objects.count(), 1)
        self.assertEqual(
            read_file(self.doc.versions.first().file), b"approved release checklist"
        )
        for bad in [
            "../secret",
            "versions/../../outside",
            "/tmp/file",
            "versions\\bad",
            "restored/C:/bad",
        ]:
            with self.assertRaises(ValueError):
                maintenance.storage_name(bad)

    def test_restore_blocks_active_editor_and_transaction_failure_preserves_live_data(
        self,
    ):
        name = maintenance.create_backup()
        self.doc.office_busy = True
        self.doc.save()
        with self.assertRaises(ValueError):
            maintenance.restore_backup(name)
        self.doc.office_busy = False
        self.doc.save()
        with patch(
            "documents.maintenance.serializers.deserialize",
            side_effect=ValueError("bad fixture"),
        ):
            with self.assertRaises(ValueError):
                maintenance.restore_backup(name)
        self.assertTrue(Document.objects.filter(pk=self.doc.pk).exists())
        self.assertTrue(
            self.doc.versions.first().file.storage.exists(
                self.doc.versions.first().file.name
            )
        )

    def test_scheduler_catches_up_once_and_recovers_interrupted_jobs(self):
        policy = MaintenancePolicy.objects.create(
            next_backup_at=timezone.now() - timedelta(days=4),
            next_cleanup_at=timezone.now() - timedelta(days=4),
        )
        interrupted = MaintenanceJob.objects.create(kind="backup", status="running")
        maintenance.run_tick()
        maintenance.run_tick()
        maintenance.run_tick()
        interrupted.refresh_from_db()
        self.assertEqual(interrupted.status, "failed")
        self.assertEqual(
            MaintenanceJob.objects.filter(status="success", kind="backup").count(), 1
        )
        self.assertEqual(
            MaintenanceJob.objects.filter(status="success", kind="cleanup").count(), 1
        )
        policy.refresh_from_db()
        self.assertGreater(policy.next_backup_at, timezone.now())

    def test_scheduler_failure_does_not_prune_backups_or_leave_maintenance_flag(self):
        MaintenancePolicy.objects.create(backup_enabled=False, cleanup_enabled=False)
        name = maintenance.create_backup()
        job = MaintenanceJob.objects.create(kind="backup")
        with patch(
            "documents.maintenance.create_backup", side_effect=OSError("disk full")
        ):
            maintenance.run_tick()
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertTrue(maintenance.backup_path(name).exists())
        from django.conf import settings

        self.assertFalse((Path(settings.MAINTENANCE_ROOT) / "active").exists())

    def test_scheduler_retention_keeps_requested_restore_backup(self):
        MaintenancePolicy.objects.create(
            backup_enabled=False, cleanup_enabled=False, backup_keep=2
        )
        oldest = maintenance.create_backup()
        for _ in range(3):
            maintenance.create_backup()
        MaintenanceJob.objects.create(kind="backup")
        MaintenanceJob.objects.create(kind="restore", backup_name=oldest)
        maintenance.run_tick()
        self.assertTrue(maintenance.backup_path(oldest).exists())
        self.assertEqual(len(maintenance.list_backups()), 3)

    def test_backup_detects_missing_files(self):
        version = self.doc.versions.first()
        version.file.storage.delete(version.file.name)
        with self.assertRaises(FileNotFoundError):
            maintenance.create_backup()
