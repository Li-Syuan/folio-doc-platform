import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import threading
import uuid
from unittest import skipIf
from PIL import Image
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, close_old_connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from documents.models import Grant, BackupArchive
from documents import maintenance
from .models import FormTemplate, FormRecord, DxlImport
from . import services, previews
from .dxl import parse_dxl

ROOT = Path(tempfile.mkdtemp())
OPTIONS = {
    "MEDIA_ROOT": ROOT / "files",
    "BACKUP_ROOT": ROOT / "backups",
    "PREVIEW_ROOT": ROOT / "files/form_attachments",
    "MAINTENANCE_ROOT": ROOT / "locks",
    "PASSWORD_HASHERS": ["django.contrib.auth.hashers.MD5PasswordHasher"],
}


def setup(case):
    case.owner = User.objects.create_user("form-owner", password="test-only-password")
    case.editor = User.objects.create_user("form-editor", password="test-only-password")
    case.reviewer = User.objects.create_user(
        "form-reviewer", password="test-only-password"
    )
    case.outsider = User.objects.create_user(
        "form-outsider", password="test-only-password"
    )
    case.group = Group.objects.create(name="forms")
    for u in [case.owner, case.editor, case.reviewer]:
        u.groups.add(case.group)
    case.template = FormTemplate.objects.create(
        name="Test form",
        definition={
            "fields": [
                {
                    "key": "purpose",
                    "label": "Purpose",
                    "type": "textarea",
                    "required": True,
                },
                {"key": "amount", "label": "Amount", "type": "number"},
            ]
        },
    )
    case.record = services.create_record(
        case.owner,
        case.template,
        "Form",
        case.group,
        reviewers=[case.editor, case.reviewer],
    )
    Grant.objects.create(document=case.record.document, user=case.editor, edit=True)
    case.clients = {case.owner.pk: str(uuid.uuid4()), case.editor.pk: str(uuid.uuid4())}


class Helpers:
    def acquire(self, user, key="purpose"):
        return services.cell_action(
            user, self.record.pk, key, "acquire", self.clients[user.pk], str(user.pk)
        )

    def save(self, user, lease, value, key="purpose"):
        return services.cell_action(
            user,
            self.record.pk,
            key,
            "save",
            self.clients[user.pk],
            str(user.pk),
            lease["token"],
            lease["revision"],
            value,
        )


@override_settings(**OPTIONS)
class FormTests(Helpers, TestCase):
    def setUp(self):
        setup(self)

    def test_idle_deadline_is_enforced_by_server(self):
        lease = self.acquire(self.editor)
        self.record.cells.filter(key="purpose").update(
            last_activity=timezone.now() - timedelta(minutes=31)
        )
        with self.assertRaises(services.Conflict):
            services.cell_action(
                self.editor,
                self.record.pk,
                "purpose",
                "renew",
                self.clients[self.editor.pk],
                str(self.editor.pk),
                lease["token"],
                activity=True,
            )
        with self.assertRaises(services.Conflict):
            self.save(self.editor, lease, "too late")
        fresh = self.acquire(self.owner)
        self.save(self.owner, fresh, "new writer")

    def test_participant_configuration_permissions_and_approval_order(self):
        url = f"/forms/{self.record.pk}/participants/"
        self.client.force_login(self.editor)
        self.assertEqual(
            self.client.post(url, {"reviewers": [self.reviewer.pk]}).status_code, 403
        )
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(url, {"reviewers": [self.owner.pk]}).status_code, 400
        )
        result = self.client.post(
            url,
            {
                "reviewers": [self.reviewer.pk, self.editor.pk],
                "editors": [self.editor.pk],
            },
        )
        self.assertEqual(result.status_code, 302)
        self.assertEqual(
            list(self.record.approvals.values_list("reviewer_id", flat=True)),
            [self.reviewer.pk, self.editor.pk],
        )
        self.assertTrue(
            Grant.objects.get(document_id=self.record.pk, user=self.editor).edit
        )
        self.acquire(self.editor)
        self.assertEqual(
            self.client.post(url, {"reviewers": [self.reviewer.pk]}).status_code, 409
        )

    def test_one_writer_and_fenced_expired_tokens(self):
        first = self.acquire(self.owner)
        with self.assertRaises(services.Conflict):
            self.acquire(self.editor)
        cell = self.record.cells.get(key="purpose")
        cell.lock_until = timezone.now() - timedelta(seconds=1)
        cell.save()
        second = self.acquire(self.editor)
        with self.assertRaises(services.Conflict):
            self.save(self.owner, first, "stale")
        self.save(self.editor, second, "current")
        self.assertEqual(self.record.cells.get(key="purpose").value, "current")

    def test_same_account_different_clients_cannot_steal_lock(self):
        self.acquire(self.owner)
        with self.assertRaises(services.Conflict):
            services.cell_action(
                self.owner,
                self.record.pk,
                "purpose",
                "acquire",
                str(uuid.uuid4()),
                str(self.owner.pk),
            )

    def test_independent_fields_and_revision_history(self):
        left = self.acquire(self.owner)
        right = self.acquire(self.editor, "amount")
        self.save(self.editor, right, "123.50", "amount")
        self.save(self.owner, left, "new purpose")
        self.record.document.refresh_from_db()
        self.assertEqual(self.record.document.revision, 3)
        self.assertEqual(self.record.document.versions.count(), 3)
        previous = ""
        for e in self.record.events.all():
            self.assertEqual(e.previous_hash, previous)
            self.assertEqual(e.digest, services.event_digest(e))
            previous = e.digest

    def test_manual_drop_revocation_and_field_acl(self):
        lease = self.acquire(self.editor)
        self.assertEqual(
            services.drop_locks(self.owner, self.record.pk, self.editor.pk), 1
        )
        with self.assertRaises(services.Conflict):
            self.save(self.editor, lease, "stale")
        fresh = self.acquire(self.editor)
        self.save(self.editor, fresh, "allowed")
        cell = self.record.cells.get(key="purpose")
        cell.editors = [self.owner.pk]
        cell.save()
        with self.assertRaises(PermissionDenied):
            self.acquire(self.editor)
        with self.assertRaises(PermissionDenied):
            services.drop_locks(self.editor, self.record.pk, self.owner.pk)

    def test_permission_and_expiry_apply_to_every_action(self):
        lease = self.acquire(self.editor)
        Grant.objects.filter(document=self.record.document, user=self.editor).update(
            edit=False
        )
        with self.assertRaises(PermissionDenied):
            self.save(self.editor, lease, "denied")
        self.record.document.expires_at = timezone.now() - timedelta(seconds=1)
        self.record.document.save()
        with self.assertRaises(PermissionDenied):
            self.acquire(self.owner)
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(f"/forms/{self.record.pk}/state/").status_code, 403
        )

    def test_approval_is_invalidated_by_later_edit(self):
        self.save(self.owner, self.acquire(self.owner), "ready")
        self.record.document.refresh_from_db()
        rev = self.record.document.revision
        services.transition(self.owner, self.record.pk, "submit", rev)
        services.transition(self.editor, self.record.pk, "approve", rev)
        self.save(self.owner, self.acquire(self.owner, "amount"), "42", "amount")
        self.assertFalse(self.record.approvals.filter(status="approved").exists())
        self.record.document.refresh_from_db()
        rev = self.record.document.revision
        with self.assertRaises(PermissionDenied):
            services.transition(self.reviewer, self.record.pk, "approve", rev)
        services.transition(self.editor, self.record.pk, "approve", rev)
        services.transition(self.reviewer, self.record.pk, "approve", rev)
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, "approved")
        with self.assertRaises(PermissionDenied):
            self.acquire(self.owner)

    def test_submit_required_fields_active_locks_and_stale_approval(self):
        with self.assertRaises(ValidationError):
            services.transition(self.owner, self.record.pk, "submit", 1)
        lease = self.acquire(self.owner)
        with self.assertRaises(services.Conflict):
            services.transition(self.owner, self.record.pk, "submit", 1)
        self.save(self.owner, lease, "ready")
        with self.assertRaises(services.Conflict):
            services.transition(self.owner, self.record.pk, "submit", 1)
        services.transition(self.owner, self.record.pk, "submit", 2)
        with self.assertRaises(PermissionDenied):
            services.transition(self.owner, self.record.pk, "approve", 2)
        with self.assertRaises(ValidationError):
            services.transition(self.editor, self.record.pk, "reject", 2)
        services.transition(self.editor, self.record.pk, "reject", 2, "fix content")

    def test_old_document_mutation_routes_cannot_bypass_cell_locks(self):
        self.client.force_login(self.owner)
        for path, data in [
            ("update/", {"revision": 1, "text": "bypass"}),
            ("restore/1/", {"revision": 1}),
            ("review/", {"revision": 1, "reviewer": self.editor.pk}),
        ]:
            self.assertEqual(
                self.client.post(
                    f"/documents/{self.record.pk}/" + path, data
                ).status_code,
                409,
            )

    def test_api_csrf_and_unknown_objects(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(
            client.post(
                f"/forms/{self.record.pk}/cells/purpose/",
                data="{}",
                content_type="application/json",
            ).status_code,
            403,
        )
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.get(f"/forms/{self.record.pk}/state/").status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/forms/{uuid.uuid4()}/state/").status_code, 404
        )

    def test_attachment_no_original_download_and_watermark_is_user_specific(self):
        item = previews.attach(
            self.record, self.owner, b"%PDF-synthetic", "example.pdf"
        )
        out = OPTIONS["PREVIEW_ROOT"] / "previews" / str(item.pk)
        out.mkdir(parents=True)
        Image.new("RGB", (900, 1200), "white").save(out / "page-1.png")
        (out / "result.json").write_text(
            json.dumps({"status": "ready", "pages": 1, "sha256": item.sha256})
        )
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(f"/attachments/{item.pk}/original/").status_code, 403
        )
        first = self.client.get(f"/attachments/{item.pk}/pages/1/")
        self.assertEqual(first.status_code, 200)
        self.assertIn("no-store", first["Cache-Control"])
        self.client.force_login(self.editor)
        second = self.client.get(f"/attachments/{item.pk}/pages/1/")
        self.assertNotEqual(first.content, second.content)
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.get(f"/attachments/{item.pk}/pages/1/").status_code, 403
        )
        self.record.document.expires_at = timezone.now() - timedelta(seconds=1)
        self.record.document.save()
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(f"/attachments/{item.pk}/pages/1/").status_code, 403
        )

    def test_dxl_namespace_unicode_types_and_attachment(self):
        encoded = base64.b64encode(b"%PDF-test").decode()
        data = f'<database xmlns="http://www.lotus.com/dxl"><document form="Request"><noteinfo unid="0123456789ABCDEF0123456789ABCDEF"/><item name="purpose"><text>中文測試</text></item><item name="amount"><number>12.50</number></item><item name="$FILE"><object><file name="test.pdf" compression="none"><filedata>{encoded}</filedata></file></object></item></document></database>'.encode()
        report = parse_dxl(data)
        record = report["records"][0]
        self.assertEqual(record["items"]["purpose"], "中文測試")
        self.assertEqual(record["attachments"][0]["data"], b"%PDF-test")
        self.owner.is_superuser = True
        self.owner.save()
        self.client.force_login(self.owner)
        response = self.client.post(
            "/forms/import/",
            {
                "confirm": "import",
                "template": str(self.template.pk),
                "department": self.group.pk,
                "file": SimpleUploadedFile("test.dxl", data),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DxlImport.objects.count(), 1)
        response = self.client.post(
            "/forms/import/",
            {
                "confirm": "import",
                "template": str(self.template.pk),
                "department": self.group.pk,
                "file": SimpleUploadedFile("test.dxl", data),
            },
        )
        self.assertContains(response, "相同 DXL 已匯入")
        self.assertEqual(DxlImport.objects.count(), 1)

    def test_dxl_external_entities_and_excessive_data_rejected(self):
        with self.assertRaises(Exception):
            parse_dxl(
                b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><document><item name="purpose"><text>&e;</text></item></document>'
            )
        with self.assertRaises(ValidationError):
            parse_dxl(b"x" * (25 * 1024 * 1024 + 1))
        with self.assertRaises(ValidationError):
            services.validate_definition(
                {"fields": [{"key": "bad-key", "label": "bad"}]}
            )


@override_settings(**OPTIONS)
class TransactionFormTests(Helpers, TransactionTestCase):
    def setUp(self):
        setup(self)

    @skipIf(
        connection.vendor == "sqlite",
        "Real row-lock contention is exercised on Oracle/PostgreSQL",
    )
    def test_real_simultaneous_acquisition_has_exactly_one_winner(self):
        barrier = threading.Barrier(2)

        def acquire(user):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    self.acquire(user)
                    return "won"
                except services.Conflict:
                    return "blocked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(acquire, [self.owner, self.editor]))
        self.assertEqual(sorted(result), ["blocked", "won"])

    @skipIf(
        connection.vendor == "sqlite",
        "Real concurrent saves are exercised on Oracle/PostgreSQL",
    )
    def test_real_simultaneous_different_fields_preserve_both_changes(self):
        a = self.acquire(self.owner)
        b = self.acquire(self.editor, "amount")
        barrier = threading.Barrier(2)

        def save(args):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return self.save(*args)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(
                pool.map(
                    save,
                    [
                        (self.owner, a, "parallel", "purpose"),
                        (self.editor, b, "100", "amount"),
                    ],
                )
            )
        self.record.document.refresh_from_db()
        self.assertEqual(self.record.document.revision, 3)
        self.assertEqual(self.record.cells.get(key="purpose").value, "parallel")
        self.assertEqual(self.record.cells.get(key="amount").value, "100")

    def test_backup_restore_includes_forms_dxl_attachments_and_clears_leases(self):
        from .management.commands.seed_forms import EXAMPLES

        template = FormTemplate.objects.create(
            name="製程異常通報",
            definition={"fields": EXAMPLES["製程異常通報"]},
        )
        dynamic = services.create_record(
            self.owner,
            template,
            "Dynamic",
            self.group,
            values={"impact": "設備\n人員", "stopped": "是", "minutes": "10"},
        )
        self.save(self.owner, self.acquire(self.owner), "restorable")
        item = previews.attach(self.record, self.owner, b"%PDF-test", "example.pdf")
        self.acquire(self.editor, "amount")
        name = maintenance.create_backup()
        maintenance.validate_backup(name)
        with self.assertRaises(ValueError):
            maintenance.restore_backup(name)
        self.record.cells.update(lock_until=timezone.now() - timedelta(seconds=1))
        maintenance.restore_backup(name)
        restored_dynamic = FormRecord.objects.get(pk=dynamic.pk)
        self.assertEqual(restored_dynamic.template.definition, template.definition)
        restored_values = dict(restored_dynamic.cells.values_list("key", "value"))
        self.assertEqual(restored_values["impact"], "設備\n人員")
        self.assertIn(
            "minutes",
            services.active_fields(restored_dynamic.definition, restored_values),
        )
        record = FormRecord.objects.get(pk=self.record.pk)
        self.assertEqual(record.cells.get(key="purpose").value, "restorable")
        self.assertFalse(record.cells.exclude(lock_token=None).exists())
        previous = ""
        for event in record.events.all():
            self.assertEqual(event.previous_hash, previous)
            self.assertEqual(event.digest, services.event_digest(event))
            previous = event.digest
        restored = record.attachments.get(pk=item.pk)
        with restored.original.open("rb") as source:
            self.assertEqual(source.read(), b"%PDF-test")
        self.assertTrue(BackupArchive.objects.filter(reason="pre-restore").exists())
        maintenance.verify_archives()
