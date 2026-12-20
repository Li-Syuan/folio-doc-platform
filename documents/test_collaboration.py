import io
import json
from unittest.mock import patch, MagicMock
import jwt
from django.core import signing
from . import tests as base_tests
from django.test import TestCase, override_settings
import tempfile
from .models import Document, Grant
from .services import save_version
from django.db import transaction


@override_settings(
    MEDIA_ROOT=tempfile.mkdtemp(),
    MAINTENANCE_ROOT=tempfile.mkdtemp(),
    OFFICE_SECRET="test-only-secret-at-least-32-characters",
)
class CollaborationTests(TestCase):
    setUp = base_tests.PlatformTests.setUp
    callback_url = base_tests.PlatformTests.callback_url

    def send_callback(self, payload):
        token = jwt.encode(
            payload, "test-only-secret-at-least-32-characters", algorithm="HS256"
        )
        return self.client.post(
            self.callback_url(),
            data=json.dumps({"token": token}),
            content_type="application/json",
        )

    def test_presence_callbacks(self):
        result = self.send_callback(
            {
                "key": str(self.doc.office_key),
                "status": 1,
                "users": [str(self.owner.pk), str(self.reader.pk)],
            }
        )
        self.assertEqual(result.json(), {"error": 0})
        self.doc.refresh_from_db()
        self.assertTrue(self.doc.office_busy)
        self.assertEqual(len(self.doc.office_users), 2)
        self.client.force_login(self.reader)
        self.assertEqual(
            len(
                self.client.get(f"/documents/{self.doc.pk}/office/status/").json()[
                    "users"
                ]
            ),
            2,
        )

    def test_restore_requires_permission_and_preserves_history(self):
        with transaction.atomic():
            save_version(self.doc, b"changed", "guide.md", self.owner)
        url = f"/documents/{self.doc.pk}/restore/1/"
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(url, {"revision": 2}).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(url, {"revision": 1}).status_code, 409)
        self.assertEqual(self.client.post(url, {"revision": 2}).status_code, 302)
        self.assertEqual(self.doc.versions.first().text, "approved release checklist")
        self.assertEqual(self.doc.versions.get(number=2).text, "changed")

    def test_active_session_blocks_replacement_and_restore(self):
        self.doc.office_busy = True
        self.doc.save()
        self.client.force_login(self.owner)
        for endpoint in ("restore/1/", "update/"):
            self.assertEqual(
                self.client.post(
                    f"/documents/{self.doc.pk}/{endpoint}",
                    {"revision": 1, "text": "bad"},
                ).status_code,
                409,
            )

    @patch("documents.office.command")
    def test_drop_authorization_and_save_before_drop(self, command):
        self.doc.office_users = [str(self.reader.pk)]
        self.doc.save()
        command.return_value = {"error": 0}
        url = f"/documents/{self.doc.pk}/office/drop/"
        self.client.force_login(self.reader)
        self.assertEqual(
            self.client.post(url, {"user": self.reader.pk}).status_code, 403
        )
        command.assert_not_called()
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(url, {"user": self.reader.pk}).status_code, 200
        )
        self.assertEqual(
            [c.args[1] for c in command.call_args_list], ["forcesave", "drop"]
        )
        self.assertEqual(command.call_args.kwargs["users"], [str(self.reader.pk)])

    @patch("documents.office.command")
    def test_failed_save_does_not_drop(self, command):
        command.return_value = {"error": 1}
        self.doc.office_users = [str(self.reader.pk)]
        self.doc.save()
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/office/drop/", {"user": self.reader.pk}
            ).status_code,
            503,
        )
        self.assertEqual(command.call_count, 1)

    @patch("documents.office.requests.get")
    def test_real_office_formats_callbacks_are_idempotent(self, get):
        from docx import Document as Word
        from openpyxl import Workbook, load_workbook
        from pptx import Presentation

        formats = []
        word = Word()
        word.add_paragraph("Word edited")
        stream = io.BytesIO()
        word.save(stream)
        formats.append(("docx", stream.getvalue(), "Word edited"))
        book = Workbook()
        book.active["A1"] = "Excel edited"
        book.active["B1"] = "=1+2"
        stream = io.BytesIO()
        book.save(stream)
        formats.append(("xlsx", stream.getvalue(), "Excel edited"))
        ppt = Presentation()
        ppt.slides.add_slide(ppt.slide_layouts[0]).shapes.title.text = "PPT edited"
        stream = io.BytesIO()
        ppt.save(stream)
        formats.append(("pptx", stream.getvalue(), "PPT edited"))
        for ext, data, text in formats:
            with self.subTest(ext=ext):
                doc = Document.objects.create(
                    title=ext,
                    owner=self.owner,
                    department=self.group,
                    office_editors=[str(self.reader.pk)],
                )
                with transaction.atomic():
                    save_version(doc, data, f"test.{ext}", self.owner)
                # A different valid file reaches the real parser and version storage.
                if ext == "docx":
                    word.add_paragraph("second editor")
                    stream = io.BytesIO()
                    word.save(stream)
                elif ext == "xlsx":
                    book.active["A2"] = "second editor"
                    stream = io.BytesIO()
                    book.save(stream)
                else:
                    ppt.slides.add_slide(
                        ppt.slide_layouts[0]
                    ).shapes.title.text = "second editor"
                    stream = io.BytesIO()
                    ppt.save(stream)
                response = MagicMock()
                response.__enter__.return_value = response
                response.status_code = 200
                response.iter_content.side_effect = lambda n: [stream.getvalue()]
                get.return_value = response
                scope = {"doc": str(doc.pk), "key": str(doc.office_key)}
                from .office import callback

                payload = {
                    "key": str(doc.office_key),
                    "status": 6,
                    "users": [str(self.reader.pk)],
                    "url": f"http://onlyoffice/cache/test.{ext}",
                }
                callback(scope, payload)
                callback(scope, payload)
                doc.refresh_from_db()
                self.assertEqual(doc.revision, 2)
                latest = doc.versions.first()
                self.assertIn("second editor", latest.text)
                self.assertEqual(latest.author, self.reader)
                self.assertIsNotNone(doc.office_saved_at)
                payload["status"] = 2
                callback(scope, payload)
                callback(scope, payload)
                doc.refresh_from_db()
                self.assertEqual(doc.revision, 2)
                self.assertFalse(doc.office_busy)
                if ext == "xlsx":
                    with latest.file.open("rb") as file:
                        self.assertEqual(load_workbook(file).active["B1"].value, "=1+2")

    def test_unsigned_callback_cannot_change_status(self):
        self.client.post(
            self.callback_url(),
            data=json.dumps({"token": "bad"}),
            content_type="application/json",
        )
        self.doc.refresh_from_db()
        self.assertEqual(self.doc.office_error, "")

    @patch("documents.office.command")
    def test_revoking_edit_disconnects_existing_editor(self, command):
        command.return_value = {"error": 0}
        Grant.objects.create(document=self.doc, user=self.reader, edit=True)
        self.doc.office_users = [str(self.reader.pk)]
        self.doc.save()
        self.client.force_login(self.owner)
        result = self.client.post(
            f"/documents/{self.doc.pk}/grant/", {"user": self.reader.pk}
        )
        self.assertEqual(result.status_code, 302)
        self.assertEqual(
            [c.args[1] for c in command.call_args_list], ["forcesave", "drop"]
        )
        self.assertFalse(Grant.objects.get(document=self.doc, user=self.reader).edit)

    def test_error_callback_is_visible_without_new_version(self):
        result = self.send_callback({"key": str(self.doc.office_key), "status": 7})
        self.assertEqual(result.json(), {"error": 0})
        self.doc.refresh_from_db()
        self.assertTrue(self.doc.office_error)
        self.assertEqual(self.doc.revision, 1)

    def test_document_server_command_token_cannot_fetch_original(self):
        ticket = signing.dumps(
            {"doc": str(self.doc.pk), "version": 1, "user": self.reader.pk},
            salt="office-file",
        )
        token = jwt.encode(
            {"url": f"http://web:8000/office/file/{ticket}/", "operation": "command"},
            "test-only-secret-at-least-32-characters",
            algorithm="HS256",
        )
        self.assertEqual(
            self.client.get(
                f"/office/file/{ticket}/", HTTP_AUTHORIZATION=f"Bearer {token}"
            ).status_code,
            403,
        )
