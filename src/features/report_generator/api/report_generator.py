import base64
import json
import logging
from queue import Empty, Queue
from threading import Thread
from time import perf_counter
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from src.features.membership.core.auth_middleware import require_permission
from src.features.membership.services.report_plan_service import request_upgrade
from src.features.membership.core.exceptions import MembershipError
from src.features.report_generator.services.report_quota import LIMITS, ReportActor, report_actor, reserve, usage_snapshot
from src.shared.database.connection import DatabaseWriteConflict
from src.shared.request_timing import elapsed_ms, error_fields, log_request_timing
from src.features.report_generator.services.domain_report_service import (
    DOCX_MIME_TYPE,
)
from src.features.report_generator.services.report_chat_service import (
    InvalidReportRequest,
    ReportQuickStart,
    load_report_quick_starts,
)
from src.features.report_generator.services.report_chat.current_draft import export_current_draft
from src.features.report_generator.services.report_chat.graph_trace import DocxGraphTrace
# 查詢既有報告的歷史清單與儀表板
from src.features.report_generator.services.report_generator_service import (
    get_report_dashboard,
    list_report_history,
)
from src.features.report_generator.services.report_thread_service import (
    ReportThreadFinalizeCommand,
    ReportThreadConflict,
    ReportThreadMessageCommand,
    ReportThreadState,
    add_report_thread_message,
    delete_report_thread,
    get_report_thread,
    list_report_threads,
    save_report_docx_graph_trace,
)


report_generator_router = APIRouter(
    tags=["report-generator"],
)
logger = logging.getLogger(__name__)


def _save_docx_trace(
    thread_id: str, user_id: str, updated_at: str, trace: DocxGraphTrace,
    error_message: str | None = None,
) -> None:
    try:
        save_report_docx_graph_trace(
            thread_id, user_id, updated_at, trace.nodes,
            failed_node=trace.failed_node if error_message else None,
            error_message=error_message,
        )
    except Exception:
        logger.exception("could not save DOCX graph trace")


@report_generator_router.post("/api/report-generator/upgrade-request")
def request_paid_plan(user: dict = Depends(require_permission("report-generator.create"))):
    return {"upgradeRequestedAt": request_upgrade(user["id"])}


@report_generator_router.get("/api/report-generator/plans")
def get_report_plans():
    return {"plans": LIMITS}


@report_generator_router.get("/api/report-generator/usage")
def get_report_usage(response: Response, actor: ReportActor = Depends(report_actor)):
    response.headers["Cache-Control"] = "private, no-store"
    return usage_snapshot(actor)


@report_generator_router.get("/api/report-generator/threads")
def get_report_threads(response: Response, actor: ReportActor = Depends(report_actor)):
    response.headers["Cache-Control"] = "private, no-store"
    return list_report_threads(actor.id)


@report_generator_router.post("/api/report-generator/threads/{thread_id}/messages")
def post_report_thread_message(
    thread_id: str,
    command: ReportThreadMessageCommand,
    actor: ReportActor = Depends(report_actor),
):
    started_at = perf_counter()
    log_request_timing("report_thread_message_started", method="POST")
    try:
        with reserve(actor, "messages"):
            return add_report_thread_message(thread_id, actor.id, command)
    except MembershipError:
        raise
    except PermissionError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ReportThreadConflict, DatabaseWriteConflict) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except InvalidReportRequest as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        log_request_timing(
            "report_thread_message_failed", level="ERROR", method="POST", status=502,
            stage=getattr(error, "_request_stage", "process_message"),
            duration_ms=elapsed_ms(started_at), **error_fields(error, stack=True),
            **getattr(error, "_report_llm", {}),
        )
        raise HTTPException(status_code=502, detail="報告大綱整理失敗，請重試") from error


@report_generator_router.delete("/api/report-generator/threads/{thread_id}")
def remove_report_thread(
    thread_id: str, actor: ReportActor = Depends(report_actor)
):
    if not delete_report_thread(thread_id, actor.id):
        raise HTTPException(status_code=404, detail="報告對話不存在")
    return {"deleted": True}


def _export(state: ReportThreadState, graph_trace: DocxGraphTrace, progress=None):
    return export_current_draft(
        document_type_id=state.documentTypeId,
        plan=state.generalPlan,
        outline=state.generalOutline,
        purpose_plan=state.purposePlan,
        purpose_outline=state.purposeOutline,
        messages=state.messages,
        llm_traces=state.llmTraces,
        tool_usages=state.toolUsages,
        use_sample_data=state.sourceMode != "user_data",
        source_mode=state.sourceMode,
        sample_selection=state.sampleSelection,
        graph_trace=graph_trace,
        progress_callback=progress,
        outline_graph_nodes=state.outlineGraphNodes,
        outline_graph_state_outputs=state.outlineGraphStateOutputs,
    )


@report_generator_router.post("/api/report-generator/threads/{thread_id}/generate")
def generate_report_thread_document(
    thread_id: str,
    command: ReportThreadFinalizeCommand,
    actor: ReportActor = Depends(report_actor),
):
    thread = None
    graph_trace = DocxGraphTrace()
    try:
        thread = get_report_thread(thread_id, actor.id, include_traces=True)
        if thread is None:
            raise HTTPException(status_code=404, detail="報告對話不存在")
        state = ReportThreadState.model_validate(thread)
        with reserve(actor, "reports"):
            report_bytes, filename = _export(state, graph_trace)
        _save_docx_trace(thread_id, actor.id, thread["updatedAt"], graph_trace)
    except (InvalidReportRequest, ValueError) as error:
        if thread:
            _save_docx_trace(thread_id, actor.id, thread["updatedAt"], graph_trace, str(error))
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (HTTPException, MembershipError):
        raise
    except Exception as error:
        logger.exception("report thread generation failed")
        if thread:
            _save_docx_trace(
                thread_id, actor.id, thread["updatedAt"], graph_trace,
                "報告產生失敗，請確認服務設定後重試",
            )
        raise HTTPException(status_code=502, detail="報告產生失敗，請確認服務設定後重試") from error
    return Response(
        content=report_bytes,
        media_type=DOCX_MIME_TYPE,
        headers={"Content-Disposition": content_disposition(filename)},
    )


@report_generator_router.post("/api/report-generator/threads/{thread_id}/generate/stream")
def stream_report_thread_document(
    thread_id: str,
    command: ReportThreadFinalizeCommand,
    actor: ReportActor = Depends(report_actor),
):
    thread = get_report_thread(thread_id, actor.id, include_traces=True)
    if thread is None:
        raise HTTPException(status_code=404, detail="報告對話不存在")
    state = ReportThreadState.model_validate(thread)

    event_queue: Queue[dict | None] = Queue()

    def progress(percent: int, label: str) -> None:
        event_queue.put({"type": "progress", "percent": percent, "label": label})

    def generate() -> None:
        graph_trace = DocxGraphTrace(
            on_node=lambda node: event_queue.put({"type": "graph_node", "node": node}),
        )
        try:
            with reservation:
                report_bytes, filename = _export(state, graph_trace, progress)
            _save_docx_trace(thread_id, actor.id, thread["updatedAt"], graph_trace)
            event_queue.put({
                "type": "complete",
                "filename": filename,
                "graphNodes": graph_trace.nodes,
                "contentBase64": base64.b64encode(report_bytes).decode("ascii"),
            })
        except (InvalidReportRequest, ValueError) as error:
            message = str(error)
            _save_docx_trace(
                thread_id, actor.id, thread["updatedAt"], graph_trace, message,
            )
            event_queue.put({
                "type": "error", "message": message,
                "graphNodes": graph_trace.nodes,
                "failedNode": graph_trace.failed_node,
            })
        except Exception:
            logger.exception("report thread streaming generation failed")
            message = "報告產生失敗，請確認服務設定後重試"
            _save_docx_trace(
                thread_id, actor.id, thread["updatedAt"], graph_trace, message,
            )
            event_queue.put({
                "type": "error",
                "message": message,
                "graphNodes": graph_trace.nodes,
                "failedNode": graph_trace.failed_node,
            })
        finally:
            event_queue.put(None)

    # Reserve before HTTP headers are sent. The worker owns the reservation,
    # so disconnecting the stream cannot refund a completed report.
    reservation = reserve(actor, "reports")
    try:
        Thread(target=generate, daemon=True).start()
    except Exception:
        reservation.refund()
        raise

    def events():
        yield json.dumps({"type": "progress", "percent": 0, "label": "開始產生報告"}, ensure_ascii=False) + "\n"
        while True:
            try:
                event = event_queue.get(timeout=15)
            except Empty:
                yield json.dumps({"type": "heartbeat"}) + "\n"
                continue
            if event is None:
                break
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def content_disposition(filename: str) -> str:
    encoded_filename = quote(filename)
    return f"attachment; filename=\"report.docx\"; filename*=UTF-8''{encoded_filename}"


@report_generator_router.get(
    "/api/report-generator/quick-starts",
    response_model=list[ReportQuickStart],
    dependencies=[Depends(report_actor)],
)
def get_report_quick_starts(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return load_report_quick_starts()
    except Exception as error:
        logger.exception("report quick starts failed to load")
        raise HTTPException(status_code=500, detail="預設報告資料載入失敗") from error


# 舊版財務徵審產生流程暫停使用；歷史資料查詢 API 留供既有報告檢視。
# generate_and_store_credit_report() 保留在 report_generator_service.py 作為舊版參考。


@report_generator_router.get(
    "/api/report-generator/history",
    dependencies=[Depends(require_permission("report-generator.history"))],
)
async def get_report_history(
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=10, ge=1, le=100),
    offset: int | None = Query(default=None, ge=0),
    keyword: str = Query(default=""),
    status: str = Query(default=""),
):
    return list_report_history(
        page=page,
        page_size=pageSize,
        offset=offset,
        keyword=keyword,
        status=status,
    )


@report_generator_router.get(
    "/api/report-generator/history/{history_id}/dashboard",
    dependencies=[Depends(require_permission("report-generator.history"))],
)
async def get_report_dashboard_item(history_id: int):
    dashboard = get_report_dashboard(history_id)
    if not dashboard:
        raise HTTPException(status_code=404, detail="歷史報告儀表板資料不存在")
    return {"dashboard": dashboard}


# TODO: 歷史報告下載功能尚未完成。
# 雲端部署目前不保存 DOCX 實體檔案，因此先停用下載 API；待串接物件儲存後再恢復。
# @report_generator_router.get(
#     "/api/report-generator/history/{public_id}/download",
#     dependencies=[Depends(require_permission("report-generator.history"))],
# )
# async def download_report(public_id: str):
#     try:
#         file_path, filename = get_report_download_path(public_id)
#     except FileNotFoundError as error:
#         raise HTTPException(status_code=404, detail=str(error)) from error
#
#     return FileResponse(
#         path=file_path,
#         media_type=DOCX_MIME_TYPE,
#         headers={"Content-Disposition": content_disposition(filename)},
#     )
