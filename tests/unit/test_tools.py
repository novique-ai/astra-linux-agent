"""Unit tests for the structured Linux tool layer."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from astra_linux_agent.policy.intent import Lane
from astra_linux_agent.tools.base import ToolArgumentError, ToolContext, run_subprocess
from astra_linux_agent.tools.filesystem import FsReadTool, FsWriteTool
from astra_linux_agent.tools.git import GitLogTool, GitStatusTool
from astra_linux_agent.tools.process import ProcessInfoTool, ProcessListTool, ProcessSignalTool
from astra_linux_agent.tools.registry import default_registry
from astra_linux_agent.tools.shell import ShellRunTool


@pytest.fixture
def context(tmp_path: Path) -> ToolContext:
    return ToolContext(
        workspace_roots=[tmp_path],
        env={},
        cwd=tmp_path,
        timeout_s=2,
        max_output_bytes=128,
    )


def test_argument_validation_is_strict(context: ToolContext) -> None:
    tool = ShellRunTool(context)
    with pytest.raises(ToolArgumentError, match="missing required"):
        tool.plan({})
    with pytest.raises(ToolArgumentError, match="unknown argument"):
        tool.plan({"command": "true", "surprise": True})
    with pytest.raises(ToolArgumentError, match="invalid shell syntax"):
        tool.plan({"command": "echo 'unterminated"})
    with pytest.raises(ToolArgumentError, match="between"):
        tool.plan({"command": "true", "timeout_s": 0})
    with pytest.raises(ToolArgumentError, match="between"):
        ProcessSignalTool(context).plan({"pid": 1, "signal": "TERM"})


def test_shell_intent_uses_shlex_for_chains_and_sudo(context: ToolContext) -> None:
    command = "sudo -u nobody printf '%s' 'hello world' && echo done | sed s/d/D/; true"
    plan = ShellRunTool(context).plan({"command": command})

    assert plan.intent.action == "shell.run"
    assert plan.intent.lane is Lane.SHELL
    assert plan.intent.resource == "sudo"
    assert plan.intent.raw == command
    assert plan.intent.details["argv"] == [
        "sudo",
        "-u",
        "nobody",
        "printf",
        "%s",
        "hello world",
        "&&",
        "echo",
        "done",
        "|",
        "sed",
        "s/d/D/",
        ";",
        "true",
    ]
    assert plan.intent.details["commands"] == [
        ["sudo", "-u", "nobody", "printf", "%s", "hello world"],
        ["echo", "done"],
        ["sed", "s/d/D/"],
        ["true"],
    ]


@pytest.mark.asyncio
async def test_run_subprocess_scrubs_host_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    code = "import os; print(os.environ.get('OPENAI_API_KEY', 'missing'))"
    result = await run_subprocess(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={},
        timeout=2,
        max_output_bytes=100,
    )

    assert result.ok
    assert result.data["stdout"] == "missing\n"


@pytest.mark.asyncio
async def test_run_subprocess_allows_explicit_env(tmp_path: Path) -> None:
    code = "import os; print(os.environ['EXPLICIT_TOOL_VALUE'])"
    result = await run_subprocess(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={"EXPLICIT_TOOL_VALUE": "allowed"},
        timeout=2,
        max_output_bytes=100,
    )

    assert result.ok
    assert result.data["stdout"] == "allowed\n"


@pytest.mark.asyncio
async def test_run_subprocess_marks_large_output_truncated(tmp_path: Path) -> None:
    result = await run_subprocess(
        [sys.executable, "-c", "print('x' * 1000)"],
        cwd=tmp_path,
        env={},
        timeout=2,
        max_output_bytes=32,
    )

    assert result.ok
    assert result.truncated
    assert len(result.data["stdout"].encode()) == 32


@pytest.mark.asyncio
async def test_run_subprocess_timeout_kills_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child-survived"
    child_code = f"import time; time.sleep(0.5); open({str(marker)!r}, 'w').write('bad')"
    parent_code = (
        "import subprocess,sys,time; "
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); time.sleep(10)"
    )
    result = await run_subprocess(
        [sys.executable, "-c", parent_code],
        cwd=tmp_path,
        env={},
        timeout=0.1,
        max_output_bytes=100,
    )
    await asyncio.sleep(0.7)

    assert not result.ok
    assert "timed out" in (result.error or "")
    assert not marker.exists()


@pytest.mark.asyncio
async def test_filesystem_paths_resolve_and_read_is_bounded(context: ToolContext) -> None:
    nested = context.cwd / "nested"
    nested.mkdir()
    target = nested / "message.txt"
    target.write_text("abcdefghij")

    plan = FsReadTool(context).plan({"path": "nested/../nested/message.txt", "max_bytes": 4})
    result = await plan.run()

    assert plan.intent.resource == str(target.resolve())
    assert result.ok
    assert result.data["content"] == "abcd"
    assert result.data["binary"] is False
    assert result.truncated


@pytest.mark.asyncio
async def test_filesystem_read_detects_binary(context: ToolContext) -> None:
    target = context.cwd / "binary.dat"
    target.write_bytes(b"a\x00b")

    result = await FsReadTool(context).plan({"path": str(target)}).run()

    assert result.ok
    assert result.data["binary"] is True
    assert result.data["content_base64"] == "YQBi"
    assert "content" not in result.data


@pytest.mark.asyncio
async def test_filesystem_write_does_not_run_during_planning(context: ToolContext) -> None:
    target = context.cwd / "planned.txt"
    plan = FsWriteTool(context).plan({"path": "planned.txt", "content": "ready"})

    assert not target.exists()
    assert plan.intent.lane is Lane.FILESYSTEM
    assert plan.intent.resource == str(target)
    result = await plan.run()
    assert result.ok
    assert target.read_text() == "ready"


def _make_fake_process(proc_root: Path, pid: int) -> None:
    process_root = proc_root / str(pid)
    process_root.mkdir(parents=True)
    stat_fields = ["S", "1", *(["0"] * 17), "100", "0", "2"]
    (process_root / "stat").write_text(f"{pid} (worker process) {' '.join(stat_fields)}\n")
    (process_root / "status").write_text(f"Name:\tworker\nUid:\t{os.getuid()}\nVmRSS:\t12 kB\n")
    (process_root / "cmdline").write_bytes(b"python\0worker.py\0")


@pytest.mark.asyncio
async def test_process_tools_parse_injected_proc_tree(context: ToolContext, tmp_path: Path) -> None:
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "stat").write_text("cpu 1 2 3\nbtime 1000\n")
    _make_fake_process(proc_root, 42)

    listed = await ProcessListTool(context, proc_root=proc_root).plan({}).run()
    info = await ProcessInfoTool(context, proc_root=proc_root).plan({"pid": 42}).run()

    assert listed.ok
    assert listed.data["processes"] == [info.data["process"]]
    process = info.data["process"]
    assert process["pid"] == 42
    assert process["ppid"] == 1
    assert process["cmdline"] == "python worker.py"
    assert process["rss"] == 12 * 1024
    assert process["state"] == "S"
    assert process["start"] > 1000


def test_registry_schema_shape_and_names(context: ToolContext) -> None:
    registry = default_registry(context)
    schemas = registry.schemas()

    assert len(registry.names()) == 30
    assert registry.names()[0:2] == ["shell.run", "shell.which"]
    assert set(registry.names()) == {schema["name"] for schema in schemas}
    assert all(set(schema) == {"type", "name", "description", "parameters"} for schema in schemas)
    assert all(schema["type"] == "function" for schema in schemas)
    assert all(schema["parameters"]["type"] == "object" for schema in schemas)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.mark.asyncio
async def test_git_tools_use_real_temporary_repository(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test User")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    tracked = tmp_path / "tracked.txt"
    tracked.write_text("one\n")
    _git(tmp_path, "add", "tracked.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    tracked.write_text("one\ntwo\n")
    context = ToolContext([tmp_path], {}, tmp_path, 5, 10_000)

    status = await GitStatusTool(context).plan({}).run()
    log = await GitLogTool(context).plan({"max_count": 1}).run()

    assert status.ok
    assert status.data["entries"] == [
        {"index": " ", "worktree": "M", "path": "tracked.txt"}
    ]
    assert log.ok
    assert len(log.data["commits"]) == 1
    assert log.data["commits"][0]["subject"] == "initial"
    assert log.data["commits"][0]["author"] == "Test User"
