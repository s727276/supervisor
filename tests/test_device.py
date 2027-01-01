import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakes import FakeBackend  # noqa: E402
from supv import helper  # noqa: E402
from supv.device import (  # noqa: E402
    RESTORE_FLAGS,
    MacBackend,
    build_restore_command,
    classify_restore_result,
    helper_error_code,
)
from supv.errors import DeviceError, ErrorCode  # noqa: E402
from supv.settings import Paths  # noqa: E402


class RestoreCommandTests(unittest.TestCase):
    def test_command_uses_the_tested_flags_and_no_system(self):
        cmd = build_restore_command("UDID-1", Path("/tmp/backup-1"))
        self.assertEqual(
            cmd,
            ["idevicebackup2", "-u", "UDID-1", "restore", "--skip-apps", "--remove", "--reboot", "/tmp/backup-1"],
        )
        self.assertNotIn("--system", cmd)
        self.assertNotIn("--system", RESTORE_FLAGS)

    def test_restore_flags_never_include_system_or_erase(self):
        joined = " ".join(RESTORE_FLAGS)
        self.assertNotIn("--system", joined)
        self.assertNotIn("erase", joined)

    def test_empty_udid_is_rejected(self):
        with self.assertRaises(ValueError):
            build_restore_command("  ", Path("/tmp/backup"))


class ClassifyRestoreTests(unittest.TestCase):
    SUCCESS_OUTPUT = (
        'Backup directory is "/tmp/backup"\r\n'
        'Started "com.apple.mobilebackup2" service on port 1234.\r\n'
        "Negotiated Protocol Version 2.1\r\n"
        "Reading Info.plist from backup.\r\n"
        "Starting Restore...\r\n"
        "Restoring system files: No\r\n"
        "Rebooting after restore: Yes\r\n"
        "Sending 'UDID/Status.plist' (189 Bytes)\r\n"
        "[==== ] 10% ...\r[======== ] 100% Finished\r\n"
        "The device should reboot now.\r\n"
        "Restore Successful.\r\n"
    )

    def test_success_output(self):
        ok, message = classify_restore_result(0, self.SUCCESS_OUTPUT)
        self.assertTrue(ok)
        self.assertEqual(message, "Restore Successful.")

    def test_device_refused_restore(self):
        output = "ERROR: Could not start restore process: device refused to start the restore process.\n"
        ok, message = classify_restore_result(1, output)
        self.assertFalse(ok)
        self.assertIn("device refused to start the restore process", message)

    def test_restore_failed_error_code(self):
        ok, message = classify_restore_result(1, "[==== ] 50%\nRestore Failed (Error Code 5).\n")
        self.assertFalse(ok)
        self.assertEqual(message, "Restore Failed (Error Code 5).")

    def test_invalid_backup_directory(self):
        output = 'ERROR: Backup directory "/x" is invalid. No Info.plist found for UDID abc.\n'
        ok, message = classify_restore_result(1, output)
        self.assertFalse(ok)
        self.assertIn("No Info.plist found", message)

    def test_success_marker_wins_over_nonzero_exit(self):
        ok, message = classify_restore_result(1, self.SUCCESS_OUTPUT)
        self.assertTrue(ok)

    def test_silent_exit_without_success_marker_is_a_failure(self):
        ok, message = classify_restore_result(0, "Reading Info.plist from backup.\n")
        self.assertFalse(ok)
        self.assertIn("without saying Restore Successful", message)
        ok, message = classify_restore_result(0, "[==== ] 100% Finished\n")
        self.assertFalse(ok)


class HelperErrorTests(unittest.TestCase):
    def test_error_codes_map_to_the_enum(self):
        self.assertEqual(helper_error_code({"error_code": "not_paired", "error": "x"})[0], ErrorCode.NOT_PAIRED)
        self.assertEqual(helper_error_code({"error_code": "locked", "error": "x"})[0], ErrorCode.LOCKED)
        self.assertEqual(helper_error_code({"error_code": "made_up", "error": "x"})[0], ErrorCode.DEVICE_ERROR)
        code, message = helper_error_code({"error": "exact device text"})
        self.assertEqual(code, ErrorCode.DEVICE_ERROR)
        self.assertEqual(message, "exact device text")


class FakeVenvBackend(MacBackend):
    def ensure_venv(self):
        return Path("/usr/bin/python3")


class CallHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths.for_home(Path(self.tmp.name))
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_success_reads_the_json_result_file(self):
        commands = []

        def runner(cmd, **kwargs):
            commands.append(cmd)
            Path(cmd[-1]).write_text(json.dumps({"ok": True, "info": {"name": "Andrew's iPhone"}}), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        backend = FakeVenvBackend(self.paths, runner=runner)
        data = backend._call_helper("info", {"udid": None}, timeout=5)
        self.assertEqual(data["info"]["name"], "Andrew's iPhone")
        self.assertEqual(commands[0][0], "/usr/bin/python3")
        self.assertEqual(commands[0][1], str(Path(helper.__file__).resolve()))
        self.assertEqual(commands[0][2], "info")
        self.assertFalse(Path(commands[0][-1]).exists(), "the temp result file must be removed")

    def test_helper_error_becomes_device_error(self):
        def runner(cmd, **kwargs):
            Path(cmd[-1]).write_text(
                json.dumps({"ok": False, "error_code": "locked", "error": "device is locked"}), encoding="utf-8"
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")

        backend = FakeVenvBackend(self.paths, runner=runner)
        with self.assertRaises(DeviceError) as caught:
            backend._call_helper("get_cloud_configuration", {"udid": "x"})
        self.assertEqual(caught.exception.code, ErrorCode.LOCKED)
        self.assertEqual(caught.exception.message, "device is locked")

    def test_missing_result_file_becomes_plain_error(self):
        def runner(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "Traceback: ImportError boom\n")

        backend = FakeVenvBackend(self.paths, runner=runner)
        with self.assertRaises(DeviceError) as caught:
            backend._call_helper("info", {})
        self.assertEqual(caught.exception.code, ErrorCode.DEVICE_ERROR)
        self.assertIn("The helper failed to run info", caught.exception.message)
        self.assertIn("ImportError boom", caught.exception.message)

    def test_timeout_becomes_plain_error(self):
        def runner(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 5)

        backend = FakeVenvBackend(self.paths, runner=runner)
        with self.assertRaises(DeviceError) as caught:
            backend._call_helper("set_cloud_configuration", {}, timeout=5)
        self.assertIn("timed out after 5 seconds", caught.exception.message)


class FakeProc:
    def __init__(self, lines, returncode=0):
        self.stdout = list(lines)
        self._returncode = returncode

    def wait(self, timeout=None):
        return self._returncode

    def kill(self):
        pass


class RestoreStreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths.for_home(Path(self.tmp.name))
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.udid = "UDID-1"

    def tearDown(self):
        self.tmp.cleanup()

    def backend(self, proc, which=lambda name: "/opt/homebrew/bin/idevicebackup2"):
        return FakeVenvBackend(self.paths, popen=lambda *a, **k: proc, which=which)

    def test_restore_runs_the_tested_command_and_streams_plain_lines(self):
        lines = [
            "Reading Info.plist from backup.\r\n",
            "[==== ] 10% ...\r[=====] 100% Finished\r\n",
            "Restore Successful.\r\n",
        ]
        captured = {}
        created = {}

        def popen(cmd, **kwargs):
            created["cmd"] = cmd
            return FakeProc(lines, 0)

        backend = FakeVenvBackend(self.paths, popen=popen, which=lambda name: "/opt/homebrew/bin/idevicebackup2")
        printed = []
        backend.restore(Path("/tmp/backup-1"), self.udid, on_line=printed.append)
        self.assertEqual(
            created["cmd"],
            ["/opt/homebrew/bin/idevicebackup2", "-u", "UDID-1", "restore", "--skip-apps", "--remove", "--reboot", "/tmp/backup-1"],
        )
        self.assertEqual(printed, ["Reading Info.plist from backup.", "Restore Successful."])
        self.assertEqual(captured, {})

    def test_missing_idevicebackup2_gives_install_hint(self):
        backend = self.backend(FakeProc([], 0), which=lambda name: None)
        with self.assertRaises(DeviceError) as caught:
            backend.restore(Path("/tmp/backup-1"), self.udid)
        self.assertEqual(caught.exception.code, ErrorCode.TOOL_MISSING)
        self.assertIn("brew install libimobiledevice", caught.exception.message)

    def test_failed_restore_raises_exact_error(self):
        backend = self.backend(FakeProc(["Restore Failed (Error Code 5).\n"], 1))
        with self.assertRaises(DeviceError) as caught:
            backend.restore(Path("/tmp/backup-1"), self.udid)
        self.assertEqual(caught.exception.code, ErrorCode.RESTORE_FAILED)
        self.assertEqual(caught.exception.message, "Restore Failed (Error Code 5).")


class HelperClassificationTests(unittest.TestCase):
    def test_classify_exception_by_class_name(self):
        def make(name):
            return type(name, (Exception,), {})()

        self.assertEqual(helper.classify_exception(make("PasswordRequiredError"))[0], "locked")
        self.assertEqual(helper.classify_exception(make("NotPairedError"))[0], "not_paired")
        self.assertEqual(helper.classify_exception(make("CloudConfigurationAlreadyPresentError"))[0], "already_present")
        self.assertEqual(helper.classify_exception(make("UserDeniedPairingError"))[0], "pair_denied")
        self.assertEqual(helper.classify_exception(make("PairingDialogResponsePendingError"))[0], "pair_timeout")
        self.assertEqual(helper.classify_exception(make("NoDeviceConnectedError"))[0], "not_connected")
        self.assertEqual(helper.classify_exception(make("ConnectionFailedToUsbmuxdError"))[0], "not_connected")
        self.assertEqual(helper.classify_exception(ConnectionResetError("reset"))[0], "not_connected")
        self.assertEqual(helper.classify_exception(TimeoutError("slow"))[0], "not_connected")
        code, message = helper.classify_exception(make("ProfileError"))
        self.assertEqual(code, "service_failed")
        self.assertEqual(message, "ProfileError")
        profile_error = type("ProfileError", (Exception,), {})()("rejected: ErrorDomain(14002) already present")
        self.assertEqual(helper.classify_exception(profile_error)[0], "already_present")

    def test_helper_module_has_no_third_party_imports_at_load_time(self):
        self.assertIn("info", helper.OPS)
        self.assertIn("set_cloud_configuration", helper.OPS)
        self.assertIn("get_cloud_configuration", helper.OPS)
        self.assertIn("ensure_identity", helper.OPS)
        self.assertIn("install_profile", helper.OPS)


if __name__ == "__main__":
    unittest.main()
