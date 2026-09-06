"""Dynamic XKB keymap generation for the virtual keyboard.

Instead of guessing the user's layout, we do what ``wtype`` does: build a
keymap in which every keysym we intend to press has its own dedicated
keycode.  The compositor compiles it with libxkbcommon (the ``include
"complete"`` lines pull in the standard types/compat so modifiers behave),
and clients receive precisely the keysyms we asked for regardless of the
physical layout.  Non-ASCII characters use the ``U<hex>`` keysym form.
"""

from __future__ import annotations

# Names libxkbcommon understands for printable ASCII that is not a letter/digit.
ASCII_KEYSYMS: dict[str, str] = {
    " ": "space",
    "!": "exclam",
    '"': "quotedbl",
    "#": "numbersign",
    "$": "dollar",
    "%": "percent",
    "&": "ampersand",
    "'": "apostrophe",
    "(": "parenleft",
    ")": "parenright",
    "*": "asterisk",
    "+": "plus",
    ",": "comma",
    "-": "minus",
    ".": "period",
    "/": "slash",
    ":": "colon",
    ";": "semicolon",
    "<": "less",
    "=": "equal",
    ">": "greater",
    "?": "question",
    "@": "at",
    "[": "bracketleft",
    "\\": "backslash",
    "]": "bracketright",
    "^": "asciicircum",
    "_": "underscore",
    "`": "grave",
    "{": "braceleft",
    "|": "bar",
    "}": "braceright",
    "~": "asciitilde",
    "\n": "Return",
    "\r": "Return",
    "\t": "Tab",
    "\b": "BackSpace",
    "\x1b": "Escape",
    "\x7f": "Delete",
}

# Model-facing key names (xdotool / OpenAI conventions) -> xkb keysym names.
KEY_ALIASES: dict[str, str] = {
    "ctrl": "Control_L",
    "control": "Control_L",
    "lctrl": "Control_L",
    "rctrl": "Control_R",
    "shift": "Shift_L",
    "lshift": "Shift_L",
    "rshift": "Shift_R",
    "alt": "Alt_L",
    "lalt": "Alt_L",
    "ralt": "Alt_R",
    "altgr": "ISO_Level3_Shift",
    "option": "Alt_L",
    "meta": "Super_L",
    "super": "Super_L",
    "win": "Super_L",
    "windows": "Super_L",
    "cmd": "Super_L",
    "command": "Super_L",
    "enter": "Return",
    "return": "Return",
    "kp_enter": "KP_Enter",
    "tab": "Tab",
    "esc": "Escape",
    "escape": "Escape",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "ins": "Insert",
    "space": "space",
    "spacebar": "space",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "arrowup": "Up",
    "arrowdown": "Down",
    "arrowleft": "Left",
    "arrowright": "Right",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pgup": "Prior",
    "prior": "Prior",
    "pagedown": "Next",
    "pgdn": "Next",
    "next": "Next",
    "capslock": "Caps_Lock",
    "caps_lock": "Caps_Lock",
    "numlock": "Num_Lock",
    "scrolllock": "Scroll_Lock",
    "printscreen": "Print",
    "print": "Print",
    "pause": "Pause",
    "menu": "Menu",
    "plus": "plus",
    "minus": "minus",
    "equal": "equal",
    "comma": "comma",
    "period": "period",
    "slash": "slash",
    "backslash": "backslash",
    "semicolon": "semicolon",
    "apostrophe": "apostrophe",
    "grave": "grave",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
    "volumeup": "XF86AudioRaiseVolume",
    "volumedown": "XF86AudioLowerVolume",
    "mute": "XF86AudioMute",
}
for _i in range(1, 25):
    KEY_ALIASES[f"f{_i}"] = f"F{_i}"

# xkb "complete" real-modifier bit indices.
MOD_SHIFT = 1 << 0
MOD_LOCK = 1 << 1
MOD_CONTROL = 1 << 2
MOD_ALT = 1 << 3  # Mod1
MOD_NUM = 1 << 4  # Mod2
MOD_MOD3 = 1 << 5
MOD_SUPER = 1 << 6  # Mod4
MOD_MOD5 = 1 << 7

MODIFIER_KEYSYMS: dict[str, int] = {
    "Shift_L": MOD_SHIFT,
    "Shift_R": MOD_SHIFT,
    "Caps_Lock": MOD_LOCK,
    "Control_L": MOD_CONTROL,
    "Control_R": MOD_CONTROL,
    "Alt_L": MOD_ALT,
    "Alt_R": MOD_ALT,
    "Meta_L": MOD_ALT,
    "Meta_R": MOD_ALT,
    "Super_L": MOD_SUPER,
    "Super_R": MOD_SUPER,
    "Hyper_L": MOD_SUPER,
    "ISO_Level3_Shift": MOD_MOD5,
    "Num_Lock": MOD_NUM,
}


def keysym_for_char(ch: str) -> str:
    """Keysym name for one character."""
    if len(ch) != 1:
        raise ValueError("expected a single character")
    if ch in ASCII_KEYSYMS:
        return ASCII_KEYSYMS[ch]
    if ch.isascii() and ch.isalnum():
        return ch
    return f"U{ord(ch):04X}"


def keysym_for_name(name: str) -> str:
    """Keysym name for a model-facing key name such as ``"ctrl"`` or ``"F5"``."""
    if len(name) == 1:
        return keysym_for_char(name)
    low = name.lower().replace(" ", "").replace("-", "_")
    if low in KEY_ALIASES:
        return KEY_ALIASES[low]
    # Trust an already-valid xkb keysym name (e.g. "Return", "XF86Calculator").
    return name


def parse_combo(combo: str) -> list[str]:
    """``"ctrl+shift+t"`` -> ``["Control_L", "Shift_L", "t"]``. Also accepts ``-``."""
    if combo in ("+", "-"):
        return [keysym_for_char(combo)]
    parts = [p for p in combo.replace("-", "+").split("+") if p != ""]
    if combo.endswith("+") and not combo.endswith("++"):
        parts.append("+")
    return [keysym_for_name(p) for p in parts]


class Keymap:
    """An append-only keysym -> keycode allocation with XKB serialisation."""

    MIN_KEYCODE = 8  # xkb keycodes = evdev code + 8; keep 8 unused like real keyboards

    def __init__(self) -> None:
        self._codes: dict[str, int] = {}
        self._next = self.MIN_KEYCODE + 1

    def __contains__(self, keysym: str) -> bool:
        return keysym in self._codes

    def keycode(self, keysym: str) -> int:
        return self._codes[keysym]

    def evdev_code(self, keysym: str) -> int:
        return self._codes[keysym] - 8

    def ensure(self, keysyms: list[str]) -> bool:
        """Allocate codes for any new keysyms. Returns True if the map changed."""
        changed = False
        for k in keysyms:
            if k not in self._codes:
                self._codes[k] = self._next
                self._next += 1
                changed = True
        return changed

    def serialize(self) -> str:
        max_code = max(self._codes.values(), default=self.MIN_KEYCODE + 1)
        keycodes = "\n".join(f"\t<K{c}> = {c};" for c in self._codes.values())
        symbols = "\n".join(f"\tkey <K{c}> {{[{k}]}};" for k, c in self._codes.items())
        return (
            "xkb_keymap {\n"
            'xkb_keycodes "(unnamed)" {\n'
            f"\tminimum = {self.MIN_KEYCODE};\n"
            f"\tmaximum = {max_code};\n"
            f"{keycodes}\n"
            "};\n"
            'xkb_types "(unnamed)" { include "complete" };\n'
            'xkb_compatibility "(unnamed)" { include "complete" };\n'
            'xkb_symbols "(unnamed)" {\n'
            f"{symbols}\n"
            "};\n"
            "};\n"
        )
