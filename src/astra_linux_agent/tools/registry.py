"""Registration and Responses API schemas for structured tools."""

from __future__ import annotations

from typing import Any

from astra_linux_agent.tools.base import Tool, ToolArgumentError, ToolContext
from astra_linux_agent.tools.clipboard import ClipboardReadTool, ClipboardWriteTool
from astra_linux_agent.tools.containers import (
    ContainersControlTool,
    ContainersInspectTool,
    ContainersListTool,
    ContainersLogsTool,
)
from astra_linux_agent.tools.filesystem import (
    FsDeleteTool,
    FsListTool,
    FsMkdirTool,
    FsMoveTool,
    FsReadTool,
    FsSearchTool,
    FsStatTool,
    FsWriteTool,
)
from astra_linux_agent.tools.git import (
    GitAddTool,
    GitBranchTool,
    GitCommitTool,
    GitDiffTool,
    GitLogTool,
    GitPushTool,
    GitStatusTool,
)
from astra_linux_agent.tools.process import ProcessInfoTool, ProcessListTool, ProcessSignalTool
from astra_linux_agent.tools.shell import ShellRunTool, ShellWhichTool
from astra_linux_agent.tools.systemd import (
    SystemdControlTool,
    SystemdJournalTool,
    SystemdListUnitsTool,
    SystemdStatusTool,
)


class ToolRegistry:
    """An ordered, unique collection of model-facing tools."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if not isinstance(tool, Tool):
            raise TypeError("tool must be a Tool instance")
        if tool.name in self._tools:
            raise ToolArgumentError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"unknown tool: {name}") from exc

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in self._tools.values()
        ]


def default_registry(ctx: ToolContext) -> ToolRegistry:
    """Build the standard structured Linux tool registry."""

    registry = ToolRegistry()
    tool_types: tuple[type[Tool], ...] = (
        ShellRunTool,
        ShellWhichTool,
        FsReadTool,
        FsListTool,
        FsStatTool,
        FsWriteTool,
        FsMkdirTool,
        FsMoveTool,
        FsDeleteTool,
        FsSearchTool,
        GitStatusTool,
        GitLogTool,
        GitDiffTool,
        GitBranchTool,
        GitAddTool,
        GitCommitTool,
        GitPushTool,
        ProcessListTool,
        ProcessInfoTool,
        ProcessSignalTool,
        SystemdStatusTool,
        SystemdListUnitsTool,
        SystemdJournalTool,
        SystemdControlTool,
        ContainersListTool,
        ContainersInspectTool,
        ContainersLogsTool,
        ContainersControlTool,
        ClipboardReadTool,
        ClipboardWriteTool,
    )
    for tool_type in tool_types:
        registry.register(tool_type(ctx))
    return registry
