import io
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from supv.report import Reporter, clean_text, make_log_path  # noqa: E402


class ReporterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = Path(self.tmp.name)
        self.stream = io.StringIO()
        self.reporter = Reporter(self.logs / "run.log", stream=self.stream)

    def tearDown(self):
        self.reporter.close()
        self.tmp.cleanup()

    def test_every_helper_prints_a_prefixed_plain_line(self):
        self.reporter.title("iPhone Supervisor: check")
        self.reporter.step(1, "Looking for the iPhone.")
        self.reporter.ok("Found it.")
        self.reporter.info("Plain info.")
        self.reporter.warn("Be careful.")
        self.reporter.error("Exact error.")
        self.reporter.todo("Fill this later.")
        self.reporter.next("Do this next.")
        self.reporter.tool("idevicebackup2 output")
        self.reporter.result_success("All good.")
        self.reporter.result_failed("It broke.")
        self.reporter.result_refused("Stopped.")
        self.reporter.result_not_ready("Not yet.")
        self.reporter.result_action_needed("Do a step.")
        lines = self.stream.getvalue().splitlines()
        expected = [
            "",
            "== iPhone Supervisor: check ==",
            "STEP 1: Looking for the iPhone.",
            "OK: Found it.",
            "INFO: Plain info.",
            "WARNING: Be careful.",
            "ERROR: Exact error.",
            "TODO: Fill this later.",
            "NEXT: Do this next.",
            "TOOL: idevicebackup2 output",
            "RESULT: SUCCESS. All good.",
            "RESULT: FAILED. It broke.",
            "RESULT: REFUSED. Stopped.",
            "RESULT: NOT READY. Not yet.",
            "RESULT: ACTION NEEDED. Do a step.",
        ]
        self.assertEqual(lines, expected)

    def test_log_file_gets_the_same_plain_lines(self):
        self.reporter.title("Test")
        self.reporter.ok("One line.")
        self.reporter.result_success("Done.")
        self.reporter.close()
        logged = (self.logs / "run.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(logged, self.stream.getvalue().splitlines())
        self.assertEqual(logged[2], "OK: One line.")

    def test_control_codes_and_newlines_are_removed(self):
        self.reporter.ok("progress \x1b[32m50%\x1b[0m done\r\nnext")
        line = self.stream.getvalue().splitlines()[0]
        self.assertEqual(line, "OK: progress 50% done next")
        self.assertNotIn("\x1b", line)
        self.assertEqual(clean_text("\x1b[1mbold\x1b[0m"), "bold")

    def test_note_goes_only_to_the_log_file(self):
        self.reporter.note("traceback detail")
        self.assertEqual(self.stream.getvalue(), "")
        self.reporter.close()
        self.assertIn("traceback detail", (self.logs / "run.log").read_text(encoding="utf-8"))


class LogPathTests(unittest.TestCase):
    def test_log_path_has_a_timestamp(self):
        with tempfile.TemporaryDirectory() as name:
            logs = Path(name)
            path = make_log_path(logs, datetime(2026, 12, 31, 9, 8, 7))
            self.assertEqual(path, logs / "supervisor-20261231-090807.log")
            self.assertRegex(path.name, r"^supervisor-\d{8}-\d{6}\.log$")

    def test_log_path_is_unique_for_the_same_second(self):
        with tempfile.TemporaryDirectory() as name:
            logs = Path(name)
            now = datetime(2026, 12, 31, 9, 8, 7)
            first = make_log_path(logs, now)
            first.write_text("x")
            second = make_log_path(logs, now)
            self.assertNotEqual(first, second)
            self.assertEqual(second.name, "supervisor-20261231-090807-2.log")


if __name__ == "__main__":
    unittest.main()
