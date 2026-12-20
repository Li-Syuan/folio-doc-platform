"""Only installed, trusted suites run here. Proposed text remains inert until human review."""

import difflib
import hashlib
import os
import subprocess
import sys
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from documents.maintenance_lock import lock
from documents.models import Audit

from . import governance
from .models import AgentRequest

STATES = {
    "queued": "等待測試",
    "running": "測試中",
    "ready": "待審查",
    "failed": "測試失敗",
    "approved": "已核准",
    "rejected": "已退回",
    "cancelled": "已取消",
}


def modules(user):
    rights = governance.capabilities(user)
    if "agent" not in rights:
        return {}
    enabled = governance.current("agents")[1].get(str(user.pk), [])
    return {
        name: entry
        for name, entry in governance.MODULES.items()
        if user.is_superuser or name in enabled
    }


def source(user, suite, path):
    if path not in modules(user).get(suite, ("", []))[1]:
        raise PermissionDenied
    file = settings.BASE_DIR / path
    if file.is_symlink() or not file.resolve().is_relative_to(
        settings.BASE_DIR.resolve()
    ):
        raise PermissionDenied
    return file.read_text(encoding="utf-8")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


@transaction.atomic
def propose(user, post):
    governance.lock_settings()
    path = post["path"]
    suite = post["suite"]
    text = source(user, suite, path)
    before = post.get("before", "").replace("\r\n", "\n")
    after = post.get("after", "").replace("\r\n", "\n")
    summary = post["summary"].strip()
    if (
        not summary
        or len(summary) > 200
        or max(len(before), len(after)) > 8000
        or "\0" in before + after
    ):
        raise ValidationError("請填寫 200 字內摘要，每段最多 8000 字")
    patch = ""
    if before or after:
        if not before.strip() or before == after or text.count(before) != 1:
            raise ValidationError("原文須唯一符合目前版本，且與修改內容不同")
        updated = text.replace(before, after, 1)
        if not updated.endswith("\n"):
            updated += "\n"
        patch = "".join(
            difflib.unified_diff(
                text.splitlines(True),
                updated.splitlines(True),
                "a/" + path,
                "b/" + path,
            )
        )
        if not patch:
            raise ValidationError("沒有差異")
    if AgentRequest.objects.filter(
        author=user, state__in=["queued", "running"]
    ).exists():
        raise ValidationError("請等待上一個測試完成")
    row = AgentRequest.objects.create(
        author=user,
        path=path,
        suite=suite,
        summary=summary,
        patch=patch,
        baseline=digest(text),
    )
    Audit.objects.create(user=user, action=f"提交維護提案 #{row.pk} · {suite}")
    return row


def valid(row):
    try:
        return digest(source(row.author, row.suite, row.path)) == row.baseline
    except (PermissionDenied, OSError):
        return False


def check_suite(suite):
    if suite not in governance.MODULES:
        return False
    # No shell, no submitted values, deployment environment or patch in the child.
    env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "HOME")
        if key in os.environ
    }
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "scripts/agent_check.py", suite],
        cwd=settings.BASE_DIR,
        env=env,
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=300,
    )
    return result.returncode == 0 and result.stdout.strip().endswith(
        f"PASS agent_check {suite}".encode()
    )


def run_next():
    # Shared workspace lock protects against restore while the child is running.
    with lock("agent-worker", blocking=False), lock(exclusive=False):
        AgentRequest.objects.filter(
            state="running", updated_at__lt=timezone.now() - timedelta(minutes=6)
        ).update(state="failed", result="工作逾時")
        with transaction.atomic():
            # Oracle does not support FETCH FIRST combined with FOR UPDATE.
            queued = AgentRequest.objects.filter(state="queued")
            pk = queued.order_by("pk").values_list("pk", flat=True).first()
            if pk is None:
                return False
            try:
                item = queued.select_for_update().get(pk=pk)
            except AgentRequest.DoesNotExist:
                return False
            if not valid(item):
                item.state = "cancelled"
                item.result = "來源或授權已變更"
                item.save()
                return True
            item.state = "running"
            item.save()
        try:
            passed = check_suite(item.suite)
        except (OSError, subprocess.TimeoutExpired):
            passed = False
        AgentRequest.objects.filter(pk=item.pk, state="running").update(
            state="ready" if passed else "failed",
            updated_at=timezone.now(),
            result="現行版本測試通過" if passed else "現行版本測試失敗或逾時",
        )
    return True


@transaction.atomic
def decide(user, pk, action, note):
    if not user.is_superuser:
        raise PermissionDenied
    governance.lock_settings()
    row = AgentRequest.objects.select_for_update().get(pk=pk)
    if action == "approve":
        if row.author_id == user.pk:
            raise PermissionDenied
        if row.state != "ready" or not valid(row):
            raise ValidationError("基準版本、測試或提案授權已變更，請重新提案")
        row.state = "approved"
    elif (
        action == "reject"
        and row.state in ("ready", "failed", "queued", "running")
        and note.strip()
    ):
        row.state = "rejected"
    else:
        raise ValidationError("請確認狀態，退回需填理由")
    row.note = note.strip()[:200]
    row.reviewer = user.username
    row.save()
    Audit.objects.create(user=user, action=f"維護提案 #{pk} · {STATES[row.state]}")
