import plistlib
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from supv import enroll  # noqa: E402


def mdm_profile(server="https://mdm.example.com/mdm", checkin="https://mdm.example.com/checkin"):
    return plistlib.dumps(
        {
            "PayloadType": "Configuration",
            "PayloadIdentifier": "com.example.mdm.enroll",
            "PayloadUUID": "11111111-1111-1111-1111-111111111111",
            "PayloadVersion": 1,
            "PayloadDisplayName": "Example MDM Enrollment",
            "PayloadOrganization": "Example Org",
            "PayloadContent": [
                {"PayloadType": "com.apple.security.pkcs12", "PayloadIdentifier": "com.example.identity"},
                {
                    "PayloadType": "com.apple.mdm",
                    "PayloadIdentifier": "com.example.mdm",
                    "PayloadUUID": "22222222-2222-2222-2222-222222222222",
                    "PayloadVersion": 1,
                    "ServerURL": server,
                    "CheckInURL": checkin,
                    "Topic": "com.apple.mgmt.External.example",
                },
            ],
        }
    )


class FakeResponse:
    def __init__(self, data):
        self._data = data
        self.closed = False

    def read(self, amount=-1):
        return self._data[:amount] if amount and amount > 0 else self._data

    def close(self):
        self.closed = True


class UrlTests(unittest.TestCase):
    def test_valid_https_url(self):
        self.assertEqual(enroll.normalize_server_url("  https://mdm.example.com/enroll  "), "https://mdm.example.com/enroll")

    def test_invalid_urls(self):
        for value in ("", "   ", "http://mdm.example.com/enroll", "mdm.example.com", "ftp://x.example", "https://", "https://a b"):
            with self.assertRaises(enroll.EnrollError, msg=value):
                enroll.normalize_server_url(value)
        with self.assertRaises(enroll.EnrollError):
            enroll.normalize_server_url(None)


class ProfileTests(unittest.TestCase):
    def test_mdm_profile_is_detected(self):
        data = mdm_profile()
        self.assertTrue(enroll.looks_like_mdm_profile(data))
        info = enroll.describe_mdm_profile(data)
        self.assertEqual(info["server_url"], "https://mdm.example.com/mdm")
        self.assertEqual(info["checkin_url"], "https://mdm.example.com/checkin")
        self.assertEqual(info["topic"], "com.apple.mgmt.External.example")
        self.assertEqual(info["display_name"], "Example MDM Enrollment")
        self.assertIn("com.apple.mdm", info["payload_types"])

    def test_profile_without_mdm_payload_is_rejected(self):
        data = plistlib.dumps(
            {
                "PayloadType": "Configuration",
                "PayloadDisplayName": "Wi-Fi",
                "PayloadContent": [{"PayloadType": "com.apple.wifi.managed"}],
            }
        )
        self.assertFalse(enroll.looks_like_mdm_profile(data))
        with self.assertRaises(enroll.EnrollError):
            enroll.describe_mdm_profile(data)

    def test_garbage_is_not_a_profile(self):
        self.assertFalse(enroll.looks_like_mdm_profile(b"<html>not a plist</html>"))
        self.assertFalse(enroll.looks_like_mdm_profile(b""))
        with self.assertRaises(enroll.EnrollError):
            enroll.describe_mdm_profile(b"<html>not a plist</html>")

    def test_mdm_payload_without_server_url_is_rejected(self):
        profile = plistlib.loads(mdm_profile())
        for payload in profile["PayloadContent"]:
            payload.pop("ServerURL", None)
        with self.assertRaises(enroll.EnrollError):
            enroll.describe_mdm_profile(plistlib.dumps(profile))


class PlaceholderTests(unittest.TestCase):
    def test_placeholder_without_url_has_todo_and_commands(self):
        text = enroll.placeholder_text(None)
        self.assertIn("TODO", text)
        self.assertIn("MDM server URL: TODO (not set yet)", text)
        self.assertIn("enroll --server", text)
        self.assertIn("--file", text)
        self.assertIn("Apple ID password", text)
        self.assertIn("not a profile", text)

    def test_placeholder_with_url_shows_the_url(self):
        text = enroll.placeholder_text("https://mdm.example.com/enroll")
        self.assertIn("https://mdm.example.com/enroll", text)
        self.assertIn("TODO", text)


class FetchTests(unittest.TestCase):
    def test_fetch_returns_mdm_profile(self):
        data = mdm_profile()
        seen = []

        def opener(request, timeout=20):
            seen.append((request.full_url, timeout))
            return FakeResponse(data)

        result = enroll.fetch_enrollment_profile("https://mdm.example.com/enroll", timeout=5, opener=opener)
        self.assertEqual(result, data)
        self.assertEqual(seen, [("https://mdm.example.com/enroll", 5)])

    def test_http_error_is_reported_plainly(self):
        def opener(request, timeout=20):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

        with self.assertRaises(enroll.EnrollError) as caught:
            enroll.fetch_enrollment_profile("https://mdm.example.com/enroll", opener=opener)
        self.assertIn("HTTP 404", str(caught.exception))
        self.assertIn("https://mdm.example.com/enroll", str(caught.exception))

    def test_url_error_is_reported_plainly(self):
        def opener(request, timeout=20):
            raise urllib.error.URLError("Name or service not known")

        with self.assertRaises(enroll.EnrollError) as caught:
            enroll.fetch_enrollment_profile("https://mdm.example.com/enroll", opener=opener)
        self.assertIn("Could not reach the server", str(caught.exception))
        self.assertIn("Name or service not known", str(caught.exception))

    def test_non_profile_answer_is_rejected(self):
        def opener(request, timeout=20):
            return FakeResponse(b"<html>login page</html>")

        with self.assertRaises(enroll.EnrollError) as caught:
            enroll.fetch_enrollment_profile("https://mdm.example.com/enroll", opener=opener)
        self.assertIn("did not return an MDM enrollment profile", str(caught.exception))

    def test_empty_answer_is_rejected(self):
        def opener(request, timeout=20):
            return FakeResponse(b"   \n")

        with self.assertRaises(enroll.EnrollError) as caught:
            enroll.fetch_enrollment_profile("https://mdm.example.com/enroll", opener=opener)
        self.assertIn("empty answer", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
