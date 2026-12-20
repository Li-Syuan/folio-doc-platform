import os
import socket

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

django_app = get_wsgi_application()


def application(environ, start_response):
    # Waitress strips standard forwarded headers. Caddy overwrites its own
    # scheme marker. Resolve the Compose peer at request time across restarts.
    marker = environ.pop("HTTP_X_FOLIO_PROTO", None)
    environ.pop("HTTP_X_FORWARDED_PROTO", None)
    if os.getenv("TRUST_PROXY") == "1" and marker == "https":
        try:
            peers = socket.getaddrinfo("gateway", None, type=socket.SOCK_STREAM)
        except OSError:
            peers = []
        if any(addr[4][0] == environ.get("REMOTE_ADDR") for addr in peers):
            environ["wsgi.url_scheme"] = "https"
    return django_app(environ, start_response)
