import json, tempfile
from unittest.mock import patch, MagicMock
from django.test import TestCase, override_settings
from django.contrib.auth.models import User, Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core import signing
from django.utils import timezone
from datetime import timedelta
from .models import Document
from .services import save_version, retrieve
import jwt


@override_settings(
    MEDIA_ROOT=tempfile.mkdtemp(),
    MAINTENANCE_ROOT=tempfile.mkdtemp(),
    OFFICE_SECRET="test-only-secret-at-least-32-characters",
)
class PlatformTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="Testing-only-123")
        self.reader = User.objects.create_user("reader", password="Testing-only-123")
        self.outsider = User.objects.create_user(
            "outsider", password="Testing-only-123"
        )
        self.group = Group.objects.create(name="研發")
        self.reader.groups.add(self.group)
        self.owner.groups.add(self.group)
        self.doc = Document.objects.create(
            title="Test", owner=self.owner, department=self.group
        )
        save_version(self.doc, b"approved release checklist", "guide.md", self.owner)

    def test_authentication_required(self):
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_reader_cannot_download_or_modify(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(f"/documents/{self.doc.pk}/").status_code, 200)
        self.assertEqual(
            self.client.get(f"/documents/{self.doc.pk}/download/1/").status_code, 403
        )
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/update/", {"revision": 1, "text": "attack"}
            ).status_code,
            403,
        )

    def test_object_access_and_ai_retrieval(self):
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(f"/documents/{self.doc.pk}/").status_code, 403)
        self.assertEqual(retrieve(self.outsider, "release"), [])
        self.assertTrue(retrieve(self.reader, "release"))

    def test_conflict_and_history(self):
        self.client.force_login(self.owner)
        endpoint = f"/documents/{self.doc.pk}/update/"
        self.assertEqual(
            self.client.post(
                endpoint, {"revision": 1, "text": "new release"}
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(
                endpoint, {"revision": 1, "text": "stale write"}
            ).status_code,
            409,
        )
        self.assertEqual(
            self.doc.versions.get(number=1).text, "approved release checklist"
        )
        self.assertEqual(self.doc.versions.count(), 2)

    def test_expiration_revokes_access(self):
        self.doc.expires_at = timezone.now() - timedelta(seconds=1)
        self.doc.save()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(f"/documents/{self.doc.pk}/").status_code, 403)
        self.assertEqual(retrieve(self.owner, "release"), [])

    def test_grants_are_owner_managed(self):
        self.client.force_login(self.reader)
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/grant/",
                {"user": self.outsider.pk, "edit": "on"},
            ).status_code,
            403,
        )
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/grant/",
                {"user": self.outsider.pk, "edit": "on"},
            ).status_code,
            302,
        )
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.post(
                f"/documents/{self.doc.pk}/update/",
                {"revision": 1, "text": "authorized"},
            ).status_code,
            302,
        )

    def test_upload_and_search(self):
        self.client.force_login(self.owner)
        r = self.client.post(
            "/upload/",
            {
                "title": "New guide",
                "department": self.group.pk,
                "file": SimpleUploadedFile("guide.md", b"hello"),
            },
        )
        self.assertEqual(r.status_code, 302)
        self.assertContains(self.client.get("/?q=New"), "New guide")

    def test_csrf_required(self):
        from django.test import Client

        c = Client(enforce_csrf_checks=True)
        c.force_login(self.owner)
        self.assertEqual(
            c.post(
                f"/documents/{self.doc.pk}/update/", {"revision": 1, "text": "bad"}
            ).status_code,
            403,
        )

    def callback_url(self):
        return (
            "/office/callback/"
            + signing.dumps(
                {
                    "doc": str(self.doc.pk),
                    "user": self.owner.pk,
                    "key": str(self.doc.office_key),
                },
                salt="office-callback",
            )
            + "/"
        )

    def test_unsigned_callback_rejected(self):
        self.assertEqual(
            self.client.post(
                self.callback_url(),
                data=json.dumps({"status": 2}),
                content_type="application/json",
            ).status_code,
            400,
        )

    def test_signed_ssrf_callback_rejected(self):
        payload = {
            "key": str(self.doc.office_key),
            "status": 2,
            "url": "http://169.254.169.254/secret",
        }
        token = jwt.encode(
            payload, "test-only-secret-at-least-32-characters", algorithm="HS256"
        )
        self.assertEqual(
            self.client.post(
                self.callback_url(),
                data=json.dumps({"token": token}),
                content_type="application/json",
            ).status_code,
            403,
        )

    @patch("documents.views.requests.get")
    def test_signed_callback_saves_new_version(self, get):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"Office saved content"]
        get.return_value = response
        payload = {
            "key": str(self.doc.office_key),
            "status": 2,
            "url": "http://onlyoffice/cache/output.md",
        }
        token = jwt.encode(
            payload, "test-only-secret-at-least-32-characters", algorithm="HS256"
        )
        r = self.client.post(
            self.callback_url(),
            data=json.dumps({"token": token}),
            content_type="application/json",
        )
        self.assertEqual(r.json(), {"error": 0})
        self.assertEqual(self.doc.versions.first().text, "Office saved content")

    def test_office_file_requires_server_auth(self):
        ticket = signing.dumps(
            {"doc": str(self.doc.pk), "version": 1, "user": self.owner.pk},
            salt="office-file",
        )
        self.assertEqual(self.client.get(f"/office/file/{ticket}/").status_code, 403)

    def test_editor_config_token_cannot_download_private_original(self):
        ticket = signing.dumps(
            {"doc": str(self.doc.pk), "version": 1, "user": self.reader.pk},
            salt="office-file",
        )
        url = f"http://web:8000/office/file/{ticket}/"
        token = jwt.encode(
            {"document": {"url": url, "permissions": {"download": False}}},
            "test-only-secret-at-least-32-characters",
            algorithm="HS256",
        )
        response = self.client.get(
            f"/office/file/{ticket}/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )
        self.assertEqual(response.status_code, 403)

    def test_document_server_scoped_download_token(self):
        ticket = signing.dumps(
            {"doc": str(self.doc.pk), "version": 1, "user": self.reader.pk},
            salt="office-file",
        )
        token = jwt.encode(
            {"payload": {"url": f"http://web:8000/office/file/{ticket}/"}},
            "test-only-secret-at-least-32-characters",
            algorithm="HS256",
        )
        response = self.client.get(
            f"/office/file/{ticket}/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b"".join(response.streaming_content), b"approved release checklist"
        )

    @patch("documents.views.requests.get")
    def test_public_office_url_maps_to_internal_origin(self, get):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"Internal network saved"]
        get.return_value = response
        payload = {
            "key": str(self.doc.office_key),
            "status": 6,
            "url": "http://localhost:8082/cache/output.md?signature=example",
        }
        token = jwt.encode(
            payload, "test-only-secret-at-least-32-characters", algorithm="HS256"
        )
        result = self.client.post(
            self.callback_url(),
            data=json.dumps({"token": token}),
            content_type="application/json",
        )
        self.assertEqual(result.json(), {"error": 0})
        self.assertEqual(
            get.call_args.args[0], "http://onlyoffice/cache/output.md?signature=example"
        )
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
