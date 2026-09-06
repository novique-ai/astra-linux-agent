"""Dependency-free Model Context Protocol server."""

from .content import build_call_result, image_block, text_block, truncate_text
from .provider import (
    CallContext,
    ClientInfo,
    Confirmer,
    ImageAttachment,
    ToolOutput,
    ToolProvider,
    ToolSpec,
)
from .server import McpServer, serve_stdio

__all__ = [
    "CallContext",
    "ClientInfo",
    "Confirmer",
    "ImageAttachment",
    "McpServer",
    "ToolOutput",
    "ToolProvider",
    "ToolSpec",
    "build_call_result",
    "image_block",
    "serve_stdio",
    "text_block",
    "truncate_text",
]
