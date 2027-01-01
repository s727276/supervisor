"""Shared fakes for the mock tests. No USB device and no network are used."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from supv.device import DeviceInfo, IdentityResult  # noqa: E402
from supv.errors import DeviceError, ErrorCode  # noqa: E402
from supv.flow import App  # noqa: E402
from supv.report import Reporter  # noqa: E402
from supv.settings import Paths, Settings  # noqa: E402

ACK = {"Status": "Acknowledged"}


def ack(config=None):
    reply = {"Status": "Acknowledged"}
    if config is not None:
        reply["CloudConfiguration"] = dict(config)
    return reply


def supervised_config(organization="Andrew"):
    return {"IsSupervised": True, "OrganizationName": organization, "AllowPairing": True}


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeBackend:
    """Scripted device backend. Scripts are consumed first; then 'always' applies; then defaults."""

    def __init__(self, **device_overrides):
        device = dict(
            name="Andrew's iPhone",
            product_type="iPhone12,8",
            product_version="27.2",
            build_version="24C105",
            udid="00008101-TESTUDID",
            serial="SERIAL123",
            device_class="iPhone",
            locked=False,
            paired=True,
        )
        device.update(device_overrides)
        self.device = DeviceInfo(**device)
        self.calls = []
        self.get_script = []
        self.set_script = []
        self.pair_script = []
        self.info_script = []
        self.always = {}
        self.info_error = None
        self.pair_calls = 0
        self.sent_configs = []
        self.cloud_config = None
        self.get_error = None
        self.set_error = None
        self.profile_list = {"Status": "Acknowledged", "ProfileMetadata": {}}
        self.profile_list_error = None
        self.restores = []
        self.restore_lines = []
        self.restore_error = None
        self.installed = []
        self.install_error = None
        self.identity = IdentityResult(created=True, certificate_der=b"CERT-DER")
        self.identity_error = None
        self.identity_calls = []

    def _scripted(self, queue, name, default):
        if queue:
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                return item()
            return item
        if name in self.always:
            item = self.always[name]
            if isinstance(item, BaseException):
                raise item
            return item
        return default()

    def info(self):
        self.calls.append("info")
        if self.info_script:
            item = self.info_script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        if self.info_error:
            raise self.info_error
        return self.device

    def pair(self, timeout=90):
        self.calls.append("pair")
        self.pair_calls += 1

        def default_pair():
            self.device.paired = True
            return self.device

        return self._scripted(self.pair_script, "pair", default_pair)

    def get_cloud_configuration(self):
        self.calls.append("get")

        def default_get():
            if self.cloud_config is None:
                return ack(None)
            return ack(self.cloud_config)

        return self._scripted(self.get_script, "get", default_get)

    def set_cloud_configuration(self, cloud_configuration):
        self.calls.append("set")
        self.sent_configs.append(dict(cloud_configuration))

        def default_set():
            self.cloud_config = dict(cloud_configuration)
            return ack(None)

        return self._scripted(self.set_script, "set", default_set)

    def get_profile_list(self):
        self.calls.append("profile_list")
        if self.profile_list_error:
            raise self.profile_list_error
        return self.profile_list

    def ensure_identity(self, identity_path, organization):
        self.calls.append("identity")
        self.identity_calls.append((Path(identity_path), organization))
        if self.identity_error:
            raise self.identity_error
        return self.identity

    def install_profile(self, profile_path, keybag_path):
        self.calls.append("install_profile")
        self.installed.append((Path(profile_path), Path(keybag_path)))
        if self.install_error:
            raise self.install_error

    def restore(self, backup_root, udid, on_line=None):
        self.calls.append("restore")
        self.restores.append((Path(backup_root), udid))
        for line in self.restore_lines:
            if on_line:
                on_line(line)
        if self.restore_error:
            raise self.restore_error


def make_app(tmp_path: Path, backend=None, *, yes=True, answers=None, fetch_profile=None, timeout_seconds=20.0, server_url=None, settings=None):
    backend = backend or FakeBackend()
    paths = Paths.for_home(tmp_path)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    stream = io.StringIO()
    reporter = Reporter(paths.logs_dir / "test.log", stream=stream)
    settings = settings or Settings(paths.settings_path, server_url=server_url)
    remaining = list(answers or [])

    def input_fn(prompt):
        stream.write(prompt + "\n")
        if remaining:
            return remaining.pop(0)
        return ""

    clock = FakeClock()
    app = App(
        backend,
        reporter,
        settings,
        paths,
        yes=yes,
        input_fn=input_fn,
        sleep=clock.sleep,
        clock=clock.clock,
        fetch_profile=fetch_profile,
        timeout_seconds=timeout_seconds,
    )
    return SimpleNamespace(
        app=app,
        backend=backend,
        reporter=reporter,
        paths=paths,
        settings=settings,
        stream=stream,
        clock=clock,
        tmp_path=tmp_path,
        output=lambda: stream.getvalue(),
    )
