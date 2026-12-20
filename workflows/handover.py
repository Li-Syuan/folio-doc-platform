"""Prepare and commit an account departure without rewriting historical signatures."""

import json
from copy import deepcopy
from hashlib import sha256

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from documents.models import Audit, Document, Draft, Grant, Review
from documents.services import allowed

from . import governance, services
from .models import (
    AgentRequest,
    Delegation,
    Departure,
    FormApproval,
    FormCell,
    FormRecord,
)


def stamp(actor, data):
    encoded = json.dumps(data, sort_keys=True, default=str, ensure_ascii=False).encode()
    return salted_hmac(
        "handover", str(actor.pk) + sha256(encoded).hexdigest(), algorithm="sha256"
    ).hexdigest()


@transaction.atomic
def transfer(actor, former_id, successor_id, confirmation=None):
    if not actor.is_superuser:
        raise PermissionDenied
    governance.lock_settings()
    users = (
        User.objects.select_for_update()
        .filter(pk__in=[former_id, successor_id], is_active=True)
        .order_by("pk")
    )
    people = {u.pk: u for u in users}
    if len(people) != 2 or Departure.objects.filter(former_id__in=people).exists():
        raise ValidationError("請選擇兩個不同且在職的帳號")
    old, new = people[former_id], people[successor_id]
    if old.is_superuser or old.pk == actor.pk:
        raise ValidationError("不可移交自己或超級管理員帳號")
    # Editors are stored as JSON. Avoid backend-specific JSON containment queries.
    assigned = [
        doc
        for doc, editors in FormCell.objects.values_list(
            "record_id", "editors"
        ).iterator()
        if old.pk in editors
    ]
    affected = Document.objects.filter(
        Q(owner=old)
        | Q(pk__in=assigned)
        | Q(
            pk__in=FormApproval.objects.filter(reviewer=old, status="pending").values(
                "record_id"
            )
        )
        | Q(
            pk__in=Review.objects.filter(reviewer=old, status="pending").values(
                "document_id"
            )
        )
        | Q(pk__in=FormCell.objects.filter(lock_user=old).values("record_id"))
    )
    docs = {d.pk: d for d in affected.select_for_update().order_by("pk")}
    approvals = list(FormApproval.objects.filter(record_id__in=docs).order_by("pk"))
    forms = {f.pk: f for f in FormRecord.objects.filter(pk__in=docs)}
    reviews = list(
        Review.objects.filter(document_id__in=docs, status="pending").order_by("pk")
    )
    drafts = list(Draft.objects.select_for_update().filter(owner=old).order_by("pk"))
    cells = list(FormCell.objects.filter(record_id__in=docs).order_by("pk"))
    delegates = Delegation.objects.filter(
        Q(agent=old) | Q(principal=old), revoked=False
    )
    blockers = []
    now = timezone.now()
    revisions = {
        scope: governance.current(scope) for scope in ("org", "roles", "agents")
    }
    targets = [
        a for a in approvals if a.status == "pending" and a.reviewer_id == old.pk
    ]
    count = 0
    by_record = {}
    for a in approvals:
        by_record.setdefault(a.record_id, []).append(a)
    for doc in docs.values():
        if doc.office_busy:
            blockers.append(f"{doc.title} 仍在 Office 編輯")
        steps = by_record.get(doc.pk, [])
        if (
            doc.owner_id == old.pk
            and any(new.pk in (a.reviewer_id, a.acted_by_id) for a in steps)
            and forms.get(doc.pk)
            and forms[doc.pk].status != "approved"
        ):
            blockers.append(f"{doc.title} 接手人已有簽核職責")
        if any(a.reviewer_id == old.pk and a.status == "pending" for a in steps):
            if doc.owner_id in people or any(
                new.pk in (a.reviewer_id, a.acted_by_id) for a in steps
            ):
                blockers.append(f"{doc.title} 自簽或重複會簽")
            elif not allowed(new, doc):
                blockers.append(f"{doc.title} 缺少閱讀權或文件已到期")
    for rev in reviews:
        doc = docs[rev.document_id]
        if rev.reviewer_id == old.pk and (
            new.pk in (doc.owner_id, rev.submitted_by_id) or not allowed(new, doc)
        ):
            blockers.append(f"{doc.title} 文件審核衝突或缺少閱讀權")
        if doc.owner_id == old.pk and rev.reviewer_id in people:
            blockers.append(f"{doc.title} 移交後文件擁有者與審核者相同")
    for cell in cells:
        doc = docs[cell.record_id]
        if cell.lock_until and cell.lock_until > now:
            blockers.append(f"{doc.title} 仍有欄位鎖定")
        if old.pk in cell.editors and forms[cell.record_id].status != "approved":
            count += 1
            if doc.owner_id != old.pk and not allowed(new, doc, "edit"):
                blockers.append(f"{doc.title} 缺少欄位編輯權")
    org = deepcopy(revisions["org"][1])
    roles = deepcopy(revisions["roles"][1])
    agents = deepcopy(revisions["agents"][1])
    org["posts"].pop(str(old.pk), None)
    managers = 0
    for unit in org["units"].values():
        if unit["manager"] == old.pk:
            managers += 1
            unit["manager"] = new.pk
    role_count = 0
    for role in roles.values():
        if old.pk in role["members"]:
            role["members"].remove(old.pk)
            role_count += 1
    agents.pop(str(old.pk), None)
    grants = Grant.objects.filter(user=old)
    report = {
        "文件與單據所有權": sum(d.owner_id == old.pk for d in docs.values()),
        "草稿": len(drafts),
        "未完成表單簽核": len(targets),
        "待審文件": sum(r.reviewer_id == old.pk for r in reviews),
        "指派欄位": count,
        "主管職務": managers,
        "撤銷代理": delegates.count(),
        "撤銷角色": role_count,
        "撤銷個別授權": grants.count(),
    }
    snapshot = {
        "from": old.pk,
        "to": new.pk,
        "names": [old.username, new.username],
        "counts": report,
        "config": {k: v[0] for k, v in revisions.items()},
        "docs": [(d.pk, d.owner_id, d.revision, d.title) for d in docs.values()],
        "steps": [(a.pk, a.status, a.reviewer_id, a.acted_by_id) for a in approvals],
        "reviews": [(r.pk, r.reviewer_id) for r in reviews],
        "drafts": [(d.pk, d.revision) for d in drafts],
        "cells": [(c.pk, c.editors) for c in cells],
        "delegates": list(delegates.order_by("pk").values_list("pk", flat=True)),
        "grants": list(grants.order_by("pk").values_list("pk", flat=True)),
    }
    token = stamp(actor, snapshot)
    if confirmation is None:
        return {
            "former": old,
            "successor": new,
            "report": report,
            "blockers": sorted(set(blockers)),
            "token": token,
            "docs": list(docs.values()),
        }
    if blockers or not constant_time_compare(confirmation, token):
        raise ValidationError("交接內容已改變或有衝突，請重新預覽")
    for scope, data in [("org", org), ("roles", roles), ("agents", agents)]:
        base, prior = revisions[scope]
        if prior != data:
            governance.publish(actor, scope, data, f"離職交接 #{old.pk}", base)
    for d in docs.values():
        if d.owner_id == old.pk:
            d.owner = new
            d.save(update_fields=["owner"])
        if d.pk in forms:
            record = forms[d.pk]
            record.document = d
            services.record_event(
                record, actor, "handover", {"from": old.pk, "to": new.pk}
            )
        Audit.objects.create(
            document=d, user=actor, action=f"離職交接 #{old.pk} → #{new.pk}"
        )
    for cell in cells:
        if old.pk in cell.editors and forms[cell.record_id].status != "approved":
            cell.editors = list(
                dict.fromkeys(new.pk if uid == old.pk else uid for uid in cell.editors)
            )
            cell.save(update_fields=["editors"])
    FormApproval.objects.filter(pk__in=[s.pk for s in targets]).update(reviewer=new)
    Review.objects.filter(
        pk__in=[r.pk for r in reviews if r.reviewer_id == old.pk]
    ).update(reviewer=new)
    Draft.objects.filter(pk__in=[d.pk for d in drafts]).update(
        owner=new, updated_at=now
    )
    delegates.update(revoked=True)
    grants.delete()
    AgentRequest.objects.filter(
        author=old, state__in=["queued", "running", "ready", "approved"]
    ).update(state="cancelled", result="帳號已離職")
    old.groups.clear()
    old.user_permissions.clear()
    old.is_active = False
    old.is_staff = False
    old.set_unusable_password()
    old.save(update_fields=["is_active", "is_staff", "password"])
    Audit.objects.create(user=actor, action=f"完成離職交接 #{old.pk} → #{new.pk}")
    return Departure.objects.create(
        former=old, successor=new, actor=actor.username, report=report
    )
