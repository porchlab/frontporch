"""Family VoIP.ms account setup. The provider keeps the emergency address."""

import phonenumbers

from cryptography.fernet import Fernet
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .asterisk.ami import AsteriskManagerError
from .asterisk.apply import manager_client
from .asterisk.family_trunk import provider_context, provider_name, provider_prefix
from .models import ExternalPhoneNumber, Family, FamilyVoipAccount, Parent
from .services import record_activity
from .views import _require_parent


class AccountForm(forms.Form):
    public_number = forms.CharField(label="U.S. public number", max_length=32)
    emergency_number = forms.CharField(
        label="Provider-registered U.S. emergency callback number",
        help_text="Enter your family’s public number here if you registered it for E911.",
        max_length=32,
        required=False,
    )
    server = forms.RegexField(
        label="VoIP.ms server",
        max_length=80,
        regex=r"\A[a-z0-9][a-z0-9-]*\.voip\.ms\Z",
        help_text="Use the server assigned to your number, such as atlanta.voip.ms.",
    )
    username = forms.RegexField(
        label="SIP subaccount username",
        max_length=64,
        regex=r"\A[0-9]+_[A-Za-z0-9_]+\Z",
    )
    password = forms.RegexField(
        label="SIP subaccount password",
        max_length=128,
        regex=r"\A[A-Za-z0-9!@%_.+=-]+\Z",
        strip=False,
        widget=forms.PasswordInput,
        help_text="Use letters, digits, or ! @ % _ . + = - in the dedicated SIP password.",
    )

    def clean_public_number(self):
        return _us_number(self.cleaned_data["public_number"])

    def clean_emergency_number(self):
        value = self.cleaned_data["emergency_number"]
        return _us_number(value) if value else ""


class GuardianForwardingForm(forms.Form):
    guardian = forms.ModelChoiceField(
        label="Unknown callers",
        required=False,
        queryset=Parent.objects.none(),
        empty_label="Block unknown callers (default)",
        help_text="Choose a guardian to ring their personal phone. Eligible guardians have a personal number enabled in their calling settings.",
    )

    def __init__(self, *args, family_id, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[
            "guardian"
        ].queryset = FamilyVoipAccount.forwarding_candidates().filter(
            family_id=family_id
        )


def _us_number(value):
    number = ExternalPhoneNumber.normalize(value)
    if phonenumbers.region_code_for_number(phonenumbers.parse(number)) != "US":
        raise forms.ValidationError("Enter your provider-issued U.S. number.")
    return number


def registration_status(account):
    if not account:
        return "No account configured"
    if not all(
        (
            settings.ASTERISK_AMI_HOST,
            settings.ASTERISK_AMI_USERNAME,
            settings.ASTERISK_AMI_PASSWORD,
        )
    ):
        return "Registration status unavailable"
    try:
        commands = ["pjsip show registrations"]
        if account.disconnected_at:
            commands.append(f"dialplan show {provider_context(account.family_id)}")
        result, *contexts = manager_client().run_cli_commands(tuple(commands))
    except (OSError, AsteriskManagerError, ImproperlyConfigured):
        return "Registration status unavailable"
    # A failed reload during replacement can leave an older revision live.
    # Inspect all registrations in this household even after several updates.
    prefix = provider_prefix(account.family_id)
    name = provider_name(account.family_id, account.pk)
    state = "Registration not found"
    for line in result.output.splitlines():
        fields = line.split()
        if len(fields) < 3 or not fields[0].startswith(prefix):
            continue
        if account.disconnected_at:
            return "Removal pending on the PBX"
        if fields[0].partition("/")[0] != name:
            return "Previous account still present on the PBX"
        state = "Registered" if fields[2] == "Registered" else "Not registered"
    if account.disconnected_at:
        absent = (
            f"There is no existence of '{provider_context(account.family_id)}' context"
        )
        if (
            "Objects found:" in result.output or "No objects found" in result.output
        ) and absent in contexts[0].output:
            return "Disconnected"
        return "Removal pending or unverified on the PBX"
    return state


@login_required
@never_cache
@sensitive_post_parameters("password")
@require_http_methods(["GET", "POST"])
def account_settings(request):
    parent = _require_parent(request)
    forwarding = request.method == "POST" and request.POST.get("action") == "forwarding"
    form = AccountForm(
        request.POST if request.method == "POST" and not forwarding else None
    )
    account = FamilyVoipAccount.objects.filter(family_id=parent.family_id).first()
    forwarding_form = GuardianForwardingForm(
        request.POST if forwarding else None,
        family_id=parent.family_id,
        initial={"guardian": account.forwarding_guardian_id if account else None},
    )
    if forwarding and forwarding_form.is_valid():
        try:
            _set_forwarding(
                parent,
                request.user,
                request.POST.get("revision", ""),
                forwarding_form.cleaned_data["guardian"],
            )
        except forms.ValidationError as error:
            forwarding_form.add_error(None, error)
        else:
            return redirect("directory:voip_account")
    if request.method == "GET" and account and not account.disconnected_at:
        form = AccountForm(
            initial={
                name: getattr(account, name)
                for name in ("public_number", "emergency_number", "username", "server")
            }
        )
    disconnect = request.POST.get("action") == "disconnect"
    if (
        request.method == "POST"
        and not forwarding
        and (disconnect or (settings.VOIP_ENCRYPTION_KEY and form.is_valid()))
    ):
        try:
            _replace_account(
                parent,
                request.user,
                request.POST.get("revision", ""),
                None if disconnect else form.cleaned_data,
            )
        except forms.ValidationError as error:
            form.add_error(None, error)
        except IntegrityError as error:
            # The unique constraint also covers simultaneous claims by different households.
            if getattr(error.__cause__, "sqlstate", None) != "23505":
                raise
            form.add_error(
                None, "This subaccount is unavailable. Use a dedicated subaccount."
            )
        else:
            return redirect("directory:voip_account")
    return render(
        request,
        "directory/voip_account.html",
        {
            "form": form,
            "forwarding_form": forwarding_form,
            "account": account,
            "registration": registration_status(account),
            "enabled": bool(settings.VOIP_ENCRYPTION_KEY),
            "section": "settings",
        },
    )


def _locked_account(parent, user, revision):
    guardian = (
        Parent.objects.select_for_update()
        .filter(
            pk=parent.pk,
            user=user,
            family_id=parent.family_id,
            is_guardian=True,
            user__is_active=True,
        )
        .first()
    )
    if guardian is None:
        raise PermissionDenied
    family = Family.objects.select_for_update().get(pk=guardian.family_id)
    current = FamilyVoipAccount.objects.filter(family=family).first()
    if revision != (str(current.pk) if current else ""):
        raise forms.ValidationError(
            "Your account changed. Reload this page before making another change."
        )
    return guardian, family, current


@transaction.atomic
def _set_forwarding(parent, user, revision, target):
    guardian, family, current = _locked_account(parent, user, revision)
    if not current or current.disconnected_at:
        raise forms.ValidationError(
            "Connect a family account before setting up forwarding."
        )
    if (
        target
        and not FamilyVoipAccount.forwarding_candidates()
        .filter(family=family, pk=target.pk)
        .exists()
    ):
        raise forms.ValidationError("Choose an eligible guardian in your household.")
    current.forwarding_guardian = target
    current.save(update_fields=["forwarding_guardian", "updated_at"])
    record_activity(
        guardian, "Updated the family's unknown-caller forwarding preference."
    )


@transaction.atomic
def _replace_account(parent, user, revision, data):
    guardian, family, current = _locked_account(parent, user, revision)
    if data is None:
        if current:
            current.disconnected_at = timezone.now()
            current.encrypted_password = ""
            current.username = None
            current.forwarding_guardian = None
            current.emergency_verified_at = current.number_verified_at = None
            current.save()
        record_activity(guardian, "Requested removal of the family VoIP account.")
        return
    if current:
        current.delete()
    FamilyVoipAccount.objects.create(
        family=family,
        public_number=data["public_number"],
        emergency_number=data["emergency_number"],
        server=data["server"],
        username=data["username"],
        encrypted_password=Fernet(settings.VOIP_ENCRYPTION_KEY)
        .encrypt(data["password"].encode())
        .decode(),
    )
    record_activity(guardian, "Submitted new family VoIP account settings.")
