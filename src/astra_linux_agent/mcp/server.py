"""Generic MCP server backed by a :class:`ToolProvider`."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from .content import build_call_result
from .jsonrpc import (
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    AsyncByteWriter,
    AsyncLineReader,
    IncomingRequest,
    JsonRpcConnection,
    JsonRpcError,
)
from .provider import CallContext, ClientInfo, ToolOutput, ToolProvider

LATEST_PROTOCOL_VERSION = "2025-11-25"
KNOWN_PROTOCOL_VERSIONS = frozenset(
    {"2024-11-05", "2025-03-26", "2025-06-18", LATEST_PROTOCOL_VERSION}
)

_LOG = logging.getLogger(__name__)


class McpServer:
    """Small, dependency-free MCP server implementation."""

    def __init__(
        self,
        provider: ToolProvider,
        *,
        name: str,
        version: str,
        instructions: str | None = None,
        include_structured_content: bool = False,
        call_timeout: float = 120.0,
        elicitation_timeout: float = 300.0,
    ) -> None:
        if call_timeout <= 0:
            raise ValueError("call_timeout must be positive")
        if elicitation_timeout <= 0:
            raise ValueError("elicitation_timeout must be positive")
        self.provider = provider
        self.name = name
        self.version = version
        self.instructions = instructions
        self.include_structured_content = include_structured_content
        self.call_timeout = call_timeout
        self.elicitation_timeout = elicitation_timeout
        self.client_info: ClientInfo | None = None
        self.client_capabilities: dict[str, Any] = {}
        self._active_calls: dict[str | int | None, asyncio.Task[Any]] = {}
        self._connection: JsonRpcConnection | None = None

    async def run(self, reader: AsyncLineReader, writer: AsyncByteWriter) -> None:
        """Serve one duplex connection until the reader reaches EOF."""

        connection = JsonRpcConnection(reader, writer)
        self._connection = connection
        try:
            await connection.run(self._handle_request)
        finally:
            self._connection = None
            await self._call_optional_hook("shutdown")

    async def _handle_request(self, request: IncomingRequest) -> Any:
        method = request.method
        if method == "initialize":
            return await self._initialize(request.params)
        if method == "notifications/initialized":
            await self._call_initialized_hook()
            return None
        if method == "notifications/cancelled":
            self._cancel_request(request.params)
            return None
        if method == "ping":
            self._expect_mapping_or_none(request.params)
            return {}
        if method == "tools/list":
            self._expect_mapping_or_none(request.params)
            return self._list_tools()
        if method == "tools/call":
            return await self._call_tool(request)
        raise JsonRpcError(METHOD_NOT_FOUND, "Method not found")

    async def _initialize(self, params: Any) -> dict[str, Any]:
        values = self._expect_mapping(params)
        requested_version = values.get("protocolVersion")
        capabilities = values.get("capabilities")
        raw_client = values.get("clientInfo")
        if not isinstance(requested_version, str):
            raise JsonRpcError(INVALID_PARAMS, "protocolVersion must be a string")
        if not isinstance(capabilities, Mapping):
            raise JsonRpcError(INVALID_PARAMS, "capabilities must be an object")
        if not isinstance(raw_client, Mapping):
            raise JsonRpcError(INVALID_PARAMS, "clientInfo must be an object")
        client_name = raw_client.get("name")
        client_version = raw_client.get("version")
        client_title = raw_client.get("title")
        if not isinstance(client_name, str) or not isinstance(client_version, str):
            raise JsonRpcError(INVALID_PARAMS, "clientInfo name and version must be strings")
        if client_title is not None and not isinstance(client_title, str):
            raise JsonRpcError(INVALID_PARAMS, "clientInfo title must be a string")

        self.client_info = ClientInfo(client_name, client_version, client_title)
        self.client_capabilities = dict(capabilities)
        protocol_version = (
            requested_version
            if requested_version in KNOWN_PROTOCOL_VERSIONS
            else LATEST_PROTOCOL_VERSION
        )
        result: dict[str, Any] = {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.name, "version": self.version},
        }
        if self.instructions is not None:
            result["instructions"] = self.instructions
        return result

    def _list_tools(self) -> dict[str, Any]:
        tools: list[dict[str, Any]] = []
        for spec in self.provider.list_tools():
            item: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": spec.input_schema,
            }
            if spec.annotations is not None:
                item["annotations"] = spec.annotations
            tools.append(item)
        return {"tools": tools}

    async def _call_tool(self, request: IncomingRequest) -> dict[str, Any]:
        params = self._expect_mapping(request.params)
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str):
            raise JsonRpcError(INVALID_PARAMS, "tool name must be a string")
        if not isinstance(arguments, dict):
            raise JsonRpcError(INVALID_PARAMS, "tool arguments must be an object")
        progress_token = self._progress_token(params.get("_meta"))
        context = CallContext(request.request_id, progress_token, self._confirm)
        task = asyncio.current_task()
        if task is not None:
            self._active_calls[request.request_id] = task
        try:
            async with asyncio.timeout(self.call_timeout):
                output = await self.provider.call_tool(name, arguments, context)
        except TimeoutError:
            _LOG.warning("Tool %s timed out after %.3f seconds", name, self.call_timeout)
            output = ToolOutput(text=f"Tool {name!r} timed out.", is_error=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _LOG.exception("Tool %s raised an exception", name)
            output = ToolOutput(text=f"Tool {name!r} failed: {exc}", is_error=True)
        finally:
            if task is not None and self._active_calls.get(request.request_id) is task:
                self._active_calls.pop(request.request_id, None)
        return build_call_result(output, self.include_structured_content)

    async def _confirm(
        self,
        title: str,
        message: str,
        *,
        default: bool = False,
    ) -> bool:
        del default
        if "elicitation" not in self.client_capabilities:
            _LOG.warning("Confirmation denied: MCP client did not advertise elicitation")
            return False
        connection = self._connection
        if connection is None:
            _LOG.warning("Confirmation denied: MCP connection is not available")
            return False
        params = {
            "message": message,
            "requestedSchema": {
                "type": "object",
                "properties": {
                    "confirm": {
                        "type": "boolean",
                        "title": title,
                        "description": message,
                    }
                },
                "required": ["confirm"],
            },
        }
        try:
            response = await connection.request(
                "elicitation/create",
                params,
                timeout=self.elicitation_timeout,
            )
        except (TimeoutError, EOFError, JsonRpcError):
            _LOG.warning("Confirmation denied: elicitation failed", exc_info=True)
            return False
        if not isinstance(response, Mapping) or response.get("action") != "accept":
            return False
        content = response.get("content")
        return isinstance(content, Mapping) and content.get("confirm") is True

    async def _call_initialized_hook(self) -> None:
        if self.client_info is None:
            _LOG.warning("Ignoring initialized notification received before initialize")
            return
        await self._call_optional_hook("on_initialized", self.client_info)

    async def _call_optional_hook(self, name: str, *args: object) -> None:
        hook = getattr(self.provider, name, None)
        if hook is None:
            return
        async_hook = cast(Callable[..., Awaitable[None]], hook)
        try:
            await async_hook(*args)
        except Exception:
            _LOG.exception("Provider %s hook failed", name)

    def _cancel_request(self, params: Any) -> None:
        if not isinstance(params, Mapping):
            return
        request_id = params.get("requestId")
        if request_id is None:
            return
        task = self._active_calls.get(request_id)
        if task is not None:
            task.cancel()

    @staticmethod
    def _expect_mapping(params: Any) -> Mapping[str, Any]:
        if not isinstance(params, Mapping):
            raise JsonRpcError(INVALID_PARAMS, "params must be an object")
        return params

    @staticmethod
    def _expect_mapping_or_none(params: Any) -> Mapping[str, Any]:
        if params is None:
            return {}
        return McpServer._expect_mapping(params)

    @staticmethod
    def _progress_token(meta: Any) -> str | int | None:
        if not isinstance(meta, Mapping):
            return None
        token = meta.get("progressToken")
        if isinstance(token, bool) or not isinstance(token, (str, int)):
            return None
        return token


class _ThreadedStdioReader:
    async def readline(self) -> bytes:
        return await asyncio.to_thread(sys.stdin.buffer.readline)


class _ThreadedStdioWriter:
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._lock = threading.Lock()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)

    async def drain(self) -> None:
        data = bytes(self._buffer)
        self._buffer.clear()
        await asyncio.to_thread(self._write, data)

    def _write(self, data: bytes) -> None:
        with self._lock:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()


async def serve_stdio(provider: ToolProvider, **kwargs: Any) -> None:
    """Serve a provider over process stdin/stdout until EOF."""

    server = McpServer(provider, **kwargs)
    await server.run(_ThreadedStdioReader(), _ThreadedStdioWriter())
