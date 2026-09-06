"""Structured systemd tools using parseable command output."""

from __future__ import annotations

import json
from typing import Any, ClassVar

from astra_linux_agent.policy.intent import Intent, Lane
from astra_linux_agent.tools.base import (
    Tool,
    ToolArgumentError,
    ToolPlan,
    ToolResult,
    bounded_int,
    require_nonempty,
    run_subprocess,
    validate_args,
)

_SCOPES = {"user", "system"}
_CONTROL_VERBS = {"start", "stop", "restart", "enable", "disable"}


def _scope(args: dict[str, Any]) -> str:
    scope = args.get("scope", "user")
    if scope not in _SCOPES:
        raise ToolArgumentError("scope must be 'user' or 'system'")
    return scope


def _systemctl(scope: str, *arguments: str) -> list[str]:
    scope_args = ["--user"] if scope == "user" else []
    return ["systemctl", *scope_args, *arguments]


class SystemdTool(Tool):
    async def _run(self, argv: list[str]) -> ToolResult:
        return await run_subprocess(
            argv,
            cwd=self.ctx.cwd,
            env=self.ctx.env,
            timeout=self.ctx.timeout_s,
            max_output_bytes=self.ctx.max_output_bytes,
        )


class SystemdStatusTool(SystemdTool):
    name = "systemd.status"
    description = "Return structured properties for a systemd unit."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "unit": {"type": "string", "minLength": 1},
            "scope": {"type": "string", "enum": sorted(_SCOPES)},
        },
        "required": ["unit"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"unit": str}, optional={"scope": str})
        unit = require_nonempty(args["unit"], "unit")
        scope = _scope(args)
        properties = [
            "Id",
            "Description",
            "LoadState",
            "ActiveState",
            "SubState",
            "UnitFileState",
            "MainPID",
            "ExecMainStatus",
            "ActiveEnterTimestamp",
        ]
        argv = _systemctl(scope, "show", unit, "--no-pager")
        for name in properties:
            argv.extend(["-p", name])
        intent = Intent(self.name, Lane.SERVICE, unit, {"scope": scope, "argv": argv})

        async def run() -> ToolResult:
            result = await self._run(argv)
            if result.ok:
                values = {}
                for line in result.data["stdout"].splitlines():
                    key, separator, value = line.partition("=")
                    if separator:
                        values[key] = value
                result.data = {"unit": unit, "scope": scope, "properties": values}
            return result

        return ToolPlan(intent, run, f"Inspect {scope} unit {unit}")


class SystemdListUnitsTool(SystemdTool):
    name = "systemd.list_units"
    description = "List systemd units using JSON output."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "scope": {"type": "string", "enum": sorted(_SCOPES)},
            "type": {"type": "string"},
            "state": {"type": "string"},
        },
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"scope": str, "type": str, "state": str})
        scope = _scope(args)
        argv = _systemctl(scope, "list-units", "--all", "--output=json", "--no-pager")
        if unit_type := args.get("type"):
            argv.append(f"--type={unit_type}")
        if state := args.get("state"):
            argv.append(f"--state={state}")
        intent = Intent(self.name, Lane.SERVICE, scope, {"scope": scope, "argv": argv})

        async def run() -> ToolResult:
            result = await self._run(argv)
            if not result.ok:
                return result
            try:
                units = json.loads(result.data["stdout"] or "[]")
            except json.JSONDecodeError as exc:
                return ToolResult(False, {"scope": scope}, f"invalid systemctl JSON: {exc}")
            result.data = {"scope": scope, "units": units}
            return result

        return ToolPlan(intent, run, f"List {scope} systemd units")


class SystemdJournalTool(SystemdTool):
    name = "systemd.journal"
    description = "Read a bounded systemd journal as JSON records."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "unit": {"type": "string", "minLength": 1},
            "scope": {"type": "string", "enum": sorted(_SCOPES)},
            "lines": {"type": "integer", "minimum": 1, "maximum": 10000},
        },
        "required": ["unit"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"unit": str}, optional={"scope": str, "lines": int})
        unit = require_nonempty(args["unit"], "unit")
        scope = _scope(args)
        lines = bounded_int(args.get("lines", 100), "lines", minimum=1, maximum=10000)
        argv = ["journalctl"]
        argv.extend(["--user-unit", unit] if scope == "user" else ["-u", unit])
        argv.extend(["-o", "json", "--no-pager", "-n", str(lines)])
        intent = Intent(self.name, Lane.SERVICE, unit, {"scope": scope, "argv": argv})

        async def run() -> ToolResult:
            result = await self._run(argv)
            if not result.ok:
                return result
            records: list[dict[str, Any]] = []
            try:
                for line in result.data["stdout"].splitlines():
                    if line:
                        records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                return ToolResult(False, {"unit": unit}, f"invalid journal JSON: {exc}")
            result.data = {"unit": unit, "scope": scope, "entries": records}
            return result

        return ToolPlan(intent, run, f"Read {lines} journal entries for {unit}")


class SystemdControlTool(SystemdTool):
    name = "systemd.control"
    description = "Start, stop, restart, enable, or disable a systemd unit."
    level_hint = "control"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "unit": {"type": "string", "minLength": 1},
            "verb": {"type": "string", "enum": sorted(_CONTROL_VERBS)},
            "scope": {"type": "string", "enum": sorted(_SCOPES)},
        },
        "required": ["unit", "verb"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"unit": str, "verb": str}, optional={"scope": str})
        unit = require_nonempty(args["unit"], "unit")
        verb = args["verb"]
        if verb not in _CONTROL_VERBS:
            raise ToolArgumentError(f"unsupported systemd control verb: {verb}")
        scope = _scope(args)
        argv = _systemctl(scope, verb, unit)
        intent = Intent(
            f"service.{verb}", Lane.SERVICE, unit, {"scope": scope, "argv": argv}
        )

        async def run() -> ToolResult:
            result = await self._run(argv)
            if result.ok:
                result.data = {"unit": unit, "scope": scope, "verb": verb}
            return result

        return ToolPlan(intent, run, f"{verb.capitalize()} {scope} unit {unit}")


StatusTool = SystemdStatusTool
ListUnitsTool = SystemdListUnitsTool
JournalTool = SystemdJournalTool
ControlTool = SystemdControlTool
