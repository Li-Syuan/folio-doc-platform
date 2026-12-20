"""Server-rendered administration pages and explicit POST actions."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, User
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from documents.models import Audit

from . import agent_jobs, agent_keys, handover, releases, repair
from . import governance as gov
from .models import AgentRequest, ControlRevision, Departure, FormTemplate

TABS = {
    "org": "組織架構",
    "roles": "角色權限",
    "flows": "視覺化流程",
    "transfer": "離職交接",
    "versions": "設定版本",
    "agents": "Agent 維護",
}


def tabs_for(user):
    if user.is_superuser:
        return TABS
    caps = gov.capabilities(user)
    return {
        key: TABS[key]
        for key, cap in (("org", "directory"), ("flows", "design"), ("agents", "agent"))
        if cap in caps
    }


def directory(data, people, groups):
    names = {str(g.pk): g.name for g in groups}
    users = {u.pk: u.username for u in people}
    rows = []
    children = {}
    for key, unit in data["units"].items():
        children.setdefault(unit["parent"], []).append(key)
    stack = [("", 0)]
    while stack:
        key, level = stack.pop()
        if key:
            unit = data["units"][key]
            positions = [
                (uid, users.get(int(uid), "停用帳號"), p["title"])
                for uid, p in data["posts"].items()
                if p["unit"] == key
            ]
            manager = unit["manager"]
            rows.append(
                {
                    "key": key,
                    "name": names.get(key, "已刪除部門"),
                    "manager": users.get(
                        manager, "主管已停用" if manager else "未指定"
                    ),
                    "indent": "　" * min(level - 1, 12),
                    "posts": positions,
                    "parent": unit["parent"],
                    "manager_id": manager,
                }
            )
        stack.extend((child, level + 1) for child in reversed(children.get(key, [])))
    return rows


def history(request, ctx):
    scope = request.GET.get("scope", "org")
    if scope not in gov.SCOPES:
        raise ValidationError("未知設定")
    number, active = gov.current(scope)
    if scope == "policy":
        active = gov.initial(scope)
    entries = ControlRevision.objects.filter(scope=scope).order_by("-number")
    ctx.update(
        scope=scope,
        base=number,
        entries=Paginator(entries, 15).get_page(request.GET.get("page")),
    )
    if request.GET.get("revision"):
        item = entries.get(pk=int(request.GET["revision"]))
        difference = gov.diff(active, item.payload)
        ctx.update(
            item=item,
            difference=difference,
            proof=handover.stamp(request.user, [number, item.pk, difference]),
        )


def render_tab(request, tab, tabs, **ctx):
    ctx.update(tab=tab, tabs=tabs, scopes=gov.SCOPES, rights=gov.CAPS)
    if (
        tab in ("org", "roles", "transfer")
        or tab == "agents"
        and request.user.is_superuser
    ):
        ctx["people"] = list(User.objects.filter(is_active=True).order_by("username"))
    if tab in ("org", "roles", "agents"):
        base, data = gov.current(tab)
        ctx["base"] = base
        if tab == "org":
            groups = list(Group.objects.order_by("name"))
            ctx.update(groups=groups, tree=directory(data, ctx["people"], groups))
        elif tab == "roles":
            ctx["roles"] = data
        else:
            rows = AgentRequest.objects.select_related("author").order_by("-pk")
            if request.user.is_superuser:
                ctx.update(
                    profiles=[
                        (u, data[str(u.pk)]) for u in ctx["people"] if str(u.pk) in data
                    ],
                    modules=gov.MODULES,
                )
            else:
                rows = rows.filter(author=request.user)
            version, policy = gov.current("repair")
            ctx.update(
                max_files=policy["max_files"],
                auto_repair=policy["enabled"],
                policy_version=version,
            )
            if request.user.is_superuser:
                ctx.update(repair_policy=policy, repair_version=version)
            page = Paginator(rows, 10).get_page(request.GET.get("page"))
            for row in page:
                row.label = agent_jobs.STATES[row.state]
            ctx.update(tickets=page, available=agent_jobs.modules(request.user))
            if request.user.is_superuser:
                ctx["release"] = releases.describe()
    elif tab == "transfer":
        ctx["departures"] = Departure.objects.select_related(
            "former", "successor"
        ).order_by("-pk")[:40]
    elif tab == "versions":
        history(request, ctx)
    else:
        catalog = {}
        for t in FormTemplate.objects.order_by("name", "-version"):
            catalog.setdefault(t.name, t)
        ctx.update(templates=catalog.values())
    return render(request, "control/index.html", ctx)


@transaction.atomic
def action(request, tab, tabs):
    post = request.POST
    command = post["action"]
    user = request.user
    if command == "propose" and tab == "agents":
        agent_jobs.propose(user, post)
        return "提案已排入測試，請稍後重新整理。"
    if not user.is_superuser:
        raise PermissionDenied
    if command == "repair" and tab == "agents":
        config = repair.configuration(post)
        agent_keys.prepare(request, config, gov.current("repair")[1])
        gov.publish(
            user,
            "repair",
            config,
            "調整多檔與模型設定",
            post["base"],
        )
    elif command == "edit" and tab == post["scope"]:
        gov.edit(user, post)
    elif command == "restore" and tab == "versions":
        gov.lock_settings()
        row = ControlRevision.objects.get(pk=int(post["revision"]))
        number, active = gov.current(row.scope)
        if row.scope == "policy":
            active = gov.initial("policy")
        proof = handover.stamp(user, [number, row.pk, gov.diff(active, row.payload)])
        if not constant_time_compare(post.get("proof", ""), proof):
            raise ValidationError("請重新預覽差異")
        gov.publish(user, row.scope, row.payload, f"回復至 v{row.number}", post["base"])
        return "已新增一版設定，保留回復前的歷史。"
    elif command in ("preview", "transfer") and tab == "transfer":
        preview = handover.transfer(
            user,
            int(post["former"]),
            int(post["successor"]),
            None if command == "preview" else post["proof"],
        )
        if command == "preview":
            return render_tab(request, tab, tabs, preview=preview)
        return "交接完成，原帳號已停用。"
    elif command == "deploy" and tab == "agents":
        releases.deploy(user, int(post["ticket"]), post["token"])
        return "部署已開始，服務將短暫重新載入，請稍後重新整理。"
    elif command == "rollback" and tab == "agents":
        releases.rollback(user, post["token"])
        return "正在回復上一版，請稍後重新整理。"
    elif command in ("approve", "reject") and tab == "agents":
        agent_jobs.decide(user, int(post["ticket"]), command, post.get("note", ""))
    else:
        raise ValidationError("請確認操作")
    return "已儲存設定與異動紀錄。"


@login_required
@never_cache
@sensitive_post_parameters("api_key")
@require_http_methods(["GET", "POST"])
def center(request):
    tabs = tabs_for(request.user)
    tab = request.GET.get("tab", next(iter(tabs), None))
    if tab not in tabs:
        raise PermissionDenied
    try:
        if request.method == "GET":
            return render_tab(request, tab, tabs)
        result = action(request, tab, tabs)
        if isinstance(result, HttpResponse):
            return result
        messages.success(request, result)
        return redirect(reverse("control") + "?tab=" + tab)
    except ValidationError as exc:
        return HttpResponseBadRequest(
            "、".join(exc.messages), content_type="text/plain; charset=utf-8"
        )
    except (ValueError, KeyError, OverflowError, ObjectDoesNotExist, IntegrityError):
        return HttpResponseBadRequest("資料不完整或已有變更，請重新整理後再試。")


@login_required
@require_GET
@never_cache
def download(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    row = get_object_or_404(
        AgentRequest.objects.select_related("author"), pk=pk, state="approved"
    )
    if not row.patch or not agent_jobs.valid(row):
        raise PermissionDenied
    Audit.objects.create(user=request.user, action=f"匯出審核後的修補檔 #{row.pk}")
    return HttpResponse(
        row.patch,
        content_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="folio-{row.pk}.patch"'},
    )
