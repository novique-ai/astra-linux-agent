"""Shared contracts and subprocess support for structured tools."""

from __future__ import annotations

import abc
import asyncio
import contextlib
import os
import signal
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from astra_linux_agent.policy.intent import Intent


class ToolArgumentError(ValueError):
    """Raised when model-supplied tool arguments are invalid."""


@dataclass(slots=True)
class ToolResult:
    """The structured outcome of an authorised tool operation."""

    ok: bool
    data: dict[str, Any]
    error: str | None = None
    truncated: bool = False


@dataclass(slots=True)
class ToolPlan:
    """An inert operation plus the intent policy must authorise before running it."""

    intent: Intent
    run: Callable[[], Awaitable[ToolResult]]
    summary: str


@dataclass(slots=True)
class ToolContext:
    """Runtime limits and environment shared by structured tools."""

    workspace_roots: list[Path]
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path = field(default_factory=Path.cwd)
    timeout_s: float = 30.0
    max_output_bytes: int = 1_000_000

    def __post_init__(self) -> None:
        self.workspace_roots = [path.expanduser().resolve() for path in self.workspace_roots]
        self.cwd = self.cwd.expanduser().resolve()
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if self.max_output_bytes < 0:
            raise ValueError("max_output_bytes must be non-negative")


class Tool(abc.ABC):
    """Base class for tools exposed to the model."""

    name: str
    description: str
    parameters: ClassVar[dict[str, Any]]
    level_hint = "standard"

    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx

    @abc.abstractmethod
    def plan(self, args: dict[str, Any]) -> ToolPlan:
        """Validate arguments and return an inert execution plan."""


def validate_args(
    args: dict[str, Any],
    *,
    required: Mapping[str, type | tuple[type, ...]] = {},
    optional: Mapping[str, type | tuple[type, ...]] = {},
) -> None:
    """Apply strict top-level validation shared by the small tool schemas."""

    if not isinstance(args, dict):
        raise ToolArgumentError("arguments must be an object")
    allowed = set(required) | set(optional)
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ToolArgumentError(f"unknown argument(s): {', '.join(unknown)}")
    missing = sorted(set(required) - set(args))
    if missing:
        raise ToolArgumentError(f"missing required argument(s): {', '.join(missing)}")
    for key, expected in {**required, **optional}.items():
        if key in args and not isinstance(args[key], expected):
            names = expected if isinstance(expected, tuple) else (expected,)
            expected_name = " or ".join(item.__name__ for item in names)
            raise ToolArgumentError(f"{key} must be {expected_name}")


def require_nonempty(value: str, name: str) -> str:
    """Validate and return a non-empty string."""

    if not value.strip():
        raise ToolArgumentError(f"{name} must not be empty")
    return value


def bounded_int(value: int, name: str, *, minimum: int, maximum: int) -> int:
    """Validate an integer range while rejecting booleans."""

    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise ToolArgumentError(f"{name} must be between {minimum} and {maximum}")
    return value


def resolve_path(ctx: ToolContext, value: str | None = None) -> Path:
    """Resolve a model path relative to the configured working directory."""

    raw = Path(value).expanduser() if value is not None else ctx.cwd
    if not raw.is_absolute():
        raw = ctx.cwd / raw
    return raw.resolve()


def _minimal_env(overrides: Mapping[str, str]) -> dict[str, str]:
    exact = {
        "PATH",
        "HOME",
        "LANG",
        "WAYLAND_DISPLAY",
        "DISPLAY",
        "HYPRLAND_INSTANCE_SIGNATURE",
        "TERM",
    }
    clean = {
        key: value
        for key, value in os.environ.items()
        if key in exact or key.startswith("LC_") or key.startswith("XDG_")
    }
    clean.update(overrides)
    return clean


async def run_subprocess(
    argv: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    max_output_bytes: int,
    stdin: bytes | None = None,
) -> ToolResult:
    """Run an argv safely in its own process group with bounded decoded output."""

    if not argv or not all(isinstance(item, str) and item for item in argv):
        raise ToolArgumentError("argv must contain at least one non-empty string")
    if timeout <= 0:
        raise ToolArgumentError("timeout must be positive")
    if max_output_bytes < 0:
        raise ToolArgumentError("max_output_bytes must be non-negative")

    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=_minimal_env(env),
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except (OSError, ValueError) as exc:
        return ToolResult(False, {"argv": argv}, str(exc))

    stdout_buffer = bytearray()
    stderr_buffer = bytearray()
    captured_bytes = 0
    truncated = False

    async def read_stream(
        stream: asyncio.StreamReader | None, destination: bytearray
    ) -> None:
        nonlocal captured_bytes, truncated
        if stream is None:
            return
        while chunk := await stream.read(65_536):
            remaining = max(0, max_output_bytes - captured_bytes)
            destination.extend(chunk[:remaining])
            captured_bytes += min(len(chunk), remaining)
            truncated = truncated or len(chunk) > remaining

    async def feed_stdin() -> None:
        if stdin is None or process.stdin is None:
            return
        try:
            process.stdin.write(stdin)
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    async def drain_process() -> None:
        await asyncio.gather(
            read_stream(process.stdout, stdout_buffer),
            read_stream(process.stderr, stderr_buffer),
            feed_stdin(),
        )
        await process.wait()

    drain_task = asyncio.create_task(drain_process())
    timed_out = False
    try:
        await asyncio.wait_for(asyncio.shield(drain_task), timeout=timeout)
    except TimeoutError:
        timed_out = True
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await drain_task
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await drain_task
        raise

    decoded_stdout = stdout_buffer.decode("utf-8", errors="replace")
    decoded_stderr = stderr_buffer.decode("utf-8", errors="replace")
    data: dict[str, Any] = {
        "argv": argv,
        "returncode": process.returncode,
        "stdout": decoded_stdout,
        "stderr": decoded_stderr,
    }
    if timed_out:
        return ToolResult(
            False,
            data,
            f"command timed out after {timeout:g} seconds",
            truncated=truncated,
        )
    if process.returncode != 0:
        message = decoded_stderr.strip() or f"command exited with status {process.returncode}"
        return ToolResult(False, data, message, truncated=truncated)
    return ToolResult(True, data, truncated=truncated)
