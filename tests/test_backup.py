import hashlib
import plistlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from supv import backup

MANIFEST = {
    "ProductVersion": "27.2",
    "ProductType": "iPhone12,8",
    "DeviceClass": "iPhone",
    "BuildVersion": "24C105",
    "UniqueDeviceID": "00008101-TESTUDID",
    "SerialNumber": "SER123",
    "DeviceName": "Andrew's iPhone",
}


class CloudConfigurationTests(unittest.TestCase):
    def test_supervised_config_has_required_keys(self):
        cfg = backup.build_cloud_configuration(
            None, supervised=True, organization="Andrew", host_certificate_der=b"\x30\x82CERT"
        )
        self.assertIs(cfg["IsSupervised"], True)
        self.assertIs(cfg["AllowPairing"], True)
        self.assertIs(cfg["CloudConfigurationUIComplete"], True)
        self.assertIs(cfg["ConfigurationWasApplied"], True)
        self.assertIs(cfg["IsMultiUser"], False)
        self.assertIs(cfg["IsMDMUnremovable"], False)
        self.assertEqual(cfg["ConfigurationSource"], 2)
        self.assertEqual(cfg["OrganizationName"], "Andrew")
        self.assertIn("RestoreCompleted", cfg["SkipSetup"])
        self.assertEqual(cfg["SupervisorHostCertificates"], [b"\x30\x82CERT"])
        self.assertIsInstance(cfg["OrganizationMagic"], str)
        self.assertTrue(cfg["OrganizationMagic"])

    def test_no_certificate_removes_certificates_key(self):
        cfg = backup.build_cloud_configuration(
            {"SupervisorHostCertificates": [b"old"]}, supervised=True, organization="Andrew"
        )
        self.assertNotIn("SupervisorHostCertificates", cfg)

    def test_existing_values_are_kept_and_magic_is_reused(self):
        existing = {"OrganizationMagic": "fixed-magic", "SomeOtherKey": "keep-me"}
        cfg = backup.build_cloud_configuration(
            existing, supervised=True, organization="Andrew", host_certificate_der=b"cert"
        )
        self.assertEqual(cfg["OrganizationMagic"], "fixed-magic")
        self.assertEqual(cfg["SomeOtherKey"], "keep-me")
        self.assertNotIn("IsSupervised", existing, "the input dictionary must not be changed")

    def test_unsupervised_config_removes_organization_keys(self):
        existing = {
            "OrganizationName": "x",
            "OrganizationMagic": "m",
            "IsMDMUnremovable": True,
            "SupervisorHostCertificates": [b"c"],
        }
        cfg = backup.build_cloud_configuration(existing, supervised=False)
        self.assertIs(cfg["IsSupervised"], False)
        self.assertEqual(cfg["ConfigurationSource"], 0)
        for key in ("OrganizationName", "OrganizationMagic", "IsMDMUnremovable", "SupervisorHostCertificates"):
            self.assertNotIn(key, cfg)

    def test_details_plist_is_xml_with_is_supervised_true(self):
        cfg = backup.build_cloud_configuration(None, supervised=True, organization="Andrew")
        data = backup.build_details_plist(cfg)
        self.assertTrue(data.startswith(b"<?xml"))
        parsed = plistlib.loads(data)
        self.assertIs(parsed["IsSupervised"], True)
        self.assertEqual(parsed["OrganizationName"], "Andrew")

    def test_domain_path_and_file_id(self):
        self.assertEqual(backup.DOMAIN, "SysSharedContainerDomain-systemgroup.com.apple.configurationprofiles")
        self.assertEqual(backup.DETAILS_REL_PATH, "Library/ConfigurationProfiles/CloudConfigurationDetails.plist")
        expected = hashlib.sha1(f"{backup.DOMAIN}-{backup.DETAILS_REL_PATH}".encode()).hexdigest()
        self.assertEqual(backup.backup_file_id(backup.DOMAIN, backup.DETAILS_REL_PATH), expected)


class BackupBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.udid = MANIFEST["UniqueDeviceID"]
        self.backup_root = backup.write_backup(
            self.root / "backup", self.udid, device_manifest=MANIFEST, organization="Andrew", now=1700000000
        )
        self.device_dir = self.backup_root / self.udid

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        conn = sqlite3.connect(str(self.device_dir / "Manifest.db"))
        try:
            return conn.execute("SELECT fileID, domain, relativePath, flags, file FROM Files").fetchall()
        finally:
            conn.close()

    def test_verify_backup_reports_no_problems(self):
        self.assertEqual(backup.verify_backup(self.backup_root, self.udid), [])

    def test_layout_has_the_four_plists_and_one_payload(self):
        self.assertTrue(self.backup_root.is_dir())
        for name in ("Info.plist", "Manifest.plist", "Manifest.db", "Status.plist"):
            self.assertTrue((self.device_dir / name).is_file(), name)
        file_id = backup.backup_file_id(backup.DOMAIN, backup.DETAILS_REL_PATH)
        self.assertTrue((self.device_dir / file_id[:2] / file_id).is_file())

    def test_status_plist_uses_the_ios27_format(self):
        status = plistlib.loads((self.device_dir / "Status.plist").read_bytes())
        self.assertEqual(status["Version"], "3.3")
        self.assertEqual(status["SnapshotState"], "finished")
        self.assertIs(status["IsFullBackup"], False)
        self.assertEqual(status["BackupState"], "new")

    def test_manifest_plist_uses_the_ios27_format(self):
        manifest = plistlib.loads((self.device_dir / "Manifest.plist").read_bytes())
        self.assertEqual(manifest["Version"], "10.0")
        self.assertEqual(manifest["SystemDomainsVersion"], "24.0")
        self.assertIs(manifest["IsEncrypted"], False)
        self.assertEqual(manifest["BackupKeyBag"], backup.BACKUP_KEY_BAG)
        self.assertTrue(manifest["BackupKeyBag"].startswith(b"VERS"))
        self.assertEqual(manifest["Lockdown"], MANIFEST)

    def test_info_plist_is_an_empty_dictionary(self):
        self.assertEqual(plistlib.loads((self.device_dir / "Info.plist").read_bytes()), {})

    def test_manifest_db_has_directory_rows_and_one_file_row(self):
        rows = self.rows()
        self.assertEqual(len(rows), 4)
        directories = {(r[2], r[3]) for r in rows if r[3] == 2}
        self.assertEqual(
            directories,
            {("", 2), ("Library", 2), ("Library/ConfigurationProfiles", 2)},
        )
        files = [r for r in rows if r[3] == 1]
        self.assertEqual(len(files), 1)
        expected_id = hashlib.sha1(f"{backup.DOMAIN}-{backup.DETAILS_REL_PATH}".encode()).hexdigest()
        file_id, domain, relative_path, flags, blob = files[0]
        self.assertEqual(file_id, expected_id)
        self.assertEqual(domain, backup.DOMAIN)
        self.assertEqual(relative_path, backup.DETAILS_REL_PATH)
        payload = (self.device_dir / file_id[:2] / file_id).read_bytes()
        self.assertEqual(payload, (self.device_dir / "Manifest.db").parent.joinpath(file_id[:2], file_id).read_bytes())
        details = plistlib.loads(payload)
        self.assertIs(details["IsSupervised"], True)
        self.assertEqual(details["OrganizationName"], "Andrew")
        self.assertTrue(all(r[1] == backup.DOMAIN for r in rows))

    def test_file_metadata_is_an_nskeyedarchiver_mbfile(self):
        for file_id, domain, relative_path, flags, blob in self.rows():
            archive = plistlib.loads(blob)
            self.assertEqual(archive["$archiver"], "NSKeyedArchiver")
            self.assertEqual(archive["$version"], 100000)
            objects = archive["$objects"]
            self.assertEqual(objects[archive["$top"]["root"].data], objects[1])
            entry = objects[1]
            self.assertEqual(objects[entry["RelativePath"].data], relative_path)
            self.assertEqual(objects[entry["$class"].data]["$classname"], "MBFile")
            self.assertEqual(entry["UserID"], 501)
            self.assertEqual(entry["GroupID"], 501)
            self.assertGreater(entry["InodeNumber"], 0)
            self.assertEqual(entry["Flags"], 0)
            if flags == 1:
                self.assertEqual(entry["Mode"], 0o100644)
                self.assertEqual(entry["Size"], (self.device_dir / file_id[:2] / file_id).stat().st_size)
                self.assertEqual(entry["ProtectionClass"], 3)
            else:
                self.assertEqual(entry["Mode"], 0o040755)
                self.assertEqual(entry["Size"], 0)
                self.assertEqual(entry["ProtectionClass"], 0)

    def test_directory_inodes_are_unique_and_payloads_only_exist_for_files(self):
        rows = self.rows()
        inodes = []
        for file_id, domain, relative_path, flags, blob in rows:
            archive = plistlib.loads(blob)
            inodes.append(archive["$objects"][1]["InodeNumber"])
            payload = self.device_dir / file_id[:2] / file_id
            if flags == 2:
                self.assertFalse(payload.exists())
        self.assertEqual(len(inodes), len(set(inodes)))

    def test_verify_detects_a_missing_payload(self):
        file_id = backup.backup_file_id(backup.DOMAIN, backup.DETAILS_REL_PATH)
        (self.device_dir / file_id[:2] / file_id).unlink()
        problems = backup.verify_backup(self.backup_root, self.udid)
        self.assertTrue(any("payload" in problem for problem in problems), problems)

    def test_verify_detects_wrong_status_version(self):
        status = plistlib.loads((self.device_dir / "Status.plist").read_bytes())
        status["Version"] = "2.4"
        (self.device_dir / "Status.plist").write_bytes(plistlib.dumps(status))
        problems = backup.verify_backup(self.backup_root, self.udid)
        self.assertTrue(any("3.3" in problem for problem in problems), problems)

    def test_verify_detects_unsupervised_details(self):
        file_id = backup.backup_file_id(backup.DOMAIN, backup.DETAILS_REL_PATH)
        (self.device_dir / file_id[:2] / file_id).write_bytes(plistlib.dumps({"IsSupervised": False}))
        problems = backup.verify_backup(self.backup_root, self.udid)
        self.assertTrue(any("IsSupervised" in problem for problem in problems), problems)

    def test_verify_detects_missing_files(self):
        (self.device_dir / "Manifest.db").unlink()
        problems = backup.verify_backup(self.backup_root, self.udid)
        self.assertIn("missing file: Manifest.db", problems)

    def test_write_backup_rejects_a_bad_udid(self):
        with self.assertRaises(ValueError):
            backup.write_backup(self.root / "bad", "../evil", device_manifest=MANIFEST)
        with self.assertRaises(ValueError):
            backup.write_backup(self.root / "bad", "", device_manifest=MANIFEST)

    def test_manifest_requires_unique_device_id(self):
        with self.assertRaises(ValueError):
            backup.build_manifest_plist({"ProductVersion": "27.2"})


if __name__ == "__main__":
    unittest.main()
