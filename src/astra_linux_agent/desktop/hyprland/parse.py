"""Hyprland JSON -> compositor-agnostic model."""

from __future__ import annotations

from typing import Any

from ...geometry import Rect, transform_is_rotated
from ..model import Monitor, Window, Workspace


def window_handle(c: dict[str, Any]) -> str:
    """Stable, model-facing handle.

    Hyprland >= 0.50 exposes ``stableId``; older versions only the address.
    """
    sid = c.get("stableId")
    if sid:
        return f"win-{sid}"
    return f"addr-{str(c.get('address', '')).removeprefix('0x')}"


def monitor_from_json(m: dict[str, Any]) -> Monitor:
    scale = float(m.get("scale", 1.0)) or 1.0
    pw = int(m.get("width", 0))
    ph = int(m.get("height", 0))
    transform = int(m.get("transform", 0))
    if transform_is_rotated(transform):
        lw, lh = ph / scale, pw / scale
    else:
        lw, lh = pw / scale, ph / scale
    name = str(m.get("name", ""))
    aw = m.get("activeWorkspace") or {}
    return Monitor(
        name=name,
        monitor_id=int(m.get("id", -1)),
        logical=Rect(float(m.get("x", 0)), float(m.get("y", 0)), lw, lh),
        pixel_width=pw,
        pixel_height=ph,
        scale=scale,
        transform=transform,
        refresh_hz=float(m.get("refreshRate", 0.0)),
        focused=bool(m.get("focused", False)),
        disabled=bool(m.get("disabled", False)),
        dpms_on=bool(m.get("dpmsStatus", True)),
        make=str(m.get("make", "")),
        model=str(m.get("model", "")),
        description=str(m.get("description", "")),
        active_workspace_id=int(aw["id"]) if "id" in aw else None,
        is_virtual=name.upper().startswith("HEADLESS")
        or "headless" in str(m.get("description", "")).lower(),
    )


def window_from_json(
    c: dict[str, Any],
    *,
    focused_address: str | None = None,
    monitor_names: dict[int, str] | None = None,
) -> Window:
    at = c.get("at") or [0, 0]
    size = c.get("size") or [0, 0]
    ws = c.get("workspace") or {}
    addr = str(c.get("address", ""))
    # Hyprland reports the monitor *id* here; the model-facing field is the name.
    mon_raw = c.get("monitor")
    if isinstance(mon_raw, int) and monitor_names is not None:
        monitor_name = monitor_names.get(mon_raw, str(mon_raw))
    else:
        monitor_name = str(mon_raw if mon_raw is not None else "")
    return Window(
        handle=window_handle(c),
        title=str(c.get("title", "")),
        app_id=str(c.get("class", "")),
        rect=Rect(float(at[0]), float(at[1]), float(size[0]), float(size[1])),
        workspace_id=int(ws.get("id", 0)),
        workspace_name=str(ws.get("name", "")),
        monitor_name=monitor_name,
        pid=int(c.get("pid", 0)),
        mapped=bool(c.get("mapped", True)),
        hidden=bool(c.get("hidden", False)),
        visible=bool(c.get("visible", not c.get("hidden", False))),
        floating=bool(c.get("floating", False)),
        fullscreen=int(c.get("fullscreen", 0)),
        focused=(focused_address is not None and addr == focused_address),
        xwayland=bool(c.get("xwayland", False)),
        pinned=bool(c.get("pinned", False)),
        accepts_input=bool(c.get("acceptsInput", True)),
        focus_order=int(c.get("focusHistoryID", -1)),
        native_address=addr,
    )


def workspace_from_json(w: dict[str, Any]) -> Workspace:
    wid = int(w.get("id", 0))
    return Workspace(
        workspace_id=wid,
        name=str(w.get("name", "")),
        monitor_name=str(w.get("monitor", "")),
        window_count=int(w.get("windows", 0)),
        is_special=wid < 0,
    )
