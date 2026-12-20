"""Cross-process lock shared by web requests and the maintenance worker."""

from contextlib import contextmanager
from pathlib import Path
import os
from django.conf import settings
from django.http import HttpResponse


@contextmanager
def lock(name="workspace", exclusive=True, blocking=True):
    root = Path(settings.MAINTENANCE_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    with (root / (name + ".lock")).open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            # Windows locks a byte range even in an empty file. Reading that
            # byte before locking fails immediately when a peer holds it.
            handle.seek(0)
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            msvcrt.locking(handle.fileno(), mode, 1)
        else:
            import fcntl

            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(handle, mode | (0 if blocking else fcntl.LOCK_NB))
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class WorkspaceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/health/":
            return self.get_response(request)
        flag = Path(settings.MAINTENANCE_ROOT) / "active"
        if flag.exists():
            return HttpResponse(
                "系統維護中，請稍後重新整理。",
                status=503,
                headers={"Retry-After": "10"},
            )
        # Prevent concurrent requests creating work for a departing account
        # between the final scope check and deactivation.
        transfer = (
            request.method == "POST"
            and request.path_info == "/admin/control/"
            and request.GET.get("tab") == "transfer"
        )
        with lock(exclusive=transfer):
            if flag.exists():
                return HttpResponse("系統維護中，請稍後重新整理。", status=503)
            return self.get_response(request)
