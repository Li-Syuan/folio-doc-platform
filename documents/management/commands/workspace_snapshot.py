from django.core.management.base import BaseCommand, CommandError
from documents import maintenance
from documents.maintenance_lock import lock


class Command(BaseCommand):
    help = "Create, validate, restore or verify portable workspace archives under the maintenance lock"

    def add_arguments(self, parser):
        parser.add_argument(
            "action", choices=["create", "validate", "restore", "verify"]
        )
        parser.add_argument("--name")

    def handle(self, action, name=None, **options):
        with lock():
            if action == "create":
                name = maintenance.create_backup()
                maintenance.validate_backup(name)
                maintenance.pin_backup(name, "operator-snapshot")
                self.stdout.write(name)
            elif action == "verify":
                maintenance.verify_archives()
                self.stdout.write("Archive checksums verified")
            elif not name:
                raise CommandError("--name is required")
            elif action == "validate":
                self.stdout.write(
                    f"{len(maintenance.validate_backup(name))} records verified"
                )
            else:
                self.stdout.write(maintenance.restore_backup(name))
