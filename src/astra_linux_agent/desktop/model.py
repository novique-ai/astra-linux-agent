"""Compositor-agnostic desktop state model.

These dataclasses are the boundary between compositor backends (Hyprland
today; wlroots/KWin/GNOME/X11 later) and everything above them.  A backend's
only job is to produce these; nothing above the backend may import a
compositor-specific type.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from ..geometry import Point, Rect

CaptureTarget = Literal["monitor", "window", "region", "desktop"]


@dataclass(frozen=True, slots=True)
class Monitor:
    """A physical or virtual output.

    ``logical`` is the monitor's rectangle in the compositor's global logical
    space.  ``pixel_width``/``pixel_height`` are the native mode dimensions in
    device pixels, i.e. ``logical.size * scale`` (modulo rotation).
    """

    name: str
    monitor_id: int
    logical: Rect
    pixel_width: int
    pixel_height: int
    scale: float
    transform: int = 0
    refresh_hz: float = 0.0
    focused: bool = False
    disabled: bool = False
    dpms_on: bool = True
    make: str = ""
    model: str = ""
    description: str = ""
    active_workspace_id: int | None = None
    is_virtual: bool = False
    """True for compositor-created headless/virtual outputs."""

    @property
    def is_fractional(self) -> bool:
        return abs(self.scale - round(self.scale)) > 1e-6


@dataclass(frozen=True, slots=True)
class Workspace:
    workspace_id: int
    name: str
    monitor_name: str
    window_count: int = 0
    is_special: bool = False


@dataclass(frozen=True, slots=True)
class Window:
    """A toplevel window.

    ``handle`` is the project's stable, model-facing window identifier.  It is
    deliberately *not* the compositor's raw pointer address: addresses are
    recycled, which would let a model act on the wrong window after a close.
    """

    handle: str
    title: str
    app_id: str
    rect: Rect
    workspace_id: int
    workspace_name: str
    monitor_name: str
    pid: int = 0
    mapped: bool = True
    hidden: bool = False
    visible: bool = True
    floating: bool = False
    fullscreen: int = 0
    focused: bool = False
    xwayland: bool = False
    pinned: bool = False
    accepts_input: bool = True
    focus_order: int = -1
    native_address: str = ""
    """Backend-internal handle. Never exposed to the model."""


@dataclass(frozen=True, slots=True)
class CursorState:
    position: Point
    monitor_name: str | None = None


@dataclass(frozen=True, slots=True)
class SessionState:
    locked: bool = False
    idle_ms: int = 0
    compositor: str = ""
    compositor_version: str = ""


@dataclass(frozen=True, slots=True)
class CaptureFrame:
    """A screenshot plus everything needed to map coordinates back.

    ``source_rect`` is the region of the global *logical* space this image
    covers.  ``capture_scale`` is image pixels per logical unit.  When an image
    is downscaled before transmission, ``transmit_scale`` records transmitted
    pixels per captured pixel; the two together define the full mapping.
    """

    png: bytes
    image_width: int
    image_height: int
    source_rect: Rect
    capture_scale: float
    target: CaptureTarget
    monitor_name: str | None = None
    window_handle: str | None = None
    transmit_scale: float = 1.0
    transform: int = 0
    captured_at: float = 0.0
    media_type: str = "image/png"

    @property
    def transmitted_width(self) -> int:
        return round(self.image_width * self.transmit_scale)

    @property
    def transmitted_height(self) -> int:
        return round(self.image_height * self.transmit_scale)


@dataclass(slots=True)
class DesktopObservation:
    """The full ``desktop.observe()`` result: pixels plus structured truth."""

    frame: CaptureFrame | None
    monitors: list[Monitor] = field(default_factory=list)
    windows: list[Window] = field(default_factory=list)
    workspaces: list[Workspace] = field(default_factory=list)
    active_window: Window | None = None
    active_workspace_id: int | None = None
    cursor: CursorState | None = None
    session: SessionState = field(default_factory=SessionState)
    observed_at: float = 0.0

    def to_model_json(self, include_windows: int = 40) -> dict[str, Any]:
        """Structured state for the model. Never includes pixels or addresses."""
        f = self.frame
        return {
            "capture": None
            if f is None
            else {
                "target": f.target,
                "monitor": f.monitor_name,
                "window": f.window_handle,
                "image_width": f.transmitted_width,
                "image_height": f.transmitted_height,
            },
            "desktop": {
                "active_workspace": self.active_workspace_id,
                "active_window": None if self.active_window is None else self.active_window.handle,
                "windows": [
                    {
                        "handle": w.handle,
                        "app_id": w.app_id,
                        "title": w.title,
                        "workspace": w.workspace_id,
                        "monitor": w.monitor_name,
                        "focused": w.focused,
                        "visible": w.visible,
                        "floating": w.floating,
                        "fullscreen": w.fullscreen,
                        "xwayland": w.xwayland,
                        "rect": list(w.rect.as_int_tuple()),
                    }
                    for w in self.windows[:include_windows]
                ],
                "workspaces": [
                    {
                        "id": ws.workspace_id,
                        "name": ws.name,
                        "monitor": ws.monitor_name,
                        "windows": ws.window_count,
                    }
                    for ws in self.workspaces
                ],
                "monitors": [
                    {
                        "name": m.name,
                        "rect": list(m.logical.as_int_tuple()),
                        "pixel_size": [m.pixel_width, m.pixel_height],
                        "scale": m.scale,
                        "transform": m.transform,
                        "focused": m.focused,
                        "virtual": m.is_virtual,
                    }
                    for m in self.monitors
                ],
            },
            "cursor": None
            if self.cursor is None
            else {"x": round(self.cursor.position.x), "y": round(self.cursor.position.y)},
            "session": {"locked": self.session.locked, "compositor": self.session.compositor},
        }
