#!/usr/bin/env python3
"""ACC v0.14 接管审批端到端测试：观察层自动审批 → 用户文字批准/拒绝 → takeover apply。

覆盖（对应 W-4 验收点）：
A. observe --auto-handoff --request-approval 生成 draft 交接包与 pending 的 takeover.execute
   审批；用户以「批准」文字回复后 acc takeover apply 成功——Work 转 in_progress、Handoff
   delivered、接手 Attempt 新建（目标 Agent 无 running Attempt）/复用（已有同 Agent running
   Attempt）、审批一次性消费且不能被二次使用。
B. 自动发起的审批被用户以「拒绝」文字回复后，takeover apply 被拒且各对象状态不变，
   后续观察轮次也不自动重试审批。

注意：ObserverTestCase 夹具与 observe 轮次会先占用若干 session id，因此接管目标
workai 的 Session ID 必须动态查询，不能硬编码。
"""
from __future__ import annotations

import sqlite3
import unittest

from test_acc_observe import CANCELLED, ObserverTestCase


class TestTakeoverAutoApprovalE2E(ObserverTestCase):
    """A：自动交接审批 → 聊天文字批准 → takeover apply 成功链路（含创建/复用/一次性消费）。"""

    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def _register_workai_session(self):
        """注册 workai 接手会话并从库中取回真实 Session ID（夹具已占用前面的编号，不可硬编码）。"""
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 接手会话")
        rows = self.acc_rows(
            "SELECT id FROM sessions WHERE agent_id='workai' AND status='active' ORDER BY rowid")
        self.assertTrue(rows, msg="workai 接手会话注册后应存在 active Session")
        return rows[-1]["id"]

    def _prepare_cancelled_work(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "自动接管端到端", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

    def _observe_auto(self):
        """自动交接 + 自动审批：只产生 draft 交接包与 pending 审批，状态不被自动推进。"""
        result = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(result["takeover_handoffs"], 1)
        self.assertEqual(result["takeover_approvals_created"], 1)
        self.assertEqual(result["takeover_approvals_reused"], 0)
        self.assertEqual(result["takeover_approvals_skipped"], 0)
        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        proposal = cancelled["takeover_proposals"][0]
        self.assertEqual(proposal["status"], "prepared")
        self.assertEqual(proposal["approval"]["outcome"], "created")
        self.assertEqual(proposal["approval"]["approval_id"], "AP-1")
        self.assertEqual(proposal["approval"]["approval_status"], "pending")

        handoff = self.acc_rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(handoff["status"], "draft")
        self.assertEqual(handoff["work_id"], "W-1")
        self.assertEqual(handoff["from_attempt"], "A-1")
        self.assertEqual(handoff["to_agent"], "workai")
        ap = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        self.assertEqual(ap["action"], "takeover.execute")
        self.assertEqual(ap["status"], "pending")
        self.assertEqual(ap["work_id"], "W-1")
        self.assertEqual(ap["agent_id"], "workai")
        self.assertEqual(ap["requested_by"], "test-observer")
        self.assertIsNone(ap["consumed_at"])
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")
        return result

    def _approve_via_chat(self, ap_id):
        """approval ask 生成授权请求 → 用户文字「批准」→ reply 落 decided 状态。"""
        ap = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        asked = self.run_acc("approval", "ask", "--id", ap_id)
        self.assertIn("【ACC 授权请求】", asked)
        self.assertIn(ap_id, asked)
        self.assertIn("批准", asked)
        self.assertIn("拒绝", asked)
        self.assertIn(ap["fingerprint"], asked)

        self.run_acc("approval", "reply", "--id", ap_id, "--reply", "批准",
                     "--fingerprint", ap["fingerprint"])
        decided = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertEqual(decided["status"], "approved")
        self.assertEqual(decided["decided_by"], "user")
        self.assertIn("批准", decided["decision_note"])
        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='approval.approved'")), 1)
        return decided

    def test_chat_approval_apply_creates_takeover_attempt(self):
        self._prepare_cancelled_work()
        self._observe_auto()
        # 接管目标需要一个 active Session 供新建的接手 Attempt 绑定；ID 动态获取。
        wb_sid = self._register_workai_session()
        self._approve_via_chat("AP-1")

        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", "AP-1")
        self.assertIn("接管已执行", out)
        self.assertIn("新建 Attempt", out)
        self.assertIn(f"session={wb_sid}", out)

        # Work 变 in_progress，Handoff delivered 并指向新 Attempt。
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"],
                         "in_progress")
        handoff = self.acc_rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(handoff["status"], "delivered")
        self.assertEqual(handoff["to_attempt"], "A-2")

        attempts = {a["id"]: a for a in self.acc_rows("SELECT * FROM attempts")}
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts["A-1"]["status"], "failed")
        a2 = attempts["A-2"]
        self.assertEqual(a2["status"], "running")
        self.assertEqual(a2["agent_id"], "workai")
        self.assertEqual(a2["session_id"], wb_sid)
        self.assertEqual(a2["attempt_no"], 2)
        self.assertEqual(a2["fence"], 2)
        self.assertIn("takeover via H-1 / AP-1", a2["note"])

        # 审批一次性消费。
        ap = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        self.assertIsNotNone(ap["consumed_at"])
        self.assertEqual(ap["consumed_by"], "takeover:H-1:A-2")

        events = self.acc_rows("SELECT type, payload FROM events")
        types = [e["type"] for e in events]
        self.assertIn("attempt.started", types)
        self.assertIn("handoff.delivered", types)
        applied = [e for e in events if e["type"] == "takeover.applied"]
        self.assertEqual(len(applied), 1)
        self.assertIn("AP-1", applied[0]["payload"])
        self.assertIn("H-1", applied[0]["payload"])

        # 重复 apply 被拒：不产生新 Attempt，也不重复消费审批。
        again = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", "AP-1", expect=1)
        self.assertIn("delivered", again)
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts")), 2)
        self.assertEqual(self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]["consumed_at"],
                         ap["consumed_at"])

    def test_apply_reuses_running_attempt_of_same_target_agent(self):
        self._prepare_cancelled_work()
        self._observe_auto()
        wb_sid = self._register_workai_session()
        # 夹具：接管目标已在同一工作项上有 running Attempt；apply 应复用而非新建。
        # attempt start 会把工作项改为 in_progress，这里复位为 blocked 以满足 apply 前置校验。
        self.run_acc("attempt", "start", "--work", "W-1", "--session", wb_sid)
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE work_items SET status='blocked' WHERE id='W-1'")
        conn.commit()
        conn.close()
        self._approve_via_chat("AP-1")

        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", "AP-1")
        self.assertIn("接管已执行", out)
        self.assertIn("复用 running Attempt", out)
        self.assertNotIn("新建 Attempt", out)

        handoff = self.acc_rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(handoff["status"], "delivered")
        self.assertEqual(handoff["to_attempt"], "A-2")
        attempts = {a["id"]: a for a in self.acc_rows("SELECT * FROM attempts")}
        self.assertEqual(len(attempts), 2, "复用分支不应新建 Attempt")
        self.assertEqual(attempts["A-2"]["status"], "running")
        self.assertEqual(attempts["A-2"]["agent_id"], "workai")
        self.assertEqual(attempts["A-2"]["session_id"], wb_sid)

        ap = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        self.assertIsNotNone(ap["consumed_at"])
        self.assertEqual(ap["consumed_by"], "takeover:H-1:A-2")


class TestTakeoverChatRejection(ObserverTestCase):
    """B：自动审批被用户文字拒绝后 apply 被拒，状态不变，且不自动重试审批。"""

    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def _prepare(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "自动接管端到端", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))
        self.observe("--auto-handoff", "--request-approval")
        # 即使接管目标已具备 active Session，apply 也必须因审批被拒而失败。
        self._register_workai_session = TestTakeoverAutoApprovalE2E._register_workai_session
        self._register_workai_session(self)

    def test_rejected_chat_reply_blocks_apply_without_state_change(self):
        self._prepare()
        ap = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        asked = self.run_acc("approval", "ask", "--id", "AP-1")
        self.assertIn("拒绝", asked)
        self.run_acc("approval", "reply", "--id", "AP-1", "--reply", "拒绝",
                     "--fingerprint", ap["fingerprint"])

        decided = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        self.assertEqual(decided["status"], "rejected")
        self.assertEqual(decided["decided_by"], "user")
        self.assertIn("拒绝", decided["decision_note"])
        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='approval.rejected'")), 1)

        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", "AP-1", expect=1)
        self.assertIn("rejected", out)

        # 审批被拒后所有对象状态不变。
        self.assertEqual(self.acc_rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts")), 1)
        ap = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        self.assertIsNone(ap["consumed_at"])
        self.assertIsNone(ap["consumed_by"])

    def test_rejected_approval_is_not_auto_retried_on_next_scan(self):
        self._prepare()
        ap = self.acc_rows("SELECT * FROM approvals WHERE id='AP-1'")[0]
        self.run_acc("approval", "reply", "--id", "AP-1", "--reply", "不同意",
                     "--fingerprint", ap["fingerprint"])
        self.assertEqual(self.acc_rows("SELECT status FROM approvals WHERE id='AP-1'")[0]["status"],
                         "rejected")

        result = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(result["takeover_approvals_created"], 0)
        self.assertEqual(result["takeover_approvals_reused"], 0)
        self.assertEqual(result["takeover_approvals_skipped"], 1)
        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        approval = cancelled["takeover_proposals"][0]["approval"]
        self.assertEqual(approval["outcome"], "skipped")
        self.assertEqual(approval["reason"], "prior_rejected")
        approvals = self.acc_rows("SELECT * FROM approvals")
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["status"], "rejected")


if __name__ == "__main__":
    unittest.main(verbosity=2)