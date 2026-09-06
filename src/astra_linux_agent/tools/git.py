"""Thin, parseable wrappers around the Git command-line interface."""

from __future__ import annotations

from pathlib import Path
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


class GitTool(Tool):
    """Shared Git plan helpers."""

    def _repo(self, args: dict[str, Any]) -> Path:
        return resolve_path(self.ctx, args.get("cwd"))

    def _intent(
        self, repo: Path, details: dict[str, Any] | None = None, *, resource: str | None = None
    ) -> Intent:
        return Intent(self.name, Lane.GIT, resource or str(repo), details or {})

    async def _git(self, repo: Path, arguments: list[str]) -> ToolResult:
        return await run_subprocess(
            ["git", *arguments],
            cwd=repo,
            env=self.ctx.env,
            timeout=self.ctx.timeout_s,
            max_output_bytes=self.ctx.max_output_bytes,
        )


class GitStatusTool(GitTool):
    name = "git.status"
    description = "Return parseable repository branch and worktree status."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"cwd": {"type": "string"}},
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"cwd": str})
        repo = self._repo(args)
        intent = self._intent(repo, {"argv": ["git", "status", "--porcelain=v1", "-z"]})

        async def run() -> ToolResult:
            result = await self._git(repo, ["status", "--porcelain=v1", "-z", "--branch"])
            if not result.ok:
                return result
            records = result.data["stdout"].split("\0")
            branch: str | None = None
            entries: list[dict[str, str]] = []
            index = 0
            while index < len(records):
                record = records[index]
                index += 1
                if not record:
                    continue
                if record.startswith("## "):
                    branch = record[3:]
                    continue
                if len(record) < 3:
                    continue
                entry = {"index": record[0], "worktree": record[1], "path": record[3:]}
                if record[:2] in {"R ", "C ", "RM", "CM"} and index < len(records):
                    entry["original_path"] = records[index]
                    index += 1
                entries.append(entry)
            result.data = {"repo": str(repo), "branch": branch, "entries": entries}
            return result

        return ToolPlan(intent, run, f"Inspect Git status in {repo}")


class GitLogTool(GitTool):
    name = "git.log"
    description = "Return a bounded, structured Git commit log."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "cwd": {"type": "string"},
            "max_count": {"type": "integer", "minimum": 1, "maximum": 1000},
            "revision": {"type": "string"},
        },
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"cwd": str, "max_count": int, "revision": str})
        repo = self._repo(args)
        count = bounded_int(args.get("max_count", 20), "max_count", minimum=1, maximum=1000)
        revision = args.get("revision")
        if revision is not None:
            require_nonempty(revision, "revision")
        git_args = [
            "log",
            f"--max-count={count}",
            "--format=%H%x1f%P%x1f%an%x1f%ae%x1f%aI%x1f%s%x1e",
        ]
        if revision:
            git_args.append(revision)
        intent = self._intent(repo, {"argv": ["git", *git_args]})

        async def run() -> ToolResult:
            result = await self._git(repo, git_args)
            if not result.ok:
                return result
            commits: list[dict[str, Any]] = []
            for record in result.data["stdout"].split("\x1e"):
                record = record.strip("\n")
                if not record:
                    continue
                fields = record.split("\x1f", maxsplit=5)
                if len(fields) != 6:
                    continue
                commit, parents, author, email, authored_at, subject = fields
                commits.append(
                    {
                        "commit": commit,
                        "parents": parents.split(),
                        "author": author,
                        "email": email,
                        "authored_at": authored_at,
                        "subject": subject,
                    }
                )
            result.data = {"repo": str(repo), "commits": commits}
            return result

        return ToolPlan(intent, run, f"Read up to {count} commits from {repo}")


class GitDiffTool(GitTool):
    name = "git.diff"
    description = "Return a bounded Git diff."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "cwd": {"type": "string"},
            "staged": {"type": "boolean"},
            "revision": {"type": "string"},
            "paths": {"type": "array", "items": {"type": "string"}},
        },
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(
            args, optional={"cwd": str, "staged": bool, "revision": str, "paths": list}
        )
        repo = self._repo(args)
        paths = _string_list(args.get("paths", []), "paths")
        revision = args.get("revision")
        if revision is not None:
            require_nonempty(revision, "revision")
        git_args = ["diff", "--no-ext-diff", "--no-color"]
        if args.get("staged", False):
            git_args.append("--cached")
        if revision:
            git_args.append(revision)
        if paths:
            git_args.extend(["--", *paths])
        intent = self._intent(repo, {"argv": ["git", *git_args], "paths": paths})

        async def run() -> ToolResult:
            result = await self._git(repo, git_args)
            if result.ok:
                result.data = {"repo": str(repo), "diff": result.data["stdout"]}
            return result

        return ToolPlan(intent, run, f"Read Git diff in {repo}")


class GitBranchTool(GitTool):
    name = "git.branch"
    description = "List local Git branches and their upstreams."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"cwd": {"type": "string"}, "all": {"type": "boolean"}},
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"cwd": str, "all": bool})
        repo = self._repo(args)
        git_args = [
            "branch",
            "--format=%(refname:short)%00%(HEAD)%00%(upstream:short)%00%(objectname)",
        ]
        if args.get("all", False):
            git_args.append("--all")
        intent = self._intent(repo, {"argv": ["git", *git_args]})

        async def run() -> ToolResult:
            result = await self._git(repo, git_args)
            if not result.ok:
                return result
            branches: list[dict[str, Any]] = []
            for line in result.data["stdout"].splitlines():
                fields = line.split("\0")
                if len(fields) == 4:
                    branches.append(
                        {
                            "name": fields[0],
                            "current": fields[1] == "*",
                            "upstream": fields[2] or None,
                            "commit": fields[3],
                        }
                    )
            result.data = {"repo": str(repo), "branches": branches}
            return result

        return ToolPlan(intent, run, f"List Git branches in {repo}")


class GitAddTool(GitTool):
    name = "git.add"
    description = "Stage selected paths in a Git repository."
    level_hint = "write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "cwd": {"type": "string"},
            "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        },
        "required": ["paths"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"paths": list}, optional={"cwd": str})
        paths = _string_list(args["paths"], "paths", allow_empty=False)
        repo = self._repo(args)
        git_args = ["add", "--", *paths]
        intent = self._intent(repo, {"argv": ["git", *git_args], "paths": paths})

        async def run() -> ToolResult:
            result = await self._git(repo, git_args)
            if result.ok:
                result.data = {"repo": str(repo), "staged": paths}
            return result

        return ToolPlan(intent, run, f"Stage {len(paths)} path(s) in {repo}")


class GitCommitTool(GitTool):
    name = "git.commit"
    description = "Create a Git commit from the staged index."
    level_hint = "write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "cwd": {"type": "string"},
            "message": {"type": "string", "minLength": 1},
        },
        "required": ["message"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"message": str}, optional={"cwd": str})
        message = require_nonempty(args["message"], "message")
        repo = self._repo(args)
        git_args = ["commit", "-m", message]
        intent = self._intent(repo, {"argv": ["git", *git_args], "message": message})

        async def run() -> ToolResult:
            result = await self._git(repo, git_args)
            if result.ok:
                result.data = {"repo": str(repo), "output": result.data["stdout"]}
            return result

        return ToolPlan(intent, run, f"Commit staged changes in {repo}")


class GitPushTool(GitTool):
    name = "git.push"
    description = "Push a Git ref to a remote after explicit policy confirmation."
    level_hint = "network-write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "cwd": {"type": "string"},
            "remote": {"type": "string"},
            "branch": {"type": "string"},
            "set_upstream": {"type": "boolean"},
        },
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(
            args,
            optional={"cwd": str, "remote": str, "branch": str, "set_upstream": bool},
        )
        repo = self._repo(args)
        remote = require_nonempty(args.get("remote", "origin"), "remote")
        branch = args.get("branch")
        if branch is not None:
            require_nonempty(branch, "branch")
        git_args = ["push"]
        if args.get("set_upstream", False):
            if branch is None:
                raise ToolArgumentError("branch is required with set_upstream")
            git_args.append("--set-upstream")
        git_args.append(remote)
        if branch:
            git_args.append(branch)
        intent = Intent(
            "git.push",
            Lane.GIT,
            remote,
            {"argv": ["git", *git_args], "repo": str(repo), "branch": branch},
        )

        async def run() -> ToolResult:
            return await self._git(repo, git_args)

        return ToolPlan(intent, run, f"Push {branch or 'current branch'} to {remote}")


def _string_list(value: list[Any], name: str, *, allow_empty: bool = True) -> list[str]:
    if not allow_empty and not value:
        raise ToolArgumentError(f"{name} must not be empty")
    if not all(isinstance(item, str) and item for item in value):
        raise ToolArgumentError(f"{name} must contain only non-empty strings")
    return list(value)


StatusTool = GitStatusTool
LogTool = GitLogTool
DiffTool = GitDiffTool
BranchTool = GitBranchTool
AddTool = GitAddTool
CommitTool = GitCommitTool
PushTool = GitPushTool
