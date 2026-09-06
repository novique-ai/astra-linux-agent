"""Policy decisions and consequence levels."""

from __future__ import annotations

import enum
from dataclasses import dataclass

from .intent import Intent


class ConsequenceLevel(enum.IntEnum):
    """The highest consequence associated with an intent."""

    OBSERVE = 0
    LOW = 1
    LOCAL = 2
    CONSEQUENTIAL = 3
    PRIVILEGED = 4


class Decision(enum.StrEnum):
    """A policy classification."""

    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class PolicyVerdict:
    """The complete, explainable result of policy evaluation."""

    decision: Decision
    level: ConsequenceLevel
    rule_id: str
    reason: str
    intent: Intent
    explanation: str
