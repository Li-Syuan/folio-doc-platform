"""Deterministic, explicit source inventory shared by app, test box and launcher."""

import difflib
import hashlib
import json

MODULES = {
    "admin": (
        "營運中心",
        [
            "workflows/operations.py",
            "templates/operations.html",
            "static/operations.css",
        ],
    ),
    "routing": (
        "簽核引擎",
        [
            "workflows/routing.py",
            "workflows/rules.py",
            "static/flow.js",
            "static/route-map.js",
        ],
    ),
    "forms": (
        "表單",
        [
            "workflows/services.py",
            "workflows/views.py",
            "static/forms.js",
            "static/studio.js",
        ],
    ),
    "documents": (
        "文件",
        ["documents/services.py", "documents/views.py", "static/collaboration.js"],
    ),
    "backup": ("備份", ["documents/maintenance.py", "documents/lifecycle.py"]),
}

ALLOWED = {p for _, paths in MODULES.values() for p in paths}
MAX_BYTES = 4 * 1024 * 1024


def inventory(root):
    names = [
        "manage.py",
        "requirements.txt",
        "requirements-linux.lock",
        "scripts/agent_check.py",
        "scripts/office-idle.js",
        "scripts/release_tree.py",
        "scripts/isolated_check.py",
        "scripts/serve_release.py",
    ]
    names.extend(
        p.relative_to(root).as_posix() for p in (root / "scripts").glob("*.test.cjs")
    )
    for folder, suffixes in [
        ("config", {".py"}),
        ("documents", {".py"}),
        ("workflows", {".py"}),
        ("templates", {".html"}),
        ("static", {".js", ".css"}),
    ]:
        names.extend(
            p.relative_to(root).as_posix()
            for p in (root / folder).rglob("*")
            if p.suffix in suffixes
        )
    return sorted(names)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read(root, name):
    file = root / name
    if file.is_symlink() or not file.resolve().is_relative_to(root.resolve()):
        raise ValueError("Invalid source")
    return file.read_text(encoding="utf-8")


def tree(root, files, directory=None):
    if not isinstance(files, dict) or not files.keys() <= ALLOWED:
        raise ValueError("Invalid override")
    manifest = {}
    for name in inventory(root):
        value = files[name] if name in files else read(root, name)
        manifest[name] = digest(value)
        if directory:
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value, encoding="utf-8", newline="\n")
    if not ALLOWED <= manifest.keys():
        raise ValueError("Missing files")
    return digest(json.dumps(manifest, sort_keys=True))


def apply_change(source, path, change):
    if path not in ALLOWED or not isinstance(change, dict):
        raise ValueError("Unknown target")
    before, after = change["before"], change["after"]
    if not before and not after:
        return source, ""
    if (
        not before.strip()
        or before == after
        or max(len(before), len(after)) > 8000
        or "\0" in before + after
        or source.count(before) != 1
    ):
        raise ValueError("Expected one exact replacement")
    updated = source.replace(before, after, 1)
    if not updated.endswith("\n"):
        updated += "\n"
    patch = "".join(
        difflib.unified_diff(
            source.splitlines(True), updated.splitlines(True), "a/" + path, "b/" + path
        )
    )
    if not patch or len(updated.encode()) > 512 * 1024:
        raise ValueError("Invalid change")
    return updated, patch


def candidate(root, job, directory=None):
    """Apply the precise edit and require a byte-for-byte match to the review diff."""
    path = job["path"]
    if path not in MODULES[job["suite"]][1]:
        raise ValueError("Wrong module")
    files = job["files"].copy()
    if tree(root, files) != job["base"]:
        raise ValueError("Stale base")
    original = files[path] if path in files else read(root, path)
    value, patch = apply_change(original, path, job["change"])
    if patch != job["patch"]:
        raise ValueError("Changed diff")
    if patch:
        files[path] = value
    return {"files": files, "sha": tree(root, files, directory)}


def frame(obj):
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    if len(body) > MAX_BYTES:
        raise ValueError("Payload too large")
    return body + b"\n"
