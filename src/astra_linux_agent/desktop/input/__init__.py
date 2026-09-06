"""Input backends: pluggable ways to move the pointer and type."""

from .backend import InputBackend, InputCapabilities, InputError
from .wayland_backend import WaylandInputBackend
from .wtype_backend import WtypeBackend
from .ydotool_backend import YdotoolBackend

__all__ = [
    "InputBackend",
    "InputCapabilities",
    "InputError",
    "WaylandInputBackend",
    "WtypeBackend",
    "YdotoolBackend",
]
