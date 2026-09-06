"""Emergency-stop and human-takeover coordination."""

from __future__ import annotations

import asyncio
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path


class EmergencyStopped(Exception):
    """Raised when execution is attempted while an emergency stop is active."""


def _runtime_flag(name: str) -> Path:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        base = Path(runtime_dir)
    else:
        uid = os.getuid() if hasattr(os, "getuid") else "user"
        base = Path(tempfile.gettempdir()) / f"astra-linux-agent-{uid}"
    return base / "astra-linux-agent" / name


class KillSwitch:
    """A panic button visible both in-process and through the filesystem."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else _runtime_flag("STOP")
        self.reason: str | None = None
        self._engaged = False
        self._released = asyncio.Event()
        self._released.set()

    def engage(self, reason: str) -> None:
        self.reason = reason
        self._engaged = True
        self._released.clear()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(reason, encoding="utf-8")

    def release(self) -> None:
        self._engaged = False
        self.reason = None
        self.path.unlink(missing_ok=True)
        self._released.set()

    @property
    def is_engaged(self) -> bool:
        return self._engaged or self.path.exists()

    def check(self) -> None:
        if self.is_engaged:
            raise EmergencyStopped(self.reason or "emergency stop is engaged")

    async def wait_released(self) -> None:
        while self.is_engaged:
            if self._engaged:
                await self._released.wait()
            else:
                await asyncio.sleep(0.1)


class HumanTakeover(KillSwitch):
    """Pause automation after human input; optionally release after quiet time."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        auto_release_after: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(path if path is not None else _runtime_flag("HUMAN_TAKEOVER"))
        self.auto_release_after = auto_release_after
        self._clock = clock
        self.last_human_input: float | None = None
        self.last_human_input_kind: str | None = None

    def note_human_input(self, kind: str) -> None:
        self.last_human_input = self._clock()
        self.last_human_input_kind = kind
        self.engage(f"human input: {kind}")

    def _auto_release_if_quiet(self) -> None:
        if (
            self._engaged
            and self.auto_release_after is not None
            and self.last_human_input is not None
            and self._clock() - self.last_human_input >= self.auto_release_after
        ):
            self.release()

    @property
    def is_engaged(self) -> bool:
        self._auto_release_if_quiet()
        return super().is_engaged

    def check(self) -> None:
        if self.is_engaged:
            raise EmergencyStopped(self.reason or "human takeover is engaged")
