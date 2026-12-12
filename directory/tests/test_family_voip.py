from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from directory.asterisk.builder import build_asterisk_configuration
from directory.asterisk.renderer import AsteriskConfigRenderer
from directory.models import Child, Device, Family, FamilyVoipAccount, Parent
from directory.tests.factories import create_user
from directory.voip import registration_status


@override_settings(
    VOIP_ENCRYPTION_KEY=Fernet.generate_key(), ASTERISK_AUTO_APPLY_CONFIG=False
)
class FamilyVoipTests(TestCase):
    def setUp(self):
        self.url = reverse("directory:voip_account")
        self.guardians = []
        self.devices = []
        for i in (1, 2):
            family = Family.objects.create(name=f"House {i}")
            parent = Parent.objects.create(
                user=create_user(),
                family=family,
                display_name=f"Guardian {i}",
                phone=f"+1202555011{i}",
                call_destination="phone",
            )
            self.guardians.append(parent)
            child = Child.objects.create(family=family, name=f"Child {i}")
            self.devices.append(
                Device.objects.create(
                    assigned_child=child,
                    friendly_name="Desk",
                    sip_username=f"desk-{i}",
                    sip_secret="test-handset",
                    sip_extension=f"530{i}",
                )
            )

    def submit(self, i=1, **overrides):
        guardian = self.guardians[i - 1]
        self.client.force_login(guardian.user)
        return self.client.post(
            self.url,
            {
                "public_number": f"+1202555010{i}",
                "username": f"123456_family{i}",
                "password": "Dedicated-test-password",
                "server": "atlanta.voip.ms",
                **overrides,
            },
        )

    def account(self, i):
        return FamilyVoipAccount.objects.get(family=self.guardians[i - 1].family)

    def confirm(self, i):
        account = self.account(i)
        account.number_verified_at = timezone.now()
        account.emergency_verified_at = timezone.now()
        account.emergency_number = f"+1202555019{i}"
        account.save()
        return account

    def test_portal_permissions_secrets_and_account_replacement(self):
        self.assertEqual(self.submit().status_code, 302)
        original = self.confirm(1)
        self.assertNotIn("test-password", original.encrypted_password)
        page = self.client.get(self.url)
        self.assertContains(page, original.public_number)
        self.assertNotContains(page, "Dedicated-test-password")
        self.client.force_login(self.guardians[1].user)
        self.assertNotContains(self.client.get(self.url), original.public_number)
        self.client.post(self.url, {"action": "disconnect", "revision": original.pk})
        self.assertTrue(FamilyVoipAccount.objects.filter(pk=original.pk).exists())
        self.assertContains(self.submit(2, username=original.username), "unavailable")
        self.assertEqual(self.submit(revision=original.pk).status_code, 302)
        new = self.account(1)
        self.assertNotEqual(new.pk, original.pk)
        self.assertIsNone(new.emergency_verified_at)
        self.assertIsNone(new.number_verified_at)
        self.client.post(self.url, {"action": "disconnect", "revision": original.pk})
        self.assertEqual(self.account(1), new)
        self.guardians[0].is_guardian = False
        self.guardians[0].save()
        self.assertEqual(
            self.client.post(
                self.url, {"action": "disconnect", "revision": new.pk}
            ).status_code,
            403,
        )

    def test_account_accepts_only_supported_provider_and_safe_config_values(self):
        for fields in (
            {"server": "example.org"},
            {"server": "atlanta.voip.ms\ncontext=default"},
            {"password": "unsafe;comment"},
            {"public_number": "+442079460001"},
        ):
            with self.subTest(fields=tuple(fields)):
                self.assertEqual(self.submit(**fields).status_code, 200)
                self.assertFalse(FamilyVoipAccount.objects.exists())

    def test_generated_routes_are_scoped_to_verified_account_and_source_phone(self):
        accounts = []
        for i in (1, 2):
            self.submit(i)
            accounts.append(self.confirm(i))
        renderer = AsteriskConfigRenderer()
        config = build_asterisk_configuration()
        dialplan = renderer.render_extensions(config)
        for i, account in enumerate(accounts, 1):
            trunk = f"family-trunk-{account.family_id}-{account.pk}"
            phone = dialplan.split(f"[frontporch-desk-{i}]\n")[1].split("\n[")[0]
            self.assertIn(
                f"exten => 911,1,Set(CALLERID(num)=202555019{i})\n same => n,Dial(PJSIP/911@{trunk})\n same => n,Hangup()",
                phone,
            )
            self.assertIn(f"Set(CALLERID(num)=202555010{i})", phone)
            self.assertIn(f"Dial(PJSIP/1202555011{i}@{trunk}", phone)
            incoming = dialplan.split(f"[byop-inbound-{account.family_id}]\n")[1].split(
                "\n["
            )[0]
            self.assertIn(f"Dial(PJSIP/desk-{i}", incoming)
            self.assertNotIn(f"Dial(PJSIP/desk-{3 - i}", incoming)
            self.assertNotIn(f"1202555010{3 - i},1,", incoming)
            self.assertIn("Hangup(21)", incoming)
        with TemporaryDirectory() as output:
            renderer.write_files(config, output)
            file = Path(output) / "pjsip_frontporch.conf"
            self.assertEqual(file.stat().st_mode & 0o007, 0)
            self.assertIn("acl=frontporch-voipms", file.read_text())

        self.client.post(self.url, {"action": "disconnect", "revision": accounts[1].pk})
        remaining = renderer.render_extensions(build_asterisk_configuration())
        self.assertNotIn(
            f"@family-trunk-{accounts[1].family_id}-{accounts[1].pk}", remaining
        )
        self.assertIn(
            "exten => 911,1,Hangup(21)",
            remaining.split("[frontporch-desk-2]")[1].split("\n[")[0],
        )
        self.assertIn(
            f"PJSIP/911@family-trunk-{accounts[0].family_id}-{accounts[0].pk}",
            remaining,
        )

    def test_registration_alone_never_enables_emergency_calls(self):
        self.submit()
        account = self.account(1)
        with patch(
            "directory.management.commands.verify_family_voip.registration_status",
            return_value="Registered",
        ):
            call_command("verify_family_voip", str(account.pk), "number")
            with self.assertRaises(CommandError):
                call_command("verify_family_voip", str(account.pk), "emergency")
        Device.objects.filter(pk=self.devices[0].pk).update(sip_extension="911")
        rendered = AsteriskConfigRenderer().render_extensions(
            build_asterisk_configuration()
        )
        self.assertNotIn("Dial(PJSIP/911@", rendered)
        self.assertEqual(rendered.count("exten => 911,1,"), len(self.devices))
        with patch(
            "directory.management.commands.verify_family_voip.registration_status",
            return_value="Not registered",
        ):
            with self.assertRaises(CommandError):
                call_command("verify_family_voip", str(account.pk), "number")

    @override_settings(
        ASTERISK_AMI_HOST="test",
        ASTERISK_AMI_USERNAME="test",
        ASTERISK_AMI_PASSWORD="test",
    )
    @patch("directory.voip.manager_client")
    def test_live_status_uses_only_current_registration(self, manager):
        from directory.asterisk.ami import AsteriskManagerCommandResult

        self.submit()
        account = self.account(1)
        for state, expected in (
            ("Registered", "Registered"),
            ("Rejected", "Not registered"),
        ):
            manager.return_value.run_cli_commands.return_value = [
                AsteriskManagerCommandResult(
                    "",
                    {
                        "Output": f"family-trunk-{account.family_id}-{account.pk}/sip:{account.server} family-trunk-{account.family_id}-{account.pk} {state}"
                    },
                )
            ]
            self.assertEqual(registration_status(account), expected)

    @override_settings(
        ASTERISK_AMI_HOST="test",
        ASTERISK_AMI_USERNAME="test",
        ASTERISK_AMI_PASSWORD="test",
    )
    @patch("directory.voip.manager_client")
    def test_disconnect_erases_password_and_tracks_actual_removal(self, manager):
        from directory.asterisk.ami import AsteriskManagerCommandResult

        self.submit()
        original = self.confirm(1)
        response = self.client.post(
            self.url, {"action": "disconnect", "revision": original.pk}
        )
        self.assertEqual(response.status_code, 302)
        original.refresh_from_db()
        self.assertIsNotNone(original.disconnected_at)
        self.assertFalse(original.encrypted_password)
        self.assertIsNone(original.username)
        self.assertFalse(build_asterisk_configuration().family_trunks)

        def result(output):
            return AsteriskManagerCommandResult("", {"Output": output})

        removed_context = result(
            f"There is no existence of 'byop-inbound-{original.family_id}' context"
        )
        manager.return_value.run_cli_commands.return_value = [
            result(
                f"family-trunk-{original.family_id}-{original.pk}/sip:test fake Registered"
            ),
            removed_context,
        ]
        self.assertContains(self.client.get(self.url), "Removal pending on the PBX")
        manager.return_value.run_cli_commands.return_value = [
            result("No objects found."),
            result("stale context"),
        ]
        self.assertContains(self.client.get(self.url), "Removal pending or unverified")
        manager.return_value.run_cli_commands.return_value = [
            result("No objects found."),
            removed_context,
        ]
        self.assertEqual(registration_status(original), "Disconnected")
        with self.assertRaises(CommandError):
            call_command("verify_family_voip", str(original.pk), "number")

        self.submit(revision=original.pk)
        replacement = self.account(1)
        self.assertNotEqual(replacement.pk, original.pk)
        stale = result(
            f"family-trunk-{original.family_id}-{original.pk}/sip:test stale Registered"
        )
        manager.return_value.run_cli_commands.return_value = [stale]
        self.assertEqual(
            registration_status(replacement),
            "Previous account still present on the PBX",
        )
        self.client.post(self.url, {"action": "disconnect", "revision": replacement.pk})
        replacement.refresh_from_db()
        manager.return_value.run_cli_commands.return_value = [stale, removed_context]
        self.assertEqual(registration_status(replacement), "Removal pending on the PBX")

    def test_single_number_callback_reaches_only_opted_in_guardian(self):
        self.submit(2)
        other = self.confirm(2)
        self.submit(emergency_number="+12025550101")
        account = self.account(1)
        self.client.force_login(self.guardians[0].user)
        renderer = AsteriskConfigRenderer()

        def context(account):
            extensions = renderer.render_extensions(build_asterisk_configuration())
            return extensions.split(f"[byop-inbound-{account.family_id}]\n")[1].split(
                "\n["
            )[0]

        def preference(target):
            return self.client.post(
                self.url,
                {
                    "action": "forwarding",
                    "revision": account.pk,
                    "guardian": target,
                },
            )

        trunk = f"family-trunk-{account.family_id}-{account.pk}"
        dial = f"Dial(PJSIP/12025550111@{trunk},30)"
        self.assertContains(preference(self.guardians[1].pk), "Select a valid choice")
        with patch(
            "directory.management.commands.verify_family_voip.registration_status",
            return_value="Registered",
        ):
            call_command("verify_family_voip", str(account.pk), "number")
            call_command("verify_family_voip", str(account.pk), "emergency")
        self.assertNotIn(dial, context(account))
        self.assertEqual(preference(self.guardians[0].pk).status_code, 302)
        incoming = context(account)
        self.assertIn(dial, incoming)
        self.assertIn("same => n(end-forward),Hangup()", incoming)
        self.assertLess(incoming.index("?approved-"), incoming.index(dial))
        self.assertLess(incoming.index(dial), incoming.index("Dial(PJSIP/desk-1"))
        self.assertNotIn(dial, context(other))
        self.assertIn("Rejecting unapproved", context(other))
        account.refresh_from_db()
        self.assertEqual(account.public_number, account.emergency_number)
        self.assertIsNotNone(account.emergency_verified_at)
        self.assertEqual(preference("").status_code, 302)
        self.assertNotIn(dial, context(account))
        self.assertIn("Rejecting unapproved", context(account))

    def test_forwarding_fails_closed_when_target_or_account_loses_eligibility(self):
        self.submit()
        account = self.account(1)
        guardian = self.guardians[0]
        account.forwarding_guardian = guardian
        account.save()
        renderer = AsteriskConfigRenderer()

        def forwards():
            plan = renderer.render_extensions(build_asterisk_configuration())
            return "same => n(end-forward)" in plan

        self.assertFalse(forwards())
        account.number_verified_at = timezone.now()
        account.save()
        self.assertTrue(forwards())
        for attribute, invalid in (
            ("is_guardian", False),
            ("call_destination", "disabled"),
            ("phone", account.public_number),
        ):
            with self.subTest(attribute=attribute):
                original = getattr(guardian, attribute)
                setattr(guardian, attribute, invalid)
                guardian.save()
                self.assertFalse(forwards())
                setattr(guardian, attribute, original)
                guardian.save()
        guardian.user.is_active = False
        guardian.user.save(update_fields=["is_active"])
        self.assertFalse(forwards())
