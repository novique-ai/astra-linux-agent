"""``ydotool`` (uinput) backend — privileged fallback, off by default.

Requires ``ydotoold`` running and access to ``/dev/uinput`` (typically the
``input`` group).  Because uinput injects at the kernel level the compositor
cannot attribute or gate the events, and absolute positioning is expressed
against the whole layout; prefer :class:`WaylandInputBackend` (ADR-0003).
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Sequence

from ...geometry import Point
from ..wayland.keymap import keysym_for_name
from .backend import InputBackend, InputCapabilities, InputError, MapperProvider, interpolate

_BUTTONS = {"left": 0xC0, "right": 0xC1, "middle": 0xC2}  # ydotool click codes (down|up)
_KEYSYM_TO_YDO = {
    "Control_L": "ctrl",
    "Shift_L": "shift",
    "Alt_L": "alt",
    "Super_L": "super",
    "Return": "enter",
    "Escape": "esc",
    "BackSpace": "backspace",
    "Tab": "tab",
    "space": "space",
    "Delete": "delete",
    "Up": "up",
    "Down": "down",
    "Left": "left",
    "Right": "right",
    "Home": "home",
    "End": "end",
    "Prior": "pageup",
    "Next": "pagedown",
}


class YdotoolBackend(InputBackend):
    name = "ydotool"
    capabilities = InputCapabilities(
        pointer=True,
        keyboard=True,
        absolute_pointer=True,
        per_output_binding=False,
        unicode_text=False,
        privileged=True,
    )

    def __init__(self, mapper_provider: MapperProvider, binary: str | None = None) -> None:
        super().__init__(mapper_provider)
        found = binary or shutil.which("ydotool")
        if not found:
            raise InputError("ydotool not found on PATH")
        self.binary: str = found

    async def _run(self, args: list[str]) -> None:
        proc = await asyncio.create_subprocess_exec(
            self.binary, *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, err = await asyncio.wait_for(proc.communicate(), 10.0)
        if proc.returncode != 0:
            raise InputError(f"ydotool failed: {err.decode(errors='replace').strip()[:200]}")

    def _layout_point(self, p: Point) -> tuple[int, int]:
        b = self.mapper.layout_bounds()
        q = b.clamp(p)
        return round(q.x - b.x), round(q.y - b.y)

    async def move(self, p: Point) -> Point:
        x, y = self._layout_point(p)
        await self._run(["mousemove", "--absolute", "-x", str(x), "-y", str(y)])
        return p

    async def click(self, p: Point, *, button: str = "left", count: int = 1) -> Point:
        await self.move(p)
        code = _BUTTONS.get(button.lower())
        if code is None:
            raise InputError(f"unknown button {button!r}")
        await self._run(["click", "--repeat", str(count), f"0x{code:X}"])
        return p

    async def press(self, p: Point, *, button: str = "left") -> Point:
        await self.move(p)
        await self._run(["click", f"0x{(_BUTTONS[button.lower()] & 0x4F):X}"])
        return p

    async def release(self, *, button: str = "left") -> None:
        await self._run(["click", f"0x{(_BUTTONS[button.lower()] & 0x8F):X}"])

    async def drag(
        self, path: Sequence[Point], *, button: str = "left", steps_per_segment: int = 8
    ) -> None:
        dense = interpolate(list(path), steps_per_segment)
        await self.press(dense[0], button=button)
        for pt in dense[1:]:
            await self.move(pt)
        await self.release(button=button)

    async def scroll(self, p: Point, *, dx: int = 0, dy: int = 0) -> Point:
        await self.move(p)
        await self._run(["mousemove", "--wheel", "-x", str(dx), "-y", str(-dy)])
        return p

    async def type_text(self, text: str) -> None:
        await self._run(["type", "--", text])

    async def key_combo(self, keys: Sequence[str]) -> None:
        names = [_KEYSYM_TO_YDO.get(keysym_for_name(k), keysym_for_name(k).lower()) for k in keys]
        await self._run(["key", "+".join(names)])
