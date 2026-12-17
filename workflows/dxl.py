"""Conservative DXL import: preserve source, never execute Notes design code."""

import base64
import hashlib
from pathlib import PurePath
from defusedxml import ElementTree as ET
from django.core.exceptions import ValidationError


def parse_dxl(data):
    if len(data) > 25 * 1024 * 1024:
        raise ValidationError("DXL 上限 25 MB")
    root = ET.fromstring(data, forbid_entities=True, forbid_external=True)
    for elem in root.iter():
        elem.tag = elem.tag.split("}")[-1]
    documents = [root] if root.tag == "document" else list(root.iter("document"))
    if not documents or len(documents) > 1000:
        raise ValidationError("DXL 需要 1–1000 筆 document 記錄")
    result = []
    warnings = []
    total = 0
    for index, doc in enumerate(documents):
        items = {}
        files = []
        for item in doc.findall("item"):
            name = item.get("name", "")
            if len(items) > 200:
                raise ValidationError("單筆 DXL 欄位數過多")
            if not name or len(name) > 255:
                raise ValidationError("DXL 欄位名稱無效")
            file_nodes = list(item.iter("file"))
            for node in file_nodes:
                filename = PurePath(
                    node.get("name", "attachment.bin").replace("\\", "/")
                ).name
                body = node.find("filedata")
                if (
                    node.get("compression", "none").lower() not in ("none", "")
                    or body is None
                ):
                    warnings.append(
                        f"記錄 {index + 1} 附件 {filename} 使用未支援的封裝；原始 DXL 已保留"
                    )
                    continue
                try:
                    binary = base64.b64decode(
                        "".join((body.text or "").split()), validate=True
                    )
                except ValueError:
                    raise ValidationError("DXL 附件 base64 無效")
                total += len(binary)
                if len(binary) > 25 * 1024 * 1024 or total > 50 * 1024 * 1024:
                    raise ValidationError("DXL 附件解碼內容過大")
                files.append(
                    {
                        "filename": filename,
                        "data": binary,
                        "sha256": hashlib.sha256(binary).hexdigest(),
                    }
                )
            if file_nodes:
                continue
            child = list(item)
            if not child:
                items[name] = ""
                continue
            if child[0].tag in {"text", "number", "datetime"}:
                value = "".join(child[0].itertext())
            elif child[0].tag in {"textlist", "numberlist", "datetimelist"}:
                value = "\n".join("".join(c.itertext()) for c in child[0])
            elif child[0].tag == "richtext":
                value = "\n".join("".join(p.itertext()) for p in child[0].iter("par"))
                warnings.append(
                    f"記錄 {index + 1} 欄位 {name} richtext 僅轉為文字；版面保留於原始 DXL"
                )
            else:
                value = "".join(child[0].itertext())
                warnings.append(
                    f"記錄 {index + 1} 欄位 {name} 的 {child[0].tag} 未轉換，僅保留文字及原始 DXL"
                )
            if len(value) > 20000:
                raise ValidationError("DXL 欄位文字過長，需先分批轉換")
            items[name] = value
        info = doc.find("noteinfo")
        unid = info.get("unid", "") if info is not None else ""
        if unid and (
            len(unid) != 32 or any(c not in "0123456789abcdefABCDEF" for c in unid)
        ):
            raise ValidationError("Notes UNID 格式不正確")
        result.append(
            {
                "unid": unid.upper(),
                "form": doc.get("form", items.get("Form", "")),
                "items": items,
                "attachments": files,
            }
        )
    if list(root.iter("form")):
        warnings.append(
            "包含 Notes 設計元素；公式、LotusScript、版面及簽核規則不會自動執行，需人工設定目標版型"
        )
    return {"records": result, "warnings": sorted(set(warnings))}
