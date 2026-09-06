"""Expose the capability router to Codex as MCP tools.

Tool names use underscores (MCP-safe); the structured tools keep their
dotted registry names internally (``fs.read`` -> ``fs_read``).  Every
``computer_*`` action returns a fresh screenshot so a Codex turn can look,
act, and look again with one call per step — the loop verified in the
proof of concept (docs/adr/0002-codex-mcp-integration.md).
"""

from __future__ import annotations

import contextvars
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from ..config import AgentConfig
from ..desktop.observe import ObserveOptions
from ..mcp.provider import CallContext, ImageAttachment, ToolOutput, ToolSpec
from ..policy import PolicyVerdict
from .actions import ActionKind
from .router import CapabilityRouter

_current_call: contextvars.ContextVar[CallContext | None] = contextvars.ContextVar(
    "astra_mcp_call", default=None
)


class ElicitationConfirmation:
    """Policy ``ConfirmationProvider`` that asks the human through MCP elicitation.

    Codex renders the elicitation to the user; without an in-flight call (or a
    client that lacks elicitation) it fails closed.
    """

    async def confirm(self, verdict: PolicyVerdict) -> bool:
        ctx = _current_call.get()
        if ctx is None:
            return False
        title = f"astra-linux-agent: allow {verdict.intent.action}?"
        message = f"{verdict.explanation}\n\nlane={verdict.intent.lane.value} level={int(verdict.level)} rule={verdict.rule_id}\nresource={verdict.intent.resource!r}"
        return await ctx.confirm(title, message, default=False)


_HANDLE = {"type": "string", "description": "Window handle from desktop state, e.g. win-1a2b3c."}
_XY = {
    "x": {"type": "integer", "description": "Pixel x in the last screenshot"},
    "y": {"type": "integer", "description": "Pixel y in the last screenshot"},
}


def _spec(
    name: str,
    desc: str,
    props: dict[str, Any],
    required: list[str] | None = None,
    *,
    read_only: bool = False,
    destructive: bool = False,
) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=desc,
        input_schema={
            "type": "object",
            "properties": props,
            "required": required or [],
            "additionalProperties": False,
        },
        annotations={
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "openWorldHint": False,
        },
    )


class RouterToolProvider:
    """``ToolProvider`` implementation over a :class:`CapabilityRouter`."""

    def __init__(self, router: CapabilityRouter, cfg: AgentConfig) -> None:
        self.router = router
        self.cfg = cfg
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[ToolOutput]]] = {}
        self._specs: list[ToolSpec] = []
        self._build()

    # -- protocol ------------------------------------------------------------------------
    def list_tools(self) -> list[ToolSpec]:
        return list(self._specs)

    async def call_tool(self, name: str, arguments: dict[str, Any], ctx: CallContext) -> ToolOutput:
        handler = self._handlers.get(name)
        if handler is None:
            return ToolOutput(text=f"unknown tool {name!r}", is_error=True)
        token = _current_call.set(ctx)
        try:
            return await handler(arguments or {})
        finally:
            _current_call.reset(token)

    async def shutdown(self) -> None:
        if self.router.input is not None:
            await self.router.input.release_all()

    # -- helpers -----------------------------------------------------------------------
    def _add(
        self, spec: ToolSpec, handler: Callable[[dict[str, Any]], Awaitable[ToolOutput]]
    ) -> None:
        self._specs.append(spec)
        self._handlers[spec.name] = handler

    @staticmethod
    def _json(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False, default=str)

    def _observe_opts(self, a: dict[str, Any]) -> ObserveOptions:
        base = self.router.default_observe
        kw: dict[str, Any] = {}
        if a.get("target"):
            kw["target"] = a["target"]
        if a.get("monitor"):
            kw["monitor"] = a["monitor"]
        if a.get("window"):
            kw["window"] = a["window"]
            kw.setdefault("target", "window")
        if a.get("max_dimension"):
            kw["max_dimension"] = int(a["max_dimension"])
        return replace(base, include_frame=True, **kw)

    async def _shot(self, a: dict[str, Any], *, prefix: str = "") -> ToolOutput:
        obs = await self.router.screenshot(self._observe_opts(a))
        f = obs.frame
        assert f is not None
        state = obs.to_model_json()
        lines = [prefix.rstrip()] if prefix else []
        lines.append(
            f"SCREENSHOT {f.transmitted_width}x{f.transmitted_height} px of {f.target} "
            f"{f.monitor_name or f.window_handle or ''} (logical region {[int(v) for v in f.source_rect.as_int_tuple()]}). "
            "Pointer coordinates for computer_* tools are pixels of THIS image."
        )
        if self.cfg.runtime.structured_state:
            lines.append("DESKTOP_STATE " + self._json(state))
        return ToolOutput(
            text="\n".join(lines),
            images=[ImageAttachment(png=f.png, mime_type=f.media_type, description="screenshot")],
            structured=state if self.cfg.codex.include_structured_content else None,
        )

    async def _after_action(self, outcome_dict: dict[str, Any], a: dict[str, Any]) -> ToolOutput:
        text = "RESULT " + self._json(outcome_dict)
        if not outcome_dict.get("ok"):
            return ToolOutput(text=text, is_error=True)
        if self.cfg.codex.auto_screenshot:
            try:
                shot = await self._shot({}, prefix=text)
                return shot
            except Exception as e:  # screenshot failure must not mask a successful action
                return ToolOutput(text=text + f"\n(screenshot failed: {e})")
        return ToolOutput(text=text)

    # -- tool table ---------------------------------------------------------------------
    def _build(self) -> None:
        r = self.router
        shot_props = {
            "target": {
                "type": "string",
                "enum": ["monitor", "window", "desktop"],
                "description": "What to capture (default: the configured monitor)",
            },
            "monitor": {"type": "string", "description": "Output name, e.g. DP-1"},
            "window": _HANDLE,
            "max_dimension": {
                "type": "integer",
                "description": "Longest image side in px (default from config)",
            },
        }
        self._add(
            _spec(
                "computer_screenshot",
                "Capture the screen (or one window) and return the image plus DESKTOP_STATE (windows with handles, workspaces, monitors, cursor, lock state). Pixel coordinates you pass to other computer_* tools refer to the most recent screenshot.",
                shot_props,
                read_only=True,
            ),
            lambda a: self._shot(a),
        )
        self._add(
            _spec(
                "computer_click",
                "Click at pixel coordinates of the last screenshot.",
                {
                    **_XY,
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "count": {"type": "integer", "minimum": 1, "maximum": 3},
                },
                ["x", "y"],
            ),
            lambda a: self._ptr(ActionKind.CLICK, a),
        )
        self._add(
            _spec(
                "computer_double_click",
                "Double-click at pixel coordinates of the last screenshot.",
                {**_XY, "button": {"type": "string", "enum": ["left", "right", "middle"]}},
                ["x", "y"],
            ),
            lambda a: self._ptr(ActionKind.DOUBLE_CLICK, a),
        )
        self._add(
            _spec(
                "computer_move",
                "Move the pointer to pixel coordinates of the last screenshot (hover).",
                _XY,
                ["x", "y"],
            ),
            lambda a: self._ptr(ActionKind.MOVE, a),
        )
        self._add(
            _spec(
                "computer_scroll",
                "Scroll at a position. dy>0 scrolls down, dy<0 up; units are wheel notches.",
                {**_XY, "dx": {"type": "integer"}, "dy": {"type": "integer"}},
                ["x", "y"],
            ),
            lambda a: self._ptr(ActionKind.SCROLL, a),
        )
        self._add(
            _spec(
                "computer_drag",
                "Press, move along a path of [x,y] pixel points, release.",
                {
                    "path": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "minItems": 2,
                            "maxItems": 2,
                        },
                        "minItems": 2,
                    },
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                },
                ["path"],
            ),
            lambda a: self._ptr(ActionKind.DRAG, a),
        )
        self._add(
            _spec(
                "computer_type",
                "Type text into the focused window (Unicode ok). Typing into a terminal is policy-checked as a shell command.",
                {"text": {"type": "string"}},
                ["text"],
            ),
            lambda a: self._kbd(ActionKind.TYPE, a),
        )
        self._add(
            _spec(
                "computer_keypress",
                'Press a key chord, e.g. ["ctrl","l"], ["Return"], ["super","2"].',
                {"keys": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
                ["keys"],
            ),
            lambda a: self._kbd(ActionKind.KEYPRESS, a),
        )
        self._add(
            _spec(
                "computer_wait",
                "Wait until the desktop settles (event-driven; bounded by seconds).",
                {"seconds": {"type": "number", "minimum": 0, "maximum": 30}},
                [],
                read_only=True,
            ),
            self._wait,
        )

        self._add(
            _spec(
                "desktop_state",
                "Structured desktop state without pixels: monitors, workspaces, windows (handles, app ids, titles, geometry), focus, cursor, lock. Cheap — prefer over screenshots when you only need facts.",
                {},
                read_only=True,
            ),
            lambda a: self._j(r.desktop_state()),
        )
        self._add(
            _spec(
                "desktop_focus_window",
                "Focus a window by handle. Prefer this over hunting for windows visually.",
                {"handle": _HANDLE},
                ["handle"],
            ),
            lambda a: self._j(r.desktop_focus(str(a["handle"]))),
        )
        self._add(
            _spec(
                "desktop_close_window",
                "Ask a window to close gracefully.",
                {"handle": _HANDLE},
                ["handle"],
                destructive=True,
            ),
            lambda a: self._j(r.desktop_close(str(a["handle"]))),
        )
        self._add(
            _spec(
                "desktop_switch_workspace",
                "Switch to a workspace by id or name.",
                {"workspace": {"type": ["integer", "string"]}},
                ["workspace"],
            ),
            lambda a: self._j(r.desktop_switch_workspace(a["workspace"])),
        )
        self._add(
            _spec(
                "desktop_launch",
                "Launch an application by command line via the compositor. Prefer this over clicking launchers or typing into terminals.",
                {"command": {"type": "string"}},
                ["command"],
            ),
            lambda a: self._j(r.desktop_launch(str(a["command"]))),
        )
        self._add(
            _spec(
                "desktop_move_window",
                "Move a floating window to logical coordinates.",
                {"handle": _HANDLE, "x": {"type": "integer"}, "y": {"type": "integer"}},
                ["handle", "x", "y"],
            ),
            lambda a: self._j(r.desktop_move(str(a["handle"]), int(a["x"]), int(a["y"]))),
        )
        self._add(
            _spec(
                "desktop_resize_window",
                "Resize a window (logical pixels).",
                {"handle": _HANDLE, "width": {"type": "integer"}, "height": {"type": "integer"}},
                ["handle", "width", "height"],
            ),
            lambda a: self._j(
                r.desktop_resize(str(a["handle"]), int(a["width"]), int(a["height"]))
            ),
        )
        self._add(
            _spec(
                "desktop_set_floating",
                "Make a window floating or tiled.",
                {"handle": _HANDLE, "floating": {"type": "boolean"}},
                ["handle", "floating"],
            ),
            lambda a: self._j(
                r.desktop_set_floating(str(a["handle"]), bool(a.get("floating", True)))
            ),
        )
        self._add(
            _spec(
                "desktop_wait_stable",
                "Wait until the desktop stops changing (bounded by timeout_s).",
                {"timeout_s": {"type": "number"}},
                [],
                read_only=True,
            ),
            lambda a: self._j(r.desktop_wait_stable(float(a.get("timeout_s", 3.0)))),
        )
        self._add(
            _spec(
                "agent_status",
                "This agent's stage, scope, emergency-stop and takeover state, grants and last screenshot info.",
                {},
                read_only=True,
            ),
            lambda a: self._j_sync(r.status()),
        )

        if r.browser is not None:
            self._build_browser()

        if r.registry is not None:
            for schema in r.registry.schemas():
                dotted = schema["name"]
                if self.cfg.tools.enabled is not None and dotted not in self.cfg.tools.enabled:
                    continue
                if dotted in self.cfg.tools.disabled:
                    continue
                mcp_name = dotted.replace(".", "_")
                spec = ToolSpec(
                    name=mcp_name,
                    description=schema.get("description", dotted),
                    input_schema=schema.get("parameters", {"type": "object"}),
                    annotations={
                        "readOnlyHint": dotted.split(".")[-1]
                        in {
                            "read",
                            "list",
                            "stat",
                            "search",
                            "which",
                            "status",
                            "log",
                            "diff",
                            "branch",
                            "info",
                            "list_units",
                            "journal",
                            "inspect",
                            "logs",
                        }
                    },
                )
                self._add(spec, self._structured_handler(dotted))

    def _structured_handler(self, dotted: str) -> Callable[[dict[str, Any]], Awaitable[ToolOutput]]:
        async def handler(a: dict[str, Any]) -> ToolOutput:
            return await self._j(self.router.call_structured(dotted, a))

        return handler

    def _build_browser(self) -> None:
        r = self.router
        b: Any = r.browser
        sel = {"type": "string", "description": "CSS selector"}

        async def refs(coro: Awaitable[Any]) -> list[dict[str, Any]]:
            return [_ref(x) for x in await coro]

        async def ref1(coro: Awaitable[Any]) -> dict[str, Any]:
            return _ref(await coro)

        async def url_title() -> dict[str, str]:
            return {"url": await b.current_url(), "title": await b.title()}

        async def tabs() -> list[dict[str, Any]]:
            return [
                {k: getattr(t, k) for k in ("target_id", "url", "title") if hasattr(t, k)}
                for t in await b.list_tabs()
            ]

        self._add(
            _spec(
                "browser_navigate",
                "Navigate the agent's browser tab to a URL and wait for load.",
                {"url": {"type": "string"}},
                ["url"],
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.navigate",
                    a.get("url"),
                    {"url": a.get("url")},
                    lambda: b.navigate(str(a["url"])),
                )
            ),
        )
        self._add(
            _spec("browser_current_url", "Current URL and title.", {}, read_only=True),
            lambda a: self._j(r.browser_call("browser.read", None, {}, url_title)),
        )
        self._add(
            _spec(
                "browser_find",
                "Find elements by CSS selector.",
                {"selector": sel, "limit": {"type": "integer"}},
                ["selector"],
                read_only=True,
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.read",
                    a.get("selector"),
                    {},
                    lambda: refs(b.find(str(a["selector"]), limit=int(a.get("limit", 20)))),
                )
            ),
        )
        self._add(
            _spec(
                "browser_click",
                "Click the first element matching a selector (real mouse event at its centre).",
                {"selector": sel},
                ["selector"],
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.click",
                    a.get("selector"),
                    {"selector": a.get("selector")},
                    lambda: b.click(str(a["selector"])),
                )
            ),
        )
        self._add(
            _spec(
                "browser_type",
                "Type text into the element matching a selector.",
                {"selector": sel, "text": {"type": "string"}, "clear": {"type": "boolean"}},
                ["selector", "text"],
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.type",
                    a.get("selector"),
                    {"selector": a.get("selector"), "sensitive": True},
                    lambda: b.type_text(
                        str(a["selector"]), str(a["text"]), clear=bool(a.get("clear", True))
                    ),
                )
            ),
        )
        self._add(
            _spec(
                "browser_read_text",
                "Visible text of the page or a selector.",
                {"selector": sel, "max_chars": {"type": "integer"}},
                [],
                read_only=True,
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.read",
                    a.get("selector"),
                    {},
                    lambda: b.read_text(
                        a.get("selector"), max_chars=int(a.get("max_chars", 20000))
                    ),
                )
            ),
        )
        self._add(
            _spec(
                "browser_snapshot",
                "Compact DOM/accessibility outline — the semantic alternative to a screenshot.",
                {"max_chars": {"type": "integer"}},
                [],
                read_only=True,
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.read",
                    None,
                    {},
                    lambda: b.dom_snapshot(max_chars=int(a.get("max_chars", 20000))),
                )
            ),
        )
        self._add(
            _spec(
                "browser_wait_for",
                "Wait for a selector to appear.",
                {"selector": sel, "timeout_s": {"type": "number"}},
                ["selector"],
                read_only=True,
            ),
            lambda a: self._j(
                r.browser_call(
                    "browser.read",
                    a.get("selector"),
                    {},
                    lambda: ref1(
                        b.wait_for_selector(
                            str(a["selector"]), timeout=float(a.get("timeout_s", 15))
                        )
                    ),
                )
            ),
        )
        self._add(
            _spec("browser_tabs", "List open tabs.", {}, read_only=True),
            lambda a: self._j(r.browser_call("browser.read", None, {}, tabs)),
        )

    # -- handlers -----------------------------------------------------------------------
    async def _ptr(self, kind: ActionKind, a: dict[str, Any]) -> ToolOutput:
        if kind is ActionKind.DRAG:
            path = [(int(p[0]), int(p[1])) for p in a.get("path", [])]
            out = await self.router.pointer(
                kind, 0, 0, button=str(a.get("button", "left")), path=path
            )
        else:
            out = await self.router.pointer(
                kind,
                int(a["x"]),
                int(a["y"]),
                button=str(a.get("button", "left")),
                count=int(a.get("count", 1)),
                dx=int(a.get("dx", 0)),
                dy=int(a.get("dy", 0)),
            )
        return await self._after_action(out.to_dict(), a)

    async def _kbd(self, kind: ActionKind, a: dict[str, Any]) -> ToolOutput:
        out = await self.router.keyboard(
            kind, text=str(a.get("text", "")), keys=[str(k) for k in a.get("keys", [])]
        )
        return await self._after_action(out.to_dict(), a)

    async def _wait(self, a: dict[str, Any]) -> ToolOutput:
        out = await self.router.wait(float(a.get("seconds", 2.0)))
        return await self._after_action(out.to_dict(), a)

    async def _j(self, coro: Awaitable[dict[str, Any]]) -> ToolOutput:
        try:
            res = await coro
        except Exception as e:
            return ToolOutput(text=self._json({"ok": False, "error": str(e)}), is_error=True)
        return ToolOutput(text=self._json(res), is_error=not res.get("ok", True))

    async def _j_sync(self, res: dict[str, Any]) -> ToolOutput:
        return ToolOutput(text=self._json(res))


def _ref(r: Any) -> dict[str, Any]:
    return {
        k: getattr(r, k) for k in ("index", "tag", "text", "attributes", "rect") if hasattr(r, k)
    }
