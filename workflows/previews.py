import hashlib
import io
import json
from pathlib import Path
import uuid
from PIL import Image, ImageDraw, ImageFont
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.utils import timezone
from .models import Attachment

FORMATS = {".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".pdf"}


def attach(record, user, data, filename):
    filename = Path(filename.replace("\\", "/")).name
    extension = Path(filename).suffix.lower()
    if extension not in FORMATS or len(data) > 25 * 1024 * 1024:
        raise ValidationError("附件支援 Word／Excel／PPT／PDF，單檔上限 25 MB")
    item = Attachment(
        record=record,
        uploaded_by=user,
        filename=filename,
        sha256=hashlib.sha256(data).hexdigest(),
    )
    item.original.save(uuid.uuid4().hex + extension, ContentFile(data))
    queue_preview(item)
    return item


def queue_preview(item):
    root = Path(settings.PREVIEW_ROOT)
    requests = root / "queue"
    requests.mkdir(parents=True, exist_ok=True)
    # Restored generations can live outside the converter volume. Copy only the
    # requested attachment into its isolated input area; no general file access.
    local = Path(item.original.path).resolve()
    if not local.is_relative_to((root / "originals").resolve()):
        local = root / "originals" / (item.sha256 + Path(item.filename).suffix.lower())
    local.parent.mkdir(parents=True, exist_ok=True)
    if not local.exists():
        with item.original.open("rb") as source:
            local.write_bytes(source.read())
    target = requests / (str(item.pk) + ".json")
    pending = target.with_suffix(".tmp")
    pending.write_text(
        json.dumps(
            {
                "id": str(item.pk),
                "source": local.relative_to(root).as_posix(),
                "sha256": item.sha256,
            }
        ),
        encoding="utf-8",
    )
    pending.replace(target)


def preview_status(item):
    path = Path(settings.PREVIEW_ROOT) / "previews" / str(item.pk) / "result.json"
    if not path.exists():
        return {"status": "pending", "pages": 0}
    data = json.loads(path.read_text())
    if data.get("sha256") != item.sha256:
        return {"status": "error", "message": "預覽校驗碼不符"}
    return data


def watermarked_page(item, page, user):
    state = preview_status(item)
    if state.get("status") != "ready" or not 1 <= page <= state.get("pages", 0):
        raise ValidationError("頁面尚未準備完成")
    path = Path(settings.PREVIEW_ROOT) / "previews" / str(item.pk) / f"page-{page}.png"
    with Image.open(path) as source:
        canvas = source.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    font = next(
        (ImageFont.truetype(p, 32) for p in candidates if Path(p).exists()),
        ImageFont.load_default(size=32),
    )
    mark = f"ID {user.pk} {user.username[:30]} | {timezone.now():%Y-%m-%d %H:%M UTC} | {str(item.pk)[:8]}"
    for y in range(25, canvas.height, 220):
        for x in range(10, canvas.width, 1000):
            draw.text((x, y), mark, font=font, fill=(150, 160, 170), stroke_width=0)
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=85)
    return out.getvalue()
