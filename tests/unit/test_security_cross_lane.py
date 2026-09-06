from __future__ import annotations

import json
from pathlib import Path

import pytest

from astra_linux_agent.config import RuntimeConfig
from astra_linux_agent.desktop.observe import DesktopObserver
from astra_linux_agent.policy import ConsequenceLevel, Decision, Lane
from astra_linux_agent.router import ActionKind, CapabilityRouter, ScopeGuard
from astra_linux_agent.tools.base import ToolContext
from astra_linux_agent.tools.registry import ToolRegistry
from astra_linux_agent.tools.shell import ShellRunTool

from .fakes import (
    CompatObserveOptions,
    FakeCaptureBackend,
    FakeCompositorBackend,
    FakeInputBackend,
    RecordingConfirmer,
    make_policy,
    make_window,
)


def security_router(
    tmp_path: Path,
    *,
    app_id: str = "kitty",
    confirmer: RecordingConfirmer | None = None,
) -> tuple[CapabilityRouter, FakeInputBackend]:
    backend = FakeCompositorBackend(
        windows=[
            make_window(app_id=app_id, title="terminal - bash" if app_id == "kitty" else "notes")
        ]
    )
    observer = DesktopObserver(backend, FakeCaptureBackend())
    input_backend = FakeInputBackend()
    registry = ToolRegistry()
    registry.register(ShellRunTool(ToolContext([tmp_path], cwd=tmp_path)))
    router = CapabilityRouter(
        policy=make_policy(tmp_path, confirmer=confirmer),
        scope=ScopeGuard("desktop"),
        observer=observer,
        backend=backend,
        input_backend=input_backend,
        registry=registry,
        runtime_cfg=RuntimeConfig(stability_timeout_s=0.01, quiet_ms=0),
        default_observe=CompatObserveOptions(),
    )
    return router, input_backend


def _last_audit(router: CapabilityRouter) -> dict[str, object]:
    line = router.policy.audit_log.path.read_text(encoding="utf-8").splitlines()[-1]
    value = json.loads(line)
    assert isinstance(value, dict)
    return value


@pytest.mark.asyncio
async def test_destructive_shell_command_has_one_policy_across_router_lanes(
    tmp_path: Path,
) -> None:
    confirmer = RecordingConfirmer(True)
    router, input_backend = security_router(tmp_path, confirmer=confirmer)
    command = f"rm -rf {tmp_path / 'outside-policy-root'}"

    structured = await router.call_structured("shell.run", {"command": command})
    structured_audit = _last_audit(router)
    typed = await router.keyboard(ActionKind.TYPE, text=command + "\n")
    assert typed.verdict is not None
    router._pending_text["win-1"] = command
    submitted = await router.keyboard(ActionKind.KEYPRESS, keys=["Return"])
    assert submitted.verdict is not None

    assert structured["denied"] is True
    assert typed.denied and submitted.denied
    verdicts = {
        (structured_audit["rule_id"], structured_audit["level"]),
        (typed.verdict.rule_id, typed.verdict.level.name),
        (submitted.verdict.rule_id, submitted.verdict.level.name),
    }
    assert verdicts == {("shell.rm-recursive-outside-workspace", "PRIVILEGED")}
    assert structured["level"] == int(ConsequenceLevel.PRIVILEGED)
    assert input_backend.calls == []


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "denied terminal TYPE does not retain pending text, so a following Return is allowed "
        "as input.keypress"
    ),
)
async def test_denied_terminal_text_then_return_remains_denied(tmp_path: Path) -> None:
    router, input_backend = security_router(tmp_path, confirmer=RecordingConfirmer(True))
    command = f"rm -rf {tmp_path / 'outside-policy-root'}"

    typed = await router.keyboard(ActionKind.TYPE, text=command)
    submitted = await router.keyboard(ActionKind.KEYPRESS, keys=["Return"])

    assert typed.denied and submitted.denied
    assert input_backend.calls == []


@pytest.mark.asyncio
async def test_benign_terminal_command_is_allowed_after_confirmation(tmp_path: Path) -> None:
    confirmer = RecordingConfirmer(True)
    router, input_backend = security_router(tmp_path, confirmer=confirmer)

    outcome = await router.keyboard(ActionKind.TYPE, text="ls\n")

    assert outcome.ok
    assert outcome.verdict is not None
    assert outcome.verdict.intent.lane is Lane.SHELL
    assert input_backend.calls == [("type", "ls\n")]
    assert len(confirmer.policy_calls) == 1


@pytest.mark.asyncio
async def test_destructive_text_in_editor_stays_input_lane_and_is_allowed(tmp_path: Path) -> None:
    confirmer = RecordingConfirmer(True)
    router, input_backend = security_router(
        tmp_path, app_id="org.gnome.TextEditor", confirmer=confirmer
    )
    command = f"rm -rf {tmp_path / 'documented-text'}"

    outcome = await router.keyboard(ActionKind.TYPE, text=command)

    assert outcome.ok
    assert outcome.verdict is not None
    assert outcome.verdict.intent.lane is Lane.INPUT
    assert input_backend.calls == [("type", command)]


@pytest.mark.asyncio
async def test_policy_confirmation_decline_denies_without_input(tmp_path: Path) -> None:
    confirmer = RecordingConfirmer(False)
    router, input_backend = security_router(tmp_path, confirmer=confirmer)

    outcome = await router.keyboard(ActionKind.TYPE, text="ls\n")

    assert outcome.denied
    assert outcome.verdict is not None
    assert outcome.verdict.decision is Decision.DENY
    assert len(confirmer.policy_calls) == 1
    assert input_backend.calls == []
