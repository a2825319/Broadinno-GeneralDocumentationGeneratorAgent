ALTER TABLE membership_user ADD COLUMN report_plan TEXT NOT NULL DEFAULT 'FREE'
    CHECK (report_plan IN ('FREE', 'PAID'));
ALTER TABLE membership_user ADD COLUMN report_upgrade_requested_at TEXT;
ALTER TABLE membership_user ADD COLUMN report_upgrade_declined_at TEXT;

CREATE INDEX idx_report_pending_upgrade ON membership_user(report_upgrade_requested_at)
    WHERE report_upgrade_requested_at IS NOT NULL;

CREATE TABLE report_daily_usage (
    subject TEXT NOT NULL,
    usage_day TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('messages', 'reports')),
    used INTEGER NOT NULL CHECK (used >= 0),
    PRIMARY KEY (subject, usage_day, action)
);

-- Anonymous conversations share a non-login FK target. The browser-specific
-- owner key is separate from the network key used for quota accounting.
ALTER TABLE report_conversation_thread ADD COLUMN guest_owner TEXT;
CREATE INDEX idx_report_owner_updated ON report_conversation_thread
    ((COALESCE(guest_owner, user_id)), updated_at DESC);

INSERT INTO membership_schema_migrations (version, description)
VALUES ('V1.15', 'Report plans, daily usage and isolated guest threads');
