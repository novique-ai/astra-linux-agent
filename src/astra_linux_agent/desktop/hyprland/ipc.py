"""Hyprland IPC over its two UNIX sockets.

``$XDG_RUNTIME_DIR/hypr/<SIG>/.socket.sock``  — request/response. Write a
command, read to EOF.  Prefixing ``j/`` asks for JSON.  ``[[BATCH]]a;b`` runs
several.  ``dispatch <dispatcher> <args>`` replies ``ok`` or an error string.

``$XDG_RUNTIME_DIR/hypr/<SIG>/.socket2.sock`` — an event stream of
``NAME>>DATA`` lines.  We hold one persistent connection open and fan events
out to subscribers, which is what makes event-driven waiting possible
(ADR-0002).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class HyprlandError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class HyprEvent:
    name: str
    data: str
    ts: float
    fields: list[str] = field(default_factory=list)


def _runtime_dir() -> Path:
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if not rt:
        raise HyprlandError("XDG_RUNTIME_DIR is not set")
    return Path(rt)


def discover_signature(runtime_dir: Path | None = None) -> str:
    """Find a live Hyprland instance signature.

    Prefers ``$HYPRLAND_INSTANCE_SIGNATURE``; otherwise scans the runtime dir
    for instances whose lock file names a living process.
    """
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if sig:
        return sig
    base = (runtime_dir or _runtime_dir()) / "hypr"
    candidates: list[tuple[float, str]] = []
    if base.is_dir():
        for d in base.iterdir():
            sock = d / ".socket.sock"
            if not sock.exists():
                continue
            alive = True
            lock = d / "hyprland.lock"
            with contextlib.suppress(Exception):
                pid = int(lock.read_text().split()[0])
                alive = Path(f"/proc/{pid}").exists()
            if alive:
                candidates.append((sock.stat().st_mtime, d.name))
    if not candidates:
        raise HyprlandError("no running Hyprland instance found (set HYPRLAND_INSTANCE_SIGNATURE)")
    candidates.sort()
    return candidates[-1][1]


class EventWatch:
    """A subscription opened ahead of an action; see :meth:`HyprlandIPC.watch`."""

    def __init__(self, ipc: HyprlandIPC, queue: asyncio.Queue[HyprEvent], predicate: Any) -> None:
        self._ipc = ipc
        self._q = queue
        self._pred = predicate
        self._closed = False

    async def wait(self, timeout: float) -> HyprEvent | None:
        deadline = time.monotonic() + timeout
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                try:
                    ev = await asyncio.wait_for(self._q.get(), remaining)
                except TimeoutError:
                    return None
                if self._pred(ev):
                    return ev
        finally:
            self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._ipc._unsubscribe(self._q)


class HyprlandIPC:
    def __init__(
        self,
        signature: str | None = None,
        runtime_dir: Path | None = None,
        *,
        request_timeout: float = 5.0,
    ) -> None:
        self.runtime_dir = runtime_dir or _runtime_dir()
        self.signature = signature or discover_signature(self.runtime_dir)
        base = self.runtime_dir / "hypr" / self.signature
        self.request_socket = base / ".socket.sock"
        self.event_socket = base / ".socket2.sock"
        self.request_timeout = request_timeout
        if not self.request_socket.exists():
            raise HyprlandError(f"Hyprland request socket not found: {self.request_socket}")
        self._lua_parser: bool | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._subscribers: list[asyncio.Queue[HyprEvent]] = []
        self._event_lock = asyncio.Lock()

    # -- requests --------------------------------------------------------------------

    async def request(self, command: str) -> str:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(self.request_socket)), self.request_timeout
            )
        except (TimeoutError, OSError) as e:
            raise HyprlandError(f"cannot connect to Hyprland IPC: {e}") from e
        try:
            writer.write(command.encode("utf-8"))
            await writer.drain()
            data = await asyncio.wait_for(reader.read(), self.request_timeout)
        except TimeoutError as e:
            raise HyprlandError(f"Hyprland IPC timed out on: {command[:80]}") from e
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        return data.decode("utf-8", "replace")

    async def request_json(self, command: str) -> Any:
        text = await self.request("j/" + command)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise HyprlandError(f"non-JSON reply to {command!r}: {text[:200]!r}") from e

    async def uses_lua_parser(self) -> bool:
        """Hyprland >= 0.55 with a Lua config rejects text ``dispatch``/``keyword``.

        Probed once with the harmless ``no_op`` dispatcher: the Lua parser answers
        with a Lua error mentioning ``hl.dispatch``; the classic parser answers
        ``Invalid dispatcher`` (or ``ok`` on versions that know ``no_op``).
        """
        if self._lua_parser is None:
            reply = await self.request("dispatch no_op")
            self._lua_parser = "hl.dispatch" in reply
        return self._lua_parser

    async def dispatch(self, dispatcher: str, args: str = "") -> None:
        """Classic text dispatch. Callers wanting parser independence use
        :meth:`HyprlandBackend._dsp`, which routes to :meth:`dispatch_lua` when needed."""
        cmd = f"dispatch {dispatcher} {args}".rstrip()
        reply = (await self.request(cmd)).strip()
        if reply != "ok":
            raise HyprlandError(f"{cmd!r} failed: {reply}")

    async def lua(self, code: str) -> str:
        """Run Lua via the ``repl`` command and return its printed result."""
        reply = (await self.request("repl " + code)).strip()
        if reply.startswith("error"):
            raise HyprlandError(f"lua failed: {reply[:300]}")
        return reply

    async def dispatch_lua(self, dispatcher_expr: str) -> None:
        """Execute a ``hl.dsp.*`` dispatcher expression and check ``.ok``."""
        reply = await self.lua(
            f"local r = hl.dispatch({dispatcher_expr}) return tostring(r and r.ok)"
        )
        if reply != "true":
            raise HyprlandError(f"dispatch {dispatcher_expr!r} failed: {reply[:200]}")

    async def keyword(self, name: str, value: str) -> None:
        reply = (await self.request(f"keyword {name} {value}")).strip()
        if reply != "ok":
            raise HyprlandError(f"keyword {name} failed: {reply}")

    async def batch(self, commands: list[str]) -> str:
        return await self.request("[[BATCH]]" + ";".join(commands))

    # -- events -----------------------------------------------------------------------

    async def _pump(self) -> None:
        backoff = 0.2
        while True:
            try:
                reader, writer = await asyncio.open_unix_connection(str(self.event_socket))
            except OSError:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 5.0)
                continue
            backoff = 0.2
            try:
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", "replace").rstrip("\n")
                    name, sep, data = text.partition(">>")
                    if not sep:
                        continue
                    ev = HyprEvent(
                        name=name, data=data, ts=time.monotonic(), fields=data.split(",")
                    )
                    for q in list(self._subscribers):
                        with contextlib.suppress(asyncio.QueueFull):
                            q.put_nowait(ev)
            finally:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()

    async def _ensure_pump(self) -> None:
        async with self._event_lock:
            if self._event_task is None or self._event_task.done():
                self._event_task = asyncio.create_task(self._pump(), name="hyprland-events")

    @contextlib.asynccontextmanager
    async def subscribe(self, maxsize: int = 1000) -> AsyncIterator[asyncio.Queue[HyprEvent]]:
        await self._ensure_pump()
        q: asyncio.Queue[HyprEvent] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.append(q)
        try:
            yield q
        finally:
            with contextlib.suppress(ValueError):
                self._subscribers.remove(q)

    async def events(self) -> AsyncIterator[HyprEvent]:
        async with self.subscribe() as q:
            while True:
                yield await q.get()

    async def watch(self, predicate: Any) -> EventWatch:
        """Start watching *before* acting, so the event cannot be missed.

        Usage::

            w = await ipc.watch(lambda ev: ev.name == "openwindow")
            await backend.launch("kitty")
            ev = await w.wait(5.0)
        """
        await self._ensure_pump()
        q: asyncio.Queue[HyprEvent] = asyncio.Queue(maxsize=1000)
        self._subscribers.append(q)
        return EventWatch(self, q, predicate)

    def _unsubscribe(self, q: asyncio.Queue[HyprEvent]) -> None:
        with contextlib.suppress(ValueError):
            self._subscribers.remove(q)

    async def wait_for(self, predicate: Any, timeout: float) -> HyprEvent | None:
        """Wait for the first event satisfying ``predicate(ev)``; None on timeout."""
        deadline = time.monotonic() + timeout
        async with self.subscribe() as q:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                try:
                    ev = await asyncio.wait_for(q.get(), remaining)
                except TimeoutError:
                    return None
                if predicate(ev):
                    return ev

    async def aclose(self) -> None:
        if self._event_task is not None:
            self._event_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._event_task
            self._event_task = None
