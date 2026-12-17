import io, os
from django.core.management.base import BaseCommand
from django.contrib.auth.models import User, Group
from django.db import transaction
from documents.models import Document
from documents.services import save_version


class Command(BaseCommand):
    help = "Create initial users and synthetic examples once; existing passwords are never reset."

    @transaction.atomic
    def handle(self, *args, **kwargs):
        admin = User.objects.filter(username="admin").first()
        if not admin:
            password = os.environ.get("FOLIO_ADMIN_PASSWORD")
            if not password:
                raise RuntimeError("FOLIO_ADMIN_PASSWORD is required for initial setup")
            admin = User.objects.create_superuser("admin", password=password)
        departments = [
            Group.objects.get_or_create(name=name)[0]
            for name in ["研發中心", "營運管理", "人力資源", "品質管理"]
        ]
        admin.groups.add(*departments)
        if not User.objects.filter(username="reader").exists():
            password = os.environ.get("FOLIO_READER_PASSWORD")
            if password:
                reader = User.objects.create_user("reader", password=password)
                reader.groups.add(departments[0])
        if Document.objects.exists():
            return
        from docx import Document as Word
        from openpyxl import Workbook
        from pptx import Presentation

        word = Word()
        word.add_heading("產品設計規格書", 0)
        word.add_paragraph("Folio 示範文件 · 本內容為虛構測試資料。")
        word.add_heading("1. 文件發布流程", 1)
        word.add_paragraph(
            "文件發布前，必須由研發負責人確認技術內容，並由品質管理人員完成審核。審核通過後，文件擁有者上傳發布版本。"
        )
        word.add_heading("2. 文件存取原則", 1)
        word.add_paragraph(
            "同部門成員預設可閱讀文件。編輯與下載需由擁有者個別授權。機密文件應設定到期日，並定期檢視存取紀錄。"
        )
        word.add_heading("3. 版本命名", 1)
        word.add_paragraph(
            "每次儲存建立獨立版本，保留修改者與時間。禁止以新版本覆蓋既有的歷史檔案。"
        )
        b = io.BytesIO()
        word.save(b)
        samples = [
            (
                "產品設計規格書",
                "產品設計規格書.docx",
                b.getvalue(),
                departments[0],
                "機密",
            )
        ]
        book = Workbook()
        ws = book.active
        ws.title = "專案追蹤"
        ws.append(["工作項目", "負責部門", "狀態"])
        ws.append(["需求確認", "研發中心", "完成"])
        ws.append(["資安審查", "品質管理", "進行中"])
        b = io.BytesIO()
        book.save(b)
        samples.append(
            (
                "專案里程碑與任務追蹤",
                "專案追蹤.xlsx",
                b.getvalue(),
                departments[0],
                "內部",
            )
        )
        slides = Presentation()
        slide = slides.slides.add_slide(slides.slide_layouts[1])
        slide.shapes.title.text = "Folio 團隊協作指南"
        slide.placeholders[1].text = "集中管理文件\n線上 Office 編輯\n本機 AI 文件查詢"
        b = io.BytesIO()
        slides.save(b)
        samples.append(
            ("團隊協作指南", "團隊協作指南.pptx", b.getvalue(), departments[1], "內部")
        )
        samples.extend(
            [
                (
                    "新進同仁入職手冊",
                    "入職手冊.md",
                    "# 歡迎加入團隊\n\n此為虛構示範資料。\n\n第一天：領取設備、設定帳號、了解文件存取規範。\n第一週：完成資訊安全教育訓練與部門工作介紹。".encode(),
                    departments[2],
                    "內部",
                ),
                (
                    "文件品質與審核規範",
                    "審核規範.md",
                    "# 文件品質與審核規範\n\n文件發布前需完成技術審核與品質審核，確認版本、負責人與適用範圍。\n\n品質管理人員應逐項檢查內容完整性與引用來源。".encode(),
                    departments[3],
                    "內部",
                ),
                (
                    "研發知識庫使用說明",
                    "使用說明.md",
                    "# 研發知識庫\n\n上傳文件後，可在文件詳情頁開啟 Office 線上編輯，或直接編輯 Markdown 純文字。\n\nAI 僅搜尋目前有權限閱讀的文件，回答請核對來源。".encode(),
                    departments[0],
                    "內部",
                ),
            ]
        )
        for title, name, data, department, classification in samples:
            doc = Document.objects.create(
                title=title,
                owner=admin,
                department=department,
                classification=classification,
            )
            save_version(doc, data, name, admin)
        self.stdout.write("Synthetic demo documents ready.")
