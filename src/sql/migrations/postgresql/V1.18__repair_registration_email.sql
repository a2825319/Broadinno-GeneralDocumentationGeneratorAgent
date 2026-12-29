-- V1.16 was also used for chat traces. Keep existing verification settings.
ALTER TABLE membership_user
    ADD COLUMN IF NOT EXISTS email_verification_required INTEGER NOT NULL DEFAULT 0;

ALTER TABLE membership_email_verification_token
    ADD COLUMN IF NOT EXISTS recipient_email TEXT,
    ADD COLUMN IF NOT EXISTS delivery_status TEXT,
    ADD COLUMN IF NOT EXISTS provider_message_id TEXT,
    ADD COLUMN IF NOT EXISTS sent_at TEXT,
    ADD COLUMN IF NOT EXISTS window_start TEXT,
    ADD COLUMN IF NOT EXISTS send_count INTEGER NOT NULL DEFAULT 0;

INSERT INTO membership_schema_migrations (version, description)
VALUES ('V1.18', 'Repair missing registration email verification and delivery fields')
ON CONFLICT (version) DO NOTHING;
