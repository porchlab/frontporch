from __future__ import annotations

from typing import TYPE_CHECKING
from dataclasses import dataclass, field

from cryptography.fernet import Fernet
from django.conf import settings
from django.views.decorators.debug import sensitive_variables


if TYPE_CHECKING:
    from .domain import ParentPhoneEndpoint


def provider_prefix(family_id):
    return f"family-trunk-{family_id}-"


def provider_name(family_id, account_id):
    return f"{provider_prefix(family_id)}{account_id}"


def provider_context(family_id):
    return f"byop-inbound-{family_id}"


@dataclass(frozen=True)
class FamilyTrunk:
    account_id: int
    family_id: int
    public_number: str
    server: str
    username: str
    password: str = field(repr=False)
    verified: bool
    emergency_number: str
    forwarding_target: ParentPhoneEndpoint | None = None

    @classmethod
    @sensitive_variables()
    def from_account(cls, account, forwarding_target=None):
        return cls(
            account.pk,
            account.family_id,
            account.public_number,
            account.server,
            account.username,
            Fernet(settings.VOIP_ENCRYPTION_KEY)
            .decrypt(account.encrypted_password.encode())
            .decode(),
            bool(account.number_verified_at),
            account.emergency_number if account.emergency_verified_at else "",
            forwarding_target
            if forwarding_target and forwarding_target.family_id == account.family_id
            else None,
        )

    @property
    def name(self):
        return provider_name(self.family_id, self.account_id)

    @property
    def context(self):
        return provider_context(self.family_id)

    @property
    def caller_id(self):
        return self.public_number.removeprefix("+1")

    def pjsip_lines(self):
        # The registration line parameter identifies this account even when
        # several households register on the same provider POP.
        return [
            f"[{self.name}](endpoint-basic)",
            f"context={self.context}",
            "identify_by=ip",
            "acl=frontporch-voipms",
            f"aors={self.name}",
            f"outbound_auth={self.name}",
            f"from_domain={self.server}",
            "send_rpid=yes",
            "",
            f"[{self.name}](auth-userpass)",
            f"username={self.username}",
            f"password={self.password}",
            "",
            f"[{self.name}]",
            "type=aor",
            f"contact=sip:{self.server}",
            "",
            f"[{self.name}]",
            "type=registration",
            "transport=transport-udp",
            f"outbound_auth={self.name}",
            f"server_uri=sip:{self.server}",
            f"client_uri=sip:{self.username}@{self.server}",
            f"contact_user={self.caller_id}",
            "line=yes",
            f"endpoint={self.name}",
            "retry_interval=60",
            "forbidden_retry_interval=600",
            "",
        ]
