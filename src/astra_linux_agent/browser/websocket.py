"""Small RFC 6455 client used by the Chrome DevTools Protocol transport."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import ssl
import struct
from dataclasses import dataclass
from urllib.parse import urlsplit

from .errors import WebSocketClosedError, WebSocketError, WebSocketHandshakeError

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA
_VALID_OPCODES = {OP_CONTINUATION, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG}


@dataclass(frozen=True, slots=True)
class Frame:
    """A decoded WebSocket frame."""

    fin: bool
    opcode: int
    payload: bytes
    masked: bool = False


def websocket_accept(key: str) -> str:
    """Compute the server accept value for an opening-handshake key."""
    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    digest = hashlib.sha1((key + magic).encode("ascii"), usedforsecurity=False).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_frame(
    payload: bytes | str,
    *,
    opcode: int = OP_TEXT,
    fin: bool = True,
    mask: bool = True,
    masking_key: bytes | None = None,
) -> bytes:
    """Encode one RFC 6455 frame; clients should leave ``mask`` enabled."""
    if opcode not in _VALID_OPCODES:
        raise ValueError("invalid WebSocket opcode")
    data = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    if opcode >= OP_CLOSE and (not fin or len(data) > 125):
        raise ValueError("control frames must be final and no larger than 125 bytes")
    first = (0x80 if fin else 0) | opcode
    mask_bit = 0x80 if mask else 0
    length = len(data)
    if length <= 125:
        header = bytes((first, mask_bit | length))
    elif length <= 0xFFFF:
        header = bytes((first, mask_bit | 126)) + struct.pack("!H", length)
    elif length <= 0x7FFF_FFFF_FFFF_FFFF:
        header = bytes((first, mask_bit | 127)) + struct.pack("!Q", length)
    else:
        raise ValueError("WebSocket frame is too large")
    if not mask:
        return header + data
    key = os.urandom(4) if masking_key is None else masking_key
    if len(key) != 4:
        raise ValueError("masking key must contain exactly four bytes")
    masked = bytes(value ^ key[index % 4] for index, value in enumerate(data))
    return header + key + masked


def decode_frame(data: bytes) -> tuple[Frame, bytes]:
    """Decode one complete frame and return it plus unused input bytes."""
    if len(data) < 2:
        raise ValueError("incomplete WebSocket frame")
    first, second = data[0], data[1]
    if first & 0x70:
        raise WebSocketError("WebSocket extensions are not supported")
    fin = bool(first & 0x80)
    opcode = first & 0x0F
    if opcode not in _VALID_OPCODES:
        raise WebSocketError("invalid WebSocket opcode")
    masked = bool(second & 0x80)
    length = second & 0x7F
    offset = 2
    if length == 126:
        if len(data) < offset + 2:
            raise ValueError("incomplete WebSocket frame")
        length = struct.unpack("!H", data[offset : offset + 2])[0]
        offset += 2
    elif length == 127:
        if len(data) < offset + 8:
            raise ValueError("incomplete WebSocket frame")
        length = struct.unpack("!Q", data[offset : offset + 8])[0]
        if length & (1 << 63):
            raise WebSocketError("invalid 64-bit WebSocket payload length")
        offset += 8
    if opcode >= OP_CLOSE and (not fin or length > 125):
        raise WebSocketError("invalid WebSocket control frame")
    mask_key = b""
    if masked:
        if len(data) < offset + 4:
            raise ValueError("incomplete WebSocket frame")
        mask_key = data[offset : offset + 4]
        offset += 4
    end = offset + length
    if len(data) < end:
        raise ValueError("incomplete WebSocket frame")
    payload = data[offset:end]
    if masked:
        payload = bytes(value ^ mask_key[index % 4] for index, value in enumerate(payload))
    return Frame(fin=fin, opcode=opcode, payload=payload, masked=masked), data[end:]


async def read_frame(reader: asyncio.StreamReader) -> Frame:
    """Read and decode exactly one frame from an asyncio stream."""
    header = await reader.readexactly(2)
    length_code = header[1] & 0x7F
    extra_length = 2 if length_code == 126 else 8 if length_code == 127 else 0
    extension = await reader.readexactly(extra_length)
    mask = await reader.readexactly(4) if header[1] & 0x80 else b""
    if length_code == 126:
        length = struct.unpack("!H", extension)[0]
    elif length_code == 127:
        length = struct.unpack("!Q", extension)[0]
        if length & (1 << 63):
            raise WebSocketError("invalid 64-bit WebSocket payload length")
    else:
        length = length_code
    payload = await reader.readexactly(length)
    frame, remainder = decode_frame(header + extension + mask + payload)
    if remainder:
        raise AssertionError("frame reader consumed an incorrect length")
    return frame


class WebSocketClient:
    """An asyncio WebSocket client with fragmentation and control-frame support."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self._closed = False

    @classmethod
    async def connect(cls, url: str, *, timeout: float = 10.0) -> WebSocketClient:
        """Open and validate a WebSocket connection without echoing its URL in errors."""
        parts = urlsplit(url)
        if parts.scheme not in {"ws", "wss"} or not parts.hostname:
            raise WebSocketHandshakeError("invalid WebSocket endpoint")
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        tls = ssl.create_default_context() if parts.scheme == "wss" else None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(parts.hostname, port, ssl=tls), timeout
            )
        except (OSError, TimeoutError) as exc:
            raise WebSocketHandshakeError("could not connect to WebSocket endpoint") from exc
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        if port != (443 if parts.scheme == "wss" else 80):
            host = f"{host}:{port}"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        writer.write(request.encode("ascii"))
        try:
            await writer.drain()
            response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
            if len(response) > 65536:
                raise WebSocketHandshakeError("WebSocket handshake headers are too large")
            lines = response.decode("iso-8859-1").split("\r\n")
            status = lines[0].split(" ", 2) if lines else []
            if len(status) < 2 or status[1] != "101":
                raise WebSocketHandshakeError("WebSocket endpoint rejected the handshake")
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    name, value = line.split(":", 1)
                    headers[name.lower().strip()] = value.strip()
            if headers.get("sec-websocket-accept") != websocket_accept(key):
                raise WebSocketHandshakeError("WebSocket accept validation failed")
            if headers.get("upgrade", "").lower() != "websocket":
                raise WebSocketHandshakeError("WebSocket upgrade header is missing")
            connection_tokens = {
                token.strip().lower() for token in headers.get("connection", "").split(",")
            }
            if "upgrade" not in connection_tokens:
                raise WebSocketHandshakeError("WebSocket connection upgrade is missing")
        except (
            OSError,
            UnicodeError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            TimeoutError,
            WebSocketHandshakeError,
        ) as exc:
            writer.close()
            await writer.wait_closed()
            raise WebSocketHandshakeError("WebSocket handshake failed") from exc
        return cls(reader, writer)

    @property
    def closed(self) -> bool:
        return self._closed

    async def send_frame(self, payload: bytes | str, *, opcode: int, fin: bool = True) -> None:
        if self._closed:
            raise WebSocketClosedError()
        encoded = encode_frame(payload, opcode=opcode, fin=fin, mask=True)
        async with self._write_lock:
            self._writer.write(encoded)
            await self._writer.drain()

    async def send_text(self, text: str) -> None:
        await self.send_frame(text, opcode=OP_TEXT)

    async def send_binary(self, data: bytes) -> None:
        await self.send_frame(data, opcode=OP_BINARY)

    async def recv(self) -> str | bytes:
        """Receive one complete data message, handling fragments and ping/pong."""
        fragments: list[bytes] = []
        message_opcode: int | None = None
        while True:
            try:
                frame = await read_frame(self._reader)
            except asyncio.IncompleteReadError as exc:
                self._closed = True
                raise WebSocketClosedError() from exc
            if frame.opcode == OP_PING:
                await self.send_frame(frame.payload, opcode=OP_PONG)
                continue
            if frame.opcode == OP_PONG:
                continue
            if frame.opcode == OP_CLOSE:
                self._closed = True
                code, reason = _decode_close(frame.payload)
                if not self._writer.is_closing():
                    self._writer.write(encode_frame(frame.payload, opcode=OP_CLOSE))
                    await self._writer.drain()
                self._writer.close()
                raise WebSocketClosedError(code, reason)
            if frame.opcode in {OP_TEXT, OP_BINARY}:
                if message_opcode is not None:
                    raise WebSocketError("received a new message during fragmentation")
                message_opcode = frame.opcode
                fragments.append(frame.payload)
            elif frame.opcode == OP_CONTINUATION:
                if message_opcode is None:
                    raise WebSocketError("unexpected WebSocket continuation frame")
                fragments.append(frame.payload)
            if not frame.fin:
                continue
            data = b"".join(fragments)
            if message_opcode == OP_TEXT:
                try:
                    return data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise WebSocketError("invalid UTF-8 WebSocket text message") from exc
            return data

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed:
            return
        if not _valid_close_code(code):
            raise ValueError("invalid WebSocket close status code")
        reason_bytes = reason.encode("utf-8")
        if len(reason_bytes) > 123:
            raise ValueError("WebSocket close reason is too long")
        self._closed = True
        try:
            async with self._write_lock:
                self._writer.write(
                    encode_frame(struct.pack("!H", code) + reason_bytes, opcode=OP_CLOSE)
                )
                await self._writer.drain()
        finally:
            self._writer.close()
            await self._writer.wait_closed()


def _decode_close(payload: bytes) -> tuple[int, str]:
    if not payload:
        return 1005, ""
    if len(payload) == 1:
        raise WebSocketError("invalid WebSocket close payload")
    code = struct.unpack("!H", payload[:2])[0]
    try:
        reason = payload[2:].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WebSocketError("invalid UTF-8 WebSocket close reason") from exc
    return code, reason


def _valid_close_code(code: int) -> bool:
    return code in {1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014} or (
        3000 <= code <= 4999
    )
