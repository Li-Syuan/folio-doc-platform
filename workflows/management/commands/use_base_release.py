"""Operator escape hatch for a broken UI or an intentional base image upgrade."""

import uuid

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from documents.maintenance_lock import lock
from documents.models import Audit
from workflows.models import ReleaseState
from workflows.releases import mark


class Command(BaseCommand):
    help = "Show release token, or explicitly discard local overrides and boot the installed image"

    def add_arguments(self, parser):
        parser.add_argument("--confirm-token")

    def handle(self, *args, **options):
        with lock(), transaction.atomic():
            state = ReleaseState.objects.select_for_update().get(pk=1)
            if not options["confirm_token"]:
                self.stdout.write(
                    f"{state.phase} {state.token} {state.active.get('sha', 'base')}"
                )
                return
            if options["confirm_token"] != state.token:
                raise CommandError("Release changed. Check the token again.")
            for snapshot in [state.active, state.fallback.get("active", {})]:
                mark(snapshot, "deployed", "rolled_back")
                mark(snapshot, "deploying", "deploy_failed")
            Audit.objects.create(action=f"主機管理員回復基礎映像 · {state.token}")
            state.phase = "stable"
            state.token = uuid.uuid4().hex
            state.active, state.previous, state.fallback = {}, {}, {}
            state.web_ack = state.scheduler_ack = ""
            state.deadline = None
            state.message = "主機管理員已指定基礎映像，請確認服務狀態"
            state.save()
            self.stdout.write(state.message)
