"""Declarative template rules. No Python or Notes code is executed."""

import ast
import operator
import re
from decimal import Decimal, DecimalException, localcontext

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction

from documents.models import Document
from documents.services import visible

from .models import FormRecord, FormTemplate

OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
TESTS = {
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
    "ne": operator.ne,
}


def decimal_value(raw):
    if not isinstance(raw, str) or len(raw) > 80:
        raise ValidationError("數值超出計算範圍")
    try:
        value = Decimal(raw)
    except DecimalException:
        raise ValidationError("公式需要有效數字")
    if (
        not value.is_finite()
        or abs(value.adjusted()) > 40
        or len(value.as_tuple().digits) > 40
    ):
        raise ValidationError("數值超出計算範圍")
    return value


def calculate(expr, available, values):
    if not isinstance(expr, str) or not re.fullmatch(
        r"[A-Za-z0-9_. +*/()\-]{1,240}", expr
    ):
        raise ValidationError("公式只支援欄位代碼、數字、括號與四則運算")
    expr = expr.strip()
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        raise ValidationError("公式語法錯誤")
    if len(list(ast.walk(tree))) > 100:
        raise ValidationError("公式太長，請拆成多個計算欄位")

    def visit(node):
        if isinstance(node, ast.Name):
            key = node.id
            if key not in available:
                raise ValidationError(f"公式只能引用前面的數字欄位，請檢查 {key}")
            return decimal_value(values[key]) if values.get(key) else None
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return decimal_value(ast.get_source_segment(expr, node))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            val = visit(node.operand)
            return -val if val is not None and isinstance(node.op, ast.USub) else val
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Div) and right == 0:
                raise ValidationError("公式不能除以零")
            if left is None or right is None:
                return None
            return OPS[type(node.op)](left, right)
        raise ValidationError("公式含不支援的運算")

    try:
        with localcontext() as ctx:
            ctx.prec = 60
            result = visit(tree.body)
            if result is None:
                return ""
            result = result.quantize(Decimal("0.000001"), rounding="ROUND_HALF_UP")
            text = format(result, "f").rstrip("0").rstrip(".")
            decimal_value(text)
            return "0" if result == 0 else text
    except DecimalException:
        raise ValidationError("公式結果超出計算範圍")


def computed(definition, values, active):
    numbers = set()
    updates = {}
    for field in definition["fields"]:
        key = field["key"]
        if field.get("formula"):
            result = (
                calculate(field["formula"], numbers, values) if key in active else ""
            )
            if values.get(key) != result:
                updates[key] = result
            values[key] = result
        if field.get("type") == "number":
            numbers.add(key)
            if key not in active:
                values[key] = ""
    return updates


def validate_rules(definition, fields, publishing=False):
    numbers = set()
    for key, field in fields.items():
        if "formula" in field:
            if field.get("type") != "number":
                raise ValidationError("只有數字欄位可使用公式")
            calculate(field["formula"], numbers, {})
        if field.get("type") == "number":
            numbers.add(key)
    stages = definition.get("stages", [])
    if not isinstance(stages, list) or len(stages) > 30:
        raise ValidationError("最多可設定 30 個簽核關卡")
    users = set()
    for stage in stages:
        if (
            not isinstance(stage, dict)
            or not isinstance(stage.get("name"), str)
            or not stage["name"].strip()
            or len(stage["name"]) > 80
        ):
            raise ValidationError("請填寫關卡名稱，最多 80 字")
        reviewers = stage.get("reviewers")
        manager = stage.get("manager", "")
        if manager not in ("", "unit", "parent"):
            raise ValidationError("主管來源無效")
        if (
            not isinstance(reviewers, list)
            or not 1 <= len(reviewers) + bool(manager) <= 30
        ):
            raise ValidationError("每關需指定 1 至 30 位簽核人")
        for uid in reviewers:
            if type(uid) is not int or not 0 < uid < 2**63 or uid in users:
                raise ValidationError("簽核人必須有效，且同一流程不可重複指定")
            users.add(uid)
        for attr in ("minutes", "repeat"):
            n = stage.get(attr, 0)
            if type(n) is not int or not 0 <= n <= 525600:
                raise ValidationError("簽核期限與催簽間隔需為 0 至 525600 分鐘")
        if stage.get("repeat") and not stage.get("minutes"):
            raise ValidationError("重複催簽需先設定期限")
        if "when" in stage:
            cond = stage["when"]
            if (
                not isinstance(cond, dict)
                or not isinstance(cond.get("key"), str)
                or cond["key"] not in fields
                or cond.get("op") not in tuple(TESTS)
            ):
                raise ValidationError("請確認簽核條件欄位與運算子")
            field = fields[cond["key"]]
            val = cond.get("value")
            if not isinstance(val, str) or not val.strip() or len(val) > 200:
                raise ValidationError("請填寫簽核條件值")
            if field.get("type") == "number":
                decimal_value(val)
            elif cond["op"] not in ("eq", "ne") or (
                "options" in field and val not in field["options"]
            ):
                raise ValidationError(
                    "非數字欄位只支援等於或不等於，選單請使用有效選項"
                )
    if stages and all("when" in s for s in stages):
        raise ValidationError("至少保留一個無條件簽核關卡")
    if (
        publishing
        and users
        and User.objects.filter(pk__in=users, is_active=True).count() != len(users)
    ):
        raise ValidationError("有簽核帳號已停用或不存在")
    if "lookup" not in definition:
        return
    lookup = definition["lookup"]
    if (
        not isinstance(lookup, dict)
        or not isinstance(lookup.get("template"), str)
        or not isinstance(lookup.get("pairs"), list)
        or not 1 <= len(lookup["pairs"]) <= 100
    ):
        raise ValidationError("請設定來源版型與欄位對應")
    try:
        template = FormTemplate.objects.get(pk=lookup["template"])
    except (FormTemplate.DoesNotExist, ValidationError):
        raise ValidationError("找不到來源版型")
    source = {f["key"]: f for f in template.definition["fields"]}
    used = set()
    for pair in lookup["pairs"]:
        if not isinstance(pair, dict) or not all(
            isinstance(pair.get(x), str) for x in ("from", "to")
        ):
            raise ValidationError("欄位對應格式錯誤")
        a, b = source.get(pair["from"]), fields.get(pair["to"])
        if (
            not a
            or not b
            or b.get("formula")
            or b["key"] in used
            or a.get("type", "text") != b.get("type", "text")
        ):
            raise ValidationError("欄位型別需相同，目標不可重複或為公式")
        used.add(b["key"])


def matches(stage, active, values):
    if "when" not in stage:
        return True
    cond = stage["when"]
    key = cond["key"]
    if key not in active:
        return False
    value = values[key]
    if not value.strip():
        raise ValidationError(f"簽核條件需要填寫 {active[key]['label']}")
    target = cond["value"]
    if active[key].get("type") == "number":
        value, target = decimal_value(value), decimal_value(target)
    if active[key].get("type") == "multi":
        return (target in value.split("\n")) == (cond["op"] == "eq")
    return TESTS[cond["op"]](value, target)


def sources(user, lookup):
    return (
        FormRecord.objects.filter(
            template_id=lookup["template"],
            status="approved",
            document__in=visible(user),
        )
        .select_related("document")
        .order_by("-document__updated_at")
    )


@transaction.atomic
def import_values(user, lookup, source_id, group):
    from .services import active_fields, record_event

    try:
        doc = Document.objects.select_for_update().get(pk=source_id)
        source = sources(user, lookup).get(pk=doc.pk, document__department=group)
    except (ValidationError, Document.DoesNotExist, FormRecord.DoesNotExist):
        raise ValidationError("請選擇同部門、已核准且有權閱讀的來源單據")
    values = dict(source.cells.values_list("key", "value"))
    active = active_fields(source.definition, values)
    copied = {
        m["to"]: values[m["from"]] for m in lookup["pairs"] if m["from"] in active
    }
    record_event(
        source,
        user,
        "source_read",
        {"fields": [m["from"] for m in lookup["pairs"] if m["from"] in active]},
    )
    return copied, {
        "source": str(source.pk),
        "revision": doc.revision,
        "fields": list(copied),
    }
