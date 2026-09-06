"""Cross-tool policy evaluation, authorization, and temporary grants."""

from __future__ import annotations

import fnmatch
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

from astra_linux_agent.audit import AuditLog

from .intent import Intent, Lane
from .killswitch import HumanTakeover, KillSwitch
from .model import ConsequenceLevel, Decision, PolicyVerdict
from .rules import RuleSet


class ConfirmationProvider(Protocol):
    """Human confirmation boundary for consequential intents."""

    async def confirm(self, verdict: PolicyVerdict) -> bool: ...


class DefaultConfirmationProvider:
    """Fail-closed confirmation provider used when no UI is configured."""

    async def confirm(self, verdict: PolicyVerdict) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class Grant:
    """A temporary permission that can lift a matching CONFIRM verdict."""

    grant_id: str
    lane: Lane | str
    action_glob: str
    resource_glob: str
    expires_at: float | None
    scope: str


class PolicyEngine:
    """Classify and authorize normalized intents regardless of execution lane."""

    def __init__(
        self,
        rules: RuleSet,
        audit_log: AuditLog,
        killswitch: KillSwitch,
        confirmation: ConfirmationProvider | None = None,
        clock: Callable[[], float] = time.monotonic,
        *,
        human_takeover: HumanTakeover | None = None,
    ) -> None:
        self.rules = rules
        self.audit_log = audit_log
        self.killswitch = killswitch
        self.confirmation = confirmation or DefaultConfirmationProvider()
        self.clock = clock
        self.human_takeover = human_takeover or HumanTakeover(clock=clock)
        self._grants: dict[str, Grant] = {}

    def evaluate(self, intent: Intent) -> PolicyVerdict:
        """Purely classify an intent; do not prompt, audit, or inspect stop state."""

        rule = self.rules.find(intent)
        explanation = (
            f"{rule.decision.value.upper()} at {rule.level.name}: {rule.reason} (rule {rule.id})"
        )
        return PolicyVerdict(
            decision=rule.decision,
            level=rule.level,
            rule_id=rule.id,
            reason=rule.reason,
            intent=intent,
            explanation=explanation,
        )

    async def authorize(self, intent: Intent, *, dry_run: bool = False) -> PolicyVerdict:
        """Apply stop state, grants, and confirmation, then audit the outcome."""

        started = self.clock()
        verdict = self.evaluate(intent)
        stop_reason: str | None = None
        if verdict.level > ConsequenceLevel.OBSERVE:
            if self.killswitch.is_engaged:
                stop_reason = self.killswitch.reason or "emergency stop is engaged"
            elif self.human_takeover.is_engaged:
                stop_reason = self.human_takeover.reason or "human takeover is engaged"
        if stop_reason is not None:
            verdict = replace(
                verdict,
                decision=Decision.DENY,
                rule_id="killswitch" if self.killswitch.is_engaged else "human-takeover",
                reason=stop_reason,
                explanation=f"DENY: {stop_reason}; human control takes precedence",
            )
            await self._audit(
                verdict, "dry_run" if dry_run else "stopped", started, event="killswitch"
            )
            return verdict

        rule = self.rules.by_id(verdict.rule_id)
        if (
            verdict.decision is Decision.CONFIRM
            and rule is not None
            and not rule.never_grantable
            and self._matching_grant(intent) is not None
        ):
            verdict = replace(
                verdict,
                decision=Decision.ALLOW,
                explanation=f"ALLOW by an active grant; base rule {verdict.rule_id} required confirmation",
            )

        if dry_run:
            verdict = replace(
                verdict,
                explanation=f"Dry run only; no confirmation requested. {verdict.explanation}",
            )
            await self._audit(verdict, "dry_run", started, event="dry_run")
            return verdict

        outcome = "allowed"
        if verdict.decision is Decision.CONFIRM:
            confirmation_error: str | None = None
            try:
                confirmed = await self.confirmation.confirm(verdict)
            except Exception as error:  # Confirmation infrastructure must fail closed.
                confirmed = False
                confirmation_error = f"{type(error).__name__}: {error}"
            if confirmed:
                verdict = replace(
                    verdict,
                    decision=Decision.ALLOW,
                    explanation=f"ALLOW after human confirmation. {verdict.explanation}",
                )
                outcome = "confirmed"
            else:
                verdict = replace(
                    verdict,
                    decision=Decision.DENY,
                    reason="confirmation was not granted",
                    explanation=f"DENY because confirmation was not granted. {verdict.explanation}",
                )
                outcome = "confirmation_error" if confirmation_error else "confirmation_denied"
            if confirmation_error:
                await self._audit(verdict, outcome, started, error=confirmation_error)
                return verdict
        elif verdict.decision is Decision.DENY:
            outcome = "denied"
        await self._audit(verdict, outcome, started)
        return verdict

    def grant(
        self,
        lane: Lane | str,
        action_glob: str,
        *,
        resource_glob: str = "*",
        ttl_seconds: float | None = None,
        scope: str = "session",
    ) -> Grant:
        if ttl_seconds is not None and ttl_seconds < 0:
            raise ValueError("ttl_seconds must be non-negative")
        normalized_lane: Lane | str = lane
        if isinstance(lane, str) and lane != "*":
            normalized_lane = Lane(lane)
        grant = Grant(
            grant_id=uuid.uuid4().hex,
            lane=normalized_lane,
            action_glob=action_glob,
            resource_glob=resource_glob,
            expires_at=None if ttl_seconds is None else self.clock() + ttl_seconds,
            scope=scope,
        )
        self._grants[grant.grant_id] = grant
        self.audit_log.record_sync(
            "grant",
            action=action_glob,
            lane=normalized_lane.value if isinstance(normalized_lane, Lane) else normalized_lane,
            resource=resource_glob,
            outcome="created",
            details={"grant_id": grant.grant_id, "scope": scope, "expires_at": grant.expires_at},
        )
        return grant

    def revoke(self, grant_id: str | Grant) -> bool:
        if isinstance(grant_id, Grant):
            grant_id = grant_id.grant_id
        grant = self._grants.pop(grant_id, None)
        if grant is None:
            return False
        self.audit_log.record_sync(
            "grant",
            action=grant.action_glob,
            lane=grant.lane.value if isinstance(grant.lane, Lane) else grant.lane,
            resource=grant.resource_glob,
            outcome="revoked",
            details={"grant_id": grant.grant_id, "scope": grant.scope},
        )
        return True

    def list_grants(self) -> tuple[Grant, ...]:
        self._remove_expired_grants()
        return tuple(self._grants.values())

    def _remove_expired_grants(self) -> None:
        now = self.clock()
        expired = [
            grant_id
            for grant_id, grant in self._grants.items()
            if grant.expires_at is not None and now >= grant.expires_at
        ]
        for grant_id in expired:
            del self._grants[grant_id]

    def _matching_grant(self, intent: Intent) -> Grant | None:
        self._remove_expired_grants()
        resource = intent.resource or ""
        for grant in self._grants.values():
            if grant.lane != "*" and grant.lane != intent.lane:
                continue
            if not fnmatch.fnmatchcase(intent.action, grant.action_glob):
                continue
            if grant.resource_glob != "*" and not fnmatch.fnmatchcase(
                resource, grant.resource_glob
            ):
                continue
            return grant
        return None

    async def _audit(
        self,
        verdict: PolicyVerdict,
        outcome: str,
        started: float,
        *,
        event: str = "decision",
        error: str | None = None,
    ) -> None:
        intent = verdict.intent
        await self.audit_log.record(
            event,
            action=intent.action,
            lane=intent.lane.value,
            resource=intent.resource,
            level=verdict.level.name,
            decision=verdict.decision.value,
            rule_id=verdict.rule_id,
            reason=verdict.reason,
            outcome=outcome,
            duration_ms=max(0.0, (self.clock() - started) * 1000),
            error=error,
            details=intent.details,
            sensitive=bool(intent.details.get("sensitive", False)),
        )
