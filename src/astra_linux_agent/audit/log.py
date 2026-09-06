"""Append-only, rotating JSONL audit log."""

from __future__ import annotations

import asyncio
import enum
import json
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .redact import redact

_IMAGE_KEYS = frozenset({"image", "image_bytes", "png", "jpeg", "screenshot"})


def _clean(value: Any, *, key: str | None = None) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, bytes):
        return "[redacted:binary]"
    if isinstance(value, enum.Enum):
        enum_value = value.value
        return redact(enum_value) if isinstance(enum_value, str) else enum_value
    if isinstance(value, Mapping):
        return {
            redact(str(item_key)): (
                "[redacted:image]"
                if str(item_key).casefold() in _IMAGE_KEYS
                else _clean(item_value, key=str(item_key))
            )
            for item_key, item_value in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_clean(item, key=key) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(str(value))


class AuditLog:
    """A JSONL audit sink safe for synchronous and concurrent async callers."""

    def __init__(self, path: str | Path, max_bytes: int = 10_000_000, keep: int = 5) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if keep < 0:
            raise ValueError("keep must be non-negative")
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.keep = keep
        self.session_id = f"session-{uuid.uuid4().hex[:16]}"
        self._async_lock = asyncio.Lock()
        self._write_lock = threading.RLock()

    async def record(
        self,
        event: str,
        *,
        action: str | None = None,
        lane: str | None = None,
        resource: str | None = None,
        level: str | int | None = None,
        decision: str | None = None,
        rule_id: str | None = None,
        reason: str | None = None,
        outcome: str | None = None,
        duration_ms: float | None = None,
        error: str | None = None,
        session_id: str | None = None,
        details: Any = None,
        sensitive: bool = False,
    ) -> None:
        async with self._async_lock:
            self.record_sync(
                event,
                action=action,
                lane=lane,
                resource=resource,
                level=level,
                decision=decision,
                rule_id=rule_id,
                reason=reason,
                outcome=outcome,
                duration_ms=duration_ms,
                error=error,
                session_id=session_id,
                details=details,
                sensitive=sensitive,
            )

    def record_sync(
        self,
        event: str,
        *,
        action: str | None = None,
        lane: str | None = None,
        resource: str | None = None,
        level: str | int | None = None,
        decision: str | None = None,
        rule_id: str | None = None,
        reason: str | None = None,
        outcome: str | None = None,
        duration_ms: float | None = None,
        error: str | None = None,
        session_id: str | None = None,
        details: Any = None,
        sensitive: bool = False,
    ) -> None:
        if lane == "clipboard" or (action and action.startswith("clipboard.")):
            sensitive = True
            resource = "[redacted:sensitive]" if resource is not None else None
        event_data = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "event": event,
            "action": action,
            "lane": lane,
            "resource": resource,
            "level": level,
            "decision": decision,
            "rule_id": rule_id,
            "reason": reason,
            "outcome": outcome,
            "duration_ms": duration_ms,
            "error": error,
            "session_id": session_id or self.session_id,
            "details": "[redacted:sensitive]" if sensitive else _clean(details),
        }
        encoded = (
            json.dumps(_clean(event_data), sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        with self._write_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed(len(encoded))
            with self.path.open("ab") as stream:
                stream.write(encoded)

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        current_size = self.path.stat().st_size if self.path.exists() else 0
        if current_size == 0 or current_size + incoming_bytes <= self.max_bytes:
            return
        if self.keep == 0:
            self.path.unlink(missing_ok=True)
            return
        oldest = self.path.with_name(f"{self.path.name}.{self.keep}")
        oldest.unlink(missing_ok=True)
        for index in range(self.keep - 1, 0, -1):
            source = self.path.with_name(f"{self.path.name}.{index}")
            if source.exists():
                source.replace(self.path.with_name(f"{self.path.name}.{index + 1}"))
        if self.path.exists():
            self.path.replace(self.path.with_name(f"{self.path.name}.1"))
