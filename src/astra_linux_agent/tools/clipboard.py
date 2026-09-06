"""Wayland clipboard tools with sensitive intent metadata."""

from __future__ import annotations

from typing import Any, ClassVar

from astra_linux_agent.policy.intent import Intent, Lane
from astra_linux_agent.tools.base import (
    Tool,
    ToolArgumentError,
    ToolPlan,
    ToolResult,
    require_nonempty,
    run_subprocess,
    validate_args,
)


class ClipboardReadTool(Tool):
    name = "clipboard.read"
    description = "Read a bounded Wayland clipboard value without a trailing newline."
    level_hint = "sensitive-read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"mime_type": {"type": "string"}},
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"mime_type": str})
        mime_type = require_nonempty(args.get("mime_type", "text/plain;charset=utf-8"), "mime_type")
        argv = ["wl-paste", "--no-newline", "--type", mime_type]
        intent = Intent(
            self.name,
            Lane.CLIPBOARD,
            mime_type,
            {"sensitive": True, "mime_type": mime_type, "argv": argv},
        )

        async def run() -> ToolResult:
            result = await run_subprocess(
                argv,
                cwd=self.ctx.cwd,
                env=self.ctx.env,
                timeout=self.ctx.timeout_s,
                max_output_bytes=self.ctx.max_output_bytes,
            )
            if result.ok:
                result.data = {"mime_type": mime_type, "content": result.data["stdout"]}
            return result

        return ToolPlan(intent, run, f"Read {mime_type} clipboard data")


class ClipboardWriteTool(Tool):
    name = "clipboard.write"
    description = "Write a size-capped UTF-8 value to the Wayland clipboard."
    level_hint = "sensitive-write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "content": {"type": "string"},
            "mime_type": {"type": "string"},
        },
        "required": ["content"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"content": str}, optional={"mime_type": str})
        mime_type = require_nonempty(args.get("mime_type", "text/plain;charset=utf-8"), "mime_type")
        payload = args["content"].encode("utf-8")
        if len(payload) > self.ctx.max_output_bytes:
            raise ToolArgumentError(
                f"clipboard content exceeds {self.ctx.max_output_bytes} byte limit"
            )
        argv = ["wl-copy", "--type", mime_type]
        intent = Intent(
            self.name,
            Lane.CLIPBOARD,
            mime_type,
            {"sensitive": True, "mime_type": mime_type, "bytes": len(payload), "argv": argv},
        )

        async def run() -> ToolResult:
            result = await run_subprocess(
                argv,
                cwd=self.ctx.cwd,
                env=self.ctx.env,
                timeout=self.ctx.timeout_s,
                max_output_bytes=self.ctx.max_output_bytes,
                stdin=payload,
            )
            if result.ok:
                result.data = {"mime_type": mime_type, "bytes_written": len(payload)}
            return result

        return ToolPlan(intent, run, f"Write {len(payload)} bytes to the clipboard")


ReadTool = ClipboardReadTool
WriteTool = ClipboardWriteTool
