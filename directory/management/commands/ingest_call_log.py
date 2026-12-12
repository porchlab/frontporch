import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from directory.call_log import import_directory, maintain_spool, purge_expired


class Command(BaseCommand):
    help = "Import private Asterisk CEL files, resuming durable checkpoints."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--directory", default=settings.CALL_LOG_DIRECTORY)

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            try:
                purge_expired()
                maintain_spool(options["directory"])
                count = import_directory(options["directory"], settings.CALL_LOG_SOURCE)
            except (ValueError, OSError) as exc:
                # Event payloads can contain private family data. Never echo them.
                raise CommandError(
                    "Call log import stopped; check file availability, format and rotation."
                ) from None
            if options["once"]:
                self.stdout.write(f"Imported {count} event records.")
                return
            time.sleep(0.1 if count >= 10000 else 5)
