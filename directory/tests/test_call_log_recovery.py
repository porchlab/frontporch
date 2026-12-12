from copy import deepcopy
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from directory.call_log import digest, purge_expired
from directory.call_log_recovery import recover_calls
from directory.models import CallLogEntry, CallLogEvent, CallLogWorker, Family


@override_settings(CALL_LOG_RETENTION_DAYS=90, CALL_LOG_SOURCE="local")
class RecoveryTests(TestCase):
    def setUp(self):
        self.family = Family.objects.create(name="Maple")
        start = timezone.now() - timedelta(days=1)
        self.call = dict(
            record_id="b" * 64, evidence_sha256="c" * 64,
            started_at=start.isoformat(), ended_at=(start + timedelta(seconds=50)).isoformat(),
            outcome="answered", duration_seconds=35,
            views=[dict(family_id=self.family.pk, kind="call", counterpart="Casey",
                        phones=[dict(key="device:101", name="Kitchen", person="Alex", direction="outgoing")])],
        )
        self.data = dict(version=1, attribution_reviewed=True, source_id="a" * 64, calls=[self.call])

    def test_dry_run_is_default_and_apply_replays_without_overwriting_live_calls(self):
        live = CallLogEntry.objects.create(family=self.family, call_key=digest("local:" + "b" * 64),
                                           started_at=timezone.now(), counterpart="Live")
        with TemporaryDirectory() as root:
            file = Path(root) / "private.json"
            file.write_text(json.dumps(self.data))
            out = StringIO()
            call_command("recover_call_log", str(file), stdout=out)
            self.assertIn("Dry run: 1 calls", out.getvalue())
            self.assertEqual(CallLogEntry.objects.count(), 1)
            self.assertFalse(CallLogEvent.objects.exists())
            call_command("recover_call_log", str(file), apply=True, stdout=StringIO())
        self.assertEqual(recover_calls(self.data, apply=True)["replayed"], 1)
        self.assertEqual(CallLogEntry.objects.count(), 2)
        self.assertEqual(CallLogEntry.objects.get(pk=live.pk).counterpart, "Live")
        saved = self.family.call_log.exclude(pk=live.pk).get()
        self.assertEqual((saved.outcome, saved.duration_seconds, saved.phones.get().name), ("answered", 35, "Kitchen"))
        self.assertNotIn("Casey", json.dumps(list(CallLogEvent.objects.values("details"))))

    def test_changed_replay_and_missing_family_roll_back_the_whole_batch(self):
        recover_calls(self.data, apply=True)
        second = deepcopy(self.call)
        second["record_id"] = "d" * 64
        self.call["views"][0]["counterpart"] = "Changed"
        self.data["calls"] = [second, self.call]
        with self.assertRaises(ValueError):
            recover_calls(self.data, apply=True)
        self.assertEqual(CallLogEntry.objects.count(), 1)
        self.data["calls"] = [second, {**deepcopy(second), "record_id": "e" * 64}]
        self.data["calls"][1]["views"][0]["family_id"] = 999999
        with self.assertRaises(ValueError):
            recover_calls(self.data, apply=True)
        self.assertEqual(CallLogEntry.objects.count(), 1)
        self.assertEqual(CallLogEvent.objects.count(), 1)

    def test_deleted_family_is_not_restored_by_replay(self):
        recover_calls(self.data, apply=True)
        self.family.delete()
        self.assertEqual(recover_calls(self.data, apply=True)["replayed"], 1)
        self.assertFalse(CallLogEntry.objects.exists())

    def test_expiry_and_purge_use_the_call_date_not_import_time(self):
        old = timezone.now() - timedelta(days=91)
        self.call.update(started_at=old.isoformat(), ended_at=(old + timedelta(seconds=50)).isoformat())
        self.assertEqual(recover_calls(self.data, apply=True)["expired"], 1)
        self.assertFalse(CallLogEntry.objects.exists())
        self.assertFalse(CallLogEvent.objects.exists())
        self.call.update(started_at=(old + timedelta(days=2)).isoformat(), ended_at=(old + timedelta(days=2, seconds=50)).isoformat())
        recover_calls(self.data, apply=True)
        CallLogEntry.objects.update(started_at=old)
        CallLogEvent.objects.update(occurred_at=old)
        purge_expired()
        self.assertFalse(CallLogEntry.objects.exists())
        self.assertFalse(CallLogEvent.objects.exists())

    def test_incomplete_evidence_does_not_guess_outcome_or_duration(self):
        self.call.update(ended_at=None, outcome="incomplete", duration_seconds=None)
        recover_calls(self.data, apply=True)
        entry = CallLogEntry.objects.get()
        self.assertIsNone(entry.ended_at)
        self.assertIsNone(entry.duration_seconds)
        self.assertEqual(entry.outcome, "incomplete")

    def test_invalid_evidence_and_attribution_are_rejected(self):
        cases = [
            {"attribution_reviewed": False}, {"source_id": "local"},
            {"calls": [self.call, self.call]},
        ]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                recover_calls({**self.data, **changes}, apply=True)
        for changes in (
            {"started_at": "2026-01-01T10:00:00"},
            {"ended_at": None}, {"duration_seconds": -1}, {"duration_seconds": 51},
            {"outcome": "incomplete", "duration_seconds": 1},
            {"evidence_sha256": ""}, {"outcome": "blocked", "duration_seconds": 0},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                recover_calls({**self.data, "calls": [{**self.call, **changes}]}, apply=True)
        self.assertFalse(CallLogEntry.objects.exists())

    def test_blocked_details_are_hidden_and_errors_do_not_echo_private_input(self):
        self.call.update(outcome="blocked", duration_seconds=0)
        self.call["views"][0].update(kind="blocked", counterpart="Secret caller")
        with TemporaryDirectory() as root:
            file = Path(root) / "private.json"
            for raw in (json.dumps(self.data), '{"Secret caller":'):
                file.write_text(raw)
                with self.assertRaises(CommandError) as caught:
                    call_command("recover_call_log", str(file), apply=True, stdout=StringIO())
                self.assertNotIn("Secret", str(caught.exception))
        self.call["views"][0]["counterpart"] = "Caller details hidden"
        recover_calls(self.data, apply=True)
        self.assertEqual(CallLogEntry.objects.get().counterpart, "Caller details hidden")

    def test_worker_health_requires_recent_success_for_the_configured_source(self):
        with self.assertRaises(CommandError):
            call_command("check_call_log_worker")
        worker = CallLogWorker.objects.create(name="recovery", last_success=timezone.now())
        with self.assertRaises(CommandError):
            call_command("check_call_log_worker")
        worker.name = "local"
        for age in (None, timedelta(minutes=2), timedelta(minutes=-2)):
            worker.last_success = timezone.now() - age if age else None
            worker.save()
            with self.assertRaises(CommandError):
                call_command("check_call_log_worker")
        worker.last_success = timezone.now()
        worker.save()
        call_command("check_call_log_worker")
