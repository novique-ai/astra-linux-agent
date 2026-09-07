"""The capability router.

Order of checks for *every* request, whatever the lane:

1. kill switch / human takeover (inside ``PolicyEngine.authorize``)
2. session lock — no input while the screen is locked
3. scope guard — is this *place* in bounds for the configured stage?
4. policy engine — consequence classification, grants, confirmation, audit
5. execution on the chosen lane
6. event-driven settle (``DesktopObserver.wait_stable``)

Visual computer-use actions are normalised into the same :class:`Intent`
vocabulary as structured tools, so typing ``rm -rf /`` into a terminal is
judged as a ``shell.run`` intent, not as "some keystrokes" (ADR-0004).
Coordinates given to pointer actions are pixels of the **last screenshot
this router returned**; :class:`CoordinateMapper` turns them into global
logical points.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..config import RuntimeConfig
from ..desktop.backend import CompositorBackend, CompositorError
from ..desktop.input.backend import InputBackend, InputError
from ..desktop.model import CaptureFrame, DesktopObservation, Window
from ..desktop.observe import CaptureError, DesktopObserver, ObserveOptions
from ..geometry import Point
from ..policy import (
    ConsequenceLevel,
    Decision,
    EmergencyStopped,
    Intent,
    Lane,
    PolicyEngine,
    PolicyVerdict,
    infer_from_keypress,
    infer_from_typed_text,
)
from ..tools.base import Tool, ToolArgumentError, ToolPlan, ToolResult
from ..tools.registry import ToolRegistry
from .actions import ActionKind
from .scope import ScopeGuard


class RouterError(RuntimeError):
    pass


@dataclass(slots=True)
class ActionOutcome:
    kind: str
    ok: bool
    message: str = ""
    denied: bool = False
    stopped: bool = False
    verdict: PolicyVerdict | None = None
    target: Point | None = None
    duration_ms: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        state = "ok" if self.ok else ("DENIED" if self.denied else "FAILED")
        return f"{self.kind}: {state}" + (f" — {self.message}" if self.message else "")

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "action": self.kind,
            "ok": self.ok,
            "message": self.message,
            "duration_ms": round(self.duration_ms, 1),
        }
        if self.denied:
            d["denied"] = True
        if self.stopped:
            d["stopped"] = True
        if self.verdict is not None:
            d["policy"] = {
                "decision": self.verdict.decision.value,
                "level": int(self.verdict.level),
                "rule": self.verdict.rule_id,
            }
        if self.target is not None:
            d["target"] = [int(self.target.x), int(self.target.y)]
        d.update(self.details)
        return d


_SUBMIT_KEYS = {"return", "enter", "kp_enter"}
_CANCEL_KEYS = {"escape", "esc"}


class CapabilityRouter:
    def __init__(
        self,
        *,
        policy: PolicyEngine,
        scope: ScopeGuard,
        observer: DesktopObserver,
        backend: CompositorBackend,
        input_backend: InputBackend | None,
        registry: ToolRegistry | None,
        runtime_cfg: RuntimeConfig | None = None,
        terminal_app_ids: frozenset[str] | None = None,
        browser: Any | None = None,
        default_observe: ObserveOptions | None = None,
    ) -> None:
        self.policy = policy
        self.scope = scope
        self.observer = observer
        self.backend = backend
        self.input = input_backend
        self.registry = registry
        self.cfg = runtime_cfg or RuntimeConfig()
        self.terminal_app_ids = terminal_app_ids
        self.browser = browser
        self.default_observe = default_observe or ObserveOptions()
        self.last_frame: CaptureFrame | None = None
        self.last_observation: DesktopObservation | None = None
        self._pending_text: dict[str, str] = {}
        self._expected_cursor: Point | None = None

    # ------------------------------------------------------------------ observation
    async def observe(self, opts: ObserveOptions | None = None) -> DesktopObservation:
        obs = await self.observer.observe(
            opts or replace(self.default_observe, include_frame=False)
        )
        self._detect_human_activity(obs)
        self.last_observation = obs
        return obs

    async def screenshot(self, opts: ObserveOptions | None = None) -> DesktopObservation:
        """Capture pixels + state; the frame becomes the coordinate reference."""
        o = opts or self.default_observe
        if not o.include_frame:
            o = replace(o, include_frame=True)
        v = await self.policy.authorize(
            Intent("capture.screenshot", Lane.CAPTURE, o.monitor or o.window, {"target": o.target})
        )
        if v.decision is not Decision.ALLOW:
            raise RouterError(v.explanation)
        obs = await self.observer.observe(o)
        self._detect_human_activity(obs)
        self.last_observation = obs
        self.last_frame = obs.frame
        return obs

    def _detect_human_activity(self, obs: DesktopObservation) -> None:
        """Human input wins: a cursor that moved without us moving it pauses the agent."""
        if obs.cursor is None or self._expected_cursor is None:
            return
        if obs.cursor.position.distance_to(self._expected_cursor) > 4.0:
            self.policy.human_takeover.note_human_input("pointer")
            self._expected_cursor = obs.cursor.position

    # ------------------------------------------------------------------ pointer
    async def pointer(
        self,
        kind: ActionKind,
        x: int,
        y: int,
        *,
        button: str = "left",
        count: int = 1,
        dx: int = 0,
        dy: int = 0,
        path: Sequence[tuple[int, int]] = (),
    ) -> ActionOutcome:
        t0 = time.monotonic()
        try:
            out = await self._pointer(
                kind, x, y, button=button, count=count, dx=dx, dy=dy, path=path
            )
        except EmergencyStopped as e:
            out = ActionOutcome(
                kind.value, False, f"emergency stop: {e}", denied=True, stopped=True
            )
        except (InputError, CompositorError, CaptureError, RouterError, ValueError) as e:
            out = ActionOutcome(kind.value, False, str(e))
        out.duration_ms = (time.monotonic() - t0) * 1000.0
        return out

    async def _pointer(
        self,
        kind: ActionKind,
        x: int,
        y: int,
        *,
        button: str,
        count: int,
        dx: int,
        dy: int,
        path: Sequence[tuple[int, int]],
    ) -> ActionOutcome:
        if self.input is None:
            return ActionOutcome(kind.value, False, "no input backend configured", denied=True)
        frame = self.last_frame
        if frame is None:
            return ActionOutcome(
                kind.value,
                False,
                "take a screenshot first: pointer coordinates refer to the last screenshot",
                denied=True,
            )
        obs = self.last_observation or await self.observe()
        if obs.session.locked:
            return ActionOutcome(kind.value, False, "screen is locked", denied=True)
        mapper = self.observer.mapper()
        pts = (
            [mapper.image_to_logical(px, py, frame) for px, py in path]
            if kind is ActionKind.DRAG
            else []
        )
        if kind is ActionKind.DRAG and len(pts) < 2:
            return ActionOutcome(kind.value, False, "drag needs a path of >= 2 points", denied=True)
        p = pts[0] if pts else mapper.image_to_logical(x, y, frame)
        monitor = mapper.monitor_for_point(p)
        if (why := self.scope.check_pointer(monitor, obs.workspaces)) is not None:
            return ActionOutcome(kind.value, False, why, denied=True)
        window = _window_at(obs, p)
        intent = Intent(
            f"input.{kind.value}",
            Lane.INPUT,
            resource=window.handle if window else None,
            details={
                "x": int(p.x),
                "y": int(p.y),
                "button": button,
                "app_id": window.app_id if window else None,
                "monitor": monitor.name if monitor else None,
            },
        )
        verdict = await self.policy.authorize(intent)
        if verdict.decision is not Decision.ALLOW:
            return self._denied(kind, verdict)
        async with self._browser_lock_if_needed(window):
            if kind is ActionKind.CLICK:
                tgt = await self.input.click(p, button=button, count=count)
            elif kind is ActionKind.DOUBLE_CLICK:
                tgt = await self.input.click(p, button=button, count=2)
            elif kind is ActionKind.MOVE:
                tgt = await self.input.move(p)
            elif kind is ActionKind.SCROLL:
                tgt = await self.input.scroll(p, dx=dx, dy=dy)
            elif kind is ActionKind.DRAG:
                await self.input.drag(pts, button=button)
                tgt = pts[-1]
            else:
                return ActionOutcome(
                    kind.value, False, f"not a pointer action: {kind.value}", denied=True
                )
        self._expected_cursor = tgt
        if window is not None and kind in (ActionKind.CLICK, ActionKind.DOUBLE_CLICK):
            self._pending_text.pop(window.handle, None)
        await self._settle()
        return ActionOutcome(
            kind.value,
            True,
            f"at logical ({int(tgt.x)}, {int(tgt.y)})"
            + (f" in {window.app_id} [{window.handle}]" if window else ""),
            verdict=verdict,
            target=tgt,
        )

    # ------------------------------------------------------------------ keyboard
    async def keyboard(
        self, kind: ActionKind, *, text: str = "", keys: Sequence[str] = ()
    ) -> ActionOutcome:
        t0 = time.monotonic()
        try:
            out = await self._keyboard(kind, text=text, keys=list(keys))
        except EmergencyStopped as e:
            out = ActionOutcome(
                kind.value, False, f"emergency stop: {e}", denied=True, stopped=True
            )
        except (InputError, CompositorError, RouterError, ValueError) as e:
            out = ActionOutcome(kind.value, False, str(e))
        out.duration_ms = (time.monotonic() - t0) * 1000.0
        return out

    async def _keyboard(self, kind: ActionKind, *, text: str, keys: list[str]) -> ActionOutcome:
        if self.input is None:
            return ActionOutcome(kind.value, False, "no input backend configured", denied=True)
        obs = await self.observe()  # focus may have changed; re-read cheaply (no pixels)
        if obs.session.locked:
            return ActionOutcome(kind.value, False, "screen is locked", denied=True)
        active = obs.active_window
        if (why := self.scope.check_keyboard(active)) is not None:
            return ActionOutcome(kind.value, False, why, denied=True)
        app_id = active.app_id if active else None
        title = active.title if active else None
        handle = active.handle if active else "?"
        if kind is ActionKind.TYPE:
            pending = self._pending_text.get(handle, "") + text
            intent = infer_from_typed_text(
                pending, app_id, title, terminal_app_ids=self.terminal_app_ids
            ).with_details(typed_now=len(text))
            verdict = await self.policy.authorize(intent)
            if verdict.decision is not Decision.ALLOW:
                return self._denied(kind, verdict)
            await self.input.type_text(text)
            self._pending_text[handle] = "" if ("\n" in text or "\r" in text) else pending
            await self._settle()
            return ActionOutcome(
                kind.value,
                True,
                f"typed {len(text)} chars into {app_id or 'the focused window'} [{handle}]",
                verdict=verdict,
            )
        if kind is ActionKind.KEYPRESS:
            pending = self._pending_text.get(handle, "")
            intent = infer_from_keypress(
                keys, app_id, title, pending_text=pending, terminal_app_ids=self.terminal_app_ids
            )
            verdict = await self.policy.authorize(intent)
            if verdict.decision is not Decision.ALLOW:
                return self._denied(kind, verdict)
            await self.input.key_combo(keys)
            low = {k.lower() for k in keys}
            if low & (_SUBMIT_KEYS | _CANCEL_KEYS):
                self._pending_text.pop(handle, None)
            await self._settle()
            return ActionOutcome(
                kind.value,
                True,
                f"pressed {'+'.join(keys)} in {app_id or 'the focused window'} [{handle}]",
                verdict=verdict,
            )
        return ActionOutcome(kind.value, False, f"not a keyboard action: {kind.value}", denied=True)

    def _denied(self, kind: ActionKind, verdict: PolicyVerdict) -> ActionOutcome:
        stopped = self.policy.killswitch.is_engaged or self.policy.human_takeover.is_engaged
        return ActionOutcome(
            kind.value, False, verdict.explanation, denied=True, stopped=stopped, verdict=verdict
        )

    async def wait(self, seconds: float) -> ActionOutcome:
        t0 = time.monotonic()
        reason = await self.observer.wait_stable(
            timeout=max(0.1, seconds), quiet_ms=self.cfg.quiet_ms
        )
        return ActionOutcome(
            "wait", True, f"settled ({reason})", duration_ms=(time.monotonic() - t0) * 1000.0
        )

    async def _settle(self) -> None:
        with contextlib.suppress(Exception):
            await self.observer.wait_stable(
                timeout=self.cfg.stability_timeout_s, quiet_ms=self.cfg.quiet_ms
            )

    @contextlib.asynccontextmanager
    async def _browser_lock_if_needed(self, window: Window | None):
        lock = None
        if self.browser is not None and window is not None:
            ids = getattr(self.browser, "app_ids", None) or ()
            if window.app_id.lower() in {a.lower() for a in ids}:
                lock = getattr(self.browser, "control_lock", None)
        if lock is None:
            yield
        else:
            async with lock:
                yield

    # ------------------------------------------------------------------ structured tools
    async def _authorized(self, intent: Intent) -> PolicyVerdict:
        verdict = self.policy.evaluate(intent)
        if (why := self.scope.check_level(verdict.level)) is not None:
            return PolicyVerdict(Decision.DENY, verdict.level, "scope", why, intent, why)
        return await self.policy.authorize(intent)

    async def call_structured(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.registry is None or name not in self.registry.names():
            return {"ok": False, "error": f"unknown tool {name!r}"}
        tool: Tool = self.registry.get(name)
        t0 = time.monotonic()
        try:
            plan: ToolPlan = tool.plan(args)
            verdict = await self._authorized(plan.intent)
            if verdict.decision is not Decision.ALLOW:
                return {
                    "ok": False,
                    "denied": True,
                    "error": verdict.explanation,
                    "level": int(verdict.level),
                }
            res: ToolResult = await plan.run()
            return {
                "ok": res.ok,
                "data": res.data,
                "error": res.error,
                "truncated": res.truncated,
                "duration_ms": round((time.monotonic() - t0) * 1000, 1),
            }
        except EmergencyStopped as e:
            return {"ok": False, "stopped": True, "error": f"emergency stop: {e}"}
        except ToolArgumentError as e:
            return {"ok": False, "error": f"bad arguments: {e}"}

    # ------------------------------------------------------------------ semantic desktop tools
    async def _window(self, handle: str) -> Window:
        for w in await self.backend.windows():
            if w.handle == handle:
                return w
        raise RouterError(f"no window with handle {handle!r}")

    async def _desktop_verdict(
        self, action: str, window: Window | None, **details: Any
    ) -> PolicyVerdict:
        intent = Intent(
            action,
            Lane.DESKTOP,
            window.handle if window else None,
            {**details, "app_id": window.app_id if window else None},
        )
        if (why := self.scope.check_window(window)) is not None:
            return PolicyVerdict(Decision.DENY, ConsequenceLevel.LOW, "scope", why, intent, why)
        return await self._authorized(intent)

    @staticmethod
    def _deny(v: PolicyVerdict) -> dict[str, Any]:
        return {"ok": False, "denied": True, "error": v.explanation}

    async def _expect(self, kind: str, **match: Any) -> Any:
        exp = getattr(self.backend, "expect", None)
        return await exp(kind, **match) if exp else None

    async def desktop_state(self) -> dict[str, Any]:
        obs = await self.observe()
        return {"ok": True, "state": obs.to_model_json()}

    async def desktop_focus(self, handle: str) -> dict[str, Any]:
        w = await self._window(handle)
        v = await self._desktop_verdict("desktop.focus_window", w)
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        exp = await self._expect("window_focused", address=w.native_address)
        await self.backend.focus_window(w.handle)
        ev = await exp.wait(2.0) if exp else None
        self._pending_text.clear()
        await self._settle()
        return {"ok": True, "focused": w.handle, "app_id": w.app_id, "event_confirmed": bool(ev)}

    async def desktop_close(self, handle: str) -> dict[str, Any]:
        w = await self._window(handle)
        v = await self._desktop_verdict("desktop.close_window", w, title=w.title)
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        exp = await self._expect("window_closed", address=w.native_address)
        await self.backend.close_window(w.handle)
        ev = await exp.wait(3.0) if exp else None
        return {"ok": True, "closed": w.handle, "event_confirmed": bool(ev)}

    async def desktop_switch_workspace(self, target: int | str) -> dict[str, Any]:
        obs = await self.observe()
        if (why := self.scope.check_workspace_switch(target, obs.monitors)) is not None:
            return {"ok": False, "denied": True, "error": why}
        v = await self._authorized(
            Intent("desktop.switch_workspace", Lane.DESKTOP, str(target), {})
        )
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        await self.backend.switch_workspace(int(target) if str(target).isdigit() else str(target))
        await self._settle()
        return {"ok": True, "workspace": target}

    async def desktop_launch(self, command: str) -> dict[str, Any]:
        command = command.strip()
        if not command:
            raise ToolArgumentError("command is required")
        obs = await self.observe()
        if self.scope.stage == "observe":
            return {
                "ok": False,
                "denied": True,
                "error": "stage 'observe' permits observation only",
            }
        ws = self.scope.launch_workspace(obs.monitors)
        v = await self._authorized(
            Intent(
                "desktop.launch",
                Lane.DESKTOP,
                command.split()[0],
                {"command": command, "workspace": ws},
            )
        )
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        before = {w.handle for w in obs.windows}
        exp = await self._expect("window_opened")
        await self.backend.launch(command, workspace=ws, silent=True)
        ev = await exp.wait(8.0) if exp else None
        await self._settle()
        new = [w for w in await self.backend.windows() if w.handle not in before]
        moved: list[str] = []
        target = int(ws) if ws is not None and str(ws).isdigit() else None
        if target is not None:
            # exec rules bind to the spawned PID; apps that fork (Chromium, Electron)
            # can land elsewhere. Put every new window where the scope says it belongs.
            for w in new:
                if w.workspace_id != target:
                    with contextlib.suppress(Exception):
                        await self.backend.move_window_to_workspace(w.handle, target)
                        moved.append(w.handle)
            if moved:
                await self._settle()
                new = [w for w in await self.backend.windows() if w.handle not in before]
        return {
            "ok": True,
            "launched": command,
            "workspace": ws,
            "new_windows": [
                {
                    "handle": w.handle,
                    "app_id": w.app_id,
                    "title": w.title,
                    "workspace": w.workspace_id,
                    "monitor": w.monitor_name,
                }
                for w in new
            ],
            "moved_to_workspace": moved,
            "event_confirmed": bool(ev),
        }

    async def desktop_move(self, handle: str, x: int, y: int) -> dict[str, Any]:
        w = await self._window(handle)
        v = await self._desktop_verdict("desktop.move_window", w)
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        await self.backend.move_window(w.handle, Point(int(x), int(y)))
        await self._settle()
        return {"ok": True}

    async def desktop_resize(self, handle: str, width: int, height: int) -> dict[str, Any]:
        w = await self._window(handle)
        v = await self._desktop_verdict("desktop.resize_window", w)
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        await self.backend.resize_window(w.handle, int(width), int(height))
        await self._settle()
        return {"ok": True}

    async def desktop_set_floating(self, handle: str, floating: bool) -> dict[str, Any]:
        w = await self._window(handle)
        v = await self._desktop_verdict("desktop.set_floating", w)
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        await self.backend.set_floating(w.handle, bool(floating))
        await self._settle()
        return {"ok": True}

    async def desktop_wait_stable(self, timeout_s: float) -> dict[str, Any]:
        reason = await self.observer.wait_stable(
            timeout=float(timeout_s), quiet_ms=self.cfg.quiet_ms
        )
        return {"ok": True, "reason": reason}

    # ------------------------------------------------------------------ browser tools
    async def browser_call(
        self, action: str, resource: str | None, details: dict[str, Any], fn: Any
    ) -> dict[str, Any]:
        if self.browser is None:
            return {"ok": False, "error": "browser lane not enabled"}
        v = await self._authorized(Intent(action, Lane.BROWSER, resource, details))
        if v.decision is not Decision.ALLOW:
            return self._deny(v)
        async with self.browser.exclusive():
            return {"ok": True, "result": await fn()}

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        ks = self.policy.killswitch
        ht = self.policy.human_takeover
        return {
            "stage": self.scope.stage,
            "headless_output": self.scope.headless_name,
            "workspace": self.scope.workspace,
            "emergency_stop": ks.is_engaged,
            "human_takeover": ht.is_engaged,
            "input_backend": self.input.name if self.input else None,
            "grants": [
                g.__dict__ if hasattr(g, "__dict__") else str(g) for g in self.policy.list_grants()
            ],
            "last_screenshot": None
            if self.last_frame is None
            else {
                "target": self.last_frame.target,
                "monitor": self.last_frame.monitor_name,
                "size": [self.last_frame.transmitted_width, self.last_frame.transmitted_height],
            },
        }


def _window_at(obs: DesktopObservation, p: Point) -> Window | None:
    """Topmost visible window under ``p`` (windows are pre-sorted by focus order)."""
    for w in obs.windows:
        if w.visible and not w.hidden and w.mapped and w.rect.contains(p):
            mon = next((m for m in obs.monitors if m.name == w.monitor_name), None)
            if mon is None or mon.active_workspace_id in (None, w.workspace_id) or w.pinned:
                return w
    return None
