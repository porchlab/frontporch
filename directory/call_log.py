"""Ingest private CEL records. Each record and its file checkpoint commit together."""

import base64
from datetime import datetime, timedelta, timezone as dt_timezone
import hashlib
import json
import os
import uuid
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import (
    CallLogCursor,
    CallLogEntry,
    CallLogEvent,
    CallLogPhone,
    CallLogWorker,
    Family,
)

EVENTS = {"FRONTPORCH_CALL", "BRIDGE_ENTER", "BRIDGE_EXIT", "HANGUP", "CHAN_END"}
MAX_LINE = 128 * 1024


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def cutoff():
    return timezone.now() - timedelta(days=settings.CALL_LOG_RETENTION_DAYS)


def parse_record(row):
    if len(row) != 4:
        raise ValueError("Expected four CEL fields")
    kind, timestamp, uniqueid, extra = row
    if kind not in EVENTS:
        return None
    if not uniqueid or len(uniqueid) > 150:
        raise ValueError("Invalid channel identity")
    occurred = datetime.fromtimestamp(float(timestamp), tz=dt_timezone.utc)
    if occurred < cutoff():
        return None
    if occurred > timezone.now() + timedelta(minutes=5):
        raise ValueError("Event timestamp is in the future")
    details = json.loads(extra or "{}")
    if not isinstance(details, dict):
        raise ValueError("Invalid event metadata")
    views = None
    if kind == "FRONTPORCH_CALL":
        views = json.loads(base64.b64decode(details.get("extra", ""), validate=True))
        if not isinstance(views, list) or len(views) > 100:
            raise ValueError("Invalid call snapshot")
        for view in views:
            if not isinstance(view, dict) or not isinstance(view.get("family_id"), int):
                raise ValueError("Invalid family snapshot")
            if (
                view.get("kind") not in {"call", "conference", "blocked"}
                or not isinstance(view.get("counterpart"), str)
                or len(view["counterpart"]) > 500
            ):
                raise ValueError("Invalid counterpart snapshot")
            if not isinstance(view.get("phones"), list) or not view["phones"]:
                raise ValueError("Invalid phone snapshot")
            for phone in view["phones"]:
                if not isinstance(phone, dict):
                    raise ValueError("Invalid phone snapshot")
                if not all(
                    isinstance(phone.get(field), str) and len(phone[field]) <= limit
                    for field, limit in [("key", 64), ("name", 200), ("person", 500)]
                ):
                    raise ValueError("Invalid phone label")
                if phone.get("direction") not in {"incoming", "outgoing"}:
                    raise ValueError("Invalid direction")
        details = {}
    else:
        # Never retain hangupsource or other SIP/channel/caller data from extra.
        details = {
            key: str(details[key])[:100]
            for key in ("bridge_id", "hangupcause", "dialstatus")
            if key in details
        }
    return kind, occurred, uniqueid, details, views


@transaction.atomic
def ingest_record(row, source="local"):
    parsed = parse_record(row)
    if parsed is None:
        return
    kind, occurred, uniqueid, details, views = parsed
    call_key = digest(f"{source}:{uniqueid}")
    fingerprint = digest(
        json.dumps([call_key, kind, occurred.isoformat(), details], sort_keys=True)
    )
    CallLogEvent.objects.get_or_create(
        fingerprint=fingerprint,
        defaults={
            "call_key": call_key,
            "kind": kind,
            "occurred_at": occurred,
            "details": details,
        },
    )
    if views is not None:
        for view in views:
            if not Family.objects.filter(pk=view["family_id"]).exists():
                continue
            entry, _ = CallLogEntry.objects.get_or_create(
                family_id=view["family_id"],
                call_key=call_key,
                defaults={
                    "started_at": occurred,
                    "counterpart": view["counterpart"],
                    "kind": view["kind"],
                },
            )
            if occurred < entry.started_at:
                entry.started_at = occurred
                entry.save(update_fields=["started_at"])
            CallLogPhone.objects.bulk_create(
                [
                    CallLogPhone(
                        entry=entry,
                        device_key=phone["key"],
                        name=phone["name"],
                        person=phone["person"],
                        direction=phone["direction"],
                    )
                    for phone in view["phones"]
                ],
                ignore_conflicts=True,
            )
    refresh_call(call_key)


def refresh_call(call_key):
    list(
        CallLogEntry.objects.select_for_update()
        .filter(call_key=call_key)
        .order_by("id")
    )
    events = list(
        CallLogEvent.objects.filter(call_key=call_key).order_by("occurred_at", "id")
    )
    ends = [event.occurred_at for event in events if event.kind == "CHAN_END"]
    if not ends:
        return
    ended = max(ends)
    entered = {}
    duration = 0.0
    connected = False
    incomplete = False
    # Timestamp ties have a stable semantic order, independent of delivery order.
    priority = {
        "FRONTPORCH_CALL": 0,
        "BRIDGE_ENTER": 1,
        "BRIDGE_EXIT": 2,
        "HANGUP": 3,
        "CHAN_END": 4,
    }
    for event in sorted(events, key=lambda e: (e.occurred_at, priority[e.kind])):
        bridge = event.details.get("bridge_id", "")
        if event.kind == "BRIDGE_ENTER":
            connected = True
            entered.setdefault(bridge, event.occurred_at)
        elif event.kind == "BRIDGE_EXIT":
            start = entered.pop(bridge, None)
            if start is None:
                incomplete = True
            else:
                duration += max(0, (event.occurred_at - start).total_seconds())
    incomplete = incomplete or bool(entered)
    hangups = [e for e in events if e.kind == "HANGUP"]
    status = hangups[-1].details.get("dialstatus", "") if hangups else ""
    cause = hangups[-1].details.get("hangupcause", "") if hangups else ""
    if connected and not incomplete:
        outcome = "answered"
    elif connected or incomplete:
        outcome = "incomplete"
    elif status == "BUSY" or cause == "17":
        outcome = "busy"
    elif status in {"NOANSWER", "CANCEL"} or cause in {"18", "19"}:
        outcome = "unanswered"
    elif status in {
        "CONGESTION",
        "CHANUNAVAIL",
        "DONTCALL",
        "TORTURE",
        "INVALIDARGS",
    } or cause in {
        "1",
        "3",
        "20",
        "27",
        "28",
        "34",
        "38",
        "41",
        "42",
        "44",
        "47",
        "58",
        "88",
    }:
        outcome = "failed"
    else:
        outcome = "incomplete"
    CallLogEntry.objects.filter(call_key=call_key).exclude(kind="blocked").update(
        ended_at=ended,
        outcome=outcome,
        duration_seconds=int(duration)
        if outcome == "answered"
        else (None if outcome == "incomplete" else 0),
    )

    CallLogEntry.objects.filter(call_key=call_key, kind="blocked").update(
        ended_at=ended, outcome="blocked", duration_seconds=0
    )


def import_directory(directory, source="local", batch_size=10000):
    """Read active and renamed, uncompressed files. Never consume a partial line."""
    paths = sorted(
        Path(directory).glob("frontporch.tsv*"), key=lambda p: p.stat().st_mtime_ns
    )
    if not paths:
        raise ValueError("Call event file is unavailable")
    count = 0
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.suffix == ".gz":
            continue
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            first = stream.readline(MAX_LINE + 1)
            if not first or not first.endswith(b"\n"):
                continue
            identity = hashlib.sha256(first).hexdigest()
            file_key = digest(f"{source}:{stat.st_dev}:{stat.st_ino}:{identity}")
            cursor, _ = CallLogCursor.objects.get_or_create(file_key=file_key)
            if stat.st_size < cursor.offset:
                raise ValueError(
                    "Call event file was truncated; use rename-based rotation"
                )
            stream.seek(cursor.offset)
            while count < batch_size:
                offset = stream.tell()
                line = stream.readline(MAX_LINE + 1)
                if not line or not line.endswith(b"\n"):
                    if len(line) > MAX_LINE:
                        raise ValueError("Call event exceeds the size limit")
                    break
                row = line.decode("utf-8").rstrip("\r\n").split("\t")
                with transaction.atomic():
                    locked = CallLogCursor.objects.select_for_update().get(pk=cursor.pk)
                    if locked.offset != offset:
                        raise ValueError("Another importer owns this cursor")
                    ingest_record(row, source)
                    locked.offset = stream.tell()
                    locked.save(update_fields=["offset", "updated_at"])
                count += 1
        if count >= batch_size:
            break
    # A full batch may leave a backlog; only advertise freshness after catching up.
    if count < batch_size:
        CallLogWorker.objects.update_or_create(
            name=source, defaults={"last_success": timezone.now()}
        )
    return count


def purge_expired():
    threshold = cutoff()
    CallLogEntry.objects.filter(started_at__lt=threshold).delete()
    CallLogEvent.objects.filter(occurred_at__lt=threshold).delete()


def maintain_spool(directory):
    """CEL custom opens/closes each event; atomic rename preserves in-flight writes.

    The worker runs as the PBX log owner. Keep spool data for seven days (or the
    shorter configured history limit); it is recovery storage, not an archive.
    """
    root = Path(directory)
    active = root / "frontporch.tsv"
    marker = root / ".frontporch-rotation"
    if not root.is_dir():
        raise ValueError("Call event directory is unavailable")
    if not marker.exists():
        marker.touch(mode=0o600)
    elif timezone.now().timestamp() - marker.stat().st_mtime >= 86400:
        if active.exists():
            active.rename(root / f"frontporch.tsv.{uuid.uuid4().hex}")
        marker.touch()
    active.touch(mode=0o600, exist_ok=True)
    spool_cutoff = (
        timezone.now() - timedelta(days=min(7, settings.CALL_LOG_RETENTION_DAYS))
    ).timestamp()
    for path in root.glob("frontporch.tsv.*"):
        if (
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_mtime < spool_cutoff
        ):
            path.unlink()
    CallLogCursor.objects.filter(
        updated_at__lt=timezone.now() - timedelta(days=8)
    ).delete()
