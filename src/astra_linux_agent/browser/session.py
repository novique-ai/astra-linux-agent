"""Semantic CDP control that can safely coexist with visual computer use.

Semantic DOM actions and compositor-driven visual clicks must never interleave.  Every public
operation in :class:`BrowserSession` takes ``control_lock``.  A visual lane must take that same
lock while it targets this browser window.  Multi-step callers can use ``async with
session.exclusive():``; the session recognizes that ownership and does not deadlock on nested
semantic calls.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astra_linux_agent.geometry import Point, Rect
from astra_linux_agent.policy.intent import Intent, Lane
from astra_linux_agent.policy.model import Decision, PolicyVerdict

from .cdp import CDPConnection, JSONDict
from .errors import (
    BrowserError,
    BrowserEvaluationError,
    ElementNotFoundError,
    NavigationError,
    PolicyAuthorizationError,
)
from .launcher import LaunchedBrowser

Authorizer = Callable[
    [Intent], PolicyVerdict | Awaitable[PolicyVerdict | None] | None
]


@dataclass(frozen=True, slots=True)
class ElementRef:
    """A stable-enough reference to one result from :meth:`BrowserSession.find`."""

    index: int
    tag: str
    text: str
    attributes: dict[str, str]
    rect: Rect
    _node_id: int | None = field(default=None, repr=False, compare=False)
    _selector: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class TabInfo:
    target_id: str
    title: str
    url: str
    active: bool


@dataclass(frozen=True, slots=True)
class WindowHint:
    process_pid: int
    title_prefix: str


class BrowserSession:
    """A typed semantic API over a flattened CDP target session."""

    def __init__(
        self,
        connection: CDPConnection,
        session_id: str,
        target_id: str,
        *,
        browser: LaunchedBrowser | None = None,
        authorizer: Authorizer | None = None,
        owns_connection: bool = False,
    ) -> None:
        self.connection = connection
        self.session_id = session_id
        self.target_id = target_id
        self.browser = browser
        self.authorizer = authorizer
        self.control_lock = asyncio.Lock()
        self._control_owner: asyncio.Task[Any] | None = None
        self._control_depth = 0
        self._owns_connection = owns_connection
        self._closed = False

    @classmethod
    async def create(
        cls,
        browser: LaunchedBrowser,
        *,
        target_id: str | None = None,
        authorizer: Authorizer | None = None,
    ) -> BrowserSession:
        """Connect to a launched browser and attach to its first page target."""
        if authorizer is None:
            raise PolicyAuthorizationError("browser connection requires a policy authorizer")
        authorized = authorizer(
            Intent("browser.connect", Lane.NETWORK, "loopback-cdp", {"target_id": target_id})
        )
        if inspect.isawaitable(authorized):
            authorized = await authorized
        if authorized is not None and authorized.decision is not Decision.ALLOW:
            raise PolicyAuthorizationError(authorized.explanation)
        connection = await browser.connect()
        try:
            targets = await connection.send("Target.getTargets")
            infos = targets.get("targetInfos", [])
            pages = [item for item in infos if item.get("type") == "page"]
            selected = target_id or (str(pages[0]["targetId"]) if pages else None)
            if selected is None:
                created = await connection.send("Target.createTarget", {"url": "about:blank"})
                selected = str(created["targetId"])
            session_id = await connection.attach_to_target(selected)
            instance = cls(
                connection,
                session_id,
                selected,
                browser=browser,
                authorizer=authorizer,
                owns_connection=True,
            )
            await connection.send(
                "Browser.setDownloadBehavior",
                {"behavior": "allow", "downloadPath": str(browser.downloads)},
            )
            await instance._enable_domains()
            return instance
        except BaseException:
            await connection.close()
            raise

    @asynccontextmanager
    async def exclusive(self) -> AsyncIterator[BrowserSession]:
        """Hold the semantic/visual exclusion lock across a group of actions."""
        async with self._control():
            yield self

    @asynccontextmanager
    async def _control(self) -> AsyncIterator[None]:
        task = asyncio.current_task()
        if task is not None and task is self._control_owner:
            self._control_depth += 1
            try:
                yield
            finally:
                self._control_depth -= 1
            return
        async with self.control_lock:
            self._control_owner = task
            self._control_depth = 1
            try:
                yield
            finally:
                self._control_depth = 0
                self._control_owner = None

    async def navigate(
        self, url: str, *, wait_until: str = "load", timeout: float = 30.0
    ) -> JSONDict:
        """Navigate and wait for a protocol lifecycle event, never a fixed delay."""
        event_names = {
            "load": ("Page.loadEventFired",),
            "frame_stopped": ("Page.frameStoppedLoading",),
        }
        if wait_until not in event_names:
            raise ValueError("wait_until must be 'load' or 'frame_stopped'")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        async with self._control():
            await self._authorize("browser.navigate", url, {"wait_until": wait_until})
            event_future: asyncio.Future[JSONDict] = asyncio.get_running_loop().create_future()

            def loaded(params: JSONDict) -> None:
                if self._event_is_current(params) and not event_future.done():
                    event_future.set_result(params)

            unsubscribers = [self.connection.on(name, loaded) for name in event_names[wait_until]]
            try:
                result = await self._send("Page.navigate", {"url": url}, timeout=timeout)
                error_text = result.get("errorText")
                if error_text:
                    raise NavigationError(str(error_text))
                async with asyncio.timeout(timeout):
                    await event_future
                return result
            except TimeoutError as exc:
                raise NavigationError("navigation timed out") from exc
            finally:
                for unsubscribe in unsubscribers:
                    unsubscribe()
                if not event_future.done():
                    event_future.cancel()

    async def current_url(self) -> str:
        async with self._control():
            await self._authorize("browser.current_url", None, {})
            return str(await self._evaluate_value("location.href"))

    async def title(self) -> str:
        async with self._control():
            await self._authorize("browser.title", None, {})
            return str(await self._evaluate_value("document.title"))

    async def find(self, selector: str, *, limit: int = 50) -> list[ElementRef]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        async with self._control():
            await self._authorize("browser.find", selector, {"limit": limit})
            root = await self._document_node()
            result = await self._send(
                "DOM.querySelectorAll", {"nodeId": root, "selector": selector}
            )
            node_ids = result.get("nodeIds", [])[:limit]
            elements: list[ElementRef] = []
            for index, node_id in enumerate(node_ids):
                elements.append(await self._describe_element(int(node_id), index, selector))
            return elements

    async def click(self, target: str | ElementRef) -> None:
        async with self._control():
            node_id = await self._resolve_target(target)
            resource = target if isinstance(target, str) else target._selector
            await self._authorize("browser.click", resource, {})
            model = await self._send("DOM.getBoxModel", {"nodeId": node_id})
            points = model.get("model", {}).get("content", [])
            if not isinstance(points, list) or len(points) < 8:
                raise BrowserError("element has no clickable box model")
            rect = _rect_from_quad(points)
            centre: Point = rect.center
            common = {"x": centre.x, "y": centre.y, "button": "left", "clickCount": 1}
            await self._send("Input.dispatchMouseEvent", {"type": "mouseMoved", **common})
            await self._send("Input.dispatchMouseEvent", {"type": "mousePressed", **common})
            await self._send("Input.dispatchMouseEvent", {"type": "mouseReleased", **common})

    async def type_text(self, selector: str, text: str, *, clear: bool = True) -> None:
        async with self._control():
            await self._authorize("browser.type_text", selector, {"text": text, "clear": clear})
            node_id = await self._resolve_target(selector)
            await self._send("DOM.focus", {"nodeId": node_id})
            if clear:
                await self._dispatch_key("rawKeyDown", "a", code="KeyA", modifiers=2)
                await self._dispatch_key("keyUp", "a", code="KeyA", modifiers=2)
                await self._dispatch_key("rawKeyDown", "Backspace", code="Backspace")
                await self._dispatch_key("keyUp", "Backspace", code="Backspace")
            await self._send("Input.insertText", {"text": text})

    async def press(self, key: str) -> None:
        async with self._control():
            await self._authorize("browser.press", None, {"key": key})
            parts = [part.strip() for part in key.split("+") if part.strip()]
            if not parts:
                raise ValueError("key must not be empty")
            modifiers = 0
            modifier_bits = {"ALT": 1, "CTRL": 2, "CONTROL": 2, "META": 4, "SHIFT": 8}
            for modifier in parts[:-1]:
                try:
                    modifiers |= modifier_bits[modifier.upper()]
                except KeyError as exc:
                    raise ValueError(f"unsupported modifier: {modifier}") from exc
            name = _normalise_key(parts[-1])
            code = _key_code(name)
            text = name if len(name) == 1 and not modifiers & 7 else ""
            await self._dispatch_key(
                "keyDown", name, code=code, modifiers=modifiers, text=text
            )
            await self._dispatch_key("keyUp", name, code=code, modifiers=modifiers)

    async def read_text(self, selector: str | None = None, *, max_chars: int = 100_000) -> str:
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        async with self._control():
            await self._authorize("browser.read_text", selector, {"max_chars": max_chars})
            selector_json = json.dumps(selector)
            expression = (
                "(() => { const s = "
                + selector_json
                + "; const e = s === null ? document.body : document.querySelector(s); "
                "if (!e) throw new Error('element not found'); return e.innerText ?? e.textContent ?? ''; })()"
            )
            try:
                value = await self._evaluate_value(expression)
            except BrowserEvaluationError as exc:
                if "element not found" in str(exc):
                    raise ElementNotFoundError(selector or "document") from exc
                raise
            return str(value)[:max_chars]

    async def dom_snapshot(self, *, max_chars: int = 100_000) -> str:
        """Return a compact visible-element outline, not page HTML."""
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        expression = """(() => {
          const out = [];
          for (const e of document.querySelectorAll('body *')) {
            const r = e.getBoundingClientRect(), s = getComputedStyle(e);
            const visible = s.display !== 'none' && s.visibility !== 'hidden' &&
              Number(s.opacity) !== 0 && r.width > 0 && r.height > 0;
            if (!visible) continue;
            const tag = e.tagName.toLowerCase();
            const role = e.getAttribute('role') || '';
            const name = e.getAttribute('aria-label') || e.getAttribute('alt') ||
              e.getAttribute('title') || (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 160);
            const href = e.href || '';
            const value = 'value' in e ? String(e.value).slice(0, 160) : '';
            if (role || name || href || value || /^(a|button|input|select|textarea|h[1-6])$/.test(tag))
              out.push({tag, role, name, href, value, visible});
          }
          return out.map(x => [x.tag, x.role && `role=${JSON.stringify(x.role)}`,
            x.name && `name=${JSON.stringify(x.name)}`, x.href && `href=${JSON.stringify(x.href)}`,
            x.value && `value=${JSON.stringify(x.value)}`, 'visible=true'].filter(Boolean).join(' ')).join('\\n');
        })()"""
        async with self._control():
            await self._authorize("browser.dom_snapshot", None, {"max_chars": max_chars})
            return str(await self._evaluate_value(expression))[:max_chars]

    async def evaluate(self, expression: str) -> Any:
        async with self._control():
            await self._authorize("browser.evaluate", None, {"expression": expression})
            return await self._evaluate_value(expression)

    async def wait_for_selector(self, selector: str, *, timeout: float = 30.0) -> ElementRef:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        selector_json = json.dumps(selector)
        expression = f"""new Promise(resolve => {{
          const found = document.querySelector({selector_json});
          if (found) {{ resolve(true); return; }}
          const observer = new MutationObserver(() => {{
            if (document.querySelector({selector_json})) {{ observer.disconnect(); resolve(true); }}
          }});
          observer.observe(document.documentElement, {{childList: true, subtree: true, attributes: true}});
        }})"""
        async with self._control():
            await self._authorize("browser.wait_for_selector", selector, {"timeout": timeout})
            await self._evaluate_value(expression, timeout=timeout)
            node_id = await self._resolve_target(selector)
            return await self._describe_element(node_id, 0, selector)

    async def list_tabs(self) -> list[TabInfo]:
        async with self._control():
            await self._authorize("browser.list_tabs", None, {})
            result = await self.connection.send("Target.getTargets")
            return [
                TabInfo(
                    target_id=str(item["targetId"]),
                    title=str(item.get("title", "")),
                    url=str(item.get("url", "")),
                    active=str(item["targetId"]) == self.target_id,
                )
                for item in result.get("targetInfos", [])
                if item.get("type") == "page"
            ]

    async def new_tab(self, url: str = "about:blank") -> TabInfo:
        async with self._control():
            await self._authorize("browser.new_tab", url, {})
            result = await self.connection.send("Target.createTarget", {"url": url})
            target_id = str(result["targetId"])
            return TabInfo(target_id=target_id, title="", url=url, active=False)

    async def switch_tab(self, target_id: str) -> None:
        async with self._control():
            await self._authorize("browser.switch_tab", target_id, {})
            new_session = await self.connection.attach_to_target(target_id)
            old_session = self.session_id
            self.session_id = new_session
            self.target_id = target_id
            try:
                await self._enable_domains()
            except BaseException:
                self.session_id = old_session
                raise
            with suppress(BrowserError):
                await self.connection.send("Target.detachFromTarget", {"sessionId": old_session})

    async def close_tab(self, target_id: str) -> None:
        async with self._control():
            await self._authorize("browser.close_tab", target_id, {})
            result = await self.connection.send("Target.closeTarget", {"targetId": target_id})
            if result.get("success") is False:
                raise BrowserError("browser refused to close the target")
            if target_id == self.target_id:
                tabs = await self.connection.send("Target.getTargets")
                pages = [
                    item
                    for item in tabs.get("targetInfos", [])
                    if item.get("type") == "page" and item.get("targetId") != target_id
                ]
                if pages:
                    self.target_id = str(pages[0]["targetId"])
                    self.session_id = await self.connection.attach_to_target(self.target_id)
                    await self._enable_domains()

    async def screenshot(self) -> bytes:
        async with self._control():
            await self._authorize("browser.screenshot", None, {})
            result = await self._send("Page.captureScreenshot", {"format": "png"})
            data = result.get("data")
            if not isinstance(data, str):
                raise BrowserError("browser returned no screenshot data")
            try:
                return base64.b64decode(data, validate=True)
            except ValueError as exc:
                raise BrowserError("browser returned invalid screenshot data") from exc

    def download_dir(self) -> Path:
        if self.browser is None:
            raise BrowserError("download directory is unavailable for an external browser")
        return self.browser.downloads

    async def window_hint(self) -> WindowHint:
        if self.browser is None:
            raise BrowserError("window hint is unavailable for an external browser")
        async with self._control():
            await self._authorize("browser.window_hint", None, {})
            title = str(await self._evaluate_value("document.title"))
            prefix = title[:80] or self.browser.executable.stem
            return WindowHint(process_pid=self.browser.pid, title_prefix=prefix)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_connection:
            await self.connection.close()

    async def __aenter__(self) -> BrowserSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def _enable_domains(self) -> None:
        for domain in ("Page.enable", "DOM.enable", "Runtime.enable"):
            await self._send(domain)

    async def _send(
        self, method: str, params: JSONDict | None = None, *, timeout: float | None = None
    ) -> JSONDict:
        return await self.connection.send(
            method, params, session_id=self.session_id, timeout=timeout
        )

    async def _document_node(self) -> int:
        result = await self._send("DOM.getDocument", {"depth": 0, "pierce": True})
        try:
            return int(result["root"]["nodeId"])
        except (KeyError, TypeError, ValueError) as exc:
            raise BrowserError("browser returned no document node") from exc

    async def _resolve_target(self, target: str | ElementRef) -> int:
        if isinstance(target, ElementRef):
            if target._node_id is None:
                raise ElementNotFoundError("element reference is not bound to this session")
            return target._node_id
        root = await self._document_node()
        result = await self._send("DOM.querySelector", {"nodeId": root, "selector": target})
        node_id = int(result.get("nodeId", 0))
        if node_id == 0:
            raise ElementNotFoundError(target)
        return node_id

    async def _describe_element(self, node_id: int, index: int, selector: str) -> ElementRef:
        resolved = await self._send("DOM.resolveNode", {"nodeId": node_id})
        object_id = resolved.get("object", {}).get("objectId")
        if not isinstance(object_id, str):
            raise BrowserError("browser could not resolve a DOM node")
        described = await self._send(
            "Runtime.callFunctionOn",
            {
                "objectId": object_id,
                "functionDeclaration": """function() {
                  const r = this.getBoundingClientRect(); const attrs = {};
                  for (const a of this.attributes || []) attrs[a.name] = a.value;
                  return {tag: this.tagName.toLowerCase(), text: (this.innerText || this.textContent || '')
                    .trim().replace(/\\s+/g, ' ').slice(0, 1000), attrs,
                    rect: {x:r.x, y:r.y, width:r.width, height:r.height}};
                }""",
                "returnByValue": True,
            },
        )
        value = described.get("result", {}).get("value", {})
        rect = value.get("rect", {})
        return ElementRef(
            index=index,
            tag=str(value.get("tag", "")),
            text=str(value.get("text", "")),
            attributes={str(k): str(v) for k, v in value.get("attrs", {}).items()},
            rect=Rect(
                float(rect.get("x", 0)),
                float(rect.get("y", 0)),
                float(rect.get("width", 0)),
                float(rect.get("height", 0)),
            ),
            _node_id=node_id,
            _selector=selector,
        )

    async def _evaluate_value(self, expression: str, *, timeout: float | None = None) -> Any:
        result = await self._send(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            timeout=timeout,
        )
        exception = result.get("exceptionDetails")
        if isinstance(exception, dict):
            description = exception.get("exception", {}).get("description")
            message = description or exception.get("text") or "JavaScript evaluation failed"
            raise BrowserEvaluationError(str(message))
        return result.get("result", {}).get("value")

    async def _dispatch_key(
        self,
        event_type: str,
        key: str,
        *,
        code: str,
        modifiers: int = 0,
        text: str = "",
    ) -> None:
        params: JSONDict = {
            "type": event_type,
            "key": key,
            "code": code,
            "modifiers": modifiers,
        }
        if text:
            params["text"] = text
        await self._send("Input.dispatchKeyEvent", params)

    async def _authorize(
        self, action: str, resource: str | None, details: dict[str, Any]
    ) -> None:
        if self.authorizer is None:
            raise PolicyAuthorizationError("browser operation requires a policy authorizer")
        outcome = self.authorizer(
            Intent(action=action, lane=Lane.BROWSER, resource=resource, details=details)
        )
        if inspect.isawaitable(outcome):
            outcome = await outcome
        if outcome is not None and outcome.decision is not Decision.ALLOW:
            raise PolicyAuthorizationError(outcome.explanation)

    def _event_is_current(self, params: JSONDict) -> bool:
        event_session = params.get("_sessionId")
        return event_session is None or event_session == self.session_id


def _rect_from_quad(points: list[Any]) -> Rect:
    xs = [float(value) for value in points[0::2]]
    ys = [float(value) for value in points[1::2]]
    left, right = min(xs), max(xs)
    top, bottom = min(ys), max(ys)
    return Rect(left, top, right - left, bottom - top)


def _normalise_key(key: str) -> str:
    aliases = {
        "ENTER": "Enter",
        "RETURN": "Enter",
        "ESC": "Escape",
        "ESCAPE": "Escape",
        "TAB": "Tab",
        "BACKSPACE": "Backspace",
        "DELETE": "Delete",
        "SPACE": " ",
        "ARROWUP": "ArrowUp",
        "ARROWDOWN": "ArrowDown",
        "ARROWLEFT": "ArrowLeft",
        "ARROWRIGHT": "ArrowRight",
    }
    return aliases.get(key.upper(), key)


def _key_code(key: str) -> str:
    if len(key) == 1 and key.isalpha():
        return f"Key{key.upper()}"
    if len(key) == 1 and key.isdigit():
        return f"Digit{key}"
    return {" ": "Space"}.get(key, key)
