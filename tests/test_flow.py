import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakes import ACK, FakeBackend, ack, make_app, supervised_config  # noqa: E402
from supv import backup as backup_mod  # noqa: E402
from supv.errors import DeviceError, ErrorCode  # noqa: E402
from supv.settings import Settings  # noqa: E402


def mdm_profile_bytes(server="https://mdm.example.com/mdm"):
    return plistlib.dumps(
        {
            "PayloadType": "Configuration",
            "PayloadIdentifier": "com.example.mdm.enroll",
            "PayloadUUID": "11111111-1111-1111-1111-111111111111",
            "PayloadVersion": 1,
            "PayloadDisplayName": "Example MDM Enrollment",
            "PayloadContent": [
                {
                    "PayloadType": "com.apple.mdm",
                    "PayloadIdentifier": "com.example.mdm",
                    "PayloadUUID": "22222222-2222-2222-2222-222222222222",
                    "PayloadVersion": 1,
                    "ServerURL": server,
                    "CheckInURL": "https://mdm.example.com/checkin",
                    "Topic": "com.apple.mgmt.External.example",
                }
            ],
        }
    )


class FlowTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def paths(self):
        from supv.settings import Paths

        return Paths.for_home(Path(self.tmp.name))

    def make_identity(self):
        p = self.paths()
        p.data_dir.mkdir(parents=True, exist_ok=True)
        p.identity_path.write_text("pem", encoding="utf-8")


class CheckTests(FlowTestCase):
    def test_check_ready_device(self):
        ctx = make_app(Path(self.tmp.name))
        code = ctx.app.check()
        out = ctx.output()
        self.assertEqual(code, 0)
        self.assertIn('OK: Found iPhone "Andrew\'s iPhone" (model iPhone12,8), iOS 27.2', out)
        self.assertIn("OK: This Mac is trusted by the iPhone.", out)
        self.assertIn("OK: The iPhone is unlocked.", out)
        self.assertIn("OK: iOS 27.2 is supported.", out)
        self.assertIn("OK: Supervision is OFF.", out)
        self.assertIn("RESULT: SUCCESS. The iPhone is ready.", out)
        self.assertIn("python3 supervisor.py prepare", out)
        self.assertNotIn("\x1b", out)

    def test_check_not_trusted(self):
        ctx = make_app(Path(self.tmp.name), FakeBackend(paired=False))
        code = ctx.app.check()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: This Mac is not trusted by the iPhone yet.", out)
        self.assertIn("python3 supervisor.py pair", out)
        self.assertIn("RESULT: FAILED.", out)

    def test_check_locked_device(self):
        ctx = make_app(Path(self.tmp.name), FakeBackend(locked=True))
        code = ctx.app.check()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: The iPhone is locked with its passcode.", out)
        self.assertIn("never asks for your passcode on the Mac", out)

    def test_check_refuses_ios_28(self):
        ctx = make_app(Path(self.tmp.name), FakeBackend(product_version="28.1"))
        code = ctx.app.check()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("iOS 28.1 is not supported", out)
        self.assertIn("RESULT: FAILED.", out)

    def test_check_rejects_ios_26(self):
        ctx = make_app(Path(self.tmp.name), FakeBackend(product_version="26.4"))
        code = ctx.app.check()
        self.assertEqual(code, 1)
        self.assertIn("iOS 26.4 is not supported by this tool", ctx.output())

    def test_check_no_device(self):
        backend = FakeBackend()
        backend.info_error = DeviceError(ErrorCode.NOT_CONNECTED, "no device")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.check()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: Could not read the iPhone:", out)
        self.assertIn("RESULT: FAILED. No iPhone could be read over USB.", out)

    def test_check_writes_the_log_file(self):
        ctx = make_app(Path(self.tmp.name))
        ctx.app.check()
        ctx.reporter.close()
        logged = (ctx.paths.logs_dir / "test.log").read_text(encoding="utf-8")
        self.assertEqual(logged, ctx.output())


class PrepareTests(FlowTestCase):
    def test_safety_question_refusal_changes_nothing(self):
        ctx = make_app(Path(self.tmp.name), yes=False, answers=["no"])
        code = ctx.app.prepare()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("Turn off Find My", out)
        self.assertIn("Make a full backup", out)
        self.assertIn("never asks for your Apple ID password", out)
        self.assertIn("RESULT: REFUSED. Stopped before changing anything. Nothing was changed on the iPhone.", out)
        self.assertEqual(ctx.backend.calls, [])
        self.assertEqual(list(ctx.paths.logs_dir.glob("backup-*")), [])

    def test_prepare_full_flow(self):
        backend = FakeBackend()
        backend.restore_lines = ["Reading Info.plist from backup.", "[==== ] 10% ...", "Restore Successful."]
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertIn("OK: The small backup is ready at:", out)
        self.assertIn("TOOL: Reading Info.plist from backup.", out)
        self.assertIn("TOOL: Restore Successful.", out)
        self.assertNotIn("[==== ] 10%", out)
        self.assertIn("OK: Restore finished. The iPhone will restart now.", out)
        self.assertIn("RESULT: SUCCESS. The small backup was restored without system files.", out)
        self.assertIn("do NOT tap Continue yet", out)
        self.assertIn("python3 supervisor.py supervise", out)
        self.assertEqual(len(backend.restores), 1)
        backup_root, udid = backend.restores[0]
        self.assertEqual(udid, "00008101-TESTUDID")
        self.assertEqual(backup_root.parent, ctx.paths.logs_dir)
        self.assertEqual(backup_mod.verify_backup(backup_root, udid), [])
        details = plistlib.loads(
            (backup_root / udid / backup_mod.backup_file_id(backup_mod.DOMAIN, backup_mod.DETAILS_REL_PATH)[:2]
             / backup_mod.backup_file_id(backup_mod.DOMAIN, backup_mod.DETAILS_REL_PATH)).read_bytes()
        )
        self.assertIs(details["IsSupervised"], True)
        self.assertEqual(details["OrganizationName"], "Andrew")

    def test_prepare_yes_skips_the_safety_question(self):
        ctx = make_app(Path(self.tmp.name), yes=True)
        code = ctx.app.prepare()
        self.assertEqual(code, 0)
        self.assertIn("You passed --yes.", ctx.output())

    def test_prepare_pairs_when_not_trusted(self):
        backend = FakeBackend(paired=False)
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        self.assertEqual(code, 0, ctx.output())
        self.assertEqual(backend.pair_calls, 1)
        self.assertEqual(len(backend.restores), 1)
        self.assertIn("tap Trust, then type your passcode on the iPhone", ctx.output())

    def test_prepare_pair_failure_stops(self):
        backend = FakeBackend(paired=False)
        backend.pair_script = [DeviceError(ErrorCode.PAIR_TIMEOUT, "no answer")]
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        self.assertEqual(code, 1)
        self.assertEqual(backend.restores, [])
        self.assertIn("ERROR: Pairing failed:", ctx.output())
        self.assertIn("RESULT: FAILED. The iPhone is not paired.", ctx.output())

    def test_prepare_refuses_locked_device(self):
        backend = FakeBackend(locked=True)
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertEqual(backend.restores, [])
        self.assertIn("ERROR: The iPhone is locked with its passcode.", out)
        self.assertIn("Type your passcode on the iPhone to unlock it", out)
        self.assertIn("RESULT: REFUSED. Nothing was changed. Unlock the iPhone first.", out)

    def test_prepare_refuses_unsupported_ios(self):
        backend = FakeBackend(product_version="28.0")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        self.assertEqual(code, 1)
        self.assertEqual(backend.restores, [])
        self.assertIn("RESULT: REFUSED.", ctx.output())

    def test_prepare_is_not_needed_when_already_supervised(self):
        backend = FakeBackend()
        backend.cloud_config = supervised_config()
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        out = ctx.output()
        self.assertEqual(code, 0)
        self.assertEqual(backend.restores, [])
        self.assertIn("OK: Supervision is ON already.", out)
        self.assertIn("RESULT: SUCCESS. The iPhone is already supervised. prepare is not needed. Nothing was changed.", out)

    def test_prepare_restore_failure_reports_exact_error(self):
        backend = FakeBackend()
        backend.restore_error = DeviceError(ErrorCode.RESTORE_FAILED, "Restore Failed (Error Code 5).")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.prepare()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: The restore failed: Restore Failed (Error Code 5).", out)
        self.assertIn("RESULT: FAILED. The restore did not finish.", out)
        self.assertNotIn("RESULT: SUCCESS", out)


class SuperviseTests(FlowTestCase):
    def test_supervise_success(self):
        ctx = make_app(Path(self.tmp.name))
        code = ctx.app.supervise()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertEqual(ctx.backend.identity_calls, [(ctx.paths.identity_path, "Andrew")])
        sent = ctx.backend.sent_configs[0]
        self.assertIs(sent["IsSupervised"], True)
        self.assertEqual(sent["SupervisorHostCertificates"], [b"CERT-DER"])
        self.assertEqual(sent["OrganizationName"], "Andrew")
        self.assertIn("IsSupervised=true", out)
        self.assertIn("RESULT: SUCCESS. Supervision is ON.", out)
        self.assertIn("tap Continue", out)
        self.assertIn("turn Find My back on", out)
        self.assertIn("python3 supervisor.py enroll --server", out)

    def test_supervise_retries_until_service_ready(self):
        backend = FakeBackend()
        backend.get_script = [
            DeviceError(ErrorCode.NOT_CONNECTED, "still restarting"),
            DeviceError(ErrorCode.NOT_CONNECTED, "still restarting"),
        ]
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.supervise()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertEqual(ctx.clock.sleeps, [1.0, 1.5])
        self.assertIn("STEP 3: Trying the supervision request again (attempt 3).", out)
        self.assertIn("WARNING: Not ready yet:", out)
        self.assertIn("still restarting", out)
        self.assertIn("RESULT: SUCCESS. Supervision is ON. Finished in 3 attempt(s).", out)

    def test_supervise_pairs_again_after_restart(self):
        backend = FakeBackend(paired=False)
        backend.get_script = [DeviceError(ErrorCode.NOT_PAIRED, "not paired")]
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.supervise()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertEqual(backend.pair_calls, 1)
        self.assertEqual(ctx.clock.sleeps, [])
        self.assertIn("tap Trust, then type your passcode on the iPhone", out)
        self.assertIn("OK: Pairing finished.", out)
        self.assertIn("RESULT: SUCCESS.", out)

    def test_supervise_timeout(self):
        backend = FakeBackend()
        backend.always["get"] = DeviceError(ErrorCode.NOT_CONNECTED, "no device")
        ctx = make_app(Path(self.tmp.name), backend, timeout_seconds=4.0)
        code = ctx.app.supervise()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("RESULT: FAILED. Gave up after", out)
        self.assertIn("Then run this command again: python3 supervisor.py supervise", out)
        self.assertNotEqual(ctx.clock.sleeps, [])

    def test_supervise_no_device(self):
        backend = FakeBackend()
        backend.info_error = DeviceError(ErrorCode.NOT_CONNECTED, "no device")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.supervise()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("RESULT: FAILED. No iPhone could be read over USB.", out)
        self.assertIn("run supervise again", out)

    def test_supervise_refuses_ios_28(self):
        backend = FakeBackend(product_version="28.0")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.supervise()
        self.assertEqual(code, 1)
        self.assertEqual(backend.sent_configs, [])
        self.assertIn("RESULT: REFUSED.", ctx.output())

    def test_supervise_identity_failure(self):
        backend = FakeBackend()
        backend.identity_error = DeviceError(ErrorCode.DEVICE_ERROR, "keychain said no")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.supervise()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertEqual(backend.sent_configs, [])
        self.assertIn("ERROR: Could not prepare the supervisor identity: keychain said no", out)

    def test_supervise_safety_refusal(self):
        ctx = make_app(Path(self.tmp.name), yes=False, answers=[""])
        code = ctx.app.supervise()
        self.assertEqual(code, 1)
        self.assertEqual(ctx.backend.calls, [])
        self.assertIn("RESULT: REFUSED.", ctx.output())


class StatusTests(FlowTestCase):
    def test_status_supervised_with_profiles(self):
        backend = FakeBackend()
        backend.cloud_config = supervised_config("Andrew")
        backend.profile_list = {
            "Status": "Acknowledged",
            "ProfileMetadata": {"com.example.mdm.enroll": {"PayloadDisplayName": "Example MDM Enrollment"}},
        }
        self.make_identity()
        ctx = make_app(
            Path(self.tmp.name),
            backend,
            server_url="https://mdm.example.com/enroll",
        )
        code = ctx.app.status()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertIn("OK: Supervision: ON. Organization: Andrew.", out)
        self.assertIn("OK: 1 configuration profile(s) installed: Example MDM Enrollment", out)
        self.assertIn("OK: Saved MDM server URL: https://mdm.example.com/enroll", out)
        self.assertIn("Supervisor identity: present", out)
        self.assertIn("RESULT: SUCCESS.", out)

    def test_status_not_supervised(self):
        ctx = make_app(Path(self.tmp.name))
        code = ctx.app.status()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertIn("OK: Supervision: OFF.", out)
        self.assertIn("OK: No configuration profiles are installed.", out)
        self.assertIn("WARNING: No MDM server URL is saved yet.", out)
        self.assertIn("python3 supervisor.py prepare", out)

    def test_status_locked_device(self):
        ctx = make_app(Path(self.tmp.name), FakeBackend(locked=True))
        code = ctx.app.status()
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("RESULT: FAILED.", out)
        self.assertIn("ERROR: The iPhone is locked", out)


class PairTests(FlowTestCase):
    def test_pair_when_untrusted(self):
        backend = FakeBackend(paired=False)
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.pair()
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertEqual(backend.pair_calls, 1)
        self.assertIn("tap Trust, then type your passcode on the iPhone", out)
        self.assertIn("RESULT: SUCCESS. The iPhone trusts this Mac now.", out)

    def test_pair_when_already_trusted(self):
        ctx = make_app(Path(self.tmp.name))
        code = ctx.app.pair()
        self.assertEqual(code, 0)
        self.assertEqual(ctx.backend.pair_calls, 0)
        self.assertIn("Nothing to do. No change was made.", ctx.output())


class EnrollTests(FlowTestCase):
    def make_ready(self):
        self.make_identity()
        backend = FakeBackend()
        backend.cloud_config = supervised_config()
        return backend

    def test_enroll_without_url_writes_placeholder_and_returns_not_ready(self):
        ctx = make_app(Path(self.tmp.name))
        code = ctx.app.enroll()
        out = ctx.output()
        self.assertEqual(code, 2)
        self.assertIn("TODO: No MDM server URL is saved yet.", out)
        self.assertIn("RESULT: NOT READY.", out)
        placeholder = ctx.paths.logs_dir / "mdm-enrollment-TODO.txt"
        self.assertTrue(placeholder.is_file())
        text = placeholder.read_text(encoding="utf-8")
        self.assertIn("MDM enrollment placeholder", text)
        self.assertIn("TODO", text)
        self.assertIn("enroll --server", text)
        self.assertEqual(ctx.backend.installed, [])
        self.assertFalse(ctx.paths.settings_path.exists())

    def test_enroll_with_server_downloads_and_installs(self):
        backend = self.make_ready()
        profile = mdm_profile_bytes()
        fetched = []

        def fetch(url):
            fetched.append(url)
            return profile

        ctx = make_app(Path(self.tmp.name), backend, fetch_profile=fetch)
        code = ctx.app.enroll(server="https://mdm.example.com/enroll")
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertEqual(fetched, ["https://mdm.example.com/enroll"])
        self.assertEqual(ctx.settings.server_url, "https://mdm.example.com/enroll")
        self.assertEqual(Settings.load(ctx.paths.settings_path).server_url, "https://mdm.example.com/enroll")
        self.assertIn("OK: Saved MDM server URL: https://mdm.example.com/enroll", out)
        self.assertIn('OK: Valid MDM profile: "Example MDM Enrollment". MDM ServerURL: https://mdm.example.com/mdm.', out)
        profile_path = ctx.paths.logs_dir / "mdm-enrollment.mobileconfig"
        self.assertEqual(profile_path.read_bytes(), profile)
        self.assertEqual(backend.installed, [(profile_path, ctx.paths.identity_path)])
        self.assertIn("RESULT: SUCCESS. MDM enrollment profile installed.", out)

    def test_enroll_uses_saved_url(self):
        backend = self.make_ready()
        fetched = []
        ctx = make_app(
            Path(self.tmp.name),
            backend,
            server_url="https://saved.example.com/enroll",
            fetch_profile=lambda url: (fetched.append(url), mdm_profile_bytes())[1],
        )
        code = ctx.app.enroll()
        self.assertEqual(code, 0, ctx.output())
        self.assertEqual(fetched, ["https://saved.example.com/enroll"])
        self.assertEqual(len(backend.installed), 1)

    def test_enroll_rejects_a_bad_server_url(self):
        ctx = make_app(Path(self.tmp.name), self.make_ready())
        code = ctx.app.enroll(server="http://mdm.example.com/enroll")
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: The MDM server URL must start with https://", out)
        self.assertIn("RESULT: FAILED.", out)
        self.assertFalse(ctx.paths.settings_path.exists())
        self.assertEqual(ctx.backend.installed, [])

    def test_enroll_when_server_does_not_return_a_profile(self):
        from supv.enroll import EnrollError

        backend = self.make_ready()

        def fetch(url):
            raise EnrollError("The server URL did not return an MDM enrollment profile. Ask your MDM server.")

        ctx = make_app(Path(self.tmp.name), backend, fetch_profile=fetch)
        code = ctx.app.enroll(server="https://mdm.example.com/enroll")
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: Could not get the enrollment profile: The server URL did not return an MDM enrollment profile.", out)
        self.assertIn("RESULT: FAILED. No enrollment profile was installed.", out)
        placeholder = ctx.paths.logs_dir / "mdm-enrollment-TODO.txt"
        self.assertTrue(placeholder.is_file())
        self.assertIn("https://mdm.example.com/enroll", placeholder.read_text(encoding="utf-8"))
        self.assertEqual(backend.installed, [])
        self.assertEqual(ctx.settings.server_url, "https://mdm.example.com/enroll")

    def test_enroll_with_profile_file(self):
        backend = self.make_ready()
        profile_file = Path(self.tmp.name) / "enrollment.mobileconfig"
        profile_file.write_bytes(mdm_profile_bytes("https://mdm.example.com/other"))
        ctx = make_app(Path(self.tmp.name), backend, fetch_profile=lambda url: self.fail("must not download"))
        code = ctx.app.enroll(profile_file=str(profile_file))
        out = ctx.output()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(backend.installed), 1)
        self.assertIn("MDM ServerURL: https://mdm.example.com/other", out)

    def test_enroll_with_a_file_that_is_not_an_mdm_profile(self):
        backend = self.make_ready()
        profile_file = Path(self.tmp.name) / "not-a-profile.mobileconfig"
        profile_file.write_bytes(b"hello")
        ctx = make_app(Path(self.tmp.name), backend)
        code = ctx.app.enroll(profile_file=str(profile_file))
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: The file is not a valid configuration profile", out)
        self.assertIn("RESULT: FAILED.", out)
        self.assertEqual(backend.installed, [])

    def test_enroll_install_failure_gives_manual_steps_and_exact_error(self):
        backend = self.make_ready()
        backend.install_error = DeviceError(ErrorCode.SERVICE_FAILED, "profile install rejected: ErrorDomain(42)")
        ctx = make_app(Path(self.tmp.name), backend, fetch_profile=lambda url: mdm_profile_bytes())
        code = ctx.app.enroll(server="https://mdm.example.com/enroll")
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: Install failed: profile install rejected: ErrorDomain(42)", out)
        self.assertIn("NEXT: To install the profile by hand, send the file to the iPhone with AirDrop", out)
        self.assertIn("mdm-enrollment.mobileconfig", out)
        self.assertIn("RESULT: ACTION NEEDED. The profile is saved but was not installed.", out)
        self.assertEqual(ctx.settings.server_url, "https://mdm.example.com/enroll")

    def test_enroll_refuses_when_not_supervised(self):
        self.make_identity()
        backend = FakeBackend()
        ctx = make_app(Path(self.tmp.name), backend, fetch_profile=lambda url: mdm_profile_bytes())
        code = ctx.app.enroll(server="https://mdm.example.com/enroll")
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: The iPhone is not supervised yet.", out)
        self.assertIn("RESULT: ACTION NEEDED.", out)
        self.assertEqual(backend.installed, [])

    def test_enroll_when_device_is_locked(self):
        self.make_identity()
        backend = FakeBackend(locked=True)
        backend.cloud_config = supervised_config()
        ctx = make_app(Path(self.tmp.name), backend, fetch_profile=lambda url: mdm_profile_bytes())
        code = ctx.app.enroll(server="https://mdm.example.com/enroll")
        out = ctx.output()
        self.assertEqual(code, 1)
        self.assertIn("ERROR: The iPhone is locked with its passcode", out)
        self.assertEqual(backend.installed, [])
        self.assertIn("RESULT: ACTION NEEDED.", out)


if __name__ == "__main__":
    unittest.main()
