import json
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from unittest import skipIf
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from documents import maintenance
from documents.models import MaintenancePolicy

from . import routing, rules, services
from .models import Delegation, FormRecord, FormTemplate
from .tests import OPTIONS, Helpers, setup


def fixture(case):
    setup(case)
    case.boss = User.objects.create_user("boss")
    case.agent = User.objects.create_user("agent")
    case.admin = User.objects.create_superuser("flowadmin")
    case.group.user_set.add(case.boss, case.agent)
    case.config = {
        "fields": [
            {"key": "price", "type": "number", "label": "單價", "required": True},
            {"key": "qty", "type": "number", "label": "數量", "required": True},
            {
                "key": "total",
                "type": "number",
                "label": "總價",
                "formula": "price * qty",
                "required": True,
            },
            {
                "key": "tax",
                "type": "number",
                "label": "稅額",
                "formula": "(total * 0.05)",
            },
        ],
        "stages": [
            {
                "name": "品保會簽",
                "reviewers": [case.editor.pk, case.reviewer.pk],
                "minutes": 60,
                "repeat": 15,
            },
            {
                "name": "處長",
                "reviewers": [case.boss.pk],
                "minutes": 30,
                "when": {"key": "total", "op": "gt", "value": "500000"},
            },
        ],
    }
    case.flow = FormTemplate.objects.create(name="採購會簽", definition=case.config)
    case.record = services.create_record(
        case.owner,
        case.flow,
        "test",
        case.group,
        values={"price": "250000", "qty": "3", "total": "1"},
    )
    case.url = f"/forms/{case.record.pk}/"


@override_settings(**OPTIONS)
class FlowTests(Helpers, TestCase):
    def setUp(self):
        fixture(self)

    def act(self, user, action="approve", note="", **kw):
        self.record.document.refresh_from_db()
        return services.transition(
            user, self.record.pk, action, self.record.document.revision, note, **kw
        )

    def submit(self):
        return self.act(self.owner, "submit")

    def appoint(self, agent=None):
        now = timezone.now()
        return Delegation.objects.create(
            principal=self.editor,
            agent=agent or self.agent,
            starts=now - timedelta(hours=1),
            ends=now + timedelta(hours=1),
        )

    def test_formula_threshold_and_second_stage_only_after_all_sign(self):
        self.assertEqual(self.record.cells.get(key="total").value, "750000")
        self.assertEqual(self.record.cells.get(key="tax").value, "37500")
        with self.assertRaises(PermissionDenied):
            self.acquire(self.owner, "total")
        self.submit()
        self.assertEqual(len(routing.inbox(self.editor)), 1)
        self.assertFalse(routing.inbox(self.boss))
        self.assertIsNone(self.record.approvals.last().due_at)
        self.act(self.reviewer)
        with self.assertRaises(PermissionDenied):
            self.act(self.boss)
        with self.assertRaises(PermissionDenied):
            self.act(self.reviewer)
        self.act(self.editor)
        self.assertIsNotNone(self.record.approvals.last().due_at)
        self.assertEqual(self.act(self.boss).status, "approved")
        self.assertFalse(routing.inbox(self.boss))

    def test_conditional_stage_and_reroute(self):
        self.submit()
        self.act(self.editor)
        self.save(self.owner, self.acquire(self.owner, "qty"), "2", "qty")
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, "draft")
        self.assertFalse(self.record.approvals.exists())
        self.assertEqual(self.record.cells.get(key="total").value, "500000")
        self.submit()
        self.assertEqual(self.record.approvals.count(), 2)
        self.act(self.reviewer)
        self.assertEqual(self.act(self.editor).status, "approved")

    def test_rejection_and_stale_task(self):
        self.submit()
        task = self.record.approvals.first().pk
        self.assertEqual(self.act(self.editor, "reject", "補充").status, "rejected")
        self.assertFalse(routing.inbox(self.reviewer))
        self.submit()
        with self.assertRaises(services.Conflict):
            self.act(self.editor, step_id=task)
        self.assertFalse(self.record.approvals.filter(status="approved").exists())

    def test_invalid_routes_and_formulas(self):
        for expr in (
            "price ** 2",
            "total+1",
            "tax+1",
            "price / 0",
            "price.toString()",
            "max(qty,1)",
            "2 // 1",
            "qty[1]",
            "1e999",
            "1+",
        ):
            with self.subTest(expr=expr), self.assertRaises(ValidationError):
                rules.calculate(expr, {"price", "qty"}, {})
        self.assertEqual(rules.calculate("1/3", set(), {}), "0.333333")
        self.assertEqual(rules.calculate("0.1+0.2", set(), {}), "0.3")
        for override in (
            {"minutes": -1},
            {"reviewers": []},
            {"reviewers": [self.boss.pk]},
            {"when": {"key": "qty", "op": "gt", "value": "0"}},
            {"reviewers": [999999]},
        ):
            definition = deepcopy(self.config)
            definition["stages"][0].update(override)
            with self.assertRaises(ValidationError):
                services.validate_definition(definition, publishing=True)

    def test_zero_denominator_rolls_back(self):
        config = deepcopy(self.config)
        config["fields"][2]["formula"] = "price / qty"
        self.flow.definition = config
        self.record = services.create_record(
            self.owner,
            self.flow,
            "division",
            self.group,
            values={"price": "1", "qty": "2"},
        )
        lease = self.acquire(self.owner, "qty")
        with self.assertRaisesMessage(ValidationError, "除以零"):
            self.save(self.owner, lease, "0", "qty")
        self.assertEqual(self.record.cells.get(key="qty").value, "2")
        self.save(self.owner, lease, "4", "qty")
        self.assertEqual(self.record.cells.get(key="total").value, "0.25")

    def test_delegation_permissions_and_audited_decision(self):
        self.submit()
        self.appoint(self.outsider)
        self.assertFalse(routing.inbox(self.outsider))
        with self.assertRaises(PermissionDenied):
            self.act(self.outsider)
        self.appoint(self.owner)
        with self.assertRaises(PermissionDenied):
            self.act(self.owner)
        self.appoint(self.boss)
        with self.assertRaises(PermissionDenied):
            self.act(self.boss)
        row = self.appoint()
        self.assertEqual(routing.inbox(self.agent)[0].reviewer, self.editor)
        with (
            patch("django.utils.timezone.now", return_value=row.ends),
            self.assertRaises(PermissionDenied),
        ):
            self.act(self.agent)
        self.act(self.agent)
        step = self.record.approvals.first()
        self.assertEqual(step.acted_by, self.agent)
        self.assertTrue(self.record.events.last().detail["delegated"])
        with self.assertRaises(PermissionDenied):
            self.act(self.editor)

    def test_delegation_admin_revocation_overlap_scope(self):
        self.submit()
        path = "/forms/delegations/"
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(path).status_code, 403)
        self.client.force_login(self.admin)
        start = timezone.localtime() - timedelta(minutes=1)
        data = {
            "principal": self.editor.pk,
            "agent": self.agent.pk,
            "starts": start.strftime("%Y-%m-%dT%H:%M"),
            "ends": (start + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
            "template": self.template.name,
        }
        self.assertRedirects(self.client.post(path, data), path)
        self.assertFalse(routing.inbox(self.agent))
        self.assertContains(self.client.post(path, data), "已重疊")
        self.assertRedirects(
            self.client.post(path, {"revoke": Delegation.objects.get().pk}), path
        )
        data["template"] = ""
        self.assertRedirects(self.client.post(path, data), path)
        self.assertTrue(routing.inbox(self.agent))
        self.assertContains(
            self.client.post(path, dict(data, template=self.flow.name)), "已重疊"
        )
        self.client.post(path, {"revoke": Delegation.objects.get(revoked=False).pk})
        with self.assertRaises(PermissionDenied):
            self.act(self.agent)

    def test_scheduler_repeat_and_stop(self):
        self.submit()
        MaintenancePolicy.objects.create(backup_enabled=False, cleanup_enabled=False)
        first = self.record.approvals.first()
        self.assertEqual(routing.send_reminders(), 0)
        with patch("django.utils.timezone.now", return_value=first.due_at):
            maintenance.run_tick()
            maintenance.run_tick()
            self.assertEqual(
                self.record.events.filter(action="approval_reminder").count(), 2
            )
            self.client.force_login(self.reviewer)
            task = self.client.get("/forms/tasks/").json()["tasks"][0]
            self.assertEqual(task["reminders"], 1)
            self.assertTrue(task["overdue"])
            self.act(self.editor)
        with patch(
            "django.utils.timezone.now",
            return_value=first.due_at + timedelta(minutes=15),
        ):
            self.assertEqual(routing.send_reminders(), 1)
            self.act(self.reviewer)
        with patch(
            "django.utils.timezone.now", return_value=first.due_at + timedelta(days=1)
        ):
            self.assertEqual(routing.send_reminders(), 1)
            self.assertEqual(routing.send_reminders(), 0)
            self.act(self.boss)
            self.assertEqual(routing.send_reminders(), 0)

    def test_publication_simulation_and_no_override(self):
        self.client.force_login(self.admin)
        page = self.client.get("/admin/")
        self.assertContains(page, "表單與簽核管理")
        self.assertContains(page, "/forms/delegations/")
        sim = self.client.post(
            "/forms/simulate/",
            {"definition": self.config, "values": {"price": "1000", "qty": "501"}},
            content_type="application/json",
        )
        self.assertEqual(sim.json()["calculated"]["total"], "501000")
        self.assertIn("處長", sim.json()["message"])
        self.assertRedirects(
            self.client.post(
                "/forms/templates/new/",
                {"name": "新採購", "definition": json.dumps(self.config)},
            ),
            "/forms/",
        )
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.post(
                "/forms/simulate/", {}, content_type="application/json"
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                self.url + "participants/", {"reviewers": self.agent.pk}
            ).status_code,
            400,
        )
        path = f"/forms/new/{self.flow.pk}/"
        params = {"department": self.group.pk, "title": "PO"}
        self.assertContains(
            self.client.post(path, dict(params, reviewers=self.agent.pk)),
            "不可自行更改",
        )
        self.assertEqual(self.client.post(path, params).status_code, 302)
        self.submit()
        self.client.force_login(self.reviewer)
        self.assertTrue(self.client.get(self.url + "state/").json()["can_decide"])

    def test_approved_source_only_same_group_and_audit(self):
        self.submit()
        self.client.force_login(self.owner)
        lookup = {
            "template": str(self.flow.pk),
            "pairs": [{"from": "total", "to": "amount"}],
        }
        config = deepcopy(self.template.definition)
        config["lookup"] = lookup
        target = FormTemplate.objects.create(name="付款", definition=config)
        path = f"/forms/new/{target.pk}/"
        data = {
            "source": str(self.record.pk),
            "title": "invoice",
            "department": self.group.pk,
            "reviewers": self.reviewer.pk,
        }
        self.assertContains(self.client.post(path, data), "已核准且有權閱讀")
        self.act(self.editor)
        self.act(self.reviewer)
        self.act(self.boss)
        with self.assertRaises(ValidationError):
            rules.import_values(self.outsider, lookup, self.record.pk, self.group)
        with self.assertRaises(ValidationError):
            rules.import_values(
                self.owner, lookup, self.record.pk, Group.objects.create(name="other")
            )
        self.assertEqual(self.client.post(path, data).status_code, 302)
        invoice = FormRecord.objects.get(template=target)
        self.assertEqual(invoice.cells.get(key="amount").value, "750000")
        self.assertEqual(
            invoice.events.get(action="fields_imported").detail["source"],
            str(self.record.pk),
        )
        self.act(self.owner, "reopen")
        self.assertNotContains(self.client.get(path), str(self.record.pk))
        self.assertEqual(invoice.cells.get(key="amount").value, "750000")

    def test_task_api_rejects_stale_or_missing_identity(self):
        self.submit()
        self.client.force_login(self.editor)
        sign = {"revision": 1, "action": "approve"}
        endpoint = self.url + "transition/"
        state = self.client.get(self.url + "state/").json()
        self.assertFalse(
            next(c["can_edit"] for c in state["cells"] if c["key"] == "total")
        )
        for data in [sign, dict(sign, task=999999)]:
            self.assertEqual(
                self.client.post(
                    endpoint, data, content_type="application/json"
                ).status_code,
                409,
            )
        self.assertEqual(
            self.client.post(
                endpoint,
                dict(sign, task=state["task"]),
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertFalse(self.client.get("/forms/tasks/").json()["tasks"])

    def test_expired_document_no_reminders_or_tasks(self):
        self.submit()
        due = self.record.approvals.first().due_at
        self.record.document.expires_at = due
        self.record.document.save()
        with patch("django.utils.timezone.now", return_value=due):
            self.assertEqual(routing.send_reminders(), 0)
            self.assertFalse(routing.inbox(self.reviewer))
            with self.assertRaises(PermissionDenied):
                self.act(self.reviewer)

    def test_missing_condition_input_cannot_skip_gate(self):
        self.save(self.owner, self.acquire(self.owner, "qty"), "", "qty")
        self.assertEqual(self.record.cells.get(key="total").value, "")
        self.assertEqual(self.record.cells.get(key="tax").value, "")
        with self.assertRaises(ValidationError):
            self.submit()

    def test_conditional_selection_and_invalid_mappings(self):
        active = {"choice": {"type": "multi", "label": "檢查"}}
        stage = {"when": {"key": "choice", "value": "C", "op": "eq"}}
        self.assertTrue(rules.matches(stage, active, {"choice": "A\nC"}))
        self.assertFalse(rules.matches(stage, {}, {"choice": "C"}))
        with self.assertRaises(ValidationError):
            rules.matches(stage, active, {"choice": ""})
        for pair in [
            {"from": "price", "to": "total"},
            {"from": "missing", "to": "price"},
        ]:
            definition = dict(
                self.config, lookup={"template": str(self.flow.pk), "pairs": [pair]}
            )
            with self.assertRaises(ValidationError):
                services.validate_definition(definition)


@override_settings(**OPTIONS)
class ParallelTests(TransactionTestCase):
    def setUp(self):
        fixture(self)
        services.transition(self.owner, self.record.pk, "submit", 1)

    @skipIf(connection.vendor == "sqlite", "Needs real row locks")
    def test_simultaneous_signatures(self):
        gate = threading.Barrier(2)

        def sign(user):
            close_old_connections()
            try:
                gate.wait(timeout=10)
                services.transition(user, self.record.pk, "approve", 1)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(sign, [self.editor, self.reviewer]))
        self.assertEqual(self.record.approvals.filter(status="approved").count(), 2)
        self.assertEqual(len(routing.inbox(self.boss)), 1)

    def test_backup_restore_pending_parallel_stage_and_delegation(self):
        now = timezone.now()
        Delegation.objects.create(
            principal=self.reviewer,
            agent=self.agent,
            starts=now - timedelta(minutes=1),
            ends=now + timedelta(hours=1),
        )
        services.transition(self.editor, self.record.pk, "approve", 1)
        archive = maintenance.create_backup()
        maintenance.restore_backup(archive)
        self.assertEqual(self.record.approvals.first().acted_by, self.editor)
        self.assertEqual(routing.inbox(self.agent)[0].stage, 1)
        services.transition(self.agent, self.record.pk, "approve", 1)
        self.assertEqual(len(routing.inbox(self.boss)), 1)
