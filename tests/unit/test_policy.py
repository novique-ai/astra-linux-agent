from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from astra_linux_agent.audit import AuditLog
from astra_linux_agent.policy import (
    ConsequenceLevel,
    Decision,
    HumanTakeover,
    Intent,
    KillSwitch,
    Lane,
    PolicyEngine,
    Rule,
    RuleSet,
    infer_from_keypress,
    infer_from_typed_text,
)


@dataclass
class MutableClock:
    value: float = 100.0

    def __call__(self) -> float:
        return self.value


class CountingConfirmation:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.calls = 0

    async def confirm(self, verdict: object) -> bool:
        self.calls += 1
        return self.answer


def make_engine(
    tmp_path: Path,
    *,
    roots: list[Path] | None = None,
    clock: MutableClock | None = None,
    confirmation: CountingConfirmation | None = None,
    rules: RuleSet | None = None,
) -> PolicyEngine:
    selected_clock = clock or MutableClock()
    return PolicyEngine(
        rules or RuleSet.default(workspace_roots=roots or []),
        AuditLog(tmp_path / "audit.jsonl"),
        KillSwitch(tmp_path / "STOP"),
        confirmation,
        selected_clock,
        human_takeover=HumanTakeover(tmp_path / "HUMAN", clock=selected_clock),
    )


def test_cross_lane_destructive_command_has_identical_policy(tmp_path: Path) -> None:
    target = tmp_path / "important"
    engine = make_engine(tmp_path)
    intents = [
        Intent("shell.run", Lane.SHELL, details={"argv": ["rm", "-rf", str(target)]}),
        infer_from_typed_text(f"rm -rf {target}\n", "kitty", "~"),
        infer_from_keypress(
            ["Return"], "kitty", "~", pending_text=f"rm -rf {target}"
        ),
    ]

    verdicts = [engine.evaluate(intent) for intent in intents]
    assert {(verdict.decision, verdict.level) for verdict in verdicts} == {
        (Decision.DENY, ConsequenceLevel.PRIVILEGED)
    }


def test_second_chained_command_is_screened(tmp_path: Path) -> None:
    intent = infer_from_typed_text("printf safe && dd if=/dev/zero of=/dev/sda", "kitty", "bash")
    verdict = make_engine(tmp_path).evaluate(intent)
    assert verdict.decision is Decision.DENY
    assert verdict.rule_id == "shell.disk-utility"


def test_sudo_after_environment_assignment_is_privileged(tmp_path: Path) -> None:
    intent = infer_from_typed_text("LANG=C sudo -u root id", "Alacritty", "project — zsh")
    assert intent.details["privileged"] is True
    verdict = make_engine(tmp_path).evaluate(intent)
    assert verdict.level is ConsequenceLevel.PRIVILEGED
    assert verdict.decision is Decision.DENY


def test_non_terminal_text_and_control_keys_stay_input_lane() -> None:
    typed = infer_from_typed_text("rm -rf /", "firefox", "Documentation")
    interrupted = infer_from_keypress(["CTRL+C"], "kitty", "~")
    assert (typed.lane, typed.action) == (Lane.INPUT, "input.type")
    assert (interrupted.lane, interrupted.action) == (Lane.INPUT, "input.keypress")


def test_printable_key_stream_submitted_to_terminal_is_shell(tmp_path: Path) -> None:
    keys = ["r", "m", "Space", "-", "r", "f", "Space", "/", "Return"]
    intent = infer_from_keypress(keys, "kitty", "~")
    assert intent.lane is Lane.SHELL
    assert make_engine(tmp_path).evaluate(intent).decision is Decision.DENY


@pytest.mark.asyncio
async def test_grant_expires_using_injected_clock(tmp_path: Path) -> None:
    clock = MutableClock()
    engine = make_engine(tmp_path, clock=clock)
    intent = Intent("shell.run", Lane.SHELL, details={"argv": ["echo", "hello"]})
    engine.grant(Lane.SHELL, "shell.run", ttl_seconds=5)
    assert (await engine.authorize(intent, dry_run=True)).decision is Decision.ALLOW
    clock.value += 5
    assert (await engine.authorize(intent, dry_run=True)).decision is Decision.CONFIRM
    assert engine.list_grants() == ()


@pytest.mark.asyncio
async def test_never_grantable_rule_ignores_grant(tmp_path: Path) -> None:
    rules = RuleSet(
        [
            Rule(
                id="never",
                lane=Lane.SHELL,
                action="shell.run",
                level=ConsequenceLevel.PRIVILEGED,
                decision=Decision.CONFIRM,
                reason="cannot be pre-granted",
                never_grantable=True,
            )
        ]
    )
    engine = make_engine(tmp_path, rules=rules)
    engine.grant(Lane.SHELL, "shell.run")
    verdict = await engine.authorize(
        Intent("shell.run", Lane.SHELL, details={"argv": ["example"]}), dry_run=True
    )
    assert verdict.decision is Decision.CONFIRM


@pytest.mark.asyncio
async def test_killswitch_flag_and_file_deny_above_observe(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    local = Intent("shell.run", Lane.SHELL, details={"argv": ["echo", "hello"]})
    observe = Intent("fs.read", Lane.FILESYSTEM, resource=str(tmp_path / "file"))

    engine.killswitch.engage("operator stop")
    assert (await engine.authorize(local)).decision is Decision.DENY
    assert (await engine.authorize(observe)).decision is Decision.ALLOW
    engine.killswitch.release()

    engine.killswitch.path.parent.mkdir(parents=True, exist_ok=True)
    engine.killswitch.path.touch()
    assert engine.killswitch.is_engaged
    assert (await engine.authorize(local)).decision is Decision.DENY


@pytest.mark.asyncio
async def test_human_takeover_wins_and_lazily_releases(tmp_path: Path) -> None:
    clock = MutableClock()
    human = HumanTakeover(tmp_path / "HUMAN", auto_release_after=2, clock=clock)
    engine = PolicyEngine(
        RuleSet.default(),
        AuditLog(tmp_path / "audit.jsonl"),
        KillSwitch(tmp_path / "STOP"),
        clock=clock,
        human_takeover=human,
    )
    intent = Intent("shell.run", Lane.SHELL, details={"argv": ["echo", "hello"]})
    human.note_human_input("keyboard")
    assert (await engine.authorize(intent)).decision is Decision.DENY
    clock.value += 2
    assert not human.is_engaged


def test_workspace_write_and_dotdot_escape(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    engine = make_engine(tmp_path, roots=[workspace])
    inside = Intent("fs.write", Lane.FILESYSTEM, resource=str(workspace / "file.txt"))
    escaped = Intent(
        "fs.write", Lane.FILESYSTEM, resource=str(workspace / "nested" / ".." / ".." / "escape")
    )
    assert engine.evaluate(inside).decision is Decision.CONFIRM
    assert engine.evaluate(inside).level is ConsequenceLevel.LOCAL
    assert engine.evaluate(escaped).decision is Decision.DENY


def test_symlink_escape_is_outside_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "link").symlink_to(outside, target_is_directory=True)
    engine = make_engine(tmp_path, roots=[workspace])
    intent = Intent("fs.write", Lane.FILESYSTEM, resource=str(workspace / "link" / "file"))
    assert engine.evaluate(intent).decision is Decision.DENY


@pytest.mark.asyncio
async def test_default_confirmation_provider_fails_closed(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    intent = Intent("shell.run", Lane.SHELL, details={"argv": ["echo", "hello"]})
    verdict = await engine.authorize(intent)
    assert verdict.decision is Decision.DENY
    assert "confirmation" in verdict.reason


@pytest.mark.asyncio
async def test_dry_run_audits_without_confirmation(tmp_path: Path) -> None:
    confirmation = CountingConfirmation(True)
    engine = make_engine(tmp_path, confirmation=confirmation)
    intent = Intent("shell.run", Lane.SHELL, details={"argv": ["echo", "hello"]})
    verdict = await engine.authorize(intent, dry_run=True)
    assert verdict.decision is Decision.CONFIRM
    assert confirmation.calls == 0
    event = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[-1])
    assert event["event"] == "dry_run"
    assert event["outcome"] == "dry_run"
