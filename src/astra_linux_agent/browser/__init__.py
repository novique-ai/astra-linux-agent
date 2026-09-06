"""Loopback-only Chrome DevTools Protocol browser automation."""

from .cdp import CDPConnection
from .errors import (
    BrowserError,
    BrowserEvaluationError,
    BrowserLaunchError,
    BrowserNotFoundError,
    CDPError,
    CDPTimeoutError,
    ElementNotFoundError,
    InvalidEndpointError,
    NavigationError,
    PolicyAuthorizationError,
    ProfileDirectoryError,
    WebSocketClosedError,
    WebSocketError,
    WebSocketHandshakeError,
)
from .launcher import BrowserLauncher, LaunchedBrowser, discover_browser
from .session import BrowserSession, ElementRef, TabInfo, WindowHint

__all__ = [
    "BrowserError",
    "BrowserEvaluationError",
    "BrowserLaunchError",
    "BrowserLauncher",
    "BrowserNotFoundError",
    "BrowserSession",
    "CDPConnection",
    "CDPError",
    "CDPTimeoutError",
    "ElementNotFoundError",
    "ElementRef",
    "InvalidEndpointError",
    "LaunchedBrowser",
    "NavigationError",
    "PolicyAuthorizationError",
    "ProfileDirectoryError",
    "TabInfo",
    "WebSocketClosedError",
    "WebSocketError",
    "WebSocketHandshakeError",
    "WindowHint",
    "discover_browser",
]
