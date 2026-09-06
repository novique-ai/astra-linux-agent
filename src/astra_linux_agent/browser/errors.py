"""Typed failures raised by the browser semantic lane."""

from __future__ import annotations

import re


class BrowserError(RuntimeError):
    """Base class for browser-lane failures."""


class BrowserNotFoundError(BrowserError):
    """No supported Chromium-family browser executable was found."""

    def __init__(self, tried: list[str]) -> None:
        self.tried = tuple(tried)
        super().__init__(f"browser executable not found; tried: {', '.join(tried)}")


class BrowserLaunchError(BrowserError):
    """The browser process could not be launched or did not become ready."""


class ProfileDirectoryError(BrowserLaunchError):
    """A private throwaway browser profile could not be created safely."""


class InvalidEndpointError(BrowserError):
    """A CDP endpoint is invalid or is not restricted to loopback."""


class WebSocketError(BrowserError):
    """The WebSocket transport failed."""


class WebSocketHandshakeError(WebSocketError):
    """The peer rejected or corrupted the WebSocket opening handshake."""


class WebSocketClosedError(WebSocketError):
    """The WebSocket peer closed the connection."""

    def __init__(self, code: int = 1006, reason: str = "") -> None:
        self.code = code
        self.reason = reason
        detail = f"WebSocket closed with status {code}"
        if reason:
            detail += f": {reason}"
        super().__init__(detail)


class CDPError(BrowserError):
    """A Chrome DevTools Protocol method returned an error."""

    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = re.sub(r"wss?://[^\s\"']+", "[redacted WebSocket endpoint]", message)
        super().__init__(f"CDP error {code}: {self.message}")


class CDPTimeoutError(BrowserError, TimeoutError):
    """A CDP operation exceeded its deadline."""


class ElementNotFoundError(BrowserError):
    """A requested DOM element does not exist."""


class BrowserEvaluationError(BrowserError):
    """JavaScript evaluation failed."""


class NavigationError(BrowserError):
    """A page navigation failed."""


class PolicyAuthorizationError(BrowserError):
    """A consequential browser operation has no policy authorization path."""
