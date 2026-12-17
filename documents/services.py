import io, re, zipfile
from pathlib import Path
from django.db.models import Q
from django.utils import timezone
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from .models import Document, Version, Audit

EXTENSIONS = {".docx", ".xlsx", ".pptx", ".pdf", ".txt", ".md"}


def visible(user):
    qs = Document.objects.filter(archived=False).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())
    )
    if user.is_superuser:
        return qs
    # Avoid DISTINCT on Oracle CLOB/JSON columns and duplicated grant joins.
    return qs.filter(
        Q(owner=user)
        | Q(department__in=user.groups.all())
        | Q(pk__in=user.grant_set.values("document_id"))
    )


def allowed(user, doc, action="read"):
    if (
        not user.is_authenticated
        or not user.is_active
        or doc.archived
        or (doc.expires_at and doc.expires_at <= timezone.now())
    ):
        return False
    if user.is_superuser or doc.owner_id == user.id:
        return True
    grant = doc.grants.filter(user=user).first()
    if action == "read":
        return bool(grant) or user.groups.filter(pk=doc.department_id).exists()
    return bool(grant and getattr(grant, action, False))


def require(user, doc, action="read"):
    if not allowed(user, doc, action):
        raise PermissionDenied


def extract(data, name):
    ext = Path(name).suffix.lower()
    if ext not in EXTENSIONS:
        raise ValidationError("支援 DOCX、XLSX、PPTX、PDF、TXT、MD。")
    if len(data) > 25 * 1024 * 1024:
        raise ValidationError("檔案上限為 25 MB。")
    stream = io.BytesIO(data)
    if ext in {".docx", ".xlsx", ".pptx"}:
        with zipfile.ZipFile(stream) as z:
            if sum(i.file_size for i in z.infolist()) > 100 * 1024 * 1024:
                raise ValidationError("解壓縮內容過大。")
        stream.seek(0)
    if ext in {".txt", ".md"}:
        return data.decode("utf-8")[:200000]
    if ext == ".docx":
        from docx import Document as Word

        d = Word(stream)
        return "\n".join(
            [p.text for p in d.paragraphs]
            + [" | ".join(c.text for c in r.cells) for t in d.tables for r in t.rows]
        )[:200000]
    if ext == ".xlsx":
        from openpyxl import load_workbook

        book = load_workbook(stream, read_only=True, data_only=True)
        parts = []
        for sheet in book:
            parts.append(sheet.title)
            for row in sheet.iter_rows(
                max_row=min(sheet.max_row or 0, 2000),
                max_col=min(sheet.max_column or 0, 50),
                values_only=True,
            ):
                parts.append(" | ".join(str(v) if v is not None else "" for v in row))
        book.close()
        return "\n".join(parts)[:200000]
    if ext == ".pptx":
        from pptx import Presentation

        return "\n".join(
            s.text
            for slide in Presentation(stream).slides
            for s in slide.shapes
            if s.has_text_frame
        )[:200000]
    from pypdf import PdfReader

    return "\n".join(p.extract_text() or "" for p in PdfReader(stream).pages[:100])[
        :200000
    ]


def save_version(doc, data, name, user, text=None):
    # Caller holds a row lock and checks the expected revision.
    if doc.reviews.filter(status="pending").exists():
        raise ValidationError("送審中的版本不可修改，請先完成或撤回審批。")
    text = extract(data, name) if text is None else text
    doc.revision += 1
    v = Version(
        document=doc,
        number=doc.revision,
        filename=Path(name).name,
        author=user,
        text=text,
    )
    v.file.save(
        f"{doc.id}-{doc.revision}{Path(name).suffix.lower()}",
        ContentFile(data),
        save=True,
    )
    doc.save()
    Audit.objects.create(user=user, document=doc, action=f"儲存版本 v{doc.revision}")
    return v


def retrieve(user, question):
    terms = re.findall(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]", question.lower())
    hits = []
    for doc in visible(user)[:300]:
        v = doc.versions.first()
        if not v:
            continue
        for start in range(0, min(len(v.text), 60000), 900):
            chunk = v.text[start : start + 1200]
            score = sum(chunk.lower().count(t) for t in set(terms))
            if score:
                hits.append((score, doc, v, chunk))
    return sorted(hits, key=lambda h: h[0], reverse=True)[:5]
