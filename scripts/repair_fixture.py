"""Loopback TLS fixture for compose.agent-test.yaml only. No external API or key."""

import json
import os
import secrets
import ssl
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread


class Handler(BaseHTTPRequestHandler):
    def assistant_headers(self):
        assert self.headers["OpenAI-Beta"] == "assistants=v2"
        assert (
            self.headers["Authorization"]
            == "Bearer " + os.environ["UNITHELPER_API_KEY"]
        )

    def do_GET(self):
        self.assistant_headers()
        if self.path == "/v1/threads/th1/runs/r1":
            return self.reply({"id": "r1", "thread_id": "th1", "status": "completed"})
        assert self.path == "/v1/threads/th1/messages?run_id=r1&order=desc"
        self.reply(
            {
                "data": [
                    {
                        "role": "assistant",
                        "thread_id": "th1",
                        "run_id": "r1",
                        "content": [
                            {"type": "text", "text": {"value": "fixture response"}}
                        ],
                    }
                ]
            }
        )

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.startswith("/v1/threads"):
            self.assistant_headers()
            if self.path == "/v1/threads":
                return self.reply({"id": "th1"})
            if self.path == "/v1/threads/th1/messages":
                assert body == {"role": "user", "content": "fixture probe"}
                return self.reply({"id": "m1"})
            assert self.path == "/v1/threads/th1/runs"
            assert (
                body["assistant_id"] == "asst_fixture" and body["tool_choice"] == "none"
            )
            return self.reply({"id": "r1", "status": "queued"})
        assert self.path == "/v1/chat/completions"
        assert (
            self.headers["Authorization"]
            == "Bearer " + os.environ["UNITHELPER_API_KEY"]
        )
        assert body["model"] == "fixture" and body["stream"] is False
        prompt = json.loads(body["messages"][1]["content"])
        assert set(prompt) == {"task", "failure", "edits"} and prompt["failure"]
        first, second = prompt["edits"]
        assert (
            first["path"] == "workflows/operations.py"
            and "RuntimeError" in first["after"]
        )
        assert second["path"] == "templates/operations.html"
        edit = {
            "path": first["path"],
            "after": "# repaired by fixture\n" + first["before"],
        }
        answer = {"role": "assistant", "content": json.dumps({"edits": [edit]})}
        self.reply({"choices": [{"message": answer}]})

    def reply(self, payload):
        response = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def main():
    if os.getenv("RELEASE_SMOKE") != "1" or os.getenv("DB_VENDOR"):
        raise SystemExit("Test worker only")
    from django.core.management import execute_from_command_line

    from workflows.repair import DEFAULTS, CompanyGateway

    with tempfile.TemporaryDirectory() as tmp:
        cert, key = Path(tmp) / "ca.pem", Path(tmp) / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        with HTTPServer(("127.0.0.1", 9443), Handler) as server:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            os.environ.update(
                UNITHELPER_API_KEY=secrets.token_hex(20),
                FOLIO_AGENT_BASE_URL="https://127.0.0.1:9443/v1",
                FOLIO_AGENT_CA=str(cert),
                DJANGO_SETTINGS_MODULE="config.settings",
            )
            Thread(target=server.serve_forever, daemon=True).start()
            config = dict(
                DEFAULTS,
                enabled=True,
                assistant_id="asst_fixture",
                base_url=os.environ["FOLIO_AGENT_BASE_URL"],
            )
            assert CompanyGateway(config).respond("fixture probe") == "fixture response"
            print("HTTPS Assistants thread and run validated", flush=True)
            execute_from_command_line(["manage.py", "run_agent_worker"])


if __name__ == "__main__":
    main()
