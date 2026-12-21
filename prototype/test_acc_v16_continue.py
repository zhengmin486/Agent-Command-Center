#!/usr/bin/env python3
"""ACC v1.6 接管接续派发（P0-2）测试：标准库 unittest + 临时 SQLite。"""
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
from unittest import mock

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


class ContinueTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        self.env["PYTHONIOENCODING"] = "utf-8"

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

    def prepare(self, target="workai", target_args=None, target_ref=None):
        self.run_acc("agent", "add", "--id", "src", "--name", "Source")
        args = ["agent", "add", "--id", target, "--name", target.title(), "--role", "both"]
        args += list(target_args or [])
        self.run_acc(*args)
        self.run_acc("work", "create", "--title", "受控续接测试", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "src", "--title", "src-1", "--ref", "src-1")
        sess_args = ["session", "register", "--agent", target, "--title", f"{target} 接手会话"]
        if target_ref:
            sess_args += ["--ref", target_ref]
        self.run_acc(*sess_args)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "process_exit", "--detail", "测试夹具模拟失效")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1",
                     "--to-agent", target, "--verify-cmd", "python -m json.tool final.json")

    def request_takeover(self, *extra):
        out = self.run_acc("takeover", "request", "--handoff", "H-1", *extra)
        ids = list(dict.fromkeys(re.findall(r"(AP-\d+)", out)))
        self.assertTrue(ids, msg=f"未在输出中找到审批 ID：\n{out}")
        return ids, out

    def approve_via_chat(self, ap_id):
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.run_acc("approval", "ask", "--id", ap_id)
        self.run_acc("approval", "reply", "--id", ap_id, "--reply", "批准",
                     "--fingerprint", ap["fingerprint"])
        return self.rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]

    def make_wake_bridge(self, out_path: Path):
        script = self.root / "wake_bridge.py"
        script.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "pf = os.environ.get('ACC_PROMPT_FILE', '')\n"
            "prompt = Path(pf).read_text(encoding='utf-8') if pf and Path(pf).exists() else ''\n"
            "Path(sys.argv[1]).write_text(json.dumps({\n"
            "  'continuation': os.environ.get('ACC_CONTINUATION_ID'),\n"
            "  'handoff': os.environ.get('ACC_HANDOFF_ID'),\n"
            "  'work': os.environ.get('ACC_WORK_ID'),\n"
            "  'attempt': os.environ.get('ACC_ATTEMPT_ID'),\n"
            "  'agent': os.environ.get('ACC_TO_AGENT'),\n"
            "  'session': os.environ.get('ACC_SESSION_ID'),\n"
            "  'prompt_file_existed': bool(pf) and Path(pf).exists(),\n"
            "  'prompt': prompt,\n"
            "}, ensure_ascii=False), encoding='utf-8')\n"
            "print('WAKE_BRIDGE_OK')\n",
            encoding="utf-8",
        )
        return f'"{sys.executable}" "{script}" "{out_path}"'

    # 1. 没有控制通道也没有 wake_command：只登记 manual，不建审批、不假装派发。
    def test_manual_plan_registers_manual_without_approval(self):
        self.prepare()
        plan = json.loads(self.run_acc("continue", "plan", "--handoff", "H-1", "--format", "json"))
        self.assertEqual(plan["mode"], "manual")
        self.assertIn("无可用自动接续通道", plan["gate"])
        self.assertEqual(len(plan["prompt_sha256"]), 64)

        out = self.run_acc("continue", "request", "--handoff", "H-1")
        self.assertIn("没有自动派发通道", out)
        self.assertIn("人工桥接", out)
        cts = self.rows("SELECT * FROM continuations")
        self.assertEqual(len(cts), 1)
        ct = cts[0]
        self.assertEqual((ct["mode"], ct["status"]), ("manual", "manual"))
        self.assertIsNone(ct["approval_id"])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM approvals")[0]["n"], 0)
        self.assertIn("接管接续", ct["prompt"])
        self.assertIn("交接包 H-1", ct["prompt"])

        # 重复 request 复用 manual 记录，不堆叠。
        again = self.run_acc("continue", "request", "--handoff", "H-1")
        self.assertIn("CT-1", again)
        self.assertEqual(len(self.rows("SELECT * FROM continuations")), 1)

        # 手动接管交付后，清扫不会派发 manual，也不报错。
        ids, _ = self.request_takeover()
        self.approve_via_chat(ids[0])
        self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ids[0])
        sweep = json.loads(self.run_acc("continue", "sweep", "--format", "json"))
        self.assertEqual((sweep["considered"], sweep["dispatched"], sweep["skipped"]), (0, 0, 0))
        shown = self.run_acc("continue", "show", "--id", "CT-1")
        self.assertIn("人工桥接", shown)

    # 2. wake_command 端到端：with-continue 两个审批 → 聊天批准 → apply --continue-approval 真正触发脚本。
    def test_wake_command_apply_with_continue_end_to_end(self):
        out_path = self.root / "bridge_receipt.json"
        cmd = self.make_wake_bridge(out_path)
        self.prepare(target="workai", target_args=["--capabilities", "wake", "--wake-command", cmd])
        plan = json.loads(self.run_acc("continue", "plan", "--handoff", "H-1", "--format", "json"))
        self.assertEqual(plan["mode"], "wake_command")

        ids, out = self.request_takeover("--with-continue")
        self.assertEqual(len(ids), 2, msg=out)
        tak_ap, cont_ap = ids[0], ids[1]
        aps = {a["id"]: a for a in self.rows("SELECT * FROM approvals")}
        self.assertEqual(aps[tak_ap]["action"], "takeover.execute")
        self.assertEqual(aps[cont_ap]["action"], "takeover.continue")
        self.assertEqual(aps[cont_ap]["status"], "pending")
        payload = json.loads(aps[cont_ap]["payload"])
        self.assertEqual(payload["handoff"], "H-1")
        self.assertEqual(len(payload["handoff_payload_sha256"]), 64)
        self.assertEqual(len(payload["prompt_sha256"]), 64)
        ct = self.rows("SELECT * FROM continuations WHERE id='CT-1'")[0]
        self.assertEqual((ct["mode"], ct["status"], ct["approval_id"]), ("wake_command", "planned", cont_ap))

        self.approve_via_chat(tak_ap)
        self.approve_via_chat(cont_ap)
        applied = self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", tak_ap,
                               "--continue-approval", cont_ap)
        self.assertIn("接管已执行", applied)
        self.assertIn("续接已派发 CT-1", applied)
        self.assertIn("[succeeded]", applied)

        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(data["continuation"], "CT-1")
        self.assertEqual(data["handoff"], "H-1")
        self.assertEqual(data["work"], "W-1")
        self.assertEqual(data["attempt"], "A-2")
        self.assertEqual(data["agent"], "workai")
        self.assertEqual(data["session"], "S-2")
        self.assertTrue(data["prompt_file_existed"])
        self.assertIn("接管接续", data["prompt"])
        self.assertIn("交接包 H-1", data["prompt"])
        self.assertIn("受控续接测试", data["prompt"])

        ct = self.rows("SELECT * FROM continuations WHERE id='CT-1'")[0]
        self.assertEqual(ct["status"], "succeeded")
        self.assertTrue(ct["attempt_id"] == "A-2" and ct["session_id"] == "S-2")
        receipt = json.loads(ct["receipt"])
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["kind"], "wake_command")
        self.assertEqual(receipt["exit_code"], 0)
        self.assertIn("WAKE_BRIDGE_OK", ct["output"])
        ap = self.rows("SELECT * FROM approvals WHERE id=?", (cont_ap,))[0]
        self.assertIsNotNone(ap["consumed_at"])
        self.assertEqual(ap["consumed_by"], "continue:CT-1")

        event_types = [e["type"] for e in self.rows("SELECT type FROM events ORDER BY seq")]
        for ev in ("takeover.applied", "continuation.requested", "continuation.started",
                   "continuation.succeeded"):
            self.assertIn(ev, event_types)
        succ_ev = [e for e in self.rows("SELECT payload FROM events WHERE type='continuation.succeeded'")][-1]
        self.assertEqual(json.loads(succ_ev["payload"])["receipt"]["kind"], "wake_command")

        # 审批一次性：再次 apply --continue-approval 失败；sweep 不再重复触发。
        out_path.unlink()
        again = self.run_acc("continue", "request", "--handoff", "H-1")
        self.assertNotIn("CT-2", again)  # 已交付且已有 succeeded 计划时复用/不新建
        sweep = json.loads(self.run_acc("takeover", "sweep", "--format", "json"))
        self.assertEqual(sweep["continuations"]["considered"], 0)
        self.assertFalse(out_path.exists())

    # 3. 已批准续接尚未交付时不会被消费；提示词被篡改时拒绝派发；修复后可 sweep 成功。
    def test_sweep_waits_for_delivery_and_rejects_tampered_prompt(self):
        out_path = self.root / "bridge2.json"
        cmd = self.make_wake_bridge(out_path)
        self.prepare(target="workai", target_args=["--capabilities", "wake", "--wake-command", cmd])
        ids, _ = self.request_takeover("--with-continue")
        tak_ap, cont_ap = ids[0], ids[1]
        self.approve_via_chat(tak_ap)
        self.approve_via_chat(cont_ap)

        # 交接包还未 delivered：跳过、不消费审批。
        early = json.loads(self.run_acc("continue", "sweep", "--format", "json"))
        self.assertEqual((early["considered"], early["dispatched"], early["skipped"]), (1, 0, 1))
        self.assertIn("尚未交付", early["details"][0]["reason"])
        self.assertEqual(self.rows("SELECT status FROM continuations WHERE id='CT-1'")[0]["status"], "planned")
        self.assertIsNone(self.rows("SELECT consumed_at FROM approvals WHERE id=?", (cont_ap,))[0]["consumed_at"])

        self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", tak_ap)
        # 篡改提示词 → 哈希不一致，拒绝派发且不消费审批。
        original_prompt = self.rows("SELECT prompt FROM continuations WHERE id='CT-1'")[0]["prompt"]
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE continuations SET prompt='tampered' WHERE id='CT-1'")
        conn.commit()
        conn.close()
        bad = json.loads(self.run_acc("continue", "sweep", "--format", "json"))
        self.assertEqual(bad["skipped"], 1)
        self.assertIn("哈希不一致", bad["details"][0]["reason"])
        self.assertIsNone(self.rows("SELECT consumed_at FROM approvals WHERE id=?", (cont_ap,))[0]["consumed_at"])
        self.assertEqual(self.rows("SELECT status FROM continuations WHERE id='CT-1'")[0]["status"], "planned")

        # 恢复原提示词后 sweep 成功。
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE continuations SET prompt=? WHERE id='CT-1'", (original_prompt,))
        conn.commit()
        conn.close()
        ok = json.loads(self.run_acc("continue", "sweep", "--format", "json"))
        self.assertEqual((ok["considered"], ok["dispatched"], ok["succeeded"]), (1, 1, 1))
        self.assertTrue(out_path.exists())
        self.assertEqual(self.rows("SELECT status FROM continuations WHERE id='CT-1'")[0]["status"], "succeeded")

    # 4. 过期审批跳过且不消费；请求时目标配额不可用会拒绝创建。
    def test_expired_approval_is_skipped_and_quota_blocks_request(self):
        out_path = self.root / "bridge3.json"
        cmd = self.make_wake_bridge(out_path)
        self.prepare(target="workai", target_args=["--capabilities", "wake", "--wake-command", cmd])
        self.run_acc("agent", "quota", "--id", "workai", "--state", "exhausted")
        denied = self.run_acc("continue", "request", "--handoff", "H-1", expect=1)
        self.assertIn("quota_state=exhausted", denied)
        self.assertEqual(len(self.rows("SELECT * FROM continuations")), 0)

        self.run_acc("agent", "quota", "--id", "workai", "--state", "available")
        ids, _ = self.request_takeover("--with-continue")
        tak_ap, cont_ap = ids[0], ids[1]
        self.approve_via_chat(tak_ap)
        self.approve_via_chat(cont_ap)
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00Z' WHERE id=?", (cont_ap,))
        conn.commit()
        conn.close()
        self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", tak_ap)
        expired = json.loads(self.run_acc("continue", "sweep", "--format", "json"))
        self.assertEqual(expired["skipped"], 1)
        self.assertIn("已过期", expired["details"][0]["reason"])
        self.assertFalse(out_path.exists())
        self.assertEqual(self.rows("SELECT status FROM continuations WHERE id='CT-1'")[0]["status"], "planned")

    # 5. 控制通道模式（进程内 mock acc_control）：成功回执写回；门禁阻塞写 blocked + manual_bridge。
    def test_control_mode_success_and_gate_blocked(self):
        self.prepare(target="workbuddy", target_ref="wb-ref-1")
        # 无 capability 时是 manual；写入真实证据后变 control。
        fake_channel = {"agent_id": "workbuddy", "transport": "cli-headless", "node": "node",
                        "script": "fake.js", "env": {}, "display": "WorkBuddy", "version": "test", "gate": ""}
        os.environ["ACC_DB"] = str(self.db)
        import acc as kernel
        import acc_continue
        import acc_control
        import acc_continuity
        conn = kernel.connect()
        try:
            acc_continuity.set_capability(conn, "workbuddy", "session_control", "send_message", "supported",
                                          "fake live verify evidence", verified_by="acc control verify")
            conn.commit()
            # 通过模块创建续接审批（agent=workbuddy 属于 CHANNEL_SPECS → control）
            r = acc_continue.create_continuation(conn, "H-1")
            self.assertEqual((r["outcome"], r["mode"]), ("created", "control"))
            cont_ap = r["approval_id"]
        finally:
            conn.close()
        # 用 CLI 走聊天批准。
        self.approve_via_chat(cont_ap)
        ids, _ = self.request_takeover()
        self.approve_via_chat(ids[0])
        self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ids[0])

        calls = []

        def fake_run(channel, *, prompt, timeout, cwd, resume):
            calls.append({"prompt": prompt, "resume": resume, "cwd": cwd, "timeout": timeout})
            return {"ok": True, "exit_code": 0, "duration_ms": 25, "failure_reason": None, "detail": None,
                    "stdout": '{"session_id":"wb-ref-1","result":"continued"}', "stderr": "",
                    "result_json": {"session_id": "wb-ref-1", "result": "continued"},
                    "argv": ["node", "fake.js", "-p", "--output-format", "json",
                             "--resume", "wb-ref-1", prompt], "pid": 4242}

        os.environ["ACC_DB"] = str(self.db)
        conn = kernel.connect()
        try:
            with mock.patch.object(acc_control, "resolve_channel", return_value=fake_channel), \
                 mock.patch.object(acc_continue, "_run_control", side_effect=fake_run):
                res = acc_continue.sweep_continuations(conn)
            self.assertEqual((res["considered"], res["dispatched"], res["succeeded"]), (1, 1, 1))
            detail = res["details"][0]
            self.assertEqual(detail["mode"], "control")
            self.assertTrue(detail["ok"])
            self.assertEqual(detail["receipt"]["resume"], "wb-ref-1")
            self.assertEqual(detail["receipt"]["result_session"], "wb-ref-1")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["resume"], "wb-ref-1")
            self.assertIn("接手 Agent workbuddy", calls[0]["prompt"])
            self.assertIn("交接包 H-1", calls[0]["prompt"])
            ct = conn.execute("SELECT * FROM continuations WHERE id='CT-1'").fetchone()
            self.assertEqual(ct["status"], "succeeded")
            self.assertEqual(json.loads(ct["receipt"])["kind"], "control")
            self.assertNotIn("交接包 H-1 全文", ct["command"] + json.dumps(json.loads(ct["receipt"]), ensure_ascii=False))
            self.assertIn("<prompt:", ct["command"])
            self.assertIn("<prompt:", json.dumps(json.loads(ct["receipt"]), ensure_ascii=False))

            # 第二次：新交接包/新续接，控制通道返回 auth_required → blocked + manual_bridge，回执落库。
            self.run_acc("work", "create", "--title", "受控续接测试2", "--reviewer", "reviewer")
            self.run_acc("attempt", "start", "--work", "W-2", "--session", "S-1")
            att2 = self.rows("SELECT id, fence FROM attempts WHERE work_id='W-2' ORDER BY id DESC")[0]
            a2, fence2 = att2["id"], att2["fence"]
            self.run_acc("attempt", "fail", "--attempt", a2, "--fence", str(fence2),
                         "--reason", "process_exit", "--detail", "模拟失效2")
            self.run_acc("handoff", "prepare", "--work", "W-2", "--from-attempt", a2,
                         "--to-agent", "workbuddy")
        finally:
            conn.close()
        self.run_acc("takeover", "request", "--handoff", "H-2", "--with-continue")
        aps = {a["id"]: a for a in self.rows("SELECT * FROM approvals WHERE action='takeover.execute' ORDER BY id")}
        tak2 = [i for i in aps if aps[i]["work_id"] == "W-2"][0]
        aps2 = {a["id"]: a for a in self.rows("SELECT * FROM approvals WHERE action='takeover.continue' ORDER BY id")}
        cont2 = list(aps2)[-1]
        self.approve_via_chat(tak2)
        self.approve_via_chat(cont2)
        self.run_acc("takeover", "apply", "--handoff", "H-2", "--approval", tak2)

        def blocked_run(channel, *, prompt, timeout, cwd, resume):
            return {"ok": False, "exit_code": 1, "duration_ms": 30, "failure_reason": "auth_required",
                    "detail": "Authentication required. Please use /login command", "stdout": "",
                    "stderr": "Authentication required", "result_json": None,
                    "argv": ["node", "fake.js", "-p", prompt], "pid": 4243}

        os.environ["ACC_DB"] = str(self.db)
        conn = kernel.connect()
        try:
            with mock.patch.object(acc_control, "resolve_channel", return_value=fake_channel), \
                 mock.patch.object(acc_continue, "_run_control", side_effect=blocked_run):
                res2 = acc_continue.sweep_continuations(conn)
            self.assertEqual(res2["blocked"], 1)
            d = res2["details"][0]
            self.assertEqual(d["status"], "blocked")
            self.assertEqual(d["gate"], "auth_required")
            self.assertEqual(d["action_required"], "manual_bridge")
            ct2 = conn.execute("SELECT * FROM continuations WHERE id='CT-2'").fetchone()
            self.assertEqual((ct2["status"], ct2["gate"], ct2["failure_reason"]),
                             ("blocked", "auth_required", "auth_required"))
            ev = conn.execute("SELECT payload FROM events WHERE type='continuation.blocked' ORDER BY seq DESC LIMIT 1").fetchone()
            payload = json.loads(ev["payload"])
            self.assertEqual(payload["action_required"], "manual_bridge")
            self.assertEqual(payload["gate"], "auth_required")
        finally:
            conn.close()
        shown = self.run_acc("continue", "show", "--id", "CT-2")
        self.assertIn("人工桥接", shown)
        self.assertIn("auth_required", shown)

    # 6. board 显示续接状态与回执（manual / succeeded）。
    def test_board_lists_continuations(self):
        out_path = self.root / "bridge_board.json"
        cmd = self.make_wake_bridge(out_path)
        self.prepare(target="workai", target_args=["--capabilities", "wake", "--wake-command", cmd])
        ids, _ = self.request_takeover("--with-continue")
        self.approve_via_chat(ids[0])
        self.approve_via_chat(ids[1])
        self.run_acc("takeover", "apply", "--handoff", "H-1", "--approval", ids[0],
                     "--continue-approval", ids[1])
        data = json.loads(self.run_acc("board", "--format", "json"))
        self.assertEqual(data["counts"]["continuations"], 1)
        c = data["continuations"][0]
        self.assertEqual((c["id"], c["mode"], c["status"]), ("CT-1", "wake_command", "succeeded"))
        self.assertIn("wake_command: ok", c["receipt_summary"])
        html = self.run_acc("board", "--format", "html")
        self.assertIn("接管续接派发", html)
        self.assertIn("CT-1", html)
        self.assertIn("WAKE_BRIDGE_OK", html)


if __name__ == "__main__":
    unittest.main()