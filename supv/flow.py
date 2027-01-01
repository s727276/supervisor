"""Command flows: check, pair, prepare, supervise, status, and enroll.

Every line is plain text and goes to the screen and to the log file. One iPhone
step is printed at a time.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from .backup import verify_backup, write_backup
from .device import RESTORE_FLAGS
from .enroll import (
    EnrollError,
    describe_mdm_profile,
    fetch_enrollment_profile,
    normalize_server_url,
    placeholder_text,
)
from .errors import DeviceError, ErrorCode, describe_error
from .mcinstall import (
    RetryPolicy,
    build_cloud_configuration_placeholder,
)


def _unused(*args, **kwargs):
    raise NotImplementedError
