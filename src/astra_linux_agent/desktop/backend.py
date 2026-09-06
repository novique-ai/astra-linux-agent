"""The compositor seam.

Everything above this module talks to a :class:`CompositorBackend`; only
``desktop/hyprland`` (and future ``desktop/kwin``, ``desktop/gnome``,
``desktop/x11`` packages) implements it.  Methods are async because the
Hyprland implementation multiplexes an event socket alongside requests.
"""

from __future__ import annotations

import abc
import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any

from ..geometry import Point
from .model import CursorState, Monitor, SessionState, Window, Workspace


@dataclass(frozen=True, slots=True)
class DesktopEvent:
    """A compositor event, normalised loosely.

    ``kind`` is a backend-agnostic name where one exists (``window_opened``,
    ``window_closed``, ``window_focused``, ``window_title``, ``workspace``,
    ``monitor_added``, ``monitor_removed``, ``fullscreen``, ``config_reloaded``)
    and the backend's own event name otherwise.  ``fields`` holds the parsed
    payload; ``raw`` the original line for debugging.
    """

    kind: str
    fields: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    ts: float = 0.0


class CompositorError(RuntimeError):
    """The compositor rejected a request or is unreachable."""


class WindowNotFound(CompositorError):
    pass


class CompositorBackend(abc.ABC):
    name: str = "abstract"

    # -- observation -------------------------------------------------------------
    @abc.abstractmethod
    async def monitors(self, *, include_disabled: bool = False) -> list[Monitor]: ...

    @abc.abstractmethod
    async def windows(self) -> list[Window]: ...

    @abc.abstractmethod
    async def workspaces(self) -> list[Workspace]: ...

    @abc.abstractmethod
    async def active_window(self) -> Window | None: ...

    @abc.abstractmethod
    async def active_workspace(self) -> Workspace | None: ...

    @abc.abstractmethod
    async def cursor(self) -> CursorState: ...

    @abc.abstractmethod
    async def session(self) -> SessionState: ...

    @abc.abstractmethod
    async def version(self) -> str: ...

    # -- window control ----------------------------------------------------------
    @abc.abstractmethod
    async def focus_window(self, handle: str) -> None: ...

    @abc.abstractmethod
    async def close_window(self, handle: str) -> None: ...

    @abc.abstractmethod
    async def move_window(self, handle: str, to: Point) -> None: ...

    @abc.abstractmethod
    async def resize_window(self, handle: str, width: int, height: int) -> None: ...

    @abc.abstractmethod
    async def set_floating(self, handle: str, floating: bool) -> None: ...

    @abc.abstractmethod
    async def move_window_to_workspace(self, handle: str, workspace: int | str) -> None: ...

    # -- workspaces / launching --------------------------------------------------
    @abc.abstractmethod
    async def switch_workspace(self, workspace: int | str) -> None: ...

    @abc.abstractmethod
    async def launch(
        self, command: str, *, workspace: int | str | None = None, silent: bool = True
    ) -> None: ...

    @abc.abstractmethod
    async def move_cursor(self, to: Point) -> None: ...

    # -- outputs -------------------------------------------------------------------
    @abc.abstractmethod
    async def create_virtual_output(
        self,
        name: str,
        width: int,
        height: int,
        *,
        scale: float = 1.0,
        position: Point | None = None,
    ) -> Monitor: ...

    @abc.abstractmethod
    async def remove_virtual_output(self, name: str) -> None: ...

    # -- events ----------------------------------------------------------------------
    @abc.abstractmethod
    def events(self) -> AsyncIterator[DesktopEvent]: ...

    @abc.abstractmethod
    def subscribe(self) -> AbstractAsyncContextManager[asyncio.Queue[DesktopEvent]]:
        """A cancel-safe event queue (``asyncio.wait_for(q.get(), t)`` is fine)."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        pass
