from __future__ import annotations

from pathlib import Path

import pytest

from astra_linux_agent.config import (
    AgentConfig,
    ConfigError,
    example_config,
    load_config,
    to_dict,
)


def test_defaults_are_conservative(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "missing.toml", env={})

    assert cfg.stage == "observe"
    assert cfg.workspace is None
    assert not cfg.display.headless.enabled
    assert cfg.input.backend == "wayland"
    assert cfg.codex.auto_screenshot
    assert cfg.tools.disabled == ["git.push", "shell.run"]
    assert cfg.validate() == []


def test_example_config_round_trips_through_loader(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(example_config(), encoding="utf-8")
    expected = AgentConfig()
    expected.tools.disabled = ["shell.run", "git.push"]

    assert to_dict(load_config(path, env={})) == to_dict(expected)


@pytest.mark.parametrize(
    "contents",
    [
        "surprise = true\n",
        "[display]\nsurprise = true\n",
        "[display.headless]\nsurprise = true\n",
    ],
)
def test_unknown_keys_raise_config_error(tmp_path: Path, contents: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(contents, encoding="utf-8")

    with pytest.raises(ConfigError, match="unknown key"):
        load_config(path, env={})


def test_environment_stage_override(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('stage = "observe"\n', encoding="utf-8")

    cfg = load_config(path, env={"ASTRA_STAGE": "desktop"})

    assert cfg.stage == "desktop"


def test_workspace_stage_requires_workspace(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('stage = "workspace"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="requires `workspace"):
        load_config(path, env={})


def test_audit_and_stop_paths_follow_xdg_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    cfg = AgentConfig()

    assert cfg.audit_path() == state / "astra-linux-agent" / "audit.jsonl"
    assert cfg.stop_file() == runtime / "astra-linux-agent" / "STOP"
