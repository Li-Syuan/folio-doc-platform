import difflib
from pathlib import Path
import uuid
from datetime import datetime, timezone as datetime_timezone
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User, Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import HttpResponse, JsonResponse, FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from .models import (
    Document,
    Review,
    Version,
    Draft,
    FileDeletion,
    Audit,
    MaintenancePolicy,
    MaintenanceJob,
)
from .services import require, allowed, visible, extract, save_version
from . import maintenance
from .maintenance_lock import lock


def pending(doc):
    return doc.reviews.filter(status="pending").exists()


@login_required
def reviews(request):
    return render(
        request,
        "reviews.html",
        {
            "reviews": Review.objects.filter(
                document__in=visible(request.user)
            ).select_related("document", "version", "reviewer", "submitted_by")[:100]
        },
    )


@login_required
@require_POST
def submit_review(request, pk):
    with transaction.atomic():
        doc = get_object_or_404(Document.objects.select_for_update(), pk=pk)
        require(request.user, doc, "edit")
        if hasattr(doc, "form_record"):
            return HttpResponse("請使用特殊表單簽核流程。", status=409)
        if (
            pending(doc)
            or doc.office_busy
            or request.POST.get("revision") != str(doc.revision)
        ):
            return HttpResponse(
                "文件仍在共編、已送審或版本已變更；請重新整理。", status=409
            )
        reviewer = get_object_or_404(
            User, pk=request.POST.get("reviewer"), is_active=True
        )
        if reviewer == request.user or not allowed(reviewer, doc):
            return HttpResponse("請指定另一位有閱讀權限的成員。", status=400)
        Review.objects.create(
            document=doc,
            version=doc.versions.first(),
            submitted_by=request.user,
            reviewer=reviewer,
            note=request.POST.get("note", "")[:4000],
        )
        Audit.objects.create(
            document=doc,
            user=request.user,
            action=f"送審 v{doc.revision} → {reviewer.username}"[:80],
        )
    return redirect("detail", pk=pk)


@login_required
@require_POST
def decide_review(request, pk, review_id):
    with transaction.atomic():
        doc = get_object_or_404(Document.objects.select_for_update(), pk=pk)
        require(request.user, doc)
        review = get_object_or_404(Review, document=doc, pk=review_id)
        if review.status != "pending" or review.version.number != doc.revision:
            return HttpResponse("審批已處理或版本已變更。", status=409)
        action = request.POST.get("action")
        if action == "cancelled":
            if (
                request.user.pk not in (review.submitted_by_id, doc.owner_id)
                and not request.user.is_superuser
            ):
                raise PermissionDenied
        elif action in ("approved", "rejected"):
            if (
                request.user.pk != review.reviewer_id
                or request.user.pk == review.submitted_by_id
            ):
                raise PermissionDenied
        else:
            return HttpResponse(status=400)
        note = request.POST.get("note", "").strip()[:4000]
        if action == "rejected" and not note:
            return HttpResponse("退回請填寫原因。", status=400)
        review.status, review.decision_note, review.decided_at = (
            action,
            note,
            timezone.now(),
        )
        review.save()
        Audit.objects.create(
            document=doc,
            user=request.user,
            action=f"{review.get_status_display()} v{review.version.number}",
        )
    return redirect("detail", pk=pk)


def projection(version):
    """Bounded, content-oriented diff; never emit uploaded HTML as markup."""
    suffix = Path(version.filename).suffix.lower()
    with version.file.open("rb") as source:
        if suffix == ".xlsx":
            from openpyxl import load_workbook

            book = load_workbook(source, read_only=True, data_only=False)
            lines = []
            for sheet in book:
                lines.append(f"[工作表] {sheet.title}")
                for row in sheet.iter_rows(
                    max_row=min(sheet.max_row or 1, 2000),
                    max_col=min(sheet.max_column or 1, 50),
                ):
                    for cell in row:
                        if cell.value is not None:
                            lines.append(
                                f"{sheet.title}!{cell.coordinate} = {cell.value}"
                            )
                if len(lines) > 10000:
                    break
            book.close()
        elif suffix == ".pptx":
            from pptx import Presentation

            lines = []
            for number, slide in enumerate(Presentation(source).slides, 1):
                lines.append(f"[投影片 {number}]")
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        lines.extend(shape.text.splitlines())
                    if shape.has_table:
                        lines.extend(
                            " | ".join(c.text for c in row.cells)
                            for row in shape.table.rows
                        )
        elif suffix == ".docx":
            from docx import Document as Word

            doc = Word(source)
            lines = [p.text for p in doc.paragraphs]
            lines += [
                " | ".join(c.text for c in row.cells)
                for table in doc.tables
                for row in table.rows
            ]
            lines.append(f"[分頁符號] {doc.element.xml.count('w:type="page"')}")
        else:
            lines = version.text.splitlines()
    return [line[:2000] for line in lines[:10000]]


@login_required
def compare(request, pk):
    doc = get_object_or_404(Document, pk=pk)
    require(request.user, doc)
    try:
        before = int(request.GET.get("from", max(1, doc.revision - 1)))
        after = int(request.GET.get("to", doc.revision))
    except ValueError:
        return HttpResponse(status=400)
    left = get_object_or_404(Version, document=doc, number=before)
    right = get_object_or_404(Version, document=doc, number=after)
    lines = list(
        difflib.unified_diff(
            projection(left),
            projection(right),
            fromfile=f"v{before}: {left.filename}",
            tofile=f"v{after}: {right.filename}",
            lineterm="",
        )
    )
    return render(
        request,
        "compare.html",
        {
            "doc": doc,
            "versions": doc.versions.all(),
            "before": before,
            "after": after,
            "diff": "\n".join(lines[:20000]),
        },
    )


@login_required
def drafts(request):
    policy = MaintenancePolicy.objects.filter(pk=1).first()
    return render(
        request,
        "drafts.html",
        {
            "drafts": Draft.objects.filter(owner=request.user),
            "draft_days": policy.draft_days if policy else 7,
        },
    )


def draft_blob(request):
    uploaded = request.FILES.get("file")
    if uploaded:
        data, name = uploaded.read(25 * 1024 * 1024 + 1), Path(uploaded.name).name
    else:
        data, name = request.POST.get("text", "").encode(), "draft.md"
        if len(data) > 200000:
            raise ValidationError("文字草稿上限為 200 KB。")
    extract(data, name)
    return data, name


@login_required
@require_POST
def create_draft(request):
    try:
        data, name = draft_blob(request)
        title = request.POST.get("title", "").strip()
        if not 0 < len(title) <= 180:
            raise ValidationError("請填寫 1–180 字的草稿名稱。")
        draft = Draft(owner=request.user, title=title, filename=name)
        draft.file.save(uuid.uuid4().hex + Path(name).suffix.lower(), ContentFile(data))
    except Exception:
        return HttpResponse("草稿內容或格式不正確。", status=400)
    return redirect("draft-detail", pk=draft.pk)


@login_required
def draft_detail(request, pk):
    draft = get_object_or_404(Draft, pk=pk, owner=request.user)
    text = None
    if Path(draft.filename).suffix.lower() in {".txt", ".md"}:
        with draft.file.open("rb") as source:
            text = source.read().decode()
    groups = (
        Group.objects.all() if request.user.is_superuser else request.user.groups.all()
    )
    return render(
        request,
        "draft_detail.html",
        {"draft": draft, "text": text, "departments": groups},
    )


@login_required
@require_POST
def save_draft(request, pk):
    with transaction.atomic():
        draft = get_object_or_404(
            Draft.objects.select_for_update(), pk=pk, owner=request.user
        )
        if request.POST.get("revision") != str(draft.revision):
            return JsonResponse(
                {"error": "草稿已有較新版本，請重新開啟以免覆蓋。"}, status=409
            )
        if Path(draft.filename).suffix.lower() not in {".md", ".txt"}:
            return JsonResponse({"error": "此格式請重新上傳草稿。"}, status=400)
        data = request.POST.get("text", "").encode()
        if len(data) > 200000:
            return JsonResponse({"error": "文字草稿上限為 200 KB。"}, status=400)
        previous = draft.file.name
        draft.file.save(uuid.uuid4().hex + ".md", ContentFile(data), save=False)
        draft.revision += 1
        draft.save()
        FileDeletion.objects.get_or_create(name=previous)
    return JsonResponse(
        {"revision": draft.revision, "saved_at": draft.updated_at.isoformat()}
    )


@login_required
@require_POST
def publish_draft(request, pk):
    groups = (
        Group.objects.all() if request.user.is_superuser else request.user.groups.all()
    )
    group = get_object_or_404(groups, pk=request.POST.get("department"))
    with transaction.atomic():
        draft = get_object_or_404(
            Draft.objects.select_for_update(), pk=pk, owner=request.user
        )
        if request.POST.get("revision") != str(draft.revision):
            return HttpResponse("草稿版本已更新，請重新整理後發布。", status=409)
        doc = Document.objects.create(
            title=draft.title, department=group, owner=request.user
        )
        with draft.file.open("rb") as source:
            save_version(doc, source.read(), draft.filename, request.user)
        FileDeletion.objects.get_or_create(name=draft.file.name)
        draft.delete()
    return redirect("detail", pk=doc.pk)


def require_admin(user):
    if not user.is_superuser:
        raise PermissionDenied


@login_required
def maintenance_page(request):
    require_admin(request.user)
    from workflows import governance

    policy, _ = MaintenancePolicy.objects.get_or_create(pk=1)
    from django.conf import settings

    heartbeat = Path(settings.MAINTENANCE_ROOT) / "heartbeat"
    last_tick = (
        datetime.fromtimestamp(heartbeat.stat().st_mtime, datetime_timezone.utc)
        if heartbeat.exists()
        else None
    )
    return render(
        request,
        "maintenance.html",
        {
            "policy": policy,
            "policy_version": governance.current("policy")[0],
            "jobs": MaintenanceJob.objects.all()[:30],
            "backups": maintenance.list_backups(),
            "preview": maintenance.cleanup_drafts(policy.draft_days, dry_run=True),
            "last_tick": last_tick,
            "scheduler_stale": not last_tick
            or (timezone.now() - last_tick).total_seconds() > 300,
        },
    )


@login_required
@require_POST
def maintenance_policy(request):
    require_admin(request.user)
    try:
        hours, keep, days = (
            int(request.POST[k]) for k in ("backup_hours", "backup_keep", "draft_days")
        )
        if not (1 <= hours <= 168 and 2 <= keep <= 100 and 7 <= days <= 365):
            raise ValueError()
    except (KeyError, ValueError):
        return HttpResponse(
            "備份間隔 1–168 小時，保留 2–100 份，草稿保留 7–365 天。", status=400
        )
    from workflows import governance

    with transaction.atomic():
        governance.lock_settings()
        data = {
            "backup_hours": hours,
            "backup_keep": keep,
            "draft_days": days,
            "backup_enabled": request.POST.get("backup_enabled") == "on",
            "cleanup_enabled": request.POST.get("cleanup_enabled") == "on",
        }
        number, previous = governance.current("policy")
        if previous != data or governance.initial("policy") != data:
            try:
                governance.publish(
                    request.user,
                    "policy",
                    data,
                    "調整備份與清理",
                    request.POST.get("base", number),
                )
            except ValidationError as exc:
                return HttpResponse(exc.messages[0], status=409)
    return redirect("maintenance")


@login_required
@require_POST
def maintenance_enqueue(request):
    require_admin(request.user)
    kind = request.POST.get("kind")
    if kind not in {"backup", "cleanup", "restore"}:
        return HttpResponse(status=400)
    name = request.POST.get("backup", "") if kind == "restore" else ""
    if kind == "restore":
        try:
            path = maintenance.backup_path(name)
        except ValueError:
            return HttpResponse(status=400)
        if not path.is_file() or request.POST.get("confirm") != "還原":
            return HttpResponse("請選擇有效備份並輸入「還原」。", status=400)
        if Document.objects.filter(office_busy=True).exists():
            return HttpResponse("請先關閉所有 Office 編輯器並等待回存。", status=409)
    with lock("queue"):
        existing = MaintenanceJob.objects.filter(kind=kind, status__in=["pending", "running"]).first()
        if existing and kind == "restore" and existing.backup_name != name:
            return HttpResponse("已有其他還原工作，請等待完成後再操作。", status=409)
        if not existing:
            MaintenanceJob.objects.create(kind=kind, backup_name=name, requested_by=request.user.username)
    return redirect("maintenance")


@login_required
def backup_download(request, name):
    require_admin(request.user)
    try:
        path = maintenance.backup_path(name)
        return FileResponse(path.open("rb"), as_attachment=True, filename=name)
    except (ValueError, FileNotFoundError):
        return HttpResponse(status=404)
