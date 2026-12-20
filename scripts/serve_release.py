"""Trusted web/scheduler parent. Each release gets a new directory and process."""

import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from scripts.release_tree import tree

ROOT = Path(__file__).resolve().parents[1]


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def ready(kind, token):
    if kind == "scheduler":
        return True
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:8000/health/", timeout=2
        ) as response:
            return response.headers.get("X-Folio-Release") == token
    except OSError:
        return False


def supervise(kind):
    import django

    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from django.db import close_old_connections

    from documents.maintenance_lock import lock
    from workflows.models import ReleaseState

    def exiting(*args):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, exiting)
    signal.signal(signal.SIGINT, exiting)
    ReleaseState.objects.get_or_create(pk=1)
    while True:
        state = ReleaseState.objects.get(pk=1)
        active = state.active
        token = state.token
        current = ReleaseState.objects.filter(pk=1, token=token)
        with tempfile.TemporaryDirectory(prefix="live-") as tmp:
            directory = Path(tmp)
            sha = tree(ROOT, active.get("files", {}), directory)
            if active and sha != active["sha"]:
                raise RuntimeError("Release does not match installed image")
            (directory / "data").symlink_to(ROOT / "data", target_is_directory=True)
            env = dict(
                os.environ, FOLIO_IMAGE_ROOT=str(ROOT), FOLIO_RELEASE_TOKEN=token
            )
            command = [sys.executable, "manage.py", "run_scheduler"]
            if kind == "web":
                subprocess.run(
                    [
                        sys.executable,
                        "manage.py",
                        "collectstatic",
                        "--noinput",
                        "--verbosity",
                        "0",
                    ],
                    env=env,
                    cwd=directory,
                    check=True,
                    timeout=45,
                )
                command = [
                    "waitress-serve",
                    "--listen=0.0.0.0:8000",
                    "--threads=8",
                    "config.wsgi:application",
                ]
            process = subprocess.Popen(command, env=env, cwd=directory)
            ack = kind + "_ack"
            try:
                while current.exists():
                    if process.poll() is not None:
                        raise RuntimeError("Release exited")
                    if kind == "web" and ready(kind, token):
                        current.exclude(web_ack=token).update(web_ack=token)
                    time.sleep(2)
                    close_old_connections()
            finally:
                if kind == "scheduler":
                    # Let in-flight backup/restore finish before replacing the process.
                    with lock("scheduler"):
                        stop(process)
                else:
                    stop(process)
                current.update(**{ack: ""})


if __name__ == "__main__":
    if sys.argv[1] not in ("web", "scheduler"):
        raise SystemExit("Unknown service")
    supervise(sys.argv[1])
