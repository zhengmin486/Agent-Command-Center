#!/usr/bin/env python3
"""ACC v0.14 缺陷②回归测试：接管过期审批死锁与库函数 SystemExit 泄漏。

覆盖两条缺陷：
7. 已批准（approved）但已过期的接管审批被观察层 auto 分支无条件复用，而 takeover apply
   又因过期拒绝执行 → 接管链路永久卡死。修复后：观察层不再复用过期批准审批，而是重新
   发起一个 pending 审批（不自动批准），用户批准新审批后 takeover apply 可以成功。
8. 库函数 parse_iso_dt / get_row / check_fence 直接调用 die()（SystemExit），会中断观察层
   整轮扫描甚至杀掉守护进程。修复后：库函数一律抛 ValueError，仅 CLI 入口统一转为友好报错。
"""
from __future__ import annotations

import sqlite3
import sys
import unittest

from test_acc_observe import CANCELLED, ObserverTestCase

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import acc  # noqa: E402


class TestExpiredApprovedApprovalNoDeadlock(ObserverTestCase):
    """缺陷 7：approved 但已过期的审批不能被复用为死审批。"""

    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def _prepare_cancelled_work(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "过期审批回归", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

    def test_expired_approved_approval_triggers_new_pending_instead_of_deadlock(self):
        self._prepare_cancelled_work()
        first = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(first["takeover_approvals_created"], 1)

        # 场景：用户批准了 AP-1，但直到过期都没执行 apply。
        conn = sqlite3.connect(str(self.db))
        conn.execute(
            "UPDATE approvals SET status='approved', decided_by='user',"
            " expires_at='2000-01-01T00:00:00Z' WHERE id='AP-1'")
        conn.commit()
        conn.close()

        # 过期批准审批无法用于 apply（这是原有正确行为）。
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", "AP-1", expect=1)
        self.assertIn("已过期", out)

        # 修复前：这里会返回 reused AP-1（死审批），链路卡死。
        second = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(second["takeover_approvals_created"], 1)
        self.assertEqual(second["takeover_approvals_reused"], 0)
        self.assertEqual(second["takeover_approvals_skipped"], 0)

        approvals = {a["id"]: a for a in self.acc_rows("SELECT * FROM approvals")}
        self.assertEqual(set(approvals), {"AP-1", "AP-2"})
        self.assertEqual(approvals["AP-1"]["status"], "approved")
        self.assertEqual(approvals["AP-2"]["status"], "pending")

        cancelled = [s for s in second["sessions"] if s["external_session_id"] == CANCELLED][0]
        proposal = cancelled["takeover_proposals"][0]
        self.assertEqual(proposal["approval"]["outcome"], "created")
        self.assertEqual(proposal["approval"]["approval_id"], "AP-2")

        # 用户批准新审批 AP-2 后，接管可以正常执行，链路不再卡死。
        ap2 = approvals["AP-2"]
        self.run_acc("approval", "reply", "--id", "AP-2", "--reply", "批准",
                     "--fingerprint", ap2["fingerprint"])
        self.assertEqual(self.acc_rows("SELECT status FROM approvals WHERE id='AP-2'")[0]["status"],
                         "approved")
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 接手会话")
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", "AP-2")
        self.assertIn("接管已执行", out)
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"],
                         "in_progress")
        self.assertEqual(self.acc_rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"],
                         "delivered")
        ap2_after = self.acc_rows("SELECT * FROM approvals WHERE id='AP-2'")[0]
        self.assertIsNotNone(ap2_after["consumed_at"])
        self.assertEqual(ap2_after["consumed_by"], "takeover:H-1:A-2")


class TestLibraryFunctionsRaiseNotExit(unittest.TestCase):
    """缺陷 8：库函数不得调用 die()/退出进程，应抛 ValueError。"""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE attempts(id TEXT PRIMARY KEY, work_id TEXT, session_id TEXT, agent_id TEXT,"
            " attempt_no INTEGER, fence INTEGER, status TEXT, note TEXT, started_at TEXT,"
            " last_heartbeat_at TEXT)")
        self.conn.execute(
            "CREATE TABLE work_items(id TEXT PRIMARY KEY, title TEXT, status TEXT)")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_get_row_missing_raises_value_error(self):
        with self.assertRaises(ValueError) as ctx:
            acc.get_row(self.conn, "work_items", "W-404", "工作项")
        self.assertIn("W-404", str(ctx.exception))

    def test_check_fence_mismatch_raises_value_error(self):
        self.conn.execute(
            "INSERT INTO attempts(id, work_id, fence, status) VALUES ('A-1','W-1',3,'running')")
        self.conn.commit()
        with self.assertRaises(ValueError) as ctx:
            acc.check_fence(self.conn, "A-1", 2)
        self.assertIn("fence", str(ctx.exception))

    def test_check_fence_not_running_raises_value_error(self):
        self.conn.execute(
            "INSERT INTO attempts(id, work_id, fence, status) VALUES ('A-1','W-1',3,'failed')")
        self.conn.commit()
        with self.assertRaises(ValueError) as ctx:
            acc.check_fence(self.conn, "A-1", 3)
        self.assertIn("failed", str(ctx.exception))

    def test_parse_iso_dt_invalid_raises_value_error(self):
        with self.assertRaises(ValueError):
            acc.parse_iso_dt("not-a-time")


if __name__ == "__main__":
    unittest.main(verbosity=2)
