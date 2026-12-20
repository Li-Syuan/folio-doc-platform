"""One request per disposable Docker sandbox. No Django import in the supervisor."""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scripts.release_tree import MAX_BYTES, candidate, frame, tree


def check(job):
    # Never expose this function as a local fallback for a missing sandbox.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        root = Path(tmp)
        result = candidate(Path("/app"), job, root)
        if tree(root, {}) != result["sha"]:
            raise ValueError("Mismatch after staging")
        # Bounded tmpfs and a fixed exit protocol; no submitted text returned to the caller.
        with tempfile.TemporaryFile(dir="/tmp") as log:
            run = subprocess.run(
                [sys.executable, "-X", "utf8", "scripts/agent_check.py", "all"],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=300,
                check=False,
                env={
                    "HOME": "/tmp",
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
            log.seek(0, 2)
            log.seek(max(0, log.tell() - 8192))
            tail = log.read()
        passed = run.returncode == 0 and tail.strip().endswith(b"PASS agent_check all")
        result = {"status": "passed" if passed else "failed", "sha": result["sha"]}
        if not passed:
            # Never return raw log text, exception messages, file contents or environment.
            tests = re.findall(
                rb"(?m)^(?:FAIL|ERROR): (test_[A-Za-z0-9_]{1,100}) ", tail
            )
            kinds = re.findall(
                rb"(?m)^(AssertionError|RuntimeError|SyntaxError|NameError|ImportError|TypeError|ValueError|KeyError|AttributeError|IndentationError)[:\n]",
                tail,
            )
            result["diagnostic"] = (
                " ".join(x.decode() for x in [*tests[:2], *kinds[:1]]) or "check_failed"
            )
        return result


def main():
    if (
        os.getuid() == 0
        or not os.path.isfile("/.dockerenv")
        or os.access("/app", os.W_OK)
    ):
        raise SystemExit("The isolated image is required")
    # No writable bind mount, persistent output, database or network. Exit after one test.
    with socket.socket(socket.AF_UNIX) as sock:
        while True:
            try:
                sock.connect("/jobs/check.sock")
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(1)
        sock.settimeout(20)
        signal.alarm(325)
        try:
            with sock.makefile("rb") as reader:
                job = json.loads(reader.readline(MAX_BYTES + 1))
            result = check(job)
        except subprocess.TimeoutExpired:
            result = {"status": "timeout"}
        except (KeyError, TypeError, ValueError, OSError):
            result = {"status": "invalid"}
        sock.sendall(frame(result))


if __name__ == "__main__":
    main()
