#!/usr/bin/env python3
"""ACC v1.22 ACP 授权门禁（consent_grants）与 control.acp job 队列测试。

用脚本化假 ACP Agent 验证：
- 默认必须有匹配的 control.acp 授权才能跑，否则 grant_denied 且不 spawn Agent；
- 授权按工作区匹配、max_runs 扣减；
- 授权的 allowed_paths / denied_paths 下沉为逐工具调用的路径边界（edit/read/terminal）；
- 无路径的 edit 在路径受限时拒绝；--no-grant 显式绕过只用于调试；
- jobs：control.acp 提交 → run → processed；缺授权失败 → retry → 成功。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc as kernel  # noqa: E402
import acc_control  # noqa: E402
import acc_grants  # noqa: E402
import acc_jobs  # noqa: E402

ACC = str(HERE / "acc.py")

FAKE_ACP_SCOPE = r'''import json, sys

if "--version" in sys.argv:
    print("1.5.0"); sys.exit(0)

def send(o):
    sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n"); sys.stdout.flush()

def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)

def call(method, params, rid):
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    while True:
        msg = read()
        if msg.get("id") == rid:
            return msg

def ask(tool_call):
    perm = call("session/request_permission", {
        "sessionId": "fake_scope_1",
        "toolCall": tool_call,
        "options": [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]}, "p1")
    outcome = (perm.get("result") or {}).get("outcome") or {}
    return outcome.get("optionId") == "allow-once"

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method"); rid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1, "agentInfo": {"name": "fake-scope", "version": "0.0.1"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "fake_scope_1"}})
    elif method == "session/close":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "session/prompt":
        text = msg["params"]["prompt"][0]["text"]
        mode, _, arg = text.partition(":")
        reply = "unknown"
        if mode == "write":
            if ask({"toolCallId": "c1", "title": "write_file " + arg, "kind": "edit",
                    "rawInput": {"path": arg, "content": "written"}}):
                w = call("fs/write_text_file", {"sessionId": "fake_scope_1", "path": arg,
                                                 "content": "written"}, "w1")
                reply = ("write_error:" + w["error"]["message"]) if "error" in w else "wrote"
            else:
                reply = "denied"
        elif mode == "read":
            if ask({"toolCallId": "c2", "title": "read_file " + arg, "kind": "read",
                    "rawInput": {"path": arg}}):
                r = call("fs/read_text_file", {"sessionId": "fake_scope_1", "path": arg}, "r1")
                reply = ("read_error:" + r["error"]["message"]) if "error" in r else r["result"]["content"]
            else:
                reply = "denied"
        elif mode == "nopath":
            reply = "allowed" if ask({"toolCallId": "c3", "title": "edit", "kind": "edit",
                                      "rawInput": {"content": "x"}}) else "denied"
        elif mode == "exec":
            if ask({"toolCallId": "c4", "title": "bash print", "kind": "execute",
                    "rawInput": {"command": "print"}}):
                tc = call("terminal/create", {"sessionId": "fake_scope_1", "command": sys.executable,
                                              "args": ["-c", "print('EXEC_OK')"], "cwd": arg}, "t1")
                if "error" in tc:
                    reply = "terminal_error:" + tc["error"]["message"]
                else:
                    tid = tc["result"]["terminalId"]
                    call("terminal/wait_for_exit", {"terminalId": tid}, "t2")
                    out = call("terminal/output", {"terminalId": tid}, "t3")
                    reply = out["result"]["output"].strip()
                    call("terminal/release", {"terminalId": tid}, "t4")
            else:
                reply = "denied"
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "fake_scope_1",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}}}})
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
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


class AcpGrantCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.root / "acc.db")
        self.cli = _make_cli(self.root, "fake_acp_scope", FAKE_ACP_SCOPE)
        self.channel = {"agent_id": "workbuddy-ai", "transport": "acp", "env": {},
                        "acp_argv": [self.cli, "acp", "--site", "workbuddy-ai"]}
        self.ws = self.root / "ws"
        (self.ws / "allowed").mkdir(parents=True)
        (self.ws / "secret").mkdir(parents=True)
        (self.ws / "secret" / "s.txt").write_text("top-secret", encoding="utf-8")
        self.conn = kernel.connect()

    def tearDown(self):
        self.conn.close()
        if self.old_db is None:
            os.environ.pop("ACC_DB", None)
        else:
            os.environ["ACC_DB"] = self.old_db
        self.tmp.cleanup()

    def add_grant(self, **kw):
        kw.setdefault("workspace", str(self.ws))
        return acc_grants.add_grant(self.conn, "workbuddy-ai", "control.acp", **kw)

    def run_acp(self, prompt, allow=("read", "edit"), **kw):
        kw.setdefault("conn", self.conn)
        kw.setdefault("cwd", str(self.ws))
        return acc_control.run_acp(self.channel, prompt=prompt, allow=allow, timeout=60, **kw)

    def test_no_grant_denied_without_spawning(self):
        res = self.run_acp("write:allowed/a.txt")
        self.assertFalse(res["ok"])
        self.assertEqual(res["failure_reason"], "grant_denied")
        self.assertIn("acc grant add", res["detail"])
        self.assertIsNone(res["grant"])
        self.assertIsNone(res["session_id"])
        self.assertEqual(res["duration_ms"], 0)

    def test_workspace_mismatch_denied(self):
        other = self.root / "other"
        other.mkdir()
        self.add_grant(workspace=str(other))
        res = self.run_acp("write:allowed/a.txt")
        self.assertEqual(res["failure_reason"], "grant_denied")
        self.assertIn("workspace_mismatch", res["detail"])

    def test_grant_allows_and_consumes_once(self):
        g = self.add_grant(max_runs=1)
        res = self.run_acp(f"write:{self.ws / 'allowed' / 'a.txt'}", allow=("read", "edit"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], "wrote")
        self.assertEqual((self.ws / "allowed" / "a.txt").read_text(encoding="utf-8"), "written")
        self.assertEqual(res["grant"]["id"], g["id"])
        self.assertEqual(res["grant"]["remaining_runs"], 0)
        again = self.run_acp(f"write:{self.ws / 'allowed' / 'b.txt'}", allow=("read", "edit"))
        self.assertEqual(again["failure_reason"], "grant_denied")
        self.assertIn("runs_exhausted", again["detail"])

    def test_allowed_paths_blocks_write_outside(self):
        self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        target = self.ws / "secret" / "x.txt"
        res = self.run_acp(f"write:{target}", allow=("read", "edit"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], "denied")
        self.assertFalse(target.exists())
        perm = res["permissions"][0]
        self.assertFalse(perm["allowed"])
        self.assertEqual(perm["reason"], "path_not_allowed")
        self.assertEqual(perm["path"], str(target))
        self.assertTrue(any(e.get("what") == "permission:edit" for e in res["scope_denials"]))

    def test_allowed_paths_blocks_read_outside(self):
        self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        res = self.run_acp(f"read:{self.ws / 'secret' / 's.txt'}", allow=("read",))
        self.assertEqual(res["text"], "denied")
        self.assertEqual(res["permissions"][0]["reason"], "path_not_allowed")

    def test_denied_paths_blocks_read_inside_allowed(self):
        self.add_grant(allowed_paths=[str(self.ws)], denied_paths=[str(self.ws / "secret")])
        res = self.run_acp(f"read:{self.ws / 'secret' / 's.txt'}", allow=("read",))
        self.assertEqual(res["text"], "denied")
        self.assertEqual(res["permissions"][0]["reason"], "path_denied")

    def test_inside_allowed_path_writes_file(self):
        self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        target = self.ws / "allowed" / "ok.txt"
        res = self.run_acp(f"write:{target}", allow=("read", "edit"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], "wrote")
        self.assertEqual(target.read_text(encoding="utf-8"), "written")
        self.assertTrue(res["permissions"][0]["allowed"])

    def test_edit_without_path_rejected_when_paths_restricted(self):
        self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        res = self.run_acp("nopath", allow=("read", "edit"))
        self.assertEqual(res["text"], "denied")
        self.assertEqual(res["permissions"][0]["reason"], "path_required")

    def test_execute_terminal_cwd_outside_allowed_denied(self):
        self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        res = self.run_acp(f"exec:{self.ws / 'secret'}", allow=("read", "execute"))
        self.assertTrue(res["ok"], res)
        self.assertIn("terminal_error:", res["text"])
        self.assertIn("授权边界拒绝终端执行", res["text"])
        self.assertTrue(any(d.get("what") == "terminal" and d.get("reason") == "path_not_allowed"
                            for d in res["scope_denials"]))

    def test_execute_terminal_cwd_inside_allowed_runs(self):
        self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        res = self.run_acp(f"exec:{self.ws / 'allowed'}", allow=("read", "execute"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], "EXEC_OK")

    def test_bypass_flag_records_bypass(self):
        res = self.run_acp(f"write:{self.ws / 'allowed' / 'b.txt'}", allow=("read", "edit"),
                           require_grant=False)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["grant_bypassed"])
        self.assertIsNone(res["grant"])

    def test_dry_run_previews_without_consuming(self):
        g = self.add_grant(max_runs=2)
        preview = self.run_acp("write:allowed/a.txt", dry_run=True)
        self.assertIsNone(preview["failure_reason"])
        self.assertEqual(preview["grant"]["id"], g["id"])
        self.assertEqual(preview["grant"]["used_runs"], 0)
        self.assertFalse(preview["ok"])
        fresh = acc_grants.get_grant(self.conn, g["id"])
        self.assertEqual(fresh["used_runs"], 0)
        # 没有授权时 dry-run 直接给出将被拒绝的原因
        no_grant = acc_control.run_acp(self.channel, prompt="x", allow=("read",), timeout=30,
                                       cwd=str(self.root / "other"), dry_run=True, conn=self.conn)
        self.assertEqual(no_grant["failure_reason"], "grant_denied")

    def test_grant_action_pattern_covers_acp(self):
        acc_grants.add_grant(self.conn, "workbuddy-ai", "control.*", workspace=str(self.ws))
        res = self.run_acp(f"write:{self.ws / 'allowed' / 'p.txt'}", allow=("read", "edit"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], "wrote")

    def test_default_enforce_paths_unchanged(self):
        g = self.add_grant(allowed_paths=[str(self.ws / "allowed")])
        # 默认行为：cwd 不在 allowed_paths 内时 check_grant 仍拒绝（enforce_paths 默认 True）
        plain = acc_grants.check_grant(self.conn, "workbuddy-ai", "control.acp",
                                       workspace=str(self.ws), path=str(self.ws), consume=False)
        self.assertFalse(plain["allowed"])
        self.assertEqual(plain["rejections"][0]["reason"], "path_not_allowed")
        gated = acc_control.check_acp_grant(self.conn, "workbuddy-ai", str(self.ws), consume=False)
        self.assertTrue(gated["allowed"])
        self.assertEqual(gated["grant"]["id"], g["id"])


class AcpJobsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.old_env = {k: os.environ.get(k) for k in ("ACC_DB", "ACC_WORKBUDDY_AI_CLI")}
        os.environ["ACC_DB"] = str(self.root / "acc.db")
        self.cli = _make_cli(self.root, "workbuddy", FAKE_ACP_SCOPE)
        os.environ["ACC_WORKBUDDY_AI_CLI"] = self.cli
        self.ws = self.root / "ws"
        (self.ws / "allowed").mkdir(parents=True)
        self.conn = kernel.connect()

    def tearDown(self):
        self.conn.close()
        for key, val in self.old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self.tmp.cleanup()

    def submit(self, prompt, **payload):
        payload.setdefault("cwd", str(self.ws))
        payload.setdefault("allow", ["read", "edit"])
        payload.setdefault("timeout", 60)
        payload["agent"] = payload.get("agent") or "workbuddy-ai"
        payload["prompt"] = prompt
        return acc_jobs.submit_job(self.conn, "workbuddy-ai", "control.acp", payload)

    def test_job_processed_with_grant(self):
        acc_grants.add_grant(self.conn, "workbuddy-ai", "control.acp", workspace=str(self.ws), max_runs=1)
        job = self.submit(f"write:{self.ws / 'allowed' / 'job.txt'}")
        done = acc_jobs.run_job(self.conn, job["id"])
        self.assertEqual(done["state"], "processed", done)
        self.assertTrue(done["result"]["ok"])
        self.assertEqual(done["result"]["text"], "wrote")
        self.assertEqual((self.ws / "allowed" / "job.txt").read_text(encoding="utf-8"), "written")
        self.assertEqual(done["result"]["grant"]["remaining_runs"], 0)

    def test_job_fails_without_grant_then_retry_succeeds(self):
        job = self.submit(f"write:{self.ws / 'allowed' / 'retry.txt'}")
        failed = acc_jobs.run_job(self.conn, job["id"])
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["result"]["failure_reason"], "grant_denied")
        self.assertIn("grant_denied", failed["error"])
        self.assertFalse((self.ws / "allowed" / "retry.txt").exists())
        acc_grants.add_grant(self.conn, "workbuddy-ai", "control.acp", workspace=str(self.ws))
        acc_jobs.retry_job(self.conn, job["id"])
        done = acc_jobs.run_job(self.conn, job["id"])
        self.assertEqual(done["state"], "processed", done)
        self.assertTrue((self.ws / "allowed" / "retry.txt").exists())

    def test_job_enqueued_by_cli_and_run(self):
        acc_grants.add_grant(self.conn, "workbuddy-ai", "control.acp", workspace=str(self.ws))
        env = os.environ.copy()
        p = subprocess.run(
            [sys.executable, ACC, "control", "acp", "--agent", "workbuddy-ai", "--enqueue",
             "--prompt", f"write:{self.ws / 'allowed' / 'cli.txt'}", "--cwd", str(self.ws),
             "--allow", "read,edit", "--timeout", "60", "--format", "json"],
            env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        job = json.loads(p.stdout)
        self.assertEqual(job["kind"], "control.acp")
        self.assertEqual(job["state"], "queued")
        p2 = subprocess.run([sys.executable, ACC, "job", "run", job["id"], "--format", "json"],
                            env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        done = json.loads(p2.stdout)["job"]
        self.assertEqual(done["state"], "processed", done)
        self.assertTrue((self.ws / "allowed" / "cli.txt").exists())

    def test_unsupported_kind_still_fails(self):
        job = acc_jobs.submit_job(self.conn, "workbuddy-ai", "something.else", {"prompt": "x"})
        done = acc_jobs.run_job(self.conn, job["id"])
        self.assertEqual(done["state"], "failed")
        self.assertIn("unsupported job kind", done["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)