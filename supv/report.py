"""Plain text output and plain text log files. No colour, no cursor tricks."""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def clean_text(text) -> str:
    """Remove terminal control codes and line breaks so one call prints one line."""
    value = _ANSI_RE.sub("", str(text))
    value = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return value.rstrip()


def make_log_path(logs_dir: Path, now: datetime | None = None) -> Path:
    """Return a new timestamped log file path inside logs_dir."""
    now = now or datetime.now()
    logs_dir = Path(logs_dir)
    base = "supervisor-" + now.strftime("%Y%m%d-%H%M%S")
    candidate = logs_dir / (base + ".log")
    number = 2
    while candidate.exists():
        candidate = logs_dir / f"{base}-{number}.log"
        number += 1
    return candidate


class Reporter:
    """Writes every line to the screen and to the plain text log file."""

    def __init__(self, log_path: Path, stream=None):
        self.log_path = Path(log_path)
        self.stream = stream if stream is not None else sys.stdout
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "a", encoding="utf-8")

    def line(self, text: str = "") -> None:
        value = clean_text(text)
        self.stream.write(value + "\n")
        self.stream.flush()
        self._log.write(value + "\n")
        self._log.flush()

    def note(self, text: str) -> None:
        """Write extra detail to the log file only."""
        self._log.write(str(text).rstrip("\n") + "\n")
        self._log.flush()

    def title(self, text: str) -> None:
        self.line("")
        self.line("== " + text + " ==")

    def step(self, number: int, text: str) -> None:
        self.line(f"STEP {number}: {text}")

    def ok(self, text: str) -> None:
        self.line("OK: " + text)

    def info(self, text: str) -> None:
        self.line("INFO: " + text)

    def warn(self, text: str) -> None:
        self.line("WARNING: " + text)

    def error(self, text: str) -> None:
        self.line("ERROR: " + text)

    def todo(self, text: str) -> None:
        self.line("TODO: " + text)

    def next(self, text: str) -> None:
        self.line("NEXT: " + text)

    def tool(self, text: str) -> None:
        self.line("TOOL: " + text)

    def result_success(self, text: str) -> None:
        self.line("RESULT: SUCCESS. " + text)

    def result_failed(self, text: str) -> None:
        self.line("RESULT: FAILED. " + text)

    def result_refused(self, text: str) -> None:
        self.line("RESULT: REFUSED. " + text)

    def result_not_ready(self, text: str) -> None:
        self.line("RESULT: NOT READY. " + text)

    def result_action_needed(self, text: str) -> None:
        self.line("RESULT: ACTION NEEDED. " + text)

    def close(self) -> None:
        try:
            self._log.close()
        except OSError:
            pass
