"""Verify that neither public auth route can reach account logic without a valid challenge."""
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from src.features.membership.core.exceptions import MembershipError
from src.features.membership.services import turnstile

with patch.dict(os.environ, {"DATABASE_MODE": "sqlite", "CREDIT_CHATBOT_ENABLED": "FALSE"}):
    from app import app

ROOT = "/api/membership/auth/"
FIELDS = {
    "login": {"login": "member", "password": "example12!"},
    "register": {"displayName": "會員", "email": "member@example.org", "password": "example12!"},
}
CONFIG = {
    "TURNSTILE_SITE_KEY": "public-site",
    "TURNSTILE_SECRET_KEY": "private-secret",
    "TURNSTILE_LOCAL_TEST": "false",
    "CORS_ALLOW_ORIGINS": "https://demo.example.org,https://other.example.org",
}


class TurnstileTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CONFIG))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.post = self.enterContext(patch.object(turnstile.httpx, "post"))
        self.service = self.enterContext(patch("src.features.membership.api.auth_controller.auth_service"))

    def submit(self, action, **extra):
        return self.client.post(ROOT + action, json={**FIELDS[action], **extra})

    def test_keys_and_local_mode(self):
        res = self.client.get(ROOT + "turnstile")
        self.assertEqual(res.json()["data"], {"siteKey": "public-site"})
        self.assertEqual(res.headers["cache-control"], "no-store")
        self.assertNotIn("private-secret", res.text)
        for secret in ["", turnstile.TEST_SECRET_KEY]:
            with patch.dict(os.environ, TURNSTILE_SECRET_KEY=secret):
                self.assertEqual(self.client.get(ROOT + "turnstile").status_code, 503)
                self.assertEqual(self.submit("login", turnstileToken="token").status_code, 503)
        with patch.dict(os.environ, TURNSTILE_LOCAL_TEST="true", TURNSTILE_SITE_KEY="", TURNSTILE_SECRET_KEY=""):
            self.assertEqual(self.client.get(ROOT + "turnstile").status_code, 503)
            local = TestClient(app, client=("127.0.0.1", 1234))
            self.addCleanup(local.close)
            self.assertEqual(local.get(ROOT + "turnstile").json()["data"]["siteKey"], turnstile.TEST_SITE_KEY)
            response = local.post(ROOT + "login", json={**FIELDS["login"], "turnstileToken": "arbitrary"})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.submit("login", turnstileToken=turnstile.TEST_TOKEN).status_code, 403)
        self.post.assert_not_called()

    def test_missing_invalid_and_expired(self):
        for action in FIELDS:
            for params in ({}, {"turnstileToken": ""}, {"turnstileToken": "x" * 2049}):
                res = self.submit(action, **params)
                self.assertEqual(res.status_code, 422)
                self.assertNotIn("example12!", res.text)
                self.assertNotIn("x" * 100, res.text)
        self.post.assert_not_called()
        for action in FIELDS:
            for body in [
                {"success": False, "error-codes": ["timeout-or-duplicate"]},
                {"success": False, "error-codes": ["invalid-input-response"]},
                {"success": True, "hostname": "wrong.example.org", "action": action},
                {"success": True, "hostname": "demo.example.org", "action": "login" if action == "register" else "register"},
                {"success": True, "hostname": "example.com"},
            ]:
                self.post.return_value.json.return_value = body
                response = self.submit(action, turnstileToken="challenge")
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["error"]["code"], "TURNSTILE_REJECTED")
        self.service.assert_not_called()

    def test_outages_fail_closed(self):
        for body in [None, {}, {"success": "true"}, {"success": False, "error-codes": ["internal-error"]}]:
            self.post.return_value.json.return_value = body
            self.assertEqual(self.submit("register", turnstileToken="challenge").status_code, 503)
        self.post.side_effect = httpx.ReadTimeout("private-secret")
        response = self.submit("login", turnstileToken="challenge")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-secret", response.text)
        self.service.assert_not_called()

    def test_valid_actions_reach_account_logic_without_forwarding_credentials(self):
        for action in FIELDS:
            self.post.return_value.json.return_value = {
                "success": True, "hostname": "other.example.org", "action": action,
            }
            operation = getattr(self.service.return_value, action)
            operation.side_effect = MembershipError("account operation", "REACHED", 409)
            response = self.submit(action, turnstileToken="challenge-" + action)
            self.assertEqual(response.json()["error"]["code"], "REACHED")
            self.post.assert_called_with(
                turnstile.SITEVERIFY, data={"secret": "private-secret", "response": "challenge-" + action},
                timeout=8.0,
            )
            operation.assert_called_once()
            self.assertNotIn("turnstileToken", operation.call_args.kwargs)
