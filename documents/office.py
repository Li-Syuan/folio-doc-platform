"""ONLYOFFICE commands and document-session lifecycle.

Editing sessions belong to a document key, not to the user whose browser last
supplied a callback URL. A signed callback can persist a shared session even
after that user closes a tab or an administrator disconnects them.
"""

import hashlib
import uuid
from urllib.parse import urlparse

import jwt
import requests
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.contrib.auth.models import User

from .models import Document, Audit
from .services import save_version


def command(doc, kind, **kwargs):
    payload = {"c": kind, "key": str(doc.office_key), **kwargs}
    body = {
        **payload,
        "token": jwt.encode(payload, settings.OFFICE_SECRET, algorithm="HS256"),
    }
    response = requests.post(
        settings.OFFICE_INTERNAL + "/command",
        params={"shardkey": str(doc.office_key)},
        json=body,
        timeout=12,
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result.get("error"), int):
        raise ValueError("Invalid Office response")
    return result


def may_manage(user, doc):
    return user.is_superuser or doc.owner_id == user.pk


def callback(scope, payload):
    key = str(payload.get("key", ""))
    if key != scope["key"]:
        raise PermissionDenied
    status = payload.get("status")
    if status not in (1, 2, 3, 4, 6, 7):
        raise ValueError("Unsupported callback status")
    with transaction.atomic():
        doc = Document.objects.select_for_update().get(pk=scope["doc"])
        if str(doc.office_key) != key:
            # Previously committed final callbacks can be retried after key rotation.
            if (
                status in (2, 4)
                and Audit.objects.filter(
                    document=doc, action=f"Office session closed {key}"
                ).exists()
            ):
                return
            raise ValueError("Stale document session")
        if status == 1:
            doc.office_users = [str(u) for u in payload.get("users", [])]
            doc.office_busy = True
            doc.save(update_fields=["office_users", "office_busy"])
            return
        if status in (3, 7):
            doc.office_error = "Office 儲存失敗；請保留編輯器並重試。"
            doc.save(update_fields=["office_error"])
            return
        if status in (2, 6):
            url = urlparse(payload.get("url", ""))
            internal = urlparse(settings.OFFICE_INTERNAL)
            public = urlparse(settings.OFFICE_PUBLIC)
            if (url.scheme, url.netloc) not in {
                (internal.scheme, internal.netloc),
                (public.scheme, public.netloc),
            } or not url.path.startswith("/cache/"):
                raise PermissionDenied
            url = url._replace(
                scheme=internal.scheme, netloc=internal.netloc, fragment=""
            ).geturl()
            data = bytearray()
            with requests.get(
                url, stream=True, timeout=40, allow_redirects=False
            ) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Unexpected download status")
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > 25 * 1024 * 1024:
                        raise ValueError("File too large")
            latest = doc.versions.first()
            # Compare bytes to make force-save retries idempotent.
            with latest.file.open("rb") as original:
                unchanged = (
                    hashlib.sha256(original.read()).digest()
                    == hashlib.sha256(data).digest()
                )
            contributors = [
                str(u) for u in payload.get("users", []) if str(u) in doc.office_editors
            ]
            author = User.objects.filter(pk__in=contributors).first() or doc.owner
            if not unchanged:
                save_version(doc, bytes(data), latest.filename, author)
                Audit.objects.create(
                    document=doc,
                    user=author,
                    action=("Office last editors: " + ",".join(contributors))[:80],
                )
            doc.office_saved_at = timezone.now()
            doc.office_error = ""
        if status in (2, 4):
            doc.office_busy = False
            doc.office_users = []
            doc.office_editors = []
            doc.office_key = uuid.uuid4()
            Audit.objects.create(document=doc, action=f"Office session closed {key}")
        doc.save()
