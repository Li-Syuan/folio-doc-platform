import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from documents import maintenance
from documents.models import Document, Draft, Grant, MaintenancePolicy, Review
from documents.services import save_version

from . import agent_jobs, handover, routing, services
from . import governance as gov
from .models import (
    AgentRequest,
    ControlRevision,
    Delegation,
    Departure,
    FormTemplate,
)
from .test_routing import fixture
from .tests import OPTIONS, Helpers


@override_settings(**OPTIONS)
class ControlTests(Helpers, TestCase):
    def setUp(self):
        fixture(self)
        self.client.force_login(self.admin)
        self.url = reverse("control")
        self.parent = Group.objects.create(name="總部")
        self.unit = str(self.group.pk)

    def post(self, tab, **args):
        return self.client.post(self.url + "?tab=" + tab, args)

    def edit(self, tab, key, **kwargs):
        return self.post(
            tab, action="edit", scope=tab, key=key, base=gov.current(tab)[0], **kwargs
        )

    def role(self, *caps):
        self.assertEqual(
            self.edit(
                "roles", "維護", members=[self.agent.pk], caps=list(caps)
            ).status_code,
            302,
        )

    def submit(self):
        return services.transition(
            self.owner, self.record.pk, "submit", self.record.document.revision
        )

    def test_tabs_csrf_access_and_role_matrix(self):
        self.assertContains(self.client.get("/admin/"), "系統管理")
        for tab in ("org", "roles", "versions", "flows", "transfer", "agents"):
            self.assertContains(self.client.get(self.url, {"tab": tab}), "系統管理")
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.admin)
        self.assertEqual(browser.post(self.url, {}).status_code, 403)
        self.client.force_login(self.agent)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.edit("roles", "錯誤", caps=["release"]).status_code, 400)
        self.assertEqual(
            self.edit("roles", "錯誤", caps=["superuser"]).status_code, 400
        )
        self.role("directory", "design", "ops")
        self.assertContains(self.client.get(self.url, {"tab": "roles"}), "維護")
        self.client.force_login(self.agent)
        self.assertContains(self.client.get(self.url), "組織樹")
        self.assertEqual(self.client.get(self.url, {"tab": "roles"}).status_code, 403)
        self.assertEqual(self.edit("org", self.unit, kind="units").status_code, 403)
        self.assertContains(self.client.get(reverse("form-template")), "route-map")
        self.assertEqual(self.client.get(reverse("operations")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("operations"), {"tab": "events"}).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                reverse("ops-action", args=[self.record.pk]),
                {"action": "release", "target": 1},
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get("/maintenance/").status_code, 403)
        self.client.force_login(self.admin)
        self.role("audit")
        self.client.force_login(self.agent)
        self.assertEqual(self.client.get(reverse("form-template")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("operations"), {"tab": "locks"}).status_code, 403
        )
        self.assertContains(self.client.get(reverse("operations")), "created")
        self.agent.groups.clear()
        self.assertNotContains(self.client.get(reverse("operations")), "created")

    def test_department_tree_and_manager_routing(self):
        self.assertEqual(
            self.edit(
                "org", self.parent.pk, kind="units", manager=self.boss.pk
            ).status_code,
            302,
        )
        self.assertEqual(
            self.edit(
                "org",
                self.unit,
                kind="units",
                parent=self.parent.pk,
                manager=self.editor.pk,
            ).status_code,
            302,
        )
        self.assertEqual(
            self.edit(
                "org", self.parent.pk, kind="units", parent=self.unit
            ).status_code,
            400,
        )
        self.assertEqual(
            self.edit(
                "org", self.owner.pk, kind="posts", unit=self.unit, title="主任"
            ).status_code,
            302,
        )
        self.assertContains(self.client.get(self.url), "主任")
        self.assertEqual(
            self.edit("org", self.unit, kind="units", remove=1).status_code, 400
        )
        config = {
            "fields": [{"key": "reason", "label": "事項"}],
            "stages": [
                {"name": "核對", "reviewers": [self.reviewer.pk], "manager": "unit"},
                {"name": "處長", "reviewers": [], "manager": "parent"},
            ],
        }
        services.validate_definition(config, publishing=True)
        res = self.client.post(
            "/forms/simulate/",
            json.dumps({"values": {}, "definition": config, "department": self.unit}),
            content_type="application/json",
        )
        self.assertIn(self.boss.username, res.json()["message"])
        self.record = services.create_record(
            self.owner,
            FormTemplate.objects.create(name="自動主管", definition=config),
            "調撥",
            self.group,
        )
        self.submit()
        self.assertEqual(
            list(self.record.approvals.values_list("reviewer_id", flat=True)),
            [self.reviewer.pk, self.editor.pk, self.boss.pk],
        )
        self.edit("org", self.unit, kind="units", manager=self.reviewer.pk)
        self.assertEqual(len(routing.inbox(self.editor)), 1)
        with self.assertRaises(ValidationError):
            gov.resolve([(1, config["stages"][0])], self.group.pk)
        with self.assertRaises(ValidationError):
            gov.resolve([(1, config["stages"][1])], self.group.pk)
        config["stages"][0]["manager"] = "invalid"
        with self.assertRaises(ValidationError):
            services.validate_definition(config)

    def test_versions_stale_and_rollback(self):
        self.role("ops")
        self.role("audit")
        row = ControlRevision.objects.get(scope="roles", number=1)
        response = self.client.get(
            self.url, {"tab": "versions", "scope": "roles", "revision": row.pk}
        )
        self.assertContains(response, "預覽差異")
        data = {
            "action": "restore",
            "revision": row.pk,
            "base": 2,
            "proof": response.context["proof"],
        }
        self.assertEqual(self.post("versions", **data).status_code, 302)
        self.assertEqual(gov.current("roles"), (3, row.payload))
        self.assertEqual(self.post("versions", **data).status_code, 400)
        self.assertEqual(
            self.post(
                "roles", action="edit", scope="roles", key="x", base=0
            ).status_code,
            400,
        )
        self.assertEqual(ControlRevision.objects.count(), 4)

    def test_policy_history_and_recovery(self):
        self.client.get("/maintenance/")
        data = {
            "backup_hours": 48,
            "backup_keep": 10,
            "draft_days": 18,
            "backup_enabled": "on",
            "base": 0,
        }
        self.assertEqual(
            self.client.post("/maintenance/policy/", data).status_code, 302
        )
        row = ControlRevision.objects.get(scope="policy", number=0)
        preview = self.client.get(
            self.url, {"tab": "versions", "scope": "policy", "revision": row.pk}
        )
        self.assertEqual(
            self.post(
                "versions",
                action="restore",
                base=1,
                revision=row.pk,
                proof=preview.context["proof"],
            ).status_code,
            302,
        )
        self.assertEqual(MaintenancePolicy.objects.get().draft_days, 7)

    def test_transfer_preview_concurrency_and_history(self):
        self.role("agent")
        self.edit("agents", self.agent.pk, modules=["routing"])
        self.submit()
        now = timezone.now()
        d = Delegation.objects.create(
            principal=self.editor,
            agent=self.agent,
            starts=now,
            ends=now + timedelta(days=1),
        )
        before = handover.transfer(self.admin, self.editor.pk, self.agent.pk)
        self.assertFalse(before["blockers"])
        self.assertTrue(self.editor.is_active)
        self.assertEqual(
            self.post(
                "transfer",
                action="preview",
                former=self.editor.pk,
                successor=self.agent.pk,
            ).status_code,
            200,
        )
        self.assertEqual(
            self.post(
                "transfer",
                action="transfer",
                former=self.editor.pk,
                successor=self.agent.pk,
                proof="bad",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.post(
                "transfer",
                action="transfer",
                former=self.editor.pk,
                successor=self.agent.pk,
                proof=before["token"],
            ).status_code,
            302,
        )
        self.editor.refresh_from_db()
        self.assertFalse(self.editor.is_active)
        self.assertFalse(self.editor.has_usable_password())
        d.refresh_from_db()
        self.assertTrue(d.revoked)
        self.assertFalse(Grant.objects.filter(user=self.editor).exists())
        self.assertEqual(len(routing.inbox(self.agent)), 1)
        self.assertEqual(self.record.events.last().action, "handover")
        self.assertEqual(
            self.record.template.definition["stages"][0]["reviewers"][0], self.editor.pk
        )
        self.assertEqual(
            gov.resolve([(1, self.config["stages"][0])], self.group.pk)[0][1][
                "reviewers"
            ][0],
            self.agent.pk,
        )
        with self.assertRaises(ValidationError):
            handover.transfer(
                self.admin, self.editor.pk, self.agent.pk, before["token"]
            )

    def test_transfer_owner_draft_document_and_legacy_reviewer(self):
        draft = Draft.objects.create(
            owner=self.owner, title="草稿", file="drafts/fixture.txt"
        )
        doc = Document.objects.create(
            owner=self.editor, title="附件審查", department=self.group
        )
        save_version(doc, b"letter", "memo.txt", self.editor, "測試")
        review = Review.objects.create(
            document=doc,
            version=doc.versions.first(),
            submitted_by=self.editor,
            reviewer=self.owner,
        )
        self.record.cells.filter(key="price").update(editors=[self.owner.pk])
        first = handover.transfer(self.admin, self.owner.pk, self.agent.pk)
        self.assertFalse(first["blockers"])
        draft.revision += 1
        draft.save()
        with self.assertRaises(ValidationError):
            handover.transfer(self.admin, self.owner.pk, self.agent.pk, first["token"])
        other = handover.transfer(self.admin, self.owner.pk, self.agent.pk)
        handover.transfer(self.admin, self.owner.pk, self.agent.pk, other["token"])
        for obj in [review, draft, self.record.document]:
            obj.refresh_from_db()
        self.assertEqual(draft.owner, self.agent)
        self.assertEqual(review.reviewer, self.agent)
        self.assertEqual(self.record.document.owner, self.agent)
        self.assertEqual(self.record.cells.get(key="price").editors, [self.agent.pk])

    def test_transfer_reject_conflicts_and_prior_signatures_preserved(self):
        self.submit()
        for target in [self.reviewer, self.owner, self.outsider]:
            preview = handover.transfer(self.admin, self.editor.pk, target.pk)
            self.assertTrue(preview["blockers"])
            with self.assertRaises(ValidationError):
                handover.transfer(
                    self.admin, self.editor.pk, target.pk, preview["token"]
                )
        self.assertFalse(Departure.objects.exists())
        services.transition(self.editor, self.record.pk, "approve", 1)
        preview = handover.transfer(self.admin, self.editor.pk, self.agent.pk)
        handover.transfer(self.admin, self.editor.pk, self.agent.pk, preview["token"])
        self.assertEqual(self.record.approvals.first().acted_by_id, self.editor.pk)

    def proposal(self):
        self.role("agent")
        self.edit("agents", self.agent.pk, modules=["routing"])
        self.client.force_login(self.agent)
        return {
            "action": "propose",
            "suite": "routing",
            "path": "workflows/routing.py",
            "summary": "微調註解",
            "before": "def stage_id(step):",
            "after": "# stage\ndef stage_id(step):",
        }

    def test_agent_scope_runner_and_approval(self):
        data = self.proposal()
        self.assertContains(self.client.get(self.url), "簽核引擎")
        self.assertEqual(
            self.post("agents", **dict(data, path="../.env")).status_code, 403
        )
        self.assertEqual(
            self.post("agents", **dict(data, suite="all")).status_code, 403
        )
        self.assertEqual(
            self.post("agents", **dict(data, before="missing")).status_code, 400
        )
        self.assertEqual(self.post("agents", **data).status_code, 302)
        row = AgentRequest.objects.get()
        self.assertEqual(self.post("agents", **data).status_code, 400)
        self.assertEqual(
            self.post("agents", action="approve", ticket=row.pk).status_code, 403
        )

        def tested(job):
            candidate = agent_jobs.candidate(agent_jobs.image_root(), job)
            self.assertIn("# stage\n", candidate["files"][data["path"]])
            return {"status": "passed", "sha": candidate["sha"]}

        with patch.object(agent_jobs, "check_suite", side_effect=tested) as check:
            self.assertTrue(agent_jobs.run_next())
            check.assert_called_once()
            self.assertEqual(check.call_args.args[0]["suite"], "routing")
        url = reverse("agent-patch", args=[row.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(
            self.post("agents", action="approve", ticket=row.pk).status_code, 302
        )
        self.assertContains(self.client.get(url), "+# stage")
        self.assertEqual(
            self.post("agents", action="approve", ticket=row.pk).status_code, 400
        )
        self.edit("agents", self.agent.pk, remove=1)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_revocation_failure_and_separation(self):
        data = self.proposal()
        self.post("agents", **data)
        self.client.force_login(self.admin)
        self.role("audit")
        with patch.object(agent_jobs, "check_suite") as runner:
            agent_jobs.run_next()
            runner.assert_not_called()
        self.assertEqual(AgentRequest.objects.get().state, "cancelled")
        row = agent_jobs.propose(self.admin, data)
        with patch.object(agent_jobs, "check_suite", return_value={"status": "failed"}):
            agent_jobs.run_next()
        row.refresh_from_db()
        self.assertEqual(row.state, "failed")
        with self.assertRaises(PermissionDenied):
            agent_jobs.decide(self.admin, row.pk, "approve", "")
        self.assertEqual(
            self.post(
                "agents", action="reject", ticket=row.pk, note="請重測"
            ).status_code,
            302,
        )

    def test_backup_configuration_and_jobs(self):
        data = self.proposal()
        self.post("agents", **data)
        self.edit_as_admin()
        before = gov.current("org")
        archive = maintenance.create_backup()
        self.edit("org", self.unit, kind="units", manager=self.agent.pk)
        maintenance.restore_backup(archive)
        self.assertEqual(gov.current("org"), before)
        self.assertEqual(AgentRequest.objects.get().state, "cancelled")
        self.assertEqual(gov.capabilities(self.agent), {"agent"})

    def edit_as_admin(self):
        self.client.force_login(self.admin)
        self.edit("org", self.unit, kind="units", manager=self.editor.pk)
