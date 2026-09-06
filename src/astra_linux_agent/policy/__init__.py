"""Cross-tool consequence policy API."""

from .engine import ConfirmationProvider, DefaultConfirmationProvider, Grant, PolicyEngine
from .intent import Intent, Lane, infer_from_keypress, infer_from_typed_text
from .killswitch import EmergencyStopped, HumanTakeover, KillSwitch
from .model import ConsequenceLevel, Decision, PolicyVerdict
from .rules import Rule, RuleSet

__all__ = [
    "ConfirmationProvider",
    "ConsequenceLevel",
    "Decision",
    "DefaultConfirmationProvider",
    "EmergencyStopped",
    "Grant",
    "HumanTakeover",
    "Intent",
    "KillSwitch",
    "Lane",
    "PolicyEngine",
    "PolicyVerdict",
    "Rule",
    "RuleSet",
    "infer_from_keypress",
    "infer_from_typed_text",
]
