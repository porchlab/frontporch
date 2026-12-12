"""Exercise the real CEL backend with an isolated PBX and fictional Local calls.

FRONTPORCH_PBX_TEST=1 DATABASE_URL=... uv run --frozen python manage.py test directory.tests.test_call_log_pbx
"""

import os
from dataclasses import replace
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from unittest import skipUnless
import uuid

from django.test import TestCase, override_settings
from directory.asterisk.domain import (
    AsteriskConfiguration,
    BlackoutWindow,
    ConferenceMember,
    ConferenceRoute,
    DialplanRule,
    SipEndpoint,
)
from directory.asterisk.renderer import AsteriskConfigRenderer
from directory.call_log import import_directory
from directory.models import Family


@skipUnless(
    os.environ.get("FRONTPORCH_PBX_TEST") == "1",
    "Opt-in disposable Asterisk integration",
)
@override_settings(ASTERISK_AUTO_APPLY_CONFIG=False)
class CallLogPBXTests(TestCase):
    def test_answered_busy_unavailable_and_blocked_calls_from_real_cel(self):
        family = Family.objects.create(name="Fictional family")
        first = SipEndpoint(
            1,
            "child",
            1,
            "界" * 403,
            family.pk,
            "5100",
            "fixture-one",
            "fixture-secret",
            child_id=1,
            device_name="音" * 200,
        )
        second = SipEndpoint(
            2,
            "child",
            2,
            "電" * 403,
            family.pk,
            "5200",
            "fixture-two",
            "fixture-secret",
            child_id=2,
            device_name="声" * 200,
        )
        renderer = AsteriskConfigRenderer()
        conference = ConferenceRoute(
            1,
            "Fictional friends",
            "5400",
            3,
            (
                ConferenceMember(1, "Alex", ("5100",), (first,)),
                ConferenceMember(2, "Casey", ("5200",), (second,)),
            ),
        )
        content = renderer.render_extensions(
            AsteriskConfiguration(
                endpoints=(first, second),
                dialplan_rules=(DialplanRule(first, second),),
                conference_routes=(conference,),
            )
        )
        # Local loopback peers exercise Asterisk's actual bridge and hangup events;
        # they never contact real phones or a trunk.
        content = content.replace("PJSIP/fixture-two", "Local/answer@fixture-peer/n")
        content = content.replace(
            "Dial(Local/answer@fixture-peer/n,30)",
            "Dial(Local/answer@fixture-peer/n,3)",
        )
        busy = (
            content.split("[frontporch-fixture-two]")[0]
            .replace("[frontporch-fixture-one]", "[fixture-busy]")
            .replace("Local/answer@fixture-peer", "Local/busy@fixture-peer")
        )
        missing = (
            content.split("[frontporch-fixture-two]")[0]
            .replace("[frontporch-fixture-one]", "[fixture-missing]")
            .replace("Local/answer@fixture-peer/n", "PJSIP/does-not-exist")
        )
        noanswer = (
            content.split("[frontporch-fixture-two]")[0]
            .replace("[frontporch-fixture-one]", "[fixture-noanswer]")
            .replace("Local/answer@fixture-peer", "Local/noanswer@fixture-peer")
        )
        quiet_first = replace(
            first, blackout_windows=(BlackoutWindow("00:00-23:59", "*", "UTC"),)
        )
        quiet = (
            renderer.render_extensions(
                AsteriskConfiguration(
                    (quiet_first, second), (DialplanRule(quiet_first, second),)
                )
            )
            .split("[frontporch-fixture-two]")[0]
            .replace("[frontporch-fixture-one]", "[fixture-quiet]")
        )
        content += (
            "\n"
            + quiet
            + "\n"
            + busy
            + "\n"
            + missing
            + "\n"
            + noanswer
            + """\n[fixture-peer]
exten => answer,1,Answer()
 same => n,Wait(2)
 same => n,Hangup()
exten => busy,1,Busy()
 same => n,Hangup()
exten => noanswer,1,Ringing()
 same => n,Wait(10)
 same => n,Hangup()
"""
        )
        name = "frontporch-call-log-" + uuid.uuid4().hex[:10]

        def docker(*args):
            return subprocess.check_output(
                ["docker", *args], stderr=subprocess.STDOUT, text=True, timeout=30
            )

        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as directory:
            image = os.environ.get(
                "FRONTPORCH_ASTERISK_TEST_IMAGE",
                "frontporch-asterisk:registration-test",
            )
            docker(
                "create",
                "--name",
                name,
                "--network",
                "none",
                "--entrypoint",
                "/usr/sbin/asterisk",
                image,
                "-f",
                "-vvv",
                "-g",
            )
            self.addCleanup(docker, "rm", "--force", name)
            files = {
                "extensions.conf": content,
                "modules.conf": "[modules]\nautoload=yes\n",
                "cel.conf": (root / "asterisk/etc/cel.conf").read_text(),
                "cel_custom.conf": (root / "asterisk/etc/cel_custom.conf").read_text(),
                "confbridge.conf": (root / "asterisk/etc/confbridge.conf").read_text(),
            }
            for filename, text in files.items():
                path = Path(directory) / filename
                path.write_text(text)
                docker("cp", str(path), f"{name}:/etc/asterisk/{filename}")
            docker("start", name)

            def cli(command):
                return docker("exec", name, "asterisk", "-rx", command)

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    if "CEL Logging: Enabled" in cli("cel show status"):
                        break
                except subprocess.CalledProcessError:
                    pass
                time.sleep(0.2)
            else:
                self.fail("Disposable PBX CEL did not start")
            cli("core waitfullybooted")
            docker("exec", name, "mkdir", "-p", "/var/log/asterisk/cel-custom")
            for context, extension in (
                ("frontporch-fixture-one", "5200"),
                ("fixture-busy", "5200"),
                ("fixture-missing", "5200"),
                ("fixture-noanswer", "5200"),
                ("frontporch-fixture-one", "9999"),
                ("fixture-quiet", "5200"),
                ("frontporch-fixture-one", "5400"),
            ):
                cli(
                    f"channel originate Local/{extension}@{context}/n application Wait 3"
                )
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if "0 active channels" in cli("core show channels").splitlines():
                    break
                time.sleep(0.2)
            target = Path(directory) / "events"
            target.mkdir()
            try:
                docker(
                    "cp",
                    f"{name}:/var/log/asterisk/cel-custom/frontporch.tsv",
                    str(target / "frontporch.tsv"),
                )
            except subprocess.CalledProcessError:
                self.fail(cli("cel show status") + cli("module show like cel"))
            import_directory(target)
            outcomes = list(
                family.call_log.order_by("started_at").values_list("outcome", flat=True)
            )
            self.assertCountEqual(
                outcomes,
                [
                    "answered",
                    "busy",
                    "failed",
                    "unanswered",
                    "blocked",
                    "blocked",
                    "answered",
                    "answered",
                ],
            )
            answered = family.call_log.get(outcome="answered", kind="call")
            self.assertGreaterEqual(answered.duration_seconds, 1)
            self.assertLessEqual(answered.duration_seconds, 3)
            self.assertEqual(answered.phones.count(), 2)
            self.assertEqual(
                family.call_log.filter(
                    kind="conference", counterpart="Fictional friends"
                ).count(),
                2,
            )
            self.assertTrue(
                all(
                    call.counterpart == "Caller details hidden"
                    for call in family.call_log.filter(outcome="blocked")
                )
            )
