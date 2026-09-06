"""Wire-level Wayland client (synchronous, single-threaded).

Wire format recap (little-endian on x86):

    header  = u32 object_id | u16 opcode | u16 size (bytes incl. header)
    int/uint = 4 bytes; fixed = 24.8 signed; string = u32 len (incl. NUL)
    + bytes padded to 4; object/new_id = u32; fd = *not in the body* — sent
    as SCM_RIGHTS ancillary data on the same sendmsg().

Interfaces are described by tiny tables in this module rather than by
parsing protocol XML at runtime, which keeps the client small and makes the
subset we rely on explicit.
"""

from __future__ import annotations

import contextlib
import os
import socket
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class WaylandError(RuntimeError):
    """Connection-level failure (no socket, disconnected, timeout)."""


class WaylandProtocolError(WaylandError):
    """The compositor sent ``wl_display.error`` for one of our objects."""

    def __init__(self, object_id: int, code: int, message: str) -> None:
        super().__init__(f"wl_display.error on object {object_id} code {code}: {message}")
        self.object_id = object_id
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Global:
    name: int
    interface: str
    version: int


@dataclass(slots=True)
class OutputInfo:
    """What we learn about a ``wl_output`` from its events."""

    object_id: int
    global_name: int
    connector: str | None = None
    description: str | None = None
    x: int = 0
    y: int = 0
    scale: int = 1
    transform: int = 0
    mode_width: int = 0
    mode_height: int = 0
    done: bool = False


# ----------------------------------------------------------------------------
# argument packing
# ----------------------------------------------------------------------------


def pack_uint(v: int) -> bytes:
    return struct.pack("<I", v & 0xFFFFFFFF)


def pack_int(v: int) -> bytes:
    return struct.pack("<i", v)


def pack_fixed(v: float) -> bytes:
    """Wayland ``fixed`` is 24.8 two's complement."""
    return struct.pack("<i", round(v * 256.0))


def pack_string(s: str) -> bytes:
    b = s.encode("utf-8") + b"\0"
    return struct.pack("<I", len(b)) + b + b"\0" * ((-len(b)) % 4)


def unpack_string(body: bytes, off: int) -> tuple[str, int]:
    (n,) = struct.unpack_from("<I", body, off)
    s = body[off + 4 : off + 4 + n - 1].decode("utf-8", "replace")
    return s, off + 4 + ((n + 3) // 4) * 4


# ----------------------------------------------------------------------------
# the client
# ----------------------------------------------------------------------------


class WaylandClient:
    """Connect to the compositor and drive the objects we care about.

    Usage::

        with WaylandClient.connect() as wl:
            wl.roundtrip()
            ptr = VirtualPointer.create(wl, output=wl.output_by_connector("DP-1"))
    """

    DISPLAY_ID = 1

    def __init__(self, sock: socket.socket, path: str) -> None:
        self._sock = sock
        self.path = path
        self._next_id = 2
        self._rx = b""
        self._pending_fds: list[int] = []
        self.globals: dict[int, Global] = {}
        self._handlers: dict[int, Callable[[int, bytes], None]] = {}
        self._registry_id: int | None = None
        self._seat_id: int | None = None
        self.seat_name: str | None = None
        self.seat_capabilities: int = 0
        self.outputs: dict[int, OutputInfo] = {}  # keyed by object id
        self._sync_done: set[int] = set()
        self._closed = False
        self.on_global_added: list[Callable[[Global], None]] = []
        self.on_global_removed: list[Callable[[int], None]] = []

    # -- lifecycle ----------------------------------------------------------

    @classmethod
    def connect(cls, display: str | None = None, *, timeout: float = 5.0) -> WaylandClient:
        rt = os.environ.get("XDG_RUNTIME_DIR")
        disp = display or os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
        if disp.startswith("/"):
            path = disp
        else:
            if not rt:
                raise WaylandError("XDG_RUNTIME_DIR is not set; cannot locate the Wayland socket")
            path = os.path.join(rt, disp)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(path)
        except OSError as e:
            s.close()
            raise WaylandError(f"cannot connect to Wayland socket {path}: {e}") from e
        c = cls(s, path)
        c._handlers[cls.DISPLAY_ID] = c._on_display_event
        c._bootstrap()
        return c

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            with contextlib.suppress(OSError):
                self._sock.close()

    def __enter__(self) -> WaylandClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- object ids -----------------------------------------------------------

    def new_id(self) -> int:
        i = self._next_id
        self._next_id += 1
        return i

    def register(self, object_id: int, handler: Callable[[int, bytes], None]) -> None:
        self._handlers[object_id] = handler

    def unregister(self, object_id: int) -> None:
        self._handlers.pop(object_id, None)

    # -- sending --------------------------------------------------------------

    def send(
        self, object_id: int, opcode: int, payload: bytes = b"", fds: list[int] | None = None
    ) -> None:
        if self._closed:
            raise WaylandError("connection closed")
        size = 8 + len(payload)
        msg = struct.pack("<IHH", object_id, opcode, size) + payload
        try:
            if fds:
                socket.send_fds(self._sock, [msg], fds)
            else:
                self._sock.sendall(msg)
        except OSError as e:
            raise WaylandError(f"send failed: {e}") from e

    # -- receiving ------------------------------------------------------------

    def _recv_some(self, timeout: float) -> bool:
        self._sock.settimeout(timeout)
        try:
            data, fds, _flags, _addr = socket.recv_fds(self._sock, 65536, 16)
        except TimeoutError:
            return False
        except OSError as e:
            raise WaylandError(f"recv failed: {e}") from e
        if not data:
            raise WaylandError("compositor closed the connection")
        self._rx += data
        self._pending_fds.extend(fds)
        return True

    def _dispatch_buffered(self) -> int:
        n = 0
        while len(self._rx) >= 8:
            oid, op, size = struct.unpack_from("<IHH", self._rx, 0)
            if len(self._rx) < size:
                break
            body = self._rx[8:size]
            self._rx = self._rx[size:]
            h = self._handlers.get(oid)
            if h is not None:
                h(op, body)
            n += 1
        return n

    def dispatch(self, timeout: float = 0.0) -> int:
        """Read whatever is available (waiting up to ``timeout``) and dispatch."""
        self._recv_some(timeout)
        return self._dispatch_buffered()

    def roundtrip(self, timeout: float = 5.0) -> None:
        """``wl_display.sync`` and block until the compositor answers."""
        cb = self.new_id()
        self._handlers[cb] = lambda op, body: self._sync_done.add(cb)
        self.send(self.DISPLAY_ID, 0, pack_uint(cb))
        deadline = time.monotonic() + timeout
        while cb not in self._sync_done:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WaylandError("roundtrip timed out")
            self._recv_some(min(remaining, 0.25))
            self._dispatch_buffered()
        self._sync_done.discard(cb)
        self._handlers.pop(cb, None)

    # -- core objects -----------------------------------------------------------

    def _bootstrap(self) -> None:
        self._registry_id = self.new_id()
        self._handlers[self._registry_id] = self._on_registry_event
        self.send(self.DISPLAY_ID, 1, pack_uint(self._registry_id))  # get_registry
        self.roundtrip()
        # Bind the seat and every output now; their events arrive on the next roundtrip.
        seat = self.find_global("wl_seat")
        if seat is not None:
            self._seat_id = self.bind(seat, min(seat.version, 7), self._on_seat_event)
        for g in list(self.globals.values()):
            if g.interface == "wl_output":
                self._bind_output(g)
        self.roundtrip()

    def _on_display_event(self, op: int, body: bytes) -> None:
        if op == 0:  # error(object_id, code, message)
            oid, code = struct.unpack_from("<II", body, 0)
            msg, _ = unpack_string(body, 8)
            raise WaylandProtocolError(oid, code, msg)
        # op 1: delete_id — nothing to do for our usage.

    def _on_registry_event(self, op: int, body: bytes) -> None:
        if op == 0:  # global(name, interface, version)
            (name,) = struct.unpack_from("<I", body, 0)
            iface, off = unpack_string(body, 4)
            (ver,) = struct.unpack_from("<I", body, off)
            g = Global(name, iface, ver)
            self.globals[name] = g
            if (
                iface == "wl_output"
                and self._registry_id is not None
                and any(o.global_name == name for o in self.outputs.values()) is False
                and self._seat_id is not None
            ):
                # Hot-plugged output (e.g. a headless one created after connect).
                self._bind_output(g)
            for added_cb in self.on_global_added:
                added_cb(g)
        elif op == 1:  # global_remove(name)
            (name,) = struct.unpack_from("<I", body, 0)
            self.globals.pop(name, None)
            for oid, o in list(self.outputs.items()):
                if o.global_name == name:
                    self.outputs.pop(oid, None)
                    self._handlers.pop(oid, None)
            for removed_cb in self.on_global_removed:
                removed_cb(name)

    def find_global(self, interface: str) -> Global | None:
        for g in self.globals.values():
            if g.interface == interface:
                return g
        return None

    def bind(
        self, g: Global, version: int, handler: Callable[[int, bytes], None] | None = None
    ) -> int:
        if self._registry_id is None:
            raise WaylandError("registry not initialised")
        oid = self.new_id()
        if handler is not None:
            self._handlers[oid] = handler
        self.send(
            self._registry_id,
            0,
            pack_uint(g.name) + pack_string(g.interface) + pack_uint(version) + pack_uint(oid),
        )
        return oid

    @property
    def seat_id(self) -> int | None:
        return self._seat_id

    def _on_seat_event(self, op: int, body: bytes) -> None:
        if op == 0:
            (self.seat_capabilities,) = struct.unpack_from("<I", body, 0)
        elif op == 1:
            self.seat_name, _ = unpack_string(body, 0)

    # -- outputs -----------------------------------------------------------------

    def _bind_output(self, g: Global) -> int:
        ver = min(g.version, 4)  # v4 gives us name/description
        oid = self.bind(g, ver)
        info = OutputInfo(object_id=oid, global_name=g.name)
        self.outputs[oid] = info

        def _handler(op: int, body: bytes, _o: OutputInfo = info) -> None:
            self._on_output_event(_o, op, body)

        self._handlers[oid] = _handler
        return oid

    @staticmethod
    def _on_output_event(o: OutputInfo, op: int, body: bytes) -> None:
        if op == 0:  # geometry
            o.x, o.y = struct.unpack_from("<ii", body, 0)
            # x, y, phys_w, phys_h, subpixel, make, model, transform
            off = 20
            _, off = unpack_string(body, off)
            _, off = unpack_string(body, off)
            (o.transform,) = struct.unpack_from("<i", body, off)
        elif op == 1:  # mode(flags, width, height, refresh)
            flags, w, h = struct.unpack_from("<Iii", body, 0)
            if flags & 1:  # current
                o.mode_width, o.mode_height = w, h
        elif op == 2:
            o.done = True
        elif op == 3:
            (o.scale,) = struct.unpack_from("<i", body, 0)
        elif op == 4:
            o.connector, _ = unpack_string(body, 0)
        elif op == 5:
            o.description, _ = unpack_string(body, 0)

    def output_by_connector(self, connector: str) -> OutputInfo | None:
        for o in self.outputs.values():
            if o.connector == connector:
                return o
        return None

    def refresh_outputs(self, timeout: float = 2.0) -> None:
        """Pick up outputs added since connect (headless outputs, hot-plug)."""
        self.roundtrip(timeout)
        self.roundtrip(timeout)


@dataclass(slots=True)
class _Unused:  # keeps `field` import meaningful for future extension without lint noise
    _: dict[str, Any] = field(default_factory=dict)
