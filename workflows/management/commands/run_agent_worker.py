"""Trusted control process, independent of the two replaceable services."""

import time
from threading import Thread

from django.core.management.base import BaseCommand
from django.db import DatabaseError, close_old_connections, connections

from documents.maintenance_lock import lock
from workflows import agent_jobs, releases
from workflows.models import AgentRequest


class Command(BaseCommand):
    help = "Check sandbox proposals and monitor deployment health"

    def work(self):
        try:
            agent_jobs.run_next()
        except (DatabaseError, OSError) as exc:
            self.stderr.write(type(exc).__name__)
        finally:
            connections.close_all()

    def handle(self, *args, **options):
        worker = None
        while True:
            try:
                with lock(exclusive=False, blocking=False):
                    releases.monitor()
                    if (
                        worker is None or not worker.is_alive()
                    ) and AgentRequest.objects.filter(
                        state__in=["queued", "running"]
                    ).exists():
                        worker = Thread(target=self.work, daemon=True)
                        worker.start()
            except (DatabaseError, OSError) as exc:
                self.stderr.write(type(exc).__name__)
            close_old_connections()
            time.sleep(3)
