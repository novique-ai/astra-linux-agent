from __future__ import annotations

import asyncio
import json
import os
import struct
from pathlib import Path
from typing import Any

import pytest

from astra_linux_agent.browser.cdp import CDPConnection, assert_loopback_websocket_url
from astra_linux_agent.browser.errors import (
    BrowserNotFoundError,
    CDPError,
    InvalidEndpointError,
    PolicyAuthorizationError,
    ProfileDirectoryError,
)
from astra_linux_agent.browser.launcher import (
    BrowserLauncher,
    create_profile_directory,
    discover_browser,
    reserve_ephemeral_port,
)
from astra_linux_agent.browser.websocket import (
    OP_BINARY,
    OP_CLOSE,
    OP_CONTINUATION,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    decode_frame,
    encode_frame,
    read_frame,
    websocket_accept,
)


@pytest.mark.parametrize("size", [0, 1, 125, 126, 127, 65535, 65536])
def test_frame_length_boundaries_round_trip(size: int) -> None:
    payload = bytes(index % 251 for index in range(size))
    encoded = encode_frame(payload, opcode=OP_TEXT, masking_key=b"mask")
    frame, remainder = decode_frame(encoded)
    assert frame.payload == payload
    assert frame.masked is True
    assert remainder == b""
    if size <= 125:
        assert encoded[1] & 0x7F == size
    elif size <= 65535:
        assert encoded[1] & 0x7F == 126
    else:
        assert encoded[1] & 0x7F == 127


def test_masking_uses_supplied_key() -> None:
    encoded = encode_frame(b"hello", masking_key=b"\x01\x02\x03\x04")
    assert encoded[-5:] == bytes(
        value ^ b"\x01\x02\x03\x04"[index % 4]
        for index, value in enumerate(b"hello")
    )
    frame, _ = decode_frame(encoded)
    assert frame.payload == b"hello"


def test_unmasked_and_fragment_frames_decode() -> None:
    first, trailing = decode_frame(
        encode_frame("hel", opcode=OP_TEXT, fin=False, mask=False)
        + encode_frame(b"lo", opcode=OP_CONTINUATION, mask=False)
    )
    second, trailing = decode_frame(trailing)
    assert (first.fin, first.opcode, first.payload) == (False, OP_TEXT, b"hel")
    assert (second.fin, second.opcode, second.payload) == (True, OP_CONTINUATION, b"lo")
    assert trailing == b""


def test_binary_frame_round_trip() -> None:
    frame, trailing = decode_frame(
        encode_frame(b"\x00\xff\x10", opcode=OP_BINARY, masking_key=b"four")
    )
    assert frame.opcode == OP_BINARY
    assert frame.payload == b"\x00\xff\x10"
    assert trailing == b""


def test_close_frame_carries_status_code() -> None:
    encoded = encode_frame(struct.pack("!H", 1001) + b"away", opcode=OP_CLOSE)
    frame, _ = decode_frame(encoded)
    assert struct.unpack("!H", frame.payload[:2])[0] == 1001
    assert frame.payload[2:] == b"away"


def test_handshake_accept_known_vector() -> None:
    assert websocket_accept("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_ephemeral_port_is_bindable() -> None:
    port = reserve_ephemeral_port()
    assert 0 < port < 65536


def test_loopback_assertion_rejects_non_loopback_without_leaking_url() -> None:
    secret_url = "ws://192.0.2.1:4444/devtools/browser/capability-secret"
    with pytest.raises(InvalidEndpointError) as caught:
        assert_loopback_websocket_url(secret_url)
    assert "capability-secret" not in str(caught.value)
    assert_loopback_websocket_url("ws://127.0.0.1:4444/devtools/browser/token")


def test_profile_directory_refuses_existing_path(tmp_path: Path) -> None:
    existing = tmp_path / "already-there"
    existing.mkdir()
    marker = existing / "keep"
    marker.write_text("safe")
    with pytest.raises(ProfileDirectoryError):
        create_profile_directory(existing)
    assert marker.read_text() == "safe"


def _fake_browser(path: Path) -> Path:
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def test_browser_discovery_order_with_fake_path(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    brave = _fake_browser(bin_dir / "brave")
    _fake_browser(bin_dir / "chromium")
    configured = _fake_browser(bin_dir / "configured-browser")
    explicit = _fake_browser(bin_dir / "explicit-browser")
    env = {"PATH": str(bin_dir), "ASTRA_BROWSER": str(configured)}
    assert discover_browser(explicit, env=env) == explicit
    assert discover_browser(env=env) == configured
    assert discover_browser(env={"PATH": str(bin_dir)}) == brave


def test_browser_not_found_lists_attempts(tmp_path: Path) -> None:
    with pytest.raises(BrowserNotFoundError) as caught:
        discover_browser("missing-explicit", env={"PATH": str(tmp_path)})
    assert caught.value.tried[0] == "missing-explicit"
    assert "brave" in caught.value.tried


def test_security_flags_cannot_be_overridden() -> None:
    with pytest.raises(ValueError, match="security flags"):
        BrowserLauncher(extra_args=["--remote-debugging-address=0.0.0.0"])


@pytest.mark.asyncio
async def test_browser_launch_fails_closed_without_policy(tmp_path: Path) -> None:
    browser = _fake_browser(tmp_path / "browser")
    launcher = BrowserLauncher(browser, env={"PATH": str(tmp_path)})
    with pytest.raises(PolicyAuthorizationError):
        await launcher.launch()


def test_cdp_error_redacts_websocket_capability_url() -> None:
    error = CDPError(-1, "failed at ws://127.0.0.1:123/devtools/browser/secret-token")
    assert "secret-token" not in str(error)
    assert "redacted WebSocket endpoint" in str(error)


async def _websocket_cdp_server(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        request = await reader.readuntil(b"\r\n\r\n")
        headers = {}
        for line in request.decode("ascii").split("\r\n")[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                headers[key.lower()] = value.strip()
        accept = websocket_accept(headers["sec-websocket-key"])
        writer.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
        )
        await writer.drain()
        while True:
            frame = await read_frame(reader)
            if frame.opcode == OP_CLOSE:
                return
            if frame.opcode == OP_PONG:
                continue
            request_value = json.loads(frame.payload)
            writer.write(encode_frame(b"probe", opcode=OP_PING, mask=False))
            await writer.drain()
            pong = await read_frame(reader)
            assert pong.opcode == OP_PONG
            if request_value["method"] == "Fail.method":
                response: dict[str, Any] = {
                    "id": request_value["id"],
                    "error": {"code": -32000, "message": "expected failure"},
                }
            else:
                event = {"method": "Test.event", "params": {"value": 7}}
                writer.write(encode_frame(json.dumps(event), mask=False))
                response = {
                    "id": request_value["id"],
                    "result": {"echo": request_value.get("params", {})},
                }
            payload = json.dumps(response).encode()
            midpoint = len(payload) // 2
            writer.write(
                encode_frame(payload[:midpoint], opcode=OP_TEXT, fin=False, mask=False)
                + encode_frame(payload[midpoint:], opcode=OP_CONTINUATION, mask=False)
            )
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionResetError):
        pass
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.asyncio
async def test_cdp_request_response_and_event_dispatch() -> None:
    server = await asyncio.start_server(_websocket_cdp_server, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    seen: list[int] = []
    connection = await CDPConnection.connect(f"ws://127.0.0.1:{port}/devtools")
    connection.on("Test.event", lambda params: seen.append(params["value"]))
    event_task = asyncio.create_task(
        connection.wait_for("Test.event", lambda params: params["value"] == 7)
    )
    try:
        result = await connection.send("Test.echo", {"hello": "world"})
        assert result == {"echo": {"hello": "world"}}
        assert await event_task == {"value": 7}
        assert seen == [7]
        with pytest.raises(CDPError, match="expected failure") as caught:
            await connection.send("Fail.method")
        assert caught.value.code == -32000
    finally:
        await connection.close()
        server.close()
        await server.wait_closed()


def test_environment_is_not_modified_by_discovery(tmp_path: Path) -> None:
    original = os.environ.get("PATH")
    with pytest.raises(BrowserNotFoundError):
        discover_browser(env={"PATH": str(tmp_path)})
    assert os.environ.get("PATH") == original
