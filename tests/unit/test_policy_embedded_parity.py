"""The wheel-fallback policy embedded in rules.py must equal config/policy.default.toml."""

from __future__ import annotations

import tomllib
from pathlib import Path

from astra_linux_agent.policy import rules as rules_mod


def test_embedded_default_policy_matches_file() -> None:
    file_path = Path(__file__).resolve().parents[2] / "config" / "policy.default.toml"
    assert tomllib.loads(file_path.read_text()) == tomllib.loads(rules_mod._DEFAULT_POLICY_TOML)


def test_browser_launch_is_low_and_allowed() -> None:
    from astra_linux_agent.policy import Intent, Lane, RuleSet

    rs = RuleSet.default()
    rule = rs.find(Intent("browser.launch", Lane.PROCESS, "/usr/bin/chromium", {"headless": True}))
    assert rule.id == "browser.launch"
    assert rule.decision.value == "allow"
