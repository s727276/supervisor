"""MDM enrollment helpers: URL check, profile download, validation, and the TODO placeholder."""

from __future__ import annotations

import plistlib
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urlparse

MDM_PAYLOAD_TYPE = "com.apple.mdm"
MAX_PROFILE_BYTES = 2 * 1024 * 1024


class EnrollError(Exception):
    """A plain error for the enroll step."""


def normalize_server_url(value) -> str:
    if not isinstance(value, str):
        raise EnrollError("The MDM server URL is missing.")
    url = value.strip()
    if not url:
        raise EnrollError("The MDM server URL is empty.")
    if any(ch.isspace() for ch in url):
        raise EnrollError(f"The MDM server URL must not contain spaces. Got: {url}")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise EnrollError(f"The MDM server URL must start with https:// and include a server name. Got: {url}")
    return url


def _load_plist(data: bytes) -> dict:
    try:
        profile = plistlib.loads(data)
    except Exception as exc:
        raise EnrollError(f"The file is not a valid configuration profile: {exc}") from exc
    if not isinstance(profile, dict):
        raise EnrollError("The file is not a valid configuration profile.")
    return profile


def _mdm_payloads(profile: dict) -> list:
    content = profile.get("PayloadContent")
    if not isinstance(content, list):
        return []
    return [p for p in content if isinstance(p, dict) and p.get("PayloadType") == MDM_PAYLOAD_TYPE]


def looks_like_mdm_profile(data: bytes) -> bool:
    try:
        profile = _load_plist(data)
    except EnrollError:
        return False
    return profile.get("PayloadType") == "Configuration" and bool(_mdm_payloads(profile))


def describe_mdm_profile(data: bytes) -> dict:
    profile = _load_plist(data)
    if profile.get("PayloadType") != "Configuration":
        raise EnrollError("This is not a configuration profile (PayloadType is not Configuration).")
    payloads = _mdm_payloads(profile)
    if not payloads:
        raise EnrollError("This profile has no MDM enrollment payload (com.apple.mdm).")
    payload = payloads[0]
    server_url = payload.get("ServerURL")
    if not isinstance(server_url, str) or not server_url.strip():
        raise EnrollError("The MDM payload has no ServerURL.")
    content = profile.get("PayloadContent") or []
    return {
        "display_name": profile.get("PayloadDisplayName") or payload.get("PayloadDisplayName") or "MDM profile",
        "organization": profile.get("PayloadOrganization") or payload.get("PayloadOrganization") or "",
        "payload_types": [p.get("PayloadType") for p in content if isinstance(p, dict)],
        "server_url": server_url,
        "checkin_url": payload.get("CheckInURL") or "",
        "topic": payload.get("Topic") or "",
    }


def fetch_enrollment_profile(url: str, *, timeout: float = 20.0, opener=None) -> bytes:
    """Download the enrollment profile from the MDM server URL and check that it is an MDM profile."""
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "iPhoneSupervisor/1.0",
            "Accept": "application/x-apple-aspen-config, application/xml, text/xml, */*",
        },
    )
    try:
        response = opener(request, timeout=timeout)
        try:
            data = response.read(MAX_PROFILE_BYTES + 1)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except urllib.error.HTTPError as error:
        raise EnrollError(f"The server answered with HTTP {error.code} {error.reason}. URL: {url}") from error
    except urllib.error.URLError as error:
        raise EnrollError(f"Could not reach the server. Reason: {error.reason}. URL: {url}") from error
    except (TimeoutError, OSError) as error:
        raise EnrollError(f"Could not reach the server. Reason: {error}. URL: {url}") from error
    if not isinstance(data, (bytes, bytearray)):
        raise EnrollError(f"The server returned no data. URL: {url}")
    data = bytes(data)
    if len(data) > MAX_PROFILE_BYTES:
        raise EnrollError("The server answer is too large to be a configuration profile.")
    if not data.strip():
        raise EnrollError(f"The server returned an empty answer. URL: {url}")
    if not looks_like_mdm_profile(data):
        raise EnrollError(
            "The server URL did not return an MDM enrollment profile. "
            "Ask your MDM server for its enrollment profile link, or save the .mobileconfig file "
            "and run: enroll --file /path/to/enrollment.mobileconfig"
        )
    return data


def placeholder_text(server_url: Optional[str] = None) -> str:
    """Plain placeholder with the TODO items and the steps to finish enrollment."""
    url_line = server_url if server_url else "TODO (not set yet)"
    lines = [
        "MDM enrollment placeholder",
        "TODO: finish this when the MDM server is ready.",
        "",
        f"MDM server URL: {url_line}",
        "",
        "What is still missing:",
        "1. Your MDM server must give you an enrollment profile. A working one cannot be written by hand.",
        "   The profile needs the MDM push topic and the MDM client identity certificate from your server.",
        "2. Ask your MDM server for its enrollment profile URL, or download the .mobileconfig file from it.",
        "",
        "What to do then:",
        "Option A: run  python3 supervisor.py enroll --server https://your-mdm-server.example/enroll",
        "          The tool downloads the profile from that URL and installs it on the supervised iPhone.",
        "Option B: save the .mobileconfig file on this Mac, then run",
        "          python3 supervisor.py enroll --server https://your-mdm-server.example --file /path/to/enrollment.mobileconfig",
        "",
        "Notes:",
        "- Turn Find My off before the restore step. You can turn it on again after supervision and enrollment.",
        "- This tool never asks for or stores your Apple ID password.",
        "This placeholder is not a profile. Do not try to install it.",
    ]
    return "\n".join(lines) + "\n"
