"""Command flows: check, pair, prepare, supervise, status, enroll.

All output goes through the Reporter as plain lines with a result word
(OK, ERROR, STEP, NEXT, RESULT) so VoiceOver reads each line on its own.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import enroll as enroll_mod
from .backup import build_cloud_configuration, verify_backup, write_backup
from .device import is_progress_line
from .errors import DeviceError, ErrorCode, describe_error
from .mcinstall import (
    RetryPolicy,
    configuration_is_supervised,
    parse_reply,
    supervise_with_retry,
)

SAFETY_LINES = (
    "Before this tool changes anything on the iPhone, do these things on the iPhone:",
    "1. Turn off Find My. Open Settings, tap your name, tap Find My, tap Find My iPhone, then turn it off.",
    "2. Make a full backup. Use Finder on this Mac or iCloud. Keep the backup until you know everything is fine.",
    "3. Keep the USB cable connected until this tool says it is done.",
)

NO_SECRETS_LINE = (
    "This tool never asks for your Apple ID password or your passcode on this Mac. "
    "Type them on the iPhone only."
)


def parse_ios_version(version: str) -> tuple:
    parts = []
    for piece in str(version).strip().split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if digits == "":
            break
        parts.append(int(digits))
    if not parts:
        raise ValueError(f"Cannot read an iOS version from {version!r}")
    return tuple(parts)


def check_ios_supported(version: str) -> tuple:
    """Only iOS 27.x is supported by the tested no-erase method."""
    try:
        parts = parse_ios_version(version)
    except ValueError:
        return False, f"The iOS version could not be read: {version!r}. This tool supports iOS 27.x only."
    major = parts[0]
    if major == 27:
        return True, f"iOS {version} is supported."
    if major >= 28:
        return False, f"iOS {version} is not supported. iOS 28 and later are not supported by the no-erase method."
    return False, (
        f"iOS {version} is not supported by this tool. This tool uses the iOS 27 method. "
        "Phones on iOS 26 and earlier need a different method."
    )


@dataclass
class _Identity:
    created: bool
    certificate_der: bytes


class App:
    def __init__(
        self,
        backend,
        reporter,
        settings,
        paths,
        *,
        yes: bool = False,
        input_fn: Optional[Callable[[str], str]] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        fetch_profile: Optional[Callable[[str], bytes]] = None,
        timeout_seconds: float = 180.0,
    ):
        self.backend = backend
        self.reporter = reporter
        self.settings = settings
        self.paths = paths
        self.yes = yes
        self.input_fn = input_fn or (lambda prompt: input(prompt))
        self.sleep = sleep
        self.clock = clock
        self.fetch_profile = fetch_profile or enroll_mod.fetch_enrollment_profile
        self.timeout_seconds = timeout_seconds
        self._step = 1

    # ------------------------------------------------------------------ small helpers
    def _step_no(self) -> int:
        number = self._step
        self._step += 1
        return number

    def _device_line(self, info) -> str:
        return (
            f'iPhone "{info.name or "unknown name"}" (model {info.product_type or "unknown"}), '
            f"iOS {info.product_version or 'unknown'}, build {info.build_version or 'unknown'}, "
            f"UDID {info.udid or 'unknown'}"
        )

    def _find_device(self):
        self.reporter.step(self._step_no(), "Looking for the iPhone over USB.")
        try:
            info = self.backend.info()
        except DeviceError as error:
            self.reporter.error(f"Could not read the iPhone: {describe_error(error)}")
            return None
        self.reporter.ok(f"Found {self._device_line(info)}")
        return info

    def _confirm_safety(self) -> bool:
        self.reporter.step(self._step_no(), "Safety check before any change.")
        for line in SAFETY_LINES:
            self.reporter.info(line)
        self.reporter.info(NO_SECRETS_LINE)
        if self.yes:
            self.reporter.ok("You passed --yes. The safety question is skipped. You confirm Find My is off and a backup is made.")
            return True
        try:
            answer = self.input_fn(
                "Type yes and press Enter if Find My is off and you made a full backup. Type anything else to stop: "
            )
        except EOFError:
            answer = ""
        if str(answer).strip().lower() == "yes":
            self.reporter.ok("You confirmed Find My is off and a full backup is made.")
            return True
        return False

    def _print_placeholder(self, server_url: Optional[str]) -> Path:
        placeholder_path = Path(self.paths.logs_dir) / "mdm-enrollment-TODO.txt"
        try:
            Path(self.paths.logs_dir).mkdir(parents=True, exist_ok=True)
            placeholder_path.write_text(enroll_mod.placeholder_text(server_url), encoding="utf-8")
            self.reporter.info(f"A placeholder with the steps was written to: {placeholder_path}")
        except OSError as error:
            self.reporter.error(f"Could not write the placeholder file: {error}")
        self.reporter.info("Placeholder text:")
        for line in enroll_mod.placeholder_text(server_url).splitlines():
            self.reporter.line("  " + line)
        return placeholder_path

    def _manual_profile_instructions(self, profile_path: Path) -> None:
        self.reporter.next("To install the profile by hand, send the file to the iPhone with AirDrop, or put it in iCloud Drive.")
        self.reporter.next("On the iPhone, open the file in Files, tap Install, then follow the prompts and type your passcode on the iPhone.")
        self.reporter.next(f"The profile file is at: {profile_path}")

    # ------------------------------------------------------------------ check
    def check(self) -> int:
        self.reporter.title("iPhone Supervisor: check")
        self.reporter.info(f"Log file: {self.reporter.log_path}")
        self.reporter.info("This check only reads. It does not change the iPhone.")
        info = self._find_device()
        if info is None:
            self.reporter.result_failed(
                "No iPhone could be read over USB. Connect the cable, unlock the iPhone, and tap Trust if asked. Then run check again."
            )
            return 1
        ready = True

        self.reporter.step(self._step_no(), "Checking trust between this Mac and the iPhone.")
        if info.paired:
            self.reporter.ok("This Mac is trusted by the iPhone.")
        else:
            self.reporter.error("This Mac is not trusted by the iPhone yet.")
            self.reporter.next("Run: python3 supervisor.py pair   Then tap Trust and type your passcode on the iPhone.")
            ready = False

        self.reporter.step(self._step_no(), "Checking whether the iPhone is locked.")
        if info.locked:
            self.reporter.error("The iPhone is locked with its passcode.")
            self.reporter.next("Type your passcode on the iPhone to unlock it. This tool never asks for your passcode on the Mac.")
            ready = False
        else:
            self.reporter.ok("The iPhone is unlocked.")

        self.reporter.step(self._step_no(), "Checking the iOS version.")
        supported, reason = check_ios_supported(info.product_version)
        if supported:
            self.reporter.ok(reason)
        else:
            self.reporter.error(reason)
            ready = False

        self.reporter.step(self._step_no(), "Reading the supervision state.")
        if not info.paired:
            self.reporter.error("Cannot read the supervision state because this Mac is not trusted yet.")
            ready = False
        elif info.locked:
            self.reporter.error("Cannot read the supervision state while the iPhone is locked.")
            ready = False
        else:
            try:
                reply = parse_reply(self.backend.get_cloud_configuration())
                if not reply.acknowledged:
                    raise DeviceError(ErrorCode.SERVICE_FAILED, reply.error_text())
                config = reply.cloud_configuration
                if configuration_is_supervised(config):
                    organization = config.get("OrganizationName") or "not set"
                    self.reporter.ok(f"Supervision is ON. Organization: {organization}.")
                else:
                    self.reporter.ok("Supervision is OFF.")
            except DeviceError as error:
                self.reporter.error(f"Could not read the supervision state: {describe_error(error)}")
                ready = False

        self.reporter.step(self._step_no(), "Checking the saved MDM server URL.")
        if self.settings.server_url:
            self.reporter.ok(f"Saved MDM server URL: {self.settings.server_url}")
        else:
            self.reporter.warn(
                "No MDM server URL is saved yet. Add it later with: python3 supervisor.py enroll --server https://your-mdm-server/enroll"
            )

        if ready:
            self.reporter.result_success("The iPhone is ready. Next step: python3 supervisor.py prepare")
            return 0
        self.reporter.result_failed("The iPhone is not ready yet. Fix the errors above, then run check again.")
        return 1

    # ------------------------------------------------------------------ status
    def status(self) -> int:
        self.reporter.title("iPhone Supervisor: status")
        self.reporter.info(f"Log file: {self.reporter.log_path}")
        self.reporter.info("This command only reads. It does not change the iPhone.")
        info = self._find_device()
        if info is None:
            self.reporter.result_failed("No iPhone could be read over USB.")
            return 1
        problems = []
        readable = True
        if not info.paired:
            self.reporter.error("This Mac is not trusted by the iPhone.")
            self.reporter.next("Run: python3 supervisor.py pair")
            problems.append("not trusted")
            readable = False
        if info.locked:
            self.reporter.error("The iPhone is locked with its passcode, so the status cannot be read.")
            self.reporter.next("Unlock the iPhone, then run status again.")
            problems.append("locked")
            readable = False

        supervised = False
        if readable:
            self.reporter.step(self._step_no(), "Reading the supervision state.")
            try:
                reply = parse_reply(self.backend.get_cloud_configuration())
                if not reply.acknowledged:
                    raise DeviceError(ErrorCode.SERVICE_FAILED, reply.error_text())
                config = reply.cloud_configuration
                if configuration_is_supervised(config):
                    supervised = True
                    self.reporter.ok(
                        f"Supervision: ON. Organization: {config.get('OrganizationName') or 'not set'}."
                    )
                else:
                    self.reporter.ok("Supervision: OFF.")
            except DeviceError as error:
                self.reporter.error(f"Could not read the supervision state: {describe_error(error)}")
                problems.append("supervision unreadable")

            self.reporter.step(self._step_no(), "Reading installed configuration profiles.")
            try:
                raw = self.backend.get_profile_list()
                reply = parse_reply(raw)
                if not reply.acknowledged:
                    raise DeviceError(ErrorCode.SERVICE_FAILED, reply.error_text())
                metadata = raw.get("ProfileMetadata") if isinstance(raw, dict) else {}
                names = []
                if isinstance(metadata, dict):
                    for identifier, item in metadata.items():
                        if isinstance(item, dict):
                            names.append(str(item.get("PayloadDisplayName") or item.get("PayloadDescription") or identifier))
                        else:
                            names.append(str(identifier))
                if names:
                    self.reporter.ok(f"{len(names)} configuration profile(s) installed: " + "; ".join(names))
                else:
                    self.reporter.ok("No configuration profiles are installed.")
            except DeviceError as error:
                self.reporter.error(f"Could not read the profile list: {describe_error(error)}")
                problems.append("profile list unreadable")
        else:
            self.reporter.error("Skipped the supervision state and profile list because the iPhone is locked or not trusted.")

        self.reporter.step(self._step_no(), "Checking the saved MDM server URL.")
        if self.settings.server_url:
            self.reporter.ok(f"Saved MDM server URL: {self.settings.server_url}")
        else:
            self.reporter.warn(
                "No MDM server URL is saved yet. Add it later with: python3 supervisor.py enroll --server https://your-mdm-server/enroll"
            )

        self.reporter.step(self._step_no(), "Checking the supervisor identity file on this Mac.")
        if Path(self.paths.identity_path).is_file():
            self.reporter.ok(f"Supervisor identity: present at {self.paths.identity_path}")
        else:
            self.reporter.info("Supervisor identity: not created yet. It is made during supervise.")

        if problems:
            self.reporter.result_failed("Some checks failed. See the errors above.")
            return 1
        if supervised:
            self.reporter.result_success("The iPhone is supervised. To enroll in MDM, run: python3 supervisor.py enroll --server https://your-mdm-server/enroll")
        else:
            self.reporter.result_success("The iPhone is not supervised yet. Next step: python3 supervisor.py prepare")
        return 0

    # ------------------------------------------------------------------ pair
    def pair(self) -> int:
        self.reporter.title("iPhone Supervisor: pair")
        self.reporter.info(f"Log file: {self.reporter.log_path}")
        info = self._find_device()
        if info is None:
            self.reporter.result_failed("No iPhone could be read over USB.")
            return 1
        if info.paired:
            self.reporter.ok("This Mac is already trusted by the iPhone.")
            self.reporter.result_success("Nothing to do. No change was made.")
            return 0
        self.reporter.step(self._step_no(), "Pairing this Mac with the iPhone. The iPhone will ask whether to trust this Mac.")
        self.reporter.info("On the iPhone: tap Trust, then type your passcode on the iPhone.")
        try:
            info = self.backend.pair(timeout=90)
        except DeviceError as error:
            self.reporter.error(f"Pairing failed: {describe_error(error)}")
            self.reporter.result_failed("The iPhone is not paired. Tap Trust on the iPhone, then run pair again.")
            return 1
        self.reporter.ok("Pairing finished. This Mac is trusted by the iPhone.")
        self.reporter.result_success("The iPhone trusts this Mac now.")
        return 0

    # ------------------------------------------------------------------ prepare
    def prepare(self) -> int:
        self.reporter.title("iPhone Supervisor: prepare")
        self.reporter.info(f"Log file: {self.reporter.log_path}")
        self.reporter.info("prepare makes a small backup and restores it WITHOUT system files. It does not erase the iPhone.")
        if not self._confirm_safety():
            self.reporter.result_refused("Stopped before changing anything. Nothing was changed on the iPhone.")
            return 1

        info = self._find_device()
        if info is None:
            self.reporter.result_failed("No iPhone could be read over USB. Nothing was changed.")
            return 1

        self.reporter.step(self._step_no(), "Checking the iOS version.")
        supported, reason = check_ios_supported(info.product_version)
        if not supported:
            self.reporter.error(reason)
            self.reporter.result_refused("This iPhone cannot be prepared by this tool. Nothing was changed.")
            return 1
        self.reporter.ok(reason)

        if not info.paired:
            self.reporter.step(self._step_no(), "This Mac is not trusted yet. Pairing now.")
            self.reporter.info("On the iPhone: tap Trust, then type your passcode on the iPhone.")
            try:
                info = self.backend.pair(timeout=90)
            except DeviceError as error:
                self.reporter.error(f"Pairing failed: {describe_error(error)}")
                self.reporter.result_failed("The iPhone is not paired. Nothing was changed. Tap Trust on the iPhone and run prepare again.")
                return 1
            self.reporter.ok("Pairing finished. This Mac is trusted by the iPhone.")

        self.reporter.step(self._step_no(), "Checking the lock state and passcode.")
        if info.locked:
            self.reporter.error("The iPhone is locked with its passcode.")
            self.reporter.next("Type your passcode on the iPhone to unlock it, then run prepare again. This tool never asks for your passcode on the Mac.")
            self.reporter.result_refused("Nothing was changed. Unlock the iPhone first.")
            return 1
        self.reporter.ok("The iPhone is unlocked. The passcode is typed on the iPhone only.")

        self.reporter.step(self._step_no(), "Checking whether the iPhone is already supervised.")
        try:
            reply = parse_reply(self.backend.get_cloud_configuration())
            if not reply.acknowledged:
                raise DeviceError(ErrorCode.SERVICE_FAILED, reply.error_text())
            existing = reply.cloud_configuration
        except DeviceError as error:
            self.reporter.error(f"Could not read the supervision state: {describe_error(error)}")
            self.reporter.result_failed("prepare must read the supervision state first. Nothing was changed.")
            return 1
        if configuration_is_supervised(existing):
            self.reporter.ok("Supervision is ON already.")
            self.reporter.result_success("The iPhone is already supervised. prepare is not needed. Nothing was changed.")
            self.reporter.next("To check enrollment later, run: python3 supervisor.py status")
            return 0
        self.reporter.ok("Supervision is OFF. prepare continues.")

        self.reporter.step(self._step_no(), "Making the small backup. It holds one file: CloudConfigurationDetails.plist.")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_root = Path(self.paths.logs_dir) / f"backup-{timestamp}"
        if backup_root.exists():
            backup_root = Path(self.paths.logs_dir) / f"backup-{timestamp}-{int(time.time() * 1000) % 1000}"
        try:
            write_backup(
                backup_root,
                info.udid,
                device_manifest=info.manifest(),
                organization=self.settings.organization,
            )
            problems = verify_backup(backup_root, info.udid)
        except Exception as error:  # noqa: BLE001 - report the exact error and stop
            self.reporter.error(f"Could not make the backup: {type(error).__name__}: {error}")
            self.reporter.result_failed("The backup was not made. Nothing was changed on the iPhone.")
            return 1
        if problems:
            for problem in problems:
                self.reporter.error(f"Backup check failed: {problem}")
            self.reporter.result_failed("The backup is not valid. Nothing was changed on the iPhone.")
            return 1
        self.reporter.ok(f"The small backup is ready at: {backup_root}")

        self.reporter.step(self._step_no(), "Restoring the small backup without system files. This puts the iPhone into the setup screens and keeps your data.")
        self.reporter.info("The iPhone will restart by itself. Keep the USB cable connected. Do not open Finder or iTunes.")
        def on_tool_line(text):
            if not is_progress_line(str(text)):
                self.reporter.tool(text)

        try:
            self.backend.restore(backup_root, info.udid, on_line=on_tool_line)
        except DeviceError as error:
            self.reporter.error(f"The restore failed: {describe_error(error)}")
            self.reporter.result_failed(
                "The restore did not finish. Do not run supervise yet. Run check and read the exact error above."
            )
            return 1
        self.reporter.ok("Restore finished. The iPhone will restart now.")
        self.reporter.result_success(
            "The small backup was restored without system files. The iPhone should restart and show the setup screens."
        )
        self._phone_steps_after_prepare()
        return 0

    def _phone_steps_after_prepare(self) -> None:
        self.reporter.next("1. Wait for the iPhone to restart. It can take a few minutes. Keep the cable connected.")
        self.reporter.next('2. On the iPhone, press the Home button or swipe up on the "Press home to upgrade" screen.')
        self.reporter.next("3. Type your passcode on the iPhone.")
        self.reporter.next("4. If the iPhone asks to trust this Mac, tap Trust, then type your passcode on the iPhone.")
        self.reporter.next('5. On the "Restore Completed" screen, do NOT tap Continue yet. Run supervise first.')
        self.reporter.next("6. Run this command right away, while the iPhone is in setup: python3 supervisor.py supervise")

    # ------------------------------------------------------------------ supervise
    def supervise(self) -> int:
        self.reporter.title("iPhone Supervisor: supervise")
        self.reporter.info(f"Log file: {self.reporter.log_path}")
        self.reporter.info(
            "supervise pairs with the iPhone, sends SetCloudConfiguration with IsSupervised=true, and reads it back with GetCloudConfiguration."
        )
        if not self._confirm_safety():
            self.reporter.result_refused("Stopped before changing anything. Nothing was changed on the iPhone.")
            return 1

        self.reporter.step(self._step_no(), "Looking for the iPhone over USB.")
        try:
            info = self.backend.info()
        except DeviceError as error:
            self.reporter.error(f"Could not read the iPhone: {describe_error(error)}")
            self.reporter.next("Wait for the iPhone to finish restarting, keep the cable connected, then run supervise again.")
            self.reporter.result_failed("No iPhone could be read over USB.")
            return 1
        self.reporter.ok(f"Found {self._device_line(info)}")

        self.reporter.step(self._step_no(), "Checking the iOS version.")
        supported, reason = check_ios_supported(info.product_version)
        if not supported:
            self.reporter.error(reason)
            self.reporter.result_refused("This iPhone is not supported by this tool. Nothing was changed.")
            return 1
        self.reporter.ok(reason)

        self.reporter.step(self._step_no(), "Preparing the supervisor identity. Its private key stays on this Mac.")
        try:
            identity = self.backend.ensure_identity(self.paths.identity_path, self.settings.organization)
        except DeviceError as error:
            self.reporter.error(f"Could not prepare the supervisor identity: {describe_error(error)}")
            self.reporter.result_failed("Nothing was sent to the iPhone.")
            return 1
        if identity.created:
            self.reporter.ok(f"New supervisor identity created at: {self.paths.identity_path}")
        else:
            self.reporter.ok(f"Using the existing supervisor identity at: {self.paths.identity_path}")

        self.reporter.step(self._step_no(), "Building the supervision setting with IsSupervised=true.")
        certificate_der = identity.certificate_der

        def make_config(existing):
            return build_cloud_configuration(
                existing,
                supervised=True,
                organization=self.settings.organization,
                host_certificate_der=certificate_der,
            )

        config_preview = make_config(None)
        self.reporter.ok(
            f"IsSupervised=true. Organization: {config_preview.get('OrganizationName') or 'not set'}."
        )
        self.reporter.info(
            "If the iPhone asks to trust this Mac, tap Trust and type your passcode on the iPhone. Keep the iPhone on the setup screen."
        )
        outcome = supervise_with_retry(
            self.backend,
            make_config,
            self.reporter,
            policy=RetryPolicy(timeout_seconds=self.timeout_seconds, pair_wait_seconds=90),
            clock=self.clock,
            sleep=self.sleep,
        )
        if not outcome.success:
            self.reporter.result_failed(outcome.message)
            self.reporter.next("Keep the USB cable connected. Unlock the iPhone and leave it on the setup screen.")
            self.reporter.next("Then run this command again: python3 supervisor.py supervise")
            return 1
        if outcome.already_supervised:
            self.reporter.ok("The iPhone was already supervised.")
        self.reporter.result_success(f"Supervision is ON. Finished in {outcome.attempts} attempt(s).")
        self.reporter.next(
            "On the iPhone: tap Continue if you see the Restore Completed screen. If the iPhone goes to the Home screen by itself, that is fine."
        )
        self.reporter.next("On the iPhone: turn Find My back on. Open Settings, tap your name, tap Find My, tap Find My iPhone.")
        self.reporter.next("The iPhone may ask for your Apple Account password one time. Type it on the iPhone only.")
        self.reporter.next(
            "To enroll in MDM when your server is ready, run: python3 supervisor.py enroll --server https://your-mdm-server/enroll"
        )
        return 0

    # ------------------------------------------------------------------ enroll
    def enroll(self, server: Optional[str] = None, profile_file: Optional[str] = None) -> int:
        self.reporter.title("iPhone Supervisor: enroll")
        self.reporter.info(f"Log file: {self.reporter.log_path}")
        self.reporter.info("enroll installs an MDM enrollment profile that points at your MDM server.")

        if server is not None:
            self.reporter.step(self._step_no(), "Checking and saving the MDM server URL.")
            try:
                url = enroll_mod.normalize_server_url(server)
            except enroll_mod.EnrollError as error:
                self.reporter.error(str(error))
                self.reporter.result_failed("The MDM server URL is not valid. Nothing was changed.")
                return 1
            self.settings.server_url = url
            try:
                self.settings.save()
            except OSError as error:
                self.reporter.error(f"Could not save the MDM server URL: {error}")
                self.reporter.result_failed("The setting was not saved. Nothing was changed.")
                return 1
            self.reporter.ok(f"Saved MDM server URL: {url}")
        elif self.settings.server_url:
            self.reporter.info(f"Using the saved MDM server URL: {self.settings.server_url}")

        if profile_file is None and not self.settings.server_url:
            self.reporter.todo("No MDM server URL is saved yet. Enrollment cannot start until your MDM server is ready.")
            self._print_placeholder(None)
            self.reporter.result_not_ready("No MDM server URL is saved yet. Nothing was changed on the iPhone.")
            self.reporter.next(
                "When your MDM server is ready, run: python3 supervisor.py enroll --server https://your-mdm-server.example/enroll"
            )
            return 2

        profile_bytes = None
        if profile_file is not None:
            self.reporter.step(self._step_no(), f"Reading the enrollment profile file: {profile_file}")
            path = Path(profile_file).expanduser()
            try:
                profile_bytes = path.read_bytes()
            except OSError as error:
                self.reporter.error(f"Could not read the profile file: {error}")
                self.reporter.result_failed("No profile was installed. Nothing was changed.")
                return 1
        else:
            url = self.settings.server_url
            self.reporter.step(self._step_no(), f"Downloading the enrollment profile from: {url}")
            try:
                profile_bytes = self.fetch_profile(url)
            except enroll_mod.EnrollError as error:
                self.reporter.error(f"Could not get the enrollment profile: {error}")
                self._print_placeholder(url)
                self.reporter.result_failed("No enrollment profile was installed. The server did not give a profile.")
                self.reporter.next("Fix the MDM server URL or the server, then run enroll again.")
                return 1
            self.reporter.ok(f"Downloaded the profile from: {url}")

        self.reporter.step(self._step_no(), "Checking that the profile is an MDM enrollment profile.")
        try:
            described = enroll_mod.describe_mdm_profile(profile_bytes)
        except enroll_mod.EnrollError as error:
            self.reporter.error(str(error))
            self.reporter.result_failed("The file is not an MDM enrollment profile. Nothing was installed.")
            return 1
        self.reporter.ok(
            f'Valid MDM profile: "{described["display_name"]}". MDM ServerURL: {described["server_url"]}. '
            f'Push topic: {described["topic"] or "not set"}.'
        )

        self.reporter.step(self._step_no(), "Saving the profile on this Mac.")
        profile_path = Path(self.paths.logs_dir) / "mdm-enrollment.mobileconfig"
        try:
            Path(self.paths.logs_dir).mkdir(parents=True, exist_ok=True)
            profile_path.write_bytes(profile_bytes)
        except OSError as error:
            self.reporter.error(f"Could not save the profile: {error}")
            self.reporter.result_failed("No profile was installed. Nothing was changed on the iPhone.")
            return 1
        self.reporter.ok(f"Saved the profile to: {profile_path}")

        self.reporter.step(self._step_no(), "Checking the iPhone before installing the profile.")
        try:
            info = self.backend.info()
        except DeviceError as error:
            self.reporter.error(f"Could not read the iPhone: {describe_error(error)}")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Connect and unlock the iPhone, then run enroll again.")
            return 1
        self.reporter.ok(f"Found {self._device_line(info)}")
        if not info.paired:
            self.reporter.error("This Mac is not trusted by the iPhone, so the profile cannot be installed from here.")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Run pair, then run enroll again.")
            return 1
        if info.locked:
            self.reporter.error("The iPhone is locked with its passcode, so the profile cannot be installed from here.")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Unlock the iPhone, then run enroll again.")
            return 1
        try:
            reply = parse_reply(self.backend.get_cloud_configuration())
            supervised = reply.acknowledged and configuration_is_supervised(reply.cloud_configuration)
        except DeviceError as error:
            self.reporter.error(f"Could not read the supervision state: {describe_error(error)}")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Run check, then try enroll again.")
            return 1
        if not supervised:
            self.reporter.error("The iPhone is not supervised yet. Silent profile install needs supervision.")
            self.reporter.next("Run: python3 supervisor.py prepare   Then run: python3 supervisor.py supervise")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Supervise the iPhone first, then run enroll again.")
            return 1
        if not Path(self.paths.identity_path).is_file():
            self.reporter.error("The supervisor identity file is missing on this Mac.")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Run supervise with this Mac to recreate the identity, then run enroll again.")
            return 1
        self.reporter.ok("The iPhone is supervised and unlocked. Ready to install the profile.")

        self.reporter.step(self._step_no(), "Installing the MDM enrollment profile on the iPhone without touching the screen.")
        try:
            self.backend.install_profile(profile_path, self.paths.identity_path)
        except DeviceError as error:
            self.reporter.error(f"Install failed: {describe_error(error)}")
            self._manual_profile_instructions(profile_path)
            self.reporter.result_action_needed("The profile is saved but was not installed. Install it on the iPhone by hand, or fix the error and run enroll again.")
            return 1
        self.reporter.ok("The MDM enrollment profile was installed.")
        self.reporter.result_success("MDM enrollment profile installed. The iPhone will now contact your MDM server and finish enrollment.")
        self.reporter.next("On the iPhone: if a prompt asks to allow remote management, tap Allow or Enroll.")
        self.reporter.next("Then run: python3 supervisor.py status")
        return 0
