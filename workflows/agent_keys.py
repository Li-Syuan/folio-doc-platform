"""One endpoint-bound secret per installation, outside the DB and workspace ZIP."""

import base64
import json
import os
import tempfile
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables


def location():
    path = os.getenv("FOLIO_AGENT_KEY_DIR")
    if not path:
        raise ValidationError("請掛載專用金鑰卷或使用主機提供的金鑰")
    return Path(path) / "company.token"


def cipher():
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"folio/agent/credential/v1",
    ).derive(settings.SECRET_KEY.encode())
    return Fernet(base64.urlsafe_b64encode(key))


@sensitive_variables()
def prepare(request, config, previous):
    """Publish only an opaque generation ID. Fail closed after rotation or restore."""
    secret = request.POST.get("api_key", "")
    if secret and request.POST.get("forget_key"):
        raise ValidationError("請分開操作更換金鑰與移除金鑰")
    config["credential"] = previous.get("credential", "")
    if not secret and not request.POST.get("forget_key"):
        if config["credential"] and config["base_url"] != previous["base_url"]:
            raise ValidationError("更換端點須一併更換或移除原金鑰")
        return
    if not request.is_secure():
        raise ValidationError("請使用 HTTPS 管理金鑰")
    path = location()
    if not secret:
        config["credential"] = ""
        transaction.on_commit(lambda: path.unlink(missing_ok=True))
        return
    if (
        not config["base_url"]
        or not secret.isascii()
        or not secret.isprintable()
        or " " in secret
        or len(secret) > 4096
    ):
        raise ValidationError("請核對公司端點及 API 金鑰格式")
    generation = uuid.uuid4().hex
    token = cipher().encrypt(
        json.dumps([config["base_url"].rstrip("/"), generation, secret]).encode()
    )
    config["credential"] = generation

    def install():
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(token)
        os.replace(tmp.name, path)

    if not os.access(path.parent, os.W_OK):
        raise ValidationError("金鑰卷無法寫入")
    transaction.on_commit(install)


@sensitive_variables()
def resolve(config):
    base = config["base_url"].rstrip("/")
    pinned = os.getenv("FOLIO_AGENT_BASE_URL", "").rstrip("/")
    if pinned and pinned != base:
        raise ValueError("Endpoint mismatch")
    if config["credential"]:
        try:
            endpoint, generation, key = json.loads(
                cipher().decrypt(location().read_bytes())
            )
        except InvalidToken as exc:
            raise ValueError("Credential unavailable") from exc
        if endpoint != base or generation != config["credential"]:
            raise ValueError("Credential changed")
        return key
    if not pinned:
        raise ValueError("Missing endpoint")
    return os.getenv("UNITHELPER_API_KEY") or os.getenv("UNIT_HELPER_API_KEY")
