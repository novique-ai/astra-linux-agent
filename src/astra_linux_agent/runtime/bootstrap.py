"""Assemble backend, observer, input, policy, tools, router and bridge from config."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..audit.log import AuditLog
from ..config import AgentConfig
from ..desktop.backend import CompositorBackend, CompositorError
from ..desktop.hyprland import HyprlandBackend, HyprlandError
from ..desktop.input import InputBackend, WaylandInputBackend, WtypeBackend, YdotoolBackend
from ..desktop.model import Monitor
from ..desktop.observe import DesktopObserver, GrimCapture, ObserveOptions
from ..geometry import Point
from ..policy import HumanTakeover, KillSwitch, PolicyEngine, RuleSet
from ..router import CapabilityRouter, ScopeGuard
from ..tools.base import ToolContext
from ..tools.registry import ToolRegistry, default_registry

log = logging.getLogger("astra_linux_agent")


class BootstrapError(RuntimeError):
    pass


@dataclass(slots=True)
class AgentStack:
    cfg: AgentConfig
    backend: CompositorBackend
    observer: DesktopObserver
    input: InputBackend | None
    policy: PolicyEngine
    audit: AuditLog
    killswitch: KillSwitch
    takeover: HumanTakeover
    registry: ToolRegistry | None
    router: CapabilityRouter
    headless: Monitor | None = None
    _browser_launcher: Any = None
    notes: list[str] = field(default_factory=list)

    async def aclose(self) -> None:
        if self.input is not None:
            with contextlib.suppress(Exception):
                await self.input.aclose()
        if self.router.browser is not None:
            with contextlib.suppress(Exception):
                await self.router.browser.close()
        if self._browser_launcher is not None:
            with contextlib.suppress(Exception):
                await self._browser_launcher.close()
        if self.headless is not None and self.cfg.display.headless.enabled:
            with contextlib.suppress(Exception):
                await self.backend.remove_virtual_output(self.headless.name)
        with contextlib.suppress(Exception):
            await self.backend.aclose()


def _process_running(name: str) -> bool:
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            with contextlib.suppress(Exception):
                if (p / "comm").read_text().strip() == name:
                    return True
    return False


def ensure_wayland_env() -> dict[str, str]:
    """Fill in XDG_RUNTIME_DIR / WAYLAND_DISPLAY / HYPRLAND_INSTANCE_SIGNATURE when absent.

    MCP hosts (Codex included) start servers with a scrubbed environment, so we
    must be able to find the session ourselves: the runtime dir is
    ``/run/user/<uid>``, the Wayland socket is the newest ``wayland-*`` socket in
    it, and the Hyprland signature comes from ``hypr/<sig>/`` with a live lock.
    Returns what was set (for logging)."""
    added: dict[str, str] = {}
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if not rt:
        cand = Path(f"/run/user/{os.getuid()}")
        if cand.is_dir():
            rt = str(cand)
            os.environ["XDG_RUNTIME_DIR"] = rt
            added["XDG_RUNTIME_DIR"] = rt
    if rt and not os.environ.get("WAYLAND_DISPLAY"):
        socks = sorted(
            (
                p
                for p in Path(rt).glob("wayland-*")
                if p.is_socket() and not p.name.endswith(".lock")
            ),
            key=lambda p: p.stat().st_mtime,
        )
        if socks:
            os.environ["WAYLAND_DISPLAY"] = socks[-1].name
            added["WAYLAND_DISPLAY"] = socks[-1].name
    if rt and not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        with contextlib.suppress(Exception):
            from ..desktop.hyprland.ipc import discover_signature

            sig = discover_signature(Path(rt))
            os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = sig
            added["HYPRLAND_INSTANCE_SIGNATURE"] = sig
    return added


def detect_compositor() -> str:
    ensure_wayland_env()
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    rt = os.environ.get("XDG_RUNTIME_DIR", "")
    if rt and (Path(rt) / "hypr").is_dir():
        return "hyprland"
    desk = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    if "hyprland" in desk:
        return "hyprland"
    return "unknown"


def make_backend(cfg: AgentConfig) -> CompositorBackend:
    kind = detect_compositor()
    if kind == "hyprland":
        try:
            return HyprlandBackend()
        except HyprlandError as e:
            raise BootstrapError(f"Hyprland detected but its IPC is unreachable: {e}") from e
    raise BootstrapError(
        "no supported compositor detected (Hyprland is the only backend in 0.1). Is HYPRLAND_INSTANCE_SIGNATURE / XDG_RUNTIME_DIR set?"
    )


def make_input(cfg: AgentConfig, observer: DesktopObserver) -> InputBackend | None:
    if cfg.stage == "observe":
        return None
    provider = observer.mapper
    name = cfg.input.backend
    if name == "wayland":
        return WaylandInputBackend(
            provider, display=cfg.input.display, key_delay_ms=cfg.input.key_delay_ms
        )
    if name == "wtype":
        return WtypeBackend(provider)
    if name == "ydotool":
        return YdotoolBackend(provider)
    raise BootstrapError(f"unknown input backend {name!r}")


def make_policy(
    cfg: AgentConfig, confirmation: Any | None
) -> tuple[PolicyEngine, AuditLog, KillSwitch, HumanTakeover]:
    roots: list[str | Path] = [str(Path(r).expanduser()) for r in cfg.policy.workspace_roots]
    rules = (
        RuleSet.from_toml(Path(cfg.policy.rules_file).expanduser(), workspace_roots=roots)
        if cfg.policy.rules_file
        else RuleSet.default(workspace_roots=roots)
    )
    audit_path = cfg.audit_path()
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit = AuditLog(audit_path, max_bytes=cfg.audit.max_bytes, keep=cfg.audit.keep)
    stop = cfg.stop_file()
    stop.parent.mkdir(parents=True, exist_ok=True)
    ks = KillSwitch(stop)
    takeover = HumanTakeover(
        stop.parent / "HUMAN_TAKEOVER",
        auto_release_after=cfg.emergency.auto_release_s if cfg.emergency.human_takeover else None,
    )
    engine = PolicyEngine(rules, audit, ks, confirmation, human_takeover=takeover)
    for g in cfg.policy.grants:
        lane, _, action = g.partition(":")
        if lane and action:
            from ..policy import Lane

            with contextlib.suppress(ValueError):
                engine.grant(Lane(lane), action)
    return engine, audit, ks, takeover


async def ensure_headless(
    cfg: AgentConfig, backend: CompositorBackend, notes: list[str]
) -> Monitor | None:
    """Create the agent's virtual output and prove it survives.

    Monitor-profile daemons (hyprmoncfg, kanshi, …) react to hot-plug by
    re-applying a saved layout, which disables an output they do not know.
    A running daemon process is not proof of that (``hyprmoncfg unmanage``
    leaves the process alive), so we test empirically: create the output,
    watch for ``settle_s``, re-enable once if it was disabled, and refuse only
    if it is disabled again.
    """
    h = cfg.display.headless
    if not h.enabled:
        return None
    existing = {m.name: m for m in await backend.monitors()}
    if h.name in existing and not existing[h.name].disabled:
        notes.append(f"reusing existing output {h.name}")
        return existing[h.name]
    mon = await backend.create_virtual_output(h.name, h.width, h.height, scale=h.scale)
    notes.append(f"created headless output {mon.name} {mon.logical}")
    if h.allow_monitor_daemon:
        return mon
    settle_s = 3.0
    for attempt in range(2):
        disabled_at: float | None = None
        t0 = time.monotonic()
        while time.monotonic() - t0 < settle_s:
            await asyncio.sleep(0.25)
            state = {m.name: m for m in await backend.monitors(include_disabled=True)}
            cur = state.get(h.name)
            if cur is None or cur.disabled:
                disabled_at = time.monotonic() - t0
                break
        if disabled_at is None:
            return mon
        daemon = next(
            (d for d in ("hyprmoncfgd", "kanshi", "shikane", "wdisplays") if _process_running(d)),
            "a monitor-profile daemon",
        )
        if attempt == 0:
            notes.append(f"{daemon} disabled {h.name} after {disabled_at:.1f}s; re-enabling once")
            mon = await backend.create_virtual_output(h.name, h.width, h.height, scale=h.scale)
            continue
        raise BootstrapError(
            f"{daemon} keeps disabling the headless output {h.name!r} (after {disabled_at:.1f}s). "
            "Pause it for headless mode (e.g. `hyprmoncfg unmanage`, `hyprmoncfg manage` afterwards), "
            "add the output to its profile, or set display.headless.allow_monitor_daemon = true."
        )
    return mon


async def build_stack(
    cfg: AgentConfig, *, confirmation: Any | None = None, want_browser: bool | None = None
) -> AgentStack:
    notes: list[str] = []
    added = ensure_wayland_env()
    if added:
        notes.append("discovered session env: " + ", ".join(f"{k}={v}" for k, v in added.items()))
    backend = make_backend(cfg)
    capture = GrimCapture(cfg.capture.binary, png_compression=cfg.capture.png_compression)
    headless = await ensure_headless(cfg, backend, notes)
    monitor_name = cfg.display.monitor or (headless.name if headless else None)
    observer = DesktopObserver(backend, capture, default_monitor=monitor_name)
    await observer.monitors()
    policy, audit, ks, takeover = make_policy(cfg, confirmation)
    input_backend = make_input(cfg, observer)
    scope = ScopeGuard(
        stage=cfg.stage,
        headless_name=headless.name
        if headless
        else cfg.display.headless.name
        if cfg.stage == "headless"
        else None,
        workspace=cfg.workspace,
    )
    if cfg.stage == "headless" and headless is None:
        raise BootstrapError("stage 'headless' requires display.headless.enabled = true")
    registry: ToolRegistry | None = None
    if cfg.tools.enabled is None or cfg.tools.enabled:
        ctx = ToolContext(
            workspace_roots=[Path(r).expanduser() for r in cfg.policy.workspace_roots],
            env={},
            cwd=Path(cfg.tools.cwd).expanduser() if cfg.tools.cwd else Path.cwd(),
            timeout_s=cfg.tools.timeout_s,
        )
        registry = default_registry(ctx)
    browser = None
    launcher = None
    if cfg.browser.enabled if want_browser is None else want_browser:
        from ..browser.launcher import BrowserLauncher
        from ..browser.session import BrowserSession

        launcher = BrowserLauncher(
            cfg.browser.binary,
            headless=cfg.browser.headless,
            window_size=(cfg.browser.window_width, cfg.browser.window_height),
            authorizer=policy.authorize,
        )
        launched = await launcher.launch()
        browser = await BrowserSession.create(launched, authorizer=policy.authorize)
        app_ids = [
            "brave-browser",
            "chromium",
            "Chromium",
            "Brave-browser",
            "google-chrome",
            "microsoft-edge",
        ]
        with contextlib.suppress(Exception):
            hint = await browser.window_hint()
            prefix = getattr(hint, "title_prefix", None)
            if prefix:
                app_ids.append(str(prefix))
        browser.app_ids = app_ids  # type: ignore[attr-defined]
        notes.append("browser lane started (loopback CDP, throwaway profile)")
    router = CapabilityRouter(
        policy=policy,
        scope=scope,
        observer=observer,
        backend=backend,
        input_backend=input_backend,
        registry=registry,
        runtime_cfg=cfg.runtime,
        terminal_app_ids=frozenset(cfg.policy.terminal_app_ids)
        if cfg.policy.terminal_app_ids
        else None,
        browser=browser,
        default_observe=ObserveOptions(
            monitor=monitor_name,
            max_dimension=cfg.display.max_dimension,
            include_cursor=cfg.display.include_cursor,
        ),
    )
    return AgentStack(
        cfg=cfg,
        backend=backend,
        observer=observer,
        input=input_backend,
        policy=policy,
        audit=audit,
        killswitch=ks,
        takeover=takeover,
        registry=registry,
        router=router,
        headless=headless,
        _browser_launcher=launcher,
        notes=notes,
    )


def configure_logging(verbose: bool = False) -> None:
    """Logs go to stderr only — stdout is the MCP transport."""
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


__all__ = [
    "AgentStack",
    "BootstrapError",
    "CompositorError",
    "Point",
    "build_stack",
    "configure_logging",
    "detect_compositor",
]
