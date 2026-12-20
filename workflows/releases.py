"""Single-writer release switch with two health receipts and a recovery slot."""

import uuid
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from documents.models import Audit
from scripts.release_tree import tree

from . import agent_jobs, governance
from .models import AgentRequest, ReleaseState

PHASES = {
    "stable": "運作中",
    "deploying": "等待新版健康檢查",
    "rollback": "回復中",
    "recovering": "啟動失敗，自動回復中",
    "broken": "回復失敗，請檢查服務",
}
TIMEOUT = timedelta(seconds=90)


def healthy(state):
    return state.token == state.web_ack == state.scheduler_ack


def online(state):
    return bool(
        state.updated_at and timezone.now() - state.updated_at < timedelta(seconds=30)
    )


def describe():
    state = ReleaseState.objects.filter(pk=1).first() or ReleaseState()
    return {
        "label": PHASES[state.phase],
        "message": state.message,
        "token": state.token,
        "active": state.active.get("sha", ""),
        "previous": state.previous.get("sha", ""),
        "ticket": state.active.get("ticket"),
        "online": online(state),
        "can_deploy": online(state) and state.phase == "stable" and healthy(state),
        "can_revert": state.phase == "stable" and bool(state.previous),
    }


def switch(state, phase, message):
    state.phase = phase
    state.token = uuid.uuid4().hex
    state.deadline = timezone.now() + TIMEOUT
    state.web_ack = state.scheduler_ack = ""
    state.message = message
    state.save()


def locked(user, token):
    if not user.is_active or not user.is_superuser:
        raise PermissionDenied
    governance.lock_settings()
    state = ReleaseState.objects.select_for_update().get(pk=1)
    if state.phase != "stable" or state.token != token:
        raise ValidationError("部署進行中或版本已變更，請重新整理")
    return state


@transaction.atomic
def deploy(user, pk, token):
    state = locked(user, token)
    if not healthy(state) or not online(state):
        raise ValidationError("部署服務尚未就緒")
    row = AgentRequest.objects.select_for_update().get(pk=pk)
    if row.author_id == user.pk:
        raise PermissionDenied
    if row.state != "approved":
        raise ValidationError("尚未核准或已經部署")
    new = agent_jobs.verified(row, state)
    new["ticket"] = row.pk
    state.fallback = {"active": state.active, "previous": state.previous}
    state.previous = state.active or {"files": {}, "sha": row.baseline}
    state.active = new
    row.state = "deploying"
    row.save()
    switch(state, "deploying", f"正在部署提案 #{pk}")
    Audit.objects.create(user=user, action=f"部署 #{pk} · {row.tested[:12]}")


@transaction.atomic
def rollback(user, token):
    state = locked(user, token)
    if (
        not state.previous
        or tree(agent_jobs.image_root(), state.previous["files"])
        != state.previous["sha"]
    ):
        raise ValidationError("沒有相符的上一版")
    state.fallback = {"active": state.active, "previous": state.previous}
    state.active = state.previous
    state.previous = {}
    switch(state, "rollback", "管理員已要求回復，正在確認兩項服務")
    Audit.objects.create(user=user, action=f"要求程式回復 · {state.active['sha'][:12]}")


def mark(snapshot, old, new):
    if snapshot.get("ticket"):
        AgentRequest.objects.filter(
            pk=snapshot["ticket"], tested=snapshot["sha"], state=old
        ).update(state=new, updated_at=timezone.now())


@transaction.atomic
def monitor():
    ReleaseState.objects.get_or_create(pk=1)
    state = ReleaseState.objects.select_for_update().get(pk=1)
    if state.phase in ("stable", "broken"):
        ReleaseState.objects.filter(pk=1).update(updated_at=timezone.now())
        return
    if healthy(state):
        if state.phase == "deploying":
            mark(state.active, "deploying", "deployed")
            state.message = f"提案 #{state.active['ticket']} 已部署，網頁與排程皆已就緒"
        elif state.phase == "rollback":
            mark(state.fallback["active"], "deployed", "rolled_back")
            if not state.active.get("files"):
                # A clean rollback must not pin the base image across future upgrades.
                state.active = {}
            state.message = "已回復上一版，網頁與排程皆已就緒"
        else:
            state.message = "健康檢查未通過，已自動回復原版本"
        state.phase = "stable"
        state.deadline = None
        state.fallback = {}
    elif state.deadline <= timezone.now():
        if state.phase == "recovering":
            state.phase = "broken"
            state.message = "回復後仍無法確認服務，請檢查容器狀態"
        else:
            if state.phase == "deploying":
                mark(state.active, "deploying", "deploy_failed")
            state.active = state.fallback["active"]
            state.previous = state.fallback["previous"]
            state.fallback = {}
            switch(state, "recovering", "健康檢查逾時，自動回復中")
    else:
        return
    state.save()
    Audit.objects.create(action=state.message[:80])
