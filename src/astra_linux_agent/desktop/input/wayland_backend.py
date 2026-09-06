"""Compositor-native input via the virtual-pointer / virtual-keyboard protocols.

Unprivileged, no helper binary, no ``/dev/uinput``.  A pointer is bound to
the output the target point lies on (``create_virtual_pointer_with_output``),
so multi-monitor and headless layouts map exactly (ADR-0003).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from ...geometry import Point
from ..wayland import VirtualKeyboard, VirtualPointer, WaylandClient, WaylandError
from ..wayland.keymap import keysym_for_name
from ..wayland.virtual_pointer import BUTTON_NAMES
from .backend import InputBackend, InputCapabilities, InputError, MapperProvider, interpolate


class WaylandInputBackend(InputBackend):
    name = "wayland"
    capabilities = InputCapabilities(
        pointer=True,
        keyboard=True,
        absolute_pointer=True,
        per_output_binding=True,
        unicode_text=True,
        privileged=False,
    )

    def __init__(
        self, mapper_provider: MapperProvider, *, display: str | None = None, key_delay_ms: int = 2
    ) -> None:
        super().__init__(mapper_provider)
        self._display = display
        self._wl: WaylandClient | None = None
        self._kb: VirtualKeyboard | None = None
        self._pointers: dict[str, VirtualPointer] = {}
        self._lock = asyncio.Lock()
        self._key_delay = key_delay_ms / 1000.0
        self._pressed_button: int | None = None

    # -- connection -----------------------------------------------------------------

    def _client(self) -> WaylandClient:
        if self._wl is None:
            try:
                self._wl = WaylandClient.connect(self._display)
            except WaylandError as e:
                raise InputError(str(e)) from e
        return self._wl

    def _keyboard(self) -> VirtualKeyboard:
        if self._kb is None:
            try:
                self._kb = VirtualKeyboard.create(self._client())
            except WaylandError as e:
                raise InputError(str(e)) from e
            self._kb.key_delay_s = self._key_delay
        return self._kb

    def _pointer_for(self, output_name: str) -> VirtualPointer:
        vp = self._pointers.get(output_name)
        if vp is not None:
            return vp
        wl = self._client()
        out = wl.output_by_connector(output_name)
        if out is None:
            wl.refresh_outputs()
            out = wl.output_by_connector(output_name)
        try:
            vp = VirtualPointer.create(
                wl, output=out
            )  # falls back to the focused output if unknown
        except WaylandError as e:
            raise InputError(str(e)) from e
        self._pointers[output_name if out is not None else "*"] = vp
        return vp

    def _resolve(self, p: Point):
        target = self.mapper.resolve_pointer_target(p)
        return target, self._pointer_for(target.monitor.name)

    # -- pointer ---------------------------------------------------------------------

    async def move(self, p: Point) -> Point:
        async with self._lock:
            target, vp = self._resolve(p)
            await asyncio.to_thread(
                vp.move_to, target.x, target.y, target.x_extent, target.y_extent
            )
            return target.global_point

    async def click(self, p: Point, *, button: str = "left", count: int = 1) -> Point:
        btn = _button(button)
        async with self._lock:
            target, vp = self._resolve(p)

            def _do() -> None:
                vp.move_to(target.x, target.y, target.x_extent, target.y_extent)
                vp.click(btn, count=count)

            await asyncio.to_thread(_do)
            return target.global_point

    async def press(self, p: Point, *, button: str = "left") -> Point:
        btn = _button(button)
        async with self._lock:
            target, vp = self._resolve(p)

            def _do() -> None:
                vp.move_to(target.x, target.y, target.x_extent, target.y_extent)
                vp.press(btn)

            await asyncio.to_thread(_do)
            self._pressed_button = btn
            return target.global_point

    async def release(self, *, button: str = "left") -> None:
        btn = _button(button)
        async with self._lock:
            vp = next(iter(self._pointers.values()), None)
            if vp is not None:
                await asyncio.to_thread(vp.release, btn)
            self._pressed_button = None

    async def drag(
        self, path: Sequence[Point], *, button: str = "left", steps_per_segment: int = 8
    ) -> None:
        if len(path) < 2:
            raise InputError("drag needs at least two points")
        btn = _button(button)
        dense = interpolate(list(path), steps_per_segment)
        async with self._lock:
            first, vp = self._resolve(dense[0])

            def _do() -> None:
                vp.move_to(first.x, first.y, first.x_extent, first.y_extent)
                vp.press(btn)
                for pt in dense[1:]:
                    t = self.mapper.resolve_pointer_target(pt)
                    # Drags must stay on one output for a single virtual pointer.
                    vp.motion_absolute(t.x, t.y, t.x_extent, t.y_extent)
                    vp.frame()
                vp._wl.roundtrip()
                vp.release(btn)

            await asyncio.to_thread(_do)

    async def scroll(self, p: Point, *, dx: int = 0, dy: int = 0) -> Point:
        async with self._lock:
            target, vp = self._resolve(p)

            def _do() -> None:
                vp.move_to(target.x, target.y, target.x_extent, target.y_extent)
                vp.scroll(dx=dx, dy=dy)

            await asyncio.to_thread(_do)
            return target.global_point

    # -- keyboard --------------------------------------------------------------------

    async def type_text(self, text: str) -> None:
        async with self._lock:
            kb = self._keyboard()
            await asyncio.to_thread(kb.type_text, text)

    async def key_combo(self, keys: Sequence[str]) -> None:
        if not keys:
            return
        keysyms = [keysym_for_name(k) for k in keys]
        async with self._lock:
            kb = self._keyboard()
            await asyncio.to_thread(kb.hotkey, keysyms)

    async def release_all(self) -> None:
        async with self._lock:
            if self._kb is not None:
                await asyncio.to_thread(self._kb.release_all)
            if self._pressed_button is not None:
                for vp in self._pointers.values():
                    await asyncio.to_thread(vp.release, self._pressed_button)
                self._pressed_button = None

    async def aclose(self) -> None:
        async with self._lock:
            for vp in self._pointers.values():
                vp.destroy()
            self._pointers.clear()
            if self._kb is not None:
                self._kb.destroy()
                self._kb = None
            if self._wl is not None:
                self._wl.close()
                self._wl = None


def _button(name: str) -> int:
    try:
        return BUTTON_NAMES[name.lower()]
    except KeyError as e:
        raise InputError(f"unknown mouse button {name!r}") from e
