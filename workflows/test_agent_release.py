import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from documents.models import Audit
from scripts.release_tree import candidate, tree

from . import agent_jobs as jobs
from . import governance, releases
from .models import AgentRequest, ReleaseState
from .tests import OPTIONS


@override_settings(**OPTIONS)
class ReleaseTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("release-review")
        self.author = User.objects.create_user("agent-tester")
        governance.publish(
            self.admin,
            "roles",
            {"agent": {"members": [self.author.pk], "caps": ["agent"]}},
            "test",
            0,
        )
        governance.publish(
            self.admin, "agents", {str(self.author.pk): ["admin"]}, "test", 0
        )
        self.state = ReleaseState.objects.create(web_ack="base", scheduler_ack="base")
        self.data = {
            "path": "static/operations.css",
            "summary": "adjust spacing",
            "suite": "admin",
            "before": ".op-cards a[aria-current]",
            "after": ".op-cards a[aria-current] /* spacing */",
        }
        self.client.force_login(self.admin)
        self.url = reverse("control") + "?tab=agents"

    def passed(self, job):
        result = candidate(jobs.image_root(), job)
        return {"status": "passed", "sha": result["sha"]}

    def run_job(self):
        row = jobs.propose(self.author, self.data)
        with patch.object(jobs, "check_suite", side_effect=self.passed):
            self.assertTrue(jobs.run_next())
        row.refresh_from_db()
        return row

    def approved(self):
        row = self.run_job()
        jobs.decide(self.admin, row.pk, "approve", "checked")
        return row

    def ack(self):
        self.state.refresh_from_db()
        ReleaseState.objects.update(
            web_ack=self.state.token, scheduler_ack=self.state.token
        )
        releases.monitor()
        self.state.refresh_from_db()
        self.assertEqual(self.state.phase, "stable")

    def test_exact_staged_files_and_no_secrets(self):
        row = jobs.propose(self.author, self.data)
        job = jobs.job_for(row, self.state)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = candidate(jobs.image_root(), job, root)
            self.assertIn(
                self.data["after"], (root / row.path).read_text(encoding="utf-8")
            )
            self.assertNotEqual(row.baseline, result["sha"])
            self.assertEqual(tree(root, {}), result["sha"])
            for name in [".env", ".git", "data", ".credentials.local"]:
                self.assertFalse((root / name).exists())
        for changes in [
            {"patch": row.patch + "x"},
            {"base": "0" * 64},
            {"path": "../.env"},
            {"files": {"manage.py": "bad"}},
        ]:
            with self.assertRaises(ValueError):
                candidate(jobs.image_root(), dict(job, **changes))

    def test_failed_or_wrong_receipt_cannot_advance(self):
        for response in [
            {"status": "passed", "sha": "wrong"},
            {"status": "failed"},
            {"status": "timeout"},
            TimeoutError(),
        ]:
            row = jobs.propose(self.author, self.data)
            with patch.object(jobs, "check_suite", side_effect=[response]):
                jobs.run_next()
            row.refresh_from_db()
            self.assertEqual(row.state, "failed")
            self.assertFalse(row.tested)
            with self.assertRaises(ValidationError):
                jobs.decide(self.admin, row.pk, "approve", "")

    def test_cancel_during_run_and_revoke_after_approval(self):
        row = jobs.propose(self.author, self.data)

        def cancel(job):
            jobs.decide(self.admin, row.pk, "reject", "cancel")
            return self.passed(job)

        with patch.object(jobs, "check_suite", side_effect=cancel):
            jobs.run_next()
        row.refresh_from_db()
        self.assertEqual(row.state, "rejected")
        row = self.approved()
        governance.publish(self.admin, "agents", {}, "revoke", 1)
        with self.assertRaises(ValidationError):
            releases.deploy(self.admin, row.pk, "base")

    def test_patch_mutation_and_test_only_do_not_qualify(self):
        row = self.approved()
        AgentRequest.objects.filter(pk=row.pk).update(patch="changed")
        with self.assertRaises(ValidationError):
            releases.deploy(self.admin, row.pk, "base")
        self.data.update(before="", after="")
        checked = self.run_job()
        self.assertEqual(checked.state, "checked")
        self.assertFalse(jobs.valid(checked))

    def test_click_deploy_switch_both_and_one_click_restore(self):
        row = self.approved()
        second = self.approved()
        self.client.force_login(self.author)
        for action in ("deploy", "rollback"):
            self.assertEqual(
                self.client.post(
                    self.url, {"action": action, "ticket": row.pk, "token": "base"}
                ).status_code,
                403,
            )
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), "部署已測試版本")
        post = {"action": "deploy", "ticket": row.pk, "token": "base"}
        self.assertEqual(self.client.post(self.url, post).status_code, 302)
        self.assertEqual(self.client.post(self.url, post).status_code, 400)
        self.state.refresh_from_db()
        self.assertEqual(self.state.active["sha"], row.tested)
        self.assertIn(self.data["after"], self.state.active["files"][row.path])
        self.assertEqual(self.state.previous["sha"], row.baseline)
        ReleaseState.objects.update(web_ack=self.state.token)
        releases.monitor()
        self.state.refresh_from_db()
        self.assertEqual(self.state.phase, "deploying")
        self.ack()
        with self.assertRaises(ValidationError):
            releases.deploy(self.admin, second.pk, self.state.token)
        self.assertContains(self.client.get(self.url), "一鍵回復上一版程式")
        post = {"action": "rollback", "token": self.state.token}
        self.assertEqual(self.client.post(self.url, post).status_code, 302)
        self.ack()
        self.assertEqual(self.client.post(self.url, post).status_code, 400)
        self.assertFalse(self.state.active)
        self.assertEqual(tree(jobs.image_root(), {}), row.baseline)
        row.refresh_from_db()
        self.assertEqual(row.state, "rolled_back")
        self.assertTrue(Audit.objects.filter(action__contains="回復").exists())

    def test_timeout_recovers_known_good_and_stale_receipts_ignored(self):
        row = self.approved()
        releases.deploy(self.admin, row.pk, "base")
        self.state.refresh_from_db()
        dead = self.state.token
        ReleaseState.objects.update(
            deadline=timezone.now() - timedelta(seconds=1), web_ack=dead
        )
        releases.monitor()
        self.state.refresh_from_db()
        self.assertEqual(self.state.phase, "recovering")
        self.assertFalse(self.state.active)
        self.assertNotEqual(self.state.token, dead)
        row.refresh_from_db()
        self.assertEqual(row.state, "deploy_failed")
        self.ack()
        self.assertIn("已自動回復", self.state.message)

    def test_offline_and_lost_authority(self):
        row = self.approved()
        ReleaseState.objects.update(updated_at=timezone.now() - timedelta(minutes=5))
        with self.assertRaises(ValidationError):
            releases.deploy(self.admin, row.pk, "base")
        with self.assertRaises(PermissionDenied):
            releases.rollback(self.author, "base")
        self.assertFalse(releases.describe()["can_deploy"])

    def test_host_recovery_checks_token_and_invalidates_receipts(self):
        row = self.approved()
        releases.deploy(self.admin, row.pk, "base")
        self.ack()
        with self.assertRaises(CommandError):
            call_command("use_base_release", confirm_token="base")
        token = self.state.token
        call_command("use_base_release", confirm_token=token)
        self.state.refresh_from_db()
        row.refresh_from_db()
        self.assertNotEqual(token, self.state.token)
        self.assertEqual(row.state, "rolled_back")
        self.assertFalse(self.state.active or self.state.previous)
        self.assertFalse(releases.healthy(self.state))

    def test_revoking_approval_disables_deploy(self):
        row = self.approved()
        jobs.decide(self.admin, row.pk, "reject", "needs revision")
        with self.assertRaises(ValidationError):
            releases.deploy(self.admin, row.pk, "base")
        self.assertFalse(ReleaseState.objects.get().active)
