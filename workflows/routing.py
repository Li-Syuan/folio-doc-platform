from datetime import timedelta

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from documents.models import Document
from documents.services import allowed, visible

from .models import Delegation, FormApproval, FormRecord
from .rules import matches


def stage_id(step):
    return step.stage or step.position


def current(steps):
    pending = [s for s in steps if s.status == "pending"]
    if not pending:
        return []
    return [s for s in pending if stage_id(s) == stage_id(pending[0])]


def live_delegations(now):
    return Delegation.objects.filter(
        starts__lte=now,
        ends__gt=now,
        revoked=False,
        principal__is_active=True,
        agent__is_active=True,
    )


def decision(user, record, steps, now, locking=False):
    if (
        record.status != "review"
        or record.document.owner_id == user.pk
        or not user.is_active
    ):
        return None
    group = current(steps)
    if any(s.acted_by_id == user.pk for s in steps):
        return None
    for step in group:
        if step.reviewer_id == user.pk:
            return step
    # A designated reviewer may not also sign another person's assignment.
    if any(s.reviewer_id == user.pk for s in steps):
        return None
    delegates = (
        live_delegations(now)
        .filter(agent=user, principal_id__in=[s.reviewer_id for s in group])
        .filter(
            Q(template_name="")
            | Q(template_name__isnull=True)
            | Q(template_name=record.template.name)
        )
    )
    if locking:
        delegates = delegates.select_for_update()
    ids = {d.principal_id for d in delegates}
    for step in group:
        if step.reviewer_id in ids and allowed(step.reviewer, record.document):
            return step
    return None


def start_stage(record, now):
    stages = record.definition.get("stages")
    if not stages:
        return
    for step in current(record.approvals.all()):
        minutes = stages[step.stage - 1].get("minutes", 0)
        if minutes and step.due_at is None:
            step.due_at = now + timedelta(minutes=minutes)
            step.remind_at = step.due_at
            step.save(update_fields=["due_at", "remind_at"])


def prepare(record, user):
    from .services import active_fields, record_event

    stages = record.definition.get("stages")
    if not stages:
        if not record.approvals.exists():
            raise ValidationError("尚未指定簽核人")
        record.approvals.update(
            status="pending", revision=None, decided_at=None, acted_by=None
        )
        return
    values = dict(record.cells.values_list("key", "value"))
    active = active_fields(record.definition, values)
    selected = [(i, s) for i, s in enumerate(stages, 1) if matches(s, active, values)]
    from .governance import resolve

    selected = resolve(selected, record.document.department_id)
    people = {
        u.pk: u
        for u in User.objects.filter(
            pk__in=[uid for _, s in selected for uid in s["reviewers"]], is_active=True
        )
    }
    record.approvals.all().delete()
    positions = []
    for index, stage in selected:
        for uid in stage["reviewers"]:
            if uid == record.document.owner_id:
                raise ValidationError("開單者不可簽核自己的單據，請管理員調整流程")
            if uid not in people or not allowed(people[uid], record.document):
                raise ValidationError(
                    f"「{stage['name']}」有簽核人已停用或無閱讀權，請先核對成員"
                )
            positions.append(
                FormApproval(
                    record=record,
                    position=len(positions) + 1,
                    stage=index,
                    stage_name=stage["name"],
                    reviewer_id=uid,
                )
            )
    if not positions:
        raise ValidationError("沒有符合的簽核關卡")
    FormApproval.objects.bulk_create(positions)
    start_stage(record, timezone.now())
    record_event(
        record,
        user,
        "route_selected",
        {
            "stages": [i for i, _ in selected],
            "reviewers": [s.reviewer_id for s in positions],
        },
    )


def inbox(user):
    now = timezone.now()
    principals = live_delegations(now).filter(agent=user).values("principal_id")
    candidates = FormApproval.objects.filter(
        Q(reviewer=user) | Q(reviewer_id__in=principals), status="pending"
    ).values("record_id")
    records = (
        FormRecord.objects.filter(
            pk__in=candidates, status="review", document__in=visible(user)
        )
        .select_related("document", "template")
        .prefetch_related("approvals__reviewer")
    )
    result = []
    for record in records:
        step = decision(user, record, list(record.approvals.all()), now)
        if step:
            step.overdue = bool(step.due_at and step.due_at <= now)
            step.record = record
            result.append(step)
    return sorted(
        result, key=lambda s: (not s.overdue, s.due_at is None, s.due_at or now)
    )


@transaction.atomic
def remind_one(pk, now, *, step_id=None, actor=None):
    from .services import record_event

    doc = Document.objects.select_for_update().get(pk=pk)
    record = FormRecord.objects.select_related("template").get(pk=pk)
    record.document = doc
    if (
        record.status != "review"
        or doc.archived
        or (doc.expires_at and doc.expires_at <= now)
    ):
        return 0
    count = 0
    steps = list(record.approvals.select_related("reviewer"))
    for step in current(steps):
        if step_id is not None and step.pk != step_id:
            continue
        if (
            not step.remind_at
            or step.remind_at > now
            or not allowed(step.reviewer, doc)
        ):
            continue
        interval = record.definition["stages"][step.stage - 1].get("repeat", 0)
        step.remind_at = now + timedelta(minutes=interval) if interval else None
        step.reminders += 1
        step.save(update_fields=["reminders", "remind_at"])
        record_event(
            record,
            actor,
            "approval_reminder",
            {
                "stage": step.stage,
                "reviewer": step.reviewer_id,
                "count": step.reminders,
            },
        )
        count += 1
    return count


def send_reminders():
    now = timezone.now()
    ids = (
        FormApproval.objects.filter(
            status="pending", record__status="review", remind_at__lte=now
        )
        .order_by()
        .values_list("record_id", flat=True)
        .distinct()
    )
    return sum(remind_one(pk, now) for pk in list(ids))
