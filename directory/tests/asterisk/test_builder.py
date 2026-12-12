from directory.tests.factories import routing_without_call_metadata
from directory.tests.factories import create_user
from datetime import time

from django.test import TestCase, override_settings

from directory.asterisk.builder import build_asterisk_configuration
from directory.asterisk.renderer import AsteriskConfigRenderer
from directory.asterisk.tts import MENU_EXTENSION_TEXT
from directory.models import (
    Child,
    ChildConnection,
    ChildBlackoutPeriod,
    ChildLandline,
    ChildLandlineDialShortcut,
    ConferenceGroup,
    Device,
    DialShortcut,
    ExternalContactPermission,
    ExternalNumberExtension,
    ExternalPhoneNumber,
    Family,
    FamilyContact,
    Parent,
    PublicPhoneNumber,
)


class AsteriskConfigurationBuilderTests(TestCase):
    def setUp(self):
        self.river = Family.objects.create(name="River House")
        self.maple = Family.objects.create(name="Maple House")

        self.alex = Child.objects.create(family=self.river, name="Alex")
        self.emma = Child.objects.create(family=self.maple, name="Emma")
        self.luca = Child.objects.create(family=self.maple, name="Luca")
        self.river_parent = Parent.objects.create(
            user=create_user(),
            family=self.river,
            display_name="Mara",
            dial_extension="201",
        )
        self.maple_parent = Parent.objects.create(
            user=create_user(),
            family=self.maple,
            display_name="Nico",
            dial_extension="202",
        )

        self.alex_device = Device.objects.create(
            assigned_child=self.alex,
            friendly_name="Alex bedroom phone",
            sip_extension="101",
            sip_username="alex-101",
            sip_secret="secret-a",
        )
        self.emma_device = Device.objects.create(
            assigned_child=self.emma,
            friendly_name="Emma bedroom phone",
            sip_extension="102",
            sip_username="emma-102",
            sip_secret="secret-e",
        )
        self.inactive_device = Device.objects.create(
            assigned_child=self.luca,
            friendly_name="Luca spare phone",
            sip_extension="103",
            sip_username="luca-103",
            sip_secret="secret-l",
            is_active=False,
        )
        self.river_parent_device = Device.objects.create(
            assigned_parent=self.river_parent,
            friendly_name="Mara kitchen phone",
            sip_extension="201",
            sip_username="mara-201",
            sip_secret="secret-m",
        )
        self.maple_parent_device = Device.objects.create(
            assigned_parent=self.maple_parent,
            friendly_name="Nico kitchen phone",
            sip_extension="202",
            sip_username="nico-202",
            sip_secret="secret-n",
        )
        self.river_family_device = Device.objects.create(
            assigned_family=self.river,
            friendly_name="River House hallway phone",
            sip_extension="301",
            sip_username="river-301",
            sip_secret="secret-r",
        )
        self.maple_family_device = Device.objects.create(
            assigned_family=self.maple,
            friendly_name="Maple House hallway phone",
            sip_extension="302",
            sip_username="maple-302",
            sip_secret="secret-h",
        )

    def test_active_devices_become_stable_sip_endpoints(self):
        configuration = build_asterisk_configuration()

        endpoint_names = [endpoint.endpoint_name for endpoint in configuration.endpoints]

        self.assertEqual(
            endpoint_names,
            [
                "alex-101",
                "emma-102",
                "mara-201",
                "nico-202",
                "river-301",
                "maple-302",
            ],
        )
        self.assertEqual(configuration.endpoints[0].auth_name, "alex-101")
        self.assertEqual(configuration.endpoints[0].aor_name, "alex-101")

    def test_shared_extension_devices_keep_separate_sip_endpoints(self):
        softphone = Device.objects.create(
            assigned_child=self.alex,
            friendly_name="Alex Linphone",
            sip_extension="101",
            sip_username="alex-linphone",
            sip_secret="softphone-secret",
        )

        configuration = build_asterisk_configuration()
        shared_endpoints = [
            endpoint for endpoint in configuration.endpoints if endpoint.extension == "101"
        ]

        self.assertEqual(
            [(endpoint.device_id, endpoint.username) for endpoint in shared_endpoints],
            [
                (self.alex_device.id, "alex-101"),
                (softphone.id, "alex-linphone"),
            ],
        )

    def test_shared_extension_creates_a_rule_for_each_owned_device(self):
        Device.objects.create(
            assigned_child=self.alex,
            friendly_name="Alex Linphone",
            sip_extension="101",
            sip_username="alex-linphone",
            sip_secret="softphone-secret",
        )

        configuration = build_asterisk_configuration()
        targets = [
            rule.target_endpoint.username
            for rule in configuration.dialplan_rules
            if rule.source_endpoint.device_id == self.river_parent_device.id
            and rule.target_endpoint.extension == "101"
        ]

        self.assertEqual(targets, ["alex-101", "alex-linphone"])

    @override_settings(ASTERISK_OUTBOUND_CALLER_ID="2025550199")
    def test_outbound_caller_id_setting_is_included(self):
        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.outbound_caller_id, "2025550199")

    def test_parent_and_family_devices_become_sip_endpoints(self):
        configuration = build_asterisk_configuration()

        endpoints_by_extension = {
            endpoint.extension: endpoint for endpoint in configuration.endpoints
        }

        self.assertEqual(endpoints_by_extension["201"].owner_type, "parent")
        self.assertEqual(endpoints_by_extension["301"].owner_type, "family")
        self.assertEqual(endpoints_by_extension["201"].family_id, self.river.id)
        self.assertEqual(endpoints_by_extension["301"].family_id, self.river.id)

    def test_enabled_conference_becomes_child_member_route(self):
        group = ConferenceGroup.objects.create(
            name="Friends",
            calling_enabled=True,
            dial_extension="4444",
            ring_timeout_seconds=25,
        )
        group.members.set([self.alex, self.emma])

        configuration = build_asterisk_configuration()

        self.assertEqual(len(configuration.conference_routes), 1)
        route = configuration.conference_routes[0]
        self.assertEqual(route.dial_extension, "4444")
        self.assertEqual(route.ring_timeout_seconds, 25)
        self.assertEqual(
            [(member.child_id, member.extensions) for member in route.members],
            [(self.emma.id, ("102",)), (self.alex.id, ("101",))],
        )

    def test_disabled_or_single_member_conference_is_not_rendered(self):
        disabled = ConferenceGroup.objects.create(name="Disabled")
        disabled.members.set([self.alex, self.emma])
        single = ConferenceGroup.objects.create(
            name="Single",
            calling_enabled=True,
            dial_extension="4444",
        )
        single.members.set([self.alex])

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.conference_routes, ())

    def test_active_child_landlines_become_non_sip_routable_endpoints(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertNotIn(
            "2222",
            {endpoint.extension for endpoint in configuration.endpoints},
        )
        self.assertEqual(
            [
                (
                    endpoint.child_id,
                    endpoint.extension,
                    endpoint.normalized_number,
                    endpoint.dial_target,
                )
                for endpoint in configuration.landline_endpoints
            ],
            [(self.alex.id, "2222", "+12125550100", "PJSIP/12125550100@voipms-endpoint")],
        )

    def test_inactive_devices_do_not_appear(self):
        configuration = build_asterisk_configuration()

        device_ids = [endpoint.device_id for endpoint in configuration.endpoints]

        self.assertNotIn(self.inactive_device.id, device_ids)

    def test_inactive_child_landlines_do_not_appear(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
            is_active=False,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.landline_endpoints, ())
        self.assertDialplanOmits(configuration, "201", "2222")

    def test_active_public_phone_numbers_become_inbound_numbers(self):
        PublicPhoneNumber.objects.filter(normalized_number="+12025550199").update(
            is_active=True
        )
        PublicPhoneNumber.objects.create(
            normalized_number="212-555-0100",
            label="River public number",
            assigned_family=self.river,
        )
        PublicPhoneNumber.objects.create(
            normalized_number="646-555-0100",
            assigned_family=self.river,
            is_active=False,
        )

        configuration = build_asterisk_configuration()
        numbers_by_normalized_number = {
            number.normalized_number: number
            for number in configuration.public_inbound_numbers
        }

        self.assertIn("+12025550199", numbers_by_normalized_number)
        self.assertIn("+12125550100", numbers_by_normalized_number)
        self.assertNotIn("+16465550100", numbers_by_normalized_number)
        self.assertIsNone(numbers_by_normalized_number["+12025550199"].family_id)
        self.assertEqual(
            numbers_by_normalized_number["+12125550100"].family_id,
            self.river.id,
        )

    def test_approved_external_contact_creates_outbound_rule(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        extension = ExternalNumberExtension.objects.create(
            external_phone_number=number,
            dial_extension="2222",
        )
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertIn(
            ("101", extension.dial_extension, "+12125550100"),
            {
                (
                    rule.source_endpoint.extension,
                    rule.dialed_extension,
                    rule.normalized_number,
                )
                for rule in configuration.external_dialplan_rules
            },
        )

    def test_family_contact_creates_outbound_rules_for_family_children(self):
        luca = Child.objects.create(family=self.river, name="Luca River")
        luca_device = Device.objects.create(
            assigned_child=luca,
            friendly_name="Luca bedroom phone",
            sip_extension="104",
            sip_username="luca-river-104",
            sip_secret="secret-lr",
        )
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        contact = FamilyContact.objects.create(
            family=self.river,
            external_phone_number=number,
            label="Grandma",
        )

        configuration = build_asterisk_configuration()

        self.assertIn(
            ("101", contact.dial_extension.dial_extension, "+12125550100"),
            {
                (
                    rule.source_endpoint.extension,
                    rule.dialed_extension,
                    rule.normalized_number,
                )
                for rule in configuration.external_dialplan_rules
            },
        )
        self.assertIn(
            (luca_device.sip_extension, contact.dial_extension.dial_extension, "+12125550100"),
            {
                (
                    rule.source_endpoint.extension,
                    rule.dialed_extension,
                    rule.normalized_number,
                )
                for rule in configuration.external_dialplan_rules
            },
        )
        self.assertNotIn(
            ("102", contact.dial_extension.dial_extension, "+12125550100"),
            {
                (
                    rule.source_endpoint.extension,
                    rule.dialed_extension,
                    rule.normalized_number,
                )
                for rule in configuration.external_dialplan_rules
            },
        )

    def test_unapproved_external_contact_does_not_create_outbound_rule(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ExternalNumberExtension.objects.create(
            external_phone_number=number,
            dial_extension="2222",
        )
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.external_dialplan_rules, ())

    def test_approved_external_contact_creates_inbound_rule_for_family_public_number(self):
        public_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0198",
            assigned_family=self.river,
        )
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertIn(
            (public_number.id, "+12125550100", "101"),
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
            },
        )

    def test_family_contact_creates_inbound_rule_for_family_children(self):
        public_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0198",
            assigned_family=self.river,
        )
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        FamilyContact.objects.create(
            family=self.river,
            external_phone_number=number,
            label="Grandma",
        )

        configuration = build_asterisk_configuration()

        self.assertIn(
            (public_number.id, "+12125550100", "101"),
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
            },
        )
        self.assertNotIn(
            (public_number.id, "+12125550100", "102"),
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
            },
        )

    def test_shared_external_contact_menu_uses_current_permissions_and_spoken_names(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+12125550100")
        FamilyContact.objects.create(
            family=self.river, external_phone_number=number, label="Grandma"
        )
        maple_contact = FamilyContact.objects.create(
            family=self.maple, external_phone_number=number, label="Mary"
        )
        self.emma.spoken_name = "EM-uh"
        self.emma.save()
        configuration = build_asterisk_configuration()
        self.assertEqual(configuration, build_asterisk_configuration())
        self.assertEqual(
            {prompt.text for prompt in configuration.spoken_prompts},
            {"Dial 1 for Alex.", "Dial 2 for EM-uh.", MENU_EXTENSION_TEXT},
        )
        content = routing_without_call_metadata(AsteriskConfigRenderer().render_extensions(configuration))
        for prompt in configuration.spoken_prompts:
            self.assertIn(f"Background({prompt.sound_name})", content)

        maple_contact.delete()
        revoked = build_asterisk_configuration()
        self.assertEqual(revoked.spoken_prompts, ())
        self.assertEqual(
            {rule.target_endpoint.child_id for rule in revoked.inbound_external_caller_rules},
            {self.alex.pk},
        )
        self.assertNotIn("[frontporch-inbound-", routing_without_call_metadata(AsteriskConfigRenderer().render_extensions(revoked)))

    def test_external_menu_is_scoped_to_public_number_and_supports_landline_targets(self):
        public_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0198", assigned_family=self.maple
        )
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+12125550100")
        for family in (self.river, self.maple):
            FamilyContact.objects.create(
                family=family, external_phone_number=number, label="Grandma"
            )
        landline_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+16465550100")
        ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=landline_number,
            dial_extension="4663",
            approved_by=self.maple_parent,
        )
        configuration = build_asterisk_configuration()
        self.assertEqual(
            {prompt.text for prompt in configuration.spoken_prompts},
            {"Dial 1 for Emma.", "Dial 2 for Luca.", MENU_EXTENSION_TEXT},
        )
        content = routing_without_call_metadata(AsteriskConfigRenderer().render_extensions(configuration))
        context = content.split(f"[frontporch-inbound-{public_number.pk}-1]", 1)[1].split("\n[", 1)[0]
        self.assertIn("exten => 2,1,Dial(PJSIP/16465550100@voipms-endpoint,30,r(ring))", context)
        self.assertNotIn("exten => 101,", context)
        self.assertNotIn("exten => 103,", context)

    def test_shared_public_number_creates_inbound_rule_for_approved_caller(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 646 555 0100")
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertIn(
            (public_number.id, "+16465550100", "101"),
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
            },
        )

    def test_inbound_external_rule_omits_public_number_assigned_to_other_family(self):
        other_family_public_number = PublicPhoneNumber.objects.create(
            normalized_number="212-555-0100",
            assigned_family=self.maple,
        )
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 646 555 0100")
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertNotIn(
            other_family_public_number.id,
            {
                rule.public_phone_number_id
                for rule in configuration.inbound_external_caller_rules
            },
        )

    def test_shared_public_number_keeps_ambiguous_approved_caller_targets(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 646 555 0100")
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
            approved_by=self.river_parent,
        )
        ExternalContactPermission.objects.create(
            child=self.emma,
            external_phone_number=number,
            approved_by=self.maple_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
                if rule.public_phone_number_id == public_number.id
            },
            {
                (public_number.id, "+16465550100", "101"),
                (public_number.id, "+16465550100", "102"),
            },
        )

    def test_parent_phone_creates_inbound_rule_for_family_public_number(self):
        public_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0198",
            assigned_family=self.river,
        )
        self.river_parent.phone = "212-555-0100"
        self.river_parent.save()

        configuration = build_asterisk_configuration()

        self.assertIn(
            (public_number.id, "+12125550100", "101"),
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
            },
        )

    def test_parent_phone_creates_inbound_rule_for_shared_public_number(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        self.river_parent.phone = "212-555-0100"
        self.river_parent.save()

        configuration = build_asterisk_configuration()

        self.assertIn(
            (public_number.id, "+12125550100", "101"),
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
            },
        )

    def test_parent_phone_inbound_rule_targets_child_landline_too(self):
        public_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0198",
            assigned_family=self.river,
        )
        self.river_parent.phone = "212-555-0100"
        self.river_parent.save()
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 646 555 0100")
        ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_external_caller_rules
                if rule.public_phone_number_id == public_number.id
            },
            {
                (public_number.id, "+12125550100", "101"),
                (public_number.id, "+12125550100", "2222"),
            },
        )

    def test_parent_phone_inbound_rule_omits_public_number_assigned_to_other_family(self):
        other_family_public_number = PublicPhoneNumber.objects.create(
            normalized_number="212-555-0100",
            assigned_family=self.maple,
        )
        self.river_parent.phone = "646-555-0100"
        self.river_parent.save()

        configuration = build_asterisk_configuration()

        self.assertNotIn(
            other_family_public_number.id,
            {
                rule.public_phone_number_id
                for rule in configuration.inbound_external_caller_rules
                if rule.caller_normalized_number == "+16465550100"
            },
        )

    def test_shortcut_rules_are_scoped_to_source_device(self):
        DialShortcut.objects.create(
            source_device=self.alex_device,
            digits="1",
            internal_target_device=self.river_parent_device,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(len(configuration.shortcut_rules), 1)
        self.assertEqual(configuration.shortcut_rules[0].source_endpoint.extension, "101")
        self.assertEqual(configuration.shortcut_rules[0].digits, "1")
        self.assertEqual(
            configuration.shortcut_rules[0].target_extension,
            "201",
        )

    def test_conference_group_shortcut_targets_existing_conference_route(self):
        group = ConferenceGroup.objects.create(
            name="Friends",
            calling_enabled=True,
            dial_extension="4444",
        )
        group.members.set([self.alex, self.emma])
        DialShortcut.objects.create(
            source_device=self.alex_device,
            digits="3",
            conference_group_target=group,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(len(configuration.shortcut_rules), 1)
        shortcut = configuration.shortcut_rules[0]
        self.assertEqual(shortcut.digits, "3")
        self.assertTrue(shortcut.is_conference)
        self.assertEqual(shortcut.conference_route.conference_group_id, group.id)

    def test_conference_group_shortcut_is_omitted_after_membership_revocation(self):
        group = ConferenceGroup.objects.create(
            name="Friends",
            calling_enabled=True,
            dial_extension="4444",
        )
        group.members.set([self.alex, self.emma])
        DialShortcut.objects.create(
            source_device=self.alex_device,
            digits="3",
            conference_group_target=group,
            approved_by=self.river_parent,
        )
        group.members.set([self.emma, self.luca])

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.shortcut_rules, ())

    def test_internal_shortcut_targets_every_device_on_shared_extension(self):
        Device.objects.create(
            assigned_parent=self.river_parent,
            friendly_name="Mara Linphone",
            sip_extension="201",
            sip_username="mara-linphone",
            sip_secret="softphone-secret",
        )
        DialShortcut.objects.create(
            source_device=self.alex_device,
            digits="2",
            internal_target_device=self.river_parent_device,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(
            [rule.target_extension for rule in configuration.shortcut_rules],
            ["201"],
        )
        self.assertEqual(
            [
                rule.target_endpoint.username
                for rule in configuration.dialplan_rules
                if rule.source_endpoint.device_id == self.alex_device.pk
                and rule.dialed_extension == "201"
            ],
            ["mara-201", "mara-linphone"],
        )

    def test_external_shortcut_rule_targets_approved_number(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        extension = ExternalNumberExtension.objects.create(
            external_phone_number=number,
            dial_extension="2222",
        )
        ExternalContactPermission.objects.create(
            child=self.alex,
            external_phone_number=number,
            approved_by=self.river_parent,
        )
        DialShortcut.objects.create(
            source_device=self.alex_device,
            digits="2",
            external_target_extension=extension,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.shortcut_rules[0].digits, "2")
        self.assertTrue(configuration.shortcut_rules[0].is_external)
        self.assertEqual(configuration.shortcut_rules[0].normalized_number, "+12125550100")

    def test_parent_phone_shortcut_rule_targets_parent_phone(self):
        self.river_parent.phone = "212-555-0100"
        self.river_parent.call_destination = "phone"
        self.river_parent.save()
        DialShortcut.objects.create(
            source_device=self.alex_device,
            digits="2",
            parent_target=self.river_parent,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.shortcut_rules[0].digits, "2")
        self.assertEqual(configuration.shortcut_rules[0].target_extension, "201")
        self.assertEqual(
            [
                rule.target_endpoint.normalized_number
                for rule in configuration.dialplan_rules
                if rule.source_endpoint.device_id == self.alex_device.pk
                and rule.dialed_extension == "201"
            ],
            ["+12125550100"],
        )

    def test_child_landline_shortcut_rule_targets_landline_endpoint(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        landline = ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
        )
        DialShortcut.objects.create(
            source_device=self.river_parent_device,
            digits="2",
            child_landline_target=landline,
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.shortcut_rules[0].digits, "2")
        self.assertFalse(configuration.shortcut_rules[0].is_external)
        self.assertEqual(configuration.shortcut_rules[0].target_endpoint.extension, "2222")
        self.assertEqual(
            configuration.shortcut_rules[0].target_endpoint.dial_target,
            "PJSIP/12125550100@voipms-endpoint",
        )

    def test_inactive_child_landline_shortcut_rule_is_omitted(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        landline = ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
        )
        DialShortcut.objects.create(
            source_device=self.river_parent_device,
            digits="2",
            child_landline_target=landline,
            approved_by=self.river_parent,
        )
        landline.is_active = False
        landline.save()

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.shortcut_rules, ())

    def test_same_family_devices_can_call_each_other(self):
        configuration = build_asterisk_configuration()

        self.assertDialplanContains(configuration, "101", "201")
        self.assertDialplanContains(configuration, "101", "301")
        self.assertDialplanContains(configuration, "201", "101")
        self.assertDialplanContains(configuration, "301", "201")

    def test_same_family_devices_can_call_child_landline(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertDialplanContains(configuration, "201", "2222")
        self.assertDialplanContains(configuration, "301", "2222")

    def test_child_blackout_periods_are_attached_to_child_endpoints(self):
        self.connect_children(self.alex, self.emma)
        ChildBlackoutPeriod.objects.create(
            child=self.alex,
            label="School night bedtime",
            day_group=ChildBlackoutPeriod.WEEKDAYS,
            start_time=time(20, 30),
            end_time=time(7, 30),
            approved_by=self.river_parent,
        )
        ChildBlackoutPeriod.objects.create(
            child=self.alex,
            label="Weekend late night",
            day_group=ChildBlackoutPeriod.WEEKENDS,
            start_time=time(22, 0),
            end_time=time(23, 59),
            approved_by=self.river_parent,
        )

        configuration = build_asterisk_configuration()
        alex_endpoint = next(
            endpoint
            for endpoint in configuration.endpoints
            if endpoint.extension == "101"
        )
        parent_endpoint = next(
            endpoint
            for endpoint in configuration.endpoints
            if endpoint.extension == "201"
        )

        self.assertEqual(
            [
                (window.time_range, window.days)
                for window in alex_endpoint.blackout_windows
            ],
            [
                ("20:30-23:59", "mon-fri"),
                ("00:00-07:30", "tue-sat"),
                ("22:00-23:59", "sat-sun"),
            ],
        )
        self.assertEqual(parent_endpoint.blackout_windows, ())
        content = routing_without_call_metadata(AsteriskConfigRenderer().render_extensions(configuration))
        for time_range, days in (
            ("20:30-23:59", "mon-fri"),
            ("00:00-07:30", "tue-sat"),
        ):
            self.assertIn(
                f"GotoIfTime({time_range},{days},*,*,America/New_York?frontporch-blackout,s,1)",
                content,
            )

    @override_settings(TIME_ZONE="UTC")
    def test_cross_family_quiet_hours_use_each_childs_zone_in_both_directions(self):
        self.river.timezone = "America/New_York"
        self.river.save()
        self.maple.timezone = "America/Los_Angeles"
        self.maple.save()
        self.connect_children(self.alex, self.emma)
        for child, parent in ((self.alex, self.river_parent), (self.emma, self.maple_parent)):
            ChildBlackoutPeriod.objects.create(
                child=child, approved_by=parent, label="Bedtime",
                day_group="weekdays", start_time=time(20), end_time=time(7, 15),
            )
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.emma, external_phone_number=number,
            approved_by=self.maple_parent, dial_extension="2222",
        )
        configuration = build_asterisk_configuration()
        for child_id, zone in ((self.alex.pk, self.river.timezone), (self.emma.pk, self.maple.timezone)):
            endpoint = next(e for e in configuration.endpoints if e.child_id == child_id)
            self.assertEqual(
                [(w.time_range, w.days, w.timezone) for w in endpoint.blackout_windows],
                [("20:00-23:59", "mon-fri", zone), ("00:00-07:15", "tue-sat", zone)],
            )
        self.assertEqual(
            {window.timezone for endpoint in configuration.landline_endpoints for window in endpoint.blackout_windows},
            {"America/Los_Angeles"},
        )
        content = routing_without_call_metadata(AsteriskConfigRenderer().render_extensions(configuration))
        for source in (self.alex_device, self.emma_device):
            checks = content.split(f"[frontporch-{source.sip_username}]", 1)[1].split("\n[", 1)[0]
            # The source and destination's quiet hours both constrain this call.
            for zone in (self.river.timezone, self.maple.timezone):
                self.assertIn(
                    f"GotoIfTime(20:00-23:59,mon-fri,*,*,{zone}?frontporch-blackout,s,1)",
                    checks,
                )
                self.assertIn(
                    f"GotoIfTime(00:00-07:15,tue-sat,*,*,{zone}?frontporch-blackout,s,1)",
                    checks,
                )

        # A saved timezone change updates both halves of the generated schedule.
        self.river.timezone = "Pacific/Auckland"
        self.river.save()
        content = routing_without_call_metadata(AsteriskConfigRenderer().render_extensions(build_asterisk_configuration()))
        self.assertIn("*,*,Pacific/Auckland?frontporch-blackout", content)
        self.assertNotIn("*,*,America/New_York?frontporch-blackout", content)

    def test_child_connection_does_not_allow_parent_or_shared_phones(self):
        configuration = build_asterisk_configuration()

        self.assertDialplanOmits(configuration, "101", "202")
        self.assertDialplanOmits(configuration, "202", "101")

        self.connect_children(self.alex, self.emma)
        configuration = build_asterisk_configuration()

        self.assertDialplanOmits(configuration, "101", "202")
        self.assertDialplanOmits(configuration, "101", "302")
        self.assertDialplanOmits(configuration, "202", "101")
        self.assertDialplanOmits(configuration, "302", "101")

    def test_cross_family_child_to_child_requires_explicit_child_pair(self):
        configuration = build_asterisk_configuration()

        self.assertDialplanOmits(configuration, "101", "102")
        self.assertDialplanOmits(configuration, "102", "101")

        self.connect_children(self.alex, self.emma)
        configuration = build_asterisk_configuration()

        self.assertDialplanContains(configuration, "101", "102")
        self.assertDialplanContains(configuration, "102", "101")

    def test_cross_family_child_landline_requires_explicit_child_connection(self):
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )

        configuration = build_asterisk_configuration()

        self.assertDialplanOmits(configuration, "101", "2222")
        self.assertDialplanOmits(configuration, "201", "2222")

        self.connect_children(self.alex, self.luca)
        configuration = build_asterisk_configuration()

        self.assertDialplanContains(configuration, "101", "2222")

    def test_landline_child_caller_only_gets_permitted_child_inbound_targets(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )
        self.connect_children(self.alex, self.luca)

        configuration = build_asterisk_configuration()

        self.assertEqual(
            {
                (
                    rule.public_phone_number_id,
                    rule.caller_normalized_number,
                    rule.target_endpoint.extension,
                )
                for rule in configuration.inbound_landline_caller_rules
                if rule.public_phone_number_id == public_number.id
            },
            {
                (public_number.id, "+12125550100", "101"),
                (public_number.id, "+12125550100", "102"),
            },
        )

    def test_landline_child_caller_number_is_not_generic_external_caller(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        number, _ = ExternalPhoneNumber.objects.get_or_create_normalized("+1 212 555 0100")
        ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=number,
            dial_extension="2222",
            approved_by=self.river_parent,
        )
        ExternalContactPermission.objects.create(
            child=self.emma,
            external_phone_number=number,
            approved_by=self.maple_parent,
        )
        self.connect_children(self.alex, self.emma)

        configuration = build_asterisk_configuration()

        self.assertNotIn(
            "+12125550100",
            {
                rule.caller_normalized_number
                for rule in configuration.inbound_external_caller_rules
            },
        )
        self.assertIn(
            "+12125550100",
            {
                rule.caller_normalized_number
                for rule in configuration.inbound_landline_caller_rules
            },
        )

    def test_child_landline_shortcut_is_scoped_to_callable_family_and_shared_dids(self):
        shared_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        shared_number.is_active = True
        shared_number.save()
        maple_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0198",
            assigned_family=self.maple,
        )
        river_number = PublicPhoneNumber.objects.create(
            normalized_number="202-555-0197",
            assigned_family=self.river,
        )
        source_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 212 555 0100"
        )
        source = ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=source_number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )
        self.connect_children(self.alex, self.luca)
        self.alex.spoken_name = "AL-eks"
        self.alex.save()
        ChildLandlineDialShortcut.objects.create(
            source_landline=source,
            digits="1",
            target_child=self.alex,
            approved_by=self.maple_parent,
        )

        first = build_asterisk_configuration()
        second = build_asterisk_configuration()

        self.assertEqual(
            self.inbound_shortcut_tuples(first),
            {
                (shared_number.id, "+12125550100", "1", "101", self.alex_device.id),
                (maple_number.id, "+12125550100", "1", "101", self.alex_device.id),
            },
        )
        self.assertEqual(
            first.inbound_landline_shortcut_rules,
            second.inbound_landline_shortcut_rules,
        )
        self.assertNotIn(
            river_number.id,
            {
                rule.public_phone_number_id
                for rule in first.inbound_landline_shortcut_rules
            },
        )
        self.assertEqual(
            {
                rule.target_child_name
                for rule in first.inbound_landline_shortcut_rules
            },
            {"AL-eks"},
        )
        self.assertEqual(
            {prompt.text for prompt in first.spoken_prompts},
            {
                "Dial 1 for AL-eks.",
                "You may also enter an approved four digit extension.",
            },
        )

    def test_child_landline_shortcut_rings_all_sip_devices_on_shared_extension(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        softphone = Device.objects.create(
            assigned_child=self.alex,
            friendly_name="Alex softphone",
            sip_extension="101",
            sip_username="alex-softphone",
            sip_secret="secret-softphone",
        )
        fallback_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 646 555 0100"
        )
        ChildLandline.objects.create(
            child=self.alex,
            external_phone_number=fallback_number,
            dial_extension="3552",
            approved_by=self.river_parent,
        )
        source_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 212 555 0100"
        )
        source = ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=source_number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )
        self.connect_children(self.alex, self.luca)
        ChildLandlineDialShortcut.objects.create(
            source_landline=source,
            digits="2",
            target_child=self.alex,
            approved_by=self.maple_parent,
        )

        configuration = build_asterisk_configuration()

        alex_shortcuts = {
            (rule.target_endpoint.extension, rule.target_endpoint.device_id)
            for rule in configuration.inbound_landline_shortcut_rules
            if rule.public_phone_number_id == public_number.id
        }
        self.assertEqual(
            alex_shortcuts,
            {("101", self.alex_device.id), ("101", softphone.id)},
        )
        self.assertNotIn(
            "3552",
            {
                rule.target_endpoint.extension
                for rule in configuration.inbound_landline_caller_rules
                if rule.caller_endpoint == next(
                    endpoint
                    for endpoint in configuration.landline_endpoints
                    if endpoint.child_landline_id == source.id
                )
            },
        )

    def test_child_landline_shortcut_falls_back_to_target_landline_without_sip(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        target = Child.objects.create(family=self.maple, name="Quinn")
        source_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 212 555 0100"
        )
        target_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 646 555 0100"
        )
        source = ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=source_number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )
        target_landline = ChildLandline.objects.create(
            child=target,
            external_phone_number=target_number,
            dial_extension="4663",
            approved_by=self.maple_parent,
        )
        ChildLandlineDialShortcut.objects.create(
            source_landline=source,
            digits="3",
            target_child=target,
            approved_by=self.maple_parent,
        )

        configuration = build_asterisk_configuration()

        shortcut = next(
            rule
            for rule in configuration.inbound_landline_shortcut_rules
            if rule.public_phone_number_id == public_number.id
        )
        self.assertEqual(shortcut.target_endpoint.child_landline_id, target_landline.id)
        self.assertEqual(shortcut.target_endpoint.extension, "4663")

    def test_revoked_permission_retains_shortcut_but_omits_runtime_rule(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        source_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 212 555 0100"
        )
        source = ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=source_number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )
        reciprocal = self.connect_children(self.alex, self.luca)
        shortcut = ChildLandlineDialShortcut.objects.create(
            source_landline=source,
            digits="2",
            target_child=self.alex,
            approved_by=self.maple_parent,
        )

        reciprocal.delete()
        configuration = build_asterisk_configuration()

        self.assertTrue(ChildLandlineDialShortcut.objects.filter(pk=shortcut.pk).exists())
        self.assertEqual(configuration.inbound_landline_shortcut_rules, ())
        self.assertEqual(configuration.spoken_prompts, ())

    def test_inactive_child_landline_shortcut_is_omitted(self):
        public_number = PublicPhoneNumber.objects.get(normalized_number="+12025550199")
        public_number.is_active = True
        public_number.save()
        source_number, _ = ExternalPhoneNumber.objects.get_or_create_normalized(
            "+1 212 555 0100"
        )
        source = ChildLandline.objects.create(
            child=self.luca,
            external_phone_number=source_number,
            dial_extension="2222",
            approved_by=self.maple_parent,
        )
        ChildLandlineDialShortcut.objects.create(
            source_landline=source,
            digits="2",
            target_child=self.emma,
            approved_by=self.maple_parent,
            is_active=False,
        )

        configuration = build_asterisk_configuration()

        self.assertEqual(configuration.inbound_landline_shortcut_rules, ())

    def test_cross_family_parent_or_family_devices_cannot_call_each_other(self):
        configuration = build_asterisk_configuration()

        self.assertDialplanOmits(configuration, "201", "202")
        self.assertDialplanOmits(configuration, "301", "302")

    def connect_children(self, first, second):
        a, b = sorted((first, second), key=lambda child: child.pk)
        return ChildConnection.objects.create(child_a=a, child_b=b,
            approved_by_a=a.family.parents.first(), approved_by_b=b.family.parents.first())

    def assertDialplanContains(self, configuration, source_extension, target_extension):
        self.assertIn(
            (source_extension, target_extension),
            self.dialplan_pairs(configuration),
        )

    def assertDialplanOmits(self, configuration, source_extension, target_extension):
        self.assertNotIn(
            (source_extension, target_extension),
            self.dialplan_pairs(configuration),
        )

    def dialplan_pairs(self, configuration):
        return {
            (
                rule.source_endpoint.extension,
                rule.target_endpoint.extension,
            )
            for rule in configuration.dialplan_rules
        }

    def inbound_shortcut_tuples(self, configuration):
        return {
            (
                rule.public_phone_number_id,
                rule.caller_normalized_number,
                rule.digits,
                rule.target_endpoint.extension,
                getattr(rule.target_endpoint, "device_id", None),
            )
            for rule in configuration.inbound_landline_shortcut_rules
        }
