"""Build the small backup that holds only CloudConfigurationDetails.plist.

iOS 27 reads the modern backup layout: Status.plist version 3.3, Manifest.db
(SQLite) and Manifest.plist version 10.0 with a Lockdown dictionary from the
device. The payload file lives at <backup>/<udid>/<fileID[:2]>/<fileID>.
"""

from __future__ import annotations

import base64
import hashlib
import os
import plistlib
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

DOMAIN = "SysSharedContainerDomain-systemgroup.com.apple.configurationprofiles"
DETAILS_REL_PATH = "Library/ConfigurationProfiles/CloudConfigurationDetails.plist"

DEVICE_MANIFEST_KEYS = (
    "ProductVersion",
    "ProductType",
    "DeviceClass",
    "BuildVersion",
    "UniqueDeviceID",
    "SerialNumber",
    "DeviceName",
)

MOBILE_UID = 501
MOBILE_GID = 501
SYS_IFREG = 0o100000
SYS_IFDIR = 0o040000

# Setup panes to skip once supervision is on. The device skips panes it does
# not know, so the full list from pymobiledevice3's supervise() is safe.
SKIP_SETUP_PANES = [
    "Location", "Restore", "SIMSetup", "Android", "AppleID", "IntendedUser",
    "TOS", "Siri", "ScreenTime", "Diagnostics", "SoftwareUpdate", "Passcode",
    "Biometric", "Payment", "Zoom", "DisplayTone",
    "MessagingActivationUsingPhoneNumber", "HomeButtonSensitivity",
    "CloudStorage", "ScreenSaver", "TapToSetup", "Keyboard",
    "PreferredLanguage", "SpokenLanguage", "WatchMigration", "OnBoarding",
    "TVProviderSignIn", "TVHomeScreenSync", "Privacy", "TVRoom",
    "iMessageAndFaceTime", "AppStore", "Safety", "Multitasking", "ActionButton",
    "TermsOfAddress", "AccessibilityAppearance", "Welcome", "Appearance",
    "RestoreCompleted", "UpdateCompleted", "WiFi", "Display", "Tone",
    "LanguageAndLocale", "TouchID", "TrueToneDisplay", "FileVault",
    "iCloudStorage", "iCloudDiagnostics", "Registration",
    "DeviceToDeviceMigration", "UnlockWithWatch", "Accessibility", "All",
    "ExpressLanguage", "Language", "N/A", "Region", "Avatar",
    "DeviceProtection", "Key", "LockdownMode", "Wallpaper", "PrivacySubtitle",
    "SecuritySubtitle", "DataSubtitle", "AppleIDSubtitle", "AppearanceSubtitle",
    "PreferredLang", "OnboardingSubtitle", "AppleTVSubtitle", "Intelligence",
    "WebContentFiltering", "CameraButton", "AdditionalPrivacySettings",
    "EnableLockdownMode", "OSShowcase", "SafetyAndHandling", "Tips",
    "AgeBasedSafetySettings", "LiquidGlass", "AgeAssurance",
    "DeviceFeaturesTour",
]

# Key bag copied from the public partial-backup recipe used by Cowabunga Lite
# and GoldenNugget. The backup is not encrypted; the key bag is required for
# the device to accept the restore.
BACKUP_KEY_BAG = base64.b64decode(
    """
    VkVSUwAAAAQAAAAFVFlQRQAAAAQAAAABVVVJRAAAABDud41d1b9NBICR1BH9JfVtSE1D
    SwAAACgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAV1JBUAAA
    AAQAAAAAU0FMVAAAABRY5Ne2bthGQ5rf4O3gikep1e6tZUlURVIAAAAEAAAnEFVVSUQA
    AAAQB7R8awiGR9aba1UuVahGPENMQVMAAAAEAAAAAVdSQVAAAAAEAAAAAktUWVAAAAAE
    AAAAAFdQS1kAAAAoN3kQAJloFg+ukEUY+v5P+dhc/Welw/oucsyS40UBh67ZHef5ZMk9
    UVVVSUQAAAAQgd0cg0hSTgaxR3PVUbcEkUNMQVMAAAAEAAAAAldSQVAAAAAEAAAAAktU
    WVAAAAAEAAAAAFdQS1kAAAAoMiQTXx0SJlyrGJzdKZQ+SfL124w+2Tf/3d1R2i9yNj9z
    ZCHNJhnorVVVSUQAAAAQf7JFQiBOS12JDD7qwKNTSkNMQVMAAAAEAAAAA1dSQVAAAAAE
    AAAAAktUWVAAAAAEAAAAAFdQS1kAAAAoSEelorROJA46ZUdwDHhMKiRguQyqHukotrxh
    jIfqiZ5ESBXX9txi51VVSUQAAAAQfF0G/837QLq01xH9+66vx0NMQVMAAAAEAAAABFdS
    QVAAAAAEAAAAAktUWVAAAAAEAAAAAFdQS1kAAAAol0BvFhd5bu4Hr75XqzNf4g0fMqZA
    ie6OxI+x/pgm6Y95XW17N+ZIDVVVSUQAAAAQimkT2dp1QeadMu1KhJKNTUNMQVMAAAAE
    AAAABVdSQVAAAAAEAAAAA0tUWVAAAAAEAAAAAFdQS1kAAAAo2N2DZarQ6GPoWRgTiy/t
    djKArOqTaH0tPSG9KLbIjGTOcLodhx23xFVVSUQAAAAQQV37JVZHQFiKpoNiGmT6+ENM
    QVMAAAAEAAAABldSQVAAAAAEAAAAA0tUWVAAAAAEAAAAAFdQS1kAAAAofe2QSvDC2cV7
    Etk4fSBbgqDx5ne/z1VHwmJ6NdVrTyWi80Sy869DM1VVSUQAAAAQFzkdH+VgSOmTj3yE
    cfWmMUNMQVMAAAAEAAAAB1dSQVAAAAAEAAAAA0tUWVAAAAAEAAAAAFdQS1kAAAAo7kLY
    PQ/DnHBERGpaz37eyntIX/XzovsS0mpHW3SoHvrb9RBgOB+WblVVSUQAAAAQEBpgKOz9
    Tni8F9kmSXd0sENMQVMAAAAEAAAACFdSQVAAAAAEAAAAA0tUWVAAAAAEAAAAAFdQS1kA
    AAAo5mxVoyNFgPMzphYhm1VG8Fhsin/xX+r6mCd9gByF5SxeolAIT/ICF1VVSUQAAAAQ
    rfKB2uPSQtWh82yx6w4BoUNMQVMAAAAEAAAACVdSQVAAAAAEAAAAA0tUWVAAAAAEAAAA
    AFdQS1kAAAAo5iayZBwcRa1c1MMx7vh6lOYux3oDI/bdxFCW1WHCQR/Ub1MOv+QaYFVV
    SUQAAAAQiLXvK3qvQza/mea5inss/0NMQVMAAAAEAAAACldSQVAAAAAEAAAAA0tUWVAA
    AAAEAAAAAFdQS1kAAAAoD2wHX7KriEe1E31z7SQ7/+AVymcpARMYnQgegtZD0Mq2U55u
    xwNr2FVVSUQAAAAQ/Q9feZxLS++qSe/a4emRRENMQVMAAAAEAAAAC1dSQVAAAAAEAAAA
    A0tUWVAAAAAEAAAAAFdQS1kAAAAocYda2jyYzzSKggRPw/qgh6QPESlkZedgDUKpTr4Z
    Z8FDgd7YoALY1g==
    """
)

MANIFEST_DB_SCHEMA = """
CREATE TABLE Files (fileID TEXT PRIMARY KEY,
                    domain TEXT, relativePath TEXT,
                    flags INTEGER, file BLOB);
CREATE TABLE Properties (key TEXT PRIMARY KEY, value BLOB);
CREATE INDEX FilesDomainsRelativePathIdx ON Files(domain, relativePath);
CREATE INDEX FilesFlagsIdx ON Files(flags);
CREATE INDEX FilesRelativePathIdx ON Files(relativePath);
"""


def build_cloud_configuration(
    existing: Optional[dict] = None,
    *,
    supervised: bool = True,
    organization: str = "",
    host_certificate_der: Optional[bytes] = None,
) -> dict:
    """Build the cloud configuration dictionary sent to MCInstall or saved in the backup."""
    config = dict(existing) if isinstance(existing, dict) else {}
    config["AllowPairing"] = True
    config["CloudConfigurationUIComplete"] = True
    config["ConfigurationWasApplied"] = True
    config["IsSupervised"] = bool(supervised)
    config["IsMultiUser"] = False
    config["PostSetupProfileWasInstalled"] = True
    config["SkipSetup"] = list(SKIP_SETUP_PANES)
    if supervised:
        config["ConfigurationSource"] = 2
        config["IsMDMUnremovable"] = False
        if organization:
            config["OrganizationName"] = organization
            magic = config.get("OrganizationMagic")
            if not isinstance(magic, str) or not magic:
                config["OrganizationMagic"] = str(uuid.uuid4())
        if host_certificate_der:
            config["SupervisorHostCertificates"] = [bytes(host_certificate_der)]
        else:
            config.pop("SupervisorHostCertificates", None)
    else:
        config["ConfigurationSource"] = 0
        for key in ("OrganizationName", "OrganizationMagic", "IsMDMUnremovable", "SupervisorHostCertificates"):
            config.pop(key, None)
    return config


def build_details_plist(config: dict) -> bytes:
    """Serialize the cloud configuration to the XML plist stored in the backup."""
    return plistlib.dumps(dict(config), fmt=plistlib.FMT_XML, sort_keys=True)


def backup_file_id(domain: str, relative_path: str) -> str:
    """The file ID used by the backup format: SHA1 of domain, dash, relative path."""
    return hashlib.sha1(f"{domain}-{relative_path}".encode("utf-8")).hexdigest()


def _inode_for(domain: str, relative_path: str) -> int:
    digest = hashlib.sha1(f"inode:{domain}-{relative_path}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 62) - 1) or 1


@dataclass
class BackupEntry:
    domain: str
    relative_path: str
    is_directory: bool
    payload: bytes = b""
    mode: int = 0o644
    protection_class: int = 3
    inode: int = 1
    uid: int = MOBILE_UID
    gid: int = MOBILE_GID
    mtime: int = 0

    @property
    def flags(self) -> int:
        return 2 if self.is_directory else 1

    @property
    def file_id(self) -> str:
        return backup_file_id(self.domain, self.relative_path)

    @property
    def full_mode(self) -> int:
        return (SYS_IFDIR if self.is_directory else SYS_IFREG) | self.mode


def build_backup_entries(plist_bytes: bytes, *, now: Optional[int] = None) -> list[BackupEntry]:
    """Return the directory rows and the one file row for the configuration profiles domain."""
    mtime = int(now if now is not None else datetime.now().timestamp())
    entries = [
        BackupEntry(
            domain=DOMAIN,
            relative_path="",
            is_directory=True,
            mode=0o755,
            protection_class=0,
            inode=_inode_for(DOMAIN, ""),
            mtime=mtime,
        )
    ]
    prefix = ""
    for part in DETAILS_REL_PATH.split("/")[:-1]:
        prefix = f"{prefix}/{part}" if prefix else part
        entries.append(
            BackupEntry(
                domain=DOMAIN,
                relative_path=prefix,
                is_directory=True,
                mode=0o755,
                protection_class=0,
                inode=_inode_for(DOMAIN, prefix),
                mtime=mtime,
            )
        )
    entries.append(
        BackupEntry(
            domain=DOMAIN,
            relative_path=DETAILS_REL_PATH,
            is_directory=False,
            payload=bytes(plist_bytes),
            mode=0o644,
            protection_class=3,
            inode=_inode_for(DOMAIN, DETAILS_REL_PATH),
            mtime=mtime,
        )
    )
    return entries


def mb_file_blob(entry: BackupEntry) -> bytes:
    """Encode one Files.file value as the NSKeyedArchiver MBFile blob the device writes."""
    archive = {
        "$version": 100000,
        "$archiver": "NSKeyedArchiver",
        "$top": {"root": plistlib.UID(1)},
        "$objects": [
            None,
            {
                "LastModified": entry.mtime,
                "Flags": 0,
                "GroupID": entry.gid,
                "$class": plistlib.UID(3),
                "LastStatusChange": entry.mtime,
                "RelativePath": plistlib.UID(2),
                "Birth": entry.mtime,
                "Size": 0 if entry.is_directory else len(entry.payload),
                "InodeNumber": entry.inode,
                "Mode": entry.full_mode,
                "UserID": entry.uid,
                "ProtectionClass": 0 if entry.is_directory else entry.protection_class,
            },
            entry.relative_path,
            {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]},
        ],
    }
    return plistlib.dumps(archive, fmt=plistlib.FMT_BINARY)


def write_manifest_db(path: Path, entries: list[BackupEntry]) -> None:
    path = Path(path)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    try:
        cur = conn.cursor()
        cur.executescript(MANIFEST_DB_SCHEMA)
        cur.executemany(
            "INSERT OR REPLACE INTO Files (fileID, domain, relativePath, flags, file) VALUES (?, ?, ?, ?, ?)",
            [(e.file_id, e.domain, e.relative_path, e.flags, mb_file_blob(e)) for e in entries],
        )
        conn.commit()
    finally:
        conn.close()


def build_manifest_plist(device_manifest: dict) -> bytes:
    if not isinstance(device_manifest, dict) or not device_manifest.get("UniqueDeviceID"):
        raise ValueError("device_manifest must include UniqueDeviceID")
    manifest = {
        "BackupKeyBag": BACKUP_KEY_BAG,
        "IsEncrypted": False,
        "Lockdown": {key: device_manifest[key] for key in DEVICE_MANIFEST_KEYS if key in device_manifest},
        "SystemDomainsVersion": "24.0",
        "Version": "10.0",
    }
    return plistlib.dumps(manifest, fmt=plistlib.FMT_XML, sort_keys=True)


def build_status_plist() -> bytes:
    status = {
        "BackupState": "new",
        "Date": datetime(1970, 1, 1),
        "IsFullBackup": False,
        "SnapshotState": "finished",
        "UUID": "00000000-0000-0000-0000-000000000000",
        "Version": "3.3",
    }
    return plistlib.dumps(status, fmt=plistlib.FMT_XML, sort_keys=True)


def backup_device_dir(backup_root: Path, udid: str) -> Path:
    return Path(backup_root) / str(udid)


def write_backup(
    dest_root: Path,
    udid: str,
    *,
    device_manifest: dict,
    organization: str = "",
    host_certificate_der: Optional[bytes] = None,
    now: Optional[int] = None,
) -> Path:
    """Write the small backup under dest_root/<udid> and return dest_root.

    dest_root is the folder to pass to: idevicebackup2 restore ... <dest_root>
    """
    udid = str(udid).strip()
    if not udid or "/" in udid or "\\" in udid or udid in (".", ".."):
        raise ValueError("The device UDID is not valid.")
    config = build_cloud_configuration(
        None,
        supervised=True,
        organization=organization,
        host_certificate_der=host_certificate_der,
    )
    plist_bytes = build_details_plist(config)
    entries = build_backup_entries(plist_bytes, now=now)
    device_dir = backup_device_dir(dest_root, udid)
    device_dir.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        if not entry.is_directory:
            payload_path = device_dir / entry.file_id[:2] / entry.file_id
            payload_path.parent.mkdir(parents=True, exist_ok=True)
            payload_path.write_bytes(entry.payload)
    write_manifest_db(device_dir / "Manifest.db", entries)
    (device_dir / "Manifest.plist").write_bytes(build_manifest_plist(device_manifest))
    (device_dir / "Status.plist").write_bytes(build_status_plist())
    (device_dir / "Info.plist").write_bytes(plistlib.dumps({}))
    return Path(dest_root)


def verify_backup(backup_root: Path, udid: str) -> list[str]:
    """Check the backup folder before it is sent to the iPhone. Returns a list of problems."""
    problems: list[str] = []
    device_dir = backup_device_dir(backup_root, udid)
    for name in ("Info.plist", "Manifest.plist", "Manifest.db", "Status.plist"):
        if not (device_dir / name).is_file():
            problems.append(f"missing file: {name}")
    if problems:
        return problems

    try:
        info = plistlib.loads((device_dir / "Info.plist").read_bytes())
        if info != {}:
            problems.append("Info.plist is not empty")
    except Exception as exc:
        problems.append(f"Info.plist cannot be read: {exc}")

    try:
        status = plistlib.loads((device_dir / "Status.plist").read_bytes())
        if status.get("Version") != "3.3":
            problems.append("Status.plist Version is not 3.3")
        if status.get("SnapshotState") != "finished":
            problems.append("Status.plist SnapshotState is not finished")
        if status.get("IsFullBackup") is not False:
            problems.append("Status.plist IsFullBackup is not false")
    except Exception as exc:
        problems.append(f"Status.plist cannot be read: {exc}")

    try:
        manifest = plistlib.loads((device_dir / "Manifest.plist").read_bytes())
        if manifest.get("Version") != "10.0":
            problems.append("Manifest.plist Version is not 10.0")
        if manifest.get("IsEncrypted") is not False:
            problems.append("Manifest.plist IsEncrypted is not false")
        if not isinstance(manifest.get("Lockdown"), dict) or not manifest["Lockdown"].get("UniqueDeviceID"):
            problems.append("Manifest.plist Lockdown has no UniqueDeviceID")
        if not manifest.get("BackupKeyBag"):
            problems.append("Manifest.plist has no BackupKeyBag")
    except Exception as exc:
        problems.append(f"Manifest.plist cannot be read: {exc}")

    try:
        conn = sqlite3.connect(f"file:{device_dir / 'Manifest.db'}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT fileID, domain, relativePath, flags, file FROM Files").fetchall()
        finally:
            conn.close()
    except Exception as exc:
        problems.append(f"Manifest.db cannot be read: {exc}")
        return problems

    target_id = backup_file_id(DOMAIN, DETAILS_REL_PATH)
    target_rows = [row for row in rows if row[0] == target_id]
    if len(target_rows) != 1:
        problems.append("Manifest.db has no row for CloudConfigurationDetails.plist")
        return problems
    file_id, domain, relative_path, flags, blob = target_rows[0]
    if domain != DOMAIN or relative_path != DETAILS_REL_PATH or flags != 1:
        problems.append("Manifest.db row for CloudConfigurationDetails.plist has wrong domain, path, or flags")
    if not isinstance(blob, bytes) or not blob:
        problems.append("Manifest.db row for CloudConfigurationDetails.plist has no file metadata")
    else:
        try:
            archive = plistlib.loads(blob)
            if archive.get("$archiver") != "NSKeyedArchiver":
                problems.append("Manifest.db file metadata is not an NSKeyedArchiver archive")
        except Exception as exc:
            problems.append(f"Manifest.db file metadata cannot be read: {exc}")
    for directory in ("", "Library", "Library/ConfigurationProfiles"):
        if not any(row[1] == DOMAIN and row[2] == directory and row[3] == 2 for row in rows):
            problems.append(f"Manifest.db has no directory row for: {directory or 'the domain root'}")
    payload_path = device_dir / file_id[:2] / file_id
    if not payload_path.is_file():
        problems.append("the payload file for CloudConfigurationDetails.plist is missing")
    else:
        try:
            details = plistlib.loads(payload_path.read_bytes())
            if details.get("IsSupervised") is not True:
                problems.append("CloudConfigurationDetails.plist does not have IsSupervised true")
        except Exception as exc:
            problems.append(f"CloudConfigurationDetails.plist cannot be read: {exc}")
    return problems
