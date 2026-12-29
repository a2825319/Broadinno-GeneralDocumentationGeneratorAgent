"""End-to-end quota and review tests with only the provider and renderer stubbed."""
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

ENV = {
    "DATABASE_MODE": "sqlite", "CREDIT_CHATBOT_ENABLED": "FALSE",
    "REPORT_GENERATOR_ENABLED": "TRUE", "AUDIT_RETENTION_ENABLED": "FALSE",
    "MEMBERSHIP_REGISTRATION_ENABLED": "TRUE", "MEMBERSHIP_JWT_SECRET": "plans-test",
    "MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD": "Test-admin-123",
}
with patch.dict(os.environ, ENV):
    from app import app
    from src.features.report_generator.api import report_generator as routes
    from src.features.report_generator.services import report_quota as quota
    from src.features.report_generator.services import report_thread_service as threads
    from src.features.report_generator.services.report_chat_service import ReportOutlineResponse
    from src.shared.database.connection import create_database_engine

ROOT = "/api/report-generator"
USAGE = ROOT + "/usage"
APPLY = ROOT + "/upgrade-request"
USERS = "/api/membership/users"


class PlanTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {**ENV, "SQLITE_DB_PATH": directory + "/test.db"}))
        self.addCleanup(create_database_engine().dispose)
        self.enterContext(patch("src.features.membership.services.turnstile.verify_turnstile"))
        self.client = self.enterContext(TestClient(app))
        self.outline = self.enterContext(patch.object(
            threads, "create_report_outline", return_value=ReportOutlineResponse(assistantMessage="已更新"),
        ))
        self.export = self.enterContext(patch.object(routes, "export_current_draft", return_value=(b"doc", "doc.docx")))
        self.path = ROOT + "/threads/" + str(uuid4())

    def send(self, headers):
        return self.client.post(self.path + "/messages", headers=headers, json={"content": "調整摘要"})

    def generate(self, headers, stream=False):
        return self.client.post(self.path + ("/generate/stream" if stream else "/generate"),
                                headers=headers, json={"confirmed": True})

    def usage(self, headers):
        response = self.client.get(USAGE, headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def login(self, name, password):
        data = self.client.post("/api/membership/auth/login", json={"turnstileToken": "login-token", "login": name, "password": password}).json()["data"]
        return data["user"]["id"], {"Authorization": "Bearer " + data["accessToken"]}

    def member(self):
        account = {"turnstileToken": "registration-token", "email": "plans@example.com", "displayName": "會員", "password": "secret12!"}
        with patch("src.features.membership.services.auth_service.send_registration_email", return_value="message") as mail:
            self.assertEqual(self.client.post("/api/membership/auth/register", json=account).status_code, 201)
        self.assertEqual(self.client.post("/api/membership/auth/email-verification/verify",
                                          json={"token": mail.call_args.kwargs["token"]}).status_code, 200)
        return self.login(account["email"], account["password"])

    def test_only_plan_comparison_is_public(self):
        response = self.client.get(ROOT + "/plans")
        self.assertEqual(response.json(), {"plans": {
            "FREE": {"messages": 50, "reports": 5},
            "PAID": {"messages": 10000, "reports": 1000},
        }})
        self.assertNotIn("report_guest", response.cookies)
        for headers in ({}, {"X-Report-Guest": str(uuid4())}, {"Authorization": "Bearer bad"}):
            if "X-Report-Guest" in headers:
                self.client.cookies.set("report_guest", headers["X-Report-Guest"])
            for endpoint in (USAGE, ROOT + "/threads", ROOT + "/quick-starts", ROOT + "/history"):
                self.assertEqual(self.client.get(endpoint, headers=headers).status_code, 401)
            self.assertEqual(self.client.post(APPLY, headers=headers).status_code, 401)
            self.assertEqual(self.client.delete(self.path, headers=headers).status_code, 401)
            self.assertEqual(self.send(headers).status_code, 401)
            self.assertEqual(self.generate(headers).status_code, 401)
            self.assertEqual(self.generate(headers, True).status_code, 401)
        self.outline.assert_not_called()
        self.export.assert_not_called()
        with quota.get_membership_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM report_daily_usage").fetchone()[0], 0)

    def test_member_isolation_and_deleted_threads(self):
        _, member = self.member()
        _, other = self.login("system.admin", ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        self.assertEqual(self.client.get(ROOT + "/quick-starts", headers=member).status_code, 200)
        self.assertEqual(self.send(member).status_code, 200)
        self.assertEqual(self.client.get(ROOT + "/threads", headers=other).json(), [])
        self.assertEqual(self.send(other).status_code, 404)
        self.assertEqual(self.client.delete(self.path, headers=other).status_code, 404)
        self.assertEqual(self.generate(other).status_code, 404)
        self.assertEqual(self.client.delete(self.path, headers=member).status_code, 200)
        self.assertEqual(self.usage(member)["remaining"]["messages"], 49)
        self.assertEqual(self.usage(other)["remaining"]["messages"], 50)
        self.outline.assert_called_once()

    def test_failures_refund_and_reports_share_one_limit(self):
        user_id, member = self.member()
        with quota.membership_transaction() as db:
            db.execute("INSERT INTO report_daily_usage VALUES (?, ?, 'reports', 4)",
                       ["member:" + user_id, quota.usage_period()[0]])
        self.outline.side_effect = ValueError("錯誤")
        self.assertEqual(self.send(member).status_code, 422)
        self.outline.side_effect = None
        self.assertEqual(self.send(member).status_code, 200)
        self.export.side_effect = ValueError("錯誤")
        self.assertEqual(self.generate(member).status_code, 422)
        self.assertIn('"type": "error"', self.generate(member, True).text)
        self.assertEqual(self.usage(member)["remaining"], {"messages": 49, "reports": 1})
        self.export.side_effect = None
        self.assertIn('"type": "complete"', self.generate(member, True).text)
        self.assertEqual(self.generate(member).status_code, 429)
        self.assertEqual(self.generate(member, True).status_code, 429)
        self.assertEqual(self.export.call_count, 3)
        self.assertEqual(self.usage(member)["remaining"], {"messages": 49, "reports": 0})

    def test_approval_decline_downgrade_and_no_self_upgrade(self):
        user_id, member = self.member()
        _, admin = self.login("system.admin", ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        review = f"{USERS}/{user_id}/report-plan"
        self.assertEqual(self.usage(member)["remaining"], {"messages": 50, "reports": 5})
        self.assertEqual(self.send(member).status_code, 200)
        self.assertEqual(self.generate(member).status_code, 200)
        self.assertEqual(self.client.get(ROOT + "/threads", headers=admin).json(), [])
        pending = self.client.post(APPLY, headers=member).json()["upgradeRequestedAt"]
        self.assertEqual(self.client.post(APPLY, headers=member).status_code, 409)
        approve = {"decision": "APPROVE", "requestedAt": pending}
        self.assertEqual(self.client.put(review, headers=member, json=approve).status_code, 403)
        self.assertEqual(self.usage(member)["plan"], "FREE")
        rows = self.client.get(USERS + "?pendingUpgrade=true", headers=admin).json()["data"]["users"]
        self.assertEqual([r["id"] for r in rows], [user_id])
        self.assertEqual(rows[0]["reportUpgradeRequestedAt"], pending)
        decline = {"decision": "DECLINE", "requestedAt": pending}
        self.assertEqual(self.client.put(review, headers=admin, json=decline).status_code, 200)
        self.assertTrue(self.usage(member)["upgradeDeclinedAt"])
        new_request = self.client.post(APPLY, headers=member).json()["upgradeRequestedAt"]
        self.assertEqual(self.client.put(review, headers=admin, json=approve).status_code, 409)
        approve["requestedAt"] = new_request
        self.assertEqual(self.client.put(review, headers=admin, json=approve).status_code, 200)
        self.assertEqual(self.client.put(review, headers=admin, json=approve).status_code, 409)
        self.assertEqual(self.usage(member)["remaining"], {"messages": 9999, "reports": 999})
        self.assertEqual(self.client.post(APPLY, headers=member).status_code, 409)
        self.assertEqual(self.client.put(review, headers=admin, json={"decision": "DOWNGRADE"}).status_code, 200)
        self.assertEqual(self.usage(member)["remaining"], {"messages": 49, "reports": 4})

    def test_personal_profile_uses_session_and_seven_taipei_days(self):
        endpoint = "/api/membership/auth/profile"
        self.assertEqual(self.client.get(endpoint).status_code, 401)
        self.assertEqual(self.client.get(endpoint, headers={"Authorization": "Bearer bad"}).status_code, 401)
        user_id, member = self.member()
        other_id, other = self.login("system.admin", ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        with quota.membership_transaction() as db:
            db.executemany("INSERT INTO report_daily_usage VALUES (?, ?, ?, ?)", [
                ("member:" + user_id, "2026-12-26", "messages", 99),
                ("member:" + user_id, "2026-12-27", "messages", 3),
                ("member:" + user_id, "2027-01-02", "messages", 4),
                ("member:" + user_id, "2027-01-02", "reports", 8),
                ("member:" + other_id, "2027-01-02", "messages", 11),
            ])
        with patch("src.features.membership.services.report_usage_service.usage_period",
                   return_value=("2027-01-02", "2027-01-03T00:00:00+08:00")):
            result = self.client.get(endpoint, headers=member, params={"userId": other_id})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIn("no-store", result.headers["cache-control"])
            profile = result.json()["data"]
            self.assertEqual(profile["id"], user_id)
            self.assertEqual(profile["email"], "plans@example.com")
            self.assertTrue(profile["emailVerifiedAt"])
            self.assertTrue(profile["lastLoginAt"])
            self.assertNotIn("password", result.text.lower())
            self.assertNotIn("token", result.text.lower())
            self.assertEqual(profile["limits"], quota.LIMITS["FREE"])
            self.assertEqual(profile["remaining"], {"messages": 46, "reports": 0})
            self.assertEqual(len(profile["history"]), 7)
            self.assertEqual(profile["history"][0]["day"], "2026-12-27")
            self.assertEqual([d["messages"] for d in profile["history"]], [3, 0, 0, 0, 0, 0, 4])
            self.assertEqual(profile["history"][-1]["reports"], 8)
            other_profile = self.client.get(endpoint, headers=other).json()["data"]
            self.assertEqual(other_profile["history"][-1]["messages"], 11)
            self.assertEqual(other_profile["history"][-1]["reports"], 0)

    def test_admin_daily_usage_permissions_filters_and_paging(self):
        endpoint = "/api/membership/admin/report-usage"
        user_id, member = self.member()
        _, admin = self.login("system.admin", ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        self.assertEqual(self.client.get(endpoint).status_code, 401)
        self.assertEqual(self.client.get(endpoint, headers=member).status_code, 403)
        for headers, expected in ((admin, True), (member, False)):
            menus = self.client.get("/api/membership/menus/current", headers=headers)
            self.assertEqual("/membership/report-usage" in menus.text, expected)

        def read(**params):
            response = self.client.get(endpoint, headers=admin, params=params)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn("no-store", response.headers["cache-control"])
            return response.json()["data"]

        self.assertEqual(read(keyword="plans@example.com")["users"][0]["remaining"],
                         {"messages": 50, "reports": 5})
        self.assertEqual(self.send(member).status_code, 200)
        self.assertEqual(self.generate(member).status_code, 200)
        first, second = read(pageSize=1), read(pageSize=1, page=2)
        self.assertEqual(first["usedMembers"], 1)
        self.assertEqual(first["used"], {"messages": 1, "reports": 1})
        self.assertEqual(first["used"], second["used"])
        self.assertEqual(first["users"][0]["id"], user_id)
        self.assertNotEqual(first["users"][0]["id"], second["users"][0]["id"])
        self.assertEqual(first["users"][0]["remaining"], self.usage(member)["remaining"])
        self.assertEqual(read(keyword="PLANS@EXAMPLE.COM", plan="FREE")["total"], 1)
        self.assertEqual(read(keyword="plans@example.com", plan="PAID")["users"], [])
        self.assertEqual(read(keyword="%")["total"], 0)
        self.assertEqual(read(page=999)["total"], first["total"])
        self.assertEqual(self.client.get(endpoint, headers=admin, params={"pageSize": 101}).status_code, 422)

    def test_admin_usage_plan_change_and_new_day(self):
        user_id, member = self.member()
        _, admin = self.login("system.admin", ENV["MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD"])
        endpoint = "/api/membership/admin/report-usage?keyword=plans@example.com"
        def read():
            return self.client.get(endpoint, headers=admin).json()["data"]

        with quota.membership_transaction() as db:
            db.execute("UPDATE membership_user SET report_plan = 'PAID' WHERE id = ?", [user_id])
            db.execute("INSERT INTO report_daily_usage VALUES (?, ?, 'reports', 9)",
                       ["member:" + user_id, quota.usage_period()[0]])
        self.assertEqual(read()["users"][0]["remaining"]["reports"], 991)
        self.assertEqual(self.client.put(f"{USERS}/{user_id}/report-plan", headers=admin,
                                         json={"decision": "DOWNGRADE"}).status_code, 200)
        self.assertEqual(read()["users"][0]["remaining"]["reports"], 0)
        self.assertEqual(read()["used"]["reports"], 9)
        with patch("src.features.membership.services.report_usage_service.usage_period",
                   return_value=("2099-01-01", "2099-01-02T00:00:00+08:00")):
            self.assertEqual(read()["usedMembers"], 0)
            self.assertEqual(read()["users"][0]["remaining"]["reports"], 5)
        with quota.membership_transaction() as db:
            db.execute("UPDATE membership_user SET deleted_at = 'deleted' WHERE id = ?", [user_id])
        self.assertEqual(read()["total"], 0)

    def test_atomic_limit_and_midnight(self):
        actor = quota.ReportActor("member", "member:test", "FREE")
        def try_report(_):
            try:
                return quota.reserve(actor, "reports")
            except quota.MembershipError as error:
                self.assertEqual(error.status_code, 429)
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            reservations = list(filter(None, pool.map(try_report, range(12))))
        self.assertEqual(len(reservations), 5)
        self.assertEqual(quota.usage_snapshot(actor)["remaining"]["reports"], 0)
        self.assertTrue(quota.usage_snapshot(actor)["resetsAt"].endswith("T00:00:00+08:00"))
        with patch.object(quota, "usage_period", return_value=("2099-01-01", "2099-01-02T00:00:00+08:00")):
            quota.reserve(actor, "reports")
            reservations[0].refund()
            self.assertEqual(quota.usage_snapshot(actor)["remaining"]["reports"], 4)
        self.assertEqual(quota.usage_snapshot(actor)["remaining"]["reports"], 1)

    def test_all_plan_boundaries(self):
        for plan, messages, reports in (("FREE", 50, 5), ("PAID", 10000, 1000)):
            actor = quota.ReportActor(plan, plan, plan)
            for action, limit in (("messages", messages), ("reports", reports)):
                with quota.membership_transaction() as db:
                    db.execute("INSERT INTO report_daily_usage VALUES (?, ?, ?, ?)",
                               [plan, quota.usage_period()[0], action, limit - 1])
                quota.reserve(actor, action)
                with self.assertRaises(quota.MembershipError) as caught:
                    quota.reserve(actor, action)
                self.assertEqual(caught.exception.status_code, 429)

    def test_upgrade_preserves_existing_users_and_threads(self):
        from src.features.membership.services.bootstrap_service import membership_migration_files
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        migrations = membership_migration_files("sqlite")
        for path in migrations:
            if path.name.startswith("V1.15"):
                break
            db.executescript(path.read_text())
        db.execute("INSERT INTO membership_user (id, username, email, display_name) "
                   "VALUES ('old', 'old', 'old@example.org', 'Old')")
        db.execute("INSERT INTO report_conversation_thread (id, user_id, title, created_at, updated_at) "
                   "VALUES ('thread', 'old', 'saved', '2026-01-01', '2026-01-01')")
        db.executescript(path.read_text())
        self.assertEqual(db.execute("SELECT report_plan FROM membership_user WHERE id = 'old'").fetchone(), ("FREE",))
        self.assertEqual(db.execute("SELECT title FROM report_conversation_thread "
                                    "WHERE COALESCE(guest_owner, user_id) = 'old'").fetchone(), ("saved",))

    def test_d1_migrations_on_sqlite(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for path in sorted(Path("src/sql/migrations/d1").glob("*.sql")):
            db.executescript(path.read_text())
        db.execute("SELECT report_plan, report_upgrade_requested_at FROM membership_user")
        db.execute("SELECT guest_owner FROM report_conversation_thread")
        db.execute("SELECT * FROM report_daily_usage")
