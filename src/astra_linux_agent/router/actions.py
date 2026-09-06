"""The internal action vocabulary for visual computer use.

Model-facing MCP tools (``computer.click`` …) are normalised into these
before they reach the policy engine and the input backend, so the policy
model is independent of how the model expressed the request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ActionKind(StrEnum):
    """Computer actions understood by the provider seam."""

    SCREENSHOT = "screenshot"
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    MOVE = "move"
    SCROLL = "scroll"
    DRAG = "drag"
    TYPE = "type"
    KEYPRESS = "keypress"
    WAIT = "wait"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class AgentAction:
    """A normalized computer action returned by a model provider."""

    kind: ActionKind
    x: int | None = None
    y: int | None = None
    button: str | None = None
    scroll_x: int = 0
    scroll_y: int = 0
    text: str | None = None
    keys: tuple[str, ...] = ()
    path: tuple[tuple[int, int], ...] = ()
    duration_ms: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)
