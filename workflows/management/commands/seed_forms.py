from django.core.management.base import BaseCommand
from workflows.models import FormTemplate


class Command(BaseCommand):
    help = "Create a synthetic Notes migration template without changing existing templates"

    def handle(self, *args, **kwargs):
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
