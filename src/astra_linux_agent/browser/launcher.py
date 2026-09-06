"""Secure Chromium-family browser discovery, launch, and lifecycle management."""

from __future__ import annotations

import asyncio
import inspect
import os
import shutil
import signal
import socket
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType

import httpx

from astra_linux_agent.policy.intent import Intent, Lane
from astra_linux_agent.policy.model import Decision, PolicyVerdict

from .cdp import CDPConnection, assert_loopback_websocket_url, get_json_version
from .errors import (
    BrowserLaunchError,
    BrowserNotFoundError,
    PolicyAuthorizationError,
    ProfileDirectoryError,
)

BROWSER_CANDIDATES = (
    "brave",
    "brave-browser",
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "microsoft-edge",
)
Authorizer = Callable[[Intent], PolicyVerdict | Awaitable[PolicyVerdict | None] | None]


def reserve_ephemeral_port() -> int:
    """Ask the kernel for a currently free IPv4 loopback TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def discover_browser(
    explicit_path: str | os.PathLike[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Find a browser in the documented explicit, environment, then PATH order."""
    environment = os.environ if env is None else env
    requests: list[str] = []
    if explicit_path is not None:
        requests.append(os.fspath(explicit_path))
    configured = environment.get("ASTRA_BROWSER")
    if configured:
        requests.append(configured)
    requests.extend(BROWSER_CANDIDATES)
    path = environment.get("PATH", os.defpath)
    for request in requests:
        resolved = shutil.which(request, path=path)
        if resolved is not None:
            return Path(resolved)
    raise BrowserNotFoundError(requests)


def create_profile_directory(path: Path | None = None) -> Path:
    """Create a new private profile, refusing any pre-existing explicit path."""
    if path is not None:
        try:
            path.mkdir(mode=0o700, parents=False, exist_ok=False)
        except FileExistsError as exc:
            raise ProfileDirectoryError("refusing to use a pre-existing browser profile") from exc
        except OSError as exc:
            raise ProfileDirectoryError("could not create the private browser profile") from exc
        return path
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    parent = Path(runtime) if runtime and Path(runtime).is_dir() else None
    try:
        created = tempfile.mkdtemp(prefix="astra-browser-", dir=parent)
    except OSError as exc:
        if parent is None:
            raise ProfileDirectoryError("could not create the private browser profile") from exc
        try:
            created = tempfile.mkdtemp(prefix="astra-browser-")
        except OSError as fallback_exc:
            raise ProfileDirectoryError(
                "could not create the private browser profile"
            ) from fallback_exc
    os.chmod(created, 0o700)
    return Path(created)


@dataclass(slots=True)
class LaunchedBrowser:
    """A running isolated browser and its local CDP discovery details."""

    process: asyncio.subprocess.Process
    port: int
    profile_dir: Path
    executable: Path
    websocket_url: str = field(repr=False)
    shutdown_timeout: float = 5.0
    _closed: bool = field(default=False, init=False, repr=False)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def pid(self) -> int:
        return self.process.pid

    @property
    def downloads(self) -> Path:
        return self.profile_dir / "Downloads"

    async def connect(self, *, timeout: float = 10.0) -> CDPConnection:
        return await CDPConnection.connect(self.websocket_url, timeout=timeout)

    async def close(self) -> None:
        """Terminate the process group and remove only the profile we created."""
        if self._closed:
            return
        self._closed = True
        if self.process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                async with asyncio.timeout(self.shutdown_timeout):
                    await self.process.wait()
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                await self.process.wait()
        shutil.rmtree(self.profile_dir, ignore_errors=True)

    async def __aenter__(self) -> LaunchedBrowser:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()


class BrowserLauncher:
    """Launch a hardened, temporary-profile Chromium instance on loopback."""

    def __init__(
        self,
        browser_path: str | os.PathLike[str] | None = None,
        *,
        headless: bool = False,
        window_size: tuple[int, int] = (1280, 900),
        extra_args: Sequence[str] = (),
        startup_timeout: float = 15.0,
        shutdown_timeout: float = 5.0,
        authorizer: Authorizer | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if any(value <= 0 for value in window_size):
            raise ValueError("window dimensions must be positive")
        if startup_timeout <= 0 or shutdown_timeout <= 0:
            raise ValueError("browser timeouts must be positive")
        protected = (
            "--remote-debugging-address",
            "--remote-debugging-port",
            "--remote-debugging-pipe",
            "--user-data-dir",
            "--password-store",
        )
        if any(
            arg == name or arg.startswith(f"{name}=") for arg in extra_args for name in protected
        ):
            raise ValueError("extra_args may not override browser isolation or CDP security flags")
        self.browser_path = browser_path
        self.headless = headless
        self.window_size = window_size
        self.extra_args = tuple(extra_args)
        self.startup_timeout = startup_timeout
        self.shutdown_timeout = shutdown_timeout
        self.authorizer = authorizer
        self.env = os.environ if env is None else env
        self._browser: LaunchedBrowser | None = None

    async def launch(self) -> LaunchedBrowser:
        if self._browser is not None:
            raise BrowserLaunchError("this launcher has already started a browser")
        executable = discover_browser(self.browser_path, env=self.env)
        await self._authorize(
            Intent(
                action="browser.launch",
                lane=Lane.PROCESS,
                resource=str(executable),
                details={"headless": self.headless, "window_size": self.window_size},
            )
        )
        profile = create_profile_directory()
        downloads = profile / "Downloads"
        downloads.mkdir(mode=0o700)
        port = reserve_ephemeral_port()
        width, height = self.window_size
        args = [
            str(executable),
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--ozone-platform-hint=auto",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--password-store=basic",
            f"--window-size={width},{height}",
        ]
        if self.headless:
            args.append("--headless=new")
        args.extend(self.extra_args)
        args.append("about:blank")
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
                env=dict(self.env),
            )
            websocket_url = await self._wait_until_ready(process, port)
            browser = LaunchedBrowser(
                process=process,
                port=port,
                profile_dir=profile,
                executable=executable,
                websocket_url=websocket_url,
                shutdown_timeout=self.shutdown_timeout,
            )
            self._browser = browser
            return browser
        except BaseException as exc:
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
            shutil.rmtree(profile, ignore_errors=True)
            if isinstance(exc, OSError):
                raise BrowserLaunchError("could not start the browser process") from exc
            raise

    async def _wait_until_ready(self, process: asyncio.subprocess.Process, port: int) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.startup_timeout
        base_url = f"http://127.0.0.1:{port}"
        while loop.time() < deadline:
            if process.returncode is not None:
                raise BrowserLaunchError(
                    f"browser exited before CDP was ready (status {process.returncode})"
                )
            try:
                version = await get_json_version(base_url, timeout=0.5)
                endpoint = version.get("webSocketDebuggerUrl")
                if isinstance(endpoint, str):
                    assert_loopback_websocket_url(endpoint)
                    return endpoint
            except (httpx.HTTPError, OSError, ValueError):
                pass
            remaining = deadline - loop.time()
            if remaining > 0:
                await asyncio.sleep(min(0.05, remaining))
        raise BrowserLaunchError("browser did not expose a loopback CDP endpoint before timeout")

    async def _authorize(self, intent: Intent) -> None:
        if self.authorizer is None:
            raise PolicyAuthorizationError("browser launch requires a policy authorizer")
        result = self.authorizer(intent)
        if inspect.isawaitable(result):
            result = await result
        if result is not None and result.decision is not Decision.ALLOW:
            raise PolicyAuthorizationError(result.explanation)

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None

    async def __aenter__(self) -> LaunchedBrowser:
        return await self.launch()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()
