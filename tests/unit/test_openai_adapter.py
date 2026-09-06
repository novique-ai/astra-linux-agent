"""Tests for the provider-neutral seam and OpenAI Responses adapter."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from astra_linux_agent.providers import ActionKind, SafetyCheck
from astra_linux_agent.providers.openai import (
    InsufficientCreditError,
    InvalidRequestError,
    OpenAIResponsesProvider,
    build_request,
    computer_call_output,
    computer_tool,
    function_tool,
    parse_response,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "responses"
API_KEY = "test-key-not-real"


def load_response(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def success_payload(response_id: str = "resp_ok") -> dict[str, Any]:
    return {
        "id": response_id,
        "status": "completed",
        "output": [],
        "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
    }


def test_tool_declarations_match_responses_api_shape() -> None:
    assert computer_tool() == {"type": "computer"}
    assert function_tool("lookup", "Find a window", {"type": "object"}) == {
        "type": "function",
        "name": "lookup",
        "description": "Find a window",
        "parameters": {"type": "object"},
        "strict": False,
    }


def test_parse_response_normalizes_singular_action_and_other_outputs() -> None:
    payload = load_response("singular_action.json")
    turn = parse_response(payload)

    assert turn.response_id == "resp_single"
    assert turn.status == "completed"
    assert turn.text == "First message."
    assert turn.usage["total_tokens"] == 18
    assert turn.raw is payload
    assert len(turn.computer_calls) == 1
    call = turn.computer_calls[0]
    assert call.call_id == "computer_1"
    assert len(call.actions) == 1
    assert call.actions[0].kind is ActionKind.CLICK
    assert (call.actions[0].x, call.actions[0].y, call.actions[0].button) == (120, 80, "left")
    assert call.safety_checks == (
        SafetyCheck("check_1", "confirm_click", "Confirm the click"),
    )
    assert turn.tool_calls[0].arguments == {"title": "Settings"}


def test_parse_response_maps_every_plural_action_and_both_drag_shapes() -> None:
    actions = parse_response(load_response("plural_actions.json")).computer_calls[0].actions

    assert [action.kind for action in actions] == [
        ActionKind.SCREENSHOT,
        ActionKind.DOUBLE_CLICK,
        ActionKind.MOVE,
        ActionKind.SCROLL,
        ActionKind.DRAG,
        ActionKind.DRAG,
        ActionKind.TYPE,
        ActionKind.KEYPRESS,
        ActionKind.WAIT,
        ActionKind.WAIT,
        ActionKind.UNKNOWN,
    ]
    assert (actions[1].x, actions[1].y) == (10, 20)
    assert (actions[2].x, actions[2].y) == (30, 40)
    assert (actions[3].x, actions[3].y, actions[3].scroll_x, actions[3].scroll_y) == (
        50,
        60,
        -12,
        240,
    )
    assert actions[4].path == ((1, 2), (3, 4))
    assert actions[5].path == ((5, 6), (7, 8))
    assert actions[6].text == "hello"
    assert actions[7].keys == ("CTRL", "L")
    assert actions[8].duration_ms == 1000
    assert actions[9].duration_ms == 250
    assert actions[10].raw == {"type": "future_action", "value": 42}


def test_computer_call_output_builds_data_url_and_acknowledgements() -> None:
    result = computer_call_output(
        "call_123",
        b"\x89PNG",
        acknowledged_safety_checks=[SafetyCheck("safe-check_1", "code", "message")],
    )

    assert result == {
        "type": "computer_call_output",
        "call_id": "call_123",
        "output": {
            "type": "input_image",
            "image_url": "data:image/png;base64,iVBORw==",
            "detail": "original",
        },
        "acknowledged_safety_checks": [
            {"id": "safe-check_1", "code": "code", "message": "message"}
        ],
    }


@pytest.mark.parametrize("check_id", ["contains space", "slash/value", "", "unicode-ö"])
def test_computer_call_output_rejects_invalid_safety_check_ids(check_id: str) -> None:
    with pytest.raises(ValueError):
        computer_call_output("call", b"png", acknowledged_safety_checks=[SafetyCheck(check_id, "c", "m")])


def test_build_request_omits_none_values_but_keeps_false() -> None:
    assert build_request(
        "gpt-6-astra",
        input="hello",
        tools=[computer_tool()],
        instructions=None,
        reasoning=None,
        store=False,
        truncation=None,
        max_output_tokens=None,
    ) == {
        "model": "gpt-6-astra",
        "input": "hello",
        "tools": [{"type": "computer"}],
        "store": False,
    }


@pytest.mark.asyncio
async def test_retry_on_429_then_success_honors_retry_after() -> None:
    attempts = 0
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "2", "x-request-id": "req_rate"},
                json={"error": {"code": "rate_limit", "message": "Slow down"}},
            )
        return httpx.Response(200, json=success_payload())

    provider = OpenAIResponsesProvider(
        "gpt-6-astra",
        api_key=API_KEY,
        transport=httpx.MockTransport(handler),
        sleep=sleep,
    )
    try:
        turn = await provider.start("Be safe", "Open settings", tools=[computer_tool()])
    finally:
        await provider.aclose()

    assert turn.response_id == "resp_ok"
    assert turn.usage["total_tokens"] == 3
    assert attempts == 2
    assert sleeps == [2.0]


@pytest.mark.asyncio
async def test_400_is_not_retried_and_maps_request_id() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            400,
            headers={"x-request-id": "req_bad"},
            json={"error": {"code": "invalid_request", "message": "Bad input"}},
        )

    provider = OpenAIResponsesProvider(
        "gpt-6-astra", api_key=API_KEY, transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(InvalidRequestError) as caught:
            await provider.start("instructions", "input", tools=[])
    finally:
        await provider.aclose()

    assert attempts == 1
    assert caught.value.status == 400
    assert caught.value.code == "invalid_request"
    assert caught.value.request_id == "req_bad"


@pytest.mark.asyncio
async def test_credit_balance_error_has_specific_exception() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            402,
            json={
                "error": {
                    "code": "credit_balance_exhausted",
                    "message": "Account capacity unavailable",
                }
            },
        )

    provider = OpenAIResponsesProvider(
        "gpt-6-astra", api_key=API_KEY, transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(InsufficientCreditError):
            await provider.start("instructions", "input", tools=[])
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_key_is_absent_from_provider_and_error_strings() -> None:
    secret = "test-key-super-secret-never-show"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"code": "invalid_request", "message": f"Rejected {secret}"}},
        )

    provider = OpenAIResponsesProvider(
        "gpt-6-astra", api_key=secret, transport=httpx.MockTransport(handler)
    )
    assert secret not in repr(provider)
    assert secret not in str(provider)
    try:
        with pytest.raises(InvalidRequestError) as caught:
            await provider.start("instructions", "input", tools=[])
    finally:
        await provider.aclose()
    assert secret not in repr(caught.value)
    assert secret not in str(caught.value)


@pytest.mark.asyncio
async def test_continuation_sends_previous_response_id_and_retains_tools() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=success_payload(f"resp_{len(requests)}"))

    provider = OpenAIResponsesProvider(
        "gpt-6-astra", api_key=API_KEY, transport=httpx.MockTransport(handler)
    )
    try:
        await provider.start("instructions", "input", tools=[computer_tool()])
        turn = await provider.continue_turn(
            "resp_1",
            [{"type": "function_call_output", "call_id": "fn_1", "output": "done"}],
        )
    finally:
        await provider.aclose()

    assert turn.response_id == "resp_2"
    assert requests[1]["previous_response_id"] == "resp_1"
    assert requests[1]["tools"] == [{"type": "computer"}]
    assert "instructions" not in requests[1]


@pytest.mark.asyncio
async def test_cancellation_propagates_and_client_remains_reusable() -> None:
    attempts = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise asyncio.CancelledError
        return httpx.Response(200, json=success_payload())

    provider = OpenAIResponsesProvider(
        "gpt-6-astra", api_key=API_KEY, transport=httpx.MockTransport(handler)
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await provider.start("instructions", "first", tools=[])
        turn = await provider.start("instructions", "second", tools=[])
    finally:
        await provider.aclose()

    assert turn.response_id == "resp_ok"
