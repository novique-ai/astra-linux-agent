"""Provider-facing contracts for the generic MCP server."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeAlias

RequestId: TypeAlias = str | int | None


@dataclass(slots=True, frozen=True)
class ToolSpec:
    """Description of a tool exposed through MCP."""

    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any] | None = None


@dataclass(slots=True, frozen=True)
class ImageAttachment:
    """An image returned by a tool."""

    png: bytes
    mime_type: str = "image/png"
    description: str | None = None


@dataclass(slots=True)
class ToolOutput:
    """Provider-independent result of a tool invocation."""

    text: str | None = None
    images: list[ImageAttachment] = field(default_factory=list)
    structured: dict[str, Any] | None = None
    is_error: bool = False


@dataclass(slots=True, frozen=True)
class ClientInfo:
    """Identity supplied by the MCP client during initialization."""

    name: str
    version: str
    title: str | None = None


class Confirmer(Protocol):
    """Callable policy-confirmation seam backed by MCP elicitation."""

    async def __call__(
        self,
        title: str,
        message: str,
        *,
        default: bool = False,
    ) -> bool: ...


@dataclass(slots=True, frozen=True)
class CallContext:
    """Metadata and callbacks available to one provider call."""

    request_id: RequestId
    progress_token: str | int | None
    confirm: Confirmer


class ToolProvider(Protocol):
    """Capability provider consumed by :class:`McpServer`.

    Providers may additionally define ``on_initialized(client)`` and
    ``shutdown()`` async hooks. They are discovered dynamically so lightweight
    providers do not need to implement no-op methods.
    """

    def list_tools(self) -> list[ToolSpec]: ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        ctx: CallContext,
    ) -> ToolOutput: ...
