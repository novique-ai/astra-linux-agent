from __future__ import annotations

import re
from pathlib import Path

import pytest

from astra_linux_agent.config import AgentConfig, RuntimeConfig
from astra_linux_agent.desktop.observe import DesktopObserver
from astra_linux_agent.desktop.observe.png import decode_png
from astra_linux_agent.mcp import CallContext, ImageAttachment
from astra_linux_agent.router import CapabilityRouter, ScopeGuard
from astra_linux_agent.router.mcp_bridge import ElicitationConfirmation, RouterToolProvider
from astra_linux_agent.tools.base import ToolContext
from astra_linux_agent.tools.registry import default_registry

from .fakes import (
    CompatObserveOptions,
    FakeCaptureBackend,
    FakeCompositorBackend,
    FakeInputBackend,
    RecordingConfirmer,
    make_policy,
    make_window,
)


def make_provider(
    tmp_path: Path,
    *,
    cfg: AgentConfig | None = None,
    policy_confirmer: object | None = None,
) -> tuple[RouterToolProvider, CapabilityRouter, FakeCaptureBackend, FakeInputBackend]:
    config = cfg or AgentConfig(stage="desktop")
    backend = FakeCompositorBackend(
        windows=[make_window(app_id="org.gnome.TextEditor", title="notes")]
    )
    capture = FakeCaptureBackend()
    input_backend = FakeInputBackend()
    router = CapabilityRouter(
        policy=make_policy(tmp_path, confirmer=policy_confirmer),  # type: ignore[arg-type]
        scope=ScopeGuard("desktop"),
        observer=DesktopObserver(backend, capture),
        backend=backend,
        input_backend=input_backend,
        registry=default_registry(ToolContext([tmp_path], cwd=tmp_path)),
        runtime_cfg=RuntimeConfig(stability_timeout_s=0.01, quiet_ms=0),
        default_observe=CompatObserveOptions(),
    )
    return RouterToolProvider(router, config), router, capture, input_backend


def call_context(answer: bool = True) -> tuple[CallContext, RecordingConfirmer]:
    confirmer = RecordingConfirmer(answer)
    return CallContext(1, None, confirmer), confirmer


def test_list_tools_are_mcp_safe_and_respect_disabled_registry_tools(tmp_path: Path) -> None:
    cfg = AgentConfig(stage="desktop")
    cfg.tools.disabled = ["shell.run", "git.push"]
    provider, _, _, _ = make_provider(tmp_path, cfg=cfg)
    names = [tool.name for tool in provider.list_tools()]

    assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) for name in names)
    assert {
        "computer_screenshot",
        "computer_click",
        "desktop_state",
        "desktop_launch",
        "agent_status",
        "fs_read",
    } <= set(names)
    assert "shell_run" not in names
    assert "git_push" not in names
    assert all("." not in name for name in names)


@pytest.mark.asyncio
async def test_computer_screenshot_returns_png_and_desktop_state(tmp_path: Path) -> None:
    provider, _, _, _ = make_provider(tmp_path)
    ctx, _ = call_context()

    output = await provider.call_tool("computer_screenshot", {}, ctx)

    assert not output.is_error
    assert len(output.images) == 1
    image = output.images[0]
    assert isinstance(image, ImageAttachment)
    decoded = decode_png(image.png)
    assert (decoded.width, decoded.height) == (800, 600)
    assert output.text is not None and "DESKTOP_STATE " in output.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("auto_screenshot", "expected_images"), [(True, 1), (False, 0)])
async def test_click_returns_fresh_image_only_when_configured(
    tmp_path: Path, auto_screenshot: bool, expected_images: int
) -> None:
    cfg = AgentConfig(stage="desktop")
    cfg.codex.auto_screenshot = auto_screenshot
    provider, _, capture, _ = make_provider(
        tmp_path, cfg=cfg, policy_confirmer=RecordingConfirmer(True)
    )
    ctx, _ = call_context()
    await provider.call_tool("computer_screenshot", {}, ctx)
    captures_before = len(capture.calls)

    output = await provider.call_tool("computer_click", {"x": 100, "y": 100}, ctx)

    assert not output.is_error
    assert len(output.images) == expected_images
    if auto_screenshot:
        assert len(capture.calls) > captures_before


@pytest.mark.asyncio
async def test_denied_action_is_error_without_image(tmp_path: Path) -> None:
    provider, _, _, input_backend = make_provider(tmp_path)
    ctx, _ = call_context()

    output = await provider.call_tool("computer_click", {"x": 1, "y": 1}, ctx)

    assert output.is_error
    assert output.images == []
    assert input_backend.calls == []


@pytest.mark.asyncio
async def test_elicitation_confirmation_returns_false_without_context(tmp_path: Path) -> None:
    _, router, _, _ = make_provider(tmp_path)
    from astra_linux_agent.policy import Intent, Lane

    verdict = router.policy.evaluate(Intent("shell.run", Lane.SHELL, details={"argv": ["ls"]}))

    assert await ElicitationConfirmation().confirm(verdict) is False


@pytest.mark.asyncio
async def test_elicitation_forwards_to_call_context(tmp_path: Path) -> None:
    provider, router, _, input_backend = make_provider(
        tmp_path, policy_confirmer=ElicitationConfirmation()
    )
    # A terminal is focused: typed text is inferred to a shell command, and an
    # unknown command is CONFIRM by default -> elicitation reaches the human.
    router.backend.window_state = [make_window(app_id="kitty", title="~", focused=True)]
    ctx, ctx_confirmer = call_context(True)

    output = await provider.call_tool("computer_type", {"text": "frobnicate --now\n"}, ctx)

    assert not output.is_error
    assert input_backend.calls[0] == ("type", "frobnicate --now\n")
    assert len(ctx_confirmer.context_calls) == 1
    title, message, default = ctx_confirmer.context_calls[0]
    assert title.startswith("astra-linux-agent: allow shell.run")
    assert "rule=shell.unknown" in message
    assert default is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("included", "has_structured"), [(False, False), (True, True)])
async def test_structured_content_only_when_enabled(
    tmp_path: Path, included: bool, has_structured: bool
) -> None:
    cfg = AgentConfig(stage="desktop")
    cfg.codex.include_structured_content = included
    provider, _, _, _ = make_provider(tmp_path, cfg=cfg)
    ctx, _ = call_context()

    output = await provider.call_tool("computer_screenshot", {}, ctx)

    assert (output.structured is not None) is has_structured
