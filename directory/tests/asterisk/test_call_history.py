import base64
from dataclasses import replace
import json
import re

from django.test import SimpleTestCase
from directory.asterisk.domain import (
    AsteriskConfiguration,
    BlackoutWindow,
    DialplanRule,
    ExternalDialplanRule,
    PublicInboundNumber,
    SipEndpoint,
)
from directory.asterisk.renderer import AsteriskConfigRenderer


class CallHistoryRenderingTests(SimpleTestCase):
    def setUp(self):
        self.alex = SipEndpoint(
            1,
            "child",
            1,
            "Alex",
            1,
            "5100",
            "fixture-alex",
            "secret",
            child_id=1,
            device_name="Bedroom",
        )
        self.casey = replace(
            self.alex,
            device_id=2,
            owner_id=2,
            child_id=2,
            family_id=2,
            owner_display_name="Casey",
            username="fixture-casey",
            extension="5200",
        )

    def snapshots(self, content):
        return [
            json.loads(base64.b64decode(payload))
            for payload in re.findall(
                r"CELGenUserEvent\(FRONTPORCH_CALL,([A-Za-z0-9+/=]+)\)", content
            )
        ]

    def test_capture_follows_policy_checks_and_precedes_dial(self):
        alex = replace(
            self.alex,
            blackout_windows=(
                BlackoutWindow("16:00-17:00", "mon-fri", "America/New_York"),
            ),
        )
        config = AsteriskConfiguration(
            (alex, self.casey), (DialplanRule(alex, self.casey),)
        )
        content = AsteriskConfigRenderer().render_extensions(config)
        route = content.split("exten => 5200,1,")[1].split("exten => _X!")[0]
        self.assertLess(route.index("GotoIfTime("), route.index("CELGenUserEvent("))
        self.assertLess(route.index("CELGenUserEvent("), route.index("Dial("))
        views = [view for snapshot in self.snapshots(route) for view in snapshot]
        self.assertEqual([view["family_id"] for view in views], [1, 2])
        self.assertEqual(views[0]["phones"][0]["key"], "device:1")
        self.assertEqual(views[0]["counterpart"], "Casey")
        diagnostic = content.split("exten => 100,1,")[1].split("exten => 5200")[0]
        self.assertNotIn("CELGenUserEvent", diagnostic)

    def test_names_are_encoded_and_private_contact_labels_are_family_scoped(self):
        label = "Grandma, ${SHELL(bad)}\n[evil]"
        config = AsteriskConfiguration(
            (self.alex,),
            (),
            external_dialplan_rules=(
                ExternalDialplanRule(self.alex, 4, "6100", "+12025550142"),
            ),
            call_contact_names={
                (1, "+12025550142"): label,
                (2, "+12025550142"): "Other family's secret label",
            },
        )
        content = AsteriskConfigRenderer().render_extensions(config)
        self.assertNotIn(label, content)
        snapshots = self.snapshots(content)
        approved = next(
            view for views in snapshots for view in views if view["kind"] == "call"
        )
        self.assertEqual(approved["counterpart"], label.replace("\n", " "))
        self.assertNotIn("secret", json.dumps(snapshots))

    def test_unknown_inbound_caller_gets_hidden_family_line_without_identity(self):
        config = AsteriskConfiguration(
            (self.alex,),
            (),
            public_inbound_numbers=(
                PublicInboundNumber(1, "+12025550199", "Family", family_id=1),
            ),
        )
        content = AsteriskConfigRenderer().render_extensions(config)
        views = [view for snapshot in self.snapshots(content) for view in snapshot]
        incoming = next(
            view for view in views if view["phones"][0]["direction"] == "incoming"
        )
        self.assertEqual(incoming["kind"], "blocked")
        self.assertEqual(incoming["counterpart"], "Caller details hidden")
        self.assertEqual(incoming["phones"][0]["name"], "Family line")
        self.assertNotIn("1202555", json.dumps(views))

    def test_long_unicode_snapshots_use_bounded_configuration_lines(self):
        alex = replace(self.alex, owner_display_name="界" * 403, device_name="音" * 200)
        casey = replace(
            self.casey, owner_display_name="電" * 403, device_name="声" * 200
        )
        config = AsteriskConfiguration((alex, casey), (DialplanRule(alex, casey),))
        content = AsteriskConfigRenderer().render_extensions(config)
        self.assertLess(max(len(line.encode()) for line in content.splitlines()), 8192)
        self.assertTrue(
            all(
                len(view["phones"]) == 1
                for snapshot in self.snapshots(content)
                for view in snapshot
            )
        )
