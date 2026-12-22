#!/usr/bin/env python3
"""ACC v1.17 测试：独立 API Agent 通过 acc_continue_request 窄工具申请续接派发。

约束：只能为已有 handoff 做 plan 预览或 request（创建 pending takeover.continue 审批），
不能批准、不能执行派发；真正派发仍需用户批准后由宿主运行 acc continue sweep / takeover apply。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        srv = self.server
        n = int(self.headers.get("Content-Length") or 0)
        srv.requests.append(json.loads(self.rfile.read(n).decode("utf-8") or "{}"))
        idx = srv.counter
        srv.counter += 1
        step = srv.script[min(idx, len(srv.script) - 1)]
        if "tool" in step:
            name, args = step["tool"]
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"call_{idx + 1}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }]}
        else:
            message = {"role": "assistant", "content": step.get("final", "")}
        self._send(200, {
            "id": "chatcmpl-test", "object": "chat.completion",
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if "tool" in step else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        })


class AgentDispatchToolTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.env = os.environ.copy()
        for key in list(self.env.keys()):
            if key.startswith("ACC_API_") or key.startswith("ACC_LLM_"):
                self.env.pop(key, None)
        self.env["ACC_DB"] = str(self.db)
        self.env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"
        self.env["ACC_EXECUTOR_AUTOSPAWN"] = "0"

    def tearDown(self):
        self.tmp.cleanup()

    def run_acc(self, *args):
        p = subprocess.run([sys.executable, ACC, *args], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        out = (p.stdout or "") + (p.stderr or "")
        self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        return out

    def rows(self, sql, params=()):
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def prepare(self, target="workai", target_args=None):
        self.run_acc("agent", "add", "--id", "src", "--name", "Source")
        args = ["agent", "add", "--id", target, "--name", target.title(), "--role", "both"]
        args += list(target_args or [])
        self.run_acc(*args)
        self.run_acc("work", "create", "--title", "自动化接力测试", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "src", "--title", "src-1", "--ref", "src-1")
        self.run_acc("session", "register", "--agent", target, "--title", f"{target} 接手会话")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "process_exit", "--detail", "测试夹具模拟失效")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1",
                     "--to-agent", target, "--verify-cmd", "python -m json.tool final.json")

    def _start(self, script):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        srv.script = script
        srv.requests = []
        srv.counter = 0
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        env = self.env.copy()
        env["ACC_API_BASE_URL"] = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        env["ACC_API_KEY"] = "sk-test-dispatch-123456"
        env["ACC_API_MODEL"] = "fake-model"
        env["ACC_LLM_RETRY_BACKOFF"] = "0"
        return srv, env

    def _run_agent(self, env, prompt):
        p = subprocess.run([sys.executable, ACC, "agent", "run", "--prompt", prompt, "--format", "json"],
                           env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def _tool_text(self, srv):
        msgs = [m for m in srv.requests[-1]["messages"] if m.get("role") == "tool"]
        return str(msgs[-1].get("content") or "")

    def test_request_creates_pending_continue_approval_but_does_not_dispatch(self):
        self.prepare(target="workai", target_args=["--capabilities", "wake",
                                                   "--wake-command", "python -c pass"])
        srv, env = self._start([
            {"tool": ("acc_continue_request", {"handoff": "H-1", "note": "独立 Agent 申请接力"})},
            {"final": "已申请续接，等待用户批准"},
        ])
        data = self._run_agent(env, "把 H-1 接力给 workai")
        self.assertEqual(data["final"], "已申请续接，等待用户批准")
        self.assertEqual(data["tool_calls"], [{"name": "acc_continue_request", "ok": True, "denied": False}])
        tool_text = self._tool_text(srv)
        self.assertIn('"outcome": "created"', tool_text)
        self.assertIn("CT-1", tool_text)

        cts = self.rows("SELECT * FROM continuations")
        self.assertEqual(len(cts), 1)
        self.assertEqual((cts[0]["id"], cts[0]["handoff_id"], cts[0]["to_agent"], cts[0]["mode"],
                          cts[0]["status"]), ("CT-1", "H-1", "workai", "wake_command", "planned"))
        aps = self.rows("SELECT * FROM approvals")
        self.assertEqual(len(aps), 1)
        self.assertEqual(aps[0]["id"], cts[0]["approval_id"])
        self.assertEqual(aps[0]["action"], "takeover.continue")
        self.assertEqual(aps[0]["status"], "pending")
        self.assertEqual(aps[0]["requested_by"], "acc-standalone")
        self.assertIn("独立 Agent 申请接力", aps[0]["note"] or "")
        # 没有被批准/消费，也没有真正派发
        self.assertIsNone(aps[0]["consumed_at"])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM events WHERE type='continuation.started'")[0]["n"], 0)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM events WHERE type LIKE 'approval.approved%'")[0]["n"], 0)

    def test_preview_plan_does_not_write_continuations_or_approvals(self):
        self.prepare(target="workai")  # 无控制通道/无 wake_command → manual
        srv, env = self._start([
            {"tool": ("acc_continue_request", {"handoff": "H-1", "preview": True})},
            {"final": "已预览"},
        ])
        data = self._run_agent(env, "先预览 H-1 的接力计划")
        self.assertEqual(data["final"], "已预览")
        tool_text = self._tool_text(srv)
        self.assertIn('"mode": "manual"', tool_text)
        self.assertIn('"prompt_sha256"', tool_text)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM continuations")[0]["n"], 0)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM approvals")[0]["n"], 0)

    def test_manual_target_returns_manual_required_without_approval(self):
        self.prepare(target="workai")
        srv, env = self._start([
            {"tool": ("acc_continue_request", {"handoff": "H-1"})},
            {"final": "没有自动通道，需要人工桥接"},
        ])
        data = self._run_agent(env, "把 H-1 接力给 workai")
        self.assertEqual(data["final"], "没有自动通道，需要人工桥接")
        tool_text = self._tool_text(srv)
        self.assertIn('"outcome": "manual_required"', tool_text)
        self.assertIn("无可用自动接续通道", tool_text)
        cts = self.rows("SELECT * FROM continuations")
        self.assertEqual(len(cts), 1)
        self.assertEqual((cts[0]["mode"], cts[0]["status"], cts[0]["approval_id"]), ("manual", "manual", None))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM approvals")[0]["n"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)