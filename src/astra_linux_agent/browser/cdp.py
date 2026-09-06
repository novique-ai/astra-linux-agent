"""Asynchronous Chrome DevTools Protocol connection and HTTP discovery helpers."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import socket
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any
from urllib.parse import urlsplit

import httpx

from .errors import CDPError, CDPTimeoutError, InvalidEndpointError, WebSocketClosedError
from .websocket import WebSocketClient

JSONDict = dict[str, Any]
EventCallback = Callable[[JSONDict], object | Awaitable[object]]
EventPredicate = Callable[[JSONDict], bool]


def assert_loopback_websocket_url(url: str) -> None:
    """Reject a WebSocket URL unless every resolved address is loopback."""
    parts = urlsplit(url)
    if parts.scheme not in {"ws", "wss"} or not parts.hostname or parts.username:
        raise InvalidEndpointError("invalid CDP WebSocket endpoint")
    try:
        addresses = socket.getaddrinfo(parts.hostname, parts.port, type=socket.SOCK_STREAM)
    except (OSError, ValueError) as exc:
        raise InvalidEndpointError("CDP WebSocket host could not be resolved") from exc
    if not addresses:
        raise InvalidEndpointError("CDP WebSocket host did not resolve")
    try:
        is_loopback = all(ipaddress.ip_address(item[4][0]).is_loopback for item in addresses)
    except ValueError as exc:
        raise InvalidEndpointError("CDP WebSocket host resolved to an invalid address") from exc
    if not is_loopback:
        raise InvalidEndpointError("CDP WebSocket endpoint is not loopback-only")


async def get_json_version(base_url: str, *, timeout: float = 2.0) -> JSONDict:
    """Fetch Chromium's ``/json/version`` discovery document."""
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False) as client:
        response = await client.get("/json/version")
        response.raise_for_status()
        value = response.json()
    if not isinstance(value, dict):
        raise ValueError("browser version response is not an object")
    return value


async def get_json_list(base_url: str, *, timeout: float = 2.0) -> list[JSONDict]:
    """Fetch Chromium's ``/json/list`` target discovery document."""
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False) as client:
        response = await client.get("/json/list")
        response.raise_for_status()
        value = response.json()
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("browser target response is not a list of objects")
    return value


class CDPConnection:
    """Multiplex request/response futures and protocol events over one WebSocket."""

    def __init__(self, websocket: WebSocketClient, *, default_timeout: float = 30.0) -> None:
        if default_timeout <= 0:
            raise ValueError("default_timeout must be positive")
        self._websocket = websocket
        self._default_timeout = default_timeout
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[JSONDict]] = {}
        self._callbacks: dict[str, list[EventCallback]] = defaultdict(list)
        self._waiters: dict[
            str, list[tuple[asyncio.Future[JSONDict], EventPredicate | None]]
        ] = defaultdict(list)
        self._callback_tasks: set[asyncio.Future[object]] = set()
        self._reader_task = asyncio.create_task(self._read_messages(), name="cdp-reader")
        self._closed = False

    @classmethod
    async def connect(
        cls, url: str, *, timeout: float = 10.0, default_timeout: float = 30.0
    ) -> CDPConnection:
        """Validate and connect to a loopback-only browser WebSocket endpoint."""
        assert_loopback_websocket_url(url)
        websocket = await WebSocketClient.connect(url, timeout=timeout)
        return cls(websocket, default_timeout=default_timeout)

    @property
    def closed(self) -> bool:
        return self._closed

    async def send(
        self,
        method: str,
        params: JSONDict | None = None,
        session_id: str | None = None,
        *,
        timeout: float | None = None,
    ) -> JSONDict:
        """Send one method call and await its matching response."""
        if self._closed:
            raise WebSocketClosedError()
        self._next_id += 1
        request_id = self._next_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[JSONDict] = loop.create_future()
        self._pending[request_id] = future
        message: JSONDict = {"id": request_id, "method": method}
        if params:
            message["params"] = params
        if session_id is not None:
            message["sessionId"] = session_id
        deadline = self._default_timeout if timeout is None else timeout
        if deadline <= 0:
            self._pending.pop(request_id, None)
            raise ValueError("timeout must be positive")
        try:
            await self._websocket.send_text(json.dumps(message, separators=(",", ":")))
            async with asyncio.timeout(deadline):
                return await future
        except TimeoutError as exc:
            raise CDPTimeoutError(f"CDP method {method} timed out") from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    def on(self, event: str, callback: EventCallback) -> Callable[[], None]:
        """Subscribe to an event and return an idempotent unsubscribe callback."""
        callbacks = self._callbacks[event]
        callbacks.append(callback)

        def unsubscribe() -> None:
            with suppress(ValueError):
                callbacks.remove(callback)

        return unsubscribe

    async def wait_for(
        self,
        event: str,
        predicate: EventPredicate | None = None,
        timeout: float | None = None,
    ) -> JSONDict:
        """Wait for the next matching event payload."""
        if self._closed:
            raise WebSocketClosedError()
        deadline = self._default_timeout if timeout is None else timeout
        if deadline <= 0:
            raise ValueError("timeout must be positive")
        future: asyncio.Future[JSONDict] = asyncio.get_running_loop().create_future()
        entry = (future, predicate)
        self._waiters[event].append(entry)
        try:
            async with asyncio.timeout(deadline):
                return await future
        except TimeoutError as exc:
            raise CDPTimeoutError(f"CDP event {event} timed out") from exc
        finally:
            with suppress(ValueError):
                self._waiters[event].remove(entry)
            if not future.done():
                future.cancel()

    async def attach_to_target(self, target_id: str) -> str:
        """Attach in flattened mode and return the session id for scoped calls."""
        result = await self.send(
            "Target.attachToTarget", {"targetId": target_id, "flatten": True}
        )
        session_id = result.get("sessionId")
        if not isinstance(session_id, str):
            raise CDPError(-1, "Target.attachToTarget returned no session id")
        return session_id

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._websocket.close()
        if self._reader_task is not asyncio.current_task():
            self._reader_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._reader_task
        for task in self._callback_tasks:
            task.cancel()

    async def __aenter__(self) -> CDPConnection:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def _read_messages(self) -> None:
        failure: BaseException | None = None
        try:
            while True:
                raw = await self._websocket.recv()
                if not isinstance(raw, str):
                    continue
                value = json.loads(raw)
                if not isinstance(value, dict):
                    continue
                await self._route_message(value)
        except asyncio.CancelledError:
            raise
        except (WebSocketClosedError, json.JSONDecodeError, OSError) as exc:
            failure = exc
        finally:
            self._closed = True
            error = failure or WebSocketClosedError()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(error)
            for entries in self._waiters.values():
                for future, _predicate in entries:
                    if not future.done():
                        future.set_exception(error)

    async def _route_message(self, message: JSONDict) -> None:
        response_id = message.get("id")
        if isinstance(response_id, int):
            future = self._pending.get(response_id)
            if future is None or future.done():
                return
            error = message.get("error")
            if isinstance(error, dict):
                future.set_exception(
                    CDPError(int(error.get("code", -1)), str(error.get("message", "unknown")))
                )
                return
            result = message.get("result", {})
            if not isinstance(result, dict):
                future.set_exception(CDPError(-1, "CDP response result is not an object"))
            else:
                future.set_result(result)
            return
        event = message.get("method")
        if not isinstance(event, str):
            return
        params = message.get("params", {})
        if not isinstance(params, dict):
            params = {}
        session_id = message.get("sessionId")
        if isinstance(session_id, str):
            params = {**params, "_sessionId": session_id}
        for future, predicate in list(self._waiters[event]):
            if future.done():
                continue
            try:
                matches = predicate is None or predicate(params)
            except Exception as exc:  # predicates belong to callers
                future.set_exception(exc)
                continue
            if matches:
                future.set_result(params)
        for callback in tuple(self._callbacks[event]):
            try:
                outcome = callback(params)
            except Exception:
                continue
            if inspect.isawaitable(outcome):
                task: asyncio.Future[object] = asyncio.ensure_future(outcome)
                self._callback_tasks.add(task)
                task.add_done_callback(self._callback_tasks.discard)
