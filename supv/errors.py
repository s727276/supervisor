"""Plain error types shared by the device layer and the command flows."""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    NOT_CONNECTED = "not_connected"
    NOT_PAIRED = "not_paired"
    LOCKED = "locked"
    PAIR_DENIED = "pair_denied"
    PAIR_TIMEOUT = "pair_timeout"
    ALREADY_PRESENT = "already_present"
    SERVICE_FAILED = "service_failed"
    RESTORE_FAILED = "restore_failed"
    TOOL_MISSING = "tool_missing"
    DEVICE_ERROR = "device_error"


class DeviceError(Exception):
    """An error from the iPhone or from a tool that talks to it."""

    def __init__(self, code, message, raw=""):
        self.code = code if isinstance(code, ErrorCode) else ErrorCode(str(code))
        self.message = str(message)
        self.raw = raw or ""
        super().__init__(self.message)


_PLAIN = {
    ErrorCode.NOT_CONNECTED: "The iPhone is not connected over USB, or it is restarting.",
    ErrorCode.NOT_PAIRED: "This Mac is not trusted by the iPhone yet.",
    ErrorCode.LOCKED: "The iPhone is locked with its passcode.",
    ErrorCode.PAIR_DENIED: "The Trust prompt was declined on the iPhone.",
    ErrorCode.PAIR_TIMEOUT: "The Trust prompt on the iPhone was not answered in time.",
    ErrorCode.ALREADY_PRESENT: "A cloud configuration is already on the iPhone.",
}


def describe_error(error) -> str:
    """Return one plain sentence with the exact error text at the end."""
    if isinstance(error, DeviceError):
        plain = _PLAIN.get(error.code)
        if plain and error.message and error.message not in plain:
            return f"{plain} Details: {error.message}"
        return plain or error.message or error.code.value
    text = str(error).strip()
    return text or type(error).__name__
