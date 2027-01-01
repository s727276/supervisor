"""The real Mac backend: idevicebackup2 for the restore, the pymobiledevice3 helper for the rest."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .errors import DeviceError, ErrorCode

PINNED_PYMOBILEDEVICE3_VERSION = "11.85.0"
HELPER_PATH = Path(__file__).resolve().with_name("helper.py")

# The tested restore flags. There is no --system here on purpose:
# on iOS 27 a restore with system files loses data (Apple Account signed out, photos gone).
RESTORE_FLAGS = ("restore", "--skip-apps", "--remove", "--reboot")


@dataclass
class DeviceInfo:
    name: str = ""
    product_type: str = ""
    product_version: str = ""
    build_version: str = ""
    udid: str = ""
    serial: str = ""
    device_class: str = ""
    locked: bool = False
    paired: bool = False

    @classmethod
    def from_helper(cls, data: dict) -> "DeviceInfo":
        data = data if isinstance(data, dict) else {}
        return cls(
            name=str(data.get("name") or ""),
            product_type=str(data.get("product_type") or ""),
            product_version=str(data.get("product_version") or ""),
            build_version=str(data.get("build_version") or ""),
            udid=str(data.get("udid") or ""),
            serial=str(data.get("serial") or ""),
            device_class=str(data.get("device_class") or ""),
            locked=bool(data.get("locked", False)),
            paired=bool(data.get("paired", False)),
        )

    def manifest(self) -> dict:
        return {
            "ProductVersion": self.product_version,
            "ProductType": self.product_type,
            "DeviceClass": self.device_class,
            "BuildVersion": self.build_version,
            "UniqueDeviceID": self.udid,
            "SerialNumber": self.serial,
            "DeviceName": self.name,
        }


@dataclass
class IdentityResult:
    created: bool
    certificate_der: bytes


def build_restore_command(udid: str, backup_root: Path, idevicebackup2: str = "idevicebackup2") -> list:
    """Build the idevicebackup2 restore command. Never adds --system."""
    udid = str(udid).strip()
    if not udid:
        raise ValueError("The device UDID is empty.")
    if "--system" in RESTORE_FLAGS:  # pragma: no cover - guard against future edits
        raise RuntimeError("Refusing to restore with system files.")
    return [idevicebackup2, "-u", udid, *RESTORE_FLAGS, str(backup_root)]


def is_progress_line(line: str) -> bool:
    text = line.strip()
    if not text:
        return True
    if text.startswith("[") and "ERROR" not in text.upper() and "FAIL" not in text.upper():
        return True
    return False


def classify_restore_result(returncode: int, output: str) -> tuple:
    """Decide from idevicebackup2 output whether the restore worked. Returns (ok, message)."""
    lines = [ln.strip() for ln in output.replace("\r", "\n").split("\n") if ln.strip() and not is_progress_line(ln)]
    lowered = "\n".join(lines).lower()
    for line in lines:
        low = line.lower()
        if (
            "restore failed" in low
            or "restore aborted" in low
            or low.startswith("error:")
            or "could not start restore" in low
            or "could not start the restore" in low
        ):
            return False, line
    if "restore successful" in lowered:
        return True, "Restore Successful."
    if returncode != 0:
        tail = lines[-1] if lines else f"idevicebackup2 exited with code {returncode}."
        return False, tail
    last = f" Last line: {lines[-1]}" if lines else ""
    return False, "idevicebackup2 finished without saying Restore Successful." + last


def helper_error_code(data: dict, stderr: str = "") -> tuple:
    """Turn a helper result dictionary into (ErrorCode, message)."""
    raw_code = str(data.get("error_code") or "device_error")
    try:
        code = ErrorCode(raw_code)
    except ValueError:
        code = ErrorCode.DEVICE_ERROR
    message = str(data.get("error") or data.get("error_type") or stderr or "Unknown device error").strip()
    return code, message


class MacBackend:
    """Real hardware backend for macOS.

    * Restore: libimobiledevice's idevicebackup2 CLI, the exact command from the tested method.
    * Everything else (device info, pairing, MCInstall requests, profiles): pymobiledevice3
      installed in a private virtual environment, called through helper.py.
    """

    def __init__(
        self,
        paths,
        notify: Optional[Callable[[str], None]] = None,
        runner: Callable = subprocess.run,
        popen: Callable = subprocess.Popen,
        which: Callable = shutil.which,
    ):
        self.paths = paths
        self.notify = notify or (lambda text: None)
        self._runner = runner
        self._popen = popen
        self._which = which
        self._venv_python: Optional[Path] = None
        self._udid: Optional[str] = None

    # ------------------------------------------------------------------ helper setup
    def ensure_venv(self) -> Path:
        """Return the python of the private venv that has pymobiledevice3."""
        venv_dir = Path(self.paths.venv_dir)
        python = venv_dir / "bin" / "python"
        marker = venv_dir / "pymobiledevice3-version.txt"
        if self._venv_python is not None and Path(self._venv_python).exists():
            return Path(self._venv_python)
        if python.exists():
            try:
                if marker.read_text(encoding="utf-8").strip() == PINNED_PYMOBILEDEVICE3_VERSION:
                    self._venv_python = python
                    return python
            except OSError:
                pass
        self.notify("Setting up the helper tool for the first time. This needs internet and can take 1 to 2 minutes.")
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = self._runner([sys.executable, "-m", "venv", str(venv_dir)], capture_output=True, text=True)
        except OSError as error:
            raise DeviceError(ErrorCode.TOOL_MISSING, f"Could not start python3 -m venv: {error}") from error
        if result.returncode != 0 or not python.exists():
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            raise DeviceError(
                ErrorCode.TOOL_MISSING,
                "Could not create the private Python environment. " + (detail[-1] if detail else f"exit code {result.returncode}"),
            )
        try:
            result = self._runner(
                [
                    str(python),
                    "-m",
                    "pip",
                    "install",
                    "--quiet",
                    "--disable-pip-version-check",
                    f"pymobiledevice3=={PINNED_PYMOBILEDEVICE3_VERSION}",
                ],
                capture_output=True,
                text=True,
            )
        except OSError as error:
            raise DeviceError(ErrorCode.TOOL_MISSING, f"Could not run pip: {error}") from error
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            raise DeviceError(
                ErrorCode.TOOL_MISSING,
                "Could not install pymobiledevice3 in the private environment. "
                + (detail[-1] if detail else f"exit code {result.returncode}"),
            )
        marker.write_text(PINNED_PYMOBILEDEVICE3_VERSION, encoding="utf-8")
        self._venv_python = python
        return python

    def _call_helper(self, op: str, args: Optional[dict] = None, *, timeout: float = 60.0) -> dict:
        python = self.ensure_venv()
        tmp_dir = Path(self.paths.data_dir) / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        handle, result_name = tempfile.mkstemp(prefix="helper-", suffix=".json", dir=str(tmp_dir))
        os.close(handle)
        result_path = Path(result_name)
        try:
            result_path.unlink(missing_ok=True)
            cmd = [str(python), str(HELPER_PATH), op, json.dumps(args or {}), str(result_path)]
            try:
                proc = self._runner(cmd, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired as error:
                raise DeviceError(
                    ErrorCode.DEVICE_ERROR,
                    f"The helper timed out after {timeout:.0f} seconds while running {op}. The iPhone may be busy or locked.",
                ) from error
            data = None
            if result_path.exists():
                try:
                    data = json.loads(result_path.read_text(encoding="utf-8"))
                except ValueError:
                    data = None
            if not isinstance(data, dict):
                details = (proc.stderr or proc.stdout or "").strip().splitlines()
                detail = details[-1] if details else f"exit code {proc.returncode}"
                raise DeviceError(ErrorCode.DEVICE_ERROR, f"The helper failed to run {op}: {detail}")
            if not data.get("ok"):
                code, message = helper_error_code(data)
                raise DeviceError(code, message)
            return data
        finally:
            try:
                result_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ------------------------------------------------------------------ device operations
    def info(self) -> DeviceInfo:
        data = self._call_helper("info", {"udid": None}, timeout=60)
        info = DeviceInfo.from_helper(data.get("info") or {})
        if info.udid:
            self._udid = info.udid
        return info

    def pair(self, timeout: int = 120) -> DeviceInfo:
        data = self._call_helper("pair", {"udid": self._udid, "timeout": int(timeout)}, timeout=timeout + 30)
        info = DeviceInfo.from_helper(data.get("info") or {})
        if info.udid:
            self._udid = info.udid
        return info

    def _current_udid(self) -> Optional[str]:
        if not self._udid:
            self.info()
        return self._udid

    def get_cloud_configuration(self) -> dict:
        data = self._call_helper("get_cloud_configuration", {"udid": self._current_udid()}, timeout=60)
        return data.get("reply") or {}

    def set_cloud_configuration(self, cloud_configuration: dict) -> dict:
        data = self._call_helper(
            "set_cloud_configuration",
            {"udid": self._current_udid(), "cloud_configuration": cloud_configuration},
            timeout=60,
        )
        return data.get("reply") or {}

    def get_profile_list(self) -> dict:
        data = self._call_helper("get_profile_list", {"udid": self._current_udid()}, timeout=60)
        return data.get("reply") or {}

    def ensure_identity(self, identity_path: Path, organization: str) -> IdentityResult:
        data = self._call_helper(
            "ensure_identity",
            {"path": str(identity_path), "organization": organization},
            timeout=120,
        )
        der = base64.b64decode(data.get("certificate_der_b64") or "")
        if not der:
            raise DeviceError(ErrorCode.DEVICE_ERROR, "The helper did not return a supervisor certificate.")
        return IdentityResult(created=bool(data.get("created")), certificate_der=der)

    def install_profile(self, profile_path: Path, keybag_path: Path) -> None:
        self._call_helper(
            "install_profile",
            {"udid": self._current_udid(), "profile": str(profile_path), "keybag": str(keybag_path)},
            timeout=120,
        )

    def restore(self, backup_root: Path, udid: str, on_line: Optional[Callable[[str], None]] = None) -> None:
        tool = self._which("idevicebackup2")
        if not tool:
            raise DeviceError(
                ErrorCode.TOOL_MISSING,
                "idevicebackup2 was not found. Install libimobiledevice with: brew install libimobiledevice",
            )
        cmd = build_restore_command(udid, Path(backup_root), tool)
        collected = []
        try:
            proc = self._popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        except OSError as error:
            raise DeviceError(ErrorCode.TOOL_MISSING, f"Could not start idevicebackup2: {error}") from error
        try:
            for raw in proc.stdout or []:
                collected.append(raw)
                for part in str(raw).replace("\r", "\n").split("\n"):
                    text = part.strip()
                    if not text or is_progress_line(text):
                        continue
                    if on_line:
                        on_line(text)
            returncode = proc.wait(timeout=900)
        except subprocess.TimeoutExpired as error:
            proc.kill()
            self._wait_quietly(proc)
            raise DeviceError(ErrorCode.RESTORE_FAILED, "idevicebackup2 did not finish in 15 minutes.") from error
        except OSError as error:
            raise DeviceError(ErrorCode.RESTORE_FAILED, f"Lost the connection to idevicebackup2: {error}") from error
        ok, message = classify_restore_result(returncode, "".join(collected))
        if not ok:
            raise DeviceError(ErrorCode.RESTORE_FAILED, message)

    @staticmethod
    def _wait_quietly(proc) -> None:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
