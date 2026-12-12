import base64
from datetime import date, datetime, timedelta, timezone as dt_timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from directory.asterisk.call_history import call_event, _payload
from directory.asterisk.domain import SipEndpoint
from directory.call_log import ingest_record, import_directory, purge_expired
from directory.call_log_views import CallLogFilters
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

    def test_default_period_uses_family_days_across_dst_and_keeps_old_phone_choices(self):
        # UTC has reached Nov 2, but this family's local date is still Nov 1.
        now = datetime(2026, 11, 2, 2, tzinfo=dt_timezone.utc)
        self.family.timezone = "America/New_York"
        self.family.save()
        for key, instant in (
            ("before", "2026-10-19T03:59:59+00:00"),
            ("first", "2026-10-19T04:00:00+00:00"),
            ("dst", "2026-11-01T06:30:00+00:00"),
            ("next_day", "2026-11-02T05:00:00+00:00"),
            ("expired", "2026-07-01T12:00:00+00:00"),
        ):
            entry = CallLogEntry.objects.create(
                family=self.family, call_key=key,
                started_at=datetime.fromisoformat(instant),
                ended_at=datetime.fromisoformat(instant), counterpart=key,
            )
            CallLogPhone.objects.create(
                entry=entry, device_key=key, name=key, person="Alex",
                direction="incoming",
            )
        self.client.force_login(self.user)
        with patch("directory.call_log_views.timezone.now", return_value=now):
            response = self.client.get(self.url)
            self.assertEqual(
                {call.call_key for call in response.context["page"]}, {"first", "dst"}
            )
            form = response.context["filter_form"]
            self.assertEqual(form["period"].value(), "14d")
            self.assertEqual(form["start"].value(), "2026-10-19")
            self.assertEqual(form["end"].value(), "2026-11-01")
            choices = dict(form.fields["device"].choices)
            self.assertIn("before", choices)
            self.assertNotIn("expired", choices)
            self.assertContains(response, "1:30 AM EST")
            all_calls = self.client.get(self.url, {"period": "all"})
            self.assertEqual(len(all_calls.context["page"]), 4)
            invalid = self.client.get(self.url, {"period": "invalid"})
            self.assertEqual(len(invalid.context["page"]), 0)

    def test_pagination_preserves_preset_without_stale_custom_dates(self):
        self.client.force_login(self.user)
        for i in range(26):
            for event in self.completed():
                event[2] = f"preset.{i}"
                ingest_record(event)
        response = self.client.get(self.url, {
            "period": "30d", "start": "2000-01-01", "end": "2000-01-02",
            "page": "2", "direction": "outgoing",
        })
        self.assertEqual(len(response.context["page"]), 1)
        self.assertEqual(response.context["filter_query"], "period=30d&direction=outgoing")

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


class CallLogPeriodTests(SimpleTestCase):
    def test_presets_calendar_boundaries_and_legacy_custom_links(self):
        cases = [
            ({}, "2026-01-01", "14d", "2025-12-19", "2026-01-01"),
            ({"period": "today"}, "2026-01-01", "today", "2026-01-01", "2026-01-01"),
            ({"period": "yesterday"}, "2026-01-01", "yesterday", "2025-12-31", "2025-12-31"),
            ({"period": "7d"}, "2026-03-09", "7d", "2026-03-03", "2026-03-09"),
            ({"period": "30d"}, "2026-03-09", "30d", "2026-02-08", "2026-03-09"),
            ({"period": "month"}, "2026-03-09", "month", "2026-03-01", "2026-03-09"),
            ({"period": "last_month"}, "2024-03-01", "last_month", "2024-02-01", "2024-02-29"),
            ({"period": "last_month"}, "2026-01-01", "last_month", "2025-12-01", "2025-12-31"),
            ({"period": "all"}, "2026-01-01", "all", None, None),
            ({"start": "2025-12-25"}, "2026-01-01", "custom", "2025-12-25", None),
            ({"period": "7d", "start": "invalid", "end": "invalid"}, "2026-01-01", "7d", "2025-12-26", "2026-01-01"),
        ]
        for params, today, period, start, end in cases:
            with self.subTest(params=params, today=today):
                form = CallLogFilters(params, device_choices=[], today=date.fromisoformat(today))
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.cleaned_data["period"], period)
                for name, expected in (("start", start), ("end", end)):
                    self.assertEqual(form.cleaned_data[name], date.fromisoformat(expected) if expected else None)

    def test_custom_dates_remain_validated(self):
        for params in (
            {"start": "2026-03-09", "end": "2026-03-08"},
            {"start": "2026-02-30"},
            {"end": "9999-12-31"},
        ):
            form = CallLogFilters({"period": "custom", **params}, device_choices=[], today=date(2026, 3, 9))
            self.assertFalse(form.is_valid())
