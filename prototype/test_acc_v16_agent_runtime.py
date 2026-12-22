#!/usr/bin/env python3
"""ACC v1.16 测试：从 minimal-agent-runtime 移植到独立 API Agent 的上下文预算、
LLM 重试与 reasoning 解析、工具参数 JSON Schema 校验。"""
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
sys.path.insert(0, str(HERE))

import acc_agent_context as agent_ctx  # noqa: E402
import acc_agent_schema as agent_schema  # noqa: E402


class ContextBuilderTestCase(unittest.TestCase):
    def test_estimate_tokens_cjk_and_ascii(self):
        self.assertEqual(agent_ctx.estimate_tokens(""), 0)
        self.assertEqual(agent_ctx.estimate_tokens("你好"), 2)
        self.assertEqual(agent_ctx.estimate_tokens("abcdefgh"), 2)

    def test_group_budget_summary_truncate_and_reasoning_strip(self):
        history = [
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "", "reasoning": "旧思考", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "acc_work_list", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "acc_work_list", "content": "W-1 旧结果"},
            {"role": "assistant", "content": "第一答", "reasoning": "旧思考2"},
            {"role": "user", "content": "第二问"},
            {"role": "assistant", "content": "第二答", "reasoning": "新思考"},
        ]
        messages, stats = agent_ctx.build_context(
            "系统提示", history, max_messages=2, max_tokens=3000,
            max_tool_content_chars=10, summary_max_chars=1200)
        self.assertTrue(stats["compressed"])
        self.assertEqual(stats["summarized_turns"], 1)
        self.assertGreaterEqual(stats["dropped_messages"], 3)
        self.assertEqual(messages[0], {"role": "system", "content": "系统提示"})
        self.assertIn("压缩摘要", messages[1]["content"])
        self.assertIn("User: 第一问", messages[1]["content"])
        # 最新一轮完整保留；reasoning 被剥离；原 history 不被修改
        self.assertEqual(messages[-2]["content"], "第二问")
        self.assertEqual(messages[-1]["content"], "第二答")
        self.assertNotIn("reasoning", messages[-1])
        self.assertIn("新思考", history[-1]["reasoning"])

        # 超过 max_messages 时旧轮被摘要掉，不再原样出现
        self.assertFalse(any(m.get("content") == "第一答" for m in messages))

    def test_tool_result_truncation_and_newest_turn_always_kept(self):
        history = [
            {"role": "user", "content": "读大文件"},
            {"role": "tool", "tool_call_id": "c1", "name": "fs_read", "content": "A" * 100},
        ]
        messages, stats = agent_ctx.build_context(
            "sys", history, max_messages=1, max_tokens=1, max_tool_content_chars=12)
        tool_msg = [m for m in messages if m.get("role") == "tool"][0]
        self.assertTrue(tool_msg["content"].endswith("... [truncated]"))
        self.assertEqual(stats["truncated_messages"], 1)
        self.assertIn("读大文件", [m.get("content") for m in messages])
        self.assertEqual(history[1]["content"], "A" * 100)

    def test_env_config_and_invalid_limits(self):
        old = {k: os.environ.get(k) for k in ("ACC_AGENT_MAX_CONTEXT_MESSAGES", "ACC_AGENT_MAX_CONTEXT_TOKENS")}
        try:
            os.environ["ACC_AGENT_MAX_CONTEXT_MESSAGES"] = "7"
            os.environ["ACC_AGENT_MAX_CONTEXT_TOKENS"] = "1234"
            cfg = agent_ctx.config_from_env()
            self.assertEqual(cfg["max_messages"], 7)
            self.assertEqual(cfg["max_tokens"], 1234)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        with self.assertRaises(ValueError):
            agent_ctx.build_context("s", [], max_messages=0)
        with self.assertRaises(ValueError):
            agent_ctx.build_context("s", [], max_tokens=0)


class ToolSchemaTestCase(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1},
            "mode": {"type": "string", "enum": ["ro", "rw"]},
            "count": {"type": "integer", "minimum": 1, "maximum": 5},
            "argv": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            "nested": {"type": "object", "properties": {"x": {"type": "boolean"}},
                       "required": ["x"], "additionalProperties": False},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    def test_valid_arguments_pass(self):
        agent_schema.validate_arguments(self.SCHEMA, {
            "path": "a.txt", "mode": "ro", "count": 3, "argv": ["git", "status"],
            "nested": {"x": True}})

    def test_invalid_arguments_raise_value_error(self):
        cases = [
            {},
            {"path": "a", "extra": 1},
            {"path": 123},
            {"path": ""},
            {"path": "a", "mode": "x"},
            {"path": "a", "count": 0},
            {"path": "a", "count": 6},
            {"path": "a", "count": 2.5},
            {"path": "a", "argv": []},
            {"path": "a", "argv": [1]},
            {"path": "a", "nested": {}},
            {"path": "a", "nested": {"x": "yes"}},
        ]
        for case in cases:
            with self.assertRaises(ValueError, msg=str(case)):
                agent_schema.validate_arguments(self.SCHEMA, case)


class _HarnessHandler(BaseHTTPRequestHandler):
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
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        srv.requests.append(body)
        idx = srv.counter
        srv.counter += 1
        step = srv.script[min(idx, len(srv.script) - 1)]
        if step.get("status"):
            self._send(step["status"], {"error": {"message": "rate limited"}})
            return
        if "tool" in step:
            name, args = step["tool"]
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"call_{idx + 1}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }]}
        else:
            message = {"role": "assistant", "content": step.get("final", "")}
        if step.get("reasoning"):
            message["reasoning_content"] = step["reasoning"]
        self._send(200, {
            "id": "chatcmpl-test", "object": "chat.completion",
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if "tool" in step else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        })


class AgentRuntimePortTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "acc.db"
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        (self.ws / "big.txt").write_text("X" * 500, encoding="utf-8")
        self.env = os.environ.copy()
        for key in list(self.env.keys()):
            if key.startswith("ACC_API_") or key.startswith("ACC_LLM_") or key.startswith("ACC_AGENT_MAX") or key.startswith("ACC_AGENT_SUMMARY"):
                self.env.pop(key, None)
        self.env["ACC_DB"] = str(self.db)
        self.env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"
        self.env["ACC_EXECUTOR_AUTOSPAWN"] = "0"
        self.env["ACC_LLM_RETRY_BACKOFF"] = "0"
        self.env["ACC_LLM_MAX_RETRIES"] = "2"

    def tearDown(self):
        self.tmp.cleanup()

    def _start(self, script):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _HarnessHandler)
        srv.script = script
        srv.requests = []
        srv.counter = 0
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1"

    def _env(self, base):
        env = self.env.copy()
        env["ACC_API_BASE_URL"] = base
        env["ACC_API_KEY"] = "sk-test-port-123456"
        env["ACC_API_MODEL"] = "fake-model"
        return env

    def _run(self, env, *args):
        return subprocess.run([sys.executable, ACC, "agent", "run", *args], env=env,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_transient_429_is_retried_then_succeeds(self):
        srv, base = self._start([
            {"status": 429},
            {"final": "重试后成功"},
        ])
        p = self._run(self._env(base), "--prompt", "你好", "--format", "json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["status"], "completed")
        self.assertEqual(data["final"], "重试后成功")
        self.assertEqual(len(srv.requests), 2)
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute("SELECT status, http_status FROM model_calls WHERE run_id=? ORDER BY rowid",
                                (data["run_id"],)).fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [("ok", 200)])

    def test_reasoning_stored_in_transcript_but_not_resent(self):
        srv, base = self._start([
            {"tool": ("acc_work_list", {}), "reasoning": "先列工作项"},
            {"final": "完成", "reasoning": "收尾思考"},
        ])
        p = self._run(self._env(base), "--prompt", "列一下工作项", "--format", "json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(len(srv.requests), 2)
        second_messages = srv.requests[1]["messages"]
        for msg in second_messages:
            self.assertNotIn("reasoning", msg)
            self.assertNotIn("reasoning_content", msg)
        conn = sqlite3.connect(self.db)
        try:
            transcript = conn.execute("SELECT transcript FROM agent_runs WHERE id=?",
                                      (data["run_id"],)).fetchone()[0]
        finally:
            conn.close()
        self.assertIn("先列工作项", transcript)
        self.assertIn("收尾思考", transcript)

    def test_tool_result_truncated_for_model_but_full_in_transcript(self):
        self.env["ACC_AGENT_MAX_TOOL_RESULT_CHARS"] = "50"
        srv, base = self._start([
            {"tool": ("fs_read", {"path": "big.txt", "max_lines": 10})},
            {"final": "读完了"},
        ])
        p = self._run(self._env(base), "--prompt", "读 big.txt", "--workspace", str(self.ws),
                      "--format", "json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = json.loads(p.stdout)
        second_messages = srv.requests[1]["messages"]
        tool_msgs = [m for m in second_messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertTrue(tool_msgs[0]["content"].endswith("... [truncated]"))
        self.assertLessEqual(len(tool_msgs[0]["content"]), 50 + len("... [truncated]"))
        conn = sqlite3.connect(self.db)
        try:
            transcript = conn.execute("SELECT transcript FROM agent_runs WHERE id=?",
                                      (data["run_id"],)).fetchone()[0]
        finally:
            conn.close()
        self.assertIn("X" * 500, transcript)

    def test_invalid_tool_arguments_reported_to_model_and_loop_continues(self):
        srv, base = self._start([
            {"tool": ("fs_read", {"path": 123})},
            {"final": "参数错误已收到"},
        ])
        p = self._run(self._env(base), "--prompt", "读文件", "--workspace", str(self.ws),
                      "--format", "json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["status"], "completed")
        self.assertEqual(data["final"], "参数错误已收到")
        self.assertEqual(data["tool_calls"], [{"name": "fs_read", "ok": False, "denied": False}])
        tool_msgs = [m for m in srv.requests[1]["messages"] if m.get("role") == "tool"]
        self.assertIn("工具参数校验失败", tool_msgs[0]["content"])
        self.assertIn("must be of type string", tool_msgs[0]["content"])


if __name__ == "__main__":
    unittest.main(verbosity=2)