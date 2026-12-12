import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from directory.call_log_recovery import MAX_MANIFEST_BYTES, recover_calls


class Command(BaseCommand):
    help = "Validate a private, reviewed historical manifest. Dry run unless --apply is given."

    def add_arguments(self, parser):
        parser.add_argument("manifest")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            with Path(options["manifest"]).open("rb") as stream:
                raw = stream.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise ValueError("Manifest too large")
            counts = recover_calls(json.loads(raw), apply=options["apply"])
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            # Do not put private input, filenames, labels or JSON errors in logs.
            raise CommandError("Recovery rejected; privately check the manifest, ownership and replay consistency.") from None
        self.stdout.write(
            f"{'Applied' if options['apply'] else 'Dry run'}: "
            f"{counts['imported']} calls, {counts['replayed']} replays, "
            f"{counts['expired']} expired."
        )
