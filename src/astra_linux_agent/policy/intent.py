"""Normalised intent — the one thing every execution lane hands to policy.

An :class:`Intent` says *what* the agent is about to do in consequence terms,
independent of *how* it will be done.  A structured ``shell.run`` call, a
``type`` action aimed at a focused terminal, and a ``keypress`` sequence that
spells the same command must all normalise to the same intent so that the
policy engine reaches the same verdict for each (see ``tests/unit/test_policy.py``).

The dataclass fields below are a frozen contract.  Terminal-intent inference
(:func:`infer_from_typed_text` and :func:`infer_from_keypress`) lives in this
module too and may grow, but callers may rely on the fields never changing.
"""

from __future__ import annotations

import enum
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_TERMINAL_APP_IDS = frozenset(
    {
        "kitty",
        "alacritty",
        "foot",
        "wezterm",
        "org.wezfurlong.wezterm",
        "gnome-terminal",
        "org.gnome.terminal",
        "konsole",
        "org.kde.konsole",
        "xterm",
        "com.mitchellh.ghostty",
        "ghostty",
        "tilix",
        "terminator",
        "st",
        "urxvt",
    }
)

_TERMINAL_TITLE_MARKERS = ("zsh", "bash", "fish", "~", "$ ")
_SUBMIT_KEYS = frozenset({"return", "enter", "kp_enter", "kp-enter"})
_CONTROL_KEY_RE = re.compile(r"^(?:ctrl|control|alt|meta|super|shift)[+-]", re.IGNORECASE)


class Lane(str, enum.Enum):  # noqa: UP042 - frozen public contract
    """Which execution mechanism will carry out the intent."""

    SHELL = "shell"
    FILESYSTEM = "filesystem"
    PROCESS = "process"
    SERVICE = "service"
    CONTAINER = "container"
    GIT = "git"
    NETWORK = "network"
    BROWSER = "browser"
    DESKTOP = "desktop"
    INPUT = "input"
    CLIPBOARD = "clipboard"
    CAPTURE = "capture"


@dataclass(frozen=True, slots=True)
class Intent:
    """What the agent wants to do, in consequence terms.

    ``action`` is a dotted verb such as ``"shell.run"``, ``"fs.write"``,
    ``"desktop.focus_window"``, ``"input.type"``.  ``resource`` is the primary
    object acted on (a path, a URL, a service name, a window handle) when one
    exists.  ``details`` carries lane-specific structured data (argv, bytes,
    keys …).  ``raw`` is the original human-readable form when there is one,
    used only for audit and explanation, never for matching.
    """

    action: str
    lane: Lane
    resource: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    raw: str | None = None

    def with_details(self, **extra: Any) -> Intent:
        merged = dict(self.details)
        merged.update(extra)
        return Intent(self.action, self.lane, self.resource, merged, self.raw)


def _is_terminal(
    focused_app_id: str | None,
    focused_title: str | None,
    terminal_app_ids: frozenset[str] | None,
) -> bool:
    app_id = (focused_app_id or "").casefold()
    configured = DEFAULT_TERMINAL_APP_IDS if terminal_app_ids is None else terminal_app_ids
    if app_id and any(
        app_id.startswith(candidate.casefold()) or app_id.endswith(candidate.casefold())
        for candidate in configured
    ):
        return True
    title = (focused_title or "").casefold()
    return any(marker in title for marker in _TERMINAL_TITLE_MARKERS)


def _split_shell_commands(text: str) -> list[list[str]]:
    """Split a shell line into argv segments without executing or expanding it."""

    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|\n")
        lexer.commenters = ""
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
        commands: list[list[str]] = []
        current: list[str] = []
        for token in tokens:
            if token and all(character in ";&|\n" for character in token):
                if current:
                    commands.append(current)
                    current = []
            else:
                current.append(token)
        if current:
            commands.append(current)
        return commands
    except ValueError:
        # An unfinished quote is common while a user is typing.  The fallback is
        # deliberately lossy but retains command and flag tokens for policy screens.
        commands = []
        for segment in re.split(r"(?:\r?\n|&&|\|\||[;|])", text):
            tokens = re.findall(r"[^\s'\";&|]+", segment)
            if tokens:
                commands.append(tokens)
        return commands


def _has_privileged_prefix(command: list[str]) -> bool:
    assignment = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
    index = 0
    while index < len(command) and assignment.match(command[index]):
        index += 1
    return index < len(command) and Path(command[index]).name.casefold() in {
        "sudo",
        "doas",
        "pkexec",
    }


def infer_from_typed_text(
    text: str,
    focused_app_id: str | None,
    focused_title: str | None,
    *,
    terminal_app_ids: frozenset[str] | None = None,
) -> Intent:
    """Infer the consequence of text typed into the focused application."""

    if not _is_terminal(focused_app_id, focused_title, terminal_app_ids):
        return Intent("input.type", Lane.INPUT, details={"text": text}, raw=text)

    commands = _split_shell_commands(text)
    details: dict[str, Any] = {
        "argv": list(commands[0]) if commands else [],
        "commands": commands,
    }
    if any(_has_privileged_prefix(command) for command in commands):
        details["privileged"] = True
    return Intent("shell.run", Lane.SHELL, details=details, raw=text)


def infer_from_keypress(
    keys: list[str],
    focused_app_id: str | None,
    focused_title: str | None,
    *,
    pending_text: str = "",
    terminal_app_ids: frozenset[str] | None = None,
) -> Intent:
    """Infer a submitted terminal command while leaving ordinary keys as input."""

    submitted = any(key.casefold() in _SUBMIT_KEYS for key in keys)
    text = pending_text
    if not text and submitted:
        printable: list[str] = []
        for key in keys:
            folded = key.casefold()
            if folded in _SUBMIT_KEYS or _CONTROL_KEY_RE.match(key):
                continue
            if len(key) == 1:
                printable.append(key)
            elif folded in {"space", "spacebar"}:
                printable.append(" ")
            elif folded == "tab":
                printable.append("\t")
            elif folded in {"backspace", "back_space"} and printable:
                printable.pop()
        text = "".join(printable)
    if submitted and text and _is_terminal(focused_app_id, focused_title, terminal_app_ids):
        return infer_from_typed_text(
            text,
            focused_app_id,
            focused_title,
            terminal_app_ids=terminal_app_ids,
        )
    return Intent("input.keypress", Lane.INPUT, details={"keys": list(keys)})
