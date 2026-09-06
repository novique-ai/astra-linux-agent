"""The input seam.

All coordinates given to an :class:`InputBackend` are **global logical**
points; the backend uses a :class:`CoordinateMapper` (supplied by the
observer, refreshed on every observation) to resolve them onto an output.
Key names are the model-facing vocabulary from
:mod:`astra_linux_agent.desktop.wayland.keymap` (``"ctrl"``, ``"Return"``,
``"F5"``, single characters …).
"""

from __future__ import annotations

import abc
import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ...geometry import Point
from ..coordinates import CoordinateMapper


class InputError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class InputCapabilities:
    pointer: bool
    keyboard: bool
    absolute_pointer: bool
    per_output_binding: bool
    unicode_text: bool
    privileged: bool


MapperProvider = Callable[[], CoordinateMapper]


class InputBackend(abc.ABC):
    name: str = "abstract"
    capabilities: InputCapabilities

    def __init__(self, mapper_provider: MapperProvider) -> None:
        self._mapper_provider = mapper_provider

    @property
    def mapper(self) -> CoordinateMapper:
        return self._mapper_provider()

    # -- pointer -------------------------------------------------------------------
    @abc.abstractmethod
    async def move(self, p: Point) -> Point:
        """Move to ``p``; returns the point actually targeted after clamping."""

    @abc.abstractmethod
    async def click(self, p: Point, *, button: str = "left", count: int = 1) -> Point: ...

    @abc.abstractmethod
    async def press(self, p: Point, *, button: str = "left") -> Point: ...

    @abc.abstractmethod
    async def release(self, *, button: str = "left") -> None: ...

    @abc.abstractmethod
    async def drag(
        self, path: Sequence[Point], *, button: str = "left", steps_per_segment: int = 8
    ) -> None: ...

    @abc.abstractmethod
    async def scroll(self, p: Point, *, dx: int = 0, dy: int = 0) -> Point: ...

    # -- keyboard ------------------------------------------------------------------
    @abc.abstractmethod
    async def type_text(self, text: str) -> None: ...

    @abc.abstractmethod
    async def key_combo(self, keys: Sequence[str]) -> None:
        """Press ``keys`` together (e.g. ``["ctrl", "shift", "t"]``) and release."""

    async def release_all(self) -> None:  # noqa: B027
        pass

    async def aclose(self) -> None:  # noqa: B027
        pass


def interpolate(path: Sequence[Point], steps_per_segment: int) -> list[Point]:
    """Dense points along a polyline so drags generate real motion events."""
    if not path:
        return []
    out: list[Point] = [path[0]]
    for a, b in itertools.pairwise(path):
        n = max(1, steps_per_segment)
        for i in range(1, n + 1):
            t = i / n
            out.append(Point(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t))
    return out
