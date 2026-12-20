"""Superuser queue and targeted interventions. Never send cell data to the console."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from documents.models import Document, Grant, MaintenanceJob
from documents.services import visible

from . import governance, routing, services
from .models import FormApproval, FormCell, FormEvent, FormRecord

TABS = {
    "tasks": "目前待簽",
    "late": "逾期待簽",
    "blocked": "權限異常",
    "locks": "編輯中的欄位",
    "records": "單據查詢",
    "events": "表單稽核",
}
STATES = {
    "draft": "草稿",
    "review": "簽核中",
    "approved": "已核准",
    "rejected": "已退回",
}


def pending(documents):
    # routing.current in SQL. Stage zero denotes a legacy, sequential task.
    earlier = FormApproval.objects.filter(
        record_id=OuterRef("record_id"),
        status="pending",
        position__lt=OuterRef("position"),
    ).filter(Q(stage=0) | ~Q(stage=OuterRef("stage")))
    membership = User.groups.through.objects.filter(
        user_id=OuterRef("reviewer_id"),
        group_id=OuterRef("record__document__department_id"),
    )
    grant = Grant.objects.filter(
        document_id=OuterRef("record_id"), user_id=OuterRef("reviewer_id")
    )
    return FormApproval.objects.filter(
        ~Exists(earlier),
        record__document__in=documents,
        record__status="review",
        status="pending",
    ).annotate(
        eligible=Q(reviewer__is_active=True)
        & ~Q(reviewer_id=F("record__document__owner_id"))
        & (Q(reviewer__is_superuser=True) | Exists(membership) | Exists(grant))
    )


def active_locks(now):
    return FormCell.objects.filter(
        lock_until__gt=now,
        last_activity__gt=now - timedelta(minutes=30),
        lock_user__isnull=False,
        lock_token__isnull=False,
    )


def fingerprint(cell):
    # Binds the confirmation to a single lease, even when the same user reconnects.
    return salted_hmac(
        "ops.release", f"{cell.pk}:{cell.lock_token}", algorithm="sha256"
    ).hexdigest()


def verify_chain(record):
    previous = ""
    count = 0
    # Freeze the upper bound so a concurrent append does not invalidate this pass.
    last = record.events.last()
    if not last:
        return False, "找不到稽核事件"
    for event in record.events.filter(pk__lte=last.pk).iterator(chunk_size=250):
        if event.previous_hash != previous or event.digest != services.event_digest(
            event
        ):
            return False, f"事件 #{event.pk} 的內容或前後順序不一致"
        previous = event.digest
        count += 1
    if previous != last.digest:
        return False, "稽核事件已變動，請重新檢查"
    return True, f"已核對 {count} 筆事件，雜湊鏈一致，至 #{last.pk}"


def health(now):
    try:
        stamp = (settings.MAINTENANCE_ROOT / "heartbeat").stat().st_mtime
        tick = datetime.fromtimestamp(stamp, UTC)
    except OSError:
        tick = None
    return {
        "tick": tick,
        "recent": tick and now - timedelta(minutes=3) <= tick <= now,
        "backup": MaintenanceJob.objects.filter(
            kind="backup", status="success"
        ).first(),
        "job": MaintenanceJob.objects.filter(kind="backup").first(),
    }


@login_required
@require_GET
@never_cache
def dashboard(request):
    caps = governance.capabilities(request.user)
    now = timezone.now()
    tab = request.GET.get("tab", "tasks" if "ops" in caps else "events")
    if ("audit" if tab == "events" else "ops") not in caps:
        raise PermissionDenied
    if tab not in TABS:
        raise Http404
    query = request.GET.get("q", "").strip()[:100]
    department = request.GET.get("department", "")
    status = request.GET.get("status", "")
    docs = visible(request.user)
    if department:
        docs = docs.filter(department__name=department[:150])
    records = FormRecord.objects.filter(document__in=docs)
    tasks = pending(docs)
    locks = active_locks(now).filter(record__document__in=docs)
    late = tasks.filter(due_at__lte=now)
    blocked = tasks.filter(eligible=False)
    counts = [
        ("tasks", tasks.count()),
        ("late", late.count()),
        ("blocked", blocked.count()),
        ("locks", locks.count()),
    ]
    scoped = verification = None
    if tab == "records":
        rows = (
            records.select_related(
                "document__department", "document__owner", "template"
            )
            .defer("definition", "source_items", "template__definition")
            .order_by("-document__updated_at", "pk")
        )
        if status in STATES:
            rows = rows.filter(status=status)
        search = (
            Q(document__owner__username__icontains=query)
            | Q(document__title__icontains=query)
            | Q(template__name__icontains=query)
        )
    else:
        if tab == "events":
            rows = (
                FormEvent.objects.filter(record__document__in=docs)
                .defer("detail")
                .order_by("-id")
            )
            if request.GET.get("record"):
                try:
                    scoped = records.select_related("document").get(
                        pk=UUID(request.GET["record"])
                    )
                except (ValueError, FormRecord.DoesNotExist):
                    raise Http404
                rows = rows.filter(record=scoped)
                if request.GET.get("verify") == "1":
                    verification = verify_chain(scoped)
            search = Q(actor__icontains=query) | Q(action__icontains=query)
        elif tab == "locks":
            rows = (
                locks.select_related("lock_user")
                .defer("value", "lock_session", "lock_client", "editors")
                .order_by("last_activity", "pk")
            )
            search = Q(lock_user__username__icontains=query) | Q(key__icontains=query)
        else:
            rows = (
                {"tasks": tasks, "late": late, "blocked": blocked}[tab]
                .select_related("reviewer")
                .order_by(F("due_at").asc(nulls_last=True), "pk")
            )
            search = Q(reviewer__username__icontains=query) | Q(
                stage_name__icontains=query
            )
        rows = rows.select_related("record__document__department").defer(
            "record__source_items", "record__definition"
        )
        search |= Q(record__document__title__icontains=query)
    if query:
        rows = rows.filter(search)
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    for row in page:
        if tab == "locks":
            row.confirmation = fingerprint(row)
        elif tab == "records":
            row.label = STATES.get(row.status, row.status)
        elif tab != "events":
            row.late = bool(row.due_at and row.due_at <= now)
            row.ready = row.eligible and row.remind_at and row.remind_at <= now
    return render(
        request,
        "operations.html",
        {
            "tab": tab,
            "tabs": {
                k: v
                for k, v in TABS.items()
                if ("audit" if k == "events" else "ops") in caps
            },
            "cards": [
                (key, TABS[key], count) for key, count in counts if "ops" in caps
            ],
            "page": page,
            "query": query,
            "status": status,
            "states": STATES,
            "department": department,
            "departments": Group.objects.order_by("name").values_list(
                "name", flat=True
            ),
            "scoped": scoped,
            "verification": verification,
            **(health(now) if request.user.is_superuser else {}),
        },
    )


def release(record, target, confirmation, user, now):
    cell = active_locks(now).filter(record=record, pk=target).first()
    if not cell or not constant_time_compare(fingerprint(cell), confirmation):
        return False
    detail = {"field": cell.key, "user": cell.lock_user_id}
    FormCell.objects.filter(pk=cell.pk).update(
        lock_user=None,
        lock_until=None,
        lock_token=None,
        lock_client="",
        lock_session="",
        last_activity=None,
    )
    services.record_event(record, user, "cell_revoked", detail)
    return True


@login_required
@require_POST
@transaction.atomic
def intervene(request, pk):
    action = request.POST.get("action")
    governance.require(request.user, "ops")
    governance.require(request.user, "release" if action == "release" else "remind")
    target = request.POST.get("target", "")
    if (
        action not in ("release", "remind")
        or not target.isascii()
        or not target.isdigit()
        or len(target) > 18
    ):
        return HttpResponseBadRequest("無效的操作或目標")
    try:
        record, doc = services.get_locked(request.user, pk)
    except (Document.DoesNotExist, FormRecord.DoesNotExist):
        raise Http404
    record.document = doc
    now = timezone.now()
    if action == "release":
        ok = release(
            record, int(target), request.POST.get("confirmation", ""), request.user, now
        )
        success = "已解除這個欄位的編輯鎖，使用者可以重新取得。"
        tab = "locks"
    else:
        ok = routing.remind_one(pk, now, step_id=int(target), actor=request.user)
        success = "已更新該筆待簽的站內催簽次數。"
        tab = "late"
    if ok:
        messages.success(request, success)
    else:
        messages.warning(request, "狀態已變更或尚未到催簽時間，未執行操作。")
    return redirect(reverse("operations") + "?tab=" + tab)
