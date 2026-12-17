from datetime import timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import uuid
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.utils import timezone
from documents.models import Document
from documents.services import save_version, require, allowed
from .models import FormRecord, FormCell, FormApproval, FormEvent


class Conflict(Exception):
    pass


def validate_definition(definition):
    fields = definition.get("fields", []) if isinstance(definition, dict) else []
    if not 1 <= len(fields) <= 100:
        raise ValidationError("版型需要 1–100 個欄位")
    names = set()
    for f in fields:
        key = f.get("key", "")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", key) or key in names:
            raise ValidationError("欄位代碼需唯一，僅限英文、數字與底線")
        names.add(key)
        if f.get("type", "text") not in {
            "text",
            "textarea",
            "number",
            "date",
            "select",
        }:
            raise ValidationError("不支援的欄位型態")
        if not isinstance(f.get("label"), str) or not 1 <= len(f["label"]) <= 100:
            raise ValidationError("欄位名稱需要 1–100 字")
        if f.get("type") == "select" and (
            not isinstance(f.get("options"), list)
            or not 1 <= len(f["options"]) <= 100
            or not all(isinstance(x, str) and len(x) <= 200 for x in f["options"])
        ):
            raise ValidationError("選單需要 1–100 個文字選項")
    return definition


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
    payload = {
        "format": "folio.form.v1",
        "template": record.template.name,
        "template_version": record.template.version,
        "definition": record.definition,
        "values": {c.key: c.value for c in record.cells.order_by("key")},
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
        if record.approvals.filter(status="approved").exists():
            record_event(
                record, user, "approvals_invalidated", {"reason": "content_changed"}
            )
        record.approvals.update(status="pending", revision=None, decided_at=None)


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
    for field in definition["fields"]:
        value = str((values or {}).get(field["key"], ""))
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
        field = next(f for f in record.definition["fields"] if f["key"] == key)
        validate_value(field, value)
        before = cell.value
        cell.value = value
        cell.revision += 1
        cell.save(update_fields=["value", "revision"])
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
def transition(user, pk, action, revision, note=""):
    record, doc = get_locked(user, pk)
    record.document = doc
    if str(doc.revision) != str(revision):
        raise Conflict("單據已更新，請重新核對內容")
    if (
        action in {"submit", "approve", "reject"}
        and record.cells.filter(lock_until__gt=timezone.now()).exists()
    ):
        raise Conflict("仍有欄位編輯中，請先儲存或釋放")
    if action == "submit":
        require(user, doc, "edit")
        if record.status not in {"draft", "rejected"}:
            raise Conflict("目前不可送審")
        if not record.approvals.exists():
            raise ValidationError("尚未指定簽核人")
        values = {c.key: c.value for c in record.cells.all()}
        for f in record.definition["fields"]:
            validate_value(f, values[f["key"]], required=True)
        record.approvals.update(status="pending", revision=None, decided_at=None)
        record.status = "review"
    elif action in {"approve", "reject"}:
        step = record.approvals.filter(status="pending").first()
        if record.status != "review" or not step:
            raise Conflict("目前沒有待簽核步驟")
        if step.reviewer_id != user.pk or doc.owner_id == user.pk:
            raise PermissionDenied
        if action == "reject" and not note.strip():
            raise ValidationError("退回需填寫原因")
        step.status = "approved" if action == "approve" else "rejected"
        step.revision = doc.revision
        step.decided_at = timezone.now()
        step.save()
        if action == "reject":
            record.status = "rejected"
        elif not record.approvals.filter(status="pending").exists():
            record.status = "approved"
    elif action == "reopen":
        if doc.owner_id != user.pk and not user.is_superuser:
            raise PermissionDenied
        record.status = "draft"
        record.approvals.update(status="pending", revision=None, decided_at=None)
    else:
        raise ValidationError("不支援的操作")
    record.save(update_fields=["status"])
    record_event(record, user, action, {"note": note[:4000], "status": record.status})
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
