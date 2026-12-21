#!/usr/bin/env python3
"""ACC v0.14 观察层自动发起接管审批的边界测试。"""
from __future__ import annotations

import sqlite3
import time
import unittest

from test_acc_observe import CANCELLED, ObserverTestCase, _iso

SECOND_CANCELLED = "e9f0a1b2"


class TestExistingApprovedApprovalReused(ObserverTestCase):
    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def test_approved_approval_is_reused_without_new_approval_or_events(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "自动审批工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

        first = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(first["takeover_approvals_created"], 1)
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE approvals SET status='approved', decided_by='user' WHERE id='AP-1'")
        conn.commit()
        conn.close()

        events_before = len(self.acc_rows("SELECT seq FROM events"))
        second = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(second["takeover_approvals_created"], 0)
        self.assertEqual(second["takeover_approvals_reused"], 1)
        self.assertEqual(second["takeover_approvals_skipped"], 0)
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(len(self.acc_rows("SELECT seq FROM events")), events_before)

        approvals = self.acc_rows("SELECT * FROM approvals")
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["id"], "AP-1")
        self.assertEqual(approvals[0]["status"], "approved")

        cancelled = [s for s in second["sessions"] if s["external_session_id"] == CANCELLED][0]
        proposal = cancelled["takeover_proposals"][0]
        self.assertEqual(proposal["status"], "existing")
        self.assertEqual(proposal["handoff"], "H-1")
        self.assertEqual(proposal["approval"]["outcome"], "reused")
        self.assertEqual(proposal["approval"]["approval_id"], "AP-1")
        self.assertEqual(proposal["approval"]["approval_status"], "approved")

        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='approval.requested'")), 1)
        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='takeover.requested'")), 1)
        # 已有 approved 审批仍不自动推进交接包与工作项。
        self.assertEqual(self.acc_rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")


class TestNonDraftHandoffDegrades(ObserverTestCase):
    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def _add_second_cancelled_session(self):
        now = time.time()
        conn = sqlite3.connect(str(self.wb_db))
        conn.execute(
            "INSERT INTO sessions(id,title,status,cwd,created,updated,last_activity,deleted_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (SECOND_CANCELLED, "第二个被取消会话", "working", "D:/projects/demo",
             _iso(now - 7200), _iso(now - 900), _iso(now - 900), None),
        )
        conn.execute(
            "INSERT INTO session_turn_interruptions(session_id,reason_code,created_at) VALUES (?,?,?)",
            (SECOND_CANCELLED, "user_cancelled", _iso(now - 900)),
        )
        conn.commit()
        conn.close()
        self._write_jsonl(self.projects / "D-projects-demo" / f"{SECOND_CANCELLED}.jsonl", [
            {"timestamp": self.now_ms - 3000, "type": "assistant", "role": "assistant",
             "status": "incomplete", "providerData": {"error": True}},
            {"timestamp": self.now_ms - 1000, "type": "acp-terminal-state", "stopReason": "cancelled"},
        ])

    def test_delivered_handoff_skips_with_error_and_scan_continues(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "工作项1", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

        first = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(first["takeover_approvals_created"], 1)
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE handoffs SET status='delivered' WHERE id='H-1'")
        conn.commit()
        conn.close()

        self._add_second_cancelled_session()
        self.run_acc("work", "create", "--title", "工作项2", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", SECOND_CANCELLED,
                     "--ref", SECOND_CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-2", "--session", self._session_id(SECOND_CANCELLED))

        second = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(second["errors"], 0)
        self.assertEqual(second["sessions_scanned"], 4)
        by_ext = {s["external_session_id"]: s for s in second["sessions"] if "error" not in s}
        self.assertIn(CANCELLED, by_ext)
        self.assertIn(SECOND_CANCELLED, by_ext)

        p1 = by_ext[CANCELLED]["takeover_proposals"][0]
        self.assertEqual(p1["status"], "existing")
        self.assertEqual(p1["handoff"], "H-1")
        self.assertEqual(p1["approval"]["outcome"], "skipped")
        self.assertEqual(p1["approval"]["reason"], "error")
        self.assertIn("delivered", p1["approval"]["error"])
        self.assertIn("draft", p1["approval"]["error"])

        # 前一个会话的降级不中断整轮扫描，后续会话照常生成交接包与审批。
        p2 = by_ext[SECOND_CANCELLED]["takeover_proposals"][0]
        self.assertEqual(p2["status"], "prepared")
        self.assertEqual(p2["approval"]["outcome"], "created")
        self.assertEqual(second["takeover_approvals_created"], 1)
        self.assertEqual(second["takeover_approvals_reused"], 0)
        self.assertEqual(second["takeover_approvals_skipped"], 1)

        self.assertEqual(self.acc_rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "delivered")
        approvals = self.acc_rows("SELECT * FROM approvals ORDER BY id")
        self.assertEqual([a["id"] for a in approvals], ["AP-1", "AP-2"])
        self.assertEqual(approvals[1]["status"], "pending")


class TestUnassignedNoApproval(ObserverTestCase):
    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def test_unassigned_does_not_create_approval(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("work", "create", "--title", "无候选工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

        result = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(result["takeover_handoffs"], 0)
        self.assertEqual(result["takeover_approvals_created"], 0)
        self.assertEqual(result["takeover_approvals_reused"], 0)
        self.assertEqual(result["takeover_approvals_skipped"], 0)

        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        proposal = cancelled["takeover_proposals"][0]
        self.assertEqual(proposal["status"], "unassigned")
        self.assertEqual(proposal["reason"], "no_available_executor")
        self.assertNotIn("approval", proposal)

        self.assertEqual(self.acc_rows("SELECT * FROM handoffs"), [])
        self.assertEqual(self.acc_rows("SELECT * FROM approvals"), [])
        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='takeover.unassigned'")), 1)
        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='takeover.requested'")), 0)

        second = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(second["takeover_approvals_created"], 0)
        self.assertEqual(self.acc_rows("SELECT * FROM approvals"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
