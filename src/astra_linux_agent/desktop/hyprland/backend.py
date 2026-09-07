"""``CompositorBackend`` for Hyprland."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path

from ...geometry import Point
from ..backend import CompositorBackend, CompositorError, DesktopEvent, WindowNotFound
from ..model import CursorState, Monitor, SessionState, Window, Workspace
from .ipc import EventWatch, HyprEvent, HyprlandError, HyprlandIPC
from .parse import monitor_from_json, window_from_json, workspace_from_json

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _lua_str(s: str) -> str:
    """Quote ``s`` as a Lua string literal."""
    return (
        '"'
        + s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "")
        .replace("\0", "")
        + '"'
    )


# Hyprland event name -> neutral kind. Prefer the v2 variants (they carry addresses/ids).
_EVENT_KINDS = {
    "openwindow": "window_opened",
    "closewindow": "window_closed",
    "activewindowv2": "window_focused",
    "windowtitlev2": "window_title",
    "movewindowv2": "window_moved",
    "changefloatingmode": "window_floating",
    "fullscreen": "fullscreen",
    "workspacev2": "workspace",
    "focusedmonv2": "monitor_focused",
    "monitoraddedv2": "monitor_added",
    "monitorremoved": "monitor_removed",
    "createworkspacev2": "workspace_created",
    "destroyworkspacev2": "workspace_destroyed",
    "configreloaded": "config_reloaded",
    "urgent": "window_urgent",
    "minimized": "window_minimized",
}


def _parse_event(ev: HyprEvent) -> DesktopEvent:
    kind = _EVENT_KINDS.get(ev.name, ev.name)
    f = ev.fields
    fields: dict[str, object] = {}
    if ev.name == "openwindow" and len(f) >= 4:
        fields = {"address": f[0], "workspace": f[1], "app_id": f[2], "title": ",".join(f[3:])}
    elif ev.name in ("closewindow", "activewindowv2", "urgent"):
        fields = {"address": f[0] if f else ""}
    elif ev.name == "windowtitlev2" and len(f) >= 2:
        fields = {"address": f[0], "title": ",".join(f[1:])}
    elif ev.name == "movewindowv2" and len(f) >= 3:
        fields = {"address": f[0], "workspace_id": f[1], "workspace": f[2]}
    elif ev.name == "workspacev2" and len(f) >= 2:
        fields = {"workspace_id": f[0], "workspace": f[1]}
    elif ev.name == "focusedmonv2" and len(f) >= 2:
        fields = {"monitor": f[0], "workspace_id": f[1]}
    elif ev.name == "monitoraddedv2" and len(f) >= 2:
        fields = {"monitor_id": f[0], "monitor": f[1], "description": ",".join(f[2:])}
    elif ev.name == "monitorremoved":
        fields = {"monitor": ev.data}
    elif ev.name == "fullscreen":
        fields = {"state": ev.data}
    elif ev.name == "changefloatingmode" and len(f) >= 2:
        fields = {"address": f[0], "floating": f[1] == "1"}
    else:
        fields = {"data": ev.data}
    if (
        "address" in fields
        and isinstance(fields["address"], str)
        and fields["address"]
        and not fields["address"].startswith("0x")
    ):
        fields["address"] = "0x" + fields["address"]
    return DesktopEvent(kind=kind, fields=fields, raw=f"{ev.name}>>{ev.data}", ts=ev.ts)


class HyprlandBackend(CompositorBackend):
    name = "hyprland"

    def __init__(self, ipc: HyprlandIPC | None = None) -> None:
        self.ipc = ipc or HyprlandIPC()
        self._handles: dict[str, str] = {}  # handle -> address (refreshed on each windows())
        self._virtual_outputs: set[str] = set()
        self._session_cache: tuple[float, SessionState] | None = None

    # -- helpers -------------------------------------------------------------------

    async def _address_for(self, handle: str) -> str:
        addr = self._handles.get(handle)
        if addr is None:
            await self.windows()
            addr = self._handles.get(handle)
        if addr is None:
            raise WindowNotFound(f"no window with handle {handle!r}")
        return addr

    @staticmethod
    def _addr_arg(address: str) -> str:
        return f"address:{address}"

    async def _dsp(self, legacy: str, lua: str) -> None:
        """Run one dispatcher on whichever config parser this Hyprland uses."""
        if await self.ipc.uses_lua_parser():
            await self.ipc.dispatch_lua(lua)
        else:
            name, _, args = legacy.partition(" ")
            await self.ipc.dispatch(name, args)

    @staticmethod
    def _lua_ws(workspace: int | str) -> str:
        return (
            str(int(workspace))
            if isinstance(workspace, int) or str(workspace).isdigit()
            else _lua_str(str(workspace))
        )

    # -- observation ---------------------------------------------------------------

    async def version(self) -> str:
        try:
            v = await self.ipc.request_json("version")
            return str(v.get("tag") or v.get("version") or v.get("commit", ""))
        except HyprlandError:
            return ""

    async def monitors(self, *, include_disabled: bool = False) -> list[Monitor]:
        raw = await self.ipc.request_json("monitors all" if include_disabled else "monitors")
        out: list[Monitor] = []
        for m in raw:
            mon = monitor_from_json(m)
            if not mon.is_virtual and (
                mon.name in self._virtual_outputs
                or (not mon.make and not mon.model and not mon.description)
            ):
                mon = replace(mon, is_virtual=True)
            out.append(mon)
        return out

    async def _monitor_names(self) -> dict[int, str]:
        raw = await self.ipc.request_json("monitors all")
        return {int(m["id"]): str(m["name"]) for m in raw if "id" in m and "name" in m}

    async def windows(self) -> list[Window]:
        raw, active, names = await asyncio.gather(
            self.ipc.request_json("clients"),
            self.ipc.request_json("activewindow"),
            self._monitor_names(),
        )
        focused = active.get("address") if isinstance(active, dict) else None
        wins = [window_from_json(c, focused_address=focused, monitor_names=names) for c in raw]
        self._handles = {w.handle: w.native_address for w in wins}
        wins.sort(key=lambda w: (w.focus_order if w.focus_order >= 0 else 10**6, w.handle))
        return wins

    async def workspaces(self) -> list[Workspace]:
        raw = await self.ipc.request_json("workspaces")
        return sorted((workspace_from_json(w) for w in raw), key=lambda w: w.workspace_id)

    async def active_window(self) -> Window | None:
        raw, names = await asyncio.gather(
            self.ipc.request_json("activewindow"), self._monitor_names()
        )
        if not isinstance(raw, dict) or not raw.get("address"):
            return None
        w = window_from_json(raw, focused_address=raw.get("address"), monitor_names=names)
        self._handles[w.handle] = w.native_address
        return w

    async def active_workspace(self) -> Workspace | None:
        raw = await self.ipc.request_json("activeworkspace")
        if not isinstance(raw, dict) or "id" not in raw:
            return None
        return workspace_from_json(raw)

    async def cursor(self) -> CursorState:
        raw = await self.ipc.request_json("cursorpos")
        p = Point(float(raw.get("x", 0)), float(raw.get("y", 0)))
        return CursorState(position=p)

    async def session(self) -> SessionState:
        now = time.monotonic()
        if self._session_cache is None or now - self._session_cache[0] > 2.0:
            self._session_cache = (
                now,
                SessionState(
                    locked=await _session_locked(),
                    compositor="hyprland",
                    compositor_version=await self.version(),
                ),
            )
        return self._session_cache[1]

    # -- window control ------------------------------------------------------------

    async def focus_window(self, handle: str) -> None:
        a = self._addr_arg(await self._address_for(handle))
        await self._dsp(f"focuswindow {a}", f"hl.dsp.focus({{ window = {_lua_str(a)} }})")

    async def close_window(self, handle: str) -> None:
        a = self._addr_arg(await self._address_for(handle))
        await self._dsp(f"closewindow {a}", f"hl.dsp.window.close({{ window = {_lua_str(a)} }})")

    async def move_window(self, handle: str, to: Point) -> None:
        a = self._addr_arg(await self._address_for(handle))
        x, y = to.as_int()
        await self._dsp(
            f"movewindowpixel exact {x} {y},{a}",
            f"hl.dsp.window.move({{ x = {x}, y = {y}, relative = false, window = {_lua_str(a)} }})",
        )

    async def resize_window(self, handle: str, width: int, height: int) -> None:
        a = self._addr_arg(await self._address_for(handle))
        w, h = int(width), int(height)
        await self._dsp(
            f"resizewindowpixel exact {w} {h},{a}",
            f"hl.dsp.window.resize({{ x = {w}, y = {h}, relative = false, window = {_lua_str(a)} }})",
        )

    async def set_floating(self, handle: str, floating: bool) -> None:
        a = self._addr_arg(await self._address_for(handle))
        await self._dsp(
            f"{'setfloating' if floating else 'settiled'} {a}",
            f"hl.dsp.window.float({{ action = {_lua_str('set' if floating else 'unset')}, window = {_lua_str(a)} }})",
        )

    async def move_window_to_workspace(self, handle: str, workspace: int | str) -> None:
        a = self._addr_arg(await self._address_for(handle))
        await self._dsp(
            f"movetoworkspacesilent {workspace},{a}",
            f"hl.dsp.window.move({{ workspace = {self._lua_ws(workspace)}, follow = false, window = {_lua_str(a)} }})",
        )

    # -- workspaces / launching ----------------------------------------------------

    async def switch_workspace(self, workspace: int | str) -> None:
        await self._dsp(
            f"workspace {workspace}", f"hl.dsp.focus({{ workspace = {self._lua_ws(workspace)} }})"
        )

    async def launch(
        self, command: str, *, workspace: int | str | None = None, silent: bool = True
    ) -> None:
        if workspace is None:
            await self._dsp(f"exec {command}", f"hl.dsp.exec_cmd({_lua_str(command)})")
            return
        rule = f"{workspace}{' silent' if silent else ''}"
        await self._dsp(
            f"exec [workspace {rule}] {command}",
            f"hl.dsp.exec_cmd({_lua_str(command)}, {{ workspace = {_lua_str(rule)} }})",
        )

    async def move_cursor(self, to: Point) -> None:
        x, y = to.as_int()
        await self._dsp(f"movecursor {x} {y}", f"hl.dsp.cursor.move({{ x = {x}, y = {y} }})")

    # -- outputs ---------------------------------------------------------------------

    async def create_virtual_output(
        self,
        name: str,
        width: int,
        height: int,
        *,
        scale: float = 1.0,
        position: Point | None = None,
    ) -> Monitor:
        """Create (or re-enable) a headless output and give it a mode.

        Some desktops run a monitor-profile daemon (Omarchy ships ``hyprmoncfg``)
        that reacts to a new output by persisting a ``disabled = true`` rule for
        it.  We therefore tolerate a pre-existing *disabled* output of the same
        name, and re-apply our configuration a few times if it is disabled
        again underneath us.
        """
        existing = {m.name: m for m in await self.monitors(include_disabled=True)}
        if name in existing and not existing[name].disabled:
            raise CompositorError(f"output {name!r} already exists and is enabled")
        if name not in existing:
            reply = (await self.ipc.request(f"output create headless {name}")).strip()
            if reply != "ok":
                raise CompositorError(f"output create failed: {reply}")
        self._virtual_outputs.add(name)
        if position is None:
            mons = [m for m in await self.monitors() if m.name != name]
            right = max((m.logical.right for m in mons), default=0.0)
            position = Point(right, 0)
        px, py = position.as_int()
        last: Monitor | None = None
        for _attempt in range(4):
            await self.configure_monitor(name, int(width), int(height), scale=scale, x=px, y=py)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                for m in await self.monitors(include_disabled=True):
                    if m.name == name:
                        last = m
                        if not m.disabled and m.pixel_width == int(width):
                            return m
                await asyncio.sleep(0.05)
        raise CompositorError(
            f"output {name!r} did not come up with the requested mode (last state: {last})"
        )

    async def configure_monitor(
        self, name: str, width: int, height: int, *, scale: float, x: int, y: int, refresh: int = 60
    ) -> None:
        """Apply a monitor mode/position/scale at runtime.

        Hyprland with the classic ``hyprland.conf`` parser accepts ``keyword
        monitor``; Hyprland with the Lua parser (0.56+, used by Omarchy) rejects
        ``keyword`` and needs ``eval hl.monitor({...})``.  We try the former and
        fall back to the latter.
        """
        if not _SAFE_NAME.match(name):
            raise CompositorError(f"unsafe output name {name!r}")
        spec = f"{name},{width}x{height}@{refresh},{x}x{y},{scale:g}"
        try:
            await self.ipc.keyword("monitor", spec)
            return
        except HyprlandError as e:
            if "non-legacy" not in str(e) and "eval" not in str(e).lower():
                raise
        lua = (
            f'hl.monitor({{ output = "{name}", mode = "{width}x{height}@{refresh}", '
            f'position = "{x}x{y}", scale = {scale:g}, disabled = false }})'
        )
        reply = (await self.ipc.request(f"eval {lua}")).strip()
        if reply and reply != "ok" and "error" in reply.lower():
            raise CompositorError(f"eval hl.monitor failed: {reply}")

    async def remove_virtual_output(self, name: str) -> None:
        reply = (await self.ipc.request(f"output remove {name}")).strip()
        self._virtual_outputs.discard(name)
        if reply == "ok":
            return
        # A disabled ghost left by a monitor-profile daemon is not a live output;
        # treat "not found" as already removed when nothing enabled bears the name.
        if "not found" in reply.lower() and not any(m.name == name for m in await self.monitors()):
            return
        raise CompositorError(f"output remove failed: {reply}")

    # -- events --------------------------------------------------------------------

    async def events(self) -> AsyncIterator[DesktopEvent]:
        async for ev in self.ipc.events():
            yield _parse_event(ev)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[DesktopEvent]]:
        out: asyncio.Queue[DesktopEvent] = asyncio.Queue(maxsize=1000)
        async with self.ipc.subscribe() as raw:

            async def pump() -> None:
                while True:
                    ev = await raw.get()
                    with contextlib.suppress(asyncio.QueueFull):
                        out.put_nowait(_parse_event(ev))

            task = asyncio.create_task(pump())
            try:
                yield out
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    @staticmethod
    def _event_pred(kind: str, match: dict[str, object]) -> Callable[[HyprEvent], bool]:
        def pred(ev: HyprEvent) -> bool:
            d = _parse_event(ev)
            return d.kind == kind and all(d.fields.get(k) == v for k, v in match.items())

        return pred

    async def wait_for_event(
        self, kind: str, timeout: float, **match: object
    ) -> DesktopEvent | None:
        """Wait for an event that has not happened yet. Prefer :meth:`expect` around actions."""
        ev = await self.ipc.wait_for(self._event_pred(kind, match), timeout)
        return _parse_event(ev) if ev else None

    async def expect(self, kind: str, **match: object) -> DesktopExpectation:
        """Open a watch *before* performing an action so its event cannot be missed."""
        return DesktopExpectation(await self.ipc.watch(self._event_pred(kind, match)))

    async def aclose(self) -> None:
        await self.ipc.aclose()


class DesktopExpectation:
    def __init__(self, watch: EventWatch) -> None:
        self._watch = watch

    async def wait(self, timeout: float) -> DesktopEvent | None:
        ev = await self._watch.wait(timeout)
        return _parse_event(ev) if ev else None

    def close(self) -> None:
        self._watch.close()


async def _session_locked() -> bool:
    """Best-effort lock detection: a running screen locker or logind's LockedHint."""
    for locker in ("hyprlock", "swaylock", "gtklock", "waylock"):
        if _process_running(locker):
            return True
    if shutil.which("loginctl"):
        with contextlib.suppress(Exception):
            proc = await asyncio.create_subprocess_exec(
                "loginctl",
                "list-sessions",
                "--no-legend",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 3.0)
            for line in out.decode().splitlines():
                sid = line.split()[0] if line.split() else ""
                if not sid:
                    continue
                p2 = await asyncio.create_subprocess_exec(
                    "loginctl",
                    "show-session",
                    sid,
                    "-p",
                    "Type",
                    "-p",
                    "LockedHint",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                o2, _ = await asyncio.wait_for(p2.communicate(), 3.0)
                props = dict(kv.split("=", 1) for kv in o2.decode().split() if "=" in kv)
                if props.get("Type") == "wayland":
                    return props.get("LockedHint") == "yes"
    return False


def _process_running(name: str) -> bool:
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        with contextlib.suppress(Exception):
            if (p / "comm").read_text().strip() == name:
                return True
    return False
