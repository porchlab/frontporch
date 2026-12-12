import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"deploy/automation/{name}.py")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


gate = module("verify_revision")
policy = module("check_workflows")
http = module("verify_http")
SHA = "a" * 40
WEB_DIGEST = "sha256:" + "c" * 64
ASTERISK_DIGEST = "sha256:" + "d" * 64
REQUEST = f"{SHA} {WEB_DIGEST} {ASTERISK_DIGEST}"


class RevisionTests(unittest.TestCase):
    def fixture(self, *, conclusion="success", event="push", workflow_path=None, head=SHA):
        def get(path):
            if path.endswith("/git/ref/heads/main"):
                return {"object": {"sha": head}}
            if "/workflows/" in path:
                file = path.split("/workflows/")[1].split("/")[0]
                return {"workflow_runs": [{"id": 1 if file == "tests.yml" else 2,
                    "head_sha": SHA, "event": event, "head_branch": "main",
                    "path": workflow_path or f".github/workflows/{file}",
                    "repository": {"full_name": "porchlab/frontporch"},
                    "head_repository": {"full_name": "porchlab/frontporch"}}]}
            names = ("tests", "deployment-policy", "images") if "/runs/1/" in path else ("parity",)
            return {"jobs": [{"name": name, "status": "completed", "conclusion": conclusion} for name in names]}
        return get

    def test_only_successful_main_workflow_jobs_authorize(self):
        self.assertTrue(gate.authorized("porchlab/frontporch", SHA, self.fixture()))

    def test_rejects_superseded_revision(self):
        with self.assertRaises(ValueError):
            gate.authorized("porchlab/frontporch", SHA, self.fixture(head="b" * 40))

    def test_failed_or_skipped_jobs_do_not_authorize(self):
        for conclusion in ("failure", "skipped", "cancelled", "neutral"):
            with self.subTest(conclusion=conclusion), self.assertRaises(ValueError):
                gate.authorized("porchlab/frontporch", SHA, self.fixture(conclusion=conclusion))

    def test_pr_and_wrong_workflow_cannot_spoof_checks(self):
        for options in ({"event": "pull_request"}, {"workflow_path": ".github/workflows/forged.yml"}):
            self.assertFalse(gate.authorized("porchlab/frontporch", SHA, self.fixture(**options)))

    def test_malformed_revision_is_rejected_before_network(self):
        with self.assertRaises(ValueError):
            gate.authorized("porchlab/frontporch", "main; touch /tmp/no", lambda _: self.fail("network called"))

    def test_missing_or_unsuccessful_publisher_cannot_authorize(self):
        for conclusion in (None, "failure", "skipped", "cancelled"):
            get = self.fixture()

            def response(path):
                data = get(path)
                if "/runs/1/" in path:
                    if conclusion is None:
                        data["jobs"] = [job for job in data["jobs"] if job["name"] != "images"]
                    else:
                        data["jobs"][-1]["conclusion"] = conclusion
                return data

            with self.subTest(conclusion=conclusion):
                if conclusion is None:
                    self.assertFalse(gate.authorized("porchlab/frontporch", SHA, response))
                else:
                    with self.assertRaises(ValueError):
                        gate.authorized("porchlab/frontporch", SHA, response)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / ".github", self.root / ".github")
        shutil.copytree(ROOT / "deploy/automation", self.root / "deploy/automation")
        self.addCleanup(self.temp.cleanup)

    def test_current_workflows(self):
        policy.check(self.root)

    def test_rejects_sensitive_workflow_mutations(self):
        file = self.root / ".github/workflows/tests.yml"
        original = file.read_text()
        for before, after in (
            ("pull_request:", "pull_request_target:"),
            ("id-token: write", "id-token: read"),
            ("environment: production", "environment: staging"),
            ("--accept-routes=false", "--accept-routes=true"),
            ("StrictHostKeyChecking=yes", "StrictHostKeyChecking=no"),
            ("needs: [tests, deployment-policy, images]", "needs: []"),
            ("cancel-in-progress: false", "cancel-in-progress: true"),
        ):
            with self.subTest(after=after):
                file.write_text(original.replace(before, after))
                with self.assertRaises(AssertionError):
                    policy.check(self.root)
        file.write_text(original)

    def test_publishing_permissions_and_guards_cannot_spread_to_pr_jobs(self):
        import copy
        import yaml

        file = self.root / ".github/workflows/tests.yml"
        original = policy.read_workflow(file)
        for mutation in ("pr-publish", "pr-write", "production", "oidc", "no-tests", "mutable-action"):
            workflow = copy.deepcopy(original)
            images = workflow["jobs"]["images"]
            if mutation == "pr-publish":
                images["if"] = "github.event_name == 'pull_request'"
            elif mutation == "pr-write":
                workflow["jobs"]["image-check"]["permissions"] = {"contents": "read", "packages": "write"}
            elif mutation == "production":
                images["environment"] = "production"
            elif mutation == "oidc":
                images["permissions"]["id-token"] = "write"
            elif mutation == "no-tests":
                images["needs"] = []
            else:
                images["steps"][0]["uses"] = "actions/checkout@main"
            with self.subTest(mutation=mutation):
                file.write_text(yaml.safe_dump(workflow))
                with self.assertRaises(AssertionError):
                    policy.check(self.root)

    def test_rejects_new_credential_job(self):
        file = self.root / ".github/workflows/other.yml"
        file.write_text('on: {pull_request: null}\npermissions: {contents: read}\njobs:\n  bad:\n    runs-on: ubuntu-latest\n    environment: production\n')
        with self.assertRaises(AssertionError):
            policy.check(self.root)

    def test_route_restriction_cannot_be_skipped_or_moved_after_ssh(self):
        import copy
        import yaml

        file = self.root / ".github/workflows/tests.yml"
        original = policy.read_workflow(file)
        for mutation in ("remove", "skip", "after-ssh", "duplicate-up-flag"):
            with self.subTest(mutation=mutation):
                workflow = copy.deepcopy(original)
                steps = workflow["jobs"]["deploy"]["steps"]
                route_step = next(step for step in steps if step["name"] == "Disable subnet route acceptance")
                if mutation == "remove":
                    steps.remove(route_step)
                elif mutation == "skip":
                    route_step["if"] = "false"
                elif mutation == "after-ssh":
                    steps.remove(route_step)
                    steps.append(route_step)
                else:
                    join_step = next(step for step in steps if step["name"] == "Join deployment network")
                    join_step["with"]["args"] = "--accept-routes=false"
                file.write_text(yaml.safe_dump(workflow))
                with self.assertRaises(AssertionError):
                    policy.check(self.root)

    def test_duplicate_yaml_keys_fail_closed(self):
        file = self.root / ".github/workflows/tests.yml"
        file.write_text(file.read_text() + "\npermissions: write-all\n")
        with self.assertRaises(ValueError):
                policy.check(self.root)


class HttpTests(unittest.TestCase):
    def test_redirects_never_reach_an_alternate_origin_route(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread

        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                if self.path == "/alternate-route":
                    self.send_response(200)
                else:
                    self.send_response(int(self.path.lstrip("/")))
                    self.send_header("Location", "/alternate-route")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=lambda: server.serve_forever(poll_interval=0.01))
            worker.start()
            try:
                for code in (301, 302, 303, 307, 308):
                    with self.subTest(code=code):
                        observed, _ = http.status(f"http://127.0.0.1:{server.server_port}/{code}")
                        self.assertEqual(observed, code)
                self.assertNotIn("/alternate-route", requests)
            finally:
                server.shutdown()
                worker.join(timeout=5)

    def test_public_routes_and_headers(self):
        from unittest.mock import patch
        calls = []

        def response(url, headers):
            calls.append((url, headers))
            return (404 if "/admin" in url else 200), {"Cache-Control": "private, no-store"}

        with patch.object(http, "status", response):
            http.verify("parents.example.com")
        self.assertEqual(len(calls), 5)
        self.assertTrue(all(url.startswith("http://public-ingress:8080/") for url, _ in calls))
        self.assertTrue(all(headers == {"Host": "parents.example.com", "X-Forwarded-Proto": "https"} for _, headers in calls))

    def test_public_admin_exposure_and_html_caching_fail(self):
        from unittest.mock import patch
        for headers in ({"Cache-Control": "private, no-store"}, {"Cache-Control": "public"}):
            with patch.object(http, "status", return_value=(200, headers)):
                with self.assertRaises(RuntimeError):
                    http.verify("parents.example.com")


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        (self.root / "backup").mkdir()
        shutil.copy(ROOT / "deploy/automation/receive.sh", self.root / "receive.sh")
        self.calls = self.root / "calls"
        docker = self.root / "docker"
        # Fake only external tools, exercising the actual host shell control flow.
        docker.write_text('''#!/bin/sh
printf '%s\\n' "$*" >> "$(dirname "$0")/calls"
if [ -f "$(dirname "$0")/fail" ]; then
  pattern=$(cat "$(dirname "$0")/fail")
  case "$*" in *"$pattern"*) exit 1;; esac
fi
case "$*" in
  *'org.opencontainers.image.revision'*)
    if [ -f "$(dirname "$0")/wrong-revision" ]; then echo incorrect; else echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; fi;;
  *'org.opencontainers.image.source'*)
    if [ -f "$(dirname "$0")/wrong-source" ]; then echo incorrect; else echo https://github.com/porchlab/frontporch; fi;;
  *'verify_revision.py'*)
    if [ -f "$(dirname "$0")/superseded" ]; then
      test ! -f "$(dirname "$0")/authorized-once" || exit 1
      touch "$(dirname "$0")/authorized-once"
    fi;;
  *'remote get-url origin'*) echo git@github.com:porchlab/frontporch.git;;
  *'branch --show-current'*) echo main;;
  *'status --porcelain'*) test ! -f "$(dirname "$0")/dirty" || echo ' M compose.yaml';;
  *'rev-parse FETCH_HEAD'*) echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa;;
  *'rev-parse HEAD'*) echo bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb;;
  *'pg_dump'*) echo archive;;
  *'ps -q wireguard'*) echo wireguard-container;;
  *'ps -q phone-profiles'*) echo profile-container;;
  *'ps --all -q call-log'*) echo call-log-container;;
  *'ps --all -q'*|*'ps -q db'*) echo container;;
  *'.State.Status'*) echo running;;
  *'.State.Health.Status'*)
    if [ -f "$(dirname "$0")/fail-completion" ]; then
      rm "$(dirname "$0")/state/stage"
      mkdir "$(dirname "$0")/state/stage"
    fi
    case "$*" in
      *call-log-container*)
        if [ -f "$(dirname "$0")/call-log-unhealthy" ]; then echo unhealthy; exit 0; fi;;
      *wireguard-container*)
        if [ -f "$(dirname "$0")/vpn-unhealthy" ]; then echo unhealthy; exit 0; fi;;
    esac
    echo healthy;;
esac
exit 0
''')
        docker.chmod(0o700)
        values = {"DOCKER": docker, "CHECKOUT": self.root, "STATE_DIR": self.state,
                  "BACKUP_DIR": self.root / "backup", "SSH_DIR": self.root,
                  "ORIGIN": "git@github.com:porchlab/frontporch.git", "PROJECT": "frontporch",
                  "REPOSITORY": "porchlab/frontporch", "PYTHON_IMAGE": "python-pinned", "GIT_IMAGE": "git-pinned"}
        import shlex
        (self.root / "config.sh").write_text("\n".join(f"{key}={shlex.quote(str(value))}" for key, value in values.items()))
        (self.state / "enabled").touch()

    def run_receiver(self, command=REQUEST):
        return subprocess.run(["sh", str(self.root / "receive.sh"), command], capture_output=True, text=True, timeout=10)

    def test_arbitrary_commands_and_short_sha_never_reach_docker(self):
        for command in ("", "main", "a" * 39, "a" * 41, SHA + "; id", SHA + "\nwhoami", "-h"):
            self.assertNotEqual(self.run_receiver(command).returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_lock_and_disabled_state_block_execution(self):
        (self.state / "lock").mkdir()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        (self.state / "lock").rmdir()
        (self.state / "enabled").unlink()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_malformed_digests_and_extra_inputs_never_reach_docker(self):
        for command in (SHA, REQUEST + " extra", REQUEST.replace(" ", "\n", 1),
                        REQUEST.replace(" ", "  ", 1),
                        f"{'a' * 39} {WEB_DIGEST} {ASTERISK_DIGEST}",
                        f"{SHA.upper()} {WEB_DIGEST} {ASTERISK_DIGEST}",
                        f"{SHA} latest {ASTERISK_DIGEST}",
                        f"{SHA} ghcr.io/attacker/image@{WEB_DIGEST} {ASTERISK_DIGEST}",
                        f"{SHA} {WEB_DIGEST[:-1]} {ASTERISK_DIGEST}",
                        f"{SHA} {WEB_DIGEST.upper()} {ASTERISK_DIGEST}",
                        f"{SHA} {WEB_DIGEST} {ASTERISK_DIGEST[:-1]}",
                        f"{SHA} {WEB_DIGEST} $(id)"):
            with self.subTest(command=command):
                self.assertNotEqual(self.run_receiver(command).returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_dirty_checkout_is_preserved(self):
        (self.root / "dirty").touch()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertNotIn("merge --ff-only", self.calls.read_text())
        self.assertFalse((self.state / "failed").exists())

    def test_failure_stops_later_stages_and_requires_recovery(self):
        for failure, forbidden in (("pull web", "pg_dump"), ("pg_dump", "--force-recreate"),
                                   ("--wait-timeout", "render_asterisk_config"),
                                   ("render_asterisk_config", "verify_http.py")):
            with self.subTest(failure=failure):
                (self.root / "fail").write_text(failure)
                self.calls.unlink(missing_ok=True)
                (self.state / "failed").unlink(missing_ok=True)
                self.assertNotEqual(self.run_receiver().returncode, 0)
                calls = self.calls.read_text()
                self.assertNotIn(forbidden, calls)
                self.assertTrue((self.state / "failed").exists())
                self.assertFalse((self.state / "lock").exists())
                self.assertNotEqual(self.run_receiver().returncode, 0)
                self.assertEqual(self.calls.read_text(), calls)

    def test_success_order_and_no_database_restart(self):
        result = self.run_receiver()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        stages = ["verify_revision.py", "merge --ff-only", "pull web", "org.opencontainers.image.revision", "pg_dump", "--wait-timeout", "--force-recreate portal", "render_asterisk_config", "verify_http.py"]
        self.assertEqual(sorted(calls.index(stage) for stage in stages), [calls.index(stage) for stage in stages])
        self.assertNotIn("up -d db", calls)
        self.assertNotIn("--force-recreate asterisk", calls)
        self.assertNotIn("build web", calls)
        startups = [line for line in calls.splitlines() if " up -d " in line]
        self.assertEqual(len(startups), 4)
        self.assertTrue(all("--no-build --pull never --no-deps" in line for line in startups))
        self.assertTrue(all("compose.registry.yaml" in line for line in startups))
        self.assertEqual((self.state / "target-images.env").read_text(),
                         (self.state / "deployed-images.env").read_text())
        self.assertEqual((self.state / "deployed-images.env").read_text(),
                         f"FRONTPORCH_WEB_IMAGE=ghcr.io/porchlab/frontporch@{WEB_DIGEST}\n"
                         f"FRONTPORCH_ASTERISK_IMAGE=ghcr.io/porchlab/frontporch-asterisk@{ASTERISK_DIGEST}\n")
        self.assertEqual((self.state / "deployed-revision").read_text().strip(), SHA)
        self.assertFalse((self.state / "failed").exists())
        self.assertFalse((self.state / "lock").exists())
        self.assertNotIn("compose.wireguard", calls)
        self.assertNotIn("vpn-reconciler", calls)

    def enable_call_log(self, value="1"):
        with (self.root / "config.sh").open("a") as stream:
            stream.write(f"\nCALL_LOG_ENABLED={value}\n")

    def test_invalid_call_log_setting_is_rejected_before_docker(self):
        self.enable_call_log("unexpected")
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_call_log_in_all_host_modes_uses_verified_image_and_waits_for_pbx(self):
        self.enable_call_log()
        for mode in ("base", "vpn", "enrollment"):
            if mode == "vpn":
                self.enable_vpn()
            if mode == "enrollment":
                with (self.root / "config.sh").open("a") as stream:
                    stream.write("\nWP816_ENROLLMENT_ENABLED=1\n")
            self.calls.unlink(missing_ok=True)
            result = self.run_receiver()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = self.calls.read_text()
            stages = ["pull call-log", "org.opencontainers.image.revision", "pg_dump",
                      "--wait-timeout 180 web", "render_asterisk_config",
                      "--wait-timeout 180 call-log", "check_call_log_worker"]
            self.assertEqual(sorted(calls.index(stage) for stage in stages), [calls.index(stage) for stage in stages])
            startups = [line for line in calls.splitlines() if " up -d " in line]
            self.assertTrue(all("compose.call-log.yaml" in line and "compose.call-log.registry.yaml" in line for line in startups))
            self.assertTrue(all("--no-build --pull never --no-deps" in line for line in startups))
            self.assertNotIn("up -d db", calls)

    def test_call_log_failures_keep_recovery_latch(self):
        self.enable_call_log()
        for failure, forbidden in (("pull call-log", "pg_dump"),
                                   ("--wait-timeout 180 call-log", "verify_http.py"),
                                   ("check_call_log_worker", None)):
            (self.root / "fail").write_text(failure)
            self.calls.unlink(missing_ok=True)
            (self.state / "failed").unlink(missing_ok=True)
            self.assertNotEqual(self.run_receiver().returncode, 0)
            if forbidden:
                self.assertNotIn(forbidden, self.calls.read_text())
            self.assertTrue((self.state / "failed").exists())
            self.assertFalse((self.state / "deployed-revision").exists())

    def test_call_log_unhealthy_cannot_mark_deployment_complete(self):
        self.enable_call_log()
        (self.root / "call-log-unhealthy").touch()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertTrue((self.state / "failed").exists())
        self.assertFalse((self.state / "deployed-revision").exists())

    def enable_vpn(self, value="1"):
        with (self.root / "config.sh").open("a") as stream:
            stream.write(f"\nWP816_VPN_ENABLED={value}\n")

    def test_invalid_host_vpn_flag_is_rejected_before_docker(self):
        self.enable_vpn("unexpected")
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_opt_in_vpn_uses_verified_images_and_waits_for_web_and_pbx_configuration(self):
        self.enable_vpn()
        result = self.run_receiver()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        stages = ["pull vpn-reconciler wireguard", "org.opencontainers.image.revision", "pg_dump",
                  "--wait-timeout 180 web", "render_asterisk_config", "--no-deps vpn-reconciler",
                  "--wait-timeout 60 wireguard", "verify_http.py"]
        self.assertEqual(sorted(calls.index(stage) for stage in stages), [calls.index(stage) for stage in stages])
        startups = [line for line in calls.splitlines() if " up -d " in line]
        self.assertEqual(len(startups), 6)
        self.assertTrue(all("compose.wireguard.registry.yaml --profile wp816" in line for line in startups))
        self.assertTrue(all("--no-build --pull never --no-deps" in line for line in startups))
        self.assertNotIn("up -d db", calls)

    def test_enrollment_requires_vpn_and_checked_release_before_start(self):
        with (self.root / "config.sh").open("a") as stream:
            stream.write("\nWP816_ENROLLMENT_ENABLED=1\n")
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertFalse(self.calls.exists())
        self.enable_vpn()
        result = self.run_receiver()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        stages = ["pull phone-provisioner phone-profiles", "org.opencontainers.image.revision", "pg_dump",
            "--wait-timeout 180 web", "render_asterisk_config", "--wait-timeout 60 wireguard",
            "--wait-timeout 60 phone-profiles", "--wait-timeout 180 phone-provisioner", "verify_http.py"]
        self.assertEqual(sorted(calls.index(stage) for stage in stages), [calls.index(stage) for stage in stages])
        startups = [line for line in calls.splitlines() if " up -d " in line]
        self.assertTrue(all("compose.provisioning.registry.yaml --profile wp816" in line for line in startups))

    def test_provisioner_failure_preserves_recovery_latch(self):
        self.enable_vpn()
        with (self.root / "config.sh").open("a") as stream:
            stream.write("\nWP816_ENROLLMENT_ENABLED=1\n")
        (self.root / "fail").write_text("--wait-timeout 180 phone-provisioner")
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertTrue((self.state / "failed").exists())
        self.assertFalse((self.state / "deployed-revision").exists())

    def test_vpn_pull_and_start_failures_keep_the_recovery_latch(self):
        self.enable_vpn()
        for failure, forbidden in (("pull vpn-reconciler", "pg_dump"),
                                   ("--no-deps vpn-reconciler", "--wait-timeout 60 wireguard"),
                                   ("--wait-timeout 60 wireguard", "verify_http.py")):
            with self.subTest(failure=failure):
                (self.root / "fail").write_text(failure)
                self.calls.unlink(missing_ok=True)
                (self.state / "failed").unlink(missing_ok=True)
                self.assertNotEqual(self.run_receiver().returncode, 0)
                self.assertNotIn(forbidden, self.calls.read_text())
                self.assertTrue((self.state / "failed").exists())
                self.assertFalse((self.state / "lock").exists())

    def test_unhealthy_vpn_cannot_mark_deployment_complete(self):
        self.enable_vpn()
        (self.root / "vpn-unhealthy").touch()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertTrue((self.state / "failed").exists())
        self.assertFalse((self.state / "deployed-revision").exists())

    def test_wrong_image_revision_or_source_cannot_migrate_or_replace_services(self):
        for marker in ("wrong-revision", "wrong-source"):
            with self.subTest(marker=marker):
                (self.root / marker).touch()
                self.calls.unlink(missing_ok=True)
                (self.state / "failed").unlink(missing_ok=True)
                self.assertNotEqual(self.run_receiver().returncode, 0)
                calls = self.calls.read_text()
                self.assertNotIn("pg_dump", calls)
                self.assertNotIn(" up -d ", calls)
                self.assertTrue((self.state / "failed").exists())
                (self.root / marker).unlink()

    def test_superseded_during_pull_does_not_migrate_or_restart(self):
        (self.root / "superseded").touch()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        calls = self.calls.read_text()
        self.assertIn("pull web", calls)
        self.assertNotIn("pg_dump", calls)
        self.assertNotIn(" up -d ", calls)
        self.assertTrue((self.state / "failed").exists())

    def test_previous_image_references_are_preserved_for_operator_recovery(self):
        previous = "previous validated image references\n"
        (self.state / "deployed-images.env").write_text(previous)
        self.assertEqual(self.run_receiver().returncode, 0)
        self.assertEqual((self.state / "previous-images.env").read_text(), previous)

    def test_failed_completion_write_preserves_recovery_latch(self):
        (self.root / "fail-completion").touch()
        result = self.run_receiver()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.state / "failed").read_text().strip(), SHA)
        self.assertFalse((self.state / "lock").exists())
        calls = self.calls.read_text()
        self.assertNotEqual(self.run_receiver().returncode, 0)
        self.assertEqual(self.calls.read_text(), calls)
