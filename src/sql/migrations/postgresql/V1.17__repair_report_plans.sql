-- V1.15 was also used for document versions. Preserve that migration record.
ALTER TABLE membership_user
    ADD COLUMN IF NOT EXISTS report_plan TEXT NOT NULL DEFAULT 'FREE'
        CHECK (report_plan IN ('FREE', 'PAID')),
    ADD COLUMN IF NOT EXISTS report_upgrade_requested_at TEXT,
    ADD COLUMN IF NOT EXISTS report_upgrade_declined_at TEXT;

CREATE INDEX IF NOT EXISTS idx_report_pending_upgrade
    ON membership_user(report_upgrade_requested_at)
    WHERE report_upgrade_requested_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS report_daily_usage (
    subject TEXT NOT NULL,
    usage_day TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('messages', 'reports')),
    used INTEGER NOT NULL CHECK (used >= 0),
    PRIMARY KEY (subject, usage_day, action)
);

ALTER TABLE report_conversation_thread ADD COLUMN IF NOT EXISTS guest_owner TEXT;
CREATE INDEX IF NOT EXISTS idx_report_owner_updated ON report_conversation_thread
    ((COALESCE(guest_owner, user_id)), updated_at DESC);

INSERT INTO membership_schema_migrations (version, description)
VALUES ('V1.17', 'Repair missing report plans, daily usage and guest ownership')
ON CONFLICT (version) DO NOTHING;
