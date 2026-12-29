"""Account-scoped report conversations, current plans, and append-only records."""

import json
from collections import defaultdict
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from src.features.membership.core.database import get_membership_connection, membership_transaction
from src.features.membership.core.time import utc_now_iso
from src.features.report_generator.services.report_chat_service import (
    GeneralDocumentOutline,
    GeneralDocumentPlan,
    PendingClarification,
    PurposeDocumentOutline,
    PurposeDocumentPlan,
    ReportChatMessage,
    ReportOutlineRequest,
    create_report_outline,
)
from src.features.report_generator.services.domain_report_service import ReportLLMTrace
from src.features.report_generator.services.report_chat.graph_state_output import GraphNodeStateOutput
from src.features.report_generator.services.report_chat.schemas import ReportSampleSelection, ReportToolUsage
from src.shared.database.connection import DatabaseIntegrityError
from src.shared.database.serialization import database_json_dumps
from src.shared.request_timing import measure_request_stage


class ReportThreadMessageCommand(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


class ReportThreadFinalizeCommand(BaseModel):
    confirmed: Literal[True]


class ReportThreadConflict(Exception):
    """Another request changed the thread while its next outline was being drafted."""


class ReportOutlineRevision(BaseModel):
    """The outline immediately before the latest saved outline change."""

    previousGeneralOutline: GeneralDocumentOutline | None = None
    previousPurposeOutline: PurposeDocumentOutline | None = None


class ReportThreadState(BaseModel):
    messages: list[ReportChatMessage] = Field(default_factory=list)
    documentTypeId: str | None = None
    generalPlan: GeneralDocumentPlan | None = None
    generalOutline: GeneralDocumentOutline | None = None
    purposePlan: PurposeDocumentPlan | None = None
    purposeOutline: PurposeDocumentOutline | None = None
    outlineRevision: ReportOutlineRevision | None = None
    pendingClarification: PendingClarification | None = None
    sourceMode: Literal["default_json", "user_data"] | None = None
    sampleSelection: ReportSampleSelection | None = None
    llmTraces: list[ReportLLMTrace] = Field(default_factory=list)
    toolUsages: list[ReportToolUsage] = Field(default_factory=list)
    outlineGraphNodes: list[str] = Field(default_factory=list)
    outlineGraphStateOutputs: list[GraphNodeStateOutput] = Field(default_factory=list)
    docxGraphNodes: list[str] = Field(default_factory=list)
    docxGraphFailedNode: str | None = None
    docxGraphError: str | None = None


_THREAD_STATE_COLUMNS = (
    "document_type_id",
    "general_plan_json",
    "general_outline_json",
    "purpose_plan_json",
    "purpose_outline_json",
    "outline_revision_json",
    "pending_clarification_json",
    "source_mode",
    "sample_selection_json",
    "outline_graph_nodes_json",
    "docx_graph_nodes_json",
    "docx_graph_failed_node",
    "docx_graph_error",
)


def _decode_json(value: str | None) -> Any:
    return json.loads(value) if value is not None else None


def _encode_json(value: BaseModel | None) -> str | None:
    return (
        database_json_dumps(value.model_dump(mode="json"), ensure_ascii=False)
        if value is not None else None
    )


def _thread_state_values(state: ReportThreadState) -> list[Any]:
    return [
        state.documentTypeId,
        _encode_json(state.generalPlan),
        _encode_json(state.generalOutline),
        _encode_json(state.purposePlan),
        _encode_json(state.purposeOutline),
        _encode_json(state.outlineRevision),
        _encode_json(state.pendingClarification),
        state.sourceMode,
        _encode_json(state.sampleSelection),
        database_json_dumps(state.outlineGraphNodes, ensure_ascii=False),
        database_json_dumps(state.docxGraphNodes, ensure_ascii=False),
        state.docxGraphFailedNode,
        state.docxGraphError,
    ]


def _thread(
    row: Any, messages: list[dict[str, str]],
    llm_traces: list[ReportLLMTrace] | None = None,
    tool_usages: list[ReportToolUsage] | None = None,
) -> dict[str, Any]:
    state = ReportThreadState(
        messages=messages,
        documentTypeId=row["document_type_id"],
        generalPlan=_decode_json(row["general_plan_json"]),
        generalOutline=_decode_json(row["general_outline_json"]),
        purposePlan=_decode_json(row["purpose_plan_json"]),
        purposeOutline=_decode_json(row["purpose_outline_json"]),
        outlineRevision=_decode_json(row["outline_revision_json"]),
        pendingClarification=_decode_json(row["pending_clarification_json"]),
        sourceMode=row["source_mode"],
        sampleSelection=_decode_json(row["sample_selection_json"]),
        llmTraces=llm_traces or [],
        toolUsages=tool_usages or [],
        outlineGraphNodes=_decode_json(row["outline_graph_nodes_json"]) or [],
        docxGraphNodes=_decode_json(row["docx_graph_nodes_json"]) or [],
        docxGraphFailedNode=row["docx_graph_failed_node"],
        docxGraphError=row["docx_graph_error"],
    )
    return {
        "id": row["id"],
        "title": row["title"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        **state.model_dump(mode="json"),
    }


def list_report_threads(user_id: str) -> list[dict[str, Any]]:
    with get_membership_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM report_conversation_thread WHERE user_id = ? AND guest_owner IS NULL "
            "ORDER BY updated_at DESC, id DESC",
            [user_id],
        ).fetchall()
        message_rows = connection.execute(
            "SELECT message.thread_id, message.role, message.content "
            "FROM report_conversation_message AS message "
            "JOIN report_conversation_thread AS thread ON thread.id = message.thread_id "
            "WHERE thread.user_id = ? AND thread.guest_owner IS NULL ORDER BY message.thread_id, message.sort_order",
            [user_id],
        ).fetchall()
        messages_by_thread: dict[str, list[dict[str, str]]] = defaultdict(list)
        for message in message_rows:
            messages_by_thread[message["thread_id"]].append({
                "role": message["role"], "content": message["content"],
            })
        return [_thread(row, messages_by_thread[row["id"]]) for row in rows]


def get_report_thread(
    thread_id: str, user_id: str, *, include_traces: bool = False,
) -> dict[str, Any] | None:
    with get_membership_connection() as connection:
        row = connection.execute(
            "SELECT * FROM report_conversation_thread WHERE id = ? AND user_id = ? AND guest_owner IS NULL",
            [thread_id, user_id],
        ).fetchone()
        if row is None:
            return None
        message_rows = connection.execute(
            "SELECT role, content FROM report_conversation_message "
            "WHERE thread_id = ? ORDER BY sort_order", [thread_id],
        ).fetchall()
        messages = [
            {"role": message["role"], "content": message["content"]}
            for message in message_rows
        ]
        llm_traces: list[ReportLLMTrace] = []
        tool_usages: list[ReportToolUsage] = []
        if include_traces:
            trace_rows = connection.execute(
                "SELECT kind, payload_json FROM report_conversation_trace "
                "WHERE thread_id = ? ORDER BY kind, sort_order", [thread_id],
            ).fetchall()
            for trace in trace_rows:
                if trace["kind"] == "llm":
                    llm_traces.append(ReportLLMTrace.model_validate_json(trace["payload_json"]))
                else:
                    tool_usages.append(ReportToolUsage.model_validate_json(trace["payload_json"]))
        return _thread(row, messages, llm_traces, tool_usages)


def add_report_thread_message(
    thread_id: str, user_id: str, command: ReportThreadMessageCommand
) -> dict[str, Any]:
    # A UUID prevents path-like or arbitrary user-provided thread identifiers.
    UUID(thread_id)
    with measure_request_stage("load_thread"):
        existing = get_report_thread(thread_id, user_id)
        if existing is None:
            with get_membership_connection() as connection:
                owner = connection.execute(
                    "SELECT user_id FROM report_conversation_thread WHERE id = ?", [thread_id]
                ).fetchone()
                if owner is not None:
                    raise PermissionError("報告對話不存在")

        previous = ReportThreadState.model_validate(existing or {})
    with measure_request_stage("prepare_outline"):
        previous_general_outline = (
            previous.generalOutline.model_copy(deep=True) if previous.generalOutline else None
        )
        previous_purpose_outline = (
            previous.purposeOutline.model_copy(deep=True) if previous.purposeOutline else None
        )
        content = command.content.strip()
        if not content:
            raise ValueError("請輸入報告需求")
        user_message = ReportChatMessage(role="user", content=content)
        messages = [*previous.messages[-28:], user_message]
    with measure_request_stage("create_outline"):
        result = create_report_outline(
            ReportOutlineRequest(
                messages=messages,
                currentDocumentTypeId=previous.documentTypeId,
                currentGeneralPlan=previous.generalPlan,
                currentGeneralOutline=previous.generalOutline,
                currentPurposePlan=previous.purposePlan,
                currentPurposeOutline=previous.purposeOutline,
                pendingClarification=previous.pendingClarification,
                currentSourceMode=previous.sourceMode,
                currentSampleSelection=previous.sampleSelection,
            )
        )
    with measure_request_stage("serialize_thread"):
        outline_changed = (
            previous_general_outline != result.generalOutline
            or previous_purpose_outline != result.purposeOutline
        )
        state = ReportThreadState(
            messages=[
                *previous.messages,
                user_message,
                ReportChatMessage(role="assistant", content=result.assistantMessage),
            ],
            documentTypeId=result.documentTemplate.id if result.documentTemplate else None,
            generalPlan=result.generalPlan,
            generalOutline=result.generalOutline,
            purposePlan=result.purposePlan,
            purposeOutline=result.purposeOutline,
            outlineRevision=(
                ReportOutlineRevision(
                    previousGeneralOutline=previous_general_outline,
                    previousPurposeOutline=previous_purpose_outline,
                )
                if outline_changed else previous.outlineRevision
            ),
            pendingClarification=result.pendingClarification,
            sourceMode=result.sourceMode,
            sampleSelection=result.sampleSelection,
            llmTraces=result.llmTraces,
            toolUsages=result.toolUsages,
            outlineGraphNodes=result.graphNodes,
            docxGraphNodes=[],
            docxGraphFailedNode=None,
            docxGraphError=None,
        )
        now = utc_now_iso()
        title = (existing or {}).get("title") or content[:80]
        state_values = _thread_state_values(state)
    with measure_request_stage("save_thread"), membership_transaction() as connection:
        d1 = connection.settings.mode == "d1"
        if d1:
            # D1 batches are committed after the reads. The adapter verifies
            # that no writer changed the read snapshot before committing.
            current = connection.execute(
                "SELECT user_id, guest_owner, updated_at FROM report_conversation_thread WHERE id = ?",
                [thread_id],
            ).fetchone()
            if current and (current["guest_owner"] is not None or current["user_id"] != user_id):
                raise PermissionError("報告對話不存在")
            if (current["updated_at"] if current else None) != (existing or {}).get("updatedAt"):
                raise ReportThreadConflict("這段報告對話已在其他視窗更新，請重新整理後再傳送")
            trace_orders = {
                row["kind"]: row["next_order"]
                for row in connection.execute(
                    "SELECT kind, MAX(sort_order) + 1 AS next_order "
                    "FROM report_conversation_trace WHERE thread_id = ? GROUP BY kind",
                    [thread_id],
                )
            }
        if existing:
            assignments = ", ".join(f"{column} = ?" for column in _THREAD_STATE_COLUMNS)
            cursor = connection.execute(
                f"UPDATE report_conversation_thread SET title = ?, {assignments}, updated_at = ? "
                "WHERE id = ? AND user_id = ? AND guest_owner IS NULL AND updated_at = ?",
                [title, *state_values, now, thread_id, user_id, existing["updatedAt"]],
            )
            if not d1 and cursor.rowcount == 0:
                raise ReportThreadConflict("這段報告對話已在其他視窗更新，請重新整理後再傳送")
        else:
            try:
                columns = ("id", "user_id", "title", *_THREAD_STATE_COLUMNS, "created_at", "updated_at")
                placeholders = ", ".join("?" for _ in columns)
                connection.execute(
                    f"INSERT INTO report_conversation_thread ({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    [thread_id, user_id, title, *state_values, now, now],
                )
            except DatabaseIntegrityError as error:
                raise ReportThreadConflict("這段報告對話已建立，請重新整理後再傳送") from error
        next_message_order = len(previous.messages)
        connection.executemany(
            "INSERT INTO report_conversation_message "
            "(thread_id, sort_order, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
            [
                [thread_id, next_message_order, "user", user_message.content, now],
                [thread_id, next_message_order + 1, "assistant", result.assistantMessage, now],
            ],
        )
        for kind, traces in (("llm", result.llmTraces), ("tool", result.toolUsages)):
            if not traces:
                continue
            if d1:
                next_order = trace_orders.get(kind, 0)
            else:
                next_order = connection.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order "
                    "FROM report_conversation_trace WHERE thread_id = ? AND kind = ?",
                    [thread_id, kind],
                ).fetchone()["next_order"]
            connection.executemany(
                "INSERT INTO report_conversation_trace "
                "(thread_id, kind, sort_order, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    [thread_id, kind, next_order + index,
                     database_json_dumps(trace.model_dump(mode="json"), ensure_ascii=False), now]
                    for index, trace in enumerate(traces)
                ],
            )
    with measure_request_stage("reload_thread"):
        return {
            **(get_report_thread(thread_id, user_id) or {}),
            "graphNodes": result.graphNodes,
        }


def save_report_docx_graph_trace(
    thread_id: str, user_id: str, expected_updated_at: str, graph_nodes: list[str],
    *, failed_node: str | None = None, error_message: str | None = None,
) -> bool:
    """Save the latest download attempt if the conversation has not changed."""
    with membership_transaction() as connection:
        cursor = connection.execute(
            "UPDATE report_conversation_thread SET docx_graph_nodes_json = ?, "
            "docx_graph_failed_node = ?, docx_graph_error = ? "
            "WHERE id = ? AND user_id = ? AND guest_owner IS NULL AND updated_at = ?",
            [database_json_dumps(graph_nodes, ensure_ascii=False), failed_node,
             error_message[:1000] if error_message else None,
             thread_id, user_id, expected_updated_at],
        )
    return cursor.rowcount > 0


def delete_report_thread(thread_id: str, user_id: str) -> bool:
    with membership_transaction() as connection:
        cursor = connection.execute(
            "DELETE FROM report_conversation_thread WHERE id = ? AND user_id = ? AND guest_owner IS NULL",
            [thread_id, user_id],
        )
    return cursor.rowcount > 0


