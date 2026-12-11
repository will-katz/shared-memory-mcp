"""Unit tests for IBWAKE payload and gated SNS publish helper."""
import os
import unittest
from unittest import mock

from hosted.wake import wake_payload, wake_publish


class WakePayload(unittest.TestCase):
    def setUp(self):
        self.secret = "test-wake-secret-32chars-minimum!!"
        self.dest = "+15551234567"

    def test_round_trip(self):
        body = wake_payload.build_body(self.secret, self.dest, "Atlas Room guests", ts=1_700_000_000)
        parsed = wake_payload.verify_body(self.secret, self.dest, body, now=1_700_000_000)
        self.assertEqual(parsed["hint"], "Atlas Room guests")
        self.assertEqual(parsed["ts"], 1_700_000_000)
        self.assertIn("IBWAKE v1", body)
        self.assertIn(wake_payload.RECALL_URL, body)

    def test_rejects_tampered_hmac(self):
        body = wake_payload.build_body(self.secret, self.dest, "Cedar Hall", ts=1_700_000_100)
        bad = body.replace(body.split()[3], "deadbeefcafe", 1)
        with self.assertRaises(ValueError):
            wake_payload.verify_body(self.secret, self.dest, bad, now=1_700_000_100)

    def test_rejects_skew(self):
        body = wake_payload.build_body(self.secret, self.dest, "venue", ts=1_700_000_000)
        with self.assertRaises(ValueError):
            wake_payload.verify_body(self.secret, self.dest, body, now=1_700_000_000 + 301)

    def test_fingerprint(self):
        self.assertEqual(wake_payload.fingerprint_e164(self.dest), "****4567")


class WakePublishGate(unittest.TestCase):
    def setUp(self):
        self.env = {
            "WAKE_SECRET": "test-wake-secret-32chars-minimum!!",
            "INSTINCT_E164": "+15551234567",
            "SNS_ORIGINATION_NUMBER": "+18005550199",
            "AWS_REGION": "us-east-1",
        }

    def test_dry_run_never_calls_sns(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            os.environ.pop("SMS_SEND_ENABLED", None)
            with mock.patch.object(wake_publish, "live_publish") as live:
                result = wake_publish.dry_run("Atlas Room guests")
                live.assert_not_called()
            self.assertEqual(result["mode"], "dry-run")
            self.assertFalse(result["sns_called"])
            self.assertEqual(result["destination_fingerprint"], "****4567")
            self.assertIn("IBWAKE v1", result["body"])

    def test_live_refuses_without_flag(self):
        with mock.patch.dict(os.environ, {**self.env, "SMS_SEND_ENABLED": "false"}, clear=False):
            with self.assertRaises(RuntimeError):
                wake_publish.live_publish("Atlas Room guests")

    def test_cli_default_is_dry_run(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            os.environ.pop("SMS_SEND_ENABLED", None)
            with mock.patch("hosted.wake.wake_publish.live_publish") as live:
                code = wake_publish.main(["--query", "Atlas Room guests"])
                live.assert_not_called()
            self.assertEqual(code, 0)

    def test_cli_live_flag_still_blocked_without_env(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            os.environ.pop("SMS_SEND_ENABLED", None)
            code = wake_publish.main(["--query", "Atlas Room guests", "--i-understand-live-sms"])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
