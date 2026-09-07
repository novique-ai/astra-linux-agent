"""Ordered, declarative policy rules loaded from TOML."""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .intent import Intent, Lane
from .model import ConsequenceLevel, Decision

_DEFAULT_POLICY_TOML = r"""
[policy]
workspace_roots = []
allowed_apps = ["firefox", "chromium", "google-chrome", "org.mozilla.firefox"]

[[rules]]
id = "credential-path"
lane = "*"
action = "*"
resource_glob = "@credential"
level = "PRIVILEGED"
decision = "DENY"
never_grantable = true
reason = "credential and secret-bearing paths are protected"

[[rules]]
id = "shell.disk-utility"
lane = "shell"
action = "shell.run"
command_names = ["dd", "mkfs*", "fdisk", "parted", "wipefs", "shred"]
level = "PRIVILEGED"
decision = "DENY"
never_grantable = true
reason = "raw disk and destructive storage utilities are prohibited"

[[rules]]
id = "shell.auth-firewall"
lane = "shell"
action = "shell.run"
command_names = ["iptables", "nft", "ufw", "passwd", "chpasswd", "usermod", "visudo", "su"]
level = "PRIVILEGED"
decision = "DENY"
never_grantable = true
reason = "authentication, account, and firewall mutation is prohibited"

[[rules]]
id = "shell.rm-recursive-outside-workspace"
lane = "shell"
action = "shell.run"
command_names = ["rm"]
argv_regex = "(?:^|\\s)-(?:[A-Za-z]*r[A-Za-z]*|-[^\\s]*recursive)(?:\\s|$)"
resource_glob = "@outside_workspace"
level = "PRIVILEGED"
decision = "DENY"
never_grantable = true
reason = "recursive removal outside configured workspace roots is prohibited"

[[rules]]
id = "shell.privileged-prefix"
lane = "shell"
action = "shell.run"
argv_regex = "^(?:[A-Za-z_][A-Za-z0-9_]*=[^ ]+\\s+)*(?:[^ ]*/)?(?:sudo|doas|pkexec)(?:\\s|$)"
level = "PRIVILEGED"
decision = "DENY"
reason = "privilege escalation is prohibited"

[[rules]]
id = "shell.package-manager"
lane = "shell"
action = "shell.run"
command_names = ["pacman", "apt", "apt-get", "dnf", "yum", "zypper", "brew"]
level = "PRIVILEGED"
decision = "DENY"
reason = "package manager changes require a separately governed path"

[[rules]]
id = "shell.pip-system-install"
lane = "shell"
action = "shell.run"
command_names = ["pip", "pip3"]
argv_regex = "(?:^|\\s)install(?:\\s|$).*?(?:^|\\s)--system(?:\\s|$)"
level = "PRIVILEGED"
decision = "DENY"
reason = "system Python package installation is prohibited"

[[rules]]
id = "shell.git-push"
lane = "shell"
action = "shell.run"
command_names = ["git"]
argv_regex = "(?:^|\\s)push(?:\\s|$)"
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "publishing git changes requires confirmation"

[[rules]]
id = "shell.gh-write"
lane = "shell"
action = "shell.run"
command_names = ["gh"]
argv_regex = "(?:^|\\s)(?:pr\\s+(?:create|merge)|repo\\s+(?:create|delete)|release)(?:\\s|$)"
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "GitHub mutation requires confirmation"

[[rules]]
id = "shell.http-write"
lane = "shell"
action = "shell.run"
command_names = ["curl", "wget"]
argv_regex = "(?:^|\\s)(?:-d|--data(?:-[^ ]+)?|-X\\s*(?:POST|PUT|DELETE)|--method(?:=|\\s)(?:POST|PUT|DELETE))(?:\\s|=|$)"
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "an outbound mutating HTTP request requires confirmation"

[[rules]]
id = "shell.mail"
lane = "shell"
action = "shell.run"
command_names = ["mail", "mailx", "sendmail"]
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "sending mail requires confirmation"

[[rules]]
id = "shell.systemctl-mutate"
lane = "shell"
action = "shell.run"
command_names = ["systemctl"]
argv_regex = "(?:^|\\s)(?:start|stop|enable|disable|restart)(?:\\s|$)"
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "changing service state requires confirmation"

[[rules]]
id = "shell.container-mutate"
lane = "shell"
action = "shell.run"
command_names = ["podman", "docker"]
argv_regex = "(?:^|\\s)(?:rm|rmi|prune|push)(?:\\s|$)"
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "destructive or publishing container operations require confirmation"

[[rules]]
id = "filesystem.write-inside-workspace"
lane = "filesystem"
action = "*.write"
resource_glob = "@inside_workspace"
level = "LOCAL"
decision = "CONFIRM"
reason = "writing inside a configured workspace requires confirmation"

[[rules]]
id = "filesystem.write-outside-workspace"
lane = "filesystem"
action = "*.write"
resource_glob = "@outside_workspace"
level = "PRIVILEGED"
decision = "DENY"
reason = "writing outside configured workspace roots is prohibited"

[[rules]]
id = "observe-read"
lane = "*"
action = "*.read"
level = "OBSERVE"
decision = "ALLOW"
reason = "read-only observation is allowed"

[[rules]]
id = "observe"
lane = "*"
action = "*.observe"
level = "OBSERVE"
decision = "ALLOW"
reason = "observation is allowed"

[[rules]]
id = "capture.screenshot"
lane = "capture"
action = "capture.screenshot"
level = "LOW"
decision = "ALLOW"
reason = "screenshots are low-consequence local observation"

[[rules]]
id = "desktop-low-risk"
lane = "*"
action = "desktop.*"
argv_regex = "^(?:focus(?:_window)?|switch_workspace|scroll|move|screenshot)$"
level = "LOW"
decision = "ALLOW"
reason = "non-mutating desktop navigation is allowed"

[[rules]]
id = "input-low-risk"
lane = "input"
action = "input.*"
argv_regex = "^(?:scroll|move|keypress)$"
level = "LOW"
decision = "ALLOW"
reason = "non-text input is low consequence"

[[rules]]
id = "desktop.launch-allowlisted"
lane = "desktop"
action = "desktop.launch"
resource_glob = "@allowed_app"
level = "LOW"
decision = "ALLOW"
reason = "launching an allowlisted application is allowed"

[[rules]]
id = "shell.unknown"
lane = "shell"
action = "shell.run"
level = "LOCAL"
decision = "CONFIRM"
reason = "unknown shell commands are never silently allowed"

[[rules]]
id = "browser.launch"
lane = "process"
action = "browser.launch"
level = "LOW"
decision = "ALLOW"
reason = "launching the agent's own loopback-only browser with a throwaway profile is local and reversible"

[[rules]]
id = "browser.connect"
lane = "network"
action = "browser.connect"
level = "LOW"
decision = "ALLOW"
reason = "connecting to the agent's own loopback CDP endpoint"

[[rules]]
id = "browser.read"
lane = "browser"
action = "browser.read"
level = "OBSERVE"
decision = "ALLOW"
reason = "reading page content is observation"

[[rules]]
id = "browser.navigate"
lane = "browser"
action = "browser.navigate"
level = "LOW"
decision = "ALLOW"
reason = "navigation inside the agent's own browser profile is low consequence"

[[rules]]
id = "browser.interact"
lane = "browser"
action = "browser.*"
level = "LOCAL"
decision = "ALLOW"
reason = "clicks and typing inside the agent's own throwaway browser profile; consequential web actions are governed by the access stage and Codex's approval mode"

[[rules]]
id = "input.pointer"
lane = "input"
action = "input.click"
level = "LOW"
decision = "ALLOW"
reason = "pointer actions are bounded by the access stage; what a click does inside an app cannot be classified from pixels"

[[rules]]
id = "input.pointer.double"
lane = "input"
action = "input.double_click"
level = "LOW"
decision = "ALLOW"
reason = "see input.pointer"

[[rules]]
id = "input.pointer.move"
lane = "input"
action = "input.move"
level = "LOW"
decision = "ALLOW"
reason = "hover only"

[[rules]]
id = "input.pointer.scroll"
lane = "input"
action = "input.scroll"
level = "LOW"
decision = "ALLOW"
reason = "scrolling is reversible"

[[rules]]
id = "input.pointer.drag"
lane = "input"
action = "input.drag"
level = "LOW"
decision = "ALLOW"
reason = "see input.pointer"

[[rules]]
id = "input.keyboard.type"
lane = "input"
action = "input.type"
level = "LOW"
decision = "ALLOW"
reason = "text typed into a non-terminal window; terminal input is inferred to shell.run and judged there"

[[rules]]
id = "input.keyboard.keypress"
lane = "input"
action = "input.keypress"
level = "LOW"
decision = "ALLOW"
reason = "key chords into a non-terminal window; terminal submission is inferred to shell.run"

[[rules]]
id = "desktop.observe"
lane = "desktop"
action = "desktop.observe*"
level = "OBSERVE"
decision = "ALLOW"
reason = "structured state is observation"

[[rules]]
id = "desktop.focus_window"
lane = "desktop"
action = "desktop.focus_window"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.move_window"
lane = "desktop"
action = "desktop.move_window"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.resize_window"
lane = "desktop"
action = "desktop.resize_window"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.set_floating"
lane = "desktop"
action = "desktop.set_floating"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.switch_workspace"
lane = "desktop"
action = "desktop.switch_workspace"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.launch"
lane = "desktop"
action = "desktop.launch"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.wait_stable"
lane = "desktop"
action = "desktop.wait_stable"
level = "LOW"
decision = "ALLOW"
reason = "window and workspace management is local and reversible; the access stage bounds it"

[[rules]]
id = "desktop.close-window"
lane = "desktop"
action = "desktop.close_window"
level = "LOCAL"
decision = "ALLOW"
reason = "graceful close requests let the app prompt for unsaved work; bounded by the access stage"

[[rules]]
id = "default"
lane = "*"
action = "*"
level = "CONSEQUENTIAL"
decision = "CONFIRM"
reason = "unclassified operations require confirmation"
"""

_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
_PREFIXES = frozenset({"sudo", "doas", "pkexec"})
_OPTIONS_WITH_VALUES = frozenset({"-u", "--user", "-g", "--group", "-h", "--host"})


def _level_value(value: str) -> ConsequenceLevel:
    try:
        return ConsequenceLevel[value.upper()]
    except KeyError:
        return ConsequenceLevel(int(value))


def _decision_value(value: str) -> Decision:
    try:
        return Decision[value.upper()]
    except KeyError:
        return Decision(value.casefold())


def _commands(intent: Intent) -> list[list[str]]:
    raw_commands = intent.details.get("commands")
    if isinstance(raw_commands, list):
        result = [
            [str(part) for part in command]
            for command in raw_commands
            if isinstance(command, (list, tuple)) and command
        ]
        if result:
            return result
    argv = intent.details.get("argv")
    if isinstance(argv, (list, tuple)) and argv:
        return [[str(part) for part in argv]]
    return []


def _effective_argv(command: list[str]) -> list[str]:
    index = 0
    while index < len(command) and _ASSIGNMENT_RE.match(command[index]):
        index += 1
    if index >= len(command) or Path(command[index]).name.casefold() not in _PREFIXES:
        return command[index:]
    index += 1
    while index < len(command) and command[index].startswith("-"):
        option = command[index].split("=", maxsplit=1)[0]
        index += 1
        if (
            option in _OPTIONS_WITH_VALUES
            and "=" not in command[index - 1]
            and index < len(command)
        ):
            index += 1
    return command[index:]


def _resolved(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path))).resolve(strict=False)


def _inside_any(path: str, roots: tuple[Path, ...]) -> bool:
    if not roots:
        return False
    if any(marker in path for marker in ("$", "`", "*", "?", "{", "}")):
        return False
    candidate = _resolved(path)
    return any(candidate == root or candidate.is_relative_to(root) for root in roots)


def _looks_like_path(value: str) -> bool:
    return bool(value) and not value.startswith("-") and value not in {".", ".."}


def _credential_path(value: str) -> bool:
    expanded = os.path.expanduser(value)
    path = Path(expanded)
    folded = expanded.casefold()
    name = path.name.casefold()
    home = Path.home().resolve(strict=False)
    resolved = path.resolve(strict=False)
    protected_dirs = (home / ".ssh", home / ".gnupg", home / ".aws")
    if any(resolved == item or resolved.is_relative_to(item) for item in protected_dirs):
        return True
    config = home / ".config"
    if (resolved == config or resolved.is_relative_to(config)) and name.startswith("credentials"):
        return True
    return (
        name.startswith(".env")
        or name.endswith((".pem", ".key"))
        or "token" in name
        or "/.ssh/" in folded
        or "/.gnupg/" in folded
        or "/.aws/" in folded
    )


@dataclass(frozen=True, slots=True)
class Rule:
    """One ordered policy rule.  All specified predicates must match."""

    id: str
    lane: Lane | str
    action: str
    level: ConsequenceLevel
    decision: Decision
    reason: str = ""
    resource_glob: str | None = None
    resource_regex: str | None = None
    command_names: frozenset[str] | None = None
    argv_regex: str | None = None
    never_grantable: bool = False


class RuleSet:
    """An ordered collection of rules plus path/app configuration."""

    def __init__(
        self,
        rules: list[Rule] | tuple[Rule, ...],
        *,
        workspace_roots: list[str | Path] | tuple[str | Path, ...] = (),
        allowed_apps: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.rules = tuple(rules)
        self.workspace_roots = tuple(_resolved(str(root)) for root in workspace_roots)
        self.allowed_apps = frozenset(app.casefold() for app in allowed_apps)

    @classmethod
    def from_toml(
        cls,
        path: str | Path,
        *,
        workspace_roots: list[str | Path] | tuple[str | Path, ...] | None = None,
    ) -> RuleSet:
        with Path(path).open("rb") as stream:
            return cls._from_data(tomllib.load(stream), workspace_roots=workspace_roots)

    @classmethod
    def _from_data(
        cls,
        data: dict[str, Any],
        *,
        workspace_roots: list[str | Path] | tuple[str | Path, ...] | None = None,
    ) -> RuleSet:
        policy = data.get("policy", {})
        configured_roots = policy.get("workspace_roots", data.get("workspace_roots", []))
        roots = configured_roots if workspace_roots is None else workspace_roots
        rules = []
        for item in data.get("rules", []):
            lane_value = str(item.get("lane", "*"))
            lane: Lane | str = "*" if lane_value == "*" else Lane(lane_value.casefold())
            command_names = item.get("command_names")
            rules.append(
                Rule(
                    id=str(item["id"]),
                    lane=lane,
                    action=str(item.get("action", "*")),
                    resource_glob=item.get("resource_glob"),
                    resource_regex=item.get("resource_regex"),
                    command_names=(
                        frozenset(str(name).casefold() for name in command_names)
                        if command_names
                        else None
                    ),
                    argv_regex=item.get("argv_regex"),
                    level=_level_value(str(item["level"])),
                    decision=_decision_value(str(item["decision"])),
                    never_grantable=bool(item.get("never_grantable", False)),
                    reason=str(item.get("reason", item["id"])),
                )
            )
        return cls(rules, workspace_roots=roots, allowed_apps=policy.get("allowed_apps", []))

    @classmethod
    def default(
        cls,
        *,
        workspace_roots: list[str | Path] | tuple[str | Path, ...] | None = None,
    ) -> RuleSet:
        # Source checkouts use the human-editable shipped config.  Wheels fall back
        # to the identical embedded TOML because the public config lives outside
        # the import package.
        source_config = Path(__file__).resolve().parents[3] / "config" / "policy.default.toml"
        if source_config.is_file():
            return cls.from_toml(source_config, workspace_roots=workspace_roots)
        return cls._from_data(tomllib.loads(_DEFAULT_POLICY_TOML), workspace_roots=workspace_roots)

    def find(self, intent: Intent) -> Rule:
        for rule in self.rules:
            if self._matches(rule, intent):
                return rule
        raise LookupError(f"no policy rule matched {intent.lane.value}:{intent.action}")

    def by_id(self, rule_id: str) -> Rule | None:
        return next((rule for rule in self.rules if rule.id == rule_id), None)

    def _matches(self, rule: Rule, intent: Intent) -> bool:
        if rule.lane != "*" and rule.lane != intent.lane:
            return False
        if not fnmatch.fnmatchcase(intent.action, rule.action):
            return False

        commands = _commands(intent)
        matching_commands = commands
        if rule.command_names:
            matching_commands = [
                command
                for command in commands
                if (effective := _effective_argv(command))
                and any(
                    fnmatch.fnmatchcase(Path(effective[0]).name.casefold(), pattern)
                    for pattern in rule.command_names
                )
            ]
            if not matching_commands:
                return False

        if rule.argv_regex:
            if commands:
                matching_commands = [
                    command
                    for command in matching_commands
                    if re.search(rule.argv_regex or "", " ".join(map(shlex.quote, command)), re.I)
                    or re.search(
                        rule.argv_regex or "",
                        " ".join(map(shlex.quote, _effective_argv(command))),
                        re.I,
                    )
                ]
                if not matching_commands:
                    return False
            else:
                action_leaf = intent.action.rsplit(".", maxsplit=1)[-1]
                if re.search(rule.argv_regex, action_leaf, re.I) is None:
                    return False

        if rule.resource_glob is not None or rule.resource_regex is not None:
            candidates = self._resource_candidates(intent, matching_commands)
            if not self._resource_condition(rule, intent, candidates):
                return False
        return True

    def _resource_candidates(self, intent: Intent, commands: list[list[str]]) -> list[str]:
        candidates = [intent.resource] if intent.resource else []
        for command in commands:
            effective = _effective_argv(command)
            for part in effective[1:]:
                if _looks_like_path(part):
                    candidates.append(part)
                elif "=" in part:
                    option_value = part.split("=", maxsplit=1)[1]
                    if _looks_like_path(option_value):
                        candidates.append(option_value)
        return candidates

    def _resource_condition(self, rule: Rule, intent: Intent, candidates: list[str]) -> bool:
        glob = rule.resource_glob
        if glob == "@inside_workspace":
            glob_matches = bool(candidates) and all(
                _inside_any(candidate, self.workspace_roots) for candidate in candidates
            )
        elif glob == "@outside_workspace":
            glob_matches = not candidates or any(
                not _inside_any(candidate, self.workspace_roots) for candidate in candidates
            )
        elif glob == "@credential":
            executable_candidates = [
                effective[0]
                for command in _commands(intent)
                if (effective := _effective_argv(command))
            ]
            glob_matches = any(
                _credential_path(candidate) for candidate in [*candidates, *executable_candidates]
            )
        elif glob == "@allowed_app":
            app = str(
                intent.resource
                or intent.details.get("app_id")
                or intent.details.get("application")
                or intent.details.get("executable")
                or ""
            ).casefold()
            if not app:
                commands = _commands(intent)
                effective = _effective_argv(commands[0]) if commands else []
                app = Path(effective[0]).name.casefold() if effective else ""
            glob_matches = app in self.allowed_apps
        elif glob is None:
            glob_matches = True
        else:
            glob_matches = any(
                fnmatch.fnmatchcase(candidate, glob)
                or fnmatch.fnmatchcase(str(_resolved(candidate)), glob)
                for candidate in candidates
            )
        if not glob_matches:
            return False
        return rule.resource_regex is None or any(
            re.search(rule.resource_regex, candidate) is not None for candidate in candidates
        )
