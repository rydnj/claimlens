"""Audit records, control 7 (POLICY.md section 9).

One `AuditEvent` per request that reaches the MCP endpoint, written to audit.events by
`mcp_server.db.AuditStore`, and one `QuestionRecord` per question the agent API
receives, written to audit.questions by `mcp_server.db.QuestionLog`. The database stamps
the time; no writer sets it.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from mcp_server.policy.roles import Role

OUTCOMES = frozenset({"ok", "rejected", "blocked", "unauthenticated", "error"})
IDENTIFIER_MATCH = "identifier_match"  # the reason a hit is recorded with; counts to lockout


@dataclass
class AuditEvent:
    """What one request did. Fields match audit.events, except the time."""

    method: str
    outcome: str = "error"
    event_id: uuid.UUID = field(default_factory=uuid.uuid4)
    request_id: str | None = None
    correlation_id: str | None = None
    client_address: str | None = None
    subject: str | None = None
    role: Role | None = None
    tool: str | None = None
    arguments: Mapping[str, Any] | None = None
    claimed_question: str | None = None
    submitted_sql: str | None = None
    executed_sql: str | None = None
    row_count: int | None = None
    patient_keys: list[int] | None = None
    reason: str | None = None
    hits: list[str] | None = None
    duration_ms: int | None = None

    def __post_init__(self) -> None:
        if self.outcome not in OUTCOMES:
            raise ValueError(f"unknown audit outcome {self.outcome}")


@dataclass(frozen=True)
class QuestionRecord:
    """A question as the agent API received it, before anything ran. Fields match
    audit.questions, except the time. The request id is the correlation id that the
    question's MCP events carry."""

    request_id: str
    subject: str
    role: Role
    question: str
    clarification_asked: str | None = None
    clarification_reply: str | None = None
    client_address: str | None = None
