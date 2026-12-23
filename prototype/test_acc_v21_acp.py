#!/usr/bin/env python3
"""ACC v1.21 ACP 客户端测试：用合成 ACP Agent 验证协议与授权边界，不联网、不调用真实模型。

覆盖：
- initialize / session/new / session/prompt 三段握手，文本事件汇总；
- session/request_permission 的放行与拒绝（allow 名单决定 execute 能不能落地）；
- terminal/* 由 ACC 托管执行并回传输出；
- workbuddy-ai 的外部 CLI 规格：argv 里的 --site workbuddy-ai 与 ACP 入口拼装。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc_acp  # noqa: E402
import acc_control  # noqa: E402

FAKE_ACP = r'''import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1,
            "agentInfo": {"name": "fake-acp", "title": "Fake ACP Agent", "version": "0.0.1"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "fake_sess_1"}})
    elif method == "session/load":
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": msg["params"]["sessionId"]}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "fake_sess_1",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "tool:"}}}})
        send({"jsonrpc": "2.0", "id": "w-perm", "method": "session/request_permission", "params": {
            "sessionId": "fake_sess_1",
            "toolCall": {"toolCallId": "call_1", "title": "bash echo hi", "kind": "execute"},
            "options": [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                        {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]}})
        perm = read()
        outcome = perm.get("result", {}).get("outcome") or {}
        allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow-once"
        text = "denied"
        if allowed:
            send({"jsonrpc": "2.0", "id": "w-t1", "method": "terminal/create", "params": {
                "sessionId": "fake_sess_1", "command": sys.executable,
                "args": ["-c", "print('hi-from-terminal')"], "cwd": "."}})
            tid = read()["result"]["terminalId"]
            send({"jsonrpc": "2.0", "id": "w-t2", "method": "terminal/wait_for_exit",
                  "params": {"terminalId": tid}})
            code = read()["result"].get("exitCode")
            send({"jsonrpc": "2.0", "id": "w-t3", "method": "terminal/output",
                  "params": {"terminalId": tid}})
            text = read()["result"]["output"].strip() + "|exit=" + str(code)
            send({"jsonrpc": "2.0", "id": "w-t4", "method": "terminal/release",
                  "params": {"terminalId": tid}})
            read()
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "fake_sess_1",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
    elif method == "session/close":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
'''

FAKE_CLI = r'''import json, sys
args = sys.argv[1:]
if "--version" in args:
    print("1.5.0"); sys.exit(0)
print(json.dumps({"text": "pong"})); sys.exit(0)
'''


def _make_cli(root: Path, name: str, body: str) -> str:
    script = root / f"{name}.py"
    script.write_text(body, encoding="utf-8")
    if sys.platform == "win32":
        wrapper = root / f"{name}.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = root / name
        wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)
    return str(wrapper)


class AcpClientCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.acp = _make_cli(self.root, "fake_acp", FAKE_ACP)

    def tearDown(self):
        self.tmp.cleanup()

    def test_handshake_reports_agent_info(self):
        out = acc_acp.acp_available([self.acp], timeout=30)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["agentInfo"]["name"], "fake-acp")
        self.assertEqual(out["protocolVersion"], 1)

    def test_execute_denied_when_not_allowed(self):
        res = acc_acp.run_turn([self.acp], "跑个命令", cwd=str(self.root),
                               allow=("read", "search"), timeout=60)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["session_id"], "fake_sess_1")
        self.assertEqual(res["stop_reason"], "end_turn")
        self.assertIn("denied", res["text"])
        self.assertEqual(len(res["permissions"]), 1)
        self.assertFalse(res["permissions"][0]["allowed"])
        self.assertEqual(res["permissions"][0]["option_id"], "reject-once")

    def test_execute_allowed_runs_terminal(self):
        res = acc_acp.run_turn([self.acp], "跑个命令", cwd=str(self.root),
                               allow=("read", "search", "execute"), timeout=60)
        self.assertTrue(res["ok"], res)
        self.assertIn("hi-from-terminal", res["text"])
        self.assertIn("exit=0", res["text"])
        self.assertTrue(res["permissions"][0]["allowed"])
        self.assertTrue(any(e.get("kind") == "terminal_create" for e in res["events"]))

    def test_resume_uses_session_load(self):
        res = acc_acp.run_turn([self.acp], "继续", cwd=str(self.root), session_id="fake_sess_1",
                               resume=True, allow=("read",), timeout=60)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["session_id"], "fake_sess_1")

    def test_missing_agent_binary_fails_cleanly(self):
        res = acc_acp.run_turn([str(self.root / "no-such-agent")], "hi", cwd=str(self.root),
                               allow=("read",), timeout=20)
        self.assertFalse(res["ok"])
        self.assertEqual(res["failure_reason"], "acp_error")


class WorkbuddyAiSpecCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.cli = _make_cli(self.root, "workbuddy", FAKE_CLI)

    def tearDown(self):
        self.tmp.cleanup()

    def test_external_spec_argv_carries_site(self):
        with mock.patch.dict(os.environ, {"ACC_WORKBUDDY_AI_CLI": self.cli}):
            channel = acc_control.resolve_channel("workbuddy-ai", probe=True)
        self.assertEqual(channel["entry_kind"], "external-cli")
        self.assertEqual(channel["version"], "1.5.0")
        self.assertNotIn("CODEBUDDY_AUTH_FILE_PATH", channel["env"])
        argv = acc_control.plan_command(channel, prompt="ping", cwd=str(self.root))
        self.assertEqual(argv[0], self.cli)
        self.assertIn("--site", argv)
        self.assertIn("workbuddy-ai", argv)
        self.assertIn("-p", argv)
        self.assertIn("--json", argv)
        self.assertEqual(argv[-1], "ping")

    def test_acp_argv_uses_site_prefix(self):
        with mock.patch.dict(os.environ, {"ACC_WORKBUDDY_AI_CLI": self.cli}):
            channel = acc_control.resolve_channel("workbuddy-ai", probe=False)
        argv = acc_control.acp_argv(channel)
        self.assertEqual(argv, [self.cli, "acp", "--site", "workbuddy-ai"])

    def test_parse_allow_rejects_unknown_kind(self):
        with self.assertRaises(ValueError):
            acc_control.parse_allow("read,superuser")
        self.assertEqual(acc_control.parse_allow("read,edit"), ("read", "edit"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

