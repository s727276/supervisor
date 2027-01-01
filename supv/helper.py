#!/usr/bin/env python3
"""Device helper for iPhone Supervisor.

This file runs inside the private virtual environment that has pymobiledevice3.
It talks to the iPhone over USB (usbmuxd), writes one JSON result to the result
file given on the command line, and never prints anything the main tool relies on.

Usage: helper.py <operation> <json args> <result file path>
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
from pathlib import Path

HELPER_VERSION = 1


class NotPairedError(Exception):
    """Raised when this Mac is not trusted by the iPhone."""


def classify_exception(exc: BaseException):
    """Map a pymobiledevice3 exception to (error_code, message) by class name."""
    name = type(exc).__name__
    message = str(exc).strip() or name
    if name in ("PasswordRequiredError", "PasscodeRequiredError", "DeviceHasPasscodeSetError"):
        return "locked", message
    if name in ("NotPairedError", "NotTrustedError", "InvalidHostIDError"):
        return "not_paired", message
    if name == "CloudConfigurationAlreadyPresentError":
        return "already_present", message
    if name == "UserDeniedPairingError":
        return "pair_denied", message
    if name == "PairingDialogResponsePendingError":
        return "pair_timeout", message
    if name in (
        "NoDeviceConnectedError",
        "DeviceNotFoundError",
        "NotConnectedError",
        "ConnectionFailedToUsbmuxdError",
        "ConnectionTerminatedError",
        "StreamClosedError",
        "MuxException",
        "BadCommandError",
        "BadDevError",
        "ConnectionRefusedError",
    ):
        return "not_connected", message
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return "not_connected", message
    if name == "ProfileError":
        if "already present" in message.lower() or "14002" in message:
            return "already_present", message
        return "service_failed", message
    return "device_error", f"{name}: {message}"


async def _connect(udid):
    from pymobiledevice3.lockdown import create_using_usbmux

    return await create_using_usbmux(serial=udid or None, connection_type="USB", autopair=False)


def _info_from_lockdown(ld) -> dict:
    values = dict(getattr(ld, "all_values", {}) or {})
    return {
        "name": values.get("DeviceName") or "",
        "product_type": values.get("ProductType") or "",
        "product_version": values.get("ProductVersion") or "",
        "build_version": values.get("BuildVersion") or "",
        "udid": values.get("UniqueDeviceID") or getattr(ld, "udid", "") or "",
        "serial": values.get("SerialNumber") or "",
        "device_class": values.get("DeviceClass") or "",
        "locked": bool(values.get("PasswordProtected", False)),
        "paired": bool(getattr(ld, "paired", False)),
    }


async def op_info(args) -> dict:
    ld = await _connect(args.get("udid"))
    try:
        return {"ok": True, "info": _info_from_lockdown(ld)}
    finally:
        await ld.close()


async def op_pair(args) -> dict:
    ld = await _connect(args.get("udid"))
    try:
        if not getattr(ld, "paired", False):
            await ld.pair(timeout=float(args.get("timeout") or 120))
    finally:
        await ld.close()
    fresh = await _connect(args.get("udid"))
    try:
        return {"ok": True, "info": _info_from_lockdown(fresh)}
    finally:
        await fresh.close()


async def _require_paired(ld) -> None:
    if not getattr(ld, "paired", False):
        raise NotPairedError("This Mac is not trusted by the iPhone.")


async def op_get_cloud_configuration(args) -> dict:
    from pymobiledevice3.services.mobile_config import MobileConfigService

    ld = await _connect(args.get("udid"))
    try:
        await _require_paired(ld)
        async with MobileConfigService(lockdown=ld) as mcs:
            config = await mcs.get_cloud_configuration()
        reply = {"Status": "Acknowledged"}
        if isinstance(config, dict):
            reply["CloudConfiguration"] = config
        return {"ok": True, "reply": reply}
    finally:
        await ld.close()


async def op_set_cloud_configuration(args) -> dict:
    from pymobiledevice3.services.mobile_config import MobileConfigService

    config = args.get("cloud_configuration")
    if not isinstance(config, dict):
        raise ValueError("cloud_configuration must be a dictionary")
    ld = await _connect(args.get("udid"))
    try:
        await _require_paired(ld)
        async with MobileConfigService(lockdown=ld) as mcs:
            await mcs.set_cloud_configuration(config)
        return {"ok": True, "reply": {"Status": "Acknowledged"}}
    finally:
        await ld.close()


async def op_get_profile_list(args) -> dict:
    from pymobiledevice3.services.mobile_config import MobileConfigService

    ld = await _connect(args.get("udid"))
    try:
        await _require_paired(ld)
        async with MobileConfigService(lockdown=ld) as mcs:
            reply = await mcs.get_profile_list()
        if not isinstance(reply, dict):
            reply = {"Status": "Acknowledged"}
        return {"ok": True, "reply": reply}
    finally:
        await ld.close()


async def op_install_profile(args) -> dict:
    from pymobiledevice3.services.mobile_config import MobileConfigService

    profile = Path(args["profile"]).read_bytes()
    keybag = Path(args["keybag"])
    ld = await _connect(args.get("udid"))
    try:
        await _require_paired(ld)
        async with MobileConfigService(lockdown=ld) as mcs:
            await mcs.install_profile_silent(keybag, profile)
        return {"ok": True, "reply": {"Status": "Acknowledged"}}
    finally:
        await ld.close()


async def op_ensure_identity(args) -> dict:
    """Create or load the supervisor identity: a private key and self-signed certificate."""
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    path = Path(args["path"])
    organization = str(args.get("organization") or "iPhone Supervisor")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        der = cert.public_bytes(serialization.Encoding.DER)
        return {"ok": True, "created": False, "certificate_der_b64": base64.b64encode(der).decode("ascii")}

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
            x509.NameAttribute(NameOID.COMMON_NAME, "iPhone Supervisor Identity"),
        ]
    )
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ) + cert.public_bytes(serialization.Encoding.PEM)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(pem)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    der = cert.public_bytes(serialization.Encoding.DER)
    return {"ok": True, "created": True, "certificate_der_b64": base64.b64encode(der).decode("ascii")}


async def op_version(args) -> dict:
    import pymobiledevice3

    return {"ok": True, "helper": HELPER_VERSION, "pymobiledevice3": getattr(pymobiledevice3, "__version__", "unknown")}


OPS = {
    "info": op_info,
    "pair": op_pair,
    "get_cloud_configuration": op_get_cloud_configuration,
    "set_cloud_configuration": op_set_cloud_configuration,
    "get_profile_list": op_get_profile_list,
    "install_profile": op_install_profile,
    "ensure_identity": op_ensure_identity,
    "version": op_version,
}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.disable(logging.CRITICAL)
    op, args_json, result_name = argv[0], argv[1], argv[2]
    result_path = Path(result_name)
    try:
        args = json.loads(args_json) if args_json else {}
        result = asyncio.run(OPS[op](args))
    except BaseException as exc:  # noqa: BLE001 - every error must become a plain JSON result
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        if type(exc).__name__ == "KeyError":
            code, message = "device_error", f"Unknown helper operation: {op}"
        else:
            code, message = classify_exception(exc)
        result = {
            "ok": False,
            "error_code": code,
            "error": message,
            "error_type": type(exc).__name__,
        }
    result_path.write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
