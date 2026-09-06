"""Pure OpenAI Responses API schema translation helpers."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from astra_linux_agent.providers.base import (
    ActionKind,
    AgentAction,
    ComputerCall,
    ProviderTurn,
    SafetyCheck,
    ToolCall,
)

_SAFETY_CHECK_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def computer_tool() -> dict[str, str]:
    """Return the computer-tool declaration accepted by the target model."""

    return {"type": "computer"}


def function_tool(
    name: str,
    description: str,
    parameters: dict[str, Any],
    *,
    strict: bool = False,
) -> dict[str, Any]:
    """Build a Responses API function-tool declaration."""

    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": parameters,
        "strict": strict,
    }


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, (int, float, str, bytes, bytearray)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _drag_path(value: object) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, list):
        return ()
    points: list[tuple[int, int]] = []
    for item in value:
        if isinstance(item, dict):
            x = _optional_int(item.get("x"))
            y = _optional_int(item.get("y"))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            x = _optional_int(item[0])
            y = _optional_int(item[1])
        else:
            continue
        if x is not None and y is not None:
            points.append((x, y))
    return tuple(points)


def _parse_action(payload: object) -> AgentAction:
    if not isinstance(payload, dict):
        return AgentAction(kind=ActionKind.UNKNOWN, raw={"value": payload})

    raw = dict(payload)
    action_type = payload.get("type")
    try:
        kind = ActionKind(action_type) if isinstance(action_type, str) else ActionKind.UNKNOWN
    except ValueError:
        kind = ActionKind.UNKNOWN

    keys_value = payload.get("keys")
    keys = tuple(key for key in keys_value if isinstance(key, str)) if isinstance(
        keys_value, list
    ) else ()
    duration_ms = _optional_int(payload.get("duration_ms", payload.get("duration")))
    if kind is ActionKind.WAIT and duration_ms is None:
        duration_ms = 1000

    return AgentAction(
        kind=kind,
        x=_optional_int(payload.get("x")),
        y=_optional_int(payload.get("y")),
        button=payload.get("button") if isinstance(payload.get("button"), str) else None,
        scroll_x=_optional_int(payload.get("scroll_x")) or 0,
        scroll_y=_optional_int(payload.get("scroll_y")) or 0,
        text=payload.get("text") if isinstance(payload.get("text"), str) else None,
        keys=keys,
        path=_drag_path(payload.get("path")),
        duration_ms=duration_ms,
        raw=raw,
    )


def _parse_safety_checks(value: object) -> tuple[SafetyCheck, ...]:
    if not isinstance(value, list):
        return ()
    checks: list[SafetyCheck] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        check_id = item.get("id")
        code = item.get("code")
        message = item.get("message")
        if (
            isinstance(check_id, str)
            and isinstance(code, str)
            and isinstance(message, str)
        ):
            checks.append(SafetyCheck(check_id=check_id, code=code, message=message))
    return tuple(checks)


def _function_arguments(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return {}
        if isinstance(decoded, dict):
            return decoded
    return {}


def _message_text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if not isinstance(content, list):
        return ""
    return "".join(
        part.get("text", "")
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "output_text"
        and isinstance(part.get("text"), str)
    )


def parse_response(payload: dict[str, Any]) -> ProviderTurn:
    """Normalize a Responses API payload into provider-neutral data."""

    computer_calls: list[ComputerCall] = []
    tool_calls: list[ToolCall] = []
    text_parts: list[str] = []
    output = payload.get("output")
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "computer_call":
            plural_actions = item.get("actions")
            if isinstance(plural_actions, list):
                action_payloads = plural_actions
            elif "action" in item:
                action_payloads = [item.get("action")]
            else:
                action_payloads = []
            computer_calls.append(
                ComputerCall(
                    call_id=str(item.get("call_id", "")),
                    actions=tuple(_parse_action(action) for action in action_payloads),
                    safety_checks=_parse_safety_checks(item.get("pending_safety_checks")),
                )
            )
        elif item_type == "function_call":
            tool_calls.append(
                ToolCall(
                    call_id=str(item.get("call_id", "")),
                    name=str(item.get("name", "")),
                    arguments=_function_arguments(item.get("arguments")),
                )
            )
        elif item_type == "message":
            text_parts.append(_message_text(item))

    usage = payload.get("usage")
    return ProviderTurn(
        response_id=str(payload.get("id", "")),
        computer_calls=tuple(computer_calls),
        tool_calls=tuple(tool_calls),
        text="".join(text_parts),
        status=str(payload.get("status", "")),
        usage=dict(usage) if isinstance(usage, dict) else {},
        raw=payload,
    )


def computer_call_output(
    call_id: str,
    png: bytes,
    *,
    detail: str = "original",
    acknowledged_safety_checks: list[SafetyCheck] | None = None,
) -> dict[str, Any]:
    """Build a screenshot result for a computer-tool call."""

    result: dict[str, Any] = {
        "type": "computer_call_output",
        "call_id": call_id,
        "output": {
            "type": "input_image",
            "image_url": f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}",
            "detail": detail,
        },
    }
    if acknowledged_safety_checks is not None:
        for check in acknowledged_safety_checks:
            if _SAFETY_CHECK_ID.fullmatch(check.check_id) is None:
                raise ValueError(f"Invalid safety-check id: {check.check_id!r}")
        result["acknowledged_safety_checks"] = [
            {"id": check.check_id, "code": check.code, "message": check.message}
            for check in acknowledged_safety_checks
        ]
    return result


def function_call_output(call_id: str, output: str) -> dict[str, str]:
    """Build a function-tool result input item."""

    return {"type": "function_call_output", "call_id": call_id, "output": output}


def build_request(
    model: str,
    *,
    input: str | list[dict[str, Any]],
    tools: list[dict[str, Any]],
    previous_response_id: str | None = None,
    instructions: str | None = None,
    reasoning: dict[str, Any] | None = None,
    store: bool | None = None,
    truncation: str | None = "auto",
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    """Build a Responses API request, omitting optional values set to ``None``."""

    values: dict[str, Any] = {
        "model": model,
        "input": input,
        "tools": tools,
        "previous_response_id": previous_response_id,
        "instructions": instructions,
        "reasoning": reasoning,
        "store": store,
        "truncation": truncation,
        "max_output_tokens": max_output_tokens,
    }
    return {key: value for key, value in values.items() if value is not None}
