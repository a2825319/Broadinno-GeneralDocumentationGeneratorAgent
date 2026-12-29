-- Existing and staff-provisioned accounts retain their current login policy.
ALTER TABLE membership_user ADD COLUMN email_verification_required INTEGER NOT NULL DEFAULT 0;
ALTER TABLE membership_email_verification_token ADD COLUMN recipient_email TEXT;
ALTER TABLE membership_email_verification_token ADD COLUMN delivery_status TEXT;
ALTER TABLE membership_email_verification_token ADD COLUMN provider_message_id TEXT;
ALTER TABLE membership_email_verification_token ADD COLUMN sent_at TEXT;
ALTER TABLE membership_email_verification_token ADD COLUMN window_start TEXT;
ALTER TABLE membership_email_verification_token ADD COLUMN send_count INTEGER NOT NULL DEFAULT 0;

INSERT INTO membership_schema_migrations (version, description)
VALUES ('V1.16', 'Registration email verification and delivery status');
