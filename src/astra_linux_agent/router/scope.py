"""Capability scope: the staged access model (Stage A-D).

The policy engine answers "is this *kind* of action acceptable?".  The scope
guard answers the orthogonal question "is this *place* one the agent may act
on at all?" — only its own headless output (Stage B), only one workspace
(Stage C), or anywhere (Stage D).  Stage A allows observation only.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..desktop.model import Monitor, Window, Workspace
from ..policy import ConsequenceLevel


@dataclass(frozen=True, slots=True)
class ScopeGuard:
    stage: str = "observe"
    headless_name: str | None = None
    workspace: int | str | None = None

    def _ws_matches(self, ws_id: int | None, ws_name: str | None) -> bool:
        if self.workspace is None:
            return False
        if isinstance(self.workspace, int) or str(self.workspace).isdigit():
            return ws_id == int(self.workspace)
        return ws_name == str(self.workspace)

    def check_level(self, level: ConsequenceLevel) -> str | None:
        """Stage A: nothing above OBSERVE may run, whatever the lane."""
        if self.stage == "observe" and level > ConsequenceLevel.OBSERVE:
            return "stage 'observe' permits observation only"
        return None

    def check_pointer(self, monitor: Monitor | None, workspaces: list[Workspace]) -> str | None:
        if self.stage == "desktop":
            return None
        if self.stage == "observe":
            return "stage 'observe' permits observation only"
        if monitor is None:
            return "point does not lie on any output"
        if self.stage == "headless":
            if self.headless_name and monitor.name == self.headless_name:
                return None
            return f"stage 'headless' only permits acting on output {self.headless_name!r}, not {monitor.name!r}"
        ws = next((w for w in workspaces if w.workspace_id == monitor.active_workspace_id), None)
        if ws is not None and self._ws_matches(ws.workspace_id, ws.name):
            return None
        return f"stage 'workspace' only permits acting on workspace {self.workspace!r}"

    def check_keyboard(self, active: Window | None) -> str | None:
        if self.stage == "desktop":
            return None
        if self.stage == "observe":
            return "stage 'observe' permits observation only"
        if active is None:
            return "no focused window to receive keyboard input"
        if self.stage == "headless":
            if self.headless_name and active.monitor_name == self.headless_name:
                return None
            return f"stage 'headless': focused window {active.handle} is not on output {self.headless_name!r}"
        if self._ws_matches(active.workspace_id, active.workspace_name):
            return None
        return f"stage 'workspace': focused window {active.handle} is not on workspace {self.workspace!r}"

    def check_window(self, window: Window | None) -> str | None:
        if self.stage == "desktop":
            return None
        if self.stage == "observe":
            return "stage 'observe' permits observation only"
        if window is None:
            return "unknown window"
        if self.stage == "headless":
            if self.headless_name and window.monitor_name == self.headless_name:
                return None
            return (
                f"stage 'headless': window {window.handle} is not on output {self.headless_name!r}"
            )
        if self._ws_matches(window.workspace_id, window.workspace_name):
            return None
        return f"stage 'workspace': window {window.handle} is not on workspace {self.workspace!r}"

    def check_workspace_switch(self, target: int | str, monitors: list[Monitor]) -> str | None:
        if self.stage == "desktop":
            return None
        if self.stage == "observe":
            return "stage 'observe' permits observation only"
        if self.stage == "workspace":
            tid = int(target) if str(target).isdigit() else None
            return (
                None
                if self._ws_matches(tid, str(target))
                else f"stage 'workspace' only permits workspace {self.workspace!r}"
            )
        head = next((m for m in monitors if m.name == self.headless_name), None)
        if head is not None and str(target).isdigit() and head.active_workspace_id == int(target):
            return None
        return "stage 'headless' does not permit switching physical workspaces"

    def launch_workspace(self, monitors: list[Monitor]) -> int | str | None:
        """Where launched apps must land, or None for 'anywhere'."""
        if self.stage == "headless":
            head = next((m for m in monitors if m.name == self.headless_name), None)
            return head.active_workspace_id if head else None
        if self.stage == "workspace":
            return self.workspace
        return None
