from django.core.management.base import BaseCommand

from workflows.models import FormTemplate
from workflows.services import validate_definition

EXAMPLES = {
    "製程異常通報": [
        {"key": "line", "type": "text", "label": "產線編號", "required": True},
        {"key": "occurred", "type": "date", "label": "發生日期", "required": True},
        {
            "key": "stopped",
            "type": "select",
            "label": "是否停線",
            "required": True,
            "options": ["是", "否"],
        },
        {
            "key": "minutes",
            "type": "number",
            "label": "停線分鐘數",
            "required": True,
            "when": {"key": "stopped", "value": "是"},
        },
        {
            "key": "impact",
            "type": "multi",
            "label": "影響範圍",
            "options": ["設備", "人員", "品質", "交期"],
        },
        {
            "key": "description",
            "type": "textarea",
            "label": "異常說明",
            "required": True,
        },
    ],
    "進料檢驗單": [
        {"key": "supplier", "type": "text", "label": "供應商", "required": True},
        {"key": "batch", "type": "text", "label": "材料批號", "required": True},
        {
            "key": "checks",
            "type": "multi",
            "label": "檢驗項目",
            "options": ["外觀", "尺寸", "性能"],
            "required": True,
        },
        {
            "key": "result",
            "type": "select",
            "label": "檢驗結果",
            "options": ["合格", "不合格"],
            "required": True,
        },
        {
            "key": "reason",
            "type": "textarea",
            "label": "異常原因",
            "when": {"key": "result", "value": "不合格"},
            "required": True,
            "attachment": True,
        },
    ],
    "採購申請單": [
        {"key": "item", "type": "text", "label": "品名", "required": True},
        {
            "key": "amount",
            "type": "number",
            "label": "預估金額（元）",
            "required": True,
        },
        {"key": "delivery", "type": "date", "label": "需求日期"},
        {
            "key": "urgent",
            "type": "select",
            "label": "急件",
            "options": ["是", "否"],
            "required": True,
        },
        {
            "key": "purpose",
            "type": "textarea",
            "label": "急件原因",
            "required": True,
            "when": {"key": "urgent", "value": "是"},
        },
    ],
}


class Command(BaseCommand):
    help = "Create a synthetic Notes migration template without changing existing templates"

    def handle(self, *args, **kwargs):
        for name, fields in EXAMPLES.items():
            FormTemplate.objects.get_or_create(
                name=name,
                version=1,
                defaults={"definition": validate_definition({"fields": fields})},
            )
        FormTemplate.objects.get_or_create(
            name="申請與會簽單（合成示範）",
            version=1,
            defaults={
                "definition": {
                    "fields": [
                        {
                            "key": "applicant",
                            "label": "申請人",
                            "type": "text",
                            "required": True,
                        },
                        {"key": "request_date", "label": "申請日期", "type": "date"},
                        {
                            "key": "purpose",
                            "label": "申請說明",
                            "type": "textarea",
                            "required": True,
                        },
                        {"key": "amount", "label": "申請金額", "type": "number"},
                        {
                            "key": "manager_note",
                            "label": "主管意見",
                            "type": "textarea",
                        },
                        {
                            "key": "quality_note",
                            "label": "品質意見",
                            "type": "textarea",
                        },
                    ]
                }
            },
        )
