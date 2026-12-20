import hashlib
import json
import uuid
from datetime import datetime
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from documents.models import Audit, Document, Grant
from documents.services import allowed, require, visible

from . import governance, previews, routing, rules, services
from .dxl import parse_dxl
from .models import Attachment, Delegation, DxlImport, FormRecord, FormTemplate


def api(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except services.Conflict as e:
            return JsonResponse({"error": str(e)}, status=409)
        except (ValidationError, ValueError, TypeError, KeyError) as e:
            return JsonResponse(
                {
                    "error": "；".join(e.messages)
                    if isinstance(e, ValidationError)
                    else "輸入格式不正確"
                },
                status=400,
            )
        except ObjectDoesNotExist:
            return JsonResponse({"error": "找不到指定資料"}, status=404)
        except PermissionDenied:
            return JsonResponse({"error": "沒有此操作權限"}, status=403)

    return wrapped


@login_required
def index(request):
    catalog = {}
    for edition in FormTemplate.objects.order_by("name", "-version"):
        catalog.setdefault(edition.name, edition)
    return render(
        request,
        "forms/index.html",
        {
            "records": FormRecord.objects.filter(document__in=visible(request.user))
            .select_related("document", "template")
            .order_by("-document__updated_at")[:200],
            "templates": list(catalog.values()),
        },
    )


@login_required
def tasks(request):
    return JsonResponse(
        {
            "tasks": [
                {
                    "url": f"/forms/{s.record_id}/",
                    "title": s.record.document.title,
                    "stage": s.stage_name or str(s.position),
                    "principal": s.reviewer.username,
                    "overdue": s.overdue,
                    "reminders": s.reminders,
                    "due": timezone.localtime(s.due_at).strftime("%Y/%m/%d %H:%M")
                    if s.due_at
                    else "",
                }
                for s in routing.inbox(request.user)
            ]
        },
        headers={"Cache-Control": "private, no-store"},
    )


@login_required
@require_POST
@api
def simulate(request):
    if not (
        request.user.has_perm("workflows.add_formtemplate")
        or "design" in governance.capabilities(request.user)
    ):
        raise PermissionDenied
    body = json.loads(request.body)
    if not isinstance(body, dict) or not isinstance(body.get("values"), dict):
        raise ValidationError("試填資料格式錯誤")
    definition = services.validate_definition(body["definition"], publishing=True)
    values = {f["key"]: body["values"].get(f["key"], "") for f in definition["fields"]}
    for f in definition["fields"]:
        if not f.get("formula"):
            services.validate_value(f, values[f["key"]])
    active = services.active_fields(definition, values)
    rules.computed(definition, values, active)
    calculated = {k: values[k] for k, f in active.items() if f.get("formula")}
    try:
        selected = [
            (i, s)
            for i, s in enumerate(definition.get("stages", []), 1)
            if rules.matches(s, active, values)
        ]
        route = [stage["name"] for _, stage in selected]
        if body.get("department"):
            resolved = governance.resolve(selected, int(body["department"]))
            names = dict(
                User.objects.filter(is_active=True).values_list("pk", "username")
            )
            route = [
                s["name"]
                + "（"
                + "、".join(names.get(uid, "帳號已停用") for uid in s["reviewers"])
                + "）"
                for _, s in resolved
            ]
    except ValidationError as exc:
        return JsonResponse({"calculated": calculated, "message": exc.messages[0]})
    return JsonResponse(
        {"calculated": calculated, "message": " → ".join(route) or "由開單者指定簽核人"}
    )


@login_required
def delegations(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    error = ""
    if request.method == "POST":
        try:
            with transaction.atomic():
                if request.POST.get("revoke"):
                    row = Delegation.objects.select_for_update().get(
                        pk=int(request.POST["revoke"]), revoked=False
                    )
                    row.revoked = True
                    row.save(update_fields=["revoked"])
                    verb = "撤銷代理"
                else:
                    principal = User.objects.select_for_update().get(
                        pk=int(request.POST["principal"]), is_active=True
                    )
                    agent = User.objects.get(
                        pk=int(request.POST["agent"]), is_active=True
                    )
                    name = request.POST.get("template", "")
                    if name and not FormTemplate.objects.filter(name=name).exists():
                        raise ValidationError("版型不存在")
                    starts, ends = [
                        timezone.make_aware(
                            datetime.strptime(request.POST[x], "%Y-%m-%dT%H:%M")
                        )
                        for x in ("starts", "ends")
                    ]
                    if starts >= ends or ends <= timezone.now() or principal == agent:
                        raise ValidationError("請指定不同帳號及有效的起訖時間")
                    overlap = Delegation.objects.filter(
                        principal=principal,
                        revoked=False,
                        starts__lt=ends,
                        ends__gt=starts,
                    )
                    if name:
                        overlap = overlap.filter(
                            template_name__in=["", name]
                        ) | overlap.filter(template_name__isnull=True)
                    if overlap.exists():
                        raise ValidationError("此簽核人的代理時段已重疊")
                    row = Delegation.objects.create(
                        principal=principal,
                        agent=agent,
                        template_name=name,
                        starts=starts,
                        ends=ends,
                    )
                    verb = "設定代理"
                Audit.objects.create(
                    user=request.user,
                    action=f"{verb} #{row.pk} · {row.principal_id} → {row.agent_id}",
                )
            return redirect("form-delegations")
        except (KeyError, ValueError, ObjectDoesNotExist, ValidationError) as exc:
            error = (
                exc.messages[0]
                if isinstance(exc, ValidationError)
                else "請確認帳號與時間"
            )
    return render(
        request,
        "forms/delegations.html",
        {
            "error": error,
            "people": User.objects.filter(is_active=True).order_by("username"),
            "names": FormTemplate.objects.values_list("name", flat=True).distinct(),
            "rows": Delegation.objects.select_related("principal", "agent").order_by(
                "-id"
            ),
            "now": timezone.now(),
        },
    )


@login_required
def template_new(request, template_id=None):
    if not (
        request.user.has_perm("workflows.add_formtemplate")
        or "design" in governance.capabilities(request.user)
    ):
        raise PermissionDenied
    source = get_object_or_404(FormTemplate, pk=template_id) if template_id else None
    editions = (
        FormTemplate.objects.filter(name=source.name).order_by("-version")
        if source
        else FormTemplate.objects.none()
    )
    latest = editions.first()
    if request.method == "POST":
        try:
            definition = services.validate_definition(
                json.loads(request.POST["definition"]), publishing=True
            )
            name = request.POST.get("name", "").strip()
            if not 1 <= len(name) <= 180 or (source and name != source.name):
                raise ValidationError("請填寫版型名稱")
            if latest and request.POST.get("base") != str(latest.pk):
                return JsonResponse(
                    {"error": "已有更新版本，請重新開啟設計器核對後發布。"}, status=409
                )
            if not source and FormTemplate.objects.filter(name=name).exists():
                return JsonResponse(
                    {"error": "名稱已存在，請從該版型進入設計表單。"}, status=409
                )
            version = latest.version + 1 if latest else 1
            # The primary key serializes simultaneous publications, including V1.
            with transaction.atomic():
                edition = FormTemplate.objects.create(
                    id=uuid.uuid5(
                        uuid.NAMESPACE_URL, f"folio:template:{name}:{version}"
                    ),
                    name=name,
                    definition=definition,
                    version=version,
                )
                Audit.objects.create(
                    user=request.user, action=f"發布表單版型 v{version} · {edition.pk}"
                )
            return redirect("forms")
        except IntegrityError:
            return JsonResponse({"error": "版本已發布，請重新開啟設計器。"}, status=409)
        except (ValueError, KeyError, ValidationError, RecursionError) as e:
            return JsonResponse(
                {
                    "error": "、".join(e.messages)
                    if isinstance(e, ValidationError)
                    else "版型格式無效"
                },
                status=400,
            )
    return render(
        request,
        "forms/template.html",
        {
            "source": source,
            "departments": Group.objects.order_by("name"),
            "staff_choices": list(
                User.objects.filter(is_active=True)
                .order_by("username")
                .values("id", "username")
            ),
            "source_choices": [
                {
                    "id": str(t.pk),
                    "title": f"{t.name} · v{t.version}",
                    "fields": [
                        {
                            "key": f["key"],
                            "label": f["label"],
                            "type": f.get("type", "text"),
                        }
                        for f in t.definition["fields"]
                    ],
                }
                for t in FormTemplate.objects.order_by("name", "-version")
            ],
            "editions": editions,
            "latest": latest,
            "next_version": latest.version + 1 if latest else 1,
            "definition": source.definition
            if source
            else {
                "fields": [
                    {
                        "key": "subject",
                        "type": "text",
                        "label": "申請主旨",
                        "required": True,
                    }
                ]
            },
        },
    )


@login_required
def create(request, template_id):
    template = get_object_or_404(FormTemplate, pk=template_id)
    stages = template.definition.get("stages", [])
    lookup = template.definition.get("lookup")
    if FormTemplate.objects.filter(
        name=template.name, version__gt=template.version
    ).exists():
        return HttpResponse("版型已更新，請回表單工作台選擇最新版開單。", status=409)
    groups = (
        Group.objects.all() if request.user.is_superuser else request.user.groups.all()
    )
    error = ""
    if request.method == "POST":
        try:
            group = get_object_or_404(groups, pk=request.POST.get("department"))
            reviewers = list(
                User.objects.filter(
                    pk__in=request.POST.getlist("reviewers"), is_active=True
                ).order_by("pk")
            )
            if stages and request.POST.getlist("reviewers"):
                raise ValidationError("此版型依管理員設定簽核，不可自行更改")
            if not reviewers and not stages:
                raise ValidationError("請至少指定一位簽核人")
            readers = list(
                User.objects.filter(
                    pk__in=request.POST.getlist("readers"), is_active=True
                )
            )
            editors = list(
                User.objects.filter(
                    pk__in=request.POST.getlist("editors"), is_active=True
                )
            )
            # Creation gives selected participants explicit read/edit grants.
            with transaction.atomic():
                values, provenance = {}, {}
                if lookup:
                    values, provenance = rules.import_values(
                        request.user, lookup, request.POST.get("source"), group
                    )
                record = services.create_record(
                    request.user,
                    template,
                    request.POST.get("title", ""),
                    group,
                    values=values,
                )
                if provenance:
                    services.record_event(
                        record, request.user, "fields_imported", provenance
                    )
                for user in {u.pk: u for u in editors + reviewers + readers}.values():
                    if user.pk != request.user.pk:
                        Grant.objects.create(
                            document=record.document,
                            user=user,
                            edit=user in editors,
                            download=False,
                        )
                for pos, reviewer in enumerate(reviewers, 1):
                    if reviewer.pk == request.user.pk:
                        raise ValidationError("開單者不可簽核自己的單據")
                    record.approvals.create(reviewer=reviewer, position=pos)
                services.record_event(
                    record,
                    request.user,
                    "participants_assigned",
                    {
                        "editors": [u.pk for u in editors],
                        "reviewers": [u.pk for u in reviewers],
                        "readers": [u.pk for u in readers],
                    },
                )
            return redirect("form-detail", pk=record.pk)
        except (ValueError, ValidationError) as e:
            error = str(e)
    return render(
        request,
        "forms/create.html",
        {
            "template": template,
            "sources": rules.sources(request.user, lookup) if lookup else [],
            "configured": User.objects.filter(
                pk__in=[uid for stage in stages for uid in stage["reviewers"]]
            ),
            "groups": groups,
            "users": User.objects.filter(is_active=True).exclude(pk=request.user.pk),
            "error": error,
        },
    )


@login_required
def detail(request, pk):
    record = get_object_or_404(
        FormRecord.objects.select_related("document", "template"), pk=pk
    )
    require(request.user, record.document)
    with transaction.atomic():
        Document.objects.select_for_update().get(pk=pk)
        services.record_event(record, request.user, "read")
    return render(
        request,
        "forms/detail.html",
        {
            "record": record,
            "fields": record.definition["fields"],
            "can_edit": allowed(request.user, record.document, "edit"),
            "can_manage": request.user.is_superuser
            or record.document.owner_id == request.user.pk,
            "available_users": User.objects.filter(is_active=True).exclude(
                pk=record.document.owner_id
            ),
            "participants": User.objects.filter(
                pk__in=Grant.objects.filter(document_id=pk).values("user_id")
            ),
            "attachments": record.attachments.all(),
            "events": record.events.order_by("-id")[:50],
        },
    )


@login_required
@api
def state(request, pk):
    record = FormRecord.objects.select_related("document").get(pk=pk)
    require(request.user, record.document)
    now = timezone.now()
    rows = []
    cells = list(record.cells.select_related("lock_user"))
    active = services.active_fields(record.definition, {c.key: c.value for c in cells})
    editable = record.status != "approved" and allowed(
        request.user, record.document, "edit"
    )
    for cell in cells:
        rows.append(
            {
                "key": cell.key,
                "visible": cell.key in active,
                "value": cell.value if cell.key in active else "",
                "revision": cell.revision,
                "can_edit": cell.key in active
                and not active[cell.key].get("formula")
                and editable
                and (not cell.editors or request.user.pk in cell.editors),
                "holder": cell.lock_user.username
                if cell.lock_user and cell.lock_until and cell.lock_until > now
                else None,
                "holder_id": cell.lock_user_id
                if cell.lock_until and cell.lock_until > now
                else None,
                "locked_until": cell.lock_until.isoformat()
                if cell.lock_until
                else None,
            }
        )
    steps = list(record.approvals.select_related("reviewer", "acted_by"))
    task = routing.decision(request.user, record, steps, now)
    pending = routing.current(steps) if record.status == "review" else []
    return JsonResponse(
        {
            "revision": record.document.revision,
            "status": record.status,
            "attachment_count": record.attachments.count(),
            "can_edit": editable,
            "can_decide": bool(task),
            "task": task.pk if task else None,
            "cells": rows,
            "approvals": [
                {
                    "reviewer": a.reviewer.username,
                    "id": a.pk,
                    "stage": routing.stage_id(a),
                    "name": a.stage_name,
                    "active": a in pending,
                    "actor": a.acted_by.username if a.acted_by_id else "",
                    "due": a.due_at.isoformat() if a.due_at else "",
                    "reminders": a.reminders,
                    "status": a.status,
                    "position": a.position,
                    "revision": a.revision,
                }
                for a in steps
            ],
        }
    )


@login_required
@require_POST
@api
def cell(request, pk, key):
    body = json.loads(request.body)
    if not request.session.session_key:
        request.session.save()
    data = services.cell_action(
        request.user,
        pk,
        key,
        body.get("action"),
        body.get("client"),
        request.session.session_key,
        body.get("token"),
        body.get("revision"),
        body.get("value"),
        body.get("activity", False),
    )
    return JsonResponse(data)


@login_required
@require_POST
@api
def transition(request, pk):
    body = json.loads(request.body)
    if not isinstance(body, dict) or not isinstance(body.get("note", ""), str):
        raise ValidationError("簽核資料格式錯誤")
    record = services.transition(
        request.user,
        pk,
        body.get("action"),
        body.get("revision"),
        body.get("note", ""),
        body.get("task"),
        require_task=True,
    )
    return JsonResponse({"status": record.status})


@login_required
@require_POST
@api
def drop(request, pk):
    body = json.loads(request.body)
    return JsonResponse(
        {"released": services.drop_locks(request.user, pk, int(body["user"]))}
    )


@login_required
@require_POST
@api
def assign(request, pk):
    body = json.loads(request.body)
    with transaction.atomic():
        record, doc = services.get_locked(request.user, pk)
        record.document = doc
        if not (request.user.is_superuser or doc.owner_id == request.user.pk):
            raise PermissionDenied
        target = User.objects.get(pk=int(body["user"]), is_active=True)
        key = body["field"]
        if any(
            f["key"] == key and f.get("formula") for f in record.definition["fields"]
        ):
            raise ValidationError("計算欄位不可指派")
        cell = record.cells.get(key=key)
        if not allowed(target, doc, "edit"):
            raise ValidationError("成員尚無單據編輯權限")
        cell.editors = [target.pk]
        cell.lock_until = None
        cell.lock_token = None
        cell.lock_user = None
        cell.save()
        services.record_event(
            record, request.user, "field_assigned", {"field": key, "user": target.pk}
        )
    return JsonResponse({"ok": True})


@login_required
@require_POST
@api
def participants(request, pk):
    with transaction.atomic():
        record, doc = services.get_locked(request.user, pk)
        record.document = doc
        if not (request.user.is_superuser or doc.owner_id == request.user.pk):
            raise PermissionDenied
        if (
            record.status not in {"draft", "rejected"}
            or record.cells.filter(lock_until__gt=timezone.now()).exists()
        ):
            raise services.Conflict("請先重新開啟填寫並釋放所有欄位")
        reviewer_ids = [int(x) for x in request.POST.getlist("reviewers")]
        reader_ids = [int(x) for x in request.POST.getlist("readers")]
        dynamic = bool(record.definition.get("stages"))
        if dynamic and reviewer_ids:
            raise ValidationError("不可取代版型簽核流程")
        editor_ids = [int(x) for x in request.POST.getlist("editors")]
        if (
            (not reviewer_ids and not dynamic)
            or len(set(reviewer_ids)) != len(reviewer_ids)
            or doc.owner_id in reviewer_ids
        ):
            raise ValidationError("需指定其他成員簽核，且不可重複")
        users = {
            u.pk: u
            for u in User.objects.filter(
                pk__in=set(reviewer_ids + editor_ids + reader_ids), is_active=True
            )
        }
        if set(users) != set(reviewer_ids + editor_ids + reader_ids):
            raise ValidationError("成員不存在或已停用")
        doc.grants.all().delete()
        for user_id in users:
            if user_id != doc.owner_id:
                Grant.objects.create(
                    document=doc,
                    user_id=user_id,
                    edit=user_id in editor_ids,
                    download=False,
                )
        record.approvals.all().delete()
        for pos, user_id in enumerate(reviewer_ids, 1):
            record.approvals.create(reviewer_id=user_id, position=pos)
        services.snapshot(record, request.user)
        services.record_event(
            record,
            request.user,
            "participants_assigned",
            {"editors": editor_ids, "reviewers": reviewer_ids, "readers": reader_ids},
        )
    return redirect("form-detail", pk=pk)


@login_required
@require_POST
@api
def upload_attachment(request, pk):
    with transaction.atomic():
        record, doc = services.get_locked(request.user, pk)
        record.document = doc
        require(request.user, doc, "edit")
        if record.status == "approved":
            raise services.Conflict("已核准單據需先重新開啟")
        file = request.FILES.get("file")
        if not file:
            raise ValidationError("請選擇附件")
        item = previews.attach(
            record, request.user, file.read(25 * 1024 * 1024 + 1), file.name
        )
        services.invalidate_approvals(record, request.user)
        services.snapshot(record, request.user)
        services.record_event(
            record,
            request.user,
            "attachment_added",
            {"id": str(item.pk), "sha256": item.sha256, "filename": item.filename},
        )
    return redirect("form-detail", pk=pk)


@login_required
def attachment(request, pk):
    item = get_object_or_404(
        Attachment.objects.select_related("record__document"), pk=pk
    )
    require(request.user, item.record.document)
    status = previews.preview_status(item)
    if status["status"] == "pending":
        previews.queue_preview(item)
    if request.GET.get("info") == "1":
        return JsonResponse(
            {"status": status["status"], "pages": status.get("pages", 0)},
            headers={"Cache-Control": "private, no-store"},
        )
    response = render(
        request,
        "forms/attachment.html",
        {
            "item": item,
            "preview": status,
            "attachments": [item],
        },
    )
    response["Cache-Control"] = "private, no-store"
    response["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'"
    )
    return response


@login_required
@api
def page(request, pk, number):
    item = Attachment.objects.select_related("record__document").get(pk=pk)
    require(request.user, item.record.document)
    data = previews.watermarked_page(item, number, request.user)
    with transaction.atomic():
        Document.objects.select_for_update().get(pk=item.record_id)
        services.record_event(
            item.record,
            request.user,
            "attachment_read",
            {"attachment": str(item.pk), "page": number, "sha256": item.sha256},
        )
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def original_denied(request, pk):
    return HttpResponse("附件僅提供具名浮水印閱讀，不提供原始檔下載。", status=403)


@login_required
def import_dxl(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    error = ""
    report = None
    if request.method == "POST":
        try:
            file = request.FILES.get("file")
            if not file:
                raise ValidationError("請選擇 DXL")
            data = file.read(25 * 1024 * 1024 + 1)
            report = parse_dxl(data)
            if request.POST.get("confirm") == "import":
                digest = hashlib.sha256(data).hexdigest()
                if DxlImport.objects.filter(sha256=digest).exists():
                    raise ValidationError("相同 DXL 已匯入，避免重複建單")
                unids = [e["unid"] for e in report["records"] if e["unid"]]
                if (
                    len(set(unids)) != len(unids)
                    or FormRecord.objects.filter(source_unid__in=unids).exists()
                ):
                    raise ValidationError(
                        "來源 UNID 已存在；請先核對來源，禁止靜默覆寫或重複建單"
                    )
                template = get_object_or_404(
                    FormTemplate, pk=request.POST.get("template")
                )
                if template.definition.get("lookup"):
                    raise ValidationError(
                        "此版型需選擇已核准的來源單據，請使用開單頁，或使用專用的 DXL 匯入版型"
                    )
                group = get_object_or_404(Group, pk=request.POST.get("department"))
                with transaction.atomic():
                    batch = DxlImport(
                        owner=request.user,
                        sha256=digest,
                        report={
                            "warnings": report["warnings"],
                            "count": len(report["records"]),
                        },
                    )
                    batch.source.save(uuid.uuid4().hex + ".dxl", ContentFile(data))
                    keys = {f["key"] for f in template.definition["fields"]}
                    for index, entry in enumerate(report["records"], 1):
                        values = {k: v for k, v in entry["items"].items() if k in keys}
                        record = services.create_record(
                            request.user,
                            template,
                            f"Notes 匯入 {entry['unid'] or index}",
                            group,
                            values=values,
                            source_import=batch,
                            source_unid=entry["unid"],
                            source_items=entry["items"],
                        )
                        for file in entry["attachments"]:
                            previews.attach(
                                record, request.user, file["data"], file["filename"]
                            )
                        if entry["attachments"]:
                            services.snapshot(record, request.user)
                        services.record_event(
                            record,
                            request.user,
                            "dxl_imported",
                            {
                                "source_sha256": digest,
                                "unmapped_fields": sorted(set(entry["items"]) - keys),
                            },
                        )
                return redirect("forms")
        except Exception as exc:
            error = (
                "；".join(exc.messages)
                if isinstance(exc, ValidationError)
                else "DXL 無法安全解析或不符合版型，未完成匯入。"
            )
    return render(
        request,
        "forms/import.html",
        {
            "error": error,
            "report": report,
            "templates": FormTemplate.objects.all(),
            "groups": Group.objects.all(),
        },
    )
