"""Pure in-memory desktop fakes shared by router and MCP bridge tests."""

from __future__ import annotations

import asyncio
import struct
import time
import zlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from astra_linux_agent.audit import AuditLog
from astra_linux_agent.desktop.backend import CompositorBackend, DesktopEvent
from astra_linux_agent.desktop.coordinates import CoordinateMapper
from astra_linux_agent.desktop.input.backend import InputBackend, InputCapabilities
from astra_linux_agent.desktop.model import (
    CaptureFrame,
    CaptureTarget,
    CursorState,
    Monitor,
    SessionState,
    Window,
    Workspace,
)
from astra_linux_agent.desktop.observe.capture import CaptureBackend
from astra_linux_agent.desktop.observe.observer import ObserveOptions
from astra_linux_agent.geometry import Point, Rect
from astra_linux_agent.policy import HumanTakeover, KillSwitch, PolicyEngine, PolicyVerdict, RuleSet


class CompatObserveOptions(ObserveOptions):
    """Observe options with a dict for router paths that clone via ``__dict__``."""


def make_monitor(
    name: str = "ASTRA",
    *,
    rect: Rect | None = None,
    scale: float = 1.0,
    focused: bool = True,
    workspace_id: int = 9,
    virtual: bool = True,
) -> Monitor:
    rect = rect or Rect(0, 0, 800, 600)
    return Monitor(
        name=name,
        monitor_id=1,
        logical=rect,
        pixel_width=round(rect.width * scale),
        pixel_height=round(rect.height * scale),
        scale=scale,
        focused=focused,
        active_workspace_id=workspace_id,
        is_virtual=virtual,
    )


def make_workspace(
    workspace_id: int = 9,
    *,
    name: str | None = None,
    monitor_name: str = "ASTRA",
    window_count: int = 1,
) -> Workspace:
    return Workspace(workspace_id, name or str(workspace_id), monitor_name, window_count)


def make_window(
    handle: str = "win-1",
    *,
    app_id: str = "kitty",
    title: str = "shell - bash",
    rect: Rect | None = None,
    workspace_id: int = 9,
    workspace_name: str | None = None,
    monitor_name: str = "ASTRA",
    focused: bool = True,
) -> Window:
    rect = rect or Rect(20, 20, 400, 300)
    return Window(
        handle=handle,
        title=title,
        app_id=app_id,
        rect=rect,
        workspace_id=workspace_id,
        workspace_name=workspace_name or str(workspace_id),
        monitor_name=monitor_name,
        focused=focused,
        focus_order=0,
        native_address=f"address-{handle}",
    )


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def make_png(width: int, height: int) -> bytes:
    """Build a valid 8-bit greyscale PNG without optional image libraries."""
    width = max(1, width)
    height = max(1, height)
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = b"".join(b"\x00" + bytes([row % 251]) * width for row in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows))
        + _chunk(b"IEND", b"")
    )


def make_capture_frame(
    *,
    source_rect: Rect | None = None,
    capture_scale: float = 1.0,
    transmit_scale: float = 1.0,
    target: CaptureTarget = "monitor",
    monitor_name: str | None = "ASTRA",
    window_handle: str | None = None,
) -> CaptureFrame:
    source_rect = source_rect or Rect(0, 0, 800, 600)
    width = max(1, round(source_rect.width * capture_scale))
    height = max(1, round(source_rect.height * capture_scale))
    return CaptureFrame(
        png=make_png(width, height),
        image_width=width,
        image_height=height,
        source_rect=source_rect,
        capture_scale=capture_scale,
        target=target,
        monitor_name=monitor_name,
        window_handle=window_handle,
        transmit_scale=transmit_scale,
        captured_at=time.monotonic(),
    )


class _Expectation:
    def __init__(self, kind: str, match: dict[str, Any]) -> None:
        self.kind = kind
        self.match = match
        self._future: asyncio.Future[DesktopEvent] = asyncio.get_running_loop().create_future()

    def offer(self, event: DesktopEvent) -> None:
        if self._future.done() or event.kind != self.kind:
            return
        if all(event.fields.get(key) == value for key, value in self.match.items()):
            self._future.set_result(event)

    async def wait(self, timeout: float) -> DesktopEvent | None:
        try:
            return await asyncio.wait_for(asyncio.shield(self._future), timeout)
        except TimeoutError:
            return None


class FakeCompositorBackend(CompositorBackend):
    name = "fake"

    def __init__(
        self,
        *,
        monitors: list[Monitor] | None = None,
        windows: list[Window] | None = None,
        workspaces: list[Workspace] | None = None,
        cursor: CursorState | None = None,
        session: SessionState | None = None,
    ) -> None:
        self.monitor_state = monitors or [make_monitor()]
        self.window_state = windows or [make_window()]
        self.workspace_state = workspaces or [make_workspace()]
        self.cursor_state = cursor or CursorState(Point(100, 100), self.monitor_state[0].name)
        self.session_state = session or SessionState(compositor="fake", compositor_version="1")
        self.calls: list[tuple[str, Any]] = []
        self._subscribers: set[asyncio.Queue[DesktopEvent]] = set()
        self._expectations: list[_Expectation] = []

    def emit(self, event: DesktopEvent) -> None:
        for queue in tuple(self._subscribers):
            queue.put_nowait(event)
        for expectation in tuple(self._expectations):
            expectation.offer(event)

    async def expect(self, kind: str, **match: Any) -> _Expectation:
        expectation = _Expectation(kind, match)
        self._expectations.append(expectation)
        self.calls.append(("expect", (kind, match)))
        return expectation

    async def monitors(self, *, include_disabled: bool = False) -> list[Monitor]:
        self.calls.append(("monitors", include_disabled))
        return [m for m in self.monitor_state if include_disabled or not m.disabled]

    async def windows(self) -> list[Window]:
        self.calls.append(("windows", None))
        return list(self.window_state)

    async def workspaces(self) -> list[Workspace]:
        self.calls.append(("workspaces", None))
        return list(self.workspace_state)

    async def active_window(self) -> Window | None:
        self.calls.append(("active_window", None))
        return next((window for window in self.window_state if window.focused), None)

    async def active_workspace(self) -> Workspace | None:
        self.calls.append(("active_workspace", None))
        active_ids = {
            monitor.active_workspace_id for monitor in self.monitor_state if monitor.focused
        }
        return next(
            (
                workspace
                for workspace in self.workspace_state
                if workspace.workspace_id in active_ids
            ),
            None,
        )

    async def cursor(self) -> CursorState:
        self.calls.append(("cursor", None))
        return self.cursor_state

    async def session(self) -> SessionState:
        self.calls.append(("session", None))
        return self.session_state

    async def version(self) -> str:
        self.calls.append(("version", None))
        return "1"

    async def focus_window(self, handle: str) -> None:
        self.calls.append(("focus_window", handle))
        focused = next(window for window in self.window_state if window.handle == handle)
        self.window_state = [
            replace(window, focused=window.handle == handle) for window in self.window_state
        ]
        self.emit(DesktopEvent("window_focused", {"address": focused.native_address}))

    async def close_window(self, handle: str) -> None:
        self.calls.append(("close_window", handle))
        window = next(window for window in self.window_state if window.handle == handle)
        self.window_state = [item for item in self.window_state if item.handle != handle]
        self.emit(DesktopEvent("window_closed", {"address": window.native_address}))

    async def move_window(self, handle: str, to: Point) -> None:
        self.calls.append(("move_window", (handle, to)))

    async def resize_window(self, handle: str, width: int, height: int) -> None:
        self.calls.append(("resize_window", (handle, width, height)))

    async def set_floating(self, handle: str, floating: bool) -> None:
        self.calls.append(("set_floating", (handle, floating)))

    async def move_window_to_workspace(self, handle: str, workspace: int | str) -> None:
        self.calls.append(("move_window_to_workspace", (handle, workspace)))

    async def switch_workspace(self, workspace: int | str) -> None:
        self.calls.append(("switch_workspace", workspace))
        self.emit(DesktopEvent("workspace", {"workspace": workspace}))

    async def launch(
        self, command: str, *, workspace: int | str | None = None, silent: bool = True
    ) -> None:
        self.calls.append(("launch", (command, workspace, silent)))
        self.emit(DesktopEvent("window_opened", {"command": command}))

    async def move_cursor(self, to: Point) -> None:
        self.calls.append(("move_cursor", to))
        self.cursor_state = CursorState(to)

    async def create_virtual_output(
        self,
        name: str,
        width: int,
        height: int,
        *,
        scale: float = 1.0,
        position: Point | None = None,
    ) -> Monitor:
        origin = position or Point(0, 0)
        monitor = make_monitor(name, rect=Rect(origin.x, origin.y, width, height), scale=scale)
        self.monitor_state.append(monitor)
        self.calls.append(("create_virtual_output", monitor))
        return monitor

    async def remove_virtual_output(self, name: str) -> None:
        self.calls.append(("remove_virtual_output", name))
        self.monitor_state = [monitor for monitor in self.monitor_state if monitor.name != name]

    async def events(self) -> AsyncIterator[DesktopEvent]:
        async with self.subscribe() as queue:
            while True:
                yield await queue.get()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[DesktopEvent]]:
        queue: asyncio.Queue[DesktopEvent] = asyncio.Queue()
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)


class FakeCaptureBackend(CaptureBackend):
    name = "fake"

    def __init__(self, *, transmit_scale: float = 1.0) -> None:
        self.transmit_scale = transmit_scale
        self.calls: list[tuple[str, Any]] = []

    async def capture_monitor(
        self, monitor: Monitor, *, scale: float | None = None, cursor: bool = True
    ) -> CaptureFrame:
        capture_scale = monitor.scale if scale is None else scale
        self.calls.append(("monitor", (monitor.name, capture_scale, cursor)))
        return make_capture_frame(
            source_rect=monitor.logical,
            capture_scale=capture_scale,
            transmit_scale=self.transmit_scale,
            monitor_name=monitor.name,
        )

    async def capture_region(
        self, rect: Rect, *, scale: float = 1.0, cursor: bool = True
    ) -> CaptureFrame:
        self.calls.append(("region", (rect, scale, cursor)))
        return make_capture_frame(
            source_rect=rect,
            capture_scale=scale,
            transmit_scale=self.transmit_scale,
            target="region",
            monitor_name=None,
        )

    async def capture_window(
        self,
        window: Window,
        monitor: Monitor,
        *,
        scale: float | None = None,
        cursor: bool = True,
    ) -> CaptureFrame:
        capture_scale = monitor.scale if scale is None else scale
        self.calls.append(("window", (window.handle, capture_scale, cursor)))
        return make_capture_frame(
            source_rect=window.rect,
            capture_scale=capture_scale,
            transmit_scale=self.transmit_scale,
            target="window",
            monitor_name=monitor.name,
            window_handle=window.handle,
        )


class FakeInputBackend(InputBackend):
    name = "fake"
    capabilities = InputCapabilities(True, True, True, True, True, False)

    def __init__(self) -> None:
        super().__init__(lambda: CoordinateMapper([]))
        self.calls: list[tuple[str, Any]] = []

    async def move(self, p: Point) -> Point:
        self.calls.append(("move", p))
        return p

    async def click(self, p: Point, *, button: str = "left", count: int = 1) -> Point:
        self.calls.append(("click", (p, button, count)))
        return p

    async def press(self, p: Point, *, button: str = "left") -> Point:
        self.calls.append(("press", (p, button)))
        return p

    async def release(self, *, button: str = "left") -> None:
        self.calls.append(("release", button))

    async def drag(
        self, path: Sequence[Point], *, button: str = "left", steps_per_segment: int = 8
    ) -> None:
        self.calls.append(("drag", (list(path), button, steps_per_segment)))

    async def scroll(self, p: Point, *, dx: int = 0, dy: int = 0) -> Point:
        self.calls.append(("scroll", (p, dx, dy)))
        return p

    async def type_text(self, text: str) -> None:
        self.calls.append(("type", text))

    async def key_combo(self, keys: Sequence[str]) -> None:
        self.calls.append(("key_combo", list(keys)))

    async def release_all(self) -> None:
        self.calls.append(("release_all", None))


class RecordingConfirmer:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.policy_calls: list[PolicyVerdict] = []
        self.context_calls: list[tuple[str, str, bool]] = []

    async def confirm(self, verdict: PolicyVerdict) -> bool:
        self.policy_calls.append(verdict)
        return self.answer

    async def __call__(self, title: str, message: str, *, default: bool = False) -> bool:
        self.context_calls.append((title, message, default))
        return self.answer


def make_policy(
    tmp_path: Path,
    *,
    confirmer: RecordingConfirmer | None = None,
    workspace_roots: Sequence[Path] = (),
) -> PolicyEngine:
    return PolicyEngine(
        RuleSet.default(workspace_roots=list(workspace_roots)),
        AuditLog(tmp_path / "audit.jsonl"),
        KillSwitch(tmp_path / "STOP"),
        confirmer,
        human_takeover=HumanTakeover(tmp_path / "HUMAN_TAKEOVER"),
    )
