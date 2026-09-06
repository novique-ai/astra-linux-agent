"""Desktop observation: pixels + structured truth, with event-driven stability."""

from .capture import CaptureBackend, CaptureError, GrimCapture, png_dimensions
from .observer import DesktopObserver, ObserveOptions
from .png import PngImage, decode_png, frame_difference

__all__ = [
    "CaptureBackend",
    "CaptureError",
    "DesktopObserver",
    "GrimCapture",
    "ObserveOptions",
    "PngImage",
    "decode_png",
    "frame_difference",
    "png_dimensions",
]
