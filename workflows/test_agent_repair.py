import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from scripts.release_tree import candidate, inventory

from . import agent_jobs as jobs
from . import agent_keys, governance, releases, repair
from .models import AgentRequest, ReleaseState
from .tests import OPTIONS

BASE = "https://company.example.invalid/v1"
POLICY = dict(
    repair.DEFAULTS, enabled=True, base_url=BASE, assistant_id="asst_1", model="small"
)
TARGET = "templates/operations.html"
CSS = "static/operations.css"
FIX = json.dumps({"edits": [{"path": TARGET, "after": ">FIXED<"}]})


@patch.dict(
    os.environ, {"UNITHELPER_API_KEY": "test-fixture", "FOLIO_AGENT_BASE_URL": BASE}
)
class GatewayTests(SimpleTestCase):
    @patch.dict(os.environ, {"TRUST_PROXY": "1"})
    def test_https_key_form_trusts_only_caddy_peer(self):
        from config import wsgi

        def scheme(peer):
            env = {
                "wsgi.url_scheme": "http",
                "HTTP_X_FORWARDED_PROTO": "https",
                "HTTP_X_FOLIO_PROTO": "https",
                "REMOTE_ADDR": peer,
            }
            with patch.object(wsgi, "django_app", return_value=[]):
                wsgi.application(env, None)
            self.assertNotIn("HTTP_X_FORWARDED_PROTO", env)
            self.assertNotIn("HTTP_X_FOLIO_PROTO", env)
            return env["wsgi.url_scheme"]

        with patch.object(
            wsgi.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("192.0.2.7", 0))]
        ):
            self.assertEqual(scheme("192.0.2.7"), "https")
            self.assertEqual(scheme("127.0.0.1"), "http")
        with patch.object(wsgi.socket, "getaddrinfo", side_effect=OSError):
            self.assertEqual(scheme("192.0.2.7"), "http")

    def test_assistant_uses_fresh_thread_and_only_matching_run(self):
        gateway = repair.CompanyGateway(POLICY)
        replies = [
            {"id": "th_1"},
            {},
            {"id": "run_1", "status": "queued"},
            {"id": "run_1", "status": "completed"},
            {
                "data": [
                    {"role": "assistant", "run_id": "other", "content": []},
                    {
                        "role": "assistant",
                        "run_id": "run_1",
                        "content": [{"type": "text", "text": {"value": FIX}}],
                    },
                ]
            },
        ]
        with (
            patch.object(gateway, "request", side_effect=replies) as request,
            patch("workflows.repair.time.sleep"),
        ):
            self.assertEqual(gateway.respond("test"), FIX)
        calls = request.call_args_list
        self.assertEqual(calls[0].args[0], "/threads")
        self.assertEqual(calls[2].args[1]["tool_choice"], "none")
        self.assertEqual(calls[2].args[1]["assistant_id"], "asst_1")
        self.assertIn("run_id=run_1", calls[-1].args[0])

    def test_assistant_refuses_tool_or_malformed_id(self):
        gateway = repair.CompanyGateway(POLICY)
        for replies in [
            [{"id": "../outside"}],
            [{"id": "th_1"}, {}, {"id": "r", "status": "requires_action"}],
        ]:
            with (
                patch.object(gateway, "request", side_effect=replies),
                self.assertRaises(repair.GatewayError),
            ):
                gateway.respond("test")

    def test_tls_pin_and_response_limits(self):
        for url in [
            "http://company.invalid",
            "https://user@company.invalid",
            "https://api.openai.com/v1",
            "https://company.invalid/?secret",
        ]:
            with self.assertRaises(ValidationError):
                repair.validate(dict(POLICY, base_url=url))
        with self.assertRaises(repair.GatewayError):
            repair.CompanyGateway(dict(POLICY, base_url=BASE + "/other"))
        with patch("workflows.repair.requests.Session") as session:
            context = session.return_value.__enter__.return_value
            response = context.request.return_value.__enter__.return_value
            for code in [302, 401, 200]:
                response.status_code = code
                response.iter_content.return_value = [b"x" * 300000]
                with self.assertRaises(repair.GatewayError):
                    repair.CompanyGateway(dict(POLICY, mode="chat")).respond("test")
            self.assertFalse(context.trust_env)
            self.assertFalse(context.request.call_args.kwargs["allow_redirects"])
            self.assertTrue(context.request.call_args.kwargs["verify"])

    def test_invalid_model_changes_never_escape_requested_fragments(self):
        for response in [
            "",
            "{}",
            "[]",
            '{"edits":[]}',
            FIX.replace(TARGET, ".env"),
            FIX.replace("FIXED", "SAME"),
            FIX.replace("after", "before"),
        ]:
            with (
                patch.object(repair.CompanyGateway, "respond", return_value=response),
                self.assertRaises(ValueError),
            ):
                repair.correct(
                    POLICY, "task", [{"path": TARGET, "after": ">SAME<"}], "test_failed"
                )
        with self.assertRaises(repair.GatewayError):
            repair.correct(dict(POLICY, max_context_chars=2), "task", [], "test_failed")


@override_settings(**OPTIONS)
@patch.dict(
    os.environ, {"UNITHELPER_API_KEY": "test-fixture", "FOLIO_AGENT_BASE_URL": BASE}
)
class RepairTests(TestCase):
    def setUp(self):
        # The suite also runs inside proposed releases. Do not depend on live UI copy.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        sample = {
            TARGET: ">OPERATIONS<\n",
            CSS: ".op-cards a[aria-current]\n",
            "workflows/routing.py": "def stage_id(step):\n",
        }
        for filename in inventory(jobs.image_root()):
            target = root / filename
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(sample.get(filename, ""), encoding="utf-8")
        base = patch.object(jobs, "image_root", return_value=root)
        base.start()
        self.addCleanup(base.stop)
        self.admin = User.objects.create_superuser("bundle-admin")
        self.agent = User.objects.create_user("bundle-author")
        governance.publish(
            self.admin,
            "roles",
            {"dev": {"members": [self.agent.pk], "caps": ["agent"]}},
            "test",
            0,
        )
        governance.publish(
            self.admin, "agents", {str(self.agent.pk): ["admin", "routing"]}, "test", 0
        )
        self.url = reverse("control") + "?tab=agents"
        self.config = dict(POLICY, action="repair", base=0, enabled="on", max_files=2)
        self.data = {
            "action": "propose",
            "summary": "adjust labels",
            "policy_version": 1,
            "path": [TARGET, CSS],
            "before": [">OPERATIONS<", ".op-cards a[aria-current]"],
            "after": [">CHANGE<", ".op-cards a[aria-current] /* test */"],
        }
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.url, self.config).status_code, 302)
        self.client.force_login(self.agent)
        ReleaseState.objects.create(web_ack="base", scheduler_ack="base")

    def receipt(self, job):
        return {
            "status": "failed",
            "sha": candidate(jobs.image_root(), job)["sha"],
            "diagnostic": "test_example AssertionError",
        }

    def submit(self, **kwargs):
        self.assertEqual(
            self.client.post(self.url, dict(self.data, **kwargs)).status_code, 302
        )
        return AgentRequest.objects.latest("pk")

    def test_admin_key_https_encryption_and_rotation(self):
        post = dict(self.config, base=1, api_key="private-fixture-credential")
        self.assertEqual(self.client.post(self.url, post, secure=True).status_code, 403)
        self.client.force_login(self.admin)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"FOLIO_AGENT_KEY_DIR": tmp}),
        ):
            self.assertEqual(self.client.post(self.url, post).status_code, 400)
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(
                    self.client.post(self.url, post, secure=True).status_code, 302
                )
            stored = governance.current("repair")[1]
            self.assertNotIn(post["api_key"], json.dumps(stored))
            self.assertNotIn(
                post["api_key"].encode(), agent_keys.location().read_bytes()
            )
            self.assertNotContains(
                self.client.get(self.url, secure=True), post["api_key"]
            )
            self.assertEqual(agent_keys.resolve(stored), post["api_key"])
            with self.assertRaises(ValueError):
                agent_keys.resolve(dict(stored, base_url=BASE + "/other"))
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(
                    self.client.post(
                        self.url, dict(post, base=2, api_key="rotated"), secure=True
                    ).status_code,
                    302,
                )
            with self.assertRaises(ValueError):
                agent_keys.resolve(stored)
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(
                    self.client.post(
                        self.url,
                        dict(self.config, base=3, forget_key="on"),
                        secure=True,
                    ).status_code,
                    302,
                )
            self.assertFalse(agent_keys.location().exists())

    def test_admin_settings_and_bundle_boundaries(self):
        self.assertEqual(self.client.post(self.url, self.config).status_code, 403)
        page = self.client.get(self.url)
        self.assertContains(page, "新增檔案")
        self.assertNotContains(page, BASE)
        for changes, code in [
            ({"policy_version": 0}, 400),
            ({"path": [TARGET, TARGET]}, 400),
            ({"path": [TARGET, "documents/views.py"]}, 403),
            ({"path": [TARGET, "../config/settings.py"]}, 403),
            ({"path": [TARGET, CSS, "static/flow.js"]}, 400),
            ({"before": ["missing", ""]}, 400),
            ({"before": ["one"]}, 400),
        ]:
            self.assertEqual(
                self.client.post(self.url, dict(self.data, **changes)).status_code, code
            )
        self.assertFalse(AgentRequest.objects.exists())
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), BASE)
        self.assertEqual(self.client.post(self.url, self.config).status_code, 400)
        for key, value in [
            ("max_files", 9),
            ("retries", 4),
            ("base_url", "http://bad.invalid"),
        ]:
            self.assertEqual(
                self.client.post(
                    self.url, dict(self.config, base=1, **{key: value})
                ).status_code,
                400,
            )

    def test_failed_bundle_repaired_only_after_fresh_pass(self):
        row = self.submit()
        with (
            patch.object(jobs, "check_suite", side_effect=self.receipt),
            patch.object(repair.CompanyGateway, "respond", return_value=FIX) as gateway,
        ):
            jobs.run_next()
        row.refresh_from_db()
        self.assertEqual(row.state, "queued")
        self.assertFalse(row.tested)
        self.assertEqual(len(row.change["history"]), 1)
        self.assertIn("test_example", gateway.call_args.args[0])
        self.assertNotIn("test-fixture", gateway.call_args.args[0])
        self.assertNotIn("files", json.loads(gateway.call_args.args[0]))
        self.assertIn(">FIXED<", row.patch)
        with self.assertRaises(ValidationError):
            jobs.decide(self.admin, row.pk, "approve", "")
        with patch.object(
            jobs,
            "check_suite",
            side_effect=lambda job: dict(self.receipt(job), status="passed"),
        ):
            jobs.run_next()
        row.refresh_from_db()
        self.assertEqual(row.state, "ready")
        self.assertNotEqual(row.tested, row.change["history"][0]["sha"])
        jobs.decide(self.admin, row.pk, "approve", "")
        self.client.force_login(self.admin)
        patchfile = self.client.get(reverse("agent-patch", args=[row.pk]))
        self.assertEqual(patchfile.content.count(b"--- a/"), 2)
        releases.deploy(self.admin, row.pk, "base")
        self.assertEqual(set(ReleaseState.objects.get().active["files"]), {TARGET, CSS})

    def test_retry_budget_and_opt_out(self):
        with (
            patch.object(jobs, "check_suite", side_effect=self.receipt),
            patch.object(repair.CompanyGateway, "respond", return_value=FIX) as gateway,
        ):
            first = self.submit()
            jobs.run_next()
            jobs.run_next()
            first.refresh_from_db()
            self.assertEqual(first.state, "failed")
            self.assertIn("上限", first.result)
            row = self.submit(skip_repair="1")
            jobs.run_next()
            row.refresh_from_db()
            self.assertEqual(row.state, "failed")
            gateway.assert_called_once()

    def test_revoked_second_module_prevents_repair(self):
        row = self.submit(
            path=[TARGET, "workflows/routing.py"],
            before=[">OPERATIONS<", "def stage_id(step):"],
            after=[">TITLE<", "# change\ndef stage_id(step):"],
        )
        governance.publish(
            self.admin, "agents", {str(self.agent.pk): ["admin"]}, "test", 1
        )
        with patch.object(jobs, "check_suite") as check:
            jobs.run_next()
            check.assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.state, "cancelled")

    def test_model_result_discarded_after_admin_disables_repair(self):
        row = self.submit()

        def disable(prompt):
            governance.publish(self.admin, "repair", repair.DEFAULTS.copy(), "stop", 1)
            return FIX

        with (
            patch.object(jobs, "check_suite", side_effect=self.receipt),
            patch.object(repair.CompanyGateway, "respond", side_effect=disable),
        ):
            jobs.run_next()
        row.refresh_from_db()
        self.assertEqual(row.state, "cancelled")
        self.assertNotIn("FIXED", row.patch)
