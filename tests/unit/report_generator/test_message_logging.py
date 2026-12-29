"""Exercise the ASGI route and real outline graph without external services."""

import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

with patch.dict(os.environ, {
    "CREDIT_CHATBOT_ENABLED": "FALSE", "REPORT_GENERATOR_ENABLED": "TRUE",
    "OPENAI_API_KEY": "test-only", "DATABASE_MODE": "sqlite",
}):
    from app import app
    from src.features.report_generator.api import report_generator as route
    from src.features.report_generator.services import report_thread_service as service
    from src.features.report_generator.services.report_chat import outline
    from src.shared.database.config import DatabaseSettings
    from src.shared.database.d1 import D1Connection
    from src.shared.request_timing import REQUEST_TIMING_HEADER


def chunk(**data):
    return [SimpleNamespace(additional_kwargs={"parsed": data})]


class ProviderFailure(RuntimeError):
    status_code = 429
    code = "insufficient_quota"


class MessageLoggingTests(unittest.TestCase):
    def setUp(self):
        handler = next(r for r in route.report_generator_router.routes
                       if r.endpoint == route.post_report_thread_message)
        auth = handler.dependant.dependencies[0].call
        override = patch.dict(app.app.app.dependency_overrides, {auth: lambda: route.ReportActor("test-user", "member:test-user", "FREE")})
        override.start()
        self.addCleanup(override.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.thread = str(uuid4())
        self.model = MagicMock(model_name="test-model")
        self.model.bind.return_value = self.model
        self.read = MagicMock(return_value={"updatedAt": "previous"})
        self.connection = MagicMock()
        self.connection.settings.mode = "sqlite"
        self.connection.execute.return_value.rowcount = 1
        self.connection.execute.return_value.fetchone.return_value = {"next_order": 0}
        self.transaction = MagicMock()
        self.transaction.return_value.__enter__.return_value = self.connection
        for target, name, replacement in [
            (route, "reserve", MagicMock()),
            (outline, "chat_model", self.model),
            (service, "get_report_thread", self.read),
            (service, "membership_transaction", self.transaction),
        ]:
            mock = patch.object(target, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)

    def post(self, *, timing_id=None):
        out, err = StringIO(), StringIO()
        headers = {"Origin": "http://localhost:3000", "Authorization": "Bearer private-token"}
        if timing_id:
            headers[REQUEST_TIMING_HEADER] = timing_id
        with redirect_stdout(out), redirect_stderr(err):
            response = self.client.post(
                f"/api/report-generator/threads/{self.thread}/messages",
                headers=headers, json={"content": "private-document"},
            )
        self.logs = [json.loads(line) for line in out.getvalue().splitlines()]
        for value in ("private-document", "private-token", "private-answer", "sk-test-secret"):
            self.assertNotIn(value, out.getvalue() + err.getvalue())
        request_id = response.headers[REQUEST_TIMING_HEADER]
        self.assertEqual(timing_id or str(UUID(request_id)), request_id)
        self.assertIn(REQUEST_TIMING_HEADER, response.headers["access-control-expose-headers"])
        self.assertEqual({row["request_id"] for row in self.logs}, {request_id})
        self.assertEqual({row["thread_id"] for row in self.logs}, {self.thread})
        self.assertEqual(self.events("fastapi_request")[0]["status"], response.status_code)
        return response

    def events(self, event):
        return [row for row in self.logs if row["event"] == event]

    def test_nested_draft_failure_keeps_stage_and_redacts_provider_error(self):
        self.model.stream.side_effect = [
            chunk(intent="revise_report", documentTypeId="D01", sourceMode="user_data"),
            chunk(ready=True, reason="ok"), chunk(route="specified", reason="ok"),
            chunk(sections=[{"heading": "section", "focusHint": "focus"}]),
            ProviderFailure("sk-test-secret"), ProviderFailure("private-document"),
        ]
        response = self.post(timing_id=str(uuid4()))
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["message"], "報告大綱整理失敗，請重試")
        self.assertNotIn("private", response.text)
        first, last = self.events("report_llm.error")
        self.assertTrue(first["will_retry"])
        self.assertFalse(last["will_retry"])
        failure, = self.events("report_thread_message_failed")
        self.assertEqual(failure["stage"], "draft_unified_outline")
        self.assertEqual(failure["operation"], "general_document.draft_unified_outline")
        self.assertEqual(failure["attempt"], 2)
        self.assertEqual(failure["error_type"], "ProviderFailure")
        self.assertEqual(failure["upstream_status"], 429)
        self.assertEqual(failure["error_code"], "insufficient_quota")
        self.assertEqual(failure["model"], "test-model")
        self.assertTrue(any("llm.py:" in frame for frame in failure["stack_trace"]))
        self.transaction.assert_not_called()

    def test_retry_recovers_and_persists(self):
        self.model.stream.side_effect = [
            RuntimeError("private-token"), chunk(intent="ask_question"),
            chunk(listSamples=False, answer="private-answer"),
        ]
        self.assertEqual(self.post().status_code, 200)
        self.assertFalse(self.events("report_thread_message_failed"))
        self.assertEqual(self.events("report_llm.success")[0]["attempt"], 2)
        self.assertTrue(self.events("report_llm.error")[0]["will_retry"])
        stages = {row["stage"] for row in self.events("fastapi_stage") if row["completed"]}
        self.assertTrue({"load_thread", "classify_question", "save_thread", "reload_thread"} <= stages)
        self.transaction.assert_called_once()

    def test_d1_read_error_without_llm(self):
        url = "http://d1.invalid/query"
        connection = D1Connection(DatabaseSettings(mode="d1", d1_url=url))
        self.read.side_effect = lambda *args: connection.execute("SELECT ?", ["private-document"])
        error = HTTPError(url, 502, "private-token", {}, BytesIO(b'{"code":"query_failed"}'))
        with patch("src.shared.database.d1.urlopen", side_effect=error) as send:
            self.assertEqual(self.post().status_code, 502)
        call, = self.events("d1_container_request")
        self.assertEqual(call["stage"], "load_thread")
        self.assertFalse(call["completed"])
        headers = {key.lower(): value for key, value in send.call_args.args[0].header_items()}
        self.assertEqual(call["d1_call_id"], headers["x-d1-call-id"])
        self.assertEqual(call["request_id"], headers["x-request-timing-id"])
        failure, = self.events("report_thread_message_failed")
        self.assertEqual(failure["stage"], "load_thread")
        self.assertEqual(failure["error_message"], "D1 query failed (HTTP 502).")
        self.model.stream.assert_not_called()

    def test_commit_and_reload_errors_are_distinguishable(self):
        for stage in ("save_thread", "reload_thread"):
            with self.subTest(stage=stage):
                self.model.stream.side_effect = [chunk(intent="ask_question"), chunk(listSamples=False, answer="ok")]
                error = RuntimeError("private-document")
                self.transaction.return_value.__exit__.side_effect = error if stage == "save_thread" else None
                self.read.side_effect = [{"updatedAt": "previous"}, error]
                self.assertEqual(self.post().status_code, 502)
                failure, = self.events("report_thread_message_failed")
                self.assertEqual(failure["stage"], stage)
                self.assertEqual(failure["level"], "ERROR")

    def test_expected_errors_keep_existing_status(self):
        for error, status in [(PermissionError(), 404), (service.ReportThreadConflict(), 409), (ValueError(), 422)]:
            with self.subTest(status=status):
                self.read.side_effect = error
                self.assertEqual(self.post().status_code, status)
                self.assertFalse(self.events("report_thread_message_failed"))
