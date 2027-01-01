"""MCInstall cloud configuration requests, reply parsing, and the supervision retry loop."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol

from .errors import DeviceError, ErrorCode, describe_error

SERVICE_NAME = "com.apple.mobile.MCInstall"
ERROR_CLOUD_CONFIGURATION_ALREADY_PRESENT = 14002


def build_get_cloud_configuration_request() -> dict:
    return {"RequestType": "GetCloudConfiguration"}


def build_set_cloud_configuration_request(cloud_configuration: dict) -> dict:
    if not isinstance(cloud_configuration, dict):
        raise ValueError("The cloud configuration must be a dictionary.")
    return {"RequestType": "SetCloudConfiguration", "CloudConfiguration": dict(cloud_configuration)}


@dataclass
class Reply:
    status: Optional[str]
    acknowledged: bool
    cloud_configuration: Optional[dict] = None
    errors: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    def error_text(self) -> str:
        return "; ".join(self.errors) if self.errors else f"Status {self.status!r}"


def _format_error_chain(chain) -> list:
    messages = []
    if isinstance(chain, list):
        for item in chain:
            if isinstance(item, dict):
                domain = item.get("ErrorDomain", "UnknownDomain")
                code = item.get("ErrorCode", "?")
                text = item.get("LocalizedDescription") or item.get("ErrorDescription") or ""
                messages.append(f"{domain} error {code}" + (f": {text}" if text else ""))
            elif item:
                messages.append(str(item))
    return messages


def parse_reply(raw) -> Reply:
    """Turn a device reply plist into a Reply. Success is Status == \"Acknowledged\"."""
    if not isinstance(raw, dict):
        return Reply(
            status=None,
            acknowledged=False,
            cloud_configuration=None,
            errors=["The device reply was not a dictionary."],
            raw={},
        )
    status = raw.get("Status")
    acknowledged = status == "Acknowledged"
    cloud = raw.get("CloudConfiguration")
    cloud_configuration = dict(cloud) if isinstance(cloud, dict) else None
    errors = _format_error_chain(raw.get("ErrorChain"))
    if not acknowledged and not errors:
        errors = [f"The device answered with Status {status!r}."]
    return Reply(
        status=status if isinstance(status, str) else None,
        acknowledged=acknowledged,
        cloud_configuration=cloud_configuration,
        errors=errors,
        raw=dict(raw),
    )


def is_already_present(reply: Reply) -> bool:
    """True when the device says a cloud configuration is already present (error 14002)."""
    chain = reply.raw.get("ErrorChain")
    if isinstance(chain, list):
        for item in chain:
            if isinstance(item, dict) and item.get("ErrorCode") == ERROR_CLOUD_CONFIGURATION_ALREADY_PRESENT:
                return True
    return "14002" in reply.error_text()


def configuration_is_supervised(configuration) -> bool:
    return isinstance(configuration, dict) and configuration.get("IsSupervised") is True


class ConfigTransport(Protocol):
    def get_cloud_configuration(self) -> dict:
        ...

    def set_cloud_configuration(self, cloud_configuration: dict) -> dict:
        ...

    def pair(self, timeout: int = 90) -> object:
        ...


@dataclass
class RetryPolicy:
    timeout_seconds: float = 180.0
    first_delay: float = 1.0
    max_delay: float = 8.0
    backoff: float = 1.5
    pair_wait_seconds: int = 90


@dataclass
class SuperviseOutcome:
    success: bool
    attempts: int
    message: str
    already_supervised: bool = False
    final_configuration: Optional[dict] = None
    elapsed_seconds: float = 0.0


class _Retryable(Exception):
    """A temporary problem: wait, then try the whole request again."""


def supervise_with_retry(
    transport: ConfigTransport,
    make_config: Callable[[Optional[dict]], dict],
    report,
    *,
    policy: Optional[RetryPolicy] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> SuperviseOutcome:
    """Send SetCloudConfiguration, read it back with GetCloudConfiguration, retry on failure.

    make_config(existing) receives the current cloud configuration (or None) and
    returns the dictionary to send.
    """
    policy = policy or RetryPolicy()
    started = clock()
    attempts = 0
    delay = policy.first_delay
    last_problem = "No attempt was made."

    def elapsed() -> float:
        return clock() - started

    while True:
        attempts += 1
        if attempts == 1:
            report.step(attempts, "Sending the supervision request to the iPhone.")
        else:
            report.step(attempts, f"Trying the supervision request again (attempt {attempts}).")
        try:
            existing_reply = parse_reply(transport.get_cloud_configuration())
            if not existing_reply.acknowledged:
                raise _Retryable("Could not read the current cloud configuration. " + existing_reply.error_text())
            existing = existing_reply.cloud_configuration
            if configuration_is_supervised(existing):
                report.ok("GetCloudConfiguration shows IsSupervised=true.")
                return SuperviseOutcome(
                    True,
                    attempts,
                    "The iPhone is already supervised.",
                    already_supervised=True,
                    final_configuration=existing,
                    elapsed_seconds=elapsed(),
                )

            config = make_config(existing)
            set_reply = parse_reply(transport.set_cloud_configuration(config))
            if not set_reply.acknowledged:
                if is_already_present(set_reply):
                    raise DeviceError(
                        ErrorCode.ALREADY_PRESENT,
                        set_reply.error_text(),
                    )
                raise _Retryable("The iPhone did not accept SetCloudConfiguration yet. " + set_reply.error_text())
            report.ok("The iPhone accepted SetCloudConfiguration.")

            readback_reply = parse_reply(transport.get_cloud_configuration())
            if not readback_reply.acknowledged:
                raise _Retryable("Could not read the cloud configuration back. " + readback_reply.error_text())
            if configuration_is_supervised(readback_reply.cloud_configuration):
                report.ok("GetCloudConfiguration shows IsSupervised=true.")
                return SuperviseOutcome(
                    True,
                    attempts,
                    "Supervision is ON.",
                    final_configuration=readback_reply.cloud_configuration,
                    elapsed_seconds=elapsed(),
                )
            raise _Retryable("GetCloudConfiguration does not show IsSupervised=true yet.")

        except DeviceError as error:
            if error.code is ErrorCode.PAIR_DENIED:
                return SuperviseOutcome(
                    False,
                    attempts,
                    "The Trust prompt was declined on the iPhone. Run supervise again and tap Trust.",
                    elapsed_seconds=elapsed(),
                )
            if error.code is ErrorCode.ALREADY_PRESENT:
                final_configuration = None
                try:
                    readback = parse_reply(transport.get_cloud_configuration())
                    if readback.acknowledged:
                        final_configuration = readback.cloud_configuration
                except DeviceError:
                    final_configuration = None
                if configuration_is_supervised(final_configuration):
                    return SuperviseOutcome(
                        True,
                        attempts,
                        "The iPhone is already supervised.",
                        already_supervised=True,
                        final_configuration=final_configuration,
                        elapsed_seconds=elapsed(),
                    )
                return SuperviseOutcome(
                    False,
                    attempts,
                    "A cloud configuration is already on the iPhone, and it is not supervised. "
                    + describe_error(error)
                    + " This tool never erases the iPhone, so it cannot replace that configuration.",
                    elapsed_seconds=elapsed(),
                )
            if error.code is ErrorCode.NOT_PAIRED:
                report.warn("This Mac is not trusted by the iPhone yet.")
                report.info("On the iPhone: tap Trust, then type your passcode on the iPhone. Waiting for the Trust prompt.")
                try:
                    transport.pair(timeout=policy.pair_wait_seconds)
                except DeviceError as pair_error:
                    if pair_error.code is ErrorCode.PAIR_DENIED:
                        return SuperviseOutcome(
                            False,
                            attempts,
                            "The Trust prompt was declined on the iPhone. Run supervise again and tap Trust.",
                            elapsed_seconds=elapsed(),
                        )
                    last_problem = describe_error(pair_error)
                else:
                    report.ok("Pairing finished. The iPhone trusts this Mac again.")
                    if elapsed() >= policy.timeout_seconds:
                        return SuperviseOutcome(
                            False,
                            attempts,
                            f"Gave up after {int(elapsed())} seconds and {attempts} attempts. "
                            "Pairing finished, but the iPhone kept asking to pair again.",
                            elapsed_seconds=elapsed(),
                        )
                    continue
            elif error.code is ErrorCode.LOCKED:
                last_problem = "The iPhone is locked."
                report.info("On the iPhone: type your passcode to unlock it. Keep the iPhone on the setup screen.")
            elif error.code is ErrorCode.NOT_CONNECTED:
                last_problem = describe_error(error)
                report.info("Keep the USB cable connected. The iPhone may still be restarting.")
            else:
                last_problem = describe_error(error)
        except _Retryable as wait:
            last_problem = str(wait)

        if elapsed() + delay > policy.timeout_seconds:
            return SuperviseOutcome(
                False,
                attempts,
                f"Gave up after {int(elapsed())} seconds and {attempts} attempts. Last message: {last_problem}",
                elapsed_seconds=elapsed(),
            )
        report.warn(f"Not ready yet: {last_problem}")
        report.info(
            f"Waiting {delay:.0f} seconds, then trying again. This can take a few minutes while the iPhone finishes restarting."
        )
        sleep(delay)
        delay = min(delay * policy.backoff, policy.max_delay)
