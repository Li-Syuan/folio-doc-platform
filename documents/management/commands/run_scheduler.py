import time
from threading import Thread

from django.core.management.base import BaseCommand
from django.db import DatabaseError, close_old_connections, connections

from documents.maintenance import run_tick
from workflows.agent_jobs import run_next


class Command(BaseCommand):
    help = "Run backups, restoration and expired temporary-draft cleanup"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def check_agent(self):
        try:
            run_next()
        except BlockingIOError:
            pass
        except (OSError, DatabaseError) as exc:
            self.stderr.write(f"Agent check failed: {type(exc).__name__}")
        finally:
            connections.close_all()

    def handle(self, *args, **options):
        worker = None
        while True:
            try:
                worked = run_tick()
                if not worked and options["once"]:
                    worked = run_next()
                elif not worked and (worker is None or not worker.is_alive()):
                    # Keep the reminder loop responsive during a test run.
                    worker = Thread(target=self.check_agent, daemon=True)
                    worker.start()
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
