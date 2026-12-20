"""Versioned control settings. Department metadata never grants document access."""

import difflib
import json
from copy import deepcopy

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from documents.models import Audit, MaintenancePolicy

from .models import ControlRevision, Departure

SCOPES = {
    "org": "組織架構",
    "roles": "角色權限",
    "agents": "Agent 範圍",
    "policy": "備份與清理",
}
CAPS = {
    "directory": "查看組織",
    "ops": "待簽與查單",
    "audit": "表單稽核",
    "remind": "站內催簽",
    "release": "單格解鎖",
    "design": "全站設計與發布",
    "agent": "維護提案",
}
# The keys are the only check suites the scheduler can start.
MODULES = {
    "admin": (
        "營運中心",
        [
            "workflows/operations.py",
            "templates/operations.html",
            "static/operations.css",
        ],
    ),
    "routing": (
        "簽核引擎",
        [
            "workflows/routing.py",
            "workflows/rules.py",
            "static/flow.js",
            "static/route-map.js",
        ],
    ),
    "forms": (
        "表單",
        [
            "workflows/services.py",
            "workflows/views.py",
            "static/forms.js",
            "static/studio.js",
        ],
    ),
    "documents": (
        "文件",
        ["documents/services.py", "documents/views.py", "static/collaboration.js"],
    ),
    "backup": ("備份", ["documents/maintenance.py", "documents/lifecycle.py"]),
}
POLICY = (
    "backup_hours",
    "backup_keep",
    "draft_days",
    "backup_enabled",
    "cleanup_enabled",
)


def lock_settings():
    MaintenancePolicy.objects.get_or_create(pk=1)
    return MaintenancePolicy.objects.select_for_update().get(pk=1)


def latest(scope):
    return ControlRevision.objects.filter(scope=scope).order_by("-number").first()


def initial(scope):
    if scope == "org":
        return {"units": {}, "posts": {}}
    if scope == "policy":
        policy = MaintenancePolicy.objects.filter(pk=1).first() or MaintenancePolicy()
        return {key: getattr(policy, key) for key in POLICY}
    return {}


def current(scope):
    row = latest(scope)
    return (row.number, row.payload) if row else (0, initial(scope))


def capabilities(user):
    if not user.is_authenticated or not user.is_active:
        return set()
    if user.is_superuser:
        return set(CAPS)
    result = set()
    for role in current("roles")[1].values():
        if user.pk in role["members"]:
            result.update(role["caps"])
    return result


def navigation(request):
    if not request.user.is_authenticated:
        return {}
    caps = capabilities(request.user)
    return {
        "caps": caps,
        "can_operate": bool({"audit", "ops"} & caps),
        "can_design": "design" in caps
        or request.user.has_perm("workflows.add_formtemplate"),
    }


def require(user, cap):
    if cap not in capabilities(user):
        raise PermissionDenied


def validate(scope, data):
    accounts = set()
    if scope == "org":
        units = data["units"]
        group_ids = set(Group.objects.values_list("pk", flat=True))
        for key, unit in units.items():
            if int(key) not in group_ids:
                raise ValidationError("組織內有不存在的部門")
            seen = set()
            parent = key
            while parent:
                if parent in seen or parent not in units:
                    raise ValidationError("上級部門不存在或部門階層形成循環")
                seen.add(parent)
                parent = units[parent]["parent"]
            if unit["manager"]:
                accounts.add(unit["manager"])
        for uid, post in data["posts"].items():
            if post["unit"] not in units:
                raise ValidationError("部門仍有職位，請先移轉或移除職位")
            accounts.add(int(uid))
    elif scope == "roles":
        for role in data.values():
            rights = set(role["caps"])
            if not rights <= CAPS.keys() or (
                rights & {"release", "remind"} and "ops" not in rights
            ):
                raise ValidationError("催簽及解鎖須一併授予待簽與查單")
            accounts.update(role["members"])
    elif scope == "agents":
        for uid, modules in data.items():
            if not modules or not set(modules) <= MODULES.keys():
                raise ValidationError("請指定允許的模組")
            accounts.add(int(uid))
    elif scope == "policy":
        if not (
            1 <= data["backup_hours"] <= 168
            and 2 <= data["backup_keep"] <= 100
            and 7 <= data["draft_days"] <= 365
        ):
            raise ValidationError("排程參數超出允許範圍")
    else:
        raise ValidationError("未知設定類別")
    if accounts and (
        User.objects.filter(pk__in=accounts, is_active=True).count() != len(accounts)
        or Departure.objects.filter(former_id__in=accounts).exists()
    ):
        raise ValidationError("有帳號已停用、離職或不存在，請先核對")


def diff(before, after):
    def lines(value):
        return json.dumps(
            value, ensure_ascii=False, indent=2, sort_keys=True
        ).splitlines()

    return "\n".join(
        difflib.unified_diff(
            lines(before), lines(after), "目前設定", "預計套用", lineterm=""
        )
    )


@transaction.atomic
def publish(user, scope, data, reason, base):
    if not user.is_superuser:
        raise PermissionDenied
    policy = lock_settings()
    number, old = current(scope)
    if str(number) != str(base):
        raise ValidationError("設定已有新版，請重新整理再操作")
    validate(scope, data)
    if old == data and (scope != "policy" or initial("policy") == data):
        raise ValidationError("設定未變更")
    if number == 0:
        ControlRevision.objects.create(
            scope=scope, number=0, payload=old, actor=user.username, reason="初始設定"
        )
    if scope == "policy":
        for key in POLICY:
            setattr(policy, key, data[key])
        policy.next_backup_at = policy.next_cleanup_at = timezone.now()
        policy.save()
    row = ControlRevision.objects.create(
        scope=scope,
        number=number + 1,
        payload=data,
        actor=user.username,
        reason=reason[:200],
    )
    Audit.objects.create(
        user=user, action=f"{SCOPES[scope]} v{row.number} · {reason}"[:80]
    )
    return row


def edit(user, post):
    scope = post["scope"]
    data = deepcopy(current(scope)[1])
    key = post["key"].strip()
    remove = post.get("remove")
    if not key or len(key) > 70:
        raise ValidationError("請輸入名稱或選取對象")
    target = data
    if scope == "org":
        kind = post["kind"]
        key = str(int(key))
        target = data[kind]
        if not remove:
            if kind == "units":
                target[key] = {
                    "parent": post.get("parent", ""),
                    "manager": int(post.get("manager") or 0),
                }
            elif kind == "posts":
                title = post["title"].strip()
                if not 1 <= len(title) <= 80:
                    raise ValidationError("請填寫職稱，最多 80 字")
                target[key] = {"unit": post["unit"], "title": title}
            else:
                raise ValidationError("無效的組織異動")
    elif scope == "roles":
        if key in ("items", "keys", "values") and not remove:
            raise ValidationError("請使用其他角色名稱")
        if post.get("new") and key in target:
            raise ValidationError("同名角色已存在，請編輯既有角色")
        if not remove:
            target[key] = {
                "caps": sorted(set(post.getlist("caps"))),
                "members": sorted({int(i) for i in post.getlist("members")}),
            }
    elif scope == "agents":
        key = str(int(key))
        if not remove:
            target[key] = sorted(set(post.getlist("modules")))
    else:
        raise ValidationError("請使用排程設定頁")
    if remove:
        target.pop(key, None)
    return publish(
        user, scope, data, ("移除 " if remove else "更新 ") + key, post["base"]
    )


def resolve(stages, department_id):
    """Resolve managers and departed fixed reviewers when a new route is submitted."""
    org = current("org")[1]["units"]
    moves = dict(Departure.objects.values_list("former_id", "successor_id"))
    result = []
    assigned = set()
    for index, stage in stages:
        reviewers = list(stage["reviewers"])
        source = stage.get("manager")
        if source:
            unit = org.get(str(department_id), {})
            if source == "parent":
                unit = org.get(unit.get("parent"), {})
            if not unit.get("manager"):
                raise ValidationError(
                    f"「{stage['name']}」找不到主管，請先設定組織架構"
                )
            reviewers.append(unit["manager"])
        ids = []
        for uid in reviewers:
            seen = set()
            while uid in moves:
                if uid in seen:
                    raise ValidationError("離職交接形成循環")
                seen.add(uid)
                uid = moves[uid]
            if uid in assigned:
                raise ValidationError("主管或接手人與流程中的簽核人重複")
            assigned.add(uid)
            ids.append(uid)
        result.append((index, dict(stage, reviewers=ids)))
    return result
