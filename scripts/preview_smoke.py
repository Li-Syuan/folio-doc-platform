"""Exercise the real isolated LibreOffice/Poppler image with synthetic files."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import uuid
from lan_smoke import office_files
from PIL import Image


with tempfile.TemporaryDirectory(prefix="folio-preview-") as folder:
    root = Path(folder)
    for name in ["originals", "previews", "queue"]:
        (root / name).mkdir()
        (root / name).chmod(0o777)
    jobs = []
    for filename, data in [
        *office_files(),
        ("broken.docx", b"not a valid Office document"),
    ]:
        (root / "originals" / filename).write_bytes(data)
        job = {
            "id": str(uuid.uuid4()),
            "source": "originals/" + filename,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        (root / "queue" / (job["id"] + ".json")).write_text(json.dumps(job))
        jobs.append((filename, job))
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        "2g",
        "--cpus",
        "2",
        "--tmpfs",
        "/tmp:size=768m,mode=1777",
    ]
    for name in ["originals", "previews", "queue"]:
        command += [
            "--mount",
            f"type=bind,source={root / name},target=/work/{name}"
            + (",readonly" if name == "originals" else ""),
        ]
    command += [
        "folio-preview:latest",
        "python",
        "-c",
        "import json,worker; from pathlib import Path; [worker.convert(json.loads(p.read_text())) for p in Path('/work/queue').glob('*.json')]; [p.chmod(0o777) for p in Path('/work/previews').rglob('*') if p.is_dir()]",
    ]
    subprocess.run(command, check=True, timeout=600)
    for filename, job in jobs:
        result = json.loads((root / "previews" / job["id"] / "result.json").read_text())
        assert result["sha256"] == job["sha256"]
        if filename == "broken.docx":
            assert result["status"] == "error"
        else:
            assert result["status"] == "ready", (filename, result)
            with Image.open(root / "previews" / job["id"] / "page-1.png") as image:
                assert max(image.size) <= 1600
        print(filename + ": " + result["status"])
