import base64
from datetime import datetime, timedelta, timezone as dt_timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from directory.asterisk.call_history import call_event, _payload
from directory.asterisk.domain import SipEndpoint
from directory.call_log import ingest_record, import_directory, purge_expired
from directory.models import (
    CallLogCursor,
    CallLogEntry,
    CallLogEvent,
    CallLogPhone,
    Family,
    Parent,
)


@override_settings(CALL_LOG_RETENTION_DAYS=90, ASTERISK_AUTO_APPLY_CONFIG=False)
class CallLogTests(TestCase):
    def setUp(self):
        self.family = Family.objects.create(name="Maple")
        self.other = Family.objects.create(name="River")
        self.user = User.objects.create_user("guardian")
        self.parent = Parent.objects.create(
            family=self.family, user=self.user, display_name="Taylor"
        )
        self.now = timezone.now() - timedelta(minutes=5)
        self.source = SipEndpoint(
            101,
            "child",
            1,
            "Alex",
            self.family.pk,
            "5100",
            "private-sip-one",
            "private-secret",
            device_name="Bedroom",
        )
        self.target = SipEndpoint(
            102,
            "child",
            2,
            "Casey",
            self.other.pk,
            "5200",
            "private-sip-two",
            "private-secret",
            device_name="Kitchen",
        )
        self.url = reverse("directory:call_log")

    def event(self, kind, seconds=0, details=None, key="fixture.1"):
        return [
            kind,
            str((self.now + timedelta(seconds=seconds)).timestamp()),
            key,
            json.dumps(details or {}),
        ]

    def start(self, source=None, targets=None, **kwargs):
        payload = _payload(source or self.source, targets or (self.target,), **kwargs)
        return self.event("FRONTPORCH_CALL", details={"extra": payload})

    def completed(self):
        return [
            self.start(),
            self.event("BRIDGE_ENTER", 10, {"bridge_id": "a"}),
            self.event("BRIDGE_EXIT", 75, {"bridge_id": "a"}),
            self.event("HANGUP", 75, {"dialstatus": "ANSWER", "hangupcause": 16}),
            self.event("CHAN_END", 76),
        ]

    def test_out_of_order_replay_is_one_call_per_family_and_duration_excludes_ringing(
        self,
    ):
        events = self.completed()
        for event in reversed(events):
            ingest_record(event)
        for event in events:
            ingest_record(event)
        self.assertEqual(CallLogEntry.objects.count(), 2)
        self.assertEqual(CallLogEvent.objects.count(), 5)
        entry = self.family.call_log.get()
        self.assertEqual(
            (entry.outcome, entry.duration_seconds, entry.duration_display),
            ("answered", 65, "1:05"),
        )
        self.assertEqual(entry.phones.get().direction, "outgoing")
        self.assertEqual(self.other.call_log.get().phones.get().direction, "incoming")
        self.assertNotIn(
            "private", json.dumps(list(CallLogEvent.objects.values()), default=str)
        )

    def test_same_family_call_is_one_entry_with_both_devices_and_directions(self):
        from dataclasses import replace

        target = replace(self.target, family_id=self.family.pk)
        for event in [self.start(targets=(target,)), *self.completed()[1:]]:
            ingest_record(event)
        self.client.force_login(self.user)
        self.assertEqual(self.family.call_log.count(), 1)
        for device, direction in (
            ("device:101", "outgoing"),
            ("device:102", "incoming"),
        ):
            response = self.client.get(
                self.url, {"device": device, "direction": direction}
            )
            self.assertEqual(len(response.context["page"]), 1)
        response = self.client.get(
            self.url, {"device": "device:101", "direction": "incoming"}
        )
        self.assertEqual(len(response.context["page"]), 0)

    def test_no_answer_busy_failure_and_incomplete_are_not_success(self):
        for index, (status, expected) in enumerate(
            (
                ("NOANSWER", "unanswered"),
                ("BUSY", "busy"),
                ("CHANUNAVAIL", "failed"),
                ("", "incomplete"),
            )
        ):
            for event in [
                self.start(),
                self.event("HANGUP", 30, {"dialstatus": status}),
                self.event("CHAN_END", 31),
            ]:
                event[2] = f"attempt.{index}"
                ingest_record(event)
            entry = self.family.call_log.order_by("-id").first()
            self.assertEqual(entry.outcome, expected)
            self.assertEqual(
                entry.duration_seconds, None if expected == "incomplete" else 0
            )

    def test_missing_bridge_exit_remains_incomplete_until_late_event(self):
        events = self.completed()
        for event in (events[0], events[1], events[3], events[4]):
            ingest_record(event)
        self.assertEqual(self.family.call_log.get().outcome, "incomplete")
        ingest_record(events[2])
        self.assertEqual(self.family.call_log.get().duration_seconds, 65)

    def test_blocked_attempt_hides_counterpart_and_never_stores_supplied_caller_details(
        self,
    ):
        start = self.start(blocked=True)
        payload = json.loads(base64.b64decode(json.loads(start[3])["extra"]))
        self.assertTrue(
            all(view["counterpart"] == "Caller details hidden" for view in payload)
        )
        for event in [
            start,
            self.event(
                "HANGUP", 1, {"hangupcause": 21, "hangupsource": "sensitive-sip-caller"}
            ),
            self.event("CHAN_END", 1),
        ]:
            ingest_record(event)
        entry = self.family.call_log.get()
        self.assertEqual((entry.outcome, entry.duration_seconds), ("blocked", 0))
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertContains(response, "Caller details hidden")
        self.assertNotContains(response, "Casey")

    def test_access_revocation_and_foreign_filters(self):
        for event in self.completed():
            ingest_record(event)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertContains(response, "Bedroom")
        self.assertNotContains(response, "Kitchen")
        self.assertIn("no-store", response.headers["Cache-Control"])
        response = self.client.get(self.url, {"device": "device:102"})
        self.assertEqual(len(response.context["page"]), 0)
        self.assertNotContains(response, "Kitchen")
        self.parent.is_guardian = False
        self.parent.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.parent.is_guardian = True
        self.parent.save()
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_snapshots_do_not_follow_current_device_ownership_or_contact_names(self):
        for event in self.completed():
            ingest_record(event)
        from dataclasses import replace

        renamed = replace(
            self.source,
            family_id=self.other.pk,
            device_name="New owner's phone",
            owner_display_name="New owner",
        )
        # Replayed start cannot overwrite the original family or labels.
        ingest_record(self.start())
        entry = self.family.call_log.get()
        self.assertEqual(entry.phones.get().name, "Bedroom")
        self.assertNotEqual(renamed.family_id, entry.family_id)
        self.family.delete()
        self.assertEqual(CallLogEntry.objects.count(), 1)
        self.assertFalse(CallLogPhone.objects.filter(name="Bedroom").exists())
        ingest_record(self.start())
        self.assertEqual(CallLogEntry.objects.count(), 1)

    def test_retention_and_old_event_replay(self):
        for event in self.completed():
            ingest_record(event)
        future = self.now + timedelta(days=91)
        with patch("directory.call_log.timezone.now", return_value=future):
            purge_expired()
            for event in self.completed():
                ingest_record(event)
        self.assertFalse(CallLogEntry.objects.exists())
        self.assertFalse(CallLogEvent.objects.exists())

    def test_date_filter_uses_family_timezone_and_handles_dst(self):
        self.now = datetime(2026, 11, 1, 5, 30, tzinfo=dt_timezone.utc)
        with patch(
            "directory.call_log.timezone.now", return_value=self.now + timedelta(days=1)
        ):
            for event in self.completed():
                ingest_record(event)
            self.client.force_login(self.user)
            response = self.client.get(
                self.url, {"start": "2026-11-01", "end": "2026-11-01"}
            )
        self.assertContains(response, "1:30 AM EDT")
        self.assertEqual(len(response.context["page"]), 1)
        self.client.force_login(self.user)
        response = self.client.get(
            self.url, {"start": "2026-11-02", "end": "2026-11-01"}
        )
        self.assertContains(response, "Choose an end date")
        self.assertEqual(len(response.context["page"]), 0)

    def test_cursor_recovery_partial_lines_and_rotation(self):
        content = "".join(
            "\t".join(event) + "\n" for event in self.completed()
        ).encode()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "frontporch.tsv"
            path.write_bytes(content[:-2])
            self.assertEqual(import_directory(directory), 4)
            self.assertIsNone(self.family.call_log.get().ended_at)
            with path.open("ab") as stream:
                stream.write(content[-2:])
            self.assertEqual(import_directory(directory), 1)
            self.assertEqual(import_directory(directory), 0)
            path.rename(Path(directory) / "frontporch.tsv.1")
            path.write_bytes(content)
            self.assertEqual(import_directory(directory), 5)
            self.assertEqual(CallLogEntry.objects.count(), 2)
            self.assertEqual(CallLogCursor.objects.count(), 2)
            path.write_bytes(content.splitlines(keepends=True)[0])
            with self.assertRaises(ValueError):
                import_directory(directory)

    def test_invalid_record_rolls_back_checkpoint_and_reports_no_private_data(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "frontporch.tsv"
            path.write_text("FRONTPORCH_CALL,invalid,private,private\n")
            with self.assertRaises(ValueError):
                import_directory(directory)
            self.assertEqual(CallLogCursor.objects.get().offset, 0)
            self.assertFalse(CallLogEvent.objects.exists())

    def test_pagination_filters_and_empty_state(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(self.url), "No calls to show")
        for i in range(26):
            for event in self.completed():
                event[2] = f"page.{i}"
                ingest_record(event)
        response = self.client.get(self.url, {"outcome": "answered", "page": "2"})
        self.assertEqual(len(response.context["page"]), 1)
        self.assertContains(response, "outcome=answered")
        self.assertContains(response, "Page 2 of 2")
        self.assertEqual(
            len(self.client.get(self.url, {"outcome": "busy"}).context["page"]), 0
        )

    def test_rotation_and_raw_retention_are_automatic(self):
        import os
        from directory.call_log import maintain_spool

        with TemporaryDirectory() as directory:
            root = Path(directory)
            maintain_spool(root)
            (root / "frontporch.tsv").write_text("fixture\n")
            old = (timezone.now() - timedelta(days=2)).timestamp()
            os.utime(root / ".frontporch-rotation", (old, old))
            maintain_spool(root)
            self.assertEqual((root / "frontporch.tsv").read_text(), "")
            rotated = list(root.glob("frontporch.tsv.*"))
            self.assertEqual(len(rotated), 1)
            self.assertEqual(rotated[0].read_text(), "fixture\n")
            expired = (timezone.now() - timedelta(days=8)).timestamp()
            os.utime(rotated[0], (expired, expired))
            maintain_spool(root)
            self.assertFalse(rotated[0].exists())

    def test_maximum_model_names_are_accepted(self):
        from dataclasses import replace
        from directory.asterisk.call_history import _payload

        source = replace(
            self.source, owner_display_name="界" * 403, device_name="音" * 200
        )
        row = self.event(
            "FRONTPORCH_CALL", details={"extra": _payload(source, (self.target,))}
        )
        ingest_record(row)
        self.assertEqual(self.family.call_log.get().phones.get().person, "界" * 403)

    def test_split_phone_events_merge_even_when_reversed_and_replayed(self):
        from dataclasses import replace

        target = replace(self.target, family_id=self.family.pk)
        rows = [
            self.event(
                "FRONTPORCH_CALL",
                i,
                {
                    "extra": application.removeprefix(
                        "CELGenUserEvent(FRONTPORCH_CALL,"
                    ).removesuffix(")")
                },
            )
            for i, application in enumerate(call_event(self.source, (target,)))
        ]
        for row in [*reversed(rows), *rows, *self.completed()[1:]]:
            ingest_record(row)
        entry = self.family.call_log.get()
        self.assertEqual(entry.phones.count(), 2)
        self.assertEqual(entry.started_at, self.now)
        self.assertEqual(entry.outcome, "answered")

    def test_maximum_date_returns_filter_error_instead_of_server_error(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url, {"end": "9999-12-31"})
        self.assertContains(response, "Choose an end date before")

    def test_real_model_maximum_names_and_reassignment_keep_original_family(self):
        from directory.asterisk.builder import build_asterisk_configuration
        from directory.models import Child, Device

        self.family.name = "界" * 200
        self.family.full_clean()
        self.family.save()
        child = Child.objects.create(family=self.family, name="電" * 200)
        child.full_clean()
        device = Device.objects.create(
            assigned_child=child,
            friendly_name="音" * 200,
            sip_extension="5301",
            sip_username="long-name-fixture",
            sip_secret="fictional-secret",
        )
        device.full_clean()
        endpoint = next(
            e
            for e in build_asterisk_configuration().endpoints
            if e.device_id == device.pk
        )
        self.assertEqual(len(endpoint.owner_display_name), 403)
        rows = [
            self.event(
                "FRONTPORCH_CALL",
                i,
                {
                    "extra": app.removeprefix(
                        "CELGenUserEvent(FRONTPORCH_CALL,"
                    ).removesuffix(")")
                },
            )
            for i, app in enumerate(call_event(endpoint, (self.target,)))
        ]
        for row in rows:
            ingest_record(row)
        device.assigned_child = None
        device.assigned_family = self.other
        device.friendly_name = "New household phone"
        device.full_clean()
        device.save()
        for row in rows:
            ingest_record(row)
        self.assertEqual(self.family.call_log.get().phones.get().name, "音" * 200)
        self.assertFalse(
            self.other.call_log.get()
            .phones.filter(device_key=f"device:{device.pk}")
            .exists()
        )
