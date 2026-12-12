from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from directory.models import FamilyActivity, FamilyVoipAccount
from directory.voip import registration_status


class Command(BaseCommand):
    help = "Record an operator's verification of an exact family provider account revision."

    def add_arguments(self, parser):
        parser.add_argument("account_id", type=int)
        parser.add_argument(
            "action", choices=("number", "emergency", "clear-emergency", "clear-all")
        )

    @transaction.atomic
    def handle(self, account_id, action, **options):
        try:
            account = FamilyVoipAccount.objects.select_for_update().get(
                pk=account_id, disconnected_at=None
            )
        except FamilyVoipAccount.DoesNotExist:
            raise CommandError(
                "The submitted account revision no longer exists."
            ) from None
        if (
            action in ("number", "emergency")
            and registration_status(account) != "Registered"
        ):
            raise CommandError(
                "The submitted provider account must be registered on the PBX."
            )
        if action == "number":
            account.number_verified_at = timezone.now()
        elif action == "emergency":
            if not account.number_verified_at or not account.emergency_number:
                raise CommandError(
                    "Verify the public number and configure the emergency callback first."
                )
            account.emergency_verified_at = timezone.now()
        else:
            account.emergency_verified_at = None
            if action == "clear-all":
                account.number_verified_at = None
        account.save(
            update_fields=["number_verified_at", "emergency_verified_at", "updated_at"]
        )
        FamilyActivity.objects.create(
            family_id=account.family_id,
            actor=None,
            description=f"Operator updated family phone service verification ({action}).",
        )
