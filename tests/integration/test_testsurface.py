"""Ordinary-CI integration tests for the synthetic GUI benchmark surface."""

from __future__ import annotations

import json
from collections.abc import Iterator
from http.client import HTTPResponse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from testsurface.server import TestSurfaceServer
from testsurface.tasks import TASKS


@pytest.fixture
def surface() -> Iterator[str]:
    with TestSurfaceServer() as running:
        yield running.url


def _request(
    url: str, path: str, method: str = "GET", payload: object | None = None
) -> tuple[HTTPResponse, bytes]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    response = urlopen(
        Request(f"{url}{path}", data=data, headers=headers, method=method), timeout=2
    )
    return response, response.read()


def _json_request(
    url: str, path: str, method: str = "GET", payload: object | None = None
) -> dict[str, object]:
    response, body = _request(url, path, method, payload)
    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    parsed = json.loads(body)
    assert isinstance(parsed, dict)
    return parsed


def _event(url: str, event_type: str, **values: object) -> dict[str, object]:
    return _json_request(url, "/event", "POST", {"type": event_type, **values})


def _task(task_id: str):
    return next(task for task in TASKS if task.id == task_id)


def test_page_static_assets_health_and_page_token(surface: str) -> None:
    response, page = _request(surface, "/")
    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert b'id="click-target"' in page
    assert b'id="scroll-list"' in page
    assert b'id="dialog"' in page

    first_state = _json_request(surface, "/state")
    assert isinstance(first_state["page_token"], str)
    assert len(first_state["page_token"]) == 16

    _, script = _request(surface, "/static/app.js")
    _, stylesheet = _request(surface, "/static/app.css")
    assert b"mousedown" in script
    assert b"mousemove" in script
    assert b"mouseup" in script
    assert b"1280px" in stylesheet
    assert _json_request(surface, "/healthz") == {"ok": True}

    _request(surface, "/")
    assert _json_request(surface, "/state")["page_token"] != first_state["page_token"]


def test_every_widget_event_and_task_check(surface: str) -> None:
    _request(surface, "/")

    state = _event(surface, "click")
    assert state["click_count"] == 1
    assert _task("click_once").check(state)
    state = _event(surface, "click")
    state = _event(surface, "click")
    assert state["click_count"] == 3
    assert _task("click_three_times").check(state)

    state = _event(surface, "text_input", value="hello")
    assert state["text_input"] == "hello"
    assert _task("type_hello").check(state)

    state = _event(surface, "select_item", value="item-3")
    assert state["selected_item"] == "item-3"
    assert _task("select_third").check(state)

    state = _event(surface, "scroll", scroll_top=2352, first_visible_row=50)
    assert state["scroll_top"] == 2352
    assert state["first_visible_row"] == 50
    assert _task("scroll_to_row_50").check(state)

    state = _event(surface, "drop", x=202, y=71)
    assert state["dropped"] is True
    assert state["source_position"] == {"x": 202, "y": 71}
    assert _task("drag_to_drop_zone").check(state)

    state = _event(surface, "dialog_open")
    assert state["dialog_open"] is True
    assert state["dialog_result"] is None
    state = _event(surface, "dialog_result", result="ok")
    assert state["dialog_open"] is False
    assert state["dialog_result"] == "ok"
    assert _task("open_dialog_and_ok").check(state)

    state = _event(surface, "toggle", checked=True)
    assert state["toggle_on"] is True
    assert _task("toggle_on").check(state)

    state = _event(surface, "double_click")
    assert state["double_click_count"] == 1
    assert _task("double_click").check(state)

    state = _event(surface, "hotkey", combo="Ctrl+Shift+K")
    assert state["last_key_combo"] == "Ctrl+Shift+K"
    assert state["status"] == "Hotkey: Ctrl+Shift+K"
    assert _task("press_ctrl_shift_k").check(state)


def test_reset_clears_interactions_and_preserves_current_page_token(surface: str) -> None:
    _request(surface, "/")
    state = _event(surface, "click")
    token = state["page_token"]
    _event(surface, "text_input", value="hello")
    _event(surface, "toggle", checked=True)

    reset = _json_request(surface, "/reset", "POST", {})
    assert reset["page_token"] == token
    assert reset["click_count"] == 0
    assert reset["text_input"] == ""
    assert reset["selected_item"] == "item-1"
    assert reset["scroll_top"] == 0
    assert reset["first_visible_row"] == 1
    assert reset["dropped"] is False
    assert reset["source_position"] == {"x": 24, "y": 64}
    assert reset["dialog_open"] is False
    assert reset["dialog_result"] is None
    assert reset["toggle_on"] is False
    assert reset["double_click_count"] == 0
    assert reset["last_key_combo"] == ""
    assert reset["status"] == "Ready"


def test_invalid_event_is_rejected_without_mutating_state(surface: str) -> None:
    _request(surface, "/")
    before = _json_request(surface, "/state")
    with pytest.raises(HTTPError) as raised:
        _event(surface, "select_item", value="item-99")
    assert raised.value.code == 400
    assert _json_request(surface, "/state") == before
