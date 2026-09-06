"""Provider-neutral contracts for model interactions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from types import TracebackType
from typing import Any, Self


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


@dataclass(frozen=True, slots=True)
class ToolCall:
    """An ordinary function-tool invocation."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SafetyCheck:
    """A safety acknowledgement requested by the model provider."""

    check_id: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class ComputerCall:
    """One computer-tool invocation, possibly containing batched actions."""

    call_id: str
    actions: tuple[AgentAction, ...]
    safety_checks: tuple[SafetyCheck, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderTurn:
    """Normalized result of one provider response."""

    response_id: str
    computer_calls: tuple[ComputerCall, ...]
    tool_calls: tuple[ToolCall, ...]
    text: str
    status: str
    usage: dict[str, Any]
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ScreenshotResult:
    """PNG bytes captured after a computer action."""

    png: bytes
    media_type: str = "image/png"


class ModelProvider(ABC):
    """Abstract interface implemented by model-provider adapters."""

    @abstractmethod
    async def start(
        self,
        instructions: str,
        user_input: str,
        *,
        tools: list[dict[str, Any]],
    ) -> ProviderTurn:
        """Start a new model response."""

    @abstractmethod
    async def continue_turn(
        self,
        previous_response_id: str,
        outputs: list[dict[str, Any]],
    ) -> ProviderTurn:
        """Continue a response with tool outputs."""

    @abstractmethod
    async def aclose(self) -> None:
        """Release resources held by the provider."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()
