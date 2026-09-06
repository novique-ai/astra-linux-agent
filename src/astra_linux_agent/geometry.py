"""Geometric primitives shared by every layer.

Coordinate-space vocabulary used throughout this project
--------------------------------------------------------

``logical``
    The compositor's global layout space, in *logical* units (what Wayland
    calls surface-local scale-1 coordinates).  Hyprland reports window
    positions, cursor position and monitor origins in this space, and it is
    the project's single canonical space.  Monitors may sit at arbitrary,
    including negative, origins.

``device`` / ``pixel``
    Physical pixels of a monitor.  ``device = logical * monitor.scale``.
    A 2560x1600 panel at ``scale = 1.6`` is 1600x1000 logical units.

``image``
    Pixels of a captured PNG.  ``image = logical * capture_scale`` where
    ``capture_scale`` is whatever scale the capture backend was asked for.

``transmitted``
    Pixels of the (possibly downscaled) image actually handed to the model.

Only :mod:`astra_linux_agent.desktop.coordinates` is permitted to convert
between these spaces.  Nothing else in the codebase may multiply or divide by
a scale factor.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

Transform = Literal[0, 1, 2, 3, 4, 5, 6, 7]
"""wl_output transform. 0=normal 1=90 2=180 3=270, 4..7 = flipped variants."""


@dataclass(frozen=True, slots=True)
class Point:
    x: float
    y: float

    def rounded(self) -> Point:
        return Point(float(round(self.x)), float(round(self.y)))

    def as_int(self) -> tuple[int, int]:
        return round(self.x), round(self.y)

    def __add__(self, other: Point) -> Point:
        return Point(self.x + other.x, self.y + other.y)

    def __sub__(self, other: Point) -> Point:
        return Point(self.x - other.x, self.y - other.y)

    def distance_to(self, other: Point) -> float:
        return math.hypot(self.x - other.x, self.y - other.y)


@dataclass(frozen=True, slots=True)
class Size:
    width: float
    height: float

    @property
    def area(self) -> float:
        return self.width * self.height


@dataclass(frozen=True, slots=True)
class Rect:
    """An axis-aligned rectangle. ``x``/``y`` are the top-left origin."""

    x: float
    y: float
    width: float
    height: float

    @property
    def left(self) -> float:
        return self.x

    @property
    def top(self) -> float:
        return self.y

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def origin(self) -> Point:
        return Point(self.x, self.y)

    @property
    def size(self) -> Size:
        return Size(self.width, self.height)

    @property
    def center(self) -> Point:
        return Point(self.x + self.width / 2.0, self.y + self.height / 2.0)

    @property
    def area(self) -> float:
        return self.width * self.height

    def contains(self, p: Point) -> bool:
        """Half-open containment: left/top inclusive, right/bottom exclusive."""
        return self.x <= p.x < self.right and self.y <= p.y < self.bottom

    def intersects(self, other: Rect) -> bool:
        return not (
            other.left >= self.right
            or other.right <= self.left
            or other.top >= self.bottom
            or other.bottom <= self.top
        )

    def intersection(self, other: Rect) -> Rect | None:
        if not self.intersects(other):
            return None
        x0 = max(self.left, other.left)
        y0 = max(self.top, other.top)
        x1 = min(self.right, other.right)
        y1 = min(self.bottom, other.bottom)
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def clamp(self, p: Point) -> Point:
        """Clamp a point into this rect, staying inside the half-open bounds."""
        eps = 1e-9
        return Point(
            min(max(p.x, self.left), self.right - eps),
            min(max(p.y, self.top), self.bottom - eps),
        )

    def translated(self, dx: float, dy: float) -> Rect:
        return Rect(self.x + dx, self.y + dy, self.width, self.height)

    def scaled(self, factor: float) -> Rect:
        return Rect(self.x * factor, self.y * factor, self.width * factor, self.height * factor)

    def as_int_tuple(self) -> tuple[int, int, int, int]:
        return round(self.x), round(self.y), round(self.width), round(self.height)


def transform_is_rotated(transform: int) -> bool:
    """True when the transform swaps the width and height axes."""
    return transform in (1, 3, 5, 7)


def transform_is_flipped(transform: int) -> bool:
    return transform >= 4
