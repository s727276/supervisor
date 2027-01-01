import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakes import ACK, FakeClock, FakeBackend, ack, supervised_config  # noqa: E402
from supv import mcinstall  # noqa: E402
from supv.errors import DeviceError, ErrorCode  # noqa: E402
from supv.mcinstall import RetryPolicy, parse_reply, supervise_with_retry  # noqa: E402
from supv.report import Reporter  # noqa: E402


class ReplyTests(unittest.TestCase):
    def test_request_shapes(self):
        self.assertEqual(mcinstall.build_get_cloud_configuration_request(), {"RequestType": "GetCloudConfiguration"})
        config = {"IsSupervised": True}
        request = mcinstall.build_set_cloud_configuration_request(config)
        self.assertEqual(request["RequestType"], "SetCloudConfiguration")
        self.assertEqual(request["CloudConfiguration"], {"IsSupervised": True})
        self.assertIsNot(request["CloudConfiguration"], config)
        with self.assertRaises(ValueError):
            mcinstall.build_set_cloud_configuration_request(["not", "a", "dict"])

    def test_parse_acknowledged_with_configuration(self):
        reply = parse_reply({"Status": "Acknowledged", "CloudConfiguration": {"IsSupervised": True}})
        self.assertTrue(reply.acknowledged)
        self.assertEqual(reply.cloud_configuration, {"IsSupervised": True})
        self.assertEqual(reply.errors, [])

    def test_parse_acknowledged_without_configuration(self):
        reply = parse_reply(ack(None))
        self.assertTrue(reply.acknowledged)
        self.assertIsNone(reply.cloud_configuration)

    def test_parse_error_chain_is_readable(self):
        raw = {
            "Status": "Error",
            "ErrorChain": [
                {"ErrorDomain": "MCInstallErrorDomain", "ErrorCode": 5001, "LocalizedDescription": "Device is busy"}
            ],
        }
        reply = parse_reply(raw)
        self.assertFalse(reply.acknowledged)
        self.assertEqual(reply.errors, ["MCInstallErrorDomain error 5001: Device is busy"])
        self.assertIn("Device is busy", reply.error_text())

    def test_parse_not_acknowledged_without_chain(self):
        reply = parse_reply({"Status": "Wait"})
        self.assertFalse(reply.acknowledged)
        self.assertIn("Wait", reply.error_text())

    def test_parse_non_dictionary_reply(self):
        reply = parse_reply("oops")
        self.assertFalse(reply.acknowledged)
        self.assertIsNone(reply.cloud_configuration)
        self.assertTrue(reply.errors)

    def test_already_present_detection(self):
        reply = parse_reply(
            {"Status": "Error", "ErrorChain": [{"ErrorDomain": "MCInstall", "ErrorCode": 14002, "LocalizedDescription": "already present"}]}
        )
        self.assertTrue(mcinstall.is_already_present(reply))
        self.assertFalse(mcinstall.is_already_present(parse_reply({"Status": "Acknowledged"})))

    def test_configuration_is_supervised_requires_boolean_true(self):
        self.assertTrue(mcinstall.configuration_is_supervised({"IsSupervised": True}))
        self.assertFalse(mcinstall.configuration_is_supervised({"IsSupervised": False}))
        self.assertFalse(mcinstall.configuration_is_supervised({"IsSupervised": 1}))
        self.assertFalse(mcinstall.configuration_is_supervised({}))
        self.assertFalse(mcinstall.configuration_is_supervised(None))


class SuperviseRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reporter = Reporter(Path(self.tmp.name) / "test.log", stream=io.StringIO())
        self.clock = FakeClock()
        self.policy = RetryPolicy(timeout_seconds=20, first_delay=1, max_delay=4, backoff=2, pair_wait_seconds=90)

    def tearDown(self):
        self.reporter.close()
        self.tmp.cleanup()

    def output(self):
        return self.reporter.stream.getvalue()

    def run_retry(self, transport, policy=None, make_config=None):
        make_config = make_config or (lambda existing: {"IsSupervised": True, "Sent": True})
        return supervise_with_retry(
            transport, make_config, self.reporter, policy=policy or self.policy, clock=self.clock.clock, sleep=self.clock.sleep
        )

    def test_success_on_first_attempt(self):
        transport = FakeBackend()
        transport.get_script = [ack(None), ack(supervised_config())]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 1)
        self.assertFalse(outcome.already_supervised)
        self.assertEqual(transport.calls, ["get", "set", "get"])
        self.assertIs(transport.sent_configs[0]["IsSupervised"], True)
        self.assertIn("STEP 1: Sending the supervision request to the iPhone.", self.output())
        self.assertIn("OK: The iPhone accepted SetCloudConfiguration.", self.output())
        self.assertIn("OK: GetCloudConfiguration shows IsSupervised=true.", self.output())
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(outcome.final_configuration["IsSupervised"], True)

    def test_already_supervised_skips_set(self):
        transport = FakeBackend()
        transport.always["get"] = ack(supervised_config())
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertTrue(outcome.already_supervised)
        self.assertEqual(outcome.attempts, 1)
        self.assertEqual(transport.calls, ["get"])
        self.assertEqual(transport.sent_configs, [])

    def test_make_config_receives_existing_configuration(self):
        seen = []
        transport = FakeBackend()
        transport.get_script = [ack({"ExistingKey": 1}), ack(supervised_config())]

        def make_config(existing):
            seen.append(existing)
            return {"IsSupervised": True, "Merged": existing}

        outcome = self.run_retry(transport, make_config=make_config)
        self.assertTrue(outcome.success)
        self.assertEqual(seen, [{"ExistingKey": 1}])
        self.assertEqual(transport.sent_configs[0]["Merged"], {"ExistingKey": 1})

    def test_retry_on_not_connected_with_backoff(self):
        transport = FakeBackend()
        transport.get_script = [
            DeviceError(ErrorCode.NOT_CONNECTED, "no device"),
            DeviceError(ErrorCode.NOT_CONNECTED, "no device"),
            ack(None),
            ack(supervised_config()),
        ]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 3)
        self.assertEqual(self.clock.sleeps, [1.0, 2.0])
        self.assertEqual(transport.calls, ["get", "get", "get", "set", "get"])
        self.assertIn("STEP 3: Trying the supervision request again (attempt 3).", self.output())
        self.assertIn("Keep the USB cable connected.", self.output())

    def test_not_paired_pairs_and_continues_without_sleeping(self):
        transport = FakeBackend(paired=False)
        transport.get_script = [DeviceError(ErrorCode.NOT_PAIRED, "not paired"), ack(None), ack(supervised_config())]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(transport.pair_calls, 1)
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(transport.calls, ["get", "pair", "get", "set", "get"])
        self.assertIn("tap Trust, then type your passcode on the iPhone", self.output())
        self.assertIn("OK: Pairing finished. The iPhone trusts this Mac again.", self.output())

    def test_pair_timeout_waits_and_retries(self):
        transport = FakeBackend(paired=False)
        transport.get_script = [DeviceError(ErrorCode.NOT_PAIRED, "not paired"), DeviceError(ErrorCode.NOT_PAIRED, "not paired")]
        transport.pair_script = [DeviceError(ErrorCode.PAIR_TIMEOUT, "no answer"), None]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 3)
        self.assertEqual(transport.pair_calls, 2)
        self.assertEqual(self.clock.sleeps, [1.0])
        self.assertIn("not answered in time", self.output())

    def test_pair_denied_fails_fast(self):
        transport = FakeBackend(paired=False)
        transport.always["get"] = DeviceError(ErrorCode.NOT_PAIRED, "not paired")
        transport.pair_script = [DeviceError(ErrorCode.PAIR_DENIED, "denied")]
        outcome = self.run_retry(transport)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.attempts, 1)
        self.assertIn("declined", outcome.message)
        self.assertEqual(self.clock.sleeps, [])

    def test_locked_device_waits_and_reports_passcode_step(self):
        transport = FakeBackend()
        transport.get_script = [DeviceError(ErrorCode.LOCKED, "locked"), ack(None), ack(supervised_config())]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(self.clock.sleeps, [1.0])
        self.assertIn("type your passcode to unlock it", self.output())

    def test_readback_without_supervision_retries(self):
        transport = FakeBackend()
        transport.get_script = [
            ack(None),
            ack({"IsSupervised": False}),
            ack(None),
            ack(supervised_config()),
        ]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(transport.calls, ["get", "set", "get", "get", "set", "get"])
        self.assertEqual(self.clock.sleeps, [1.0])
        self.assertIn("does not show IsSupervised=true yet", self.output())

    def test_set_not_acknowledged_reports_error_and_retries(self):
        transport = FakeBackend()
        transport.get_script = [ack(None), ack(None), ack(supervised_config())]
        transport.set_script = [
            {
                "Status": "Error",
                "ErrorChain": [
                    {"ErrorDomain": "MCInstallErrorDomain", "ErrorCode": 5001, "LocalizedDescription": "Device is busy"}
                ],
            },
            ACK,
        ]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(self.clock.sleeps, [1.0])
        self.assertIn("MCInstallErrorDomain error 5001: Device is busy", self.output())

    def test_already_present_and_not_supervised_fails_without_erase(self):
        transport = FakeBackend()
        transport.always["get"] = ack(None)
        transport.set_script = [
            {
                "Status": "Error",
                "ErrorChain": [
                    {"ErrorDomain": "MCInstall", "ErrorCode": 14002, "LocalizedDescription": "already present"}
                ],
            }
        ]
        outcome = self.run_retry(transport)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.attempts, 1)
        self.assertIn("already on the iPhone", outcome.message)
        self.assertIn("never erases", outcome.message)
        self.assertEqual(self.clock.sleeps, [])

    def test_already_present_but_supervised_is_success(self):
        transport = FakeBackend()
        transport.get_script = [ack(None), ack(supervised_config())]
        transport.set_script = [
            {
                "Status": "Error",
                "ErrorChain": [{"ErrorDomain": "MCInstall", "ErrorCode": 14002, "LocalizedDescription": "already present"}],
            }
        ]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertTrue(outcome.already_supervised)
        self.assertEqual(outcome.attempts, 1)

    def test_timeout_gives_up_with_plain_message(self):
        transport = FakeBackend()
        transport.always["get"] = DeviceError(ErrorCode.NOT_CONNECTED, "no device")
        policy = RetryPolicy(timeout_seconds=10, first_delay=1, max_delay=4, backoff=2)
        outcome = self.run_retry(transport, policy=policy)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.attempts, 4)
        self.assertEqual(self.clock.sleeps, [1.0, 2.0, 4.0])
        self.assertEqual(outcome.elapsed_seconds, 7.0)
        self.assertIn("Gave up after 7 seconds and 4 attempts", outcome.message)
        self.assertIn("Last message:", outcome.message)
        self.assertEqual(transport.sent_configs, [])

    def test_get_reply_not_acknowledged_is_retried(self):
        transport = FakeBackend()
        transport.get_script = [{"Status": "Error", "ErrorChain": [{"ErrorDomain": "D", "ErrorCode": 7}]}]
        outcome = self.run_retry(transport)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.attempts, 2)
        self.assertIn("D error 7", self.output())


if __name__ == "__main__":
    unittest.main()
