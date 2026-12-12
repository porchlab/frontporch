from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from directory.models import CallLogWorker


class Command(BaseCommand):
    help = "Fail if this source has not completed an ingestion pass in the last minute."

    def handle(self, *args, **options):
        now = timezone.now()
        if not CallLogWorker.objects.filter(
            name=settings.CALL_LOG_SOURCE,
            last_success__gte=now - timedelta(minutes=1),
            last_success__lte=now,
        ).exists():
            raise CommandError("Call log worker has no recent successful ingestion pass.")
