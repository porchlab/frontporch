"""Explicit account fixtures for domain tests that do not exercise login."""

from uuid import uuid4
from django.contrib.auth.models import User


def create_user(**kwargs):
    kwargs.setdefault("username", f"test_{uuid4().hex}")
    return User.objects.create_user(**kwargs)


def routing_without_call_metadata(content):
    """Keep existing routing assertions independent of inserted metadata steps.

    Carry an entry's actual extension/label onto its next routing instruction.
    New call-log tests inspect the unmodified dialplan and capture ordering.
    """
    import re
    result = []
    prefix = None
    for line in content.splitlines():
        if "FRONTPORCH_BLOCKED_" in line or "call-log metadata" in line or "CELGenUserEvent(FRONTPORCH_CALL," in line:
            match = re.match(r"(exten => [^,]+,1,| ?same => n\([^)]*\),)", line)
            if match:
                prefix = match.group(1)
            continue
        if prefix:
            line = re.sub(r"^ same => n,", lambda _: prefix, line)
            prefix = None
        result.append(line)
    return "\n".join(result) + "\n"
