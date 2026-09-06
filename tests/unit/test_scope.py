from __future__ import annotations

import pytest

from astra_linux_agent.policy import ConsequenceLevel
from astra_linux_agent.router import ScopeGuard

from .fakes import make_monitor, make_window, make_workspace


@pytest.mark.parametrize(
    ("stage", "level", "allowed"),
    [
        ("observe", ConsequenceLevel.OBSERVE, True),
        ("observe", ConsequenceLevel.LOW, False),
        ("headless", ConsequenceLevel.PRIVILEGED, True),
        ("workspace", ConsequenceLevel.PRIVILEGED, True),
        ("desktop", ConsequenceLevel.PRIVILEGED, True),
    ],
)
def test_check_level_for_every_stage(
    stage: str, level: ConsequenceLevel, allowed: bool
) -> None:
    assert (ScopeGuard(stage).check_level(level) is None) is allowed


def test_check_pointer_for_every_stage_and_location() -> None:
    headless = make_monitor("ASTRA", workspace_id=9)
    physical = make_monitor("DP-1", workspace_id=2, virtual=False)
    workspaces = [make_workspace(9), make_workspace(2, monitor_name="DP-1")]

    assert ScopeGuard("observe").check_pointer(headless, workspaces) is not None
    headless_scope = ScopeGuard("headless", headless_name="ASTRA")
    assert headless_scope.check_pointer(headless, workspaces) is None
    assert headless_scope.check_pointer(physical, workspaces) is not None
    assert headless_scope.check_pointer(None, workspaces) is not None
    workspace_scope = ScopeGuard("workspace", workspace=9)
    assert workspace_scope.check_pointer(headless, workspaces) is None
    assert workspace_scope.check_pointer(physical, workspaces) is not None
    assert ScopeGuard("desktop").check_pointer(None, workspaces) is None


def test_check_keyboard_for_every_stage_and_focus_location() -> None:
    headless_window = make_window()
    physical_window = make_window(
        "win-2", monitor_name="DP-1", workspace_id=2, workspace_name="dev"
    )

    assert ScopeGuard("observe").check_keyboard(headless_window) is not None
    headless_scope = ScopeGuard("headless", headless_name="ASTRA")
    assert headless_scope.check_keyboard(headless_window) is None
    assert headless_scope.check_keyboard(physical_window) is not None
    assert headless_scope.check_keyboard(None) is not None
    assert ScopeGuard("workspace", workspace=9).check_keyboard(headless_window) is None
    assert ScopeGuard("workspace", workspace="dev").check_keyboard(physical_window) is None
    assert ScopeGuard("workspace", workspace=9).check_keyboard(physical_window) is not None
    assert ScopeGuard("desktop").check_keyboard(None) is None


def test_check_window_for_every_stage_and_window_location() -> None:
    headless_window = make_window()
    physical_window = make_window(
        "win-2", monitor_name="DP-1", workspace_id=2, workspace_name="dev"
    )

    assert ScopeGuard("observe").check_window(headless_window) is not None
    headless_scope = ScopeGuard("headless", headless_name="ASTRA")
    assert headless_scope.check_window(headless_window) is None
    assert headless_scope.check_window(physical_window) is not None
    assert headless_scope.check_window(None) is not None
    assert ScopeGuard("workspace", workspace=9).check_window(headless_window) is None
    assert ScopeGuard("workspace", workspace="dev").check_window(physical_window) is None
    assert ScopeGuard("workspace", workspace=9).check_window(physical_window) is not None
    assert ScopeGuard("desktop").check_window(None) is None


def test_workspace_switch_rules_for_every_stage() -> None:
    monitors = [make_monitor("ASTRA", workspace_id=9)]

    assert ScopeGuard("observe").check_workspace_switch(9, monitors) is not None
    headless_scope = ScopeGuard("headless", headless_name="ASTRA")
    assert headless_scope.check_workspace_switch(9, monitors) is None
    assert headless_scope.check_workspace_switch(2, monitors) is not None
    assert headless_scope.check_workspace_switch("dev", monitors) is not None
    assert ScopeGuard("workspace", workspace=9).check_workspace_switch("9", monitors) is None
    assert ScopeGuard("workspace", workspace="dev").check_workspace_switch("dev", monitors) is None
    assert ScopeGuard("workspace", workspace=9).check_workspace_switch(2, monitors) is not None
    assert ScopeGuard("desktop").check_workspace_switch("any", monitors) is None


def test_launch_workspace_for_every_stage() -> None:
    monitors = [make_monitor("ASTRA", workspace_id=9)]

    assert ScopeGuard("observe").launch_workspace(monitors) is None
    assert ScopeGuard("headless", headless_name="ASTRA").launch_workspace(monitors) == 9
    assert ScopeGuard("headless", headless_name="missing").launch_workspace(monitors) is None
    assert ScopeGuard("workspace", workspace="dev").launch_workspace(monitors) == "dev"
    assert ScopeGuard("desktop").launch_workspace(monitors) is None
