"""Live HTTPS acceptance using two accounts. Creates a synthetic review form.

Run against a test deployment only. Passwords come from environment variables;
TLS always verifies against the provided CA. Does not alter firewall/trust stores.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import re
import socket
import time
import uuid
from urllib.parse import urlsplit

import requests
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from PIL import Image


def csrf(html):
    return re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)[1]


class Client:
    def __init__(self, base, ca, username, password):
        self.base = base.rstrip("/")
        self.session = requests.Session()
        self.session.verify = ca
        self.session.trust_env = False
        self.client = str(uuid.uuid4())
        response = self.get("/login/")
        response = self.session.post(
            self.base + "/login/",
            data={
                "username": username,
                "password": password,
                "csrfmiddlewaretoken": csrf(response.text),
            },
            headers={"Referer": self.base + "/login/"},
            timeout=30,
        )
        assert "/login/" not in response.url, f"Login failed for {username}"
        self.token = csrf(self.get("/forms/").text)

    def get(self, path):
        return self.session.get(self.base + path, timeout=30)

    def post(self, path, status=200, **kwargs):
        response = self.session.post(
            self.base + path,
            headers={"X-CSRFToken": self.token, "Referer": self.base + path},
            timeout=30,
            **kwargs,
        )
        assert response.status_code == status, (
            f"{path}: {response.status_code} {response.text[:200]}"
        )
        return response


def office_files():
    word = Document()
    word.add_heading("合成附件 · Word", 0)
    word.add_paragraph("Read-only attachment validation 2026")
    sheet = Workbook()
    sheet.active.append(["合成測試", "數量"])
    sheet.active.append(["Example", 42])
    slide = Presentation()
    s = slide.slides.add_slide(slide.slide_layouts[0])
    s.shapes.title.text = "合成附件 · PowerPoint"
    for filename, obj in [
        ("example.docx", word),
        ("example.xlsx", sheet),
        ("example.pptx", slide),
    ]:
        stream = io.BytesIO()
        obj.save(stream)
        yield filename, stream.getvalue()
    stream = io.BytesIO()
    Image.new("RGB", (800, 1000), "white").save(stream, "PDF")
    yield "example.pdf", stream.getvalue()


def run(args):
    if args.connect_host:
        original = socket.getaddrinfo
        hostname = urlsplit(args.base).hostname
        socket.getaddrinfo = lambda host, *a, **kw: original(
            args.connect_host if host == hostname else host, *a, **kw
        )
    owner = Client(args.base, args.ca, "admin", os.environ["FOLIO_ADMIN_PASSWORD"])
    editor = Client(args.base, args.ca, "reader", os.environ["FOLIO_READER_PASSWORD"])
    new_path = re.search(
        r'data-template="申請與會簽單（合成示範）" href="(/forms/new/[^"]+)"',
        owner.get("/forms/").text,
    )[1]
    page = owner.get(new_path).text
    group = re.search(r'name="department".*?<option value="(\d+)"', page, re.S)[1]
    member = re.search(r'name="editors" value="(\d+)">reader<', page)[1]
    created = owner.post(
        new_path,
        data={
            "title": "內網驗證 · 欄位共編與附件 " + time.strftime("%Y%m%d-%H%M%S"),
            "department": group,
            "editors": member,
            "reviewers": member,
        },
    )
    path = created.url.removeprefix(owner.base)
    checks = []

    def action(who, key, action, lease=None, value=None, status=200):
        data = {"action": action, "client": who.client, **(lease or {})}
        if value is not None:
            data["value"] = value
        response = who.post(path + "cells/" + key + "/", status=status, json=data)
        return response.json()

    left = action(owner, "applicant", "acquire")
    action(editor, "applicant", "acquire", status=409)
    right = action(editor, "purpose", "acquire")
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(action, owner, "applicant", "save", left, "測試申請人"),
            pool.submit(
                action, editor, "purpose", "save", right, "不同帳號、不同格並行儲存測試"
            ),
        ]
        for future in futures:
            future.result()
    checks.append("same-cell conflict and independent-cell concurrent HTTPS save")
    old = action(editor, "amount", "acquire")
    owner.post(path + "drop/", json={"user": member})
    action(editor, "amount", "save", old, "111", status=409)
    action(editor, "amount", "save", action(editor, "amount", "acquire"), "222")
    checks.append("manual disconnect fences old token; same account can re-enter")

    for filename, data in office_files():
        owner.post(path + "attachments/", files={"file": (filename, data)})
    ids = list(
        dict.fromkeys(
            re.findall(r'href="(/attachments/[^\"]+/)"', owner.get(path).text)
        )
    )
    assert len(ids) == 4
    for attachment in ids:
        for _ in range(90):
            view = editor.get(attachment)
            if "/pages/1/" in view.text:
                break
            time.sleep(2)
        else:
            raise AssertionError("Preview conversion did not complete: " + attachment)
        first = owner.get(attachment + "pages/1/")
        second = editor.get(attachment + "pages/1/")
        assert first.status_code == second.status_code == 200
        assert first.headers["Content-Type"] == "image/jpeg"
        assert "no-store" in first.headers["Cache-Control"]
        assert first.content != second.content, "Missing user-specific watermark"
        assert editor.get(attachment + "original/").status_code == 403
        anonymous = requests.get(
            owner.base + attachment + "pages/1/",
            verify=args.ca,
            allow_redirects=False,
            timeout=30,
        )
        assert anonymous.status_code == 302
    checks.append(
        "DOCX XLSX PPTX PDF conversion, per-user raster watermark, original denial, login enforcement"
    )

    revision = owner.get(path + "state/").json()["revision"]
    owner.post(path + "transition/", json={"action": "submit", "revision": revision})
    owner.post(
        path + "transition/",
        status=403,
        json={"action": "approve", "revision": revision},
    )
    action(
        editor,
        "quality_note",
        "save",
        action(editor, "quality_note", "acquire"),
        "簽核時修訂",
    )
    editor.post(
        path + "transition/",
        status=409,
        json={"action": "approve", "revision": revision},
    )
    revision = owner.get(path + "state/").json()["revision"]
    editor.post(path + "transition/", json={"action": "approve", "revision": revision})
    assert owner.get(path + "state/").json()["status"] == "approved"
    action(owner, "purpose", "acquire", status=403)
    owner.post(path + "transition/", json={"action": "reopen", "revision": revision})
    checks.append(
        "self-approval denied, stale review rejected, final approval freezes writes, owner can reopen"
    )
    report = {
        "base": args.base,
        "connect_host_override": args.connect_host,
        "form_url": owner.base + path,
        "form_id": path.split("/")[2],
        "checks": checks,
        "attachments": ids,
        "physical_second_computer": False,
    }
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--ca", required=True)
    parser.add_argument("--report", default="data/lan/validation.json")
    parser.add_argument(
        "--connect-host",
        help="Test-only routing override; preserves TLS certificate hostname verification. Report explicitly distinguishes this from LAN reachability.",
    )
    run(parser.parse_args())
