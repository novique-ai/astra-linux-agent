"""Policy-routed shell tools."""

from __future__ import annotations

import os
import shlex
import shutil
from typing import Any, ClassVar

from astra_linux_agent.policy.intent import Intent, Lane
from astra_linux_agent.tools.base import (
    Tool,
    ToolArgumentError,
    ToolPlan,
    ToolResult,
    bounded_int,
    require_nonempty,
    resolve_path,
    run_subprocess,
    validate_args,
)

_OPERATORS = {";", "&&", "||", "|"}


def parse_command(command: str) -> tuple[list[str], list[list[str]]]:
    """Tokenise a shell command and split its command vectors at control operators."""

    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        argv = list(lexer)
    except ValueError as exc:
        raise ToolArgumentError(f"invalid shell syntax: {exc}") from exc
    if not argv:
        raise ToolArgumentError("command must not be empty")

    commands: list[list[str]] = []
    current: list[str] = []
    for token in argv:
        if token in _OPERATORS:
            if not current:
                raise ToolArgumentError("shell operator is missing a command")
            commands.append(current)
            current = []
        else:
            current.append(token)
    if not current:
        raise ToolArgumentError("shell command cannot end with an operator")
    commands.append(current)
    return argv, commands


class ShellRunTool(Tool):
    name = "shell.run"
    description = "Run a shell command after policy approval."
    level_hint = "execute"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "minLength": 1},
            "cwd": {"type": "string"},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": 3600},
        },
        "required": ["command"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"command": str}, optional={"cwd": str, "timeout_s": int})
        command = require_nonempty(args["command"], "command")
        argv, commands = parse_command(command)
        cwd = resolve_path(self.ctx, args.get("cwd"))
        timeout = self.ctx.timeout_s
        if "timeout_s" in args:
            timeout = float(bounded_int(args["timeout_s"], "timeout_s", minimum=1, maximum=3600))
        intent = Intent(
            action=self.name,
            lane=Lane.SHELL,
            resource=os.path.basename(argv[0]),
            details={"argv": argv, "commands": commands, "cwd": str(cwd)},
            raw=command,
        )

        async def run() -> ToolResult:
            return await run_subprocess(
                ["/bin/sh", "-c", command],
                cwd=cwd,
                env=self.ctx.env,
                timeout=timeout,
                max_output_bytes=self.ctx.max_output_bytes,
            )

        return ToolPlan(intent, run, f"Run shell command in {cwd}")


class ShellWhichTool(Tool):
    name = "shell.which"
    description = "Find an executable using the scrubbed child-process PATH."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"executable": {"type": "string", "minLength": 1}},
        "required": ["executable"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"executable": str})
        executable = require_nonempty(args["executable"], "executable")
        if os.path.basename(executable) != executable:
            raise ToolArgumentError("executable must be a command name, not a path")
        intent = Intent(self.name, Lane.SHELL, executable, {"argv": [executable]})

        async def run() -> ToolResult:
            path = shutil.which(executable, path=self.ctx.env.get("PATH") or os.environ.get("PATH"))
            if path is None:
                return ToolResult(False, {"executable": executable, "path": None}, "not found")
            return ToolResult(True, {"executable": executable, "path": path})

        return ToolPlan(intent, run, f"Locate executable {executable}")


RunTool = ShellRunTool
WhichTool = ShellWhichTool
