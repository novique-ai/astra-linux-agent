"""Concurrent JSON-RPC 2.0 transport over newline-delimited JSON."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, TypeAlias

JsonValue: TypeAlias = Any
RequestId: TypeAlias = str | int | None

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_LOG = logging.getLogger(__name__)
_MISSING = object()


class AsyncLineReader(Protocol):
    """Minimum reader interface required by the transport."""

    async def readline(self) -> bytes: ...


class AsyncByteWriter(Protocol):
    """Minimum writer interface required by the transport."""

    def write(self, data: bytes) -> object: ...

    async def drain(self) -> None: ...


@dataclass(slots=True, frozen=True)
class IncomingRequest:
    """Validated inbound JSON-RPC request or notification."""

    method: str
    params: JsonValue
    request_id: RequestId
    is_notification: bool


class JsonRpcError(Exception):
    """A JSON-RPC error that may safely be returned to the peer."""

    def __init__(self, code: int, message: str, data: JsonValue = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class JsonRpcRemoteError(JsonRpcError):
    """An error response received for an outgoing request."""


RequestHandler: TypeAlias = Callable[[IncomingRequest], Awaitable[JsonValue]]


class JsonRpcConnection:
    """Bidirectional JSON-RPC connection over one-JSON-value-per-line streams."""

    def __init__(self, reader: AsyncLineReader, writer: AsyncByteWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self._next_request_id = 1
        self._pending: dict[RequestId, asyncio.Future[JsonValue]] = {}
        self._incoming_tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    async def run(self, handler: RequestHandler) -> None:
        """Read and dispatch messages until EOF, then cancel active work."""

        try:
            while line := await self._reader.readline():
                try:
                    payload = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    await self._send(self._error_response(None, PARSE_ERROR, "Parse error"))
                    continue
                self._dispatch_payload(payload, handler)
        finally:
            self._closed = True
            for task in self._incoming_tasks:
                task.cancel()
            if self._incoming_tasks:
                await asyncio.gather(*self._incoming_tasks, return_exceptions=True)
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(EOFError("JSON-RPC connection closed"))
            self._pending.clear()

    async def request(
        self,
        method: str,
        params: JsonValue,
        *,
        timeout: float | None = None,
    ) -> JsonValue:
        """Send a request to the peer and await its correlated response."""

        if self._closed:
            raise EOFError("JSON-RPC connection closed")
        request_id = self._next_request_id
        self._next_request_id += 1
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            async with asyncio.timeout(timeout):
                return await future
        finally:
            self._pending.pop(request_id, None)

    def _dispatch_payload(self, payload: JsonValue, handler: RequestHandler) -> None:
        if isinstance(payload, list):
            if not payload:
                response = self._error_response(None, INVALID_REQUEST, "Invalid Request")
                self._start_task(self._send(response))
                return
            for item in payload:
                if self._is_response(item):
                    self._resolve_response(item)
            requests = [item for item in payload if not self._is_response(item)]
            if requests:
                self._start_task(self._process_batch(requests, handler))
            return
        if self._is_response(payload):
            self._resolve_response(payload)
            return
        self._start_task(self._process_one(payload, handler, send=True))

    def _start_task(self, awaitable: Coroutine[Any, Any, None]) -> None:
        task: asyncio.Task[None] = asyncio.create_task(awaitable)
        self._incoming_tasks.add(task)
        task.add_done_callback(self._incoming_tasks.discard)

    async def _process_batch(self, items: list[JsonValue], handler: RequestHandler) -> None:
        responses = await asyncio.gather(
            *(self._response_for(item, handler) for item in items),
            return_exceptions=False,
        )
        present = [response for response in responses if response is not None]
        if present:
            await self._send(present)

    async def _process_one(
        self,
        payload: JsonValue,
        handler: RequestHandler,
        *,
        send: bool,
    ) -> None:
        response = await self._response_for(payload, handler)
        if send and response is not None:
            await self._send(response)

    async def _response_for(
        self,
        payload: JsonValue,
        handler: RequestHandler,
    ) -> dict[str, JsonValue] | None:
        parsed = self._parse_request(payload)
        if isinstance(parsed, dict):
            return parsed
        try:
            result = await handler(parsed)
        except asyncio.CancelledError:
            raise
        except JsonRpcError as exc:
            if parsed.is_notification:
                return None
            return self._error_response(parsed.request_id, exc.code, exc.message, exc.data)
        except Exception:
            _LOG.exception("Unhandled JSON-RPC method error: %s", parsed.method)
            if parsed.is_notification:
                return None
            return self._error_response(parsed.request_id, INTERNAL_ERROR, "Internal error")
        if parsed.is_notification:
            return None
        return {"jsonrpc": "2.0", "id": parsed.request_id, "result": result}

    @staticmethod
    def _parse_request(payload: JsonValue) -> IncomingRequest | dict[str, JsonValue]:
        if not isinstance(payload, Mapping) or payload.get("jsonrpc") != "2.0":
            return JsonRpcConnection._error_response(None, INVALID_REQUEST, "Invalid Request")
        method = payload.get("method")
        if not isinstance(method, str):
            request_id = JsonRpcConnection._valid_id(payload.get("id"))
            return JsonRpcConnection._error_response(request_id, INVALID_REQUEST, "Invalid Request")
        raw_id = payload.get("id", _MISSING)
        if raw_id is not _MISSING and not JsonRpcConnection._is_valid_id(raw_id):
            return JsonRpcConnection._error_response(None, INVALID_REQUEST, "Invalid Request")
        return IncomingRequest(
            method=method,
            params=payload.get("params"),
            request_id=None if raw_id is _MISSING else raw_id,
            is_notification=raw_id is _MISSING,
        )

    @staticmethod
    def _is_response(payload: JsonValue) -> bool:
        return (
            isinstance(payload, Mapping)
            and "method" not in payload
            and "id" in payload
            and ("result" in payload or "error" in payload)
        )

    def _resolve_response(self, payload: Mapping[str, JsonValue]) -> None:
        if payload.get("jsonrpc") != "2.0":
            return
        request_id = payload.get("id")
        if not self._is_valid_id(request_id):
            return
        future = self._pending.get(request_id)
        if future is None or future.done():
            _LOG.debug("Ignoring response for unknown request id %r", request_id)
            return
        error = payload.get("error", _MISSING)
        if error is not _MISSING:
            if isinstance(error, Mapping):
                code = error.get("code", INTERNAL_ERROR)
                message = error.get("message", "Remote error")
                data = error.get("data")
                future.set_exception(
                    JsonRpcRemoteError(
                        code if isinstance(code, int) else INTERNAL_ERROR,
                        message if isinstance(message, str) else "Remote error",
                        data,
                    )
                )
            else:
                future.set_exception(JsonRpcRemoteError(INTERNAL_ERROR, "Remote error"))
            return
        future.set_result(payload.get("result"))

    async def _send(self, payload: JsonValue) -> None:
        encoded = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        async with self._write_lock:
            self._writer.write(encoded)
            await self._writer.drain()

    @staticmethod
    def _error_response(
        request_id: RequestId,
        code: int,
        message: str,
        data: JsonValue = None,
    ) -> dict[str, JsonValue]:
        error: dict[str, JsonValue] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": request_id, "error": error}

    @staticmethod
    def _is_valid_id(value: JsonValue) -> bool:
        return (
            value is None
            or isinstance(value, str)
            or (isinstance(value, int) and not isinstance(value, bool))
        )

    @staticmethod
    def _valid_id(value: JsonValue) -> RequestId:
        return value if JsonRpcConnection._is_valid_id(value) else None
