"""Standard-library HTTP server for the deterministic GUI test surface."""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import urlsplit

_STATIC_DIRECTORY = Path(__file__).with_name("static")
_SELECT_OPTIONS = tuple(f"item-{index}" for index in range(1, 6))
_MAX_REQUEST_BYTES = 64 * 1024


def _initial_state(page_token: str = "") -> dict[str, object]:
    return {
        "page_token": page_token,
        "click_count": 0,
        "text_input": "",
        "selected_item": "item-1",
        "scroll_top": 0,
        "first_visible_row": 1,
        "dropped": False,
        "source_position": {"x": 24, "y": 64},
        "dialog_open": False,
        "dialog_result": None,
        "toggle_on": False,
        "double_click_count": 0,
        "last_key_combo": "",
        "status": "Ready",
    }


@dataclass(slots=True)
class _StateStore:
    _state: dict[str, object] = field(default_factory=_initial_state)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _event_sequence: int = -1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            # A JSON round trip gives callers an isolated copy of nested values.
            return json.loads(json.dumps(self._state))

    def new_page(self) -> dict[str, object]:
        with self._lock:
            self._state = _initial_state(secrets.token_hex(8))
            self._event_sequence = -1
            return dict(self._state)

    def reset(self) -> dict[str, object]:
        with self._lock:
            token = str(self._state["page_token"])
            self._state = _initial_state(token)
            self._event_sequence = -1
            return dict(self._state)

    def apply_event(self, event: Mapping[str, object]) -> dict[str, object]:
        event_type = event.get("type")
        if not isinstance(event_type, str):
            raise ValueError("event type must be a string")

        with self._lock:
            sequence = event.get("sequence")
            if isinstance(sequence, int) and not isinstance(sequence, bool):
                if sequence <= self._event_sequence:
                    return json.loads(json.dumps(self._state))
                self._event_sequence = sequence

            if event_type == "click":
                count = cast(int, self._state["click_count"]) + 1
                self._state["click_count"] = count
                self._state["status"] = f"Click count: {count}"
            elif event_type == "text_input":
                value = event.get("value")
                if not isinstance(value, str):
                    raise ValueError("text_input value must be a string")
                self._state["text_input"] = value
                self._state["status"] = f"Text entered: {value}" if value else "Text cleared"
            elif event_type == "select_item":
                value = event.get("value")
                if value not in _SELECT_OPTIONS:
                    raise ValueError("select_item value is invalid")
                self._state["selected_item"] = value
                self._state["status"] = f"Selected: {value}"
            elif event_type == "scroll":
                scroll_top = _non_negative_number(event.get("scroll_top"), "scroll_top")
                row = _bounded_integer(event.get("first_visible_row"), 1, 100, "row")
                self._state["scroll_top"] = scroll_top
                self._state["first_visible_row"] = row
                self._state["status"] = f"First visible row: {row}"
            elif event_type == "drop":
                x = _finite_number(event.get("x"), "x")
                y = _finite_number(event.get("y"), "y")
                self._state["dropped"] = True
                self._state["source_position"] = {"x": x, "y": y}
                self._state["status"] = "Drag source dropped"
            elif event_type == "dialog_open":
                self._state["dialog_open"] = True
                self._state["dialog_result"] = None
                self._state["status"] = "Dialog opened"
            elif event_type == "dialog_result":
                result = event.get("result")
                if result not in ("ok", "cancel"):
                    raise ValueError("dialog result must be 'ok' or 'cancel'")
                self._state["dialog_open"] = False
                self._state["dialog_result"] = result
                self._state["status"] = f"Dialog result: {result}"
            elif event_type == "toggle":
                checked = event.get("checked")
                if not isinstance(checked, bool):
                    raise ValueError("toggle checked must be a boolean")
                self._state["toggle_on"] = checked
                self._state["status"] = f"Toggle: {'on' if checked else 'off'}"
            elif event_type == "double_click":
                count = cast(int, self._state["double_click_count"]) + 1
                self._state["double_click_count"] = count
                self._state["status"] = f"Double-click count: {count}"
            elif event_type == "hotkey":
                combo = event.get("combo")
                if not isinstance(combo, str) or not combo:
                    raise ValueError("hotkey combo must be a non-empty string")
                self._state["last_key_combo"] = combo
                self._state["status"] = f"Hotkey: {combo}"
            else:
                raise ValueError(f"unknown event type: {event_type}")

            return json.loads(json.dumps(self._state))


def _finite_number(value: object, name: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    if not (-1_000_000 <= value <= 1_000_000):
        raise ValueError(f"{name} is out of range")
    return value


def _non_negative_number(value: object, name: str) -> int | float:
    number = _finite_number(value, name)
    if number < 0:
        raise ValueError(f"{name} must be non-negative")
    return number


def _bounded_integer(value: object, minimum: int, maximum: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


class _SurfaceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int]) -> None:
        self.state_store = _StateStore()
        super().__init__(server_address, _SurfaceRequestHandler)


class _SurfaceRequestHandler(BaseHTTPRequestHandler):
    server: _SurfaceHTTPServer
    protocol_version = "HTTP/1.1"
    extensions_map: ClassVar[dict[str, str]] = {
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
    }

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/":
            self.server.state_store.new_page()
            self._send_file(_STATIC_DIRECTORY / "index.html")
        elif path == "/state":
            self._send_json(HTTPStatus.OK, self.server.state_store.snapshot())
        elif path == "/healthz":
            self._send_json(HTTPStatus.OK, {"ok": True})
        elif path == "/static/app.js":
            self._send_file(_STATIC_DIRECTORY / "app.js")
        elif path == "/static/app.css":
            self._send_file(_STATIC_DIRECTORY / "app.css")
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        try:
            if path == "/reset":
                self._discard_request_body()
                self._send_json(HTTPStatus.OK, self.server.state_store.reset())
            elif path == "/event":
                payload = self._read_json_object()
                state = self.server.state_store.apply_event(payload)
                self._send_json(HTTPStatus.OK, state)
            else:
                self._discard_request_body()
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def _read_json_object(self) -> dict[str, object]:
        length = self._content_length()
        if length > _MAX_REQUEST_BYTES:
            raise ValueError("request body is too large")
        raw = self.rfile.read(length)
        payload: Any = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        return payload

    def _discard_request_body(self) -> None:
        length = self._content_length()
        if length:
            self.rfile.read(min(length, _MAX_REQUEST_BYTES))

    def _content_length(self) -> int:
        value = self.headers.get("Content-Length", "0")
        try:
            length = int(value)
        except ValueError as error:
            raise ValueError("invalid Content-Length") from error
        if length < 0:
            raise ValueError("invalid Content-Length")
        return length

    def _send_file(self, path: Path) -> None:
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        content_type = self.extensions_map.get(path.suffix, "application/octet-stream")
        self._send(HTTPStatus.OK, body, content_type)

    def _send_json(self, status: HTTPStatus, payload: Mapping[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def serve(host: str = "127.0.0.1", port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Create a test-surface server and return it with its resolved URL."""
    server = _SurfaceHTTPServer((host, port))
    bound_host, bound_port = server.server_address[:2]
    display_host = bound_host.decode() if isinstance(bound_host, bytes) else bound_host
    return server, f"http://{display_host}:{bound_port}"


class TestSurfaceServer:
    """Context manager that runs the test surface in a background thread."""

    __test__ = False

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self.server: ThreadingHTTPServer | None = None
        self.url = ""
        self._thread: threading.Thread | None = None

    def __enter__(self) -> TestSurfaceServer:
        self.server, self.url = serve(self.host, self.port)
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            name="test-surface-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        if self.server is None:
            return
        self.server.shutdown()
        self.server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.server = None
        self._thread = None


def main() -> None:
    server, url = serve()
    print(url, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
