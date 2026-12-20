"""Build signed-off, single-file candidates. Never run a proposed edit in this process."""

import json
import os
import socket
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from documents.maintenance_lock import lock
from documents.models import Audit
from scripts.release_tree import apply_change, candidate, frame, read, tree

from . import governance
from .models import AgentRequest, ReleaseState

STATES = {
    "queued": "等待隔離測試",
    "running": "隔離測試中",
    "ready": "待管理員審核",
    "checked": "現行版本通過",
    "failed": "測試失敗",
    "approved": "已核准，待部署",
    "rejected": "已退回",
    "cancelled": "已取消",
    "deploying": "部署中",
    "deployed": "已部署",
    "rolled_back": "已回復",
    "deploy_failed": "部署失敗",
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


def image_root():
    return Path(os.environ.get("FOLIO_IMAGE_ROOT", settings.BASE_DIR))


def job_for(row, state):
    if row.path not in modules(row.author).get(row.suite, ("", []))[1]:
        raise PermissionDenied
    if state.phase != "stable" or state.active.get("sha", row.baseline) != row.baseline:
        raise ValueError("Base changed")
    return {
        "path": row.path,
        "suite": row.suite,
        "files": state.active.get("files", {}),
        "base": row.baseline,
        "change": row.change,
        "patch": row.patch,
    }


def build(row, state):
    try:
        job = job_for(row, state)
        frame(job)
        resolved = candidate(image_root(), job)
        return job, resolved
    except (KeyError, TypeError, ValueError, OSError, PermissionDenied) as exc:
        raise ValidationError("測試底版、差異或授權已變更，請重新提案") from exc


def verified(row, state):
    _, resolved = build(row, state)
    if not row.patch or not row.tested or resolved["sha"] != row.tested:
        raise ValidationError("欠缺此修補版本的通過紀錄，請重新提案")
    return resolved


def valid(row):
    try:
        verified(row, ReleaseState.objects.filter(pk=1).first() or ReleaseState())
        return True
    except ValidationError:
        return False


@transaction.atomic
def propose(user, post):
    governance.lock_settings()
    path, suite = post["path"], post["suite"]
    if path not in modules(user).get(suite, ("", []))[1]:
        raise PermissionDenied
    state = ReleaseState.objects.filter(pk=1).first() or ReleaseState()
    summary = post["summary"].strip()
    if not 1 <= len(summary) <= 200:
        raise ValidationError("請填寫 200 字內摘要")
    change = {
        key: post.get(key, "").replace("\r\n", "\n") for key in ("before", "after")
    }
    root = image_root()
    files = state.active.get("files", {})
    try:
        _, patch = apply_change(files.get(path, read(root, path)), path, change)
    except (ValueError, OSError) as exc:
        raise ValidationError(
            "原文須唯一符合目前版本、與替換內容不同，且每段不超過 8000 字"
        ) from exc
    if AgentRequest.objects.filter(
        author=user, state__in=["queued", "running"]
    ).exists():
        raise ValidationError("請等待上一個測試完成")
    row = AgentRequest(
        author=user,
        path=path,
        suite=suite,
        summary=summary,
        patch=patch,
        change=change,
        baseline=tree(root, files),
    )
    build(row, state)
    row.save()
    Audit.objects.create(user=user, action=f"提交維護提案 #{row.pk} · {suite}")
    return row


def check_suite(job):
    # Single-use socket on a dedicated volume, mounted read-only in the sandbox.
    # The listener closes before the untrusted subprocess starts.
    path = Path("/jobs/check.sock")
    with socket.socket(socket.AF_UNIX) as server:
        path.unlink(missing_ok=True)
        server.bind(str(path))
        try:
            server.settimeout(35)
            server.listen(1)
            conn, _ = server.accept()
        finally:
            path.unlink(missing_ok=True)
    with conn:
        conn.settimeout(335)
        conn.sendall(frame(job))
        with conn.makefile("rb") as output:
            response = json.loads(output.readline(512))
    if not isinstance(response, dict):
        raise TypeError("Unexpected response")
    return response


@transaction.atomic
def claim():
    AgentRequest.objects.filter(
        state="running", updated_at__lt=timezone.now() - timedelta(minutes=7)
    ).update(state="failed", result="工作逾時")
    state = ReleaseState.objects.filter(pk=1).first() or ReleaseState()
    if state.phase != "stable":
        return
    queued = AgentRequest.objects.filter(state="queued")
    pk = queued.order_by("pk").values_list("pk", flat=True).first()
    if pk is None:
        return
    try:
        row = queued.select_for_update().get(pk=pk)
    except AgentRequest.DoesNotExist:
        return
    try:
        job, resolved = build(row, state)
    except ValidationError:
        row.state = "cancelled"
        row.result = "底版、修補內容或授權已變更"
        row.save()
        return
    row.state = "running"
    row.run_id = uuid.uuid4().hex
    row.save()
    return row, job, resolved["sha"]


def run_next():
    with lock("agent-worker", blocking=False):
        with lock(exclusive=False):
            work = claim()
        if not work:
            return False
        row, job, sha = work
        try:
            response = check_suite(job)
            passed = response.get("status") == "passed" and response.get("sha") == sha
            message = {
                "timeout": "隔離測試逾時",
                "invalid": "測試映像或修補內容不符",
            }.get(response.get("status"), "隔離測試失敗，請於開發副本重現")
        except (OSError, ValueError, TypeError):
            passed = False
            message = "隔離服務未就緒、逾時或回應異常，未放行"
        with lock(exclusive=False), transaction.atomic():
            active = AgentRequest.objects.select_for_update().filter(
                pk=row.pk, state="running", run_id=row.run_id
            )
            try:
                item = active.get()
            except AgentRequest.DoesNotExist:
                return True
            try:
                fresh, actual = build(
                    item, ReleaseState.objects.filter(pk=1).first() or ReleaseState()
                )
                if fresh != job or actual["sha"] != sha:
                    raise ValidationError("來源變更")
                if passed:
                    item.state = "ready" if item.patch else "checked"
                    item.result = (
                        "修改後版本通過隔離測試"
                        if item.patch
                        else "現行版本通過隔離測試"
                    )
                    item.tested = sha
                else:
                    item.state = "failed"
                    item.result = message
            except ValidationError:
                item.state = "cancelled"
                item.result = "底版、修補內容或授權已變更"
            item.save()
            Audit.objects.create(
                action=f"維護測試 #{item.pk} · {item.state} · {sha[:12]}"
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
        and row.state in ("ready", "failed", "queued", "running", "approved")
        and note.strip()
    ):
        row.state = "rejected"
    else:
        raise ValidationError("請確認狀態，退回需填理由")
    row.note = note.strip()[:200]
    row.reviewer = user.username
    row.save()
    Audit.objects.create(user=user, action=f"維護提案 #{pk} · {STATES[row.state]}")
