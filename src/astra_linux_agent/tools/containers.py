"""Structured Podman and Docker tools."""

from __future__ import annotations

import json
import os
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
    run_subprocess,
    validate_args,
)

_CONTROL_VERBS = {"start", "stop", "restart", "rm"}


class ContainerTool(Tool):
    def _engine(self) -> str | None:
        path = self.ctx.env.get("PATH") or os.environ.get("PATH")
        if shutil.which("podman", path=path):
            return "podman"
        if shutil.which("docker", path=path):
            return "docker"
        return None

    async def _run(self, arguments: list[str]) -> ToolResult:
        engine = self._engine()
        if engine is None:
            return ToolResult(False, {"engine": None}, "neither podman nor docker is available")
        result = await run_subprocess(
            [engine, *arguments],
            cwd=self.ctx.cwd,
            env=self.ctx.env,
            timeout=self.ctx.timeout_s,
            max_output_bytes=self.ctx.max_output_bytes,
        )
        result.data["engine"] = engine
        return result


class ContainersListTool(ContainerTool):
    name = "containers.list"
    description = "List Podman or Docker containers using JSON output."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"all": {"type": "boolean"}},
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"all": bool})
        arguments = ["ps"]
        if args.get("all", True):
            arguments.append("--all")
        arguments.extend(["--format", "json"])
        intent = Intent(self.name, Lane.CONTAINER, None, {"argv": arguments})

        async def run() -> ToolResult:
            result = await self._run(arguments)
            if not result.ok:
                return result
            try:
                containers = _json_records(result.data["stdout"])
            except json.JSONDecodeError as exc:
                return ToolResult(False, {"engine": result.data["engine"]}, str(exc))
            result.data = {"engine": result.data["engine"], "containers": containers}
            return result

        return ToolPlan(intent, run, "List containers")


class ContainersInspectTool(ContainerTool):
    name = "containers.inspect"
    description = "Inspect one container as JSON."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"container": {"type": "string", "minLength": 1}},
        "required": ["container"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"container": str})
        container = require_nonempty(args["container"], "container")
        arguments = ["inspect", "--format", "json", container]
        intent = Intent(self.name, Lane.CONTAINER, container, {"argv": arguments})

        async def run() -> ToolResult:
            result = await self._run(arguments)
            if not result.ok:
                return result
            try:
                inspection = json.loads(result.data["stdout"])
            except json.JSONDecodeError as exc:
                return ToolResult(False, {"container": container}, str(exc))
            result.data = {
                "engine": result.data["engine"],
                "container": container,
                "inspection": inspection,
            }
            return result

        return ToolPlan(intent, run, f"Inspect container {container}")


class ContainersLogsTool(ContainerTool):
    name = "containers.logs"
    description = "Read a bounded number of container log lines."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "container": {"type": "string", "minLength": 1},
            "lines": {"type": "integer", "minimum": 1, "maximum": 10000},
        },
        "required": ["container"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"container": str}, optional={"lines": int})
        container = require_nonempty(args["container"], "container")
        lines = bounded_int(args.get("lines", 100), "lines", minimum=1, maximum=10000)
        arguments = ["logs", "--tail", str(lines), container]
        intent = Intent(self.name, Lane.CONTAINER, container, {"argv": arguments})

        async def run() -> ToolResult:
            result = await self._run(arguments)
            if result.ok:
                result.data = {
                    "engine": result.data["engine"],
                    "container": container,
                    "logs": result.data["stdout"],
                }
            return result

        return ToolPlan(intent, run, f"Read logs for container {container}")


class ContainersControlTool(ContainerTool):
    name = "containers.control"
    description = "Start, stop, restart, or remove a container."
    level_hint = "control"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "container": {"type": "string", "minLength": 1},
            "verb": {"type": "string", "enum": sorted(_CONTROL_VERBS)},
            "force": {"type": "boolean"},
        },
        "required": ["container", "verb"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(
            args, required={"container": str, "verb": str}, optional={"force": bool}
        )
        container = require_nonempty(args["container"], "container")
        verb = args["verb"]
        if verb not in _CONTROL_VERBS:
            raise ToolArgumentError(f"unsupported container control verb: {verb}")
        if args.get("force", False) and verb != "rm":
            raise ToolArgumentError("force is only valid with rm")
        arguments = [verb]
        if verb == "rm" and args.get("force", False):
            arguments.append("--force")
        arguments.append(container)
        intent = Intent(
            f"container.{verb}", Lane.CONTAINER, container, {"argv": arguments}
        )

        async def run() -> ToolResult:
            result = await self._run(arguments)
            if result.ok:
                result.data = {
                    "engine": result.data["engine"],
                    "container": container,
                    "verb": verb,
                }
            return result

        return ToolPlan(intent, run, f"{verb.capitalize()} container {container}")


def _json_records(output: str) -> list[Any]:
    stripped = output.strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return [json.loads(line) for line in stripped.splitlines()]
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        return [parsed]
    return [parsed]


ListTool = ContainersListTool
InspectTool = ContainersInspectTool
LogsTool = ContainersLogsTool
ControlTool = ContainersControlTool
