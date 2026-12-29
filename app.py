import os
import sys
import asyncio
from contextlib import suppress
import json
import logging
import re
from time import perf_counter
from typing import List

import uvicorn

from fastapi import FastAPI, APIRouter, HTTPException, Request
from dotenv import load_dotenv

load_dotenv()

from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from src.shared.database.db_path import build_database_diagnostics
from src.shared.database.connection import DatabaseWriteConflict
from src.shared.database.config import get_database_settings
from src.shared.request_timing import (
    REQUEST_TIMING_HEADER, RequestTimingMiddleware, measure_request_stage, request_timing_id,
)

from src.features.membership.api.system_controller import membership_system_router
from src.features.membership.api.auth_controller import membership_auth_router
from src.features.membership.api.menu_controller import menu_router
from src.features.membership.api.rbac_controller import rbac_router
from src.features.membership.api.user_controller import membership_user_router
from src.features.membership.api.organization_controller import organization_router
from src.features.membership.api.notification_controller import membership_admin_router
from src.features.membership.api.group_controller import group_router
from src.features.workspace.api import create_workspace_router
from src.features.membership.core.exceptions import (
    ConflictError,
    MembershipError,
    ValidationFailureError,
    http_error_handler,
    membership_error_handler,
    unhandled_error_handler,
)
from src.features.membership.core.audit_middleware import audit_http_middleware
from src.features.membership.services.audit_retention_service import run_audit_retention_scheduler
from src.features.membership.services.bootstrap_service import ensure_membership_infrastructure


# 要開啟python專案時，都要下這個指令開啟該專案的虛擬環境
# python3 -m venv venv
# source venv/bin/activate


def env_flag_enabled(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().upper() == "TRUE"


d1_enabled = get_database_settings().mode == "d1"
credit_chatbot_enabled = env_flag_enabled("CREDIT_CHATBOT_ENABLED", default=not d1_enabled)
audit_retention_enabled = env_flag_enabled("AUDIT_RETENTION_ENABLED", default=not d1_enabled)
report_generator_enabled = env_flag_enabled("REPORT_GENERATOR_ENABLED", default=True)
if d1_enabled and (credit_chatbot_enabled or audit_retention_enabled):
    raise RuntimeError("D1 mode supports the report and membership backend with audit archiving disabled.")
app = FastAPI(title="通用報告平台")
app.middleware("http")(audit_http_middleware)
api_router = APIRouter()

if report_generator_enabled:
    from src.features.report_generator.api.report_generator import report_generator_router

    api_router.include_router(report_generator_router)

if credit_chatbot_enabled:
    from src.features.chatbot.api.chatbot import chatbot_router
    from src.features.chatbot.api.chatbot_with_external import chatbot_with_external_router
    from src.features.chatbot.api.conversation_history import conversation_history_router
    from src.features.chatbot.api.document_upload import document_upload_router
    from src.features.chatbot.api.expert_knowledge import (
        expert_knowledge_analysis_router,
        expert_knowledge_anchor_router,
        expert_knowledge_entries_router,
    )
    from src.features.chatbot.api.warehouse_data import warehouse_data_router
    from src.features.chatbot.core.agent.checkpointer import (
        close_graph_checkpointer,
        initialize_graph_checkpointer,
    )

    api_router.include_router(chatbot_router)
    api_router.include_router(chatbot_with_external_router)
    api_router.include_router(conversation_history_router)
    api_router.include_router(document_upload_router)
    api_router.include_router(warehouse_data_router)
    api_router.include_router(expert_knowledge_entries_router)
    api_router.include_router(expert_knowledge_anchor_router)
    api_router.include_router(expert_knowledge_analysis_router)

api_router.include_router(membership_system_router)
api_router.include_router(membership_auth_router)
api_router.include_router(rbac_router)
api_router.include_router(menu_router)
api_router.include_router(membership_user_router)
api_router.include_router(organization_router)
api_router.include_router(membership_admin_router)
api_router.include_router(group_router)
api_router.include_router(create_workspace_router(
    chat_enabled=credit_chatbot_enabled,
    reports_enabled=report_generator_enabled,
))
app.include_router(api_router)
app.add_exception_handler(MembershipError, membership_error_handler)
app.add_exception_handler(HTTPException, http_error_handler)
app.add_exception_handler(Exception, unhandled_error_handler)
logger = logging.getLogger(__name__)
audit_retention_scheduler_task: asyncio.Task | None = None


@app.exception_handler(RequestValidationError)
async def handle_request_validation(request: Request, error: RequestValidationError):
    if request.url.path in ("/api/membership/auth/login", "/api/membership/auth/register"):
        if any(issue["loc"][-1:] == ("turnstileToken",) for issue in error.errors()):
            message = "請完成人機驗證後再送出。"
            return await membership_error_handler(request, ValidationFailureError(message, {"turnstileToken": message}))
        if request.url.path.endswith("/login"):
            return await membership_error_handler(request, ValidationFailureError("請檢查登入帳號與密碼格式。"))
    if request.url.path == "/api/membership/auth/email-verification/verify":
        return await membership_error_handler(request, ValidationFailureError("驗證連結格式不正確，請重新開啟信中的連結。"))
    if request.url.path in ("/api/membership/auth/register", "/api/membership/auth/email-verification/request"):
        # FastAPI's default response can echo the submitted password.
        messages = {
            "email": "請輸入有效的電子信箱。",
            "displayName": "請輸入顯示名稱，最多 100 個字元。",
            "password": "密碼須為 8 至 16 碼，包含半形英文字母、數字及符號，不可有空白。",
        }
        fields = {}
        for issue in error.errors():
            field = issue["loc"][-1] if issue["loc"] else None
            if field in messages:
                fields[field] = messages[field]
        message = next(iter(fields.values()), "註冊資料格式不正確，請檢查各欄位。")
        return await membership_error_handler(request, ValidationFailureError(message, fields))
    return await request_validation_exception_handler(request, error)


@app.exception_handler(DatabaseWriteConflict)
async def handle_database_write_conflict(request: Request, error: DatabaseWriteConflict):
    return await membership_error_handler(request, ConflictError(str(error)))


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.on_event("startup")
async def start_audit_retention_scheduler() -> None:
    global audit_retention_scheduler_task
    timing_token = request_timing_id.set(os.getenv("STARTUP_REQUEST_TIMING_ID"))
    try:
        with measure_request_stage("membership_startup"):
            ensure_membership_infrastructure()
    finally:
        request_timing_id.reset(timing_token)
    if credit_chatbot_enabled:
        initialize_graph_checkpointer()
    if audit_retention_enabled:
        audit_retention_scheduler_task = asyncio.create_task(
            run_audit_retention_scheduler(),
            name="audit-log-retention-scheduler",
        )


@app.on_event("shutdown")
async def stop_audit_retention_scheduler() -> None:
    global audit_retention_scheduler_task
    if audit_retention_scheduler_task is not None:
        audit_retention_scheduler_task.cancel()
        with suppress(asyncio.CancelledError):
            await audit_retention_scheduler_task
        audit_retention_scheduler_task = None
    if credit_chatbot_enabled:
        close_graph_checkpointer()


DEFAULT_CORS_ALLOW_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
    "https://aitc-credit-investigation-chat-bot.vercel.app",
    "https://aitc-credit-investigation-chat-bot-web-ashqnxvdk.vercel.app",
    "https://aitc-creditinvestigationchatbotwebui.onrender.com",
    "https://aitc-g63d.onrender.com",
]


def parse_cors_allow_origins() -> List[str]:
    configured = os.getenv("CORS_ALLOW_ORIGINS", "")
    configured_origins = [origin.strip() for origin in configured.split(",") if origin.strip()]
    return list(dict.fromkeys([*DEFAULT_CORS_ALLOW_ORIGINS, *configured_origins]))


allow_origins = parse_cors_allow_origins()
is_render_deploy = env_flag_enabled("IS_RENDER_DEPLOY", default=False)
allow_origin_regex = (
    r"https://.*\.onrender\.com" if is_render_deploy and not os.getenv("CORS_ALLOW_ORIGINS") else None
)

app = CORSMiddleware(
    app=app,
    allow_origins=allow_origins,
    allow_origin_regex=allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Disposition",
        "X-Report-History-Id",
        "X-Report-Dashboard-Id",
        "X-Report-Dashboard-Path",
        "X-Request-ID",
        REQUEST_TIMING_HEADER,
    ],
)
app = RequestTimingMiddleware(
    app,
    thread_path=re.compile(r"/api/report-generator/threads/(?P<thread_id>[0-9a-fA-F-]{32,36})/messages"),
)


def log_database_diagnostics() -> None:
    diagnostics = build_database_diagnostics()
    logger.warning("Database diagnostics:\n%s", json.dumps(diagnostics, ensure_ascii=False, indent=2))


log_database_diagnostics()


# 建立 VectorStore
# client = chromadb.HttpClient(host="localhost", port=8000)
# embeddings = OpenAIEmbeddings(model="text-embedding-3-large")

# vector_store = Chroma(
#     client=client, collection_name="a-test-collection", embedding_function=embeddings
# )


# Terminal chat mode
async def terminal_chat():
    from langchain_core.messages import HumanMessage

    from src.features.chatbot.core.agent.graph import graph

    while True:
        user_input = input("You: ")
        if user_input.lower() in ("exit", "quit"):
            break
        try:
            started_at = perf_counter()
            # graph_answer = graph.invoke({"user_input": user_input})
            graph_answer = graph.invoke(
                {
                    "messages": [HumanMessage(content=user_input)],
                    "user_input": user_input,
                },
                config={"configurable": {"thread_id": "1"}},
            )
            print(f"[timing] terminal_chat.total_graph_to_final_answer took {perf_counter() - started_at:.3f}s")
            # print("graph_answer==========:", graph_answer)

            # print("The answer is :", graph_answer["answer"])
        except Exception as err:
            print("Error:", err, file=sys.stderr)


if __name__ == "__main__":
    host = "0.0.0.0" if is_render_deploy else "localhost"
    default_port = 10000 if is_render_deploy else 3009
    port = int(os.environ.get("PORT", default_port))
    uvicorn.run(app, host=host, port=port)

    # 測試用：建立terminal ai chat bot
    # asyncio.run(terminal_chat())

    # 建立語意化的account title code到vector database
    # asyncio.run(establish_vector_data())
