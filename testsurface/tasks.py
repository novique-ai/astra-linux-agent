"""Acceptance scenarios for the deterministic GUI benchmark surface."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

State = Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Task:
    """A natural-language browser task and its state-based acceptance check."""

    id: str
    instruction: str
    check: Callable[[State], bool]


def _number(state: State, key: str) -> int | float:
    value = state.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return -1
    return value


TASKS = [
    Task(
        "click_once",
        "Click the blue click target once.",
        lambda state: _number(state, "click_count") >= 1,
    ),
    Task(
        "click_three_times",
        "Click the blue click target three times.",
        lambda state: _number(state, "click_count") >= 3,
    ),
    Task(
        "type_hello",
        "Type hello into the text field.",
        lambda state: state.get("text_input") == "hello",
    ),
    Task(
        "select_third",
        "Choose Item 3 from the select menu.",
        lambda state: state.get("selected_item") == "item-3",
    ),
    Task(
        "scroll_to_row_50",
        "Scroll the numbered list until row 50 is the first visible row.",
        lambda state: _number(state, "first_visible_row") >= 50,
    ),
    Task(
        "drag_to_drop_zone",
        "Drag the orange source into the drop zone.",
        lambda state: state.get("dropped") is True,
    ),
    Task(
        "open_dialog_and_ok",
        "Open the dialog and confirm it with OK.",
        lambda state: state.get("dialog_open") is False and state.get("dialog_result") == "ok",
    ),
    Task("toggle_on", "Turn the checkbox option on.", lambda state: state.get("toggle_on") is True),
    Task(
        "double_click",
        "Double-click the purple double-click target.",
        lambda state: _number(state, "double_click_count") >= 1,
    ),
    Task(
        "press_ctrl_shift_k",
        "Focus the hotkey zone and press Ctrl+Shift+K.",
        lambda state: state.get("last_key_combo") == "Ctrl+Shift+K",
    ),
]

__all__ = ["TASKS", "Task"]
