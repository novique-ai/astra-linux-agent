"""A minimal, dependency-free Wayland client.

Only the handful of protocol objects this project needs are implemented:
``wl_display``, ``wl_registry``, ``wl_callback``, ``wl_seat``, ``wl_output``,
``zwlr_virtual_pointer_manager_v1`` / ``zwlr_virtual_pointer_v1`` and
``zwp_virtual_keyboard_manager_v1`` / ``zwp_virtual_keyboard_v1``.  That is
enough to inject pointer and keyboard input into any wlroots-derived
compositor (Hyprland, Sway, river, …) as an ordinary unprivileged client —
no ``/dev/uinput``, no daemon, no root.

See ADR-0003 for why this exists instead of a binding library.
"""

from .client import (
    Global,
    WaylandClient,
    WaylandError,
    WaylandProtocolError,
)
from .virtual_keyboard import VirtualKeyboard
from .virtual_pointer import BTN_LEFT, BTN_MIDDLE, BTN_RIGHT, VirtualPointer

__all__ = [
    "BTN_LEFT",
    "BTN_MIDDLE",
    "BTN_RIGHT",
    "Global",
    "VirtualKeyboard",
    "VirtualPointer",
    "WaylandClient",
    "WaylandError",
    "WaylandProtocolError",
]
