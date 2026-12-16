-- Keep the current report plan on its thread and append growing records separately.
BEGIN;

ALTER TABLE report_conversation_thread ADD COLUMN document_type_id TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN general_plan_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN general_outline_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN purpose_plan_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN purpose_outline_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN outline_revision_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN pending_clarification_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN source_mode TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN sample_selection_json TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN outline_graph_nodes_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE report_conversation_thread ADD COLUMN docx_graph_nodes_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE report_conversation_thread ADD COLUMN docx_graph_failed_node TEXT;
ALTER TABLE report_conversation_thread ADD COLUMN docx_graph_error TEXT;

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

UPDATE report_conversation_thread SET
    document_type_id = json_extract(state_json, '$.documentTypeId'),
    general_plan_json = json_extract(state_json, '$.generalPlan'),
    general_outline_json = json_extract(state_json, '$.generalOutline'),
    purpose_plan_json = json_extract(state_json, '$.purposePlan'),
    purpose_outline_json = json_extract(state_json, '$.purposeOutline'),
    outline_revision_json = json_extract(state_json, '$.outlineRevision'),
    pending_clarification_json = json_extract(state_json, '$.pendingClarification'),
    source_mode = json_extract(state_json, '$.sourceMode'),
    sample_selection_json = json_extract(state_json, '$.sampleSelection'),
    outline_graph_nodes_json = COALESCE(json_extract(state_json, '$.outlineGraphNodes'), '[]'),
    docx_graph_nodes_json = COALESCE(json_extract(state_json, '$.docxGraphNodes'), '[]'),
    docx_graph_failed_node = json_extract(state_json, '$.docxGraphFailedNode'),
    docx_graph_error = json_extract(state_json, '$.docxGraphError');

INSERT INTO report_conversation_message (thread_id, sort_order, role, content)
SELECT thread.id, CAST(message.key AS INTEGER),
       json_extract(message.value, '$.role'), json_extract(message.value, '$.content')
FROM report_conversation_thread AS thread,
     json_each(thread.state_json, '$.messages') AS message;

INSERT INTO report_conversation_trace (thread_id, kind, sort_order, payload_json)
SELECT thread.id, 'llm', CAST(trace.key AS INTEGER), trace.value
FROM report_conversation_thread AS thread,
     json_each(thread.state_json, '$.llmTraces') AS trace;

INSERT INTO report_conversation_trace (thread_id, kind, sort_order, payload_json)
SELECT thread.id, 'tool', CAST(trace.key AS INTEGER), trace.value
FROM report_conversation_thread AS thread,
     json_each(thread.state_json, '$.toolUsages') AS trace;

-- The node state snapshots repeat LLM traces and have no active consumer.
UPDATE report_conversation_thread SET state_json = '{}';
ALTER TABLE report_conversation_thread DROP COLUMN state_json;

INSERT INTO membership_schema_migrations (version, description)
VALUES ('V1.14', 'Split report thread messages and traces from current plan')
ON CONFLICT (version) DO UPDATE SET description = excluded.description;

COMMIT;
