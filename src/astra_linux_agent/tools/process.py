"""Structured process inspection and signalling tools."""

from __future__ import annotations

import os
import pwd
import signal
from pathlib import Path
from typing import Any, ClassVar

from astra_linux_agent.policy.intent import Intent, Lane
from astra_linux_agent.tools.base import (
    Tool,
    ToolArgumentError,
    ToolPlan,
    ToolResult,
    bounded_int,
    validate_args,
)

_SIGNALS = {
    "HUP": signal.SIGHUP,
    "INT": signal.SIGINT,
    "KILL": signal.SIGKILL,
    "TERM": signal.SIGTERM,
    "STOP": signal.SIGSTOP,
    "CONT": signal.SIGCONT,
    "USR1": signal.SIGUSR1,
    "USR2": signal.SIGUSR2,
}


class ProcTool(Tool):
    def __init__(self, ctx: Any, proc_root: Path = Path("/proc")) -> None:
        super().__init__(ctx)
        self.proc_root = proc_root

    def _read_process(self, pid: int) -> dict[str, Any]:
        directory = self.proc_root / str(pid)
        stat_text = (directory / "stat").read_text(errors="replace")
        close_paren = stat_text.rfind(")")
        if close_paren < 0:
            raise ValueError("invalid proc stat record")
        comm = stat_text[stat_text.find("(") + 1 : close_paren]
        fields = stat_text[close_paren + 2 :].split()
        if len(fields) < 22:
            raise ValueError("incomplete proc stat record")
        state = fields[0]
        ppid = int(fields[1])
        start_ticks = int(fields[19])
        rss_pages = int(fields[21])

        status = _parse_status(directory / "status")
        uid = int(status.get("Uid", str(directory.stat().st_uid)).split()[0])
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        rss = _rss_bytes(status, rss_pages)
        cmdline = (directory / "cmdline").read_bytes().replace(b"\0", b" ").strip()
        command = cmdline.decode("utf-8", errors="replace") or comm
        start = _boot_time(self.proc_root) + start_ticks / os.sysconf("SC_CLK_TCK")
        return {
            "pid": pid,
            "ppid": ppid,
            "user": user,
            "cmdline": command,
            "rss": rss,
            "state": state,
            "start": start,
        }


class ProcessListTool(ProcTool):
    name = "process.list"
    description = "List processes by reading procfs directly."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 10000}},
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"limit": int})
        limit = bounded_int(args.get("limit", 1000), "limit", minimum=1, maximum=10000)
        intent = Intent(self.name, Lane.PROCESS, None, {"limit": limit})

        async def run() -> ToolResult:
            processes: list[dict[str, Any]] = []
            try:
                pids = sorted(
                    int(item.name) for item in self.proc_root.iterdir() if item.name.isdigit()
                )
            except OSError as exc:
                return ToolResult(False, {"processes": []}, str(exc))
            for pid in pids:
                if len(processes) >= limit:
                    break
                try:
                    processes.append(self._read_process(pid))
                except (OSError, ValueError, ProcessLookupError):
                    continue
            return ToolResult(
                True,
                {"processes": processes},
                truncated=len(pids) > len(processes) and len(processes) >= limit,
            )

        return ToolPlan(intent, run, "List running processes")


class ProcessInfoTool(ProcTool):
    name = "process.info"
    description = "Read details for one process from procfs."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"pid": {"type": "integer", "minimum": 1}},
        "required": ["pid"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"pid": int})
        pid = bounded_int(args["pid"], "pid", minimum=1, maximum=2**31 - 1)
        intent = Intent(self.name, Lane.PROCESS, str(pid), {"pid": pid})

        async def run() -> ToolResult:
            try:
                return ToolResult(True, {"process": self._read_process(pid)})
            except (OSError, ValueError) as exc:
                return ToolResult(False, {"pid": pid}, str(exc))

        return ToolPlan(intent, run, f"Inspect process {pid}")


class ProcessSignalTool(Tool):
    name = "process.signal"
    description = "Send a named POSIX signal to a process other than PID 1."
    level_hint = "control"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pid": {"type": "integer", "minimum": 2},
            "signal": {"type": "string", "enum": sorted(_SIGNALS)},
        },
        "required": ["pid", "signal"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"pid": int, "signal": str})
        pid = bounded_int(args["pid"], "pid", minimum=2, maximum=2**31 - 1)
        signal_name = args["signal"].upper().removeprefix("SIG")
        if signal_name not in _SIGNALS:
            raise ToolArgumentError(f"unsupported signal: {args['signal']}")
        signal_number = _SIGNALS[signal_name]
        intent = Intent(
            self.name,
            Lane.PROCESS,
            str(pid),
            {"pid": pid, "signal": signal_name, "signal_number": signal_number.value},
        )

        async def run() -> ToolResult:
            try:
                os.kill(pid, signal_number)
                return ToolResult(True, {"pid": pid, "signal": signal_name})
            except OSError as exc:
                return ToolResult(False, {"pid": pid, "signal": signal_name}, str(exc))

        return ToolPlan(intent, run, f"Send SIG{signal_name} to process {pid}")


def _parse_status(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(errors="replace").splitlines():
        key, separator, value = line.partition(":")
        if separator:
            values[key] = value.strip()
    return values


def _rss_bytes(status: dict[str, str], pages: int) -> int:
    vm_rss = status.get("VmRSS")
    if vm_rss:
        try:
            return int(vm_rss.split()[0]) * 1024
        except (ValueError, IndexError):
            pass
    return pages * os.sysconf("SC_PAGE_SIZE")


def _boot_time(proc_root: Path) -> float:
    try:
        for line in (proc_root / "stat").read_text(errors="replace").splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except OSError:
        pass
    return 0.0


ListTool = ProcessListTool
InfoTool = ProcessInfoTool
SignalTool = ProcessSignalTool
