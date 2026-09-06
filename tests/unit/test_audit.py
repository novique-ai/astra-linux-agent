from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from astra_linux_agent.audit import AuditLog, redact


@pytest.mark.parametrize(
    ("secret", "label"),
    [
        ("Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature", "bearer"),
        ("sk-proj-abcdefghijklmnopqrstuvwxyz012345", "OpenAI key"),
        ("ghp_abcdefghijklmnopqrstuvwxyz0123456789", "GitHub token"),
        ("github_pat_abcdefghijklmnopqrstuvwxyz0123456789", "GitHub fine-grained token"),
        ("AKIAIOSFODNN7EXAMPLE", "AWS access key"),
        ("password=hunter2", "password assignment"),
        ("passwd: swordfish", "passwd assignment"),
        ("token=supersecret", "token assignment"),
        ("api_key: abcdefgh", "API key assignment"),
        ("secret=abcdefghijkl", "secret assignment"),
        ("Authorization: Basic dXNlcjpwYXNz", "authorization header"),
        (
            "-----BEGIN PRIVATE KEY-----\nprivate-material\n-----END PRIVATE KEY-----",
            "PEM block",
        ),
        ("0123456789abcdefABCDEF9876543210", "high-entropy hex"),
        ("mF9xQ2vL7nR4sT8wY1zA6bC3dE5gH0jK", "high-entropy base64-like value"),
        ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "AWS secret"),
    ],
)
def test_redaction_patterns(secret: str, label: str) -> None:
    result = redact(f"before {secret} after")
    assert secret not in result, label
    assert "[redacted" in result.casefold(), label


def test_rotation_keeps_jsonl_backups(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl", max_bytes=350, keep=2)
    for index in range(10):
        log.record_sync("execution", action="test.run", outcome="ok", details={"index": index})
    assert log.path.exists()
    assert (tmp_path / "audit.jsonl.1").exists()
    assert not (tmp_path / "audit.jsonl.3").exists()
    for path in tmp_path.glob("audit.jsonl*"):
        for line in path.read_text().splitlines():
            json.loads(line)


def test_sensitive_details_and_clipboard_are_never_logged(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record_sync("execution", action="input.type", details={"text": "private"}, sensitive=True)
    log.record_sync("execution", action="clipboard.read", lane="clipboard", details="clipboard")
    events = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert [event["details"] for event in events] == [
        "[redacted:sensitive]",
        "[redacted:sensitive]",
    ]
    assert "private" not in log.path.read_text()
    assert '"details":"clipboard"' not in log.path.read_text()


def test_image_bytes_are_not_logged(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record_sync("execution", details={"png": b"not-really-an-image", "other": b"bytes"})
    event = json.loads(log.path.read_text())
    assert event["details"] == {"other": "[redacted:binary]", "png": "[redacted:image]"}


@pytest.mark.asyncio
async def test_concurrent_async_writes_are_valid_jsonl(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    await asyncio.gather(
        *(
            log.record(
                "decision", action=f"action.{index}", outcome="allowed", details={"i": index}
            )
            for index in range(100)
        )
    )
    lines = log.path.read_text().splitlines()
    assert len(lines) == 100
    events = [json.loads(line) for line in lines]
    assert {event["details"]["i"] for event in events} == set(range(100))
