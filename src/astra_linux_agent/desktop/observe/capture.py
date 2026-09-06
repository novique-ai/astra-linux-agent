"""Screenshot backends.

``grim`` is the default: it speaks ``wlr-screencopy`` / ``ext-image-copy-capture``
and is available on every wlroots-derived compositor.  Verified semantics
(Hyprland 0.56.2):

* ``-o <name>`` captures one output at its native pixel size
  (``logical * scale``).
* ``-s <factor>`` sets image pixels per *logical* unit — ``-s 1`` gives an
  image the size of the logical rectangle, so downscaling for the model is
  done by the compositor rather than by us.
* ``-g "<x>,<y> <w>x<h>"`` is in **global logical** coordinates.
"""

from __future__ import annotations

import abc
import asyncio
import shutil
import struct
import time

from ...geometry import Rect
from ..model import CaptureFrame, Monitor, Window


class CaptureError(RuntimeError):
    pass


def png_dimensions(png: bytes) -> tuple[int, int]:
    if len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n":
        raise CaptureError("not a PNG image")
    w, h = struct.unpack(">II", png[16:24])
    return w, h


class CaptureBackend(abc.ABC):
    name: str = "abstract"

    @abc.abstractmethod
    async def capture_monitor(
        self, monitor: Monitor, *, scale: float | None = None, cursor: bool = True
    ) -> CaptureFrame: ...

    @abc.abstractmethod
    async def capture_region(
        self, rect: Rect, *, scale: float = 1.0, cursor: bool = True
    ) -> CaptureFrame: ...

    async def capture_window(
        self, window: Window, monitor: Monitor, *, scale: float | None = None, cursor: bool = True
    ) -> CaptureFrame:
        """Default: a region capture clipped to the window's monitor."""
        clip = window.rect.intersection(monitor.logical) or window.rect
        frame = await self.capture_region(
            clip, scale=monitor.scale if scale is None else scale, cursor=cursor
        )
        return CaptureFrame(
            png=frame.png,
            image_width=frame.image_width,
            image_height=frame.image_height,
            source_rect=frame.source_rect,
            capture_scale=frame.capture_scale,
            target="window",
            monitor_name=monitor.name,
            window_handle=window.handle,
            transform=monitor.transform,
            captured_at=frame.captured_at,
        )


class GrimCapture(CaptureBackend):
    name = "grim"

    def __init__(
        self, binary: str | None = None, *, png_compression: int = 1, timeout: float = 10.0
    ) -> None:
        found = binary or shutil.which("grim")
        if not found:
            raise CaptureError(
                "grim not found on PATH; install it or configure another capture backend"
            )
        self.binary: str = found
        self.png_compression = max(0, min(9, png_compression))
        self.timeout = timeout

    async def _run(self, args: list[str]) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            self.binary, *args, "-", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), self.timeout)
        except TimeoutError as e:
            proc.kill()
            raise CaptureError("grim timed out") from e
        if proc.returncode != 0:
            raise CaptureError(
                f"grim failed ({proc.returncode}): {err.decode(errors='replace').strip()[:300]}"
            )
        return out

    def _common(self, scale: float, cursor: bool) -> list[str]:
        args = ["-t", "png", "-l", str(self.png_compression), "-s", f"{scale:g}"]
        if cursor:
            args.append("-c")
        return args

    async def capture_monitor(
        self, monitor: Monitor, *, scale: float | None = None, cursor: bool = True
    ) -> CaptureFrame:
        s = monitor.scale if scale is None else scale
        t0 = time.monotonic()
        png = await self._run(["-o", monitor.name, *self._common(s, cursor)])
        w, h = png_dimensions(png)
        return CaptureFrame(
            png=png,
            image_width=w,
            image_height=h,
            source_rect=monitor.logical,
            capture_scale=_effective_scale(monitor.logical, w, h, s),
            target="monitor",
            monitor_name=monitor.name,
            transform=monitor.transform,
            captured_at=t0,
        )

    async def capture_region(
        self, rect: Rect, *, scale: float = 1.0, cursor: bool = True
    ) -> CaptureFrame:
        x, y, w, h = rect.as_int_tuple()
        if w <= 0 or h <= 0:
            raise CaptureError(f"empty capture region {rect}")
        t0 = time.monotonic()
        png = await self._run(["-g", f"{x},{y} {w}x{h}", *self._common(scale, cursor)])
        iw, ih = png_dimensions(png)
        src = Rect(x, y, w, h)
        return CaptureFrame(
            png=png,
            image_width=iw,
            image_height=ih,
            source_rect=src,
            capture_scale=_effective_scale(src, iw, ih, scale),
            target="region",
            captured_at=t0,
        )


def _effective_scale(src: Rect, image_w: int, image_h: int, requested: float) -> float:
    """grim rounds image sizes; derive the exact scale so mapping stays lossless."""
    if src.width <= 0 or src.height <= 0:
        return requested
    sx = image_w / src.width
    sy = image_h / src.height
    if abs(sx - requested) <= 0.01 and abs(sy - requested) <= 0.01:
        return requested
    return (sx + sy) / 2.0
