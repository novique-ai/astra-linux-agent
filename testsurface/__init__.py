"""Deterministic local GUI benchmark surface."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from testsurface.server import TestSurfaceServer as TestSurfaceServer
    from testsurface.server import serve as serve
    from testsurface.tasks import TASKS as TASKS
    from testsurface.tasks import Task as Task

__all__ = ["TASKS", "Task", "TestSurfaceServer", "serve"]


def __getattr__(name: str) -> object:
    if name == "TestSurfaceServer":
        from testsurface.server import TestSurfaceServer

        return TestSurfaceServer
    if name == "serve":
        from testsurface.server import serve

        return serve
    if name == "TASKS":
        from testsurface.tasks import TASKS

        return TASKS
    if name == "Task":
        from testsurface.tasks import Task

        return Task
    raise AttributeError(name)
