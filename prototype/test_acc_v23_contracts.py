"""Unit tests for acc_contracts (pure stdlib unittest)."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc_contracts as c  # noqa: E402


class TestAdapterCapabilities(unittest.TestCase):
    def test_defaults_are_unknown(self):
        caps = c.AdapterCapabilities()
        for value in caps.to_dict().values():
            self.assertEqual(value, c.CapabilityStatus.UNKNOWN.value)

    def test_require_enforces_supported(self):
        caps = c.AdapterCapabilities(discover=c.CapabilityStatus.SUPPORTED)
        caps.require("discover")
        with self.assertRaises(c.CapabilityUnsupportedError):
            caps.require("resume_session")
        with self.assertRaises(c.CapabilityUnsupportedError):
            caps.require("nonexistent_cap")


class TestHandoffPacket(unittest.TestCase):
    def test_round_trip_and_verified_filter(self):
        packet = c.HandoffPacket(
            work_item_id="WI-42",
            from_attempt_id="ATT-1",
            fence=3,
            goal="Complete takeover contract",
            failure_kind=c.FailureKind.SESSION_EXPIRED,
            constraints=("stdlib only",),
            completed_facts=(
                c.EvidenceItem(
                    summary="Agent says tests passed",
                    level=c.EvidenceLevel.AGENT_CLAIM,
                ),
                c.EvidenceItem(
                    summary="Commit sha verified on repo",
                    level=c.EvidenceLevel.INDEPENDENTLY_VERIFIED,
                    source="git",
                    artifact_ref="abc123",
                ),
            ),
            remaining_work=("Wire into acc_acp",),
            unknowns=("Windows desktop observer behavior",),
        )
        restored = c.HandoffPacket.from_dict(packet.to_dict())
        self.assertEqual(restored, packet)
        verified = restored.verified_artifacts()
        self.assertEqual(len(verified), 1)
        self.assertEqual(verified[0].artifact_ref, "abc123")


class TestInvariants(unittest.TestCase):
    def test_fence_validation(self):
        c.validate_fence_transition(
            current_fence=2,
            incoming_fence=2,
            current_status=c.AttemptStatus.RUNNING,
            require_running=True,
        )
        with self.assertRaises(c.FenceConflictError):
            c.validate_fence_transition(current_fence=2, incoming_fence=1)
        with self.assertRaises(c.FenceConflictError):
            c.validate_fence_transition(
                current_fence=2,
                incoming_fence=2,
                current_status=c.AttemptStatus.BLOCKED,
                require_running=True,
            )

    def test_done_requires_independent_verification(self):
        with self.assertRaises(c.VerificationRequiredError):
            c.assert_can_mark_done(())
        with self.assertRaises(c.VerificationRequiredError):
            c.assert_can_mark_done(
                (c.EvidenceItem(summary="self-report", level=c.EvidenceLevel.AGENT_CLAIM),)
            )
        c.assert_can_mark_done(
            (c.EvidenceItem(summary="ci check", level=c.EvidenceLevel.INDEPENDENTLY_VERIFIED),)
        )

    def test_resolve_prior_approval_avoids_expired_approved_deadlock(self):
        now = datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc)
        past = now - timedelta(minutes=1)
        future = now + timedelta(minutes=30)

        self.assertEqual(c.resolve_prior_approval(None, now=now), "request_new")
        self.assertEqual(
            c.resolve_prior_approval(c.ApprovalStatus.APPROVED, expires_at=past, now=now),
            "request_new",
        )
        self.assertEqual(
            c.resolve_prior_approval(c.ApprovalStatus.APPROVED, expires_at=future, now=now),
            "reuse",
        )
        self.assertEqual(
            c.resolve_prior_approval(c.ApprovalStatus.PENDING, expires_at=past, now=now),
            "skip_expired",
        )
        self.assertEqual(
            c.resolve_prior_approval(c.ApprovalStatus.PENDING, expires_at=future, now=now),
            "reuse",
        )
        self.assertEqual(
            c.resolve_prior_approval(c.ApprovalStatus.DENIED, now=now),
            "skip_other",
        )

    def test_select_permission_option_fail_closed(self):
        weird_options = [
            {"optionId": "mystery-1", "kind": "custom_execute"},
            {"optionId": "mystery-2", "kind": "custom_other"},
        ]
        # Fail-closed default must NOT silently pick options[0] when allowed=True
        self.assertIsNone(c.select_permission_option(weird_options, allowed=True))
        self.assertIsNone(c.select_permission_option(weird_options, allowed=False))

        normal_options = [
            {"optionId": "rej", "kind": "reject_once"},
            {"optionId": "ok", "kind": "allow_once"},
        ]
        self.assertEqual(
            c.select_permission_option(normal_options, allowed=True)["optionId"], "ok"
        )
        self.assertEqual(
            c.select_permission_option(normal_options, allowed=False)["optionId"], "rej"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
