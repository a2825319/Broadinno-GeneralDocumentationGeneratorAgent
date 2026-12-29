"""Execute SQLite statements against D1 through the container's internal Worker."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from time import perf_counter
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from src.shared.database.config import DatabaseSettings
from src.shared.database.connection import DatabaseIntegrityError, DatabaseRow, DatabaseWriteConflict
from src.shared.request_timing import REQUEST_TIMING_HEADER, elapsed_ms, log_request_timing, request_timing_id


class D1Result:
    def __init__(self, result: dict[str, Any] | None = None):
        self._ready = False
        if result is not None:
            self.load(result)

    def load(self, result: dict[str, Any]) -> None:
        self._rows = deque(DatabaseRow(row.keys(), row.values()) for row in result["results"])
        self._rowcount = result["meta"]["changes"]
        self._ready = True

    def _ensure_ready(self) -> None:
        if not self._ready:
            raise RuntimeError("D1 write results are available after the batch commits.")

    @property
    def rowcount(self) -> int:
        self._ensure_ready()
        return self._rowcount

    def fetchone(self) -> DatabaseRow | None:
        self._ensure_ready()
        return self._rows.popleft() if self._rows else None

    def fetchall(self) -> list[DatabaseRow]:
        return list(self)

    def __iter__(self):
        self._ensure_ready()
        while self._rows:
            yield self._rows.popleft()


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class D1Connection:
    """Buffer writes and commit them together using the D1 batch API."""

    dialect_name = "sqlite"

    def __init__(self, settings: DatabaseSettings):
        self.settings = settings
        self._writes: list[tuple[str, Sequence[Any], D1Result]] = []
        self._track_revision = False
        self._revision: int | None = None

    def _batch(self, statements: list[tuple[str, Sequence[Any]]]) -> list[dict[str, Any]]:
        payload = [{"sql": sql, "params": params} for sql, params in statements]
        headers = {"Content-Type": "application/json"}
        timing_id = request_timing_id.get()
        call_id = None
        if timing_id:
            call_id = uuid4().hex
            headers[REQUEST_TIMING_HEADER] = timing_id
            headers["X-D1-Call-ID"] = call_id
        request = Request(
            self.settings.d1_url,
            data=json.dumps({"statements": payload}).encode(),
            headers=headers,
        )
        started_at = perf_counter()
        status = None
        completed = False
        try:
            with urlopen(request, timeout=35) as response:
                status = response.status
                results = json.load(response)["results"]
            completed = True
        except HTTPError as error:
            status = error.code
            with error:
                try:
                    code = json.load(error).get("code")
                except ValueError:
                    code = None
            if code == "write_conflict":
                raise DatabaseWriteConflict("Concurrent D1 write. Retry the operation.") from error
            if code == "integrity_error":
                raise DatabaseIntegrityError("D1 rejected a constraint violation.") from error
            raise RuntimeError(f"D1 query failed (HTTP {error.code}).") from error
        except URLError as error:
            raise RuntimeError("Could not reach the D1 Worker handler.") from error
        finally:
            if call_id:
                log_request_timing(
                    "d1_container_request",
                    d1_call_id=call_id,
                    statement_count=len(statements),
                    status=status,
                    duration_ms=elapsed_ms(started_at),
                    completed=completed,
                )
        return results

    def begin_write_transaction(self) -> None:
        self._track_revision = True

    def execute(self, query: str, params: Sequence[Any] | None = None) -> D1Result:
        if not isinstance(query, str):
            raise TypeError("D1 requires a parameterized SQL string.")
        parameters = list(params or ())
        if not re.match(r"\s*(SELECT|WITH)\b", query, re.IGNORECASE):
            result = D1Result()
            self._writes.append((query, parameters, result))
            return result
        if self._writes:
            raise RuntimeError("D1 reads must precede the writes in a transaction.")
        if self._track_revision and self._revision is None:
            revision, result = self._batch([
                ("SELECT version FROM app_write_revision WHERE id = 1", ()),
                (query, parameters),
            ])
            self._revision = revision["results"][0]["version"]
            return D1Result(result)
        return D1Result(self._batch([(query, parameters)])[0])

    def executemany(self, query: str, params_seq: Iterable[Sequence[Any]]) -> None:
        for params in params_seq:
            self.execute(query, params)

    def table_info(self, table_name: str) -> list[DatabaseRow]:
        sql = f"PRAGMA table_info({_identifier(table_name)})"
        return D1Result(self._batch([(sql, ())])[0]).fetchall()

    def insert(self, table_name: str, payload: Mapping[str, Any]) -> D1Result:
        return self._insert(table_name, payload)

    def insert_do_nothing(self, table_name: str, payload: Mapping[str, Any]) -> D1Result:
        return self._insert(table_name, payload, " ON CONFLICT DO NOTHING")

    def upsert(
        self,
        table_name: str,
        payload: Mapping[str, Any],
        *,
        conflict_columns: Sequence[str],
        update_columns: Sequence[str] | None = None,
    ) -> D1Result:
        conflict = ", ".join(_identifier(name) for name in conflict_columns)
        updates = update_columns or [name for name in payload if name not in conflict_columns]
        assignments = ", ".join(f"{_identifier(name)} = excluded.{_identifier(name)}" for name in updates)
        return self._insert(table_name, payload, f" ON CONFLICT ({conflict}) DO UPDATE SET {assignments}")

    def _insert(self, table_name: str, payload: Mapping[str, Any], on_conflict: str = "") -> D1Result:
        columns = ", ".join(_identifier(name) for name in payload)
        placeholders = ", ".join("?" for _ in payload)
        return self.execute(
            f"INSERT INTO {_identifier(table_name)} ({columns}) VALUES ({placeholders}){on_conflict}",
            list(payload.values()),
        )

    def commit(self) -> None:
        if not self._writes:
            return
        if self._revision is None:
            advance = ("UPDATE app_write_revision SET version = version + 1 WHERE id = 1", ())
        else:
            # A failed CHECK aborts the entire D1 batch if a concurrent writer
            # committed after the reads in this transaction.
            advance = (
                "UPDATE app_write_revision "
                "SET version = CASE WHEN version = ? THEN version + 1 ELSE -1 END WHERE id = 1",
                (self._revision,),
            )
        results = self._batch([advance, *((sql, params) for sql, params, _ in self._writes)])
        for (_, _, pending), result in zip(self._writes, results[1:], strict=True):
            pending.load(result)
        self.rollback()

    def rollback(self) -> None:
        self._writes.clear()
        self._revision = None

    def close(self) -> None:
        self.rollback()

    def __enter__(self) -> D1Connection:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        try:
            if exc_type is None:
                self.commit()
        finally:
            self.close()
