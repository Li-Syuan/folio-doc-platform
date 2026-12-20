"""Build signed-off, multi-file candidates. Never run a proposed edit in this process."""

import json
import os
import re
import socket
import uuid
from datetime import timedelta
from pathlib import Path

import requests
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from documents.maintenance_lock import lock
from documents.models import Audit
from scripts.release_tree import bundle, candidate, edits, frame, tree

from . import governance, repair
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


def pack(items):
    return {
        "before": items[0]["before"],
        "after": items[0]["after"],
        "extra": items[1:],
    }


def job_for(row, state):
    items = edits(row.path, row.suite, row.change)
    rights = modules(row.author)
    if any(e["path"] not in rights.get(e["suite"], ("", []))[1] for e in items):
        raise PermissionDenied
    if len(items) > governance.current("repair")[1]["max_files"]:
        raise ValueError("File limit changed")
    if state.phase != "stable" or state.active.get("sha", row.baseline) != row.baseline:
        raise ValueError("Base changed")
    return {
        "path": row.path,
        "suite": row.suite,
        "files": state.active.get("files", {}),
        "base": row.baseline,
        "change": pack(items),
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
    version, config = governance.current("repair")
    if str(post.get("policy_version", version)) != str(version):
        raise ValidationError("模型設定已變更，請重新整理並確認")
    rights = modules(user)

    def values(name):
        return post.getlist(name) if hasattr(post, "getlist") else [post.get(name, "")]

    paths = values("path")
    before, after = values("before"), values("after")
    if len(paths) > config["max_files"] or len(paths) != len(set(paths)) or not paths:
        raise ValidationError("請核對檔案數量，檔名不可重複")
    if len(paths) == 1 and not before and not after:
        before, after = [""], [""]
    items = []
    for index, (filename, original, replacement) in enumerate(
        zip(paths, before, after, strict=True)
    ):
        module = next(
            (name for name, (_, files) in rights.items() if filename in files), None
        )
        if not module or (index == 0 and post.get("suite", module) != module):
            raise PermissionDenied
        items.append(
            {
                "path": filename,
                "suite": module,
                "before": original.replace("\r\n", "\n"),
                "after": replacement.replace("\r\n", "\n"),
            }
        )
    path, suite = paths[0], items[0]["suite"]
    state = ReleaseState.objects.filter(pk=1).first() or ReleaseState()
    summary = post["summary"].strip()
    if not 1 <= len(summary) <= 200:
        raise ValidationError("請填寫 200 字內摘要")
    change = pack(items)
    if config["enabled"] and "policy_version" in post and not post.get("skip_repair"):
        change["automation"] = version
    root = image_root()
    files = state.active.get("files", {})
    try:
        _, patch = bundle(root, files, edits(path, suite, change))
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


def record(item):
    item.save()
    Audit.objects.create(
        action=f"維護測試 #{item.pk} · {item.state} · {item.result}"[:80]
    )


@transaction.atomic
def receive(work, response, corrected=None, retry_version=None):
    row, job, sha = work
    governance.lock_settings()
    try:
        item = AgentRequest.objects.select_for_update().get(
            pk=row.pk, state="running", run_id=row.run_id
        )
    except AgentRequest.DoesNotExist:
        return
    state = ReleaseState.objects.filter(pk=1).first() or ReleaseState()
    try:
        fresh, actual = build(item, state)
        if fresh != job or actual["sha"] != sha or item.summary != row.summary:
            raise ValidationError("來源變更")
    except ValidationError:
        item.state = "cancelled"
        item.result = "底版、修補內容或授權已變更"
        record(item)
        return
    status = response.get("status")
    version, config = governance.current("repair")
    history = item.change.setdefault("history", [])
    eligible = (
        item.patch and item.change.get("automation") == version and config["enabled"]
    )
    if retry_version is not None:
        item.state = "failed"
        item.result = "模型連線失敗、逾時或回傳格式不符，請核對設定與變更內容"
        if not eligible or version != retry_version:
            item.state = "cancelled"
            item.result = "自動修正設定已變更，請重新提案"
        elif corrected:
            try:
                current = edits(item.path, item.suite, item.change)
                if [(e["path"], e["suite"], e["before"]) for e in corrected] != [
                    (e["path"], e["suite"], e["before"]) for e in current
                ]:
                    raise ValueError
                _, diff = bundle(image_root(), job["files"], corrected)
                item.change.update(pack(corrected))
                item.patch = diff
                _, updated = build(item, state)
                if any(old["sha"] == updated["sha"] for old in history):
                    raise ValueError
                item.state = "queued"
                item.result = f"第 {len(history)} 次自動修正已排入隔離重測"
            except (ValidationError, KeyError, TypeError, ValueError, OSError):
                item.refresh_from_db()
                item.state = "failed"
                item.result = "模型修改不符範圍、無效或與先前版本重複"
        record(item)
        return
    if status == "passed" and response.get("sha") == sha:
        item.state = "ready" if item.patch else "checked"
        item.result = "修改後版本通過隔離測試" if item.patch else "現行版本通過隔離測試"
        item.tested = sha
    elif (
        status == "failed"
        and response.get("sha") == sha
        and eligible
        and len(history) < config["retries"]
    ):
        diagnostic = response.get("diagnostic")
        if not isinstance(diagnostic, str) or not re.fullmatch(
            r"[a-zA-Z0-9_ ]{1,240}", diagnostic
        ):
            diagnostic = "check_failed"
        model = (
            config["assistant_id"]
            if config["mode"] == "assistants"
            else config["model"]
        )
        history.append(
            {
                "sha": sha,
                "patch": item.patch,
                "diagnostic": diagnostic,
                "version": version,
                "model": model,
            }
        )
        item.result = f"隔離測試失敗，模型修正中（{len(history)}/{config['retries']}）"
        record(item)
        return version, config, edits(item.path, item.suite, item.change), diagnostic
    else:
        item.state = "failed"
        item.result = {
            "timeout": "隔離測試逾時",
            "invalid": "測試映像或修補內容不符",
            "offline": "隔離服務未就緒、逾時或回應異常，未放行",
        }.get(
            status if isinstance(status, str) else "offline",
            "隔離測試失敗，請於開發副本重現",
        )
        if eligible and status == "failed" and len(history) >= config["retries"]:
            item.result = "隔離測試失敗，已達自動修正次數上限"
    record(item)


def run_next():
    with lock("agent-worker", blocking=False):
        with lock(exclusive=False):
            work = claim()
        if not work:
            return False
        try:
            response = check_suite(work[1])
        except (OSError, ValueError, TypeError):
            response = {"status": "offline"}
        with lock(exclusive=False):
            retry = receive(work, response)
        if retry:
            version, config, items, diagnostic = retry
            try:
                corrected = repair.correct(config, work[0].summary, items, diagnostic)
            except (
                requests.RequestException,
                OSError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                RecursionError,
                ValidationError,
            ):
                corrected = None
            with lock(exclusive=False):
                receive(work, response, corrected, version)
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
