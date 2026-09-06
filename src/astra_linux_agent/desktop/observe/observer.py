"""``desktop.observe()`` — one call that returns pixels and structured state.

Stability is event-driven (ADR-0002): after an action we wait until the
compositor has been quiet for ``quiet_ms`` (no window/workspace/focus
events) or until a small low-resolution capture stops changing, whichever
comes first, bounded by a timeout.  No fixed sleeps.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from ...geometry import Rect
from ..backend import CompositorBackend
from ..coordinates import CoordinateMapper
from ..model import CaptureFrame, CaptureTarget, DesktopObservation, Monitor
from .capture import CaptureBackend, CaptureError
from .png import decode_png, frame_difference


@dataclass(frozen=True, slots=True)
class ObserveOptions:
    target: CaptureTarget = "monitor"
    monitor: str | None = None
    """Output name; defaults to the focused output (or the configured one)."""
    window: str | None = None
    region: Rect | None = None
    include_cursor: bool = True
    max_dimension: int | None = 1600
    """Longest image side handed to the model; None sends native pixels."""
    include_frame: bool = True


_STABILITY_EVENTS = {
    "window_opened",
    "window_closed",
    "window_focused",
    "window_title",
    "window_moved",
    "window_floating",
    "fullscreen",
    "workspace",
    "monitor_focused",
    "monitor_added",
    "monitor_removed",
}


class DesktopObserver:
    def __init__(
        self,
        backend: CompositorBackend,
        capture: CaptureBackend,
        *,
        default_monitor: str | None = None,
    ) -> None:
        self.backend = backend
        self.capture = capture
        self.default_monitor = default_monitor
        self._last_monitors: list[Monitor] = []

    async def monitors(self) -> list[Monitor]:
        self._last_monitors = await self.backend.monitors()
        return self._last_monitors

    def mapper(self) -> CoordinateMapper:
        return CoordinateMapper(self._last_monitors)

    def _pick_monitor(self, monitors: list[Monitor], name: str | None) -> Monitor:
        name = name or self.default_monitor
        if name:
            for m in monitors:
                if m.name == name:
                    return m
            raise CaptureError(f"monitor {name!r} not found (have {[m.name for m in monitors]})")
        for m in monitors:
            if m.focused:
                return m
        if monitors:
            return monitors[0]
        raise CaptureError("no enabled monitors")

    async def observe(self, opts: ObserveOptions | None = None) -> DesktopObservation:
        opts = opts or ObserveOptions()
        monitors, windows, workspaces, active_ws, cursor, session = await asyncio.gather(
            self.backend.monitors(),
            self.backend.windows(),
            self.backend.workspaces(),
            self.backend.active_workspace(),
            self.backend.cursor(),
            self.backend.session(),
        )
        self._last_monitors = monitors
        mapper = CoordinateMapper(monitors)
        active = next((w for w in windows if w.focused), None)
        frame: CaptureFrame | None = None
        if opts.include_frame:
            frame = await self._capture(opts, monitors, windows, mapper)
        cur_mon = mapper.monitor_for_point(cursor.position)
        obs = DesktopObservation(
            frame=frame,
            monitors=monitors,
            windows=windows,
            workspaces=workspaces,
            active_window=active,
            active_workspace_id=active_ws.workspace_id if active_ws else None,
            cursor=cursor if cur_mon is None else type(cursor)(cursor.position, cur_mon.name),
            session=session,
            observed_at=time.monotonic(),
        )
        return obs

    async def _capture(
        self, opts: ObserveOptions, monitors: list[Monitor], windows: list, mapper: CoordinateMapper
    ) -> CaptureFrame:
        if opts.target == "window":
            if not opts.window:
                raise CaptureError("window capture needs a window handle")
            win = next((w for w in windows if w.handle == opts.window), None)
            if win is None:
                raise CaptureError(f"window {opts.window!r} not found")
            mon = (
                mapper.monitor_by_name(win.monitor_name)
                or mapper.monitor_for_point(win.rect.center)
                or self._pick_monitor(monitors, None)
            )
            scale = self._scale_for(win.rect, mon, opts.max_dimension)
            return await self.capture.capture_window(
                win, mon, scale=scale, cursor=opts.include_cursor
            )
        if opts.target == "region":
            if opts.region is None:
                raise CaptureError("region capture needs a rect")
            mon = mapper.monitor_for_point(opts.region.center) or self._pick_monitor(
                monitors, opts.monitor
            )
            scale = self._scale_for(opts.region, mon, opts.max_dimension)
            return await self.capture.capture_region(
                opts.region, scale=scale, cursor=opts.include_cursor
            )
        if opts.target == "desktop":
            bounds = mapper.layout_bounds()
            mon = self._pick_monitor(monitors, opts.monitor)
            scale = self._scale_for(bounds, mon, opts.max_dimension)
            frame = await self.capture.capture_region(
                bounds, scale=scale, cursor=opts.include_cursor
            )
            return (
                CaptureFrame(**{**frame.__dict__, "target": "desktop"})
                if hasattr(frame, "__dict__")
                else frame
            )
        mon = self._pick_monitor(monitors, opts.monitor)
        scale = self._scale_for(mon.logical, mon, opts.max_dimension)
        return await self.capture.capture_monitor(mon, scale=scale, cursor=opts.include_cursor)

    @staticmethod
    def _scale_for(rect: Rect, monitor: Monitor, max_dimension: int | None) -> float:
        native = CoordinateMapper.native_capture_scale(monitor)
        if not max_dimension:
            return native
        longest = max(rect.width, rect.height) * native
        if longest <= max_dimension:
            return native
        return native * (max_dimension / longest)

    # -- stability ---------------------------------------------------------------------

    async def wait_stable(
        self,
        *,
        timeout: float = 3.0,
        quiet_ms: int = 250,
        visual: bool = True,
        monitor: str | None = None,
    ) -> str:
        """Wait until the desktop settles. Returns the reason we stopped waiting.

        Two signals: the compositor event stream going quiet for ``quiet_ms``,
        and (optionally) a thumbnail capture that stops changing.  Whichever
        we can prove first wins; ``timeout`` bounds the whole wait.
        """
        deadline = time.monotonic() + timeout
        quiet = quiet_ms / 1000.0
        last_event = time.monotonic()
        prev_thumb = None
        saw_event = False
        async with self.backend.subscribe() as q:
            while True:
                now = time.monotonic()
                if now >= deadline:
                    return "timeout"
                if now - last_event >= quiet:
                    if not visual or not saw_event:
                        # Nothing happened at all: a visual double-check would only cost a capture.
                        return "events_quiet"
                    thumb = await self._thumbnail(monitor)
                    if thumb is None:
                        return "events_quiet"
                    if prev_thumb is not None and frame_difference(prev_thumb, thumb) < 0.002:
                        return "visually_stable"
                    prev_thumb = thumb
                    now = time.monotonic()
                try:
                    ev = await asyncio.wait_for(q.get(), max(0.01, min(quiet, deadline - now)))
                except TimeoutError:
                    continue
                if ev.kind in _STABILITY_EVENTS:
                    last_event = time.monotonic()
                    prev_thumb = None
                    saw_event = True

    async def _thumbnail(self, monitor: str | None):
        try:
            mons = await self.backend.monitors()
            mon = self._pick_monitor(mons, monitor)
            frame = await self.capture.capture_monitor(mon, scale=0.08, cursor=False)
            return decode_png(frame.png)
        except (CaptureError, ValueError):
            return None
