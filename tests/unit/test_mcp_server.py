from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from typing import Any

import pytest

from astra_linux_agent.mcp import (
    CallContext,
    ClientInfo,
    ImageAttachment,
    McpServer,
    ToolOutput,
    ToolSpec,
)


class MemoryReader:
    def __init__(self) -> None:
        self._lines: asyncio.Queue[bytes] = asyncio.Queue()

    async def readline(self) -> bytes:
        return await self._lines.get()

    def send(self, message: Any) -> None:
        self.send_raw(json.dumps(message).encode("utf-8"))

    def send_raw(self, line: bytes) -> None:
        self._lines.put_nowait(line + b"\n")

    def eof(self) -> None:
        self._lines.put_nowait(b"")


class MemoryWriter:
    def __init__(self) -> None:
        self.raw = bytearray()
        self._messages: asyncio.Queue[bytes] = asyncio.Queue()
        self._pending = bytearray()

    def write(self, data: bytes) -> None:
        self.raw.extend(data)
        self._pending.extend(data)

    async def drain(self) -> None:
        while b"\n" in self._pending:
            line, _, remainder = self._pending.partition(b"\n")
            self._pending = bytearray(remainder)
            self._messages.put_nowait(bytes(line))

    async def receive(self) -> dict[str, Any] | list[Any]:
        line = await asyncio.wait_for(self._messages.get(), timeout=1.0)
        decoded = json.loads(line)
        assert isinstance(decoded, (dict, list))
        return decoded

    def decoded_lines(self) -> list[Any]:
        lines = bytes(self.raw).splitlines()
        return [json.loads(line) for line in lines]


class Provider:
    def __init__(self) -> None:
        self.initialized_with: ClientInfo | None = None
        self.shutdown_called = False
        self.cancelled = asyncio.Event()

    def list_tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                "demo",
                "A demonstration tool",
                {"type": "object", "properties": {}},
                {"readOnlyHint": True, "destructiveHint": False},
            )
        ]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        ctx: CallContext,
    ) -> ToolOutput:
        if name == "raise":
            raise RuntimeError("provider exploded")
        if name == "wait":
            await asyncio.Event().wait()
        if name == "cancel":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        if name == "confirm":
            answer = await ctx.confirm("Allow action?", "This action needs approval")
            return ToolOutput(text=str(answer).lower())
        if name == "image":
            return ToolOutput(
                text="screenshot",
                images=[ImageAttachment(b"\x89PNG\r\n\x1a\ncontent", "image/png", "desktop")],
            )
        return ToolOutput(text=str(arguments.get("text", "ok")), structured={"answer": 42})

    async def on_initialized(self, client: ClientInfo) -> None:
        self.initialized_with = client

    async def shutdown(self) -> None:
        self.shutdown_called = True


class Harness:
    def __init__(self, provider: Provider, **server_kwargs: Any) -> None:
        self.reader = MemoryReader()
        self.writer = MemoryWriter()
        self.server = McpServer(provider, name="test-server", version="1.2.3", **server_kwargs)
        self.task = asyncio.create_task(self.server.run(self.reader, self.writer))

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        request_id: str | int = 1,
    ) -> dict[str, Any]:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.reader.send(message)
        response = await self.writer.receive()
        assert isinstance(response, dict)
        return response

    async def initialize(
        self,
        protocol_version: str = "2025-06-18",
        capabilities: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.request(
            "initialize",
            {
                "protocolVersion": protocol_version,
                "capabilities": dict(capabilities or {}),
                "clientInfo": {"name": "test-client", "version": "9.0", "title": "Tests"},
            },
        )

    async def close(self) -> None:
        self.reader.eof()
        await asyncio.wait_for(self.task, timeout=1.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "negotiated"),
    [
        ("2024-11-05", "2024-11-05"),
        ("2025-03-26", "2025-03-26"),
        ("2025-06-18", "2025-06-18"),
        ("2025-11-25", "2025-11-25"),
        ("2099-01-01", "2025-11-25"),
    ],
)
async def test_initialize_negotiates_protocol(requested: str, negotiated: str) -> None:
    provider = Provider()
    harness = Harness(provider, instructions="Use carefully")
    response = await harness.initialize(requested)
    assert response["result"] == {
        "protocolVersion": negotiated,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "test-server", "version": "1.2.3"},
        "instructions": "Use carefully",
    }
    harness.reader.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    await asyncio.sleep(0)
    await harness.close()
    assert provider.initialized_with == ClientInfo("test-client", "9.0", "Tests")
    assert provider.shutdown_called


@pytest.mark.asyncio
async def test_tools_list_shape() -> None:
    harness = Harness(Provider())
    response = await harness.request("tools/list", {})
    assert response["result"] == {
        "tools": [
            {
                "name": "demo",
                "description": "A demonstration tool",
                "inputSchema": {"type": "object", "properties": {}},
                "annotations": {"readOnlyHint": True, "destructiveHint": False},
            }
        ]
    }
    await harness.close()


@pytest.mark.asyncio
async def test_tools_call_text_and_structured_default() -> None:
    harness = Harness(Provider())
    response = await harness.request(
        "tools/call", {"name": "demo", "arguments": {"text": "hello"}}, request_id=8
    )
    assert response["id"] == 8
    assert response["result"] == {"content": [{"type": "text", "text": "hello"}]}
    await harness.close()


@pytest.mark.asyncio
async def test_tools_call_includes_structured_when_enabled() -> None:
    harness = Harness(Provider(), include_structured_content=True)
    response = await harness.request("tools/call", {"name": "demo", "arguments": {}})
    assert response["result"]["structuredContent"] == {"answer": 42}
    assert response["result"]["content"] == [{"type": "text", "text": "ok"}]
    await harness.close()


@pytest.mark.asyncio
async def test_tools_call_image_round_trip() -> None:
    harness = Harness(Provider())
    response = await harness.request("tools/call", {"name": "image", "arguments": {}})
    text, image = response["result"]["content"]
    assert text == {"type": "text", "text": "screenshot"}
    assert image["type"] == "image"
    assert image["mimeType"] == "image/png"
    assert base64.b64decode(image["data"]) == b"\x89PNG\r\n\x1a\ncontent"
    await harness.close()


@pytest.mark.asyncio
async def test_tool_exception_becomes_error_result() -> None:
    harness = Harness(Provider())
    response = await harness.request("tools/call", {"name": "raise", "arguments": {}})
    assert response["result"]["isError"] is True
    assert "provider exploded" in response["result"]["content"][0]["text"]
    assert "error" not in response
    await harness.close()


@pytest.mark.asyncio
async def test_tool_timeout_becomes_error_result() -> None:
    harness = Harness(Provider(), call_timeout=0.01)
    response = await harness.request("tools/call", {"name": "wait", "arguments": {}})
    assert response["result"]["isError"] is True
    assert "timed out" in response["result"]["content"][0]["text"]
    await harness.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "confirmed"), [("accept", "true"), ("decline", "false")])
async def test_elicitation_round_trip(action: str, confirmed: str) -> None:
    harness = Harness(Provider())
    await harness.initialize(capabilities={"elicitation": {}})
    harness.reader.send(
        {
            "jsonrpc": "2.0",
            "id": 22,
            "method": "tools/call",
            "params": {"name": "confirm", "arguments": {}},
        }
    )
    elicitation = await harness.writer.receive()
    assert isinstance(elicitation, dict)
    assert elicitation["method"] == "elicitation/create"
    assert elicitation["params"]["requestedSchema"]["properties"]["confirm"] == {
        "type": "boolean",
        "title": "Allow action?",
        "description": "This action needs approval",
    }
    harness.reader.send(
        {
            "jsonrpc": "2.0",
            "id": elicitation["id"],
            "result": {"action": action, "content": {"confirm": True}},
        }
    )
    response = await harness.writer.receive()
    assert isinstance(response, dict)
    assert response["id"] == 22
    assert response["result"]["content"][0]["text"] == confirmed
    await harness.close()


@pytest.mark.asyncio
async def test_elicitation_fails_closed_without_capability() -> None:
    harness = Harness(Provider())
    await harness.initialize()
    response = await harness.request(
        "tools/call", {"name": "confirm", "arguments": {}}, request_id=23
    )
    assert response["result"]["content"] == [{"type": "text", "text": "false"}]
    await harness.close()


@pytest.mark.asyncio
async def test_parse_error_and_unknown_method() -> None:
    harness = Harness(Provider())
    harness.reader.send_raw(b"{not-json")
    parse_response = await harness.writer.receive()
    assert isinstance(parse_response, dict)
    assert parse_response["error"]["code"] == -32700
    response = await harness.request("does/not/exist", {}, request_id="unknown")
    assert response["id"] == "unknown"
    assert response["error"]["code"] == -32601
    await harness.close()


@pytest.mark.asyncio
async def test_notifications_produce_no_output_and_all_output_is_jsonl() -> None:
    provider = Provider()
    harness = Harness(provider)
    await harness.initialize()
    harness.reader.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    await asyncio.sleep(0)
    await harness.close()
    assert provider.initialized_with is not None
    assert harness.writer.raw.endswith(b"\n")
    decoded = harness.writer.decoded_lines()
    assert len(decoded) == 1
    assert all(isinstance(message, (dict, list)) for message in decoded)


@pytest.mark.asyncio
async def test_cancel_notification_cancels_in_flight_tool() -> None:
    provider = Provider()
    harness = Harness(provider)
    harness.reader.send(
        {
            "jsonrpc": "2.0",
            "id": 77,
            "method": "tools/call",
            "params": {"name": "cancel", "arguments": {}},
        }
    )
    await asyncio.sleep(0)
    harness.reader.send(
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": 77},
        }
    )
    await asyncio.wait_for(provider.cancelled.wait(), timeout=1.0)
    await harness.close()
    assert harness.writer.raw == b""
