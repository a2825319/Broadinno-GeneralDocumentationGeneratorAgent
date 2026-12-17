-- Current report and membership schema for a new Cloudflare D1 database.
-- Seed data is applied by the backend after this migration.

CREATE TABLE report_generator_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    title TEXT NOT NULL,
    company TEXT NOT NULL,
    company_code TEXT NOT NULL,
    company_label TEXT NOT NULL,
    year TEXT NOT NULL,
    period TEXT NOT NULL,
    report_type TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    generated_at_display TEXT NOT NULL,
    generated_by TEXT NOT NULL,
    status TEXT NOT NULL,
    file_size TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    created_at TEXT NOT NULL,

    public_id TEXT
);

CREATE TABLE report_generator_dashboard (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    history_id INTEGER NOT NULL,
    summary_items_json TEXT NOT NULL,
    progress_items_json TEXT NOT NULL,
    progress_percent INTEGER NOT NULL,
    metrics_title TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    financial_trends_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    FOREIGN KEY (history_id) REFERENCES report_generator_history(id) ON DELETE CASCADE
);

CREATE TABLE membership_user (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    employee_no TEXT NOT NULL DEFAULT '',
    organization_id TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    locale TEXT NOT NULL DEFAULT 'zh-TW',
    timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
    email_verified_at TEXT,
    last_login_at TEXT,
    last_login_ip TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT, position_id TEXT REFERENCES membership_position(id),

    FOREIGN KEY (organization_id) REFERENCES membership_organization_unit(id)
);

CREATE TABLE membership_user_credential (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    password_algorithm TEXT NOT NULL DEFAULT 'argon2id',
    password_changed_at TEXT,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    mfa_enabled INTEGER NOT NULL DEFAULT 0,
    failed_login_count INTEGER NOT NULL DEFAULT 0,
    last_failed_login_at TEXT,
    last_failed_login_ip TEXT NOT NULL DEFAULT '',
    locked_until TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_role (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    role_type TEXT NOT NULL DEFAULT 'BUSINESS',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    is_system INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE membership_user_role (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    organization_id TEXT,
    effective_from TEXT,
    effective_to TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    UNIQUE (user_id, role_id, organization_id),
    FOREIGN KEY (user_id) REFERENCES membership_user(id),
    FOREIGN KEY (role_id) REFERENCES membership_role(id),
    FOREIGN KEY (organization_id) REFERENCES membership_organization_unit(id)
);

CREATE TABLE membership_role_permission (
    id TEXT PRIMARY KEY,
    role_id TEXT NOT NULL,
    permission_code TEXT NOT NULL DEFAULT '',
    effect TEXT NOT NULL DEFAULT 'ALLOW',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    UNIQUE (role_id, permission_code),
    FOREIGN KEY (role_id) REFERENCES membership_role(id)
);

CREATE TABLE membership_data_scope (
    id TEXT PRIMARY KEY,
    role_id TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    organization_id TEXT,
    rule_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (role_id) REFERENCES membership_role(id),
    FOREIGN KEY (organization_id) REFERENCES membership_organization_unit(id)
);

CREATE TABLE membership_refresh_token (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    session_id TEXT,
    device_id TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_session (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    refresh_token_id TEXT,
    device_id TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    remember_me INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (user_id) REFERENCES membership_user(id),
    FOREIGN KEY (refresh_token_id) REFERENCES membership_refresh_token(id)
);

CREATE TABLE membership_password_reset_token (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    requested_ip_address TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_email_verification_token (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    verified_at TEXT,
    requested_ip_address TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_audit_log (
    id TEXT PRIMARY KEY,
    actor_user_id TEXT,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'SUCCESS',
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (actor_user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_notification_template (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    channel TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE membership_notification_outbox (
    id TEXT PRIMARY KEY,
    template_code TEXT NOT NULL,
    recipient_user_id TEXT,
    channel TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'PENDING',
    scheduled_at TEXT,
    sent_at TEXT,
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (recipient_user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_user_department_mapping (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    organization_id TEXT NOT NULL,
    position_id TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0,
    effective_from TEXT,
    effective_to TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    UNIQUE (user_id, organization_id, position_id),
    FOREIGN KEY (user_id) REFERENCES membership_user(id),
    FOREIGN KEY (organization_id) REFERENCES membership_organization_unit(id),
    FOREIGN KEY (position_id) REFERENCES membership_position(id)
);

CREATE TABLE membership_user_manager_relation (
    id TEXT PRIMARY KEY,
    manager_user_id TEXT NOT NULL,
    employee_user_id TEXT NOT NULL,
    organization_id TEXT,
    relation_type TEXT NOT NULL DEFAULT 'DIRECT',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    UNIQUE (manager_user_id, employee_user_id, organization_id),
    FOREIGN KEY (manager_user_id) REFERENCES membership_user(id),
    FOREIGN KEY (employee_user_id) REFERENCES membership_user(id),
    FOREIGN KEY (organization_id) REFERENCES membership_organization_unit(id)
);

CREATE TABLE membership_audit_retention_setting (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    retention_days INTEGER NOT NULL DEFAULT 90 CHECK (retention_days BETWEEN 1 AND 3650),
    last_checked_date TEXT,
    last_run_at TEXT,
    last_archive_at TEXT,
    last_archived_count INTEGER NOT NULL DEFAULT 0,
    last_cutoff_at TEXT,
    last_archive_filename TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    updated_by_user_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (updated_by_user_id) REFERENCES membership_user(id)
);

CREATE TABLE membership_group (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'GENERAL',
    description TEXT NOT NULL DEFAULT '',
    master_user_id TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_by_user_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (master_user_id) REFERENCES membership_user(id) ON DELETE SET NULL,
    FOREIGN KEY (created_by_user_id) REFERENCES membership_user(id) ON DELETE SET NULL
);

CREATE TABLE membership_group_member (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    added_by_user_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,

    FOREIGN KEY (group_id) REFERENCES membership_group(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES membership_user(id) ON DELETE CASCADE,
    FOREIGN KEY (added_by_user_id) REFERENCES membership_user(id) ON DELETE SET NULL
);

CREATE TABLE "membership_position" (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    level INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE "membership_organization_unit" (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    parent_id TEXT,
    path TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 0,
    unit_type TEXT NOT NULL DEFAULT 'DEPARTMENT',
    company_id TEXT,
    manager_user_id TEXT,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT,
    FOREIGN KEY (parent_id) REFERENCES "membership_organization_unit"(id),
    FOREIGN KEY (manager_user_id) REFERENCES membership_user(id)
);

CREATE TABLE report_conversation_thread (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES membership_user(id),
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
, document_type_id TEXT, general_plan_json TEXT, general_outline_json TEXT, purpose_plan_json TEXT, purpose_outline_json TEXT, outline_revision_json TEXT, pending_clarification_json TEXT, source_mode TEXT, sample_selection_json TEXT, outline_graph_nodes_json TEXT NOT NULL DEFAULT '[]', docx_graph_nodes_json TEXT NOT NULL DEFAULT '[]', docx_graph_failed_node TEXT, docx_graph_error TEXT);

CREATE TABLE report_conversation_message (
    thread_id TEXT NOT NULL REFERENCES report_conversation_thread(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL CHECK (sort_order >= 0),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TEXT,
    PRIMARY KEY (thread_id, sort_order)
);

CREATE TABLE report_conversation_trace (
    thread_id TEXT NOT NULL REFERENCES report_conversation_thread(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('llm', 'tool')),
    sort_order INTEGER NOT NULL CHECK (sort_order >= 0),
    payload_json TEXT NOT NULL,
    created_at TEXT,
    PRIMARY KEY (thread_id, kind, sort_order)
);

CREATE UNIQUE INDEX idx_report_generator_history_public_id
    ON report_generator_history(public_id);

CREATE UNIQUE INDEX idx_report_generator_dashboard_history_id
    ON report_generator_dashboard(history_id);

CREATE INDEX idx_membership_user_organization
ON membership_user(organization_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_user_role_user
ON membership_user_role(user_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_user_role_role
ON membership_user_role(role_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_role_permission_role
ON membership_role_permission(role_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_role_permission_permission
ON membership_role_permission(permission_code)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_session_user
ON membership_session(user_id, last_seen_at DESC)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_session_refresh
ON membership_session(refresh_token_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_password_reset_user
ON membership_password_reset_token(user_id, created_at DESC)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_email_verification_user
ON membership_email_verification_token(user_id, created_at DESC)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_audit_resource
ON membership_audit_log(resource_type, resource_id, created_at DESC)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_outbox_status
ON membership_notification_outbox(status, scheduled_at, created_at)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_user_department_user
ON membership_user_department_mapping(user_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_user_manager_employee
ON membership_user_manager_relation(employee_user_id)
WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX idx_membership_group_code
ON membership_group(code COLLATE NOCASE)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_group_status_name
ON membership_group(status, name)
WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX idx_membership_group_member_active
ON membership_group_member(group_id, user_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_group_member_user
ON membership_group_member(user_id, group_id)
WHERE deleted_at IS NULL;

CREATE UNIQUE INDEX uq_membership_org_active_code
ON membership_organization_unit(code)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_org_parent
ON membership_organization_unit(parent_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_membership_user_position
ON membership_user(position_id)
WHERE deleted_at IS NULL;

CREATE INDEX idx_report_conversation_thread_user_updated
ON report_conversation_thread(user_id, updated_at DESC);

CREATE TABLE app_write_revision (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL CONSTRAINT d1_write_revision_matches CHECK (version >= 0)
);

INSERT INTO app_write_revision (id, version) VALUES (1, 0);

INSERT INTO membership_audit_retention_setting (id, retention_days) VALUES (1, 90);
