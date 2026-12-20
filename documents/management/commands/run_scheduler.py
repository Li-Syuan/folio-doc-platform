import os
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from documents.maintenance import run_tick
from workflows.models import ReleaseState


class Command(BaseCommand):
    help = "Run backups, restoration and expired temporary-draft cleanup"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        token = os.environ.get("FOLIO_RELEASE_TOKEN")
        while True:
            try:
                if token:
                    current = ReleaseState.objects.filter(pk=1, token=token)
                    if not current.exists():
                        return
                worked = run_tick()
                if token:
                    current.update(scheduler_ack=token)
            except (BlockingIOError, PermissionError):
                worked = False
            except Exception as exc:
                self.stderr.write(f"Scheduler failed: {type(exc).__name__}")
                if options["once"]:
                    raise
                worked = False
            close_old_connections()
            if options["once"]:
                return
            time.sleep(1 if worked else 30)
