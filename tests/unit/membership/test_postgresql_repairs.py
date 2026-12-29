"""Opt-in PostgreSQL tests. Each schema lives only inside a rolled back transaction."""

import os
import unittest
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from src.features.membership.services import bootstrap_service as bootstrap
from src.shared.database.config import get_database_settings
from src.shared.database.connection import SQLAlchemyConnectionAdapter, create_database_engine


@unittest.skipUnless(os.getenv("RUN_POSTGRESQL_MIGRATION_TESTS") == "1", "requires PostgreSQL")
class PostgreSQLRepairTests(unittest.TestCase):
    def setUp(self):
        settings = get_database_settings()
        self.assertEqual(settings.mode, "postgresql")
        schema = "test_repairs_" + uuid4().hex
        connection = self.enterContext(create_database_engine(settings).connect())
        self.addCleanup(connection.rollback)
        connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
        connection.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
        self.db = SQLAlchemyConnectionAdapter(connection, replace(settings, schema=schema))
        self.enterContext(patch.object(bootstrap, "membership_transaction", return_value=nullcontext(self.db)))
        self.enterContext(patch.object(bootstrap, "apply_xbrl_migration"))

    def test_conflicting_versions_preserve_users_threads_and_history(self):
        for path in bootstrap.membership_migration_files("postgresql"):
            if path.name.startswith("V1.15__"):
                break
            self.db.executescript(path.read_text())
        self.db.executescript("""
            INSERT INTO membership_schema_migrations (version, description)
            VALUES ('V1.15', 'document versions'), ('V1.16', 'chat traces');
            INSERT INTO membership_user (id, username, email, display_name)
            VALUES ('old', 'old', 'old@example.org', 'Old');
            INSERT INTO report_conversation_thread (id, user_id, title, created_at, updated_at)
            VALUES ('t', 'old', 'saved', '2026-01-01', '2026-01-01');
        """)
        bootstrap.apply_membership_migration()
        bootstrap.apply_membership_migration()
        rows = self.db.execute("""
            SELECT version, description FROM membership_schema_migrations
            WHERE version IN ('V1.15', 'V1.16', 'V1.17', 'V1.18') ORDER BY version
        """).fetchall()
        self.assertEqual([row[0] for row in rows], ["V1.15", "V1.16", "V1.17", "V1.18"])
        self.assertEqual([row[1] for row in rows[:2]], ["document versions", "chat traces"])
        row = self.db.execute("""
            SELECT report_plan, email_verification_required, title,
                   report_upgrade_requested_at, report_upgrade_declined_at
            FROM membership_user u JOIN report_conversation_thread t
            ON u.id = COALESCE(t.guest_owner, t.user_id)
        """).fetchone()
        self.assertEqual(list(row.values()), ["FREE", 0, "saved", None, None])
        self.db.execute("SELECT subject, usage_day, action, used FROM report_daily_usage")
        self.db.execute("SELECT recipient_email, delivery_status, provider_message_id, sent_at, "
                        "window_start, send_count FROM membership_email_verification_token")

    def test_fresh_install_and_replay_preserve_existing_plan_and_usage(self):
        bootstrap.apply_membership_migration()
        self.db.executescript("""
            INSERT INTO membership_user (id, username, email, display_name, report_plan, email_verification_required)
            VALUES ('paid', 'paid', 'paid@example.org', 'Paid', 'PAID', 1);
            INSERT INTO report_daily_usage VALUES ('member:paid', '2026-01-01', 'messages', 12);
        """)
        for path in bootstrap.membership_migration_files("postgresql"):
            if path.name.startswith(("V1.17__", "V1.18__")):
                self.db.executescript(path.read_text())
        row = self.db.execute("SELECT report_plan, email_verification_required FROM membership_user").fetchone()
        self.assertEqual(list(row.values()), ["PAID", 1])
        self.assertEqual(self.db.execute("SELECT used FROM report_daily_usage").fetchone()[0], 12)
