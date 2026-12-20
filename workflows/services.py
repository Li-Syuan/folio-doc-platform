import hashlib
import json
import re
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from documents.models import Document
from documents.services import allowed, require, save_version

from . import routing, rules
from .models import FormApproval, FormCell, FormEvent, FormRecord


class Conflict(Exception):
    pass


def validate_definition(definition, publishing=False):
    fields = definition.get("fields", []) if isinstance(definition, dict) else []
    if not isinstance(fields, list) or not 1 <= len(fields) <= 100:
        raise ValidationError("版型需要 1–100 個欄位")
    names = {}
    for f in fields:
        if not isinstance(f, dict):
            raise ValidationError("欄位格式錯誤")
        key = f.get("key", "")
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", key)
            or key in names
        ):
            raise ValidationError("欄位代碼需唯一，僅限英文、數字與底線")
        if not isinstance(f.get("type", "text"), str) or f.get("type", "text") not in {
            "text",
            "textarea",
            "number",
            "date",
            "select",
            "multi",
        }:
            raise ValidationError("不支援的欄位型態")
        if (
            not isinstance(f.get("label"), str)
            or not f["label"].strip()
            or len(f["label"]) > 100
        ):
            raise ValidationError("欄位名稱需要 1–100 字")
        if not isinstance(f.get("required", False), bool) or not isinstance(
            f.get("attachment", False), bool
        ):
            raise ValidationError("必填與附件規則需為布林值")
        if f.get("type") in {"select", "multi"} and (
            not isinstance(f.get("options"), list)
            or not 1 <= len(f["options"]) <= 100
            or not all(
                isinstance(x, str)
                and x.strip()
                and len(x) <= 200
                and "\n" not in x
                and "\r" not in x
                for x in f["options"]
            )
            or len(set(f["options"])) != len(f["options"])
            or len("\n".join(f["options"])) > 20000
        ):
            raise ValidationError("選單需要 1–100 個不重複的單行選項")
        if "when" in f:
            rule = f["when"]
            if not isinstance(rule, dict) or not isinstance(rule.get("key"), str):
                raise ValidationError("顯示條件格式錯誤")
            parent = names.get(rule["key"])
            if (
                not parent
                or parent.get("type") not in ("select", "multi")
                or rule.get("value") not in parent["options"]
            ):
                raise ValidationError(
                    f"{f['label']} 的顯示條件必須使用前面選單的有效選項"
                )
        names[key] = f
    rules.validate_rules(definition, names, publishing)
    return definition


def active_fields(definition, values):
    """Published conditions can only depend on earlier, visible choices."""
    active = {}
    for field in definition["fields"]:
        rule = field.get("when")
        if rule and (
            rule["key"] not in active
            or rule["value"] not in values.get(rule["key"], "").split("\n")
        ):
            continue
        active[field["key"]] = field
    return active


def validate_submission(record):
    values = dict(record.cells.values_list("key", "value"))
    for key, field in active_fields(record.definition, values).items():
        validate_value(field, values[key], required=True)
        if field.get("attachment") and not record.attachments.exists():
            raise ValidationError(f"{field['label']} 顯示時需至少一份附件")
    if rules.computed(
        record.definition, values, active_fields(record.definition, values)
    ):
        raise ValidationError("計算欄位與目前數值不符，請重新儲存")


def validate_value(field, value, required=False):
    if not isinstance(value, str) or len(value) > 20000:
        raise ValidationError("欄位值須為文字且不超過 20,000 字")
    if required and field.get("required") and not value.strip():
        raise ValidationError(f"{field['label']} 為必填")
    if value and field.get("type") == "number":
        try:
            if not Decimal(value).is_finite():
                raise InvalidOperation()
        except InvalidOperation:
            raise ValidationError(f"{field['label']} 必須是數值")
    if value and field.get("type") == "date":
        from datetime import date

        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValidationError("日期格式應為 YYYY-MM-DD")
    if value and field.get("type") == "select" and value not in field["options"]:
        raise ValidationError("選項不在版型定義中")
    if value and field.get("type") == "multi":
        items = value.split("\n")
        if len(set(items)) != len(items) or not set(items).issubset(field["options"]):
            raise ValidationError("多選項目重複或不在版型定義中")


def event_digest(event):
    payload = {
        "record": str(event.record_id),
        "actor": event.actor,
        "action": event.action,
        "revision": event.revision,
        "detail": event.detail,
        "time": event.created_at.isoformat(),
        "previous": event.previous_hash,
    }
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def record_event(record, user, action, detail=None):
    # All callers hold the parent Document row lock.
    previous = record.events.order_by("-id").first()
    item = FormEvent(
        record=record,
        actor=user.username if user else "system",
        action=action,
        revision=record.document.revision,
        detail=detail or {},
        previous_hash=previous.digest if previous else "",
    )
    item.digest = event_digest(item)
    item.save()
    return item


def snapshot(record, user):
    values = dict(record.cells.order_by("key").values_list("key", "value"))
    active = active_fields(record.definition, values)
    payload = {
        "format": "folio.form.v1",
        "template": record.template.name,
        "template_version": record.template.version,
        "definition": record.definition,
        "values": {key: value for key, value in values.items() if key in active},
        "attachments": [
            {"id": str(a.pk), "filename": a.filename, "sha256": a.sha256}
            for a in record.attachments.all()
        ],
    }
    save_version(
        record.document,
        json.dumps(payload, ensure_ascii=False, indent=2).encode(),
        "form-snapshot.md",
        user,
    )


def invalidate_approvals(record, user):
    if record.status == "review":
        if record.definition.get("stages"):
            # The new content may require a different route. Do not retain a
            # pending task or a deadline for the previous revision.
            record.approvals.all().delete()
            record.status = "draft"
            record.save(update_fields=["status"])
            record_event(record, user, "route_reset", {"reason": "content_changed"})
            return
        if record.approvals.filter(status="approved").exists():
            record_event(
                record, user, "approvals_invalidated", {"reason": "content_changed"}
            )
        record.approvals.update(
            status="pending", revision=None, decided_at=None, acted_by=None
        )


@transaction.atomic
def create_record(
    user,
    template,
    title,
    department,
    values=None,
    editors=None,
    reviewers=None,
    source_import=None,
    source_unid="",
    source_items=None,
):
    definition = validate_definition(template.definition)
    if not 1 <= len(title.strip()) <= 180:
        raise ValidationError("請填寫單據名稱")
    doc = Document.objects.create(
        title=title,
        owner=user,
        department=department,
        retention_until=timezone.localdate() + timedelta(days=365 * 20 + 5),
    )
    record = FormRecord.objects.create(
        document=doc,
        template=template,
        definition=definition,
        source_import=source_import,
        source_unid=source_unid or None,
        source_items=source_items or {},
    )
    initial = {
        f["key"]: str((values or {}).get(f["key"], "")) for f in definition["fields"]
    }
    calculated = rules.computed(
        definition, initial.copy(), active_fields(definition, initial)
    )
    initial.update(calculated)
    for field in definition["fields"]:
        value = initial[field["key"]]
        validate_value(field, value)
        FormCell.objects.create(
            record=record,
            key=field["key"],
            value=value,
            editors=(editors or {}).get(field["key"], []),
        )
    for pos, reviewer in enumerate(reviewers or [], 1):
        if (
            reviewer.pk == user.pk
            or not reviewer.is_active
            or not allowed(reviewer, doc)
        ):
            raise ValidationError("簽核人需為另一位有閱讀權限的有效成員")
        FormApproval.objects.create(record=record, reviewer=reviewer, position=pos)
    snapshot(record, user)
    record_event(
        record,
        user,
        "created",
        {"source_unid": source_unid, "template_version": template.version},
    )
    return record


def can_edit_cell(user, record, cell):
    return (
        record.status != "approved"
        and not any(
            f.get("formula") and f["key"] == cell.key
            for f in record.definition["fields"]
        )
        and allowed(user, record.document, "edit")
        and (not cell.editors or user.pk in cell.editors)
    )


def get_locked(user, pk):
    doc = Document.objects.select_for_update().get(pk=pk)
    require(user, doc)
    return FormRecord.objects.select_related("template").get(document=doc), doc


@transaction.atomic
def cell_action(
    user,
    pk,
    key,
    action,
    client,
    session,
    token=None,
    revision=None,
    value=None,
    activity=False,
):
    record, doc = get_locked(user, pk)
    record.document = doc
    cell = record.cells.get(key=key)
    if not can_edit_cell(user, record, cell):
        raise PermissionDenied
    values = dict(record.cells.values_list("key", "value"))
    active_keys = active_fields(record.definition, values)
    if action != "release" and key not in active_keys:
        raise PermissionDenied
    try:
        uuid.UUID(client)
    except (ValueError, TypeError, AttributeError):
        raise ValidationError("缺少有效的分頁識別碼")
    now = timezone.now()
    active = (
        cell.lock_until
        and cell.lock_until > now
        and cell.last_activity
        and cell.last_activity > now - timedelta(minutes=30)
    )
    same = (
        cell.lock_user_id == user.pk
        and cell.lock_session == session
        and cell.lock_client == client
    )
    if action == "acquire":
        if active and not same:
            raise Conflict("此格由其他連線編輯中")
        if not (active and same):
            cell.lock_token = uuid.uuid4()
            cell.last_activity = now
            record_event(record, user, "cell_locked", {"field": key})
        cell.lock_user = user
        cell.lock_session = session
        cell.lock_client = client
        cell.lock_until = now + timedelta(seconds=120)
        cell.save()
        return {
            "token": str(cell.lock_token),
            "revision": cell.revision,
            "value": cell.value,
            "expires_at": cell.lock_until.isoformat(),
        }
    if not active or not same or str(cell.lock_token) != str(token):
        raise Conflict("欄位鎖已失效；請保留修改內容並重新取得編輯權")
    if action == "renew":
        if activity is True:
            cell.last_activity = now
        cell.lock_until = min(
            now + timedelta(seconds=120), cell.last_activity + timedelta(minutes=30)
        )
        cell.save(update_fields=["lock_until", "last_activity"])
        return {"expires_at": cell.lock_until.isoformat()}
    if action == "save":
        if str(revision) != str(cell.revision):
            raise Conflict("此格版本已更新")
        field = active_keys[key]
        validate_value(field, value)
        values[key] = value
        hidden = active_keys.keys() - active_fields(record.definition, values).keys()
        if hidden and record.cells.filter(key__in=hidden, lock_until__gt=now).exists():
            raise Conflict("變更會隱藏編輯中的欄位，請先儲存或釋放該格")
        before = cell.value
        cell.value = value
        cell.revision += 1
        cell.save(update_fields=["value", "revision"])
        changes = rules.computed(
            record.definition, values, active_fields(record.definition, values)
        )
        for result in record.cells.filter(key__in=changes):
            result.value = changes[result.key]
            result.revision += 1
            result.save(update_fields=["value", "revision"])
        invalidate_approvals(record, user)
        snapshot(record, user)
        record_event(
            record,
            user,
            "cell_saved",
            {
                "field": key,
                "before": before,
                "after": value,
                "cell_revision": cell.revision,
                "computed": changes,
            },
        )
    elif action != "release":
        raise ValidationError("不支援的操作")
    cell.lock_user = None
    cell.lock_token = None
    cell.lock_until = None
    cell.lock_session = ""
    cell.lock_client = ""
    cell.save()
    return {"revision": cell.revision, "document_revision": doc.revision}


@transaction.atomic
def transition(
    user, pk, action, revision, note="", step_id=None, *, require_task=False
):
    record, doc = get_locked(user, pk)
    record.document = doc
    if str(doc.revision) != str(revision):
        raise Conflict("單據已更新，請重新核對內容")
    if (
        action in {"submit", "approve", "reject"}
        and record.cells.filter(lock_until__gt=timezone.now()).exists()
    ):
        raise Conflict("仍有欄位編輯中，請先儲存或釋放")
    detail = {}
    if action == "submit":
        require(user, doc, "edit")
        if record.status not in {"draft", "rejected"}:
            raise Conflict("目前不可送審")
        validate_submission(record)
        routing.prepare(record, user)
        record.status = "review"
    elif action in {"approve", "reject"}:
        steps = list(record.approvals.select_related("reviewer"))
        if record.status != "review" or not routing.current(steps):
            raise Conflict("目前沒有待簽核步驟")
        step = routing.decision(user, record, steps, timezone.now(), locking=True)
        if not step:
            raise PermissionDenied
        if (
            step_id is not None or (require_task and record.definition.get("stages"))
        ) and str(step_id) != str(step.pk):
            raise Conflict("簽核任務已更新，請重新核對")
        detail = {
            "reviewer": step.reviewer_id,
            "actor": user.pk,
            "stage": routing.stage_id(step),
            "delegated": step.reviewer_id != user.pk,
        }
        if action == "approve":
            validate_submission(record)
        if action == "reject" and not note.strip():
            raise ValidationError("退回需填寫原因")
        step.status = "approved" if action == "approve" else "rejected"
        step.revision = doc.revision
        step.decided_at = timezone.now()
        step.acted_by = user
        step.remind_at = None
        step.save()
        if action == "reject":
            record.status = "rejected"
        elif not record.approvals.filter(status="pending").exists():
            record.status = "approved"
        else:
            routing.start_stage(record, timezone.now())
    elif action == "reopen":
        if doc.owner_id != user.pk and not user.is_superuser:
            raise PermissionDenied
        record.status = "draft"
        if record.definition.get("stages"):
            record.approvals.all().delete()
        else:
            record.approvals.update(
                status="pending", revision=None, decided_at=None, acted_by=None
            )
    else:
        raise ValidationError("不支援的操作")
    record.save(update_fields=["status"])
    record_event(
        record, user, action, {"note": note[:4000], "status": record.status, **detail}
    )
    return record


@transaction.atomic
def drop_locks(user, pk, target):
    record, doc = get_locked(user, pk)
    record.document = doc
    if doc.owner_id != user.pk and not user.is_superuser:
        raise PermissionDenied
    count = record.cells.filter(lock_user_id=target).update(
        lock_user=None,
        lock_token=None,
        lock_until=None,
        lock_session="",
        lock_client="",
    )
    record_event(record, user, "locks_revoked", {"user": target, "count": count})
    return count
