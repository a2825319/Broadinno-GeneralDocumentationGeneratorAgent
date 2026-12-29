"""Correlate FastAPI and D1 timings with the request logged by Cloudflare."""

import json
import os
import re
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


REQUEST_TIMING_HEADER = "X-Request-Timing-ID"
request_timing_id: ContextVar[str | None] = ContextVar("request_timing_id", default=None)
request_timing_stage: ContextVar[str | None] = ContextVar("request_timing_stage", default=None)
request_thread_id: ContextVar[str | None] = ContextVar("request_thread_id", default=None)


def elapsed_ms(started_at: float) -> float:
    return round((perf_counter() - started_at) * 1000, 3)


def log_request_timing(event: str, **fields: object) -> None:
    thread_id = request_thread_id.get()
    payload = {
        "event": event,
        "request_id": request_timing_id.get(),
        "level": "INFO",
        "stage": request_timing_stage.get(),
        **({"thread_id": thread_id} if thread_id else {}),
        **fields,
    }
    with suppress(OSError, ValueError, TypeError):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def error_fields(error: Exception, *, stack: bool = False) -> dict[str, object]:
    """Only emit known diagnostics. SDK errors may embed prompts, credentials or SQL."""
    fields: dict[str, object] = {"error_type": type(error).__name__}
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        fields["upstream_status"] = status
    code = getattr(error, "code", None)
    if isinstance(code, str) and code in {
        "invalid_api_key", "model_not_found", "unsupported_parameter", "unsupported_value",
        "invalid_request_error", "insufficient_quota", "rate_limit_exceeded",
        "context_length_exceeded", "invalid_json_schema", "server_error",
    }:
        fields["error_code"] = code
    message = error.args[0] if error.args and isinstance(error.args[0], str) else ""
    if message in {
        "LLM 串流結束，但未回傳原始訊息", "報告大綱流程未產生回應",
        "Could not reach the D1 Worker handler.", "D1 reads must precede the writes in a transaction.",
        "D1 rejected a constraint violation.", "D1 write results are available after the batch commits.",
    } or re.fullmatch(r"D1 query failed \(HTTP \d{3}\)\.", message):
        fields["error_message"] = message
    else:
        summaries = {
            "APITimeoutError": "Upstream request timed out",
            "APIConnectionError": "Unable to connect to upstream service",
            "AuthenticationError": "Upstream authentication failed",
            "RateLimitError": "Upstream rate or quota limit exceeded",
            "ValidationError": "Structured data validation failed",
            "JSONDecodeError": "Invalid JSON",
            "FileNotFoundError": "Required file not found",
            "KeyError": "Missing mapping key",
            "IndexError": "Sequence index out of range",
        }
        fields["error_message"] = fields.get("error_code") or summaries.get(
            type(error).__name__, "Exception details redacted"
        )
    if stack:
        # Keep locations only. Python's formatted traceback also includes exception
        # text, source lines and potentially sensitive LangGraph exception notes.
        fields["stack_trace"] = [
            f"{os.path.basename(frame.f_code.co_filename)}:{line}:{frame.f_code.co_name}"
            for frame, line in traceback.walk_tb(error.__traceback__)
        ]
        if error.__cause__ is not None:
            fields["cause_type"] = type(error.__cause__).__name__
    return fields


@contextmanager
def measure_request_stage(stage: str) -> Iterator[None]:
    if request_timing_id.get() is None:
        yield
        return

    token = request_timing_stage.set(stage)
    started_at = perf_counter()
    completed = False
    try:
        yield
        completed = True
    except Exception as error:
        # The innermost node may run in a LangGraph worker context. Preserve
        # its name as the exception unwinds, without replacing the exception.
        vars(error).setdefault("_request_stage", stage)
        raise
    finally:
        try:
            log_request_timing("fastapi_stage", duration_ms=elapsed_ms(started_at), completed=completed)
        finally:
            request_timing_stage.reset(token)


class RequestTimingMiddleware:
    def __init__(self, app: ASGIApp, *, thread_path: re.Pattern[str] | None = None):
        self.app = app
        self.thread_path = thread_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = Headers(scope=scope).get(REQUEST_TIMING_HEADER)
        thread = None
        if self.thread_path and scope["method"] == "POST":
            thread = self.thread_path.fullmatch(scope["path"])
        if thread and (not request_id or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", request_id)):
            request_id = str(uuid4())
        if not request_id:
            await self.app(scope, receive, send)
            return

        token = request_timing_id.set(request_id)
        thread_token = request_thread_id.set(thread["thread_id"] if thread else None)
        started_at = perf_counter()
        status = None

        def log_response_start() -> None:
            log_request_timing(
                "fastapi_request",
                method=scope["method"],
                path=getattr(scope.get("route"), "path", None),
                status=status,
                duration_ms=elapsed_ms(started_at),
                container_location=os.getenv("CLOUDFLARE_LOCATION"),
                container_region=os.getenv("CLOUDFLARE_REGION"),
            )

        async def send_with_timing(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                if thread:
                    MutableHeaders(scope=message)[REQUEST_TIMING_HEADER] = request_id
                log_response_start()
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            try:
                if status is None:
                    log_response_start()
            finally:
                request_thread_id.reset(thread_token)
                request_timing_id.reset(token)
