"""End-to-end rehearsal in a disposable Compose project, from HTTP through rollback."""

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path


def exercise():
    import django
    import requests
    from django.conf import settings
    from django.db import connection

    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.contrib.auth.models import User

    from documents.models import Document, MaintenanceJob
    from scripts.lan_smoke import Client
    from workflows import governance
    from workflows.models import AgentRequest, ReleaseState

    assert os.getenv("RELEASE_SMOKE") == "1" and connection.vendor == "sqlite"
    assert str(settings.DATABASES["default"]["NAME"]) == "/app/data/db.sqlite3"
    admin = User.objects.get(username="admin")
    reader = User.objects.get(username="reader")
    count = Document.objects.count()
    url = "http://127.0.0.1:8000"
    path = "/admin/control/?tab=agents"

    def wait_for(predicate, timeout=140):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if predicate():
                    return
            except requests.RequestException:
                pass
            time.sleep(1)
        raise AssertionError(
            f"timed out {list(AgentRequest.objects.values_list('state', 'result'))}, {ReleaseState.objects.values('phase', 'message').first()}"
        )

    def submit(file, before, after, version=0):
        b.post(
            path,
            data={
                "action": "propose",
                "policy_version": version,
                "summary": "release smoke",
                "suite": "admin",
                "path": file,
                "before": before,
                "after": after,
            },
        )
        row = AgentRequest.objects.latest("pk")
        wait_for(
            lambda: (
                AgentRequest.objects.filter(pk=row.pk)
                .exclude(state__in=["queued", "running"])
                .exists()
            ),
            760,
        )
        row.refresh_from_db()
        print(row.pk, row.state, row.result, flush=True)
        return row

    def state():
        return ReleaseState.objects.get(pk=1)

    def live():
        r = state()
        return r.phase == "stable" and r.web_ack == r.scheduler_ack == r.token

    wait_for(live)
    wait_for(
        lambda: MaintenanceJob.objects.filter(kind="cleanup", status="success").exists()
    )
    governance.publish(
        admin,
        "roles",
        {"tester": {"members": [reader.pk], "caps": ["agent"]}},
        "smoke",
        0,
    )
    governance.publish(admin, "agents", {str(reader.pk): ["admin"]}, "smoke", 0)
    a = Client(url, True, "admin", os.environ["FOLIO_ADMIN_PASSWORD"])
    b = Client(url, True, "reader", os.environ["FOLIO_READER_PASSWORD"])
    marker = "FOLIO-VERIFIED-CHANGE"
    assert marker not in a.get("/admin/operations/").text
    bad = submit(
        "workflows/operations.py",
        "def dashboard(request):",
        "def dashboard(request):\n    raise RuntimeError('deliberate smoke failure')",
    )
    assert bad.state == "failed" and bad.result.startswith("隔離測試失敗"), bad.result
    assert not state().active
    a.post(path, status=400, data={"action": "approve", "ticket": bad.pk})
    a.post(
        path,
        data={
            "action": "repair",
            "base": 0,
            "max_files": 2,
            "enabled": "on",
            "retries": 1,
            "mode": "chat",
            "model": "fixture",
            "base_url": "https://127.0.0.1:9443/v1",
            "timeout_seconds": 10,
            "run_timeout_seconds": 30,
            "max_context_chars": 5000,
        },
    )
    good = submit(
        ["workflows/operations.py", "templates/operations.html"],
        ["def dashboard(request):", ">OPERATIONS<"],
        [
            "def dashboard(request):\n    raise RuntimeError('repair smoke failure')",
            ">" + marker + "<",
        ],
        1,
    )
    assert len(good.change["history"]) == 1 and "repaired by fixture" in good.patch
    assert (
        good.change["history"][0]["sha"] != good.tested
        and good.patch.count("--- a/") == 2
    )
    print("HTTPS automatic repair and isolated multi-file retest OK", flush=True)
    assert good.state == "ready" and good.tested and good.baseline != good.tested
    assert marker not in a.get("/admin/operations/").text
    b.post(
        path,
        status=403,
        data={"action": "deploy", "ticket": good.pk, "token": state().token},
    )
    a.post(path, data={"action": "approve", "ticket": good.pk})
    a.post(
        path,
        status=302,
        allow_redirects=False,
        data={"action": "deploy", "ticket": good.pk, "token": state().token},
    )
    wait_for(lambda: live() and marker in a.get("/admin/operations/").text)
    assert state().active["sha"] == good.tested
    assert len(state().active["files"]) == 2
    assert "一鍵回復上一版程式" in a.get(path).text
    print("HTTP deployed", good.tested[:12], flush=True)
    a.post(
        path,
        status=302,
        allow_redirects=False,
        data={"action": "rollback", "token": state().token},
    )
    wait_for(lambda: live() and ">OPERATIONS<" in a.get("/admin/operations/").text)
    good.refresh_from_db()
    assert good.state == "rolled_back" and not state().active
    assert count == Document.objects.count()
    print("HTTP rollback OK, original page and document count restored", flush=True)


def run():
    project = "folio-check-" + uuid.uuid4().hex[:12]
    cmd = ["docker", "compose", "-p", project, "-f", "compose.agent-test.yaml"]

    def compose(*args, check=True):
        subprocess.run(
            [*cmd, *args], check=check, cwd=Path(__file__).resolve().parents[1]
        )

    try:
        compose("build", "web", "sandbox")
        compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "150")
        compose(
            "exec",
            "-T",
            "sandbox",
            "python",
            "-c",
            """import os, socket, pathlib
assert os.getuid() != 0
assert {name for _, name in socket.if_nameindex()} == {"lo"}
assert os.statvfs('/app').f_flag & os.ST_RDONLY
assert os.statvfs('/jobs').f_flag & os.ST_RDONLY
assert not any(os.path.exists(name) for name in [
    '/app/data', '/app/.env', '/app/.git', '/app/.credentials.local', '/var/run/docker.sock'
])
assert not any(k.startswith(('DJANGO_', 'FOLIO_', 'ORACLE_', 'ONLYOFFICE_', 'UNITHELPER_')) for k in os.environ)
status = dict(line.split(':', 1) for line in pathlib.Path('/proc/self/status').read_text().splitlines())
assert int(status['CapEff'],16) == 0 and int(status['NoNewPrivs']) == 1
print('Isolation checks OK')
""",
        )
        compose(
            "exec", "-T", "web", "python", "-m", "scripts.release_smoke", "--inside"
        )
    except subprocess.CalledProcessError:
        compose(
            "logs", "--tail=25", "worker", "sandbox", "scheduler", "web", check=False
        )
        raise
    finally:
        compose("down", "--volumes", "--remove-orphans", "--rmi", "all")


if __name__ == "__main__":
    if sys.argv[1:] == ["--inside"] and os.getenv("RELEASE_SMOKE") == "1":
        exercise()
    else:
        run()
