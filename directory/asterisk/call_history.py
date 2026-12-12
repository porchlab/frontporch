"""Capture approved route metadata without putting user text in dialplan syntax."""

import base64
import json


def _label(value):
    # Keep names readable and bound JSON expansion for valid maximum-length text.
    return "".join(
        " " if ord(char) < 32 or 127 <= ord(char) < 160 else char for char in value
    )


def phone_snapshot(endpoint, direction):
    if hasattr(endpoint, "device_id"):
        key = f"device:{endpoint.device_id}"
        name = endpoint.device_name or "Phone"
    elif hasattr(endpoint, "child_landline_id"):
        key = f"landline:{endpoint.child_landline_id}"
        name = "Landline"
    else:
        key = f"parent:{endpoint.parent_id}"
        name = "Mobile phone"
    return {
        "key": key,
        "name": _label(name),
        "person": _label(endpoint.owner_display_name),
        "direction": direction,
    }


def _views(
    source=None,
    targets=(),
    *,
    external_number="",
    contact_names=None,
    conference="",
    blocked=False,
    unknown_caller=False,
):
    contact_names = contact_names or {}
    endpoints = ([source] if source else []) + list(targets)
    views = []
    for family_id in sorted({endpoint.family_id for endpoint in endpoints}):
        phones = []
        if source and source.family_id == family_id:
            phones.append(phone_snapshot(source, "outgoing"))
        phones.extend(
            phone_snapshot(target, "incoming")
            for target in targets
            if target.family_id == family_id
        )
        if blocked:
            counterpart = "Caller details hidden"
        elif unknown_caller:
            counterpart = "Unknown caller"
        elif conference:
            counterpart = conference
        elif external_number:
            counterpart = contact_names.get(
                (family_id, external_number), "Approved caller"
            )
        elif source and source.family_id == family_id:
            counterpart = ", ".join(
                dict.fromkeys(t.owner_display_name for t in targets)
            )
        else:
            counterpart = source.owner_display_name if source else "Approved caller"
        views.append(
            {
                "family_id": family_id,
                "phones": phones,
                "counterpart": _label(counterpart),
                "kind": "blocked"
                if blocked
                else "conference"
                if conference
                else "call",
            }
        )
    return views


def _encode(views):
    return base64.b64encode(
        json.dumps(views, ensure_ascii=False, separators=(",", ":")).encode()
    ).decode()


def _payload(source=None, targets=(), **kwargs):
    return _encode(_views(source, targets, **kwargs))


def _phone_payloads(views):
    # Both config lines and expanded application arguments are limited to 8KB
    # by Asterisk. Emit each family's phones separately rather than reassemble
    # a large argument. The importer merges them into one family conversation.
    for view in views:
        for phone in view["phones"]:
            payload = _encode([{**view, "phones": [phone]}])
            if len(payload) > 7000:
                raise ValueError("Call metadata exceeds the PBX event size limit")
            yield payload


def call_event(source=None, targets=(), **kwargs):
    return [
        f"CELGenUserEvent(FRONTPORCH_CALL,{payload})"
        for payload in _phone_payloads(_views(source, targets, **kwargs))
    ]


def blocked_setup(source=None, targets=()):
    payloads = list(_phone_payloads(_views(source, targets, blocked=True)))
    return [
        f"Set(FRONTPORCH_BLOCKED_COUNT={len(payloads)})",
        *[
            f"Set(FRONTPORCH_BLOCKED_{i}={payload})"
            for i, payload in enumerate(payloads, 1)
        ],
    ]


def blocked_family_event(family_id):
    views = [
        {
            "family_id": family_id,
            "counterpart": "Caller details hidden",
            "kind": "blocked",
            "phones": [
                {
                    "key": f"family:{family_id}",
                    "name": "Family line",
                    "person": "Family",
                    "direction": "incoming",
                }
            ],
        }
    ]
    return [
        f"CELGenUserEvent(FRONTPORCH_CALL,{payload})"
        for payload in _phone_payloads(views)
    ]
