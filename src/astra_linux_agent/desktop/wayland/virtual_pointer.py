"""``zwlr_virtual_pointer_v1`` — unprivileged pointer injection.

Verified on Hyprland 0.56.2: ``motion_absolute(x, y, x_extent, y_extent)``
maps linearly onto the logical box of the output the pointer is bound to
(or the focused output when unbound).  Supplying the output's logical size
as the extent therefore yields an exact 1:1 mapping from monitor-relative
logical units.  All coordinate arithmetic happens in
:mod:`astra_linux_agent.desktop.coordinates`; this class only speaks the
wire protocol.
"""

from __future__ import annotations

import time

from .client import OutputInfo, WaylandClient, WaylandError, pack_fixed, pack_int, pack_uint

IFACE_MANAGER = "zwlr_virtual_pointer_manager_v1"

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_SIDE = 0x113
BTN_EXTRA = 0x114
BTN_FORWARD = 0x115
BTN_BACK = 0x116

BUTTON_NAMES = {
    "left": BTN_LEFT,
    "right": BTN_RIGHT,
    "middle": BTN_MIDDLE,
    "wheel": BTN_MIDDLE,
    "back": BTN_BACK,
    "forward": BTN_FORWARD,
    "side": BTN_SIDE,
    "extra": BTN_EXTRA,
}

AXIS_VERTICAL = 0
AXIS_HORIZONTAL = 1
AXIS_SOURCE_WHEEL = 0

_STATE_RELEASED = 0
_STATE_PRESSED = 1

# One notch of a conventional mouse wheel, in wl_pointer axis units.
WHEEL_NOTCH_VALUE = 15.0


def _now_ms() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class VirtualPointer:
    """A virtual pointer bound to a seat and optionally a specific output."""

    def __init__(
        self, wl: WaylandClient, manager_id: int, pointer_id: int, output: OutputInfo | None
    ) -> None:
        self._wl = wl
        self._manager_id = manager_id
        self._id = pointer_id
        self.output = output
        self._destroyed = False

    @classmethod
    def create(cls, wl: WaylandClient, *, output: OutputInfo | None = None) -> VirtualPointer:
        g = wl.find_global(IFACE_MANAGER)
        if g is None:
            raise WaylandError(
                f"compositor does not advertise {IFACE_MANAGER}; virtual pointer input is unavailable"
            )
        if wl.seat_id is None:
            raise WaylandError("no wl_seat available")
        version = min(g.version, 2)
        manager_id = wl.bind(g, version)
        pointer_id = wl.new_id()
        wl.register(pointer_id, lambda op, body: None)
        if output is not None:
            if version < 2:
                raise WaylandError(f"{IFACE_MANAGER} v{version} cannot bind to a specific output")
            wl.send(
                manager_id,
                2,  # create_virtual_pointer_with_output(seat, output, id)
                pack_uint(wl.seat_id) + pack_uint(output.object_id) + pack_uint(pointer_id),
            )
        else:
            wl.send(manager_id, 0, pack_uint(wl.seat_id) + pack_uint(pointer_id))
        wl.roundtrip()
        return cls(wl, manager_id, pointer_id, output)

    # -- requests ------------------------------------------------------------------

    def motion_absolute(self, x: int, y: int, x_extent: int, y_extent: int) -> None:
        if x_extent <= 0 or y_extent <= 0:
            raise ValueError("extent must be positive")
        self._wl.send(
            self._id,
            1,
            pack_uint(_now_ms())
            + pack_uint(x)
            + pack_uint(y)
            + pack_uint(x_extent)
            + pack_uint(y_extent),
        )

    def motion_relative(self, dx: float, dy: float) -> None:
        self._wl.send(self._id, 0, pack_uint(_now_ms()) + pack_fixed(dx) + pack_fixed(dy))

    def button(self, button: int, pressed: bool) -> None:
        self._wl.send(
            self._id,
            2,
            pack_uint(_now_ms())
            + pack_uint(button)
            + pack_uint(_STATE_PRESSED if pressed else _STATE_RELEASED),
        )

    def axis_source_wheel(self) -> None:
        self._wl.send(self._id, 5, pack_uint(AXIS_SOURCE_WHEEL))

    def axis(self, axis: int, value: float) -> None:
        self._wl.send(self._id, 3, pack_uint(_now_ms()) + pack_uint(axis) + pack_fixed(value))

    def axis_discrete(self, axis: int, value: float, discrete: int) -> None:
        self._wl.send(
            self._id,
            7,
            pack_uint(_now_ms()) + pack_uint(axis) + pack_fixed(value) + pack_int(discrete),
        )

    def axis_stop(self, axis: int) -> None:
        self._wl.send(self._id, 6, pack_uint(_now_ms()) + pack_uint(axis))

    def frame(self) -> None:
        self._wl.send(self._id, 4)

    # -- convenience --------------------------------------------------------------

    def move_to(self, x: int, y: int, x_extent: int, y_extent: int) -> None:
        self.motion_absolute(x, y, x_extent, y_extent)
        self.frame()
        self._wl.roundtrip()

    def click(self, button: int = BTN_LEFT, *, count: int = 1) -> None:
        for _ in range(count):
            self.button(button, True)
            self.frame()
            self.button(button, False)
            self.frame()
        self._wl.roundtrip()

    def press(self, button: int = BTN_LEFT) -> None:
        self.button(button, True)
        self.frame()
        self._wl.roundtrip()

    def release(self, button: int = BTN_LEFT) -> None:
        self.button(button, False)
        self.frame()
        self._wl.roundtrip()

    def scroll(self, *, dx: int = 0, dy: int = 0) -> None:
        """Scroll by whole wheel notches. Positive dy scrolls down (content up)."""
        for axis, steps in ((AXIS_VERTICAL, dy), (AXIS_HORIZONTAL, dx)):
            if steps == 0:
                continue
            direction = 1 if steps > 0 else -1
            for _ in range(abs(steps)):
                self.axis_source_wheel()
                self.axis_discrete(axis, WHEEL_NOTCH_VALUE * direction, direction)
                self.axis(axis, WHEEL_NOTCH_VALUE * direction)
                self.frame()
        self._wl.roundtrip()

    def destroy(self) -> None:
        if not self._destroyed:
            self._destroyed = True
            try:
                self._wl.send(self._id, 8)
                self._wl.send(self._manager_id, 1)
            except WaylandError:
                pass
            self._wl.unregister(self._id)
