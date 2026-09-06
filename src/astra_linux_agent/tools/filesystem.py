"""Pure-Python structured filesystem tools."""

from __future__ import annotations

import base64
import re
import shutil
import stat as stat_module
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
    validate_args,
)


def _path_intent(action: str, path: Path, details: dict[str, Any] | None = None) -> Intent:
    return Intent(action, Lane.FILESYSTEM, str(path), details or {})


def _exception_result(path: Path, exc: OSError) -> ToolResult:
    return ToolResult(False, {"path": str(path)}, str(exc))


class FsReadTool(Tool):
    name = "fs.read"
    description = "Read a bounded amount of a text or binary file."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1},
            "max_bytes": {"type": "integer", "minimum": 0},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"path": str}, optional={"max_bytes": int})
        path = resolve_path(self.ctx, require_nonempty(args["path"], "path"))
        limit = self.ctx.max_output_bytes
        if "max_bytes" in args:
            limit = bounded_int(
                args["max_bytes"], "max_bytes", minimum=0, maximum=self.ctx.max_output_bytes
            )
        intent = _path_intent(self.name, path, {"max_bytes": limit})

        async def run() -> ToolResult:
            try:
                with path.open("rb") as handle:
                    payload = handle.read(limit + 1)
                truncated = len(payload) > limit
                payload = payload[:limit]
                binary = b"\x00" in payload
                data: dict[str, Any] = {
                    "path": str(path),
                    "size": path.stat().st_size,
                    "binary": binary,
                }
                if binary:
                    data["content_base64"] = base64.b64encode(payload).decode("ascii")
                else:
                    data["content"] = payload.decode("utf-8", errors="replace")
                return ToolResult(True, data, truncated=truncated)
            except OSError as exc:
                return _exception_result(path, exc)

        return ToolPlan(intent, run, f"Read {path}")


class FsListTool(Tool):
    name = "fs.list"
    description = "List directory entries with basic type and size metadata."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "include_hidden": {"type": "boolean"},
        },
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, optional={"path": str, "include_hidden": bool})
        path = resolve_path(self.ctx, args.get("path"))
        include_hidden = args.get("include_hidden", False)
        intent = _path_intent(self.name, path)

        async def run() -> ToolResult:
            try:
                entries: list[dict[str, Any]] = []
                for child in sorted(path.iterdir(), key=lambda item: item.name):
                    if not include_hidden and child.name.startswith("."):
                        continue
                    child_stat = child.lstat()
                    entries.append(
                        {
                            "name": child.name,
                            "path": str(child),
                            "type": (
                                "symlink"
                                if child.is_symlink()
                                else "directory"
                                if child.is_dir()
                                else "file"
                            ),
                            "size": child_stat.st_size,
                        }
                    )
                return ToolResult(True, {"path": str(path), "entries": entries})
            except OSError as exc:
                return _exception_result(path, exc)

        return ToolPlan(intent, run, f"List {path}")


class FsStatTool(Tool):
    name = "fs.stat"
    description = "Return filesystem metadata without following a final symlink."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"path": {"type": "string", "minLength": 1}},
        "required": ["path"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"path": str})
        path = resolve_path(self.ctx, require_nonempty(args["path"], "path"))
        intent = _path_intent(self.name, path)

        async def run() -> ToolResult:
            try:
                info = path.lstat()
                data = {
                    "path": str(path),
                    "size": info.st_size,
                    "mode": stat_module.filemode(info.st_mode),
                    "uid": info.st_uid,
                    "gid": info.st_gid,
                    "mtime": info.st_mtime,
                    "is_file": stat_module.S_ISREG(info.st_mode),
                    "is_dir": stat_module.S_ISDIR(info.st_mode),
                    "is_symlink": stat_module.S_ISLNK(info.st_mode),
                }
                return ToolResult(True, data)
            except OSError as exc:
                return _exception_result(path, exc)

        return ToolPlan(intent, run, f"Stat {path}")


class FsWriteTool(Tool):
    name = "fs.write"
    description = "Write UTF-8 text to a file, optionally appending or creating parents."
    level_hint = "write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1},
            "content": {"type": "string"},
            "append": {"type": "boolean"},
            "create_parents": {"type": "boolean"},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(
            args,
            required={"path": str, "content": str},
            optional={"append": bool, "create_parents": bool},
        )
        path = resolve_path(self.ctx, require_nonempty(args["path"], "path"))
        content = args["content"]
        append = args.get("append", False)
        create_parents = args.get("create_parents", False)
        encoded = content.encode("utf-8")
        intent = _path_intent(
            self.name,
            path,
            {"bytes": len(encoded), "append": append, "create_parents": create_parents},
        )

        async def run() -> ToolResult:
            try:
                if create_parents:
                    path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("ab" if append else "wb") as handle:
                    handle.write(encoded)
                return ToolResult(True, {"path": str(path), "bytes_written": len(encoded)})
            except OSError as exc:
                return _exception_result(path, exc)

        return ToolPlan(intent, run, f"{'Append to' if append else 'Write'} {path}")


class FsMkdirTool(Tool):
    name = "fs.mkdir"
    description = "Create a directory."
    level_hint = "write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1},
            "parents": {"type": "boolean"},
            "exist_ok": {"type": "boolean"},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"path": str}, optional={"parents": bool, "exist_ok": bool})
        path = resolve_path(self.ctx, require_nonempty(args["path"], "path"))
        parents = args.get("parents", False)
        exist_ok = args.get("exist_ok", False)
        intent = _path_intent(self.name, path, {"parents": parents})

        async def run() -> ToolResult:
            try:
                path.mkdir(parents=parents, exist_ok=exist_ok)
                return ToolResult(True, {"path": str(path), "created": True})
            except OSError as exc:
                return _exception_result(path, exc)

        return ToolPlan(intent, run, f"Create directory {path}")


class FsMoveTool(Tool):
    name = "fs.move"
    description = "Move a file or directory without overwriting by default."
    level_hint = "write"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "minLength": 1},
            "destination": {"type": "string", "minLength": 1},
            "overwrite": {"type": "boolean"},
        },
        "required": ["source", "destination"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(
            args, required={"source": str, "destination": str}, optional={"overwrite": bool}
        )
        source = resolve_path(self.ctx, require_nonempty(args["source"], "source"))
        destination = resolve_path(
            self.ctx, require_nonempty(args["destination"], "destination")
        )
        overwrite = args.get("overwrite", False)
        intent = _path_intent(
            self.name,
            destination,
            {"source": str(source), "destination": str(destination), "overwrite": overwrite},
        )

        async def run() -> ToolResult:
            try:
                if destination.exists() and not overwrite:
                    return ToolResult(
                        False,
                        {"source": str(source), "destination": str(destination)},
                        "destination already exists",
                    )
                if destination.exists() and overwrite:
                    if destination.is_dir() and not destination.is_symlink():
                        shutil.rmtree(destination)
                    else:
                        destination.unlink()
                moved = Path(shutil.move(str(source), str(destination)))
                return ToolResult(
                    True, {"source": str(source), "destination": str(moved.resolve())}
                )
            except OSError as exc:
                return ToolResult(
                    False,
                    {"source": str(source), "destination": str(destination)},
                    str(exc),
                )

        return ToolPlan(intent, run, f"Move {source} to {destination}")


class FsDeleteTool(Tool):
    name = "fs.delete"
    description = "Delete a file, symlink, or directory. Recursive deletion is explicit."
    level_hint = "destructive"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1},
            "recursive": {"type": "boolean"},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(args, required={"path": str}, optional={"recursive": bool})
        path = resolve_path(self.ctx, require_nonempty(args["path"], "path"))
        recursive = args.get("recursive", False)
        if path == Path(path.anchor):
            raise ToolArgumentError("refusing to delete a filesystem root")
        intent = _path_intent(self.name, path, {"recursive": recursive})

        async def run() -> ToolResult:
            try:
                if path.is_dir() and not path.is_symlink():
                    if recursive:
                        shutil.rmtree(path)
                    else:
                        path.rmdir()
                else:
                    path.unlink()
                return ToolResult(True, {"path": str(path), "deleted": True})
            except OSError as exc:
                return _exception_result(path, exc)

        return ToolPlan(intent, run, f"Delete {path}")


class FsSearchTool(Tool):
    name = "fs.search"
    description = "Search bounded files by glob and regular expression."
    level_hint = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "pattern": {"type": "string", "minLength": 1},
            "glob": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 1000},
            "max_file_size": {"type": "integer", "minimum": 1},
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }

    def plan(self, args: dict[str, Any]) -> ToolPlan:
        validate_args(
            args,
            required={"pattern": str},
            optional={"path": str, "glob": str, "max_results": int, "max_file_size": int},
        )
        root = resolve_path(self.ctx, args.get("path"))
        pattern = require_nonempty(args["pattern"], "pattern")
        file_glob = args.get("glob", "**/*")
        max_results = bounded_int(
            args.get("max_results", 100), "max_results", minimum=1, maximum=1000
        )
        max_file_size = bounded_int(
            args.get("max_file_size", 1_000_000),
            "max_file_size",
            minimum=1,
            maximum=100_000_000,
        )
        try:
            expression = re.compile(pattern)
        except re.error as exc:
            raise ToolArgumentError(f"invalid regular expression: {exc}") from exc
        intent = _path_intent(
            self.name,
            root,
            {"pattern": pattern, "glob": file_glob, "max_results": max_results},
        )

        async def run() -> ToolResult:
            matches: list[dict[str, Any]] = []
            skipped = 0
            try:
                candidates = [root] if root.is_file() else root.glob(file_glob)
                for path in candidates:
                    if len(matches) >= max_results:
                        break
                    if not path.is_file() or {".git", "node_modules"} & set(path.parts):
                        continue
                    try:
                        if path.stat().st_size > max_file_size:
                            skipped += 1
                            continue
                        payload = path.read_bytes()
                    except OSError:
                        skipped += 1
                        continue
                    if b"\x00" in payload:
                        skipped += 1
                        continue
                    for line_number, line in enumerate(
                        payload.decode("utf-8", errors="replace").splitlines(), start=1
                    ):
                        if expression.search(line):
                            matches.append(
                                {"path": str(path), "line": line_number, "text": line}
                            )
                            if len(matches) >= max_results:
                                break
                return ToolResult(
                    True,
                    {"path": str(root), "matches": matches, "skipped_files": skipped},
                    truncated=len(matches) >= max_results,
                )
            except OSError as exc:
                return _exception_result(root, exc)

        return ToolPlan(intent, run, f"Search {root} for {pattern!r}")


ReadTool = FsReadTool
ListTool = FsListTool
StatTool = FsStatTool
WriteTool = FsWriteTool
MkdirTool = FsMkdirTool
MoveTool = FsMoveTool
DeleteTool = FsDeleteTool
SearchTool = FsSearchTool
