"""Core domain contracts and invariants for Agent Command Center (stdlib only).

Aligns with the core coordination loop (Issue #1) and failure-to-handoff
continuity acceptance criteria (Issue #2):
- Capabilities default to UNKNOWN and must be explicitly verified before use.
- Failures distinguish agent/session/quota/network faults from ACC faults.
- Completion requires INDEPENDENTLY_VERIFIED evidence, never agent self-claim.
- Optimistic fencing prevents stale/late attempts from overwriting newer state.
- Permission option selection fails closed when option prefixes are unmatched.

All contract exceptions subclass ValueError so they compose cleanly with the
kernel's library-vs-CLI error boundary (main() converts ValueError to exit codes).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


# ---------------------------------------------------------------------------
# Exceptions (ValueError hierarchy for clean CLI boundary handling)
# ---------------------------------------------------------------------------


class AccContractError(ValueError):
    """Base error for domain contract and state-invariant violations."""


class FenceConflictError(AccContractError):
    """Raised when an attempt presents a stale or mismatched fence token."""


class VerificationRequiredError(AccContractError):
    """Raised when marking work done without independently verified evidence."""


class CapabilityUnsupportedError(AccContractError):
    """Raised when invoking an adapter capability not verified as SUPPORTED."""


class TakeoverIneligibleError(AccContractError):
    """Raised when a takeover transition violates expiry or state invariants."""


class PermissionOptionUnmatchedError(AccContractError):
    """Raised when an ACP permission request has no matching option prefix."""


# ---------------------------------------------------------------------------
# Enums & Core Value Types
# ---------------------------------------------------------------------------


class CapabilityStatus(str, Enum):
    """Explicit adapter capability verification status (default: UNKNOWN)."""

    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class FailureKind(str, Enum):
    """Distinguishes agent-side failures from ACC infrastructure faults."""

    AGENT_FAILED = "agent_failed"
    SESSION_EXPIRED = "session_expired"
    QUOTA_EXHAUSTED = "quota_exhausted"
    NETWORK_ERROR = "network_error"
    ACC_FAULT = "acc_fault"
    UNKNOWN = "unknown"


class EvidenceLevel(str, Enum):
    """Trust tier for claims, artifacts, and completion reports."""

    AGENT_CLAIM = "agent_claim"
    ACC_RECORDED = "acc_recorded"
    INDEPENDENTLY_VERIFIED = "independently_verified"
    UNKNOWN = "unknown"


class AttemptStatus(str, Enum):
    """Lifecycle states for a single agent execution attempt."""

    PENDING = "pending"
    RUNNING = "running"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class ApprovalStatus(str, Enum):
    """Lifecycle states for a takeover/action approval record."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class AdapterCapabilities:
    """Declared capabilities for a concrete Agent/Session adapter.

    Every capability defaults to UNKNOWN until verified against a real
    interface, preventing accidental claims of native session control.
    """

    discover: CapabilityStatus = CapabilityStatus.UNKNOWN
    read_status: CapabilityStatus = CapabilityStatus.UNKNOWN
    send_message: CapabilityStatus = CapabilityStatus.UNKNOWN
    resume_session: CapabilityStatus = CapabilityStatus.UNKNOWN
    cancel: CapabilityStatus = CapabilityStatus.UNKNOWN
    read_result: CapabilityStatus = CapabilityStatus.UNKNOWN

    def require(self, capability: str) -> None:
        """Raise CapabilityUnsupportedError unless capability is SUPPORTED."""
        if not hasattr(self, capability):
            raise CapabilityUnsupportedError(f"Unknown capability: {capability}")
        status = getattr(self, capability)
        if status is not CapabilityStatus.SUPPORTED:
            raise CapabilityUnsupportedError(
                f"Adapter capability '{capability}' is {status.value}, not supported"
            )

    def to_dict(self) -> dict[str, str]:
        return {
            "discover": self.discover.value,
            "read_status": self.read_status.value,
            "send_message": self.send_message.value,
            "resume_session": self.resume_session.value,
            "cancel": self.cancel.value,
            "read_result": self.read_result.value,
        }


@dataclass(frozen=True)
class EvidenceItem:
    """A single recorded fact or artifact attached to a work item or handoff."""

    summary: str
    level: EvidenceLevel = EvidenceLevel.UNKNOWN
    source: str = ""
    artifact_ref: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "summary": self.summary,
            "level": self.level.value,
            "source": self.source,
            "artifact_ref": self.artifact_ref,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EvidenceItem":
        return cls(
            summary=str(data.get("summary") or ""),
            level=EvidenceLevel(data.get("level") or EvidenceLevel.UNKNOWN.value),
            source=str(data.get("source") or ""),
            artifact_ref=str(data.get("artifact_ref") or ""),
        )


@dataclass(frozen=True)
class HandoffPacket:
    """Portable, auditable state package for Agent A -> ACC -> Agent B handoff."""

    work_item_id: str
    from_attempt_id: str
    fence: int
    goal: str
    failure_kind: FailureKind = FailureKind.UNKNOWN
    constraints: tuple[str, ...] = ()
    completed_facts: tuple[EvidenceItem, ...] = ()
    remaining_work: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()

    def verified_artifacts(self) -> tuple[EvidenceItem, ...]:
        """Return only facts/artifacts backed by independent verification."""
        return tuple(
            item
            for item in self.completed_facts
            if item.level is EvidenceLevel.INDEPENDENTLY_VERIFIED
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "work_item_id": self.work_item_id,
            "from_attempt_id": self.from_attempt_id,
            "fence": int(self.fence),
            "goal": self.goal,
            "failure_kind": self.failure_kind.value,
            "constraints": list(self.constraints),
            "completed_facts": [item.to_dict() for item in self.completed_facts],
            "remaining_work": list(self.remaining_work),
            "unknowns": list(self.unknowns),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HandoffPacket":
        return cls(
            work_item_id=str(data["work_item_id"]),
            from_attempt_id=str(data["from_attempt_id"]),
            fence=int(data["fence"]),
            goal=str(data["goal"]),
            failure_kind=FailureKind(data.get("failure_kind") or FailureKind.UNKNOWN.value),
            constraints=tuple(str(x) for x in data.get("constraints") or ()),
            completed_facts=tuple(
                EvidenceItem.from_dict(x) for x in data.get("completed_facts") or ()
            ),
            remaining_work=tuple(str(x) for x in data.get("remaining_work") or ()),
            unknowns=tuple(str(x) for x in data.get("unknowns") or ()),
        )


@dataclass(frozen=True)
class AttemptResult:
    """Normalized outcome reported by an adapter for an execution attempt."""

    attempt_id: str
    fence: int
    status: AttemptStatus
    failure_kind: FailureKind = FailureKind.UNKNOWN
    summary: str = ""
    evidence: tuple[EvidenceItem, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Adapter Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class AgentAdapter(Protocol):
    """Minimal contract every native Agent/Session adapter should implement."""

    @property
    def adapter_id(self) -> str: ...

    def capabilities(self) -> AdapterCapabilities: ...

    def discover(self) -> list[dict[str, Any]]: ...

    def read_status(self, session_id: str) -> dict[str, Any]: ...

    def send_message(self, session_id: str, message: str, *, fence: int) -> dict[str, Any]: ...

    def resume_session(self, handoff: HandoffPacket) -> dict[str, Any]: ...

    def cancel(self, session_id: str, *, fence: int) -> dict[str, Any]: ...

    def read_result(self, session_id: str, *, fence: int) -> AttemptResult: ...


# ---------------------------------------------------------------------------
# Pure Invariant & Decision Helpers
# ---------------------------------------------------------------------------


def validate_fence_transition(
    *,
    current_fence: int,
    incoming_fence: int,
    current_status: AttemptStatus | None = None,
    require_running: bool = False,
) -> None:
    """Reject stale/mismatched attempt writes (and non-running updates if asked)."""
    if int(incoming_fence) != int(current_fence):
        raise FenceConflictError(
            f"Stale or mismatched fence: expected {current_fence}, got {incoming_fence}"
        )
    if require_running and current_status is not AttemptStatus.RUNNING:
        status_label = current_status.value if current_status is not None else "none"
        raise FenceConflictError(
            f"Attempt must be running for this transition, got '{status_label}'"
        )


def assert_can_mark_done(
    evidence: Sequence[EvidenceItem],
    *,
    require_independent: bool = True,
) -> None:
    """Ensure a work item cannot be marked done on agent self-claim alone."""
    if not evidence:
        raise VerificationRequiredError("Cannot mark work done without recorded evidence")
    if require_independent and not any(
        item.level is EvidenceLevel.INDEPENDENTLY_VERIFIED for item in evidence
    ):
        raise VerificationRequiredError(
            "Cannot mark work done without at least one INDEPENDENTLY_VERIFIED artifact/check"
        )


def resolve_prior_approval(
    status: ApprovalStatus | None,
    *,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> str:
    """Determine how auto-takeover handles the latest prior approval record.

    Returns one of:
    - "request_new": no prior record, or prior record was an expired APPROVED approval
    - "reuse": active PENDING or APPROVED record can still be reused
    - "skip_expired": prior PENDING approval expired
    - "skip_other": prior record is in a terminal non-reusable state (denied/cancelled/expired)
    """
    if status is None:
        return "request_new"
    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    is_expired = False
    if expires_at is not None:
        exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=timezone.utc)
        is_expired = exp <= ref_now

    if status is ApprovalStatus.APPROVED:
        return "request_new" if is_expired else "reuse"
    if status is ApprovalStatus.PENDING:
        return "skip_expired" if is_expired else "reuse"
    return "skip_other"


def select_permission_option(
    options: Sequence[Mapping[str, Any]],
    *,
    allowed: bool,
    fail_closed: bool = True,
) -> dict[str, Any] | None:
    """Select an ACP permission option matching allow/reject kind prefix.

    When fail_closed=True (default), returns None instead of falling back to
    options[0] if an allowed decision has no option starting with 'allow'.
    Callers should treat None as {"outcome": "cancelled"} and record a scope denial.
    """
    want = "allow" if allowed else "reject"
    for option in options:
        option_kind = str(option.get("kind") or "").lower()
        if option_kind.startswith(want):
            return dict(option)
    if not fail_closed and options:
        return dict(options[0] if allowed else options[-1])
    return None
