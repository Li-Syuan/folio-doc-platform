from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from documents.models import Grant, MaintenanceJob

from . import routing, services
from .models import FormRecord
from .test_routing import fixture
from .tests import OPTIONS, Helpers, setup


@override_settings(**OPTIONS)
class OperationsTests(Helpers, TestCase):
    def setUp(self):
        fixture(self)
        self.client.force_login(self.admin)
        self.url = reverse("operations")
        self.action = reverse("ops-action", args=[self.record.pk])

    def submit(self):
        services.transition(
            self.owner, self.record.pk, "submit", self.record.document.revision
        )

    def rows(self, tab, **filters):
        response = self.client.get(self.url, {"tab": tab, **filters})
        self.assertEqual(response.status_code, 200)
        return list(response.context["page"])

    def test_superuser_only_post_only_csrf_and_bad_input(self):
        self.assertContains(self.client.get("/admin/"), "營運中心")
        self.assertEqual(self.client.get(self.action).status_code, 405)
        self.assertEqual(
            self.client.post(
                self.action, {"action": "release", "target": "-1"}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(self.url, {"tab": "events", "record": "bad"}).status_code,
            404,
        )
        self.assertEqual(self.client.get(self.url, {"tab": "sql"}).status_code, 404)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.admin)
        self.assertEqual(browser.post(self.action).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.editor.is_staff = True
        self.editor.save()
        for user in (self.editor, self.owner):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.post(self.action).status_code, 403)
            self.assertNotContains(self.client.get("/forms/"), "營運中心")

    def test_current_parallel_stage_filters_permission_loss_and_restore(self):
        self.submit()
        self.assertEqual(len(self.rows("tasks")), 2)
        self.assertEqual(self.rows("tasks", q="boss"), [])
        self.assertEqual(self.rows("tasks", department="other"), [])
        self.assertEqual(
            len(self.rows("tasks", department=self.group.name, q="品保")), 2
        )
        self.reviewer.groups.clear()
        self.editor.is_active = False
        self.editor.save()
        self.assertEqual(len(self.rows("blocked")), 2)
        Grant.objects.create(document=self.record.document, user=self.reviewer)
        self.assertEqual([s.reviewer for s in self.rows("blocked")], [self.editor])
        self.editor.is_active = True
        self.editor.save()
        self.assertFalse(self.rows("blocked"))
        for user in (self.editor, self.reviewer):
            self.record.document.refresh_from_db()
            services.transition(
                user, self.record.pk, "approve", self.record.document.revision
            )
        self.assertEqual([s.reviewer for s in self.rows("tasks")], [self.boss])

    def test_shared_cooldown_and_single_recipient(self):
        self.submit()
        first, second, later = list(self.record.approvals.all())

        def remind(step):
            return self.client.post(
                self.action, {"action": "remind", "target": step.pk}, follow=True
            )

        self.assertContains(remind(first), "未執行操作")
        past = timezone.now() - timedelta(minutes=1)
        self.record.approvals.all().update(remind_at=past, due_at=past)
        self.assertEqual(len(self.rows("late")), 2)
        self.assertContains(remind(later), "未執行操作")
        self.assertContains(remind(first), "已更新該筆待簽")
        self.assertContains(remind(first), "未執行操作")
        self.assertEqual(routing.remind_one(self.record.pk, timezone.now()), 1)
        self.assertEqual(
            list(self.record.approvals.values_list("reminders", flat=True)), [1, 1, 0]
        )
        self.assertEqual(
            list(
                self.record.events.filter(action="approval_reminder").values_list(
                    "actor", flat=True
                )
            ),
            [self.admin.username, "system"],
        )
        self.assertEqual(routing.inbox(second.reviewer)[0].reminders, 1)

    def test_release_one_lease_reject_old_page_and_protect_secrets(self):
        old = self.acquire(self.owner, "price")
        item = self.rows("locks")[0]
        post = {
            "action": "release",
            "target": item.pk,
            "confirmation": item.confirmation,
        }
        self.save(self.owner, old, "99888777", "price")
        new = self.acquire(self.owner, "price")
        self.acquire(self.owner, "qty")
        response = self.client.post(self.action, post, follow=True)
        self.assertContains(response, "未執行操作")
        self.assertNotContains(response, new["token"])
        self.assertNotContains(response, "99888777")
        self.assertNotContains(response, self.clients[self.owner.pk])
        post["confirmation"] = self.rows("locks", q="price")[0].confirmation
        self.assertContains(self.client.post(self.action, post, follow=True), "已解除")
        self.assertEqual([row.key for row in self.rows("locks")], ["qty"])
        with self.assertRaises(services.Conflict):
            self.save(self.owner, new, "999", "price")
        self.assertEqual(self.record.events.last().action, "cell_revoked")
        self.assertEqual(self.record.cells.get(key="price").value, "99888777")
        self.assertNotContains(self.client.get(self.url, {"tab": "events"}), "99888777")
        self.record.cells.all().update(
            last_activity=timezone.now() - timedelta(minutes=31)
        )
        self.assertFalse(self.rows("locks"))

    def test_audit_integrity_and_scope(self):
        self.submit()
        params = {"tab": "events", "record": self.record.pk, "verify": "1"}
        self.assertContains(self.client.get(self.url, params), "雜湊鏈一致")
        self.record.events.filter(pk=self.record.events.first().pk).update(
            actor="modified"
        )
        self.assertContains(self.client.get(self.url, params), "內容或前後順序不一致")
        self.assertEqual(len(self.rows("events", q="modified")), 1)
        doc = self.record.document
        doc.expires_at = timezone.now() - timedelta(seconds=2)
        doc.save()
        self.assertEqual(self.client.get(self.url, params).status_code, 404)
        self.assertEqual(
            self.client.post(
                self.action, {"action": "remind", "target": 1}
            ).status_code,
            403,
        )
        self.assertFalse(self.rows("tasks"))
        self.assertNotIn(self.record.pk, [row.record_id for row in self.rows("events")])

    def test_record_search_pagination_and_maintenance(self):
        self.assertEqual(self.rows("records", q="採購", status="draft"), [self.record])
        self.assertFalse(self.rows("records", status="approved"))
        for i in range(20):
            services.record_event(self.record, self.admin, "quality_check")
        self.assertTrue(self.rows("events", page="2"))
        self.assertEqual(FormRecord.objects.count(), 2)
        MaintenanceJob.objects.create(
            kind="backup", status="success", finished_at=timezone.now()
        )
        MaintenanceJob.objects.create(
            kind="backup", status="failed", result="private job log"
        )
        with TemporaryDirectory() as path, self.settings(MAINTENANCE_ROOT=Path(path)):
            self.assertContains(self.client.get(self.url), "尚無心跳")
            (Path(path) / "heartbeat").touch()
            response = self.client.get(self.url)
            self.assertContains(response, "排程運作中")
            self.assertContains(response, "最近一次失敗")
            self.assertNotContains(response, "private job log")


@override_settings(**OPTIONS)
class SequentialTests(Helpers, TestCase):
    def test_legacy_pending_is_sequential(self):
        setup(self)
        self.save(self.owner, self.acquire(self.owner), "ready")
        services.transition(self.owner, self.record.pk, "submit", 2)
        self.client.force_login(User.objects.create_superuser("ops"))
        response = self.client.get(reverse("operations"))
        self.assertEqual(
            [row.reviewer for row in response.context["page"]], [self.editor]
        )
