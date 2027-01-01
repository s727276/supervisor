"""Folders and saved settings (the MDM server URL and organization name)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "iPhoneSupervisor"
DEFAULT_ORGANIZATION = "Andrew"


@dataclass
class Paths:
    logs_dir: Path
    data_dir: Path

    @classmethod
    def for_home(cls, home=None) -> "Paths":
        home = Path(home) if home is not None else Path.home()
        return cls(
            logs_dir=home / "Downloads" / "supervisor",
            data_dir=home / "Library" / "Application Support" / APP_NAME,
        )

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "settings.json"

    @property
    def identity_path(self) -> Path:
        return self.data_dir / "supervisor-identity.pem"

    @property
    def venv_dir(self) -> Path:
        return self.data_dir / ".venv"


class Settings:
    """Saved settings. The Apple ID password is never stored here or anywhere."""

    def __init__(self, path: Path, server_url=None, organization: str = DEFAULT_ORGANIZATION):
        self.path = Path(path)
        self.server_url = server_url or None
        self.organization = (organization or DEFAULT_ORGANIZATION).strip() or DEFAULT_ORGANIZATION

    @classmethod
    def load(cls, path: Path) -> "Settings":
        path = Path(path)
        data = {}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
        server_url = data.get("server_url")
        if not isinstance(server_url, str) or not server_url.strip():
            server_url = None
        organization = data.get("organization")
        if not isinstance(organization, str) or not organization.strip():
            organization = DEFAULT_ORGANIZATION
        return cls(path, server_url=server_url, organization=organization)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"server_url": self.server_url, "organization": self.organization}
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
