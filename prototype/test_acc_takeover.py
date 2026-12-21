#!/usr/bin/env python3
"""ACC v0.13 受控接管执行端到端测试（标准库 unittest，临时 SQLite）。"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")


class TakeoverTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def run_acc(self, *args, expect=0):
        p = subprocess.run([sys.executable, ACC, *args], env=self.env, capture_output=True,
                           text=True, encoding="utf-8")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败但成功了：\n{out}")
        return out

    def rows(self, sql, params=()):
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def prepare_handoff(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "受控接管测试", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb-1", "--ref", "wb-1")
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 接手会话")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "process_exit", "--detail", "测试夹具模拟失效")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1",
                     "--to-agent", "workai", "--verify-cmd", "python3 -m json.tool final.json")

    def request(self, *extra):
        out = self.run_acc("takeover", "request", "--handoff", "H-1", *extra)
        m = re.search(r"(AP-\d+)", out)
        self.assertIsNotNone(m, msg=f"未在输出中找到审批 ID：\n{out}")
        return m.group(1), out

    def approve_via_chat(self, ap_id):
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        asked = self.run_acc("approval", "ask", "--id", ap_id)
        self.assertIn(ap_id, asked)
        self.run_acc("approval", "reply", "--id", ap_id, "--reply", "批准",
                     "--fingerprint", ap["fingerprint"])
        return self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]

    def test_request_pending_then_chat_approval_apply_and_ack(self):
        self.prepare_handoff()
        ap_id, out = self.request("--risk", "medium", "--ttl-minutes", "30", "--note", "自动观察触发")
        self.assertIn("pending", out)
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertEqual(ap["action"], "takeover.execute")
        self.assertEqual(ap["status"], "pending")
        self.assertEqual(ap["work_id"], "W-1")
        self.assertEqual(ap["agent_id"], "workai")
        payload = json.loads(ap["payload"])
        self.assertEqual(payload["handoff"], "H-1")
        self.assertEqual(payload["from_attempt"], "A-1")
        self.assertEqual(payload["to_agent"], "workai")
        self.assertEqual(len(payload["handoff_payload_sha256"]), 64)

        # 重复 request 复用同一个 pending 审批，不堆叠审批单。
        ap_again, _ = self.request()
        self.assertEqual(ap_again, ap_id)
        self.assertEqual(len(self.rows("SELECT * FROM approvals")), 1)

        # 未批准不能 apply，且不改变任何状态。
        denied = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("pending", denied)
        h = self.rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(h["status"], "draft")
        self.assertEqual(self.rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)

        approved = self.approve_via_chat(ap_id)
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["decided_by"], "user")

        applied = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id)
        self.assertIn("接管已执行", applied)
        self.assertIn("新建 Attempt", applied)
        h = self.rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(h["status"], "delivered")
        self.assertEqual(h["to_attempt"], "A-2")
        attempts = {a["id"]: a for a in self.rows("SELECT * FROM attempts")}
        self.assertEqual(attempts["A-1"]["status"], "failed")
        self.assertEqual(attempts["A-2"]["status"], "running")
        self.assertEqual(attempts["A-2"]["agent_id"], "workai")
        self.assertEqual(attempts["A-2"]["session_id"], "S-2")
        self.assertEqual(attempts["A-2"]["fence"], 2)
        self.assertEqual(self.rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "in_progress")
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertIsNotNone(ap["consumed_at"])
        self.assertEqual(ap["consumed_by"], "takeover:H-1:A-2")
        event_types = [e["type"] for e in self.rows("SELECT type FROM events ORDER BY seq")]
        self.assertIn("takeover.requested", event_types)
        self.assertIn("attempt.started", event_types)
        self.assertIn("handoff.delivered", event_types)
        self.assertIn("takeover.applied", event_types)

        # 一次性批准 + 已 deliver 的交接包不能被重复消费。
        again = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("delivered", again)
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 2)

        # 接手方可查看收件箱并确认接手。
        self.assertIn("H-1", self.run_acc("inbox", "--agent", "workai"))
        self.run_acc("handoff", "ack", "--id", "H-1", "--attempt", "A-2", "--fence", "2", "--note", "我接手")
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "acknowledged")

    def test_rejected_approval_cannot_apply(self):
        self.prepare_handoff()
        ap_id, _ = self.request()
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.run_acc("approval", "decide", "--id", ap_id, "--decision", "reject",
                     "--by", "user", "--fingerprint", ap["fingerprint"], "--note", "先不接管")
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("rejected", out)
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)

    def test_handoff_content_change_after_approval_invalidates_approval(self):
        self.prepare_handoff()
        ap_id, _ = self.request()
        self.approve_via_chat(ap_id)
        conn = sqlite3.connect(str(self.db))
        h = conn.execute("SELECT payload FROM handoffs WHERE id='H-1'").fetchone()[0]
        conn.execute("UPDATE handoffs SET payload=? WHERE id='H-1'", (h + "\n",))
        conn.commit()
        conn.close()
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("审批后发生变化", out)
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)

    def test_apply_requires_active_target_session(self):
        self.prepare_handoff()
        ap_id, _ = self.request()
        self.approve_via_chat(ap_id)
        self.run_acc("session", "close", "--id", "S-2")
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("没有 active Session", out)
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertIsNone(ap["consumed_at"])

    def test_request_refuses_unavailable_target_quota(self):
        self.prepare_handoff()
        self.run_acc("agent", "quota", "--id", "workai", "--state", "exhausted")
        out = self.run_acc("takeover", "request", "--handoff", "H-1", expect=1)
        self.assertIn("exhausted", out)
        self.assertEqual(self.rows("SELECT * FROM approvals"), [])

    def add_running_attempt(self, session_id):
        """夹具：在 W-1 上造一个由 session_id 对应 Agent 持有的 running Attempt。

        attempt start 会把工作项改为 in_progress；接管 apply 要求工作项为 blocked，
        因此这里把夹具状态复位为 blocked，以构造“blocked + 已有 running Attempt”边界。
        """
        self.run_acc("attempt", "start", "--work", "W-1", "--session", session_id)
        conn = sqlite3.connect(str(self.db))
        try:
            conn.execute("UPDATE work_items SET status='blocked' WHERE id='W-1'")
            conn.commit()
        finally:
            conn.close()
        return self.rows("SELECT * FROM attempts WHERE work_id='W-1' AND status='running'")[0]

    def test_expired_approval_is_rejected_and_not_consumed(self):
        self.prepare_handoff()
        ap_id, _ = self.request()
        self.approve_via_chat(ap_id)

        # 模拟用户批准后迟迟未执行：审批已过期（expire_approvals 只回收 pending，
        # 这里直接把 expires_at 调到过去，触发 apply 内的 _approval_expired 校验）。
        conn = sqlite3.connect(str(self.db))
        try:
            conn.execute("UPDATE approvals SET expires_at=? WHERE id=?",
                         ("2000-01-01T00:00:00Z", ap_id))
            conn.commit()
        finally:
            conn.close()
        before_ap = dict(self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0])

        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("已过期", out)
        self.assertIn("不能用于接管", out)
        self.assertEqual(dict(self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]), before_ap)
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(self.rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)

    def test_apply_reuses_running_attempt_of_same_target_agent(self):
        self.prepare_handoff()
        running = self.add_running_attempt("S-2")
        self.assertEqual(running["agent_id"], "workai")
        ap_id, _ = self.request()
        self.approve_via_chat(ap_id)

        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id)
        self.assertIn("复用 running Attempt", out)
        self.assertNotIn("新建 Attempt", out)
        self.assertIn(running["id"], out)

        h = self.rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(h["status"], "delivered")
        self.assertEqual(h["to_attempt"], running["id"])
        attempts = {a["id"]: a for a in self.rows("SELECT * FROM attempts")}
        self.assertEqual(len(attempts), 2, "复用分支不应新建 Attempt")
        after = attempts[running["id"]]
        self.assertEqual(after["status"], "running")
        self.assertEqual(after["agent_id"], "workai")
        self.assertEqual(after["session_id"], "S-2")
        self.assertEqual(after["fence"], running["fence"])
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertIsNotNone(ap["consumed_at"])
        self.assertEqual(ap["consumed_by"], f"takeover:H-1:{running['id']}")

    def test_apply_rejects_running_attempt_of_other_agent(self):
        self.prepare_handoff()
        other = self.add_running_attempt("S-1")
        self.assertEqual(other["agent_id"], "workbuddy")
        ap_id, _ = self.request()
        self.approve_via_chat(ap_id)

        h_before = dict(self.rows("SELECT * FROM handoffs WHERE id='H-1'")[0])
        a_before = dict(self.rows("SELECT * FROM attempts WHERE id=?", (other["id"],))[0])
        w_before = dict(self.rows("SELECT * FROM work_items WHERE id='W-1'")[0])

        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id, expect=1)
        self.assertIn("其他 Agent", out)
        self.assertIn(other["id"], out)
        self.assertIn("与接管目标 workai 不一致", out)

        self.assertEqual(dict(self.rows("SELECT * FROM handoffs WHERE id='H-1'")[0]), h_before)
        self.assertEqual(dict(self.rows("SELECT * FROM attempts WHERE id=?", (other["id"],))[0]), a_before)
        self.assertEqual(dict(self.rows("SELECT * FROM work_items WHERE id='W-1'")[0]), w_before)
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 2)
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertIsNone(ap["consumed_at"])
        self.assertIsNone(ap["consumed_by"])

    def test_apply_with_explicit_session(self):
        self.prepare_handoff()
        # workai 名下另登记一个已关闭 Session，用于“非 active”拒绝分支。
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 已关闭会话",
                     "--ref", "workai-closed")
        self.run_acc("session", "close", "--id", "S-3")
        ap_id, _ = self.request()
        self.approve_via_chat(ap_id)

        # 显式指定别的 Agent 的 active Session → 拒绝，且不消费审批。
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id,
                           "--session", "S-1", expect=1)
        self.assertIn("不是接管目标 workai", out)
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)
        self.assertIsNone(self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]["consumed_at"])

        # 显式指定目标 Agent 但非 active 的 Session → 拒绝。
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id,
                           "--session", "S-3", expect=1)
        self.assertIn("不是 active", out)
        self.assertEqual(self.rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(len(self.rows("SELECT * FROM attempts")), 1)
        self.assertIsNone(self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]["consumed_at"])

        # 显式指定目标 Agent 的 active Session → 成功。
        out = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ap_id,
                           "--session", "S-2")
        self.assertIn("接管已执行", out)
        self.assertIn("session=S-2", out)
        a2 = self.rows("SELECT * FROM attempts WHERE id='A-2'")[0]
        self.assertEqual(a2["session_id"], "S-2")
        self.assertEqual(a2["agent_id"], "workai")
        self.assertEqual(a2["status"], "running")
        h = self.rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(h["status"], "delivered")
        self.assertEqual(h["to_attempt"], "A-2")
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertEqual(ap["consumed_by"], "takeover:H-1:A-2")


if __name__ == "__main__":
    unittest.main(verbosity=2)