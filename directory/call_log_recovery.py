"""Import operator-reviewed historical snapshots; never infer ownership from SIP IDs."""

import json
import re

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .call_log import cutoff, digest
from .models import CallLogEntry, CallLogEvent, CallLogPhone, Family

MAX_MANIFEST_BYTES = 8 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}")


def timestamp(value):
    result = parse_datetime(value) if isinstance(value, str) else None
    if result is None or timezone.is_naive(result):
        raise ValueError("Expected a timestamp with a time zone")
    return result


def label(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Invalid snapshot label")
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value):
        raise ValueError("Invalid snapshot label")


def validate_manifest(data):
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported recovery format")
    if data.get("attribution_reviewed") is not True:
        raise ValueError("Historical ownership must be reviewed")
    if not isinstance(data.get("source_id"), str) or not HEX.fullmatch(data["source_id"]):
        raise ValueError("Expected a stable source fingerprint")
    calls = data.get("calls")
    if not isinstance(calls, list) or not 1 <= len(calls) <= 10000:
        raise ValueError("Invalid recovery batch")
    identities = set()
    result = []
    for call in calls:
        if not isinstance(call, dict):
            raise ValueError("Invalid call snapshot")
        for field in ("record_id", "evidence_sha256"):
            if not isinstance(call.get(field), str) or not HEX.fullmatch(call[field]):
                raise ValueError("Missing call identity or evidence fingerprint")
        if call["record_id"] in identities:
            raise ValueError("Duplicate call identity")
        identities.add(call["record_id"])
        start = timestamp(call.get("started_at"))
        end = timestamp(call["ended_at"]) if call.get("ended_at") else None
        if start > timezone.now() or (end and (end < start or end > timezone.now())):
            raise ValueError("Invalid call interval")
        outcome, duration = call.get("outcome"), call.get("duration_seconds")
        if outcome not in CallLogEntry.Outcome.values:
            raise ValueError("Invalid outcome")
        if outcome == "incomplete":
            if duration is not None:
                raise ValueError("Incomplete evidence cannot assert a duration")
        elif end is None:
            raise ValueError("Completed outcomes require end evidence")
        elif outcome == "answered":
            if type(duration) is not int or not 0 <= duration <= (end - start).total_seconds():
                raise ValueError("Invalid connected duration")
        elif duration != 0 or type(duration) is not int:
            raise ValueError("Non-connected outcomes require zero duration")
        views = call.get("views")
        if not isinstance(views, list) or not 1 <= len(views) <= 100:
            raise ValueError("Invalid family snapshots")
        families = set()
        for view in views:
            if not isinstance(view, dict) or type(view.get("family_id")) is not int:
                raise ValueError("Invalid family snapshot")
            if view["family_id"] in families:
                raise ValueError("Duplicate family snapshot")
            families.add(view["family_id"])
            if view.get("kind") not in {"call", "conference", "blocked"}:
                raise ValueError("Invalid call kind")
            label(view.get("counterpart"), 500)
            if (view["kind"] == "blocked") != (outcome == "blocked"):
                raise ValueError("Blocked outcome and kind must agree")
            if outcome == "blocked" and view["counterpart"] != "Caller details hidden":
                raise ValueError("Blocked caller details must be hidden")
            phones = view.get("phones")
            if not isinstance(phones, list) or not 1 <= len(phones) <= 100:
                raise ValueError("Invalid phone snapshots")
            keys = set()
            for phone in phones:
                if not isinstance(phone, dict):
                    raise ValueError("Invalid phone snapshot")
                for field, limit in (("key", 64), ("name", 200), ("person", 500)):
                    label(phone.get(field), limit)
                if phone.get("direction") not in {"incoming", "outgoing"}:
                    raise ValueError("Invalid direction")
                key = (phone["key"], phone["direction"])
                if key in keys:
                    raise ValueError("Duplicate phone snapshot")
                keys.add(key)
        result.append((call, start, end, families))
    return result


@transaction.atomic
def recover_calls(data, *, apply=False):
    calls = validate_manifest(data)
    counts = dict(imported=0, replayed=0, expired=0)
    for call, start, end, families in calls:
        if start < cutoff():
            counts["expired"] += 1
            continue
        # This namespace cannot overwrite live CEL records. Keep source/record IDs
        # stable across exports; a file checksum is evidence, not call identity.
        key = digest(f"recovery:{data['source_id']}:{call['record_id']}")
        fingerprint = digest(f"recovery:{key}")
        content = digest(json.dumps(call, sort_keys=True, separators=(",", ":")))
        marker, created = CallLogEvent.objects.get_or_create(
            fingerprint=fingerprint,
            defaults=dict(call_key=key, kind="RECOVERY", occurred_at=start,
                          details={"sha256": content}),
        )
        if not created:
            if marker.details != {"sha256": content}:
                raise ValueError("Recovery replay conflicts with the saved snapshot")
            # A deleted family must never be resurrected by replay.
            counts["replayed"] += 1
            continue
        existing = set(Family.objects.select_for_update().filter(pk__in=families).order_by("pk").values_list("pk", flat=True))
        if existing != families:
            raise ValueError("A reviewed family no longer exists")
        for view in call["views"]:
            entry = CallLogEntry.objects.create(
                family_id=view["family_id"], call_key=key, started_at=start,
                ended_at=end, counterpart=view["counterpart"], kind=view["kind"],
                outcome=call["outcome"], duration_seconds=call["duration_seconds"],
            )
            CallLogPhone.objects.bulk_create([
                CallLogPhone(entry=entry, device_key=p["key"], name=p["name"],
                             person=p["person"], direction=p["direction"])
                for p in view["phones"]
            ])
        counts["imported"] += 1
    if not apply:
        transaction.set_rollback(True)
    return counts
