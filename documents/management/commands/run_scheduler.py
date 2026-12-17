import time
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from documents.maintenance import run_tick


class Command(BaseCommand):
    help = "Run backups, restoration and expired temporary-draft cleanup"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        while True:
            try:
                worked = run_tick()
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
