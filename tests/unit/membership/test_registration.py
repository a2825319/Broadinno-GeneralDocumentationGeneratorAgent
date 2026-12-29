"""Public registration, real login and RBAC against an isolated SQLite database."""

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier
from unittest.mock import patch

from fastapi.testclient import TestClient


TEST_ENV = {
    "DATABASE_MODE": "sqlite",
    "CREDIT_CHATBOT_ENABLED": "FALSE",
    "REPORT_GENERATOR_ENABLED": "TRUE",
    "AUDIT_RETENTION_ENABLED": "FALSE",
    "MEMBERSHIP_REGISTRATION_ENABLED": "TRUE",
    "MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD": "Test-admin-123",
    "MEMBERSHIP_JWT_SECRET": "registration-test-only",
}
with patch.dict(os.environ, TEST_ENV):
    from app import app
    from src.features.membership.core.database import get_membership_connection
    from src.features.membership.core.password import verify_password
    from src.features.membership.repositories.user_repository import MembershipUserRepository
    from src.features.membership.seeds.default_seed_data import REGISTERED_USER_ROLE_ID
    from src.features.membership.services.bootstrap_service import seed_membership_data
    from src.shared.database.connection import create_database_engine


REGISTER = "/api/membership/auth/register"
VERIFY = "/api/membership/auth/email-verification/verify"
RESEND = "/api/membership/auth/email-verification/request"
LOGIN = "/api/membership/auth/login"
USERS = "/api/membership/users"
ROLE = f"/api/membership/rbac/roles/{REGISTERED_USER_ROLE_ID}"
ACCOUNT = {
    "turnstileToken": "registration-token",
    "displayName": " 測試會員 ",
    "email": "New.Member+test@Example.com",
    "password": "New.member123",
}


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            **TEST_ENV, "SQLITE_DB_PATH": os.path.join(directory, "test.db"),
        }))
        self.addCleanup(create_database_engine().dispose)
        self.enterContext(patch("src.features.membership.services.turnstile.verify_turnstile"))
        self.client = self.enterContext(TestClient(app))
        self.mail = self.enterContext(patch(
            "src.features.membership.services.auth_service.send_registration_email", return_value="message-id",
        ))

    def verify(self):
        token = self.mail.call_args.kwargs["token"]
        response = self.client.post(VERIFY, json={"token": token})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["data"]["verified"])
        self.assertNotIn(token, response.text)
        return token

    def allow_resend(self):
        with get_membership_connection() as db:
            db.execute("UPDATE membership_email_verification_token SET created_at = '2000-01-01'")
            db.commit()

    def test_failed_delivery_admin_resend_and_pending_filter(self):
        self.mail.return_value = None
        result = self.client.post(REGISTER, json=ACCOUNT)
        self.assertFalse(result.json()["data"]["verificationSent"])
        old = self.mail.call_args.kwargs["token"]
        _, admin = self.login("system.admin", TEST_ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        self.assertEqual(self.client.get(USERS).status_code, 401)
        def filtered(value):
            return self.client.get(USERS, params={"verification": value}, headers=admin).json()["data"]["users"]
        pending, = filtered("pending")
        self.assertEqual(pending["verificationDelivery"], "FAILED")
        self.assertEqual(filtered("failed"), [pending])
        path = USERS + "/" + pending["id"] + "/resend-verification"
        self.assertEqual(self.client.post(path).status_code, 401)
        self.assertEqual(self.client.post(path, headers=admin).status_code, 429)
        self.allow_resend()
        self.mail.return_value = "success"
        response = self.client.post(path, headers=admin)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(filtered("pending")[0]["verificationDelivery"], "SENT")
        self.assertEqual(self.client.post(VERIFY, json={"token": old}).status_code, 422)
        self.verify()
        self.assertFalse(filtered("pending"))
        self.assertTrue(filtered("verified")[0]["emailVerifiedAt"])
        self.assertEqual(self.client.post(path, headers=admin).status_code, 409)
        _, member = self.login(ACCOUNT["email"], ACCOUNT["password"])
        self.assertEqual(self.client.post(path, headers=member).status_code, 403)

    def test_admin_activation_and_address_change_do_not_bypass_verification(self):
        self.client.post(REGISTER, json=ACCOUNT)
        original = self.mail.call_args.kwargs["token"]
        _, admin = self.login("system.admin", TEST_ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        pending, = self.client.get(USERS + "?verification=pending", headers=admin).json()["data"]["users"]
        path = USERS + "/" + pending["id"]
        self.assertEqual(self.client.post(path + "/deactivate", headers=admin).status_code, 200)
        self.assertEqual(self.client.post(VERIFY, json={"token": original}).status_code, 422)
        self.assertEqual(self.client.post(path + "/activate", headers=admin).status_code, 200)
        login = {"turnstileToken": "login-token", "login": ACCOUNT["email"], "password": ACCOUNT["password"]}
        self.assertEqual(self.client.post(LOGIN, json=login).status_code, 403)
        replacement = "replacement@example.org"
        updated = self.client.put(path + "/profile", headers=admin, json={
            "email": replacement, "displayName": "會員",
        })
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(self.client.post(VERIFY, json={"token": original}).status_code, 422)
        self.client.post(RESEND, json={"email": replacement})
        self.assertEqual(self.mail.call_args.kwargs["email"], replacement)
        self.verify()
        self.login(replacement, ACCOUNT["password"])

    def test_missing_transport_and_timeout_never_activate_account(self):
        from src.features.membership.services.registration_email import send_registration_email
        self.mail.side_effect = send_registration_email
        with patch.dict(os.environ, {"REGISTRATION_EMAIL_URL": "", "CLOUDFLARE_EMAIL_API_TOKEN": ""}), patch(
            "src.features.membership.services.registration_email.urlopen",
        ) as outbound:
            result = self.client.post(REGISTER, json=ACCOUNT)
            outbound.assert_not_called()
        self.assertFalse(result.json()["data"]["verificationSent"])
        self.allow_resend()
        with patch.dict(os.environ, {"REGISTRATION_EMAIL_URL": "http://broadinno-email.internal/send"}), patch(
            "src.features.membership.services.registration_email.urlopen", side_effect=TimeoutError,
        ):
            result = self.client.post(RESEND, json={"email": ACCOUNT["email"]})
            self.assertEqual(result.json()["data"], {"accepted": True})
        self.assertEqual(self.client.post(LOGIN, json={
            "turnstileToken": "login-token", "login": ACCOUNT["email"], "password": ACCOUNT["password"],
        }).status_code, 403)

    def test_rest_registration_resend_and_verification(self):
        from src.features.membership.services.registration_email import send_registration_email
        self.mail.side_effect = send_registration_email
        email = ACCOUNT["email"].lower()
        settings = {
            "REGISTRATION_EMAIL_URL": "",
            "MEMBERSHIP_PUBLIC_ORIGIN": "http://localhost:3000",
            "CLOUDFLARE_EMAIL_ACCOUNT_ID": "a" * 32,
            "CLOUDFLARE_EMAIL_API_TOKEN": "test-mail-key",
        }
        def receipt(status):
            return BytesIO(json.dumps({
                "success": True, "result": {"message_id": "id-" + status, status: [email]},
            }).encode())
        with patch.dict(os.environ, settings), patch(
            "src.features.membership.services.registration_email.urlopen",
            side_effect=[receipt("queued"), receipt("delivered")],
        ) as outbound:
            registration = self.client.post(REGISTER, json=ACCOUNT)
            self.assertTrue(registration.json()["data"]["verificationSent"])
            self.allow_resend()
            self.client.post(RESEND, json={"email": email})
            self.assertEqual(outbound.call_count, 2)
            tokens = [json.loads(call.args[0].data)["text"].split("#token=")[1].split()[0]
                      for call in outbound.call_args_list]
        self.assertNotIn(tokens[0], registration.text)
        self.assertEqual(self.client.post(VERIFY, json={"token": tokens[0]}).status_code, 422)
        self.assertEqual(self.client.post(VERIFY, json={"token": tokens[1]}).status_code, 200)
        with get_membership_connection() as db:
            result = db.execute("SELECT delivery_status, provider_message_id "
                                "FROM membership_email_verification_token WHERE recipient_email = ?", [email]).fetchone()
        self.assertEqual(result["delivery_status"], "SENT")
        self.assertEqual(result["provider_message_id"], "id-delivered")

    def test_expiry_resend_throttle_and_single_use(self):
        self.client.post(REGISTER, json=ACCOUNT)
        token = self.mail.call_args.kwargs["token"]
        with get_membership_connection() as db:
            db.execute("UPDATE membership_email_verification_token SET expires_at = '2000-01-01'")
            db.commit()
        self.assertEqual(self.client.post(VERIFY, json={"token": token}).status_code, 422)
        self.assertNotIn(token, self.client.post(VERIFY, json={"token": token + "!"}).text)
        def resend(email):
            reply = self.client.post(RESEND, json={"email": email})
            self.assertEqual(reply.json()["data"], {"accepted": True})
        resend("nobody@example.com")
        resend(ACCOUNT["email"])
        self.assertEqual(self.mail.call_count, 1)
        for _ in range(5):
            self.allow_resend()
            resend(ACCOUNT["email"])
        self.assertEqual(self.mail.call_count, 5)
        latest = self.mail.call_args.kwargs["token"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(self.client.post, VERIFY, json={"token": latest}) for _ in range(2)]
            self.assertCountEqual([item.result().status_code for item in attempts], [200, 422])
        resend(ACCOUNT["email"])
        self.assertEqual(self.mail.call_count, 5)


    def login(self, login, password):
        response = self.client.post("/api/membership/auth/login", json={
            "turnstileToken": "login-token", "login": login, "password": password,
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        return data["user"], {"Authorization": f"Bearer {data['accessToken']}"}

    def test_registration_login_and_access(self):
        response = self.client.post(REGISTER, json=ACCOUNT)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["data"], {"username": ACCOUNT["email"].lower(), "verificationSent": True})
        self.assertEqual(self.mail.call_args.kwargs["email"], ACCOUNT["email"].lower())
        self.assertNotIn(self.mail.call_args.kwargs["token"], response.text)
        creds = {"turnstileToken": "login-token", "login": ACCOUNT["email"], "password": ACCOUNT["password"]}
        self.assertEqual(self.client.post(LOGIN, json={**creds, "password": "wrong"}).status_code, 401)
        pending = self.client.post(LOGIN, json=creds)
        self.assertEqual(pending.status_code, 403)
        self.assertEqual(pending.json()["error"]["code"], "EMAIL_VERIFICATION_REQUIRED")
        self.verify()
        user, headers = self.login(ACCOUNT["email"], ACCOUNT["password"])
        self.assertEqual(user["displayName"], "測試會員")
        self.assertEqual(user["email"], ACCOUNT["email"].lower())
        self.assertFalse(user["mustChangePassword"])
        self.assertIsNotNone(user["emailVerifiedAt"])
        self.assertEqual(user["username"], user["email"])
        with get_membership_connection() as db:
            stored = db.execute(
                "SELECT password_hash FROM membership_user_credential WHERE user_id = ?", [user["id"]]
            ).fetchone()["password_hash"]
            self.assertTrue(verify_password(ACCOUNT["password"], stored))
            audit = db.execute(
                "SELECT metadata_json FROM membership_audit_log WHERE action = 'auth.register' AND resource_id = ?",
                [user["id"]],
            ).fetchone()
            self.assertNotIn(ACCOUNT["password"], audit["metadata_json"])
        workspace = self.client.get("/api/workspace", headers=headers).json()["data"]
        self.assertEqual(workspace["roleNames"], ["自助註冊會員"])
        self.assertTrue(workspace["features"]["reports"])
        self.assertIsNone(workspace["features"]["administrationPath"])
        permissions = self.client.get("/api/membership/rbac/me/permissions", headers=headers)
        self.assertEqual(permissions.json()["data"]["permissions"], ["report-generator.create"])
        self.assertEqual(self.client.get("/api/report-generator/threads", headers=headers).status_code, 200)
        for path in (
            "/api/membership/users", "/api/membership/rbac/roles",
            "/api/report-generator/history", "/api/report-generator/history/1/dashboard",
        ):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 403, path)
        response = self.client.put(
            f"/api/membership/rbac/users/{user['id']}/roles",
            headers=headers, json={"roleIds": ["role-super-admin"]},
        )
        self.assertEqual(response.status_code, 403)

    def test_invalid_or_privileged_fields_are_rejected_without_echoing_password(self):
        for invalid in (
            {"roleIds": ["role-super-admin"]}, {"organizationId": "org-root"},
            {"status": "ACTIVE"}, {"mustChangePassword": False},
            {"username": "other"}, {"username": "admin@example.org"},
            {"displayName": " "}, {"email": "one@@example.org"},
            {"email": "one..two@example.org"}, {"email": "one@-example.org"},
            {"email": "a" * 65 + "@example.org"}, {"email": "a b@example.org"},
            {"password": "a1!aaaa"}, {"password": "a1!" + "a" * 14},
            {"password": "1234567!"}, {"password": "abcdefg!"}, {"password": "abcdefg1"},
            {"password": " a1!aaaaa"}, {"password": "a1!a aaaa"}, {"password": "a1!aaaaa "},
            {"password": "abc123中文"}, {"password": "abc123!\n"},
        ):
            with self.subTest(invalid=invalid):
                data = {**ACCOUNT, **invalid}
                response = self.client.post(REGISTER, json=data)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn(data["password"], response.text)
                if "password" in invalid:
                    self.assertIn("password", response.json()["error"]["details"])
        for field in ACCOUNT:
            data = ACCOUNT.copy()
            del data[field]
            response = self.client.post(REGISTER, json=data)
            self.assertEqual(response.status_code, 422)
            self.assertIn(field, response.json()["error"]["details"])
            self.assertNotIn(ACCOUNT["password"], response.text)
        self.assertEqual(self.client.post(REGISTER, json=ACCOUNT).status_code, 201)

    def test_password_boundaries_and_repeated_display_name(self):
        for password in ("abcdef1!", "A" * 14 + "5_"):
            email = f"member{len(password)}@example.com"
            response = self.client.post(REGISTER, json={**ACCOUNT, "email": email, "password": password})
            self.assertEqual(response.status_code, 201)
            self.verify()
            self.assertEqual(self.login(email, password)[0]["username"], email)

    def test_duplicate_email_is_case_insensitive(self):
        self.assertEqual(self.client.post(REGISTER, json=ACCOUNT).status_code, 201)
        for email in (ACCOUNT["email"], f"  {ACCOUNT['email'].upper()} "):
            response = self.client.post(REGISTER, json={**ACCOUNT, "email": email, "displayName": "其他會員"})
            self.assertEqual(response.status_code, 409)
            self.assertIn("電子信箱", response.json()["error"]["message"])
            self.assertEqual(response.json()["error"]["details"], {})

    def test_simultaneous_signups_only_create_one_account(self):
        # Both requests must pass the availability check before either can insert.
        ready = Barrier(2, timeout=5)
        check = MembershipUserRepository.username_or_email_exists

        def check_together(repository, **kwargs):
            result = check(repository, **kwargs)
            ready.wait()
            return result

        with patch.object(MembershipUserRepository, "username_or_email_exists", check_together):
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = [
                    pool.submit(self.client.post, REGISTER, json={**ACCOUNT, "email": email})
                    for email in (ACCOUNT["email"], ACCOUNT["email"].lower())
                ]
                self.assertCountEqual([attempt.result().status_code for attempt in attempts], [201, 409])
        with get_membership_connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM membership_user WHERE LOWER(email) = ?", [ACCOUNT["email"].lower()]
            ).fetchone()[0]
            self.assertEqual(count, 1)

    def test_edit_long_email_keeps_login_in_sync(self):
        email = "a" * 64 + "@example.com"
        self.assertEqual(self.client.post(REGISTER, json={**ACCOUNT, "email": email}).status_code, 201)
        self.verify()
        user, member = self.login(email, ACCOUNT["password"])
        _, admin = self.login("system.admin", TEST_ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        path = f"/api/membership/users/{user['id']}"
        for url, changes in (
            (path, {"username": email, "email": "edited@example.com"}),
            (path + "/profile", {"email": "updated@example.com"}),
        ):
            response = self.client.put(url, headers=admin, json={"displayName": "會員", **changes})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["data"]["username"], changes["email"])
            self.assertIsNone(response.json()["data"]["emailVerifiedAt"])
            self.assertEqual(self.client.get("/api/membership/auth/me", headers=member).status_code, 401)
            self.client.post(RESEND, json={"email": changes["email"]})
            self.verify()
            updated, member = self.login(changes["email"], ACCOUNT["password"])
            self.assertEqual(updated["id"], user["id"])
            old = self.client.post("/api/membership/auth/login", json={"turnstileToken": "login-token", "login": email, "password": ACCOUNT["password"]})
            self.assertEqual(old.status_code, 401)
            email = changes["email"]

    def test_registration_switch_and_inactive_role_do_not_fall_back(self):
        with patch.dict(os.environ, {"MEMBERSHIP_REGISTRATION_ENABLED": "FALSE"}):
            self.assertEqual(self.client.post(REGISTER, json=ACCOUNT).status_code, 403)
        _, admin = self.login("system.admin", TEST_ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        result = self.client.put(ROLE, headers=admin, json={
            "name": "自助註冊會員", "status": "INACTIVE", "roleType": "USER",
        })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["data"]["code"], "REGISTERED_USER")
        self.assertEqual(self.client.post(REGISTER, json=ACCOUNT).status_code, 403)
        with get_membership_connection() as db:
            self.assertIsNone(db.execute(
                "SELECT id FROM membership_user WHERE email = ?", [ACCOUNT["email"].lower()]
            ).fetchone())

    def test_admin_can_change_safe_grants_and_revocations_survive_restart(self):
        _, admin = self.login("system.admin", TEST_ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        path = ROLE + "/permissions"
        response = self.client.put(path, headers=admin, json={"ids": ["rbac.edit"]})
        self.assertEqual(response.status_code, 422)
        response = self.client.put(path, headers=admin, json={"ids": ["credit-ai.chat"]})
        self.assertEqual(response.status_code, 200)
        seed_membership_data()
        grants = self.client.get(path, headers=admin).json()["data"]
        self.assertEqual(grants["permissionIds"], ["credit-ai.chat"])
        self.assertEqual(set(grants["allowedPermissionIds"]), {"credit-ai.chat", "report-generator.create"})
