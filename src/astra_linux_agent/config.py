"""Configuration: XDG-located TOML with conservative defaults.

Search order: explicit ``--config`` path, ``$ASTRA_AGENT_CONFIG``,
``$XDG_CONFIG_HOME/astra-linux-agent/config.toml`` (``~/.config/...``).
Every value has a safe default so the agent runs with no file at all —
in observation-only mode.  There are no secrets to configure: the model is
reached through the user's own ChatGPT-authenticated Codex, never an API key.
"""

from __future__ import annotations

import dataclasses
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

Stage = Literal["observe", "headless", "workspace", "desktop"]
"""Access stages (see docs/architecture.md):

observe   — Stage A: capture and structured state only; no input, no control.
headless  — Stage B: full control, but only on the agent's own virtual output.
workspace — Stage C: control limited to one physical workspace.
desktop   — Stage D: unrestricted desktop control (policy rules still apply).
"""


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def xdg_state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


def xdg_runtime_dir() -> Path:
    rt = os.environ.get("XDG_RUNTIME_DIR")
    return Path(rt) if rt else xdg_state_home()


APP_DIR_NAME = "astra-linux-agent"


def default_config_path() -> Path:
    env = os.environ.get("ASTRA_AGENT_CONFIG")
    return Path(env) if env else xdg_config_home() / APP_DIR_NAME / "config.toml"


@dataclass(slots=True)
class CodexConfig:
    """How this server is registered with Codex (`astra-agent codex install`)."""

    server_name: str = "astra-linux-agent"
    approval_mode: str = "prompt"  # auto | prompt | writes | approve
    include_structured_content: bool = False
    """Also return MCP structuredContent. Off by default: some Codex builds dropped
    content[] (screenshots) when structuredContent was present (openai/codex#10334)."""
    auto_screenshot: bool = True
    """Attach a fresh screenshot to every computer_* action result."""


@dataclass(slots=True)
class HeadlessConfig:
    enabled: bool = False
    name: str = "ASTRA"
    width: int = 1920
    height: int = 1080
    scale: float = 1.0
    allow_monitor_daemon: bool = False
    """Proceed even if a monitor-profile daemon (e.g. hyprmoncfg) is running.

    Such daemons re-apply their profile on hot-plug and disable outputs they do
    not know about, which kills the headless output within seconds.
    """


@dataclass(slots=True)
class DisplayConfig:
    monitor: str | None = None
    """Output to observe/control; default = focused output, or the headless one."""
    max_dimension: int | None = 1600
    include_cursor: bool = True
    headless: HeadlessConfig = field(default_factory=HeadlessConfig)


@dataclass(slots=True)
class InputConfig:
    backend: str = "wayland"  # wayland | wtype | ydotool
    key_delay_ms: int = 2
    display: str | None = None


@dataclass(slots=True)
class CaptureConfig:
    backend: str = "grim"
    binary: str | None = None
    png_compression: int = 1


@dataclass(slots=True)
class PolicyConfig:
    rules_file: str | None = None
    workspace_roots: list[str] = field(default_factory=list)
    terminal_app_ids: list[str] = field(default_factory=list)
    confirmation: str = "deny"  # deny | tty
    grants: list[str] = field(default_factory=list)
    """Session grants as ``lane:action_glob`` (e.g. ``"desktop:desktop.launch"``)."""


@dataclass(slots=True)
class BrowserConfig:
    enabled: bool = False
    binary: str | None = None
    headless: bool = False
    window_width: int = 1280
    window_height: int = 800


@dataclass(slots=True)
class ToolsConfig:
    enabled: list[str] | None = None
    disabled: list[str] = field(default_factory=lambda: ["git.push", "shell.run"])
    cwd: str | None = None
    timeout_s: float = 30.0


@dataclass(slots=True)
class AuditConfig:
    path: str | None = None
    max_bytes: int = 10_000_000
    keep: int = 5


@dataclass(slots=True)
class EmergencyConfig:
    stop_file: str | None = None
    human_takeover: bool = True
    auto_release_s: float = 5.0


@dataclass(slots=True)
class RuntimeConfig:
    stability_timeout_s: float = 3.0
    quiet_ms: int = 250
    structured_state: bool = True
    """Append a compact DESKTOP_STATE text block to every screenshot result."""
    tool_timeout_s: float = 120.0


@dataclass(slots=True)
class AgentConfig:
    stage: str = "observe"
    codex: CodexConfig = field(default_factory=CodexConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    input: InputConfig = field(default_factory=InputConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    tools: ToolsConfig = field(default_factory=ToolsConfig)
    audit: AuditConfig = field(default_factory=AuditConfig)
    emergency: EmergencyConfig = field(default_factory=EmergencyConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    workspace: int | str | None = None
    """Stage C: the one workspace the agent may act on."""

    def audit_path(self) -> Path:
        return (
            Path(self.audit.path).expanduser()
            if self.audit.path
            else xdg_state_home() / APP_DIR_NAME / "audit.jsonl"
        )

    def stop_file(self) -> Path:
        return (
            Path(self.emergency.stop_file).expanduser()
            if self.emergency.stop_file
            else xdg_runtime_dir() / APP_DIR_NAME / "STOP"
        )

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.stage not in get_args(Stage):
            problems.append(f"stage must be one of {get_args(Stage)}, got {self.stage!r}")
        if self.stage == "workspace" and self.workspace is None:
            problems.append("stage 'workspace' requires `workspace = <id>`")
        if self.input.backend not in ("wayland", "wtype", "ydotool"):
            problems.append(f"unknown input backend {self.input.backend!r}")
        if self.policy.confirmation not in ("deny", "tty"):
            problems.append("policy.confirmation must be 'deny' or 'tty'")
        if (
            self.display.headless.enabled
            and not self.display.headless.name.replace("-", "").replace("_", "").isalnum()
        ):
            problems.append("display.headless.name must be alphanumeric/-/_")
        return problems


class ConfigError(ValueError):
    pass


def _coerce(cls: type, data: dict[str, Any], path: str) -> Any:
    kwargs: dict[str, Any] = {}
    known = {f.name: f for f in fields(cls)}
    for key, value in data.items():
        k = key.replace("-", "_")
        if k not in known:
            raise ConfigError(f"unknown key {path}.{key}")
        f = known[k]
        ftype = f.type if not isinstance(f.type, str) else None
        if is_dataclass(_resolve_type(cls, f.name)) and isinstance(value, dict):
            kwargs[k] = _coerce(_resolve_type(cls, f.name), value, f"{path}.{key}")
        else:
            kwargs[k] = value
        del ftype
    return cls(**kwargs)


def _resolve_type(cls: type, name: str) -> Any:
    import typing

    hints = typing.get_type_hints(cls)
    t = hints[name]
    if get_origin(t) is not None:
        return t
    return t


def load_config(path: Path | None = None, *, env: Mapping[str, str] | None = None) -> AgentConfig:
    environ: Mapping[str, str] = os.environ if env is None else env
    p = path or default_config_path()
    data: dict[str, Any] = {}
    if p.exists():
        try:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{p}: {e}") from e
    cfg = _coerce(AgentConfig, data, "config") if data else AgentConfig()
    # Environment overrides for the handful of values people set ad hoc.
    if v := environ.get("ASTRA_STAGE"):
        cfg.stage = v
    if v := environ.get("ASTRA_MONITOR"):
        cfg.display.monitor = v
    problems = cfg.validate()
    if problems:
        raise ConfigError("; ".join(problems))
    return cfg


def example_config() -> str:
    return EXAMPLE_TOML


def to_dict(cfg: Any) -> dict[str, Any]:
    return dataclasses.asdict(cfg)


EXAMPLE_TOML = """# astra-linux-agent configuration
# Location: $XDG_CONFIG_HOME/astra-linux-agent/config.toml  (~/.config/astra-linux-agent/config.toml)
# No secrets live here: Astra is reached through your ChatGPT-authenticated Codex (no API key).

# Access stage — start conservative and widen deliberately:
#   "observe"   screenshots + structured state only (default)
#   "headless"  full control, but only on the agent's own virtual output
#   "workspace" control limited to the workspace named below
#   "desktop"   unrestricted (policy rules still apply)
stage = "observe"
# workspace = 9            # required for stage = "workspace"

[codex]
server_name = "astra-linux-agent"   # name used for [mcp_servers.<name>] in ~/.codex/config.toml
approval_mode = "prompt"            # Codex-side MCP approval: auto | prompt | writes | approve
include_structured_content = false  # keep off for maximum Codex compatibility (openai/codex#10334)
auto_screenshot = true              # every computer_* action returns a fresh screenshot

[display]
# monitor = "DP-1"         # default: focused output (or the headless one)
max_dimension = 1600       # longest screenshot side sent to the model
include_cursor = true

[display.headless]
enabled = false            # create an isolated virtual output for the agent
name = "ASTRA"
width = 1920
height = 1080
scale = 1.0
allow_monitor_daemon = false

[input]
backend = "wayland"        # wayland (unprivileged, default) | wtype | ydotool
key_delay_ms = 2

[capture]
backend = "grim"
png_compression = 1

[policy]
# rules_file = "~/.config/astra-linux-agent/policy.toml"   # default: built-in conservative rules
workspace_roots = []       # directories the agent may write to (CONFIRM), e.g. ["~/projects/sandbox"]
confirmation = "deny"      # deny (never auto-confirm) | tty (ask on the terminal)
grants = []                # session grants: ["desktop:desktop.launch", "input:input.*"]

[browser]
enabled = false            # semantic browser lane (loopback CDP, throwaway profile)
headless = false

[tools]
disabled = ["shell.run", "git.push"]   # remove to enable (policy still gates them)

[audit]
# path = "~/.local/state/astra-linux-agent/audit.jsonl"

[emergency]
human_takeover = true      # human input pauses the agent
auto_release_s = 5.0

[runtime]
structured_state = true    # append DESKTOP_STATE text to every screenshot result
stability_timeout_s = 3.0  # event-driven settle after each action
"""
