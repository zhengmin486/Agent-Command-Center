#!/usr/bin/env python3
"""ACC v1.0 个人可用闭环端到端测试（标准库 unittest，临时 fixture）。

覆盖：
1. `acc takeover sweep`：只执行用户已批准的接管审批（pending/rejected/expired 不动），
   一次性消费、幂等、单条失败不互相影响。
2. `acc daemon run --once`：观察 → 自动 draft 交接 → 自动 pending 审批 → 用户文字批准
   → 下一轮自动执行已批准接管（Work in_progress / Handoff delivered / 新 Attempt /
   审批消费）；心跳状态可查、重复扫描不重复接管、零 LLM 调用、单实例锁生效。
3. `acc board`：单文件 HTML/JSON 工作台，包含工作项/交接/审批/事件，HTML 正确转义。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from test_acc_observe import ACC, CANCELLED, ObserverTestCase


class SweepTestCase(ObserverTestCase):
    def prepare_handoff(self, title="清扫接管测试", target="workai"):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", title, "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb-1", "--ref", "wb-1")
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 接手会话")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "process_exit", "--detail", "夹具失效")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1",
                     "--to-agent", target, "--verify-cmd", "python3 -m json.tool final.json")

    def request(self):
        out = self.run_acc("takeover", "request", "--handoff", "H-1")
        import re
        m = re.search(r"(AP-\d+)", out)
        self.assertIsNotNone(m, msg=out)
        return m.group(1)

    def approve_via_chat(self, ap_id):
        ap = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.run_acc("approval", "ask", "--id", ap_id)
        self.run_acc("approval", "reply", "--id", ap_id, "--reply", "批准",
                     "--fingerprint", ap["fingerprint"])
        return self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]

    def sweep(self, *extra):
        out = self.run_acc("takeover", "sweep", "--format", "json", *extra)
        return json.loads(out)

    def test_sweep_only_applies_user_approved_and_is_idempotent(self):
        self.prepare_handoff()
        ap_id = self.request()
        before = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        # pending：清扫绝不替用户批准，也不改变任何状态。
        r = self.sweep()
        self.assertEqual((r["considered"], r["applied"], r["skipped"]), (0, 0, 0))
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")
        self.assertEqual(self.acc_rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts")), 1)
        self.assertIsNone(self.acc_rows("SELECT consumed_at FROM approvals WHERE id=?", (ap_id,))[0]["consumed_at"])

        # 用户文字批准后：一次清扫完成接管。
        approved = self.approve_via_chat(ap_id)
        self.assertEqual(approved["status"], "approved")
        r = self.sweep()
        self.assertEqual((r["considered"], r["applied"], r["skipped"]), (1, 1, 0))
        self.assertEqual(r["details"][0]["to_attempt"], "A-2")
        self.assertTrue(r["details"][0]["created_attempt"])
        h = self.acc_rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual((h["status"], h["to_attempt"]), ("delivered", "A-2"))
        a2 = self.acc_rows("SELECT * FROM attempts WHERE id='A-2'")[0]
        self.assertEqual((a2["status"], a2["agent_id"], a2["fence"]), ("running", "workai", 2))
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "in_progress")
        ap = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertEqual(ap["consumed_by"], "takeover:H-1:A-2")
        self.assertIn("takeover.applied", [e["type"] for e in self.acc_rows("SELECT type FROM events")])

        # 幂等：再次清扫不新建 Attempt、不重复消费。
        r2 = self.sweep()
        self.assertEqual((r2["considered"], r2["applied"], r2["skipped"]), (0, 0, 0))
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts")), 2)

    def test_sweep_skips_rejected_and_expired_without_side_effects(self):
        self.prepare_handoff()
        ap_id = self.request()
        ap = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.run_acc("approval", "reply", "--id", ap_id, "--reply", "拒绝", "--fingerprint", ap["fingerprint"])
        r = self.sweep()
        self.assertEqual((r["considered"], r["applied"], r["skipped"]), (0, 0, 0))
        self.assertEqual(self.acc_rows("SELECT status FROM approvals WHERE id=?", (ap_id,))[0]["status"], "rejected")
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")

        # 已批准但已过期：不执行、不消费，记为 skipped 并带原因。
        self.run_acc("work", "create", "--title", "过期接管", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb-2", "--ref", "wb-2")
        self.run_acc("attempt", "start", "--work", "W-2", "--session", "S-3")
        self.run_acc("attempt", "fail", "--attempt", "A-2", "--fence", "1", "--reason", "process_exit")
        self.run_acc("handoff", "prepare", "--work", "W-2", "--from-attempt", "A-2", "--to-agent", "workai")
        out = self.run_acc("takeover", "request", "--handoff", "H-2")
        import re
        ap2 = re.search(r"(AP-\d+)", out).group(1)
        self.approve_via_chat(ap2)
        conn = sqlite3.connect(str(self.db))
        try:
            conn.execute("UPDATE approvals SET expires_at=? WHERE id=?", ("2000-01-01T00:00:00Z", ap2))
            conn.commit()
        finally:
            conn.close()
        r = self.sweep()
        self.assertEqual((r["considered"], r["applied"], r["skipped"]), (1, 0, 1))
        self.assertIn("已过期", r["details"][0]["reason"])
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-2'")[0]["status"], "blocked")
        self.assertIsNone(self.acc_rows("SELECT consumed_at FROM approvals WHERE id=?", (ap2,))[0]["consumed_at"])


class DaemonV1TestCase(ObserverTestCase):
    def _prepare_work(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "守护全链路接管", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 接手会话")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "other", "--detail", "等待观察层接管")

    def daemon(self, *extra):
        out = self.run_acc(
            "daemon", "run",
            "--home", str(self.home), "--db", str(self.wb_db), "--projects-dir", str(self.projects),
            "--observer-id", "test-daemon", "--agent", "workbuddy",
            "--since-hours", "24", "--stale-seconds", "900", "--active-seconds", "120",
            "--interval", "0.1", "--once", "--format", "json", *extra,
        )
        lines = [ln for ln in out.splitlines() if ln.strip().startswith("{")]
        self.assertTrue(lines, msg=f"daemon 未输出 JSON：\n{out}")
        return json.loads(lines[-1])

    def test_daemon_observe_request_user_approve_then_auto_apply(self):
        self._prepare_work()
        # 第一轮：发现 needs_takeover → draft 交接 + pending 审批；未批准不自动执行。
        first = self.daemon()
        self.assertEqual(first["cycle"], 1)
        self.assertEqual(first["scan"]["takeover_handoffs"], 1)
        self.assertEqual(first["scan"]["takeover_approvals_created"], 1)
        self.assertEqual(first["sweep"]["applied"], 0)
        self.assertEqual(first["scan"]["llm_calls"], 0)
        ap = self.acc_rows("SELECT * FROM approvals WHERE action='takeover.execute'")[0]
        self.assertEqual(ap["status"], "pending")
        self.assertEqual(ap["requested_by"], "test-daemon")
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")

        # 用户文字批准（仍必须由用户明确批准，守护不代批）。
        self.run_acc("approval", "ask", "--id", ap["id"])
        self.run_acc("approval", "reply", "--id", ap["id"], "--reply", "批准", "--fingerprint", ap["fingerprint"])
        self.assertEqual(self.acc_rows("SELECT status FROM approvals WHERE id=?", (ap["id"],))[0]["status"], "approved")

        # 第二轮：自动执行已批准接管。
        second = self.daemon()
        self.assertEqual(second["cycle"], 1, "每次 --once 是单次运行的 cycle 1")
        self.assertEqual(second["sweep"]["applied"], 1)
        self.assertEqual(second["sweep"]["skipped"], 0)
        h = self.acc_rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual((h["status"], h["to_attempt"]), ("delivered", "A-2"))
        a2 = self.acc_rows("SELECT * FROM attempts WHERE id='A-2'")[0]
        self.assertEqual((a2["status"], a2["agent_id"], a2["session_id"]), ("running", "workai", "S-2"))
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "in_progress")
        ap_after = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap["id"],))[0]
        self.assertEqual(ap_after["consumed_by"], "takeover:H-1:A-2")

        # 第三轮：幂等，不重复接管。
        third = self.daemon()
        self.assertEqual(third["sweep"]["applied"], 0)
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts")), 2)
        self.assertEqual(third["scan"]["llm_calls"], 0)

        # 守护状态与心跳已落库，可查询。
        status_out = self.run_acc("daemon", "status", "--observer-id", "test-daemon", "--format", "json")
        status = json.loads(status_out)
        self.assertEqual(status["status"], "stopped")
        self.assertEqual(status["cycles_total"], 3)
        self.assertEqual(status["consecutive_errors"], 0)
        self.assertIsNotNone(status["last_cycle"])
        self.assertTrue(Path(status["lock_file"]).exists() is False, "优雅停止后应释放锁")

    def test_daemon_lock_prevents_duplicate_instance(self):
        self._prepare_work()
        lock = self.root / "daemon.lock"
        lock.write_text("pid=999999 acquired_at=0\n", encoding="utf-8")
        out = self.run_acc(
            "daemon", "run",
            "--home", str(self.home), "--db", str(self.wb_db), "--projects-dir", str(self.projects),
            "--observer-id", "test-daemon", "--interval", "0.1", "--once", "--format", "json",
            "--lock-file", str(lock), expect=1,
        )
        self.assertIn("已有守护进程持有锁", out)
        self.assertEqual(self.acc_rows("SELECT COUNT(*) AS n FROM work_items")[0]["n"], 1)


class BoardV1TestCase(ObserverTestCase):
    def test_board_html_json_scope_and_escaping(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "<script>alert(1)</script>", "--goal", "目标 <b>XSS</b>",
                     "--reviewer", "reviewer")
        self.run_acc("work", "create", "--title", "另一个工作项", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.observe("--auto-handoff", "--request-approval")

        html_out = self.run_acc("board")
        self.assertIn("<!doctype html>", html_out)
        self.assertIn("ACC 工作台", html_out)
        self.assertIn("W-1", html_out)
        self.assertIn("H-1", html_out)
        self.assertIn("AP-1", html_out)
        self.assertIn("最近事件", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)

        scope_html = self.run_acc("board", "--work", "W-1")
        self.assertIn("W-1", scope_html)
        self.assertNotIn("另一个工作项", scope_html)

        out_file = self.root / "board.html"
        written = self.run_acc("board", "--work", "W-1", "--output", str(out_file))
        self.assertIn(str(out_file.resolve()), written)
        self.assertIn("ACC 工作台", out_file.read_text(encoding="utf-8"))

        data = json.loads(self.run_acc("board", "--format", "json", "--limit", "5"))
        self.assertEqual(data["counts"]["work_items"], 2)
        self.assertEqual(data["counts"]["pending_approvals"], 1)
        self.assertEqual(data["work_items"][0]["id"], "W-1")
        self.assertEqual(data["work_items"][0]["handoffs"][0]["id"], "H-1")
        self.assertEqual(data["work_items"][0]["approvals"][0]["id"], "AP-1")


if __name__ == "__main__":
    unittest.main(verbosity=2)