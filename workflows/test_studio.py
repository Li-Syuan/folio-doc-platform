import json

from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings

from documents import maintenance
from documents.models import Grant

from . import previews, services
from .models import FormRecord, FormTemplate
from .tests import OPTIONS, Helpers, setup


@override_settings(**OPTIONS)
class StudioTests(Helpers, TestCase):
    def setUp(self):
        setup(self)
        self.owner.user_permissions.add(
            Permission.objects.get(codename="add_formtemplate")
        )
        self.client.force_login(self.owner)
        call_command("seed_forms")
        self.example = FormTemplate.objects.get(name="製程異常通報")
        self.design = f"/forms/templates/{self.example.pk}/"
        self.record = services.create_record(
            self.owner,
            self.example,
            "test",
            self.group,
            values={
                "line": "A",
                "occurred": "2026-01-20",
                "description": "test",
                "stopped": "否",
            },
            reviewers=[self.reviewer],
        )
        Grant.objects.create(document=self.record.document, user=self.editor, edit=True)
        self.url = f"/forms/{self.record.pk}/"

    def change(self, key, value):
        self.save(self.owner, self.acquire(self.owner, key), value, key)

    def transition(self, action):
        self.record.document.refresh_from_db()
        user = self.owner if action == "submit" else self.reviewer
        return services.transition(
            user, self.record.pk, action, self.record.document.revision
        )

    def test_versioned_publication_and_stale_designer(self):
        self.assertContains(self.client.get(self.design), "即時試填")
        post = {
            "name": self.example.name,
            "base": self.example.pk,
            "definition": json.dumps(self.template.definition),
        }
        self.assertRedirects(self.client.post(self.design, post), "/forms/")
        self.assertEqual(self.client.post(self.design, post).status_code, 409)
        self.assertEqual(
            self.client.post("/forms/templates/new/", post).status_code, 409
        )
        newest = FormTemplate.objects.get(name=self.example.name, version=2)
        self.assertContains(self.client.get("/forms/"), f"/forms/new/{newest.pk}/")
        self.assertEqual(
            self.client.get(f"/forms/new/{self.example.pk}/").status_code, 409
        )
        self.assertContains(self.client.get(self.url), "停線分鐘數")
        self.assertContains(self.client.get(self.design), "發布 v3")
        self.record.refresh_from_db()
        self.assertEqual(self.record.definition, self.example.definition)
        self.assertEqual(self.record.template.version, 1)
        call_command("seed_forms")
        self.assertEqual(FormTemplate.objects.filter(name=self.example.name).count(), 2)

    def test_designer_permission_and_view_only(self):
        self.client.force_login(self.reviewer)
        self.assertNotContains(self.client.get("/forms/"), "設計表單")
        for path in (self.design, "/forms/templates/new/"):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.assertEqual(self.client.post(path, {}).status_code, 403)
        self.assertFalse(
            any(
                c["can_edit"]
                for c in self.client.get(self.url + "state/").json()["cells"]
            )
        )
        self.assertEqual(
            self.client.post(
                self.url + "cells/line/",
                {"action": "acquire"},
                content_type="application/json",
            ).status_code,
            403,
        )

    def test_bad_conditions_and_options(self):
        fields = self.example.definition["fields"]
        for bad in [
            None,
            [None],
            [fields[3], fields[2]],
            [dict(fields[2], options=["a", "a"])],
            [dict(fields[2], options=["a\nb"])],
            [dict(fields[2], required="yes")],
            [fields[2], dict(fields[3], when={"key": "stopped", "value": "unknown"})],
        ]:
            with self.subTest(bad=bad):
                self.assertEqual(
                    self.client.post(
                        "/forms/templates/new/",
                        {"name": "bad", "definition": json.dumps({"fields": bad})},
                    ).status_code,
                    400,
                )

    def test_multi_and_nested_conditions(self):
        field = {
            "type": "multi",
            "key": "x",
            "options": ["A", "B"],
            "label": "x",
            "required": True,
        }
        for value in ["A\nA", "C", "A\n", "", ["A"]]:
            with self.assertRaises(ValidationError):
                services.validate_value(field, value, True)
        definition = {
            "fields": [
                field,
                dict(field, key="y", when={"key": "x", "value": "A"}),
                dict(field, key="z", when={"key": "y", "value": "B"}),
            ]
        }
        services.validate_definition(definition)
        self.assertEqual(
            list(services.active_fields(definition, {"x": "B", "y": "B"})), ["x"]
        )
        self.assertEqual(
            list(services.active_fields(definition, {"x": "B\nA", "y": "B"})),
            ["x", "y", "z"],
        )
        self.change("impact", "設備\n品質")
        self.assertEqual(self.record.cells.get(key="impact").value, "設備\n品質")

    def test_hidden_values_and_foreign_lease(self):
        with self.assertRaises(PermissionDenied):
            self.acquire(self.owner, "minutes")
        self.change("stopped", "是")
        other = self.acquire(self.editor, "minutes")
        lease = self.acquire(self.owner, "stopped")
        with self.assertRaises(services.Conflict):
            self.save(self.owner, lease, "否", "stopped")
        self.save(self.editor, other, "15", "minutes")
        self.save(self.owner, lease, "否", "stopped")
        hidden = next(
            c
            for c in self.client.get(self.url + "state/").json()["cells"]
            if c["key"] == "minutes"
        )
        self.assertFalse(hidden["visible"] or hidden["can_edit"] or hidden["value"])
        self.change("stopped", "是")
        self.assertEqual(self.record.cells.get(key="minutes").value, "15")

    def test_review_revalidates_after_change_and_freezes(self):
        self.change("stopped", "是")
        with self.assertRaisesMessage(ValidationError, "停線分鐘數"):
            self.transition("submit")
        self.change("stopped", "否")
        self.transition("submit")
        self.change("stopped", "是")
        with self.assertRaisesMessage(ValidationError, "停線分鐘數"):
            self.transition("approve")
        self.change("minutes", "15")
        self.assertEqual(self.transition("approve").status, "approved")
        with self.assertRaises(PermissionDenied):
            self.acquire(self.owner, "minutes")

    def test_conditional_attachment_and_reader(self):
        self.record = services.create_record(
            self.owner,
            FormTemplate.objects.get(name="進料檢驗單"),
            "incoming",
            self.group,
            values={
                "supplier": "A",
                "batch": "1",
                "checks": "尺寸",
                "result": "不合格",
                "reason": "test",
            },
            reviewers=[self.reviewer],
        )
        with self.assertRaisesMessage(ValidationError, "需至少一份附件"):
            self.transition("submit")
        file = previews.attach(self.record, self.owner, b"%PDF-test", "file.pdf")
        self.assertEqual(self.transition("submit").status, "review")
        url = f"/attachments/{file.pk}/?info=1"
        self.assertContains(
            self.client.get(f"/forms/{self.record.pk}/"), "選擇唯讀附件"
        )
        self.assertEqual(self.client.get(url).json()["status"], "pending")
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(
            self.client.get(f"/attachments/{file.pk}/original/").status_code, 403
        )

    def test_publish_create_and_backup(self):
        name = "新表單"
        post = {"name": name, "definition": json.dumps(self.example.definition)}
        self.assertRedirects(self.client.post("/forms/templates/new/", post), "/forms/")
        t = FormTemplate.objects.get(name=name)
        response = self.client.post(
            f"/forms/new/{t.pk}/",
            {
                "department": self.group.pk,
                "title": "Demo",
                "reviewers": self.reviewer.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        created = FormRecord.objects.get(template=t)
        self.assertEqual(created.definition, t.definition)
        self.change("impact", "品質\n交期")
        archive = maintenance.create_backup()
        rows = maintenance.validate_backup(archive)
        self.assertTrue(
            any(
                r["model"] == "workflows.formtemplate"
                and r["fields"]["name"] == name
                and r["fields"]["definition"] == self.example.definition
                for r in rows
            )
        )
