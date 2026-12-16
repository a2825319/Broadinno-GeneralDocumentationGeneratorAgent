-- Keep the current report plan on its thread and append growing records separately.
ALTER TABLE report_conversation_thread
    ADD COLUMN document_type_id TEXT,
    ADD COLUMN general_plan_json TEXT,
    ADD COLUMN general_outline_json TEXT,
    ADD COLUMN purpose_plan_json TEXT,
    ADD COLUMN purpose_outline_json TEXT,
    ADD COLUMN outline_revision_json TEXT,
    ADD COLUMN pending_clarification_json TEXT,
    ADD COLUMN source_mode TEXT,
    ADD COLUMN sample_selection_json TEXT,
    ADD COLUMN outline_graph_nodes_json TEXT NOT NULL DEFAULT '[]',
    ADD COLUMN docx_graph_nodes_json TEXT NOT NULL DEFAULT '[]',
    ADD COLUMN docx_graph_failed_node TEXT,
    ADD COLUMN docx_graph_error TEXT;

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
    document_type_id = state_json::jsonb ->> 'documentTypeId',
    general_plan_json = state_json::jsonb ->> 'generalPlan',
    general_outline_json = state_json::jsonb ->> 'generalOutline',
    purpose_plan_json = state_json::jsonb ->> 'purposePlan',
    purpose_outline_json = state_json::jsonb ->> 'purposeOutline',
    outline_revision_json = state_json::jsonb ->> 'outlineRevision',
    pending_clarification_json = state_json::jsonb ->> 'pendingClarification',
    source_mode = state_json::jsonb ->> 'sourceMode',
    sample_selection_json = state_json::jsonb ->> 'sampleSelection',
    outline_graph_nodes_json = COALESCE(state_json::jsonb ->> 'outlineGraphNodes', '[]'),
    docx_graph_nodes_json = COALESCE(state_json::jsonb ->> 'docxGraphNodes', '[]'),
    docx_graph_failed_node = state_json::jsonb ->> 'docxGraphFailedNode',
    docx_graph_error = state_json::jsonb ->> 'docxGraphError';

INSERT INTO report_conversation_message (thread_id, sort_order, role, content)
SELECT thread.id, message.ordinality - 1,
       message.value ->> 'role', message.value ->> 'content'
FROM report_conversation_thread AS thread
CROSS JOIN LATERAL jsonb_array_elements(
    COALESCE(thread.state_json::jsonb -> 'messages', '[]'::jsonb)
) WITH ORDINALITY AS message(value, ordinality);

INSERT INTO report_conversation_trace (thread_id, kind, sort_order, payload_json)
SELECT thread.id, 'llm', trace.ordinality - 1, trace.value::text
FROM report_conversation_thread AS thread
CROSS JOIN LATERAL jsonb_array_elements(
    COALESCE(thread.state_json::jsonb -> 'llmTraces', '[]'::jsonb)
) WITH ORDINALITY AS trace(value, ordinality);

INSERT INTO report_conversation_trace (thread_id, kind, sort_order, payload_json)
SELECT thread.id, 'tool', trace.ordinality - 1, trace.value::text
FROM report_conversation_thread AS thread
CROSS JOIN LATERAL jsonb_array_elements(
    COALESCE(thread.state_json::jsonb -> 'toolUsages', '[]'::jsonb)
) WITH ORDINALITY AS trace(value, ordinality);

-- The node state snapshots repeat LLM traces and have no active consumer.
UPDATE report_conversation_thread SET state_json = '{}';
ALTER TABLE report_conversation_thread DROP COLUMN state_json;

INSERT INTO membership_schema_migrations (version, description)
VALUES ('V1.14', 'Split report thread messages and traces from current plan')
ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description;
