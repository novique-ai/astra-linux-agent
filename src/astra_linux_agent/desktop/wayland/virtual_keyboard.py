"""``zwp_virtual_keyboard_v1`` — unprivileged keyboard injection."""

from __future__ import annotations

import os
import time

from .client import WaylandClient, WaylandError, pack_uint
from .keymap import MODIFIER_KEYSYMS, Keymap, keysym_for_char, parse_combo

IFACE_MANAGER = "zwp_virtual_keyboard_manager_v1"
KEYMAP_FORMAT_XKB_V1 = 1
_RELEASED = 0
_PRESSED = 1


def _now_ms() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class VirtualKeyboard:
    """A virtual keyboard with a dynamically grown keymap.

    Text is typed keysym-by-keysym; hotkeys press modifier keysyms, send the
    ``modifiers`` request with the corresponding real-mod mask, press the key,
    then release everything in reverse order.
    """

    def __init__(self, wl: WaylandClient, keyboard_id: int) -> None:
        self._wl = wl
        self._id = keyboard_id
        self._keymap = Keymap()
        self._keymap_fd: int | None = None
        self._depressed = 0
        self._held: list[str] = []
        self._destroyed = False
        self.key_delay_s = 0.0
        """Optional pacing between key events, applied by the input backend."""

    @classmethod
    def create(cls, wl: WaylandClient) -> VirtualKeyboard:
        g = wl.find_global(IFACE_MANAGER)
        if g is None:
            raise WaylandError(
                f"compositor does not advertise {IFACE_MANAGER}; virtual keyboard input is unavailable"
            )
        if wl.seat_id is None:
            raise WaylandError("no wl_seat available")
        manager_id = wl.bind(g, 1)
        kb_id = wl.new_id()
        wl.register(kb_id, lambda op, body: None)
        wl.send(manager_id, 0, pack_uint(wl.seat_id) + pack_uint(kb_id))  # create_virtual_keyboard
        kb = cls(wl, kb_id)
        # A keymap must be uploaded before any key event; seed with modifiers.
        kb._ensure_keysyms([*MODIFIER_KEYSYMS, "Return", "Tab", "Escape", "BackSpace", "space"])
        wl.roundtrip()
        return kb

    # -- keymap -------------------------------------------------------------------

    def _ensure_keysyms(self, keysyms: list[str]) -> None:
        if self._keymap.ensure(keysyms) or self._keymap_fd is None:
            self._upload_keymap()

    def _upload_keymap(self) -> None:
        data = self._keymap.serialize().encode("utf-8") + b"\0"
        fd = os.memfd_create("astra-keymap", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        try:
            os.write(fd, data)
            # keymap(format, fd, size): fd travels as ancillary data.
            self._wl.send(
                self._id, 0, pack_uint(KEYMAP_FORMAT_XKB_V1) + pack_uint(len(data)), fds=[fd]
            )
        finally:
            os.close(fd)
        self._wl.roundtrip()

    # -- raw events ---------------------------------------------------------------

    def _key(self, keysym: str, pressed: bool) -> None:
        self._wl.send(
            self._id,
            1,
            pack_uint(_now_ms())
            + pack_uint(self._keymap.evdev_code(keysym))
            + pack_uint(_PRESSED if pressed else _RELEASED),
        )

    def _modifiers(self) -> None:
        self._wl.send(
            self._id, 2, pack_uint(self._depressed) + pack_uint(0) + pack_uint(0) + pack_uint(0)
        )

    def _pace(self) -> None:
        if self.key_delay_s > 0:
            time.sleep(self.key_delay_s)

    # -- public API ---------------------------------------------------------------

    def press(self, keysym: str) -> None:
        self._ensure_keysyms([keysym])
        self._key(keysym, True)
        if keysym in MODIFIER_KEYSYMS:
            self._depressed |= MODIFIER_KEYSYMS[keysym]
            self._modifiers()
        self._held.append(keysym)
        self._pace()

    def release(self, keysym: str) -> None:
        self._key(keysym, False)
        if keysym in MODIFIER_KEYSYMS:
            self._depressed &= ~MODIFIER_KEYSYMS[keysym]
            self._modifiers()
        if keysym in self._held:
            self._held.remove(keysym)
        self._pace()

    def tap(self, keysym: str) -> None:
        self.press(keysym)
        self.release(keysym)

    def type_text(self, text: str) -> None:
        """Type arbitrary Unicode text, one keysym per character."""
        keysyms = [keysym_for_char(ch) for ch in text]
        self._ensure_keysyms(keysyms)
        for k in keysyms:
            self._key(k, True)
            self._pace()
            self._key(k, False)
            self._pace()
        self._wl.roundtrip()

    def hotkey(self, keysyms: list[str]) -> None:
        """Press a chord such as ``["Control_L", "Shift_L", "t"]``."""
        self._ensure_keysyms(keysyms)
        for k in keysyms:
            self.press(k)
        for k in reversed(keysyms):
            self.release(k)
        self._wl.roundtrip()

    def combo(self, combo: str) -> None:
        self.hotkey(parse_combo(combo))

    def release_all(self) -> None:
        for k in reversed(list(self._held)):
            self.release(k)
        self._depressed = 0
        self._modifiers()
        self._wl.roundtrip()

    def destroy(self) -> None:
        if not self._destroyed:
            self._destroyed = True
            try:
                self.release_all()
                self._wl.send(self._id, 3)
            except WaylandError:
                pass
            self._wl.unregister(self._id)
