"""Pure helpers for building MCP tool content."""

from __future__ import annotations

import base64
from typing import Any

from .provider import ToolOutput

DEFAULT_MAX_TEXT_CHARS = 60_000
_TRUNCATION_MARKER = "\n\n[output truncated]"


def truncate_text(text: str, max_chars: int = DEFAULT_MAX_TEXT_CHARS) -> str:
    """Limit text to ``max_chars`` and append a visible truncation marker."""

    if max_chars < 0:
        raise ValueError("max_chars must be non-negative")
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_TRUNCATION_MARKER):
        return _TRUNCATION_MARKER[:max_chars]
    return text[: max_chars - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER


def text_block(text: str) -> dict[str, str]:
    """Build an MCP text content block."""

    return {"type": "text", "text": truncate_text(text)}


def image_block(png_bytes: bytes, mime: str = "image/png") -> dict[str, str]:
    """Build an MCP image content block with base64-encoded bytes."""

    return {
        "type": "image",
        "data": base64.b64encode(png_bytes).decode("ascii"),
        "mimeType": mime,
    }


def build_call_result(output: ToolOutput, include_structured: bool = False) -> dict[str, Any]:
    """Convert a provider result to the MCP ``tools/call`` result shape."""

    content: list[dict[str, str]] = []
    if output.text is not None:
        content.append(text_block(output.text))
    content.extend(image_block(image.png, image.mime_type) for image in output.images)

    result: dict[str, Any] = {"content": content}
    if output.is_error:
        result["isError"] = True
    if include_structured and output.structured is not None:
        result["structuredContent"] = output.structured
    return result
