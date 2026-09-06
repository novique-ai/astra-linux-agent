from __future__ import annotations

from pathlib import Path

import pytest

from astra_linux_agent.config import RuntimeConfig
from astra_linux_agent.desktop.model import CursorState, SessionState
from astra_linux_agent.desktop.observe import DesktopObserver, ObserveOptions
from astra_linux_agent.geometry import Point, Rect
from astra_linux_agent.policy import Decision, Intent, Lane
from astra_linux_agent.router import ActionKind, ActionOutcome, CapabilityRouter, ScopeGuard

from .fakes import (
    CompatObserveOptions,
    FakeCaptureBackend,
    FakeCompositorBackend,
    FakeInputBackend,
    RecordingConfirmer,
    make_capture_frame,
    make_monitor,
    make_policy,
    make_window,
    make_workspace,
)


def make_router(
    tmp_path: Path,
    *,
    backend: FakeCompositorBackend | None = None,
    capture: FakeCaptureBackend | None = None,
    confirmer: RecordingConfirmer | None = None,
    stage: str = "desktop",
    headless_name: str | None = None,
    workspace: int | str | None = None,
    default_monitor: str | None = None,
) -> tuple[CapabilityRouter, FakeCompositorBackend, FakeCaptureBackend, FakeInputBackend]:
    compositor = backend or FakeCompositorBackend()
    capture_backend = capture or FakeCaptureBackend()
    observer = DesktopObserver(compositor, capture_backend, default_monitor=default_monitor)
    input_backend = FakeInputBackend()
    router = CapabilityRouter(
        policy=make_policy(tmp_path, confirmer=confirmer),
        scope=ScopeGuard(stage, headless_name=headless_name, workspace=workspace),
        observer=observer,
        backend=compositor,
        input_backend=input_backend,
        registry=None,
        runtime_cfg=RuntimeConfig(stability_timeout_s=0.01, quiet_ms=0),
        default_observe=CompatObserveOptions(),
    )
    return router, compositor, capture_backend, input_backend


@pytest.mark.asyncio
async def test_pointer_requires_a_prior_screenshot(tmp_path: Path) -> None:
    router, _, _, input_backend = make_router(tmp_path)

    outcome = await router.pointer(ActionKind.CLICK, 10, 10)

    assert outcome.denied
    assert "screenshot first" in outcome.message
    assert input_backend.calls == []


@pytest.mark.asyncio
async def test_router_observe_accepts_default_slotted_options(tmp_path: Path) -> None:
    backend = FakeCompositorBackend()
    observer = DesktopObserver(backend, FakeCaptureBackend())
    router = CapabilityRouter(
        policy=make_policy(tmp_path),
        scope=ScopeGuard("desktop"),
        observer=observer,
        backend=backend,
        input_backend=FakeInputBackend(),
        registry=None,
    )

    observation = await router.observe()

    assert observation.monitors


@pytest.mark.asyncio
async def test_pointer_maps_downscaled_image_to_global_logical_point(tmp_path: Path) -> None:
    monitor = make_monitor(rect=Rect(100, 50, 800, 600), scale=2.0)
    backend = FakeCompositorBackend(monitors=[monitor])
    router, _, _, input_backend = make_router(
        tmp_path, backend=backend, confirmer=RecordingConfirmer(True)
    )
    router.last_observation = await router.observe()
    router.last_frame = make_capture_frame(
        source_rect=monitor.logical, capture_scale=2.0, transmit_scale=0.5
    )

    outcome = await router.pointer(ActionKind.CLICK, 400, 300)

    assert outcome.ok
    assert outcome.target == Point(500, 350)
    assert input_backend.calls[0] == ("click", (Point(500, 350), "left", 1))


@pytest.mark.asyncio
async def test_click_is_denied_on_locked_screen(tmp_path: Path) -> None:
    backend = FakeCompositorBackend(session=SessionState(locked=True))
    router, _, _, input_backend = make_router(tmp_path, backend=backend)
    await router.screenshot()

    outcome = await router.pointer(ActionKind.CLICK, 10, 10)

    assert outcome.denied
    assert outcome.message == "screen is locked"
    assert input_backend.calls == []


@pytest.mark.asyncio
async def test_headless_stage_denies_click_on_physical_output(tmp_path: Path) -> None:
    headless = make_monitor("ASTRA", rect=Rect(0, 0, 800, 600), workspace_id=9)
    physical = make_monitor(
        "DP-1", rect=Rect(800, 0, 800, 600), workspace_id=2, virtual=False, focused=False
    )
    backend = FakeCompositorBackend(
        monitors=[headless, physical],
        windows=[],
        workspaces=[make_workspace(9), make_workspace(2, monitor_name="DP-1")],
    )
    router, _, _, input_backend = make_router(
        tmp_path,
        backend=backend,
        stage="headless",
        headless_name="ASTRA",
        default_monitor="DP-1",
    )
    await router.screenshot()

    outcome = await router.pointer(ActionKind.CLICK, 10, 10)

    assert outcome.denied
    assert "only permits acting on output" in outcome.message
    assert input_backend.calls == []


@pytest.mark.asyncio
async def test_type_into_non_terminal_is_input_lane_and_allowed_on_desktop(tmp_path: Path) -> None:
    confirmer = RecordingConfirmer(True)
    editor = make_window(app_id="org.gnome.TextEditor", title="notes")
    backend = FakeCompositorBackend(windows=[editor])
    router, _, _, input_backend = make_router(tmp_path, backend=backend, confirmer=confirmer)

    outcome = await router.keyboard(ActionKind.TYPE, text="rm -rf /tmp/example")

    assert outcome.ok
    assert outcome.verdict is not None
    assert outcome.verdict.intent.lane is Lane.INPUT
    assert input_backend.calls == [("type", "rm -rf /tmp/example")]


@pytest.mark.asyncio
async def test_desktop_launch_forces_headless_workspace(tmp_path: Path) -> None:
    backend = FakeCompositorBackend()
    router, _, _, _ = make_router(
        tmp_path, backend=backend, stage="headless", headless_name="ASTRA"
    )

    result = await router.desktop_launch("firefox")

    assert result["ok"] is True
    assert result["workspace"] == 9
    assert ("launch", ("firefox", 9, True)) in backend.calls


@pytest.mark.asyncio
async def test_desktop_focus_watches_before_acting_and_confirms_event(tmp_path: Path) -> None:
    window = make_window(focused=False)
    backend = FakeCompositorBackend(windows=[window])
    router, _, _, _ = make_router(tmp_path, backend=backend)

    result = await router.desktop_focus(window.handle)

    assert result["ok"] is True
    assert result["event_confirmed"] is True
    names = [name for name, _ in backend.calls]
    assert names.index("expect") < names.index("focus_window")


@pytest.mark.asyncio
async def test_unexpected_cursor_motion_triggers_human_takeover(tmp_path: Path) -> None:
    router, backend, _, _ = make_router(tmp_path, confirmer=RecordingConfirmer(True))
    await router.screenshot()
    moved = await router.pointer(ActionKind.MOVE, 120, 120)
    assert moved.ok

    backend.cursor_state = CursorState(Point(300, 300), "ASTRA")
    await router.observe(ObserveOptions(include_frame=False))

    assert router.policy.human_takeover.is_engaged
    assert router.policy.human_takeover.last_human_input_kind == "pointer"


@pytest.mark.asyncio
async def test_emergency_stop_file_denies_click_and_marks_stopped(tmp_path: Path) -> None:
    router, _, _, input_backend = make_router(tmp_path, confirmer=RecordingConfirmer(True))
    await router.screenshot()
    router.policy.killswitch.path.touch()

    outcome = await router.pointer(ActionKind.CLICK, 10, 10)

    assert outcome.denied
    assert outcome.stopped
    assert input_backend.calls == []


def test_action_outcome_to_dict_shape(tmp_path: Path) -> None:
    engine = make_policy(tmp_path)
    verdict = engine.evaluate(Intent("input.move", Lane.INPUT))
    assert verdict.decision is Decision.ALLOW
    outcome = ActionOutcome(
        "move",
        True,
        "done",
        verdict=verdict,
        target=Point(12.9, 34.1),
        duration_ms=1.26,
        details={"event_confirmed": True},
    )

    assert outcome.to_dict() == {
        "action": "move",
        "ok": True,
        "message": "done",
        "duration_ms": 1.3,
        "policy": {"decision": "allow", "level": 1, "rule": "input-low-risk"},
        "target": [12, 34],
        "event_confirmed": True,
    }
