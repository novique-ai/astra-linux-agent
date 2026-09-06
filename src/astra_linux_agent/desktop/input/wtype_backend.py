"""Keyboard-only fallback using the ``wtype`` binary (virtual-keyboard protocol)."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Sequence

from ...geometry import Point
from ..wayland.keymap import keysym_for_name
from .backend import InputBackend, InputCapabilities, InputError, MapperProvider

_WTYPE_MODS = {
    "Control_L": "ctrl",
    "Control_R": "ctrl",
    "Shift_L": "shift",
    "Shift_R": "shift",
    "Alt_L": "alt",
    "Alt_R": "alt",
    "Super_L": "logo",
    "Super_R": "logo",
    "ISO_Level3_Shift": "altgr",
}


class WtypeBackend(InputBackend):
    name = "wtype"
    capabilities = InputCapabilities(
        pointer=False,
        keyboard=True,
        absolute_pointer=False,
        per_output_binding=False,
        unicode_text=True,
        privileged=False,
    )

    def __init__(self, mapper_provider: MapperProvider, binary: str | None = None) -> None:
        super().__init__(mapper_provider)
        found = binary or shutil.which("wtype")
        if not found:
            raise InputError("wtype not found on PATH")
        self.binary: str = found

    async def _run(self, args: list[str]) -> None:
        proc = await asyncio.create_subprocess_exec(
            self.binary, *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, err = await asyncio.wait_for(proc.communicate(), 10.0)
        if proc.returncode != 0:
            raise InputError(f"wtype failed: {err.decode(errors='replace').strip()[:200]}")

    async def type_text(self, text: str) -> None:
        await self._run(["-d", "2", "--", text])

    async def key_combo(self, keys: Sequence[str]) -> None:
        keysyms = [keysym_for_name(k) for k in keys]
        mods = [_WTYPE_MODS[k] for k in keysyms if k in _WTYPE_MODS]
        plain = [k for k in keysyms if k not in _WTYPE_MODS]
        args: list[str] = []
        for m in mods:
            args += ["-M", m]
        for k in plain:
            args += ["-k", k]
        for m in reversed(mods):
            args += ["-m", m]
        await self._run(args)

    async def move(self, p: Point) -> Point:
        raise InputError("wtype has no pointer support")

    async def click(self, p: Point, *, button: str = "left", count: int = 1) -> Point:
        raise InputError("wtype has no pointer support")

    async def press(self, p: Point, *, button: str = "left") -> Point:
        raise InputError("wtype has no pointer support")

    async def release(self, *, button: str = "left") -> None:
        raise InputError("wtype has no pointer support")

    async def drag(
        self, path: Sequence[Point], *, button: str = "left", steps_per_segment: int = 8
    ) -> None:
        raise InputError("wtype has no pointer support")

    async def scroll(self, p: Point, *, dx: int = 0, dy: int = 0) -> Point:
        raise InputError("wtype has no pointer support")
