"""Exercise both Cloudflare transports without sending mail."""

import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from src.features.membership.services import registration_email as mail


EMAIL = "member+test@example.org"
TOKEN = "ab_-" * 16
WORKER_URL = "http://broadinno-email.internal/send"
REST = {
    "CLOUDFLARE_EMAIL_ACCOUNT_ID": "a" * 32,
    "CLOUDFLARE_EMAIL_API_TOKEN": "private-test-key",
    "MEMBERSHIP_PUBLIC_ORIGIN": "http://localhost:3000",
    "REGISTRATION_EMAIL_URL": "",
}


class RegistrationMailTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, REST))
        self.outbound = self.enterContext(patch.object(mail, "urlopen"))

    def send(self, body):
        self.outbound.return_value = BytesIO(json.dumps(body).encode())
        return mail.send_registration_email(email=EMAIL, token=TOKEN, ttl_seconds=86400)

    def test_local_rest_request_and_link(self):
        result = self.send({"success": True, "result": {"message_id": "sent", "queued": [EMAIL]}})
        self.assertEqual(result, "sent")
        request = self.outbound.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.cloudflare.com/client/v4/accounts/"
                         + REST["CLOUDFLARE_EMAIL_ACCOUNT_ID"] + "/email/sending/send")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer private-test-key")
        self.assertNotIn("Authorization", request.headers)
        body = json.loads(request.data)
        self.assertEqual(body["from"], "noreply@notify.broadinno.com.tw")
        self.assertEqual(body["to"], EMAIL)
        for part in ("text", "html"):
            self.assertIn("http://localhost:3000/verify-email#token=" + TOKEN, body[part])
            self.assertIn("24 小時", body[part])
        self.assertNotIn(b"private-test-key", request.data)

    def test_worker_takes_precedence_and_never_falls_back(self):
        os.environ["REGISTRATION_EMAIL_URL"] = WORKER_URL
        self.assertEqual(self.send({"messageId": "worker-id"}), "worker-id")
        request = self.outbound.call_args.args[0]
        self.assertEqual(request.full_url, WORKER_URL)
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(json.loads(request.data), {"email": EMAIL, "token": TOKEN, "ttlSeconds": 86400})
        self.outbound.reset_mock()
        self.outbound.side_effect = TimeoutError()
        with self.assertLogs(mail.logger, level="WARNING"):
            self.assertIsNone(self.send({}))
        self.outbound.assert_called_once()

    def test_rejected_or_malformed_responses_leave_delivery_pending_verification(self):
        for body in [
            None, {"success": False}, {"messageId": "wrong-transport"},
            {"success": True, "result": {"message_id": "id", "permanent_bounces": [EMAIL]}},
            {"success": True, "result": {"message_id": "id", "suppressed_recipients": [EMAIL]}},
            {"success": True, "result": {"message_id": "id", "queued": ["other@example.org"]}},
            {"success": True, "result": {"delivered": [EMAIL]}},
        ]:
            with self.subTest(body=body), self.assertLogs(mail.logger, level="WARNING"):
                self.assertIsNone(self.send(body))

    def test_invalid_local_settings_do_not_send(self):
        for change in [
            {"CLOUDFLARE_EMAIL_ACCOUNT_ID": "../wrong"},
            {"CLOUDFLARE_EMAIL_API_TOKEN": ""},
            {"MEMBERSHIP_PUBLIC_ORIGIN": "http://example.org"},
            {"MEMBERSHIP_PUBLIC_ORIGIN": "https://localhost:3000@other.example"},
            {"MEMBERSHIP_PUBLIC_ORIGIN": "https://example.org/path"},
        ]:
            with patch.dict(os.environ, change), self.assertLogs(mail.logger, level="WARNING"):
                self.assertIsNone(self.send({}))
        self.outbound.assert_not_called()

    def test_http_error_does_not_log_secrets(self):
        self.outbound.side_effect = HTTPError("https://api.cloudflare.com", 403, TOKEN, {}, BytesIO(EMAIL.encode()))
        with self.assertLogs(mail.logger, level="WARNING") as logs:
            self.assertIsNone(self.send({}))
        self.assertIn("HTTP 403", logs.output[0])
        for secret in (EMAIL, TOKEN, REST["CLOUDFLARE_EMAIL_API_TOKEN"]):
            self.assertNotIn(secret, str(logs.output))
