"""Coordinate mapping between model/image space and compositor logical space.

This module is the *only* place in the project allowed to apply a scale
factor or a monitor origin.  Every click, drag, scroll and move funnels
through :class:`CoordinateMapper`, so a fractional-scaling or
negative-origin bug can only ever live here — and is covered by the unit
tests in ``tests/unit/test_coordinates.py``.

The mapping chain, in order
---------------------------

1. **transmitted → image.**  A frame may be downscaled before it is handed to
   the model (to respect a token/pixel budget).  ``transmit_scale`` is
   transmitted-pixels per captured-pixel; dividing undoes it.

2. **image → logical offset.**  ``capture_scale`` is image-pixels per logical
   unit.  For a Hyprland monitor at ``scale = 1.6`` captured by ``grim`` with
   no ``-s`` flag, ``capture_scale == 1.6``; with ``grim -s 1`` it is ``1.0``.

3. **logical offset → global logical.**  Add ``source_rect.origin``.  Monitor
   origins are frequently non-zero and may be negative in multi-head layouts.

Images are required to be in *display orientation* — that is, any output
transform (rotation/flip) has already been applied by the capture backend.
``grim`` and ``wlr-screencopy`` both satisfy this.  ``CaptureFrame.transform``
is retained for observability and for asserting that assumption.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...geometry import Point, Rect, transform_is_rotated
from ..model import CaptureFrame, Monitor


class UnmappedPointError(ValueError):
    """Raised when a point cannot be resolved to any output."""


@dataclass(frozen=True, slots=True)
class PointerTarget:
    """An absolute-motion request resolved onto one specific output.

    ``zwlr_virtual_pointer_v1.motion_absolute`` takes an integer coordinate
    plus an extent; the compositor maps ``x / x_extent`` linearly across the
    output.  ``x``/``y`` are expressed in ``POINTER_SUBSTEPS`` sub-pixels of
    monitor-relative logical units, aimed at the pixel centre; ``global_point``
    is the whole logical pixel the cursor will land on.
    """

    monitor: Monitor
    x: int
    y: int
    x_extent: int
    y_extent: int
    global_point: Point


class CoordinateMapper:
    """Maps between transmitted-image space and global logical space."""

    POINTER_SUBSTEPS = 64
    """Sub-pixel resolution of absolute pointer targets (see resolve_pointer_target)."""

    def __init__(self, monitors: list[Monitor]) -> None:
        self._monitors = list(monitors)

    @property
    def monitors(self) -> list[Monitor]:
        return list(self._monitors)

    def with_monitors(self, monitors: list[Monitor]) -> CoordinateMapper:
        return CoordinateMapper(monitors)

    # ------------------------------------------------------------------
    # image  <->  logical
    # ------------------------------------------------------------------

    def image_to_logical(self, x: float, y: float, frame: CaptureFrame) -> Point:
        """Convert a point the model saw into global logical coordinates."""
        self._assert_display_orientation(frame)
        ts = frame.transmit_scale
        cs = frame.capture_scale
        if ts <= 0 or cs <= 0:
            raise ValueError(f"invalid scales: transmit={ts} capture={cs}")
        img_x = x / ts
        img_y = y / ts
        return Point(
            frame.source_rect.x + img_x / cs,
            frame.source_rect.y + img_y / cs,
        )

    def logical_to_image(self, p: Point, frame: CaptureFrame) -> Point:
        """Inverse of :meth:`image_to_logical`."""
        self._assert_display_orientation(frame)
        off_x = (p.x - frame.source_rect.x) * frame.capture_scale
        off_y = (p.y - frame.source_rect.y) * frame.capture_scale
        return Point(off_x * frame.transmit_scale, off_y * frame.transmit_scale)

    @staticmethod
    def _assert_display_orientation(frame: CaptureFrame) -> None:
        """Sanity-check that image dimensions agree with the declared mapping."""
        expect_w = frame.source_rect.width * frame.capture_scale
        expect_h = frame.source_rect.height * frame.capture_scale
        # Allow a pixel of slack for rounding of fractional-scale captures.
        if abs(expect_w - frame.image_width) > 2 or abs(expect_h - frame.image_height) > 2:
            raise ValueError(
                "capture frame is inconsistent: "
                f"source_rect={frame.source_rect} * capture_scale={frame.capture_scale} "
                f"implies {expect_w:.1f}x{expect_h:.1f} but image is "
                f"{frame.image_width}x{frame.image_height}. A rotated output must be "
                "captured in display orientation."
            )

    # ------------------------------------------------------------------
    # monitor resolution
    # ------------------------------------------------------------------

    def monitor_for_point(self, p: Point) -> Monitor | None:
        for m in self._monitors:
            if m.disabled:
                continue
            if m.logical.contains(p):
                return m
        return None

    def monitor_by_name(self, name: str) -> Monitor | None:
        for m in self._monitors:
            if m.name == name:
                return m
        return None

    def nearest_monitor(self, p: Point) -> Monitor | None:
        """The enabled monitor whose rect is closest to ``p``."""
        best: Monitor | None = None
        best_d = float("inf")
        for m in self._monitors:
            if m.disabled:
                continue
            d = m.logical.clamp(p).distance_to(p)
            if d < best_d:
                best, best_d = m, d
        return best

    def layout_bounds(self) -> Rect:
        """The bounding box of every enabled output."""
        active = [m for m in self._monitors if not m.disabled]
        if not active:
            return Rect(0, 0, 0, 0)
        left = min(m.logical.left for m in active)
        top = min(m.logical.top for m in active)
        right = max(m.logical.right for m in active)
        bottom = max(m.logical.bottom for m in active)
        return Rect(left, top, right - left, bottom - top)

    # ------------------------------------------------------------------
    # logical -> input backend
    # ------------------------------------------------------------------

    def resolve_pointer_target(self, p: Point, *, clamp: bool = True) -> PointerTarget:
        """Resolve a global logical point onto one output for absolute motion."""
        monitor = self.monitor_for_point(p)
        if monitor is None:
            if not clamp:
                raise UnmappedPointError(f"point {p} lies on no enabled output")
            monitor = self.nearest_monitor(p)
            if monitor is None:
                raise UnmappedPointError("no enabled outputs available")
            p = monitor.logical.clamp(p)

        w = max(1, round(monitor.logical.width))
        h = max(1, round(monitor.logical.height))
        ix = min(max(round(p.x - monitor.logical.x), 0), w - 1)
        iy = min(max(round(p.y - monitor.logical.y), 0), h - 1)

        # The compositor computes ``x / x_extent * width`` in floating point and
        # truncates.  Sending the raw pixel index occasionally lands one pixel
        # short (241/1440*1440 -> 240.999…).  Aim at the pixel *centre* with a
        # finer extent instead: (ix*K + K/2) / (w*K) * w == ix + 0.5, which
        # always truncates to ix.
        k = self.POINTER_SUBSTEPS
        return PointerTarget(
            monitor=monitor,
            x=ix * k + k // 2,
            y=iy * k + k // 2,
            x_extent=w * k,
            y_extent=h * k,
            global_point=Point(monitor.logical.x + ix, monitor.logical.y + iy),
        )

    # ------------------------------------------------------------------
    # capture planning
    # ------------------------------------------------------------------

    @staticmethod
    def plan_transmit_scale(
        image_width: int, image_height: int, max_dimension: int | None
    ) -> float:
        """Downscale factor so neither dimension exceeds ``max_dimension``."""
        if not max_dimension or max_dimension <= 0:
            return 1.0
        longest = max(image_width, image_height)
        if longest <= max_dimension:
            return 1.0
        return max_dimension / float(longest)

    @staticmethod
    def native_capture_scale(monitor: Monitor) -> float:
        """The scale that reproduces the monitor's native pixel grid."""
        if transform_is_rotated(monitor.transform):
            # Logical size has the axes swapped relative to the mode.
            return monitor.pixel_height / monitor.logical.width
        return monitor.scale
