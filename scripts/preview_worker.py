"""Unprivileged, network-isolated Office -> raster preview worker."""

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
import uuid
import zipfile

ROOT = Path("/work")


def command(args):
    process = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
    )
    try:
        stdout, stderr = process.communicate(timeout=120)
        if process.returncode:
            raise ValueError("轉換程式拒絕此附件")
        return stdout.decode(errors="replace")
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise ValueError("附件轉換逾時")


def convert(job):
    identifier = str(uuid.UUID(job["id"]))
    source = (ROOT / job["source"]).resolve()
    output = ROOT / "previews" / identifier
    output.mkdir(parents=True, exist_ok=True)
    result = {"status": "error", "sha256": job["sha256"], "pages": 0}
    try:
        if (
            not source.is_relative_to((ROOT / "originals").resolve())
            or source.stat().st_size > 25 * 1024 * 1024
        ):
            raise ValueError("Invalid source")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != job["sha256"]:
            raise ValueError("Checksum mismatch")
        extension = source.suffix.lower()
        parts = {
            ".docx": "word/document.xml",
            ".xlsx": "xl/workbook.xml",
            ".pptx": "ppt/presentation.xml",
        }
        if extension in parts:
            with zipfile.ZipFile(source) as archive:
                if (
                    not {"[Content_Types].xml", parts[extension]}
                    <= set(archive.namelist())
                    or len(archive.infolist()) > 10000
                    or sum(i.file_size for i in archive.infolist()) > 100 * 1024 * 1024
                ):
                    raise ValueError("Invalid or oversized Office package")
        elif extension == ".pdf":
            if not data.startswith(b"%PDF-"):
                raise ValueError("Invalid PDF signature")
        elif extension in {".doc", ".xls", ".ppt"}:
            if not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
                raise ValueError("Invalid Office binary signature")
        else:
            raise ValueError("Unsupported format")
        with tempfile.TemporaryDirectory() as scratch:
            scratch = Path(scratch)
            if source.suffix.lower() == ".pdf":
                pdf = source
            else:
                profile = scratch / "profile"
                (profile / "user").mkdir(parents=True)
                (profile / "user/registrymodifications.xcu").write_text(
                    """<?xml version="1.0"?><oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item><item oor:path="/org.openoffice.Office.Common/Load"><prop oor:name="UpdateMode" oor:op="fuse"><value>0</value></prop></item></oor:items>"""
                )
                command(
                    [
                        "libreoffice",
                        f"-env:UserInstallation={profile.as_uri()}",
                        "--headless",
                        "--norestore",
                        "--convert-to",
                        "pdf",
                        "--outdir",
                        str(scratch),
                        str(source),
                    ]
                )
                pdf = scratch / (source.stem + ".pdf")
            info = command(["pdfinfo", str(pdf)])
            match = re.search(r"^Pages:\s+(\d+)", info, re.M)
            if not match or not 1 <= int(match.group(1)) <= 100:
                raise ValueError("預覽上限 100 頁")
            pages = int(match.group(1))
            command(
                [
                    "pdftoppm",
                    "-scale-to",
                    "1600",
                    "-png",
                    str(pdf),
                    str(scratch / "page"),
                ]
            )
            for i in range(1, pages + 1):
                matches = list(scratch.glob(f"page-{i:0{len(str(pages))}d}.png"))
                if len(matches) != 1:
                    raise ValueError("Incomplete rendered pages")
                (output / f"page-{i}.png").write_bytes(matches[0].read_bytes())
            result.update(status="ready", pages=pages)
    except Exception:
        result["message"] = (
            "附件無法轉換，可能受密碼保護、格式損壞或超過限制。原檔仍保留。"
        )
    temporary = output / "result.tmp"
    temporary.write_text(json.dumps(result))
    temporary.replace(output / "result.json")


if __name__ == "__main__":
    (ROOT / "queue").mkdir(parents=True, exist_ok=True)
    while True:
        for request in (ROOT / "queue").glob("*.json"):
            work = request.with_suffix(".working")
            try:
                request.replace(work)
                convert(json.loads(work.read_text()))
                work.unlink()
            except Exception:
                # Keep a failed job for operator inspection; never log document bytes.
                if work.exists():
                    work.rename(work.with_suffix(".failed"))
        for work in (ROOT / "queue").glob("*.working"):
            if time.time() - work.stat().st_mtime > 300:
                work.rename(work.with_suffix(".json"))
        time.sleep(2)
