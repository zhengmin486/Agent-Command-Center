#!/usr/bin/env python3
"""ACC v1.5 控制通道能力验证（方案 C）与 ZCode usage 同步测试。

使用合成 fake CLI / fake app-server，不依赖真实安装的 Agent，不调用模型。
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

import acc as kernel  # noqa: E402
import acc_board  # noqa: E402
import acc_control  # noqa: E402

FAKE_SCRIPT = r'''#!/usr/bin/env python3
import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "acp")
args = sys.argv[1:]
if args and args[0] == "--version":
    print("9.9.9"); sys.exit(0)
if args and args[0] == "--help":
    print("Usage: fake -p --print --resume --output-format json --input-format stream-json --acp")
    sys.exit(0)
if args and args[0] == "--acp":
    time.sleep(30); sys.exit(0)
if args and args[0] == "app-server":
    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n"); sys.stdout.flush()
    send({"method": "startup/storageState", "params": {"phase": "ready"}})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        rid = msg.get("id"); method = msg.get("method"); params = msg.get("params") or {}
        if method == "session/list":
            send({"id": rid, "result": {"sessions": [{
                "sessionId": "sess_fake_1", "status": "idle", "updatedAt": 1700000000000,
                "workspace": {"workspacePath": "/tmp/demo"}}]}})
        elif method == "session/lifecycle/getState":
            send({"id": rid, "result": {"sessionId": params.get("sessionId"), "state": "unloaded"}})
        elif method == "session/usage":
            total = int(os.environ.get("FAKE_TOTAL", "150"))
            send({"id": rid, "result": {
                "sessionId": params.get("sessionId"), "totalTokens": total,
                "inputTokens": total - 50, "outputTokens": 50,
                "modelRequestCount": 2, "modelErrorCount": 0}})
        else:
            send({"id": rid, "error": {"code": -32601, "message": "unknown method"}})
    sys.exit(0)
if mode == "gate":
    print("Authentication required. Please use /login command", file=sys.stderr)
    sys.exit(1)
if mode == "model_gate":
    print("Error: Select a model before sending a message", file=sys.stderr)
    sys.exit(1)
if mode == "ok":
    resumed = "--resume" in args or "-r" in args
    print(json.dumps({"type": "result", "session_id": "sess_abc123456",
                      "result": "ACC_PROBE_OK", "resumed": resumed}, ensure_ascii=False))
    sys.exit(0)
sys.exit(2)
'''


class ControlVerifyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        self.script = self.root / "fake_cli.py"
        self.script.write_text(FAKE_SCRIPT, encoding="utf-8")
        self.conn = kernel.connect()

    def tearDown(self):
        self.conn.close()
        if self.old_db is None:
            os.environ.pop("ACC_DB", None)
        else:
            os.environ["ACC_DB"] = self.old_db
        self.tmp.cleanup()

    def _channel(self, agent_id="workbuddy", mode="acp", extra_env=None):
        env = {"FAKE_MODE": mode}
        if extra_env:
            env.update(extra_env)
        return {
            "agent_id": agent_id, "display": agent_id, "product": agent_id,
            "transport": "cli+app-server", "install_root": str(self.root),
            "script": str(self.script), "node": sys.executable, "env": env,
            "version": "9.9.9", "probe_error": None, "gate": "", "reason": "",
            "caps": {}, "evidence": [], "available": True,
        }

    def _caps(self, agent_id):
        rows = self.conn.execute(
            "SELECT capability, state, evidence, note, verified_by FROM adapter_capabilities"
            " WHERE agent_id=? AND layer='session_control'", (agent_id,)).fetchall()
        return {r["capability"]: dict(r) for r in rows}


class TestControlVerify(ControlVerifyCase):
    def test_workbuddy_non_live_cancel_supported_others_unknown(self):
        channel = self._channel("workbuddy", "acp")
        with mock.patch.object(acc_control, "resolve_channel", return_value=channel):
            res = acc_control.verify_channel(self.conn, "workbuddy", live=False, timeout=10)
        caps = {c: res["capabilities"][c]["state"] for c in acc_control.SESSION_CONTROL_CAPS}
        self.assertEqual(caps["cancel"], "supported")
        self.assertEqual(caps["read_status"], "unknown")
        self.assertEqual(caps["start"], "unknown")
        self.assertEqual(caps["resume"], "unknown")
        self.assertEqual(caps["send_message"], "unknown")
        self.assertIn("--acp", res["capabilities"]["cancel"]["evidence"])
        rows = self._caps("workbuddy")
        self.assertEqual(rows["cancel"]["state"], "supported")
        self.assertEqual(rows["cancel"]["verified_by"], "acc control verify")
        self.assertEqual(rows["start"]["state"], "unknown")
        events = [dict(r) for r in self.conn.execute(
            "SELECT type, payload FROM events WHERE type='control.verified'").fetchall()]
        self.assertEqual(len(events), 1)
        payload = json.loads(events[0]["payload"])
        self.assertFalse(payload["live"])
        self.assertEqual(payload["capabilities"]["cancel"], "supported")

    def test_live_gate_keeps_unknown_with_auth_evidence(self):
        channel = self._channel("workbuddy", "gate")
        with mock.patch.object(acc_control, "resolve_channel", return_value=channel):
            res = acc_control.verify_channel(self.conn, "workbuddy", live=True, timeout=10)
        start = res["capabilities"]["start"]
        self.assertEqual(start["state"], "unknown")
        self.assertIn("auth_required", start["evidence"])
        self.assertEqual(res["capabilities"]["send_message"]["state"], "unknown")
        self.assertEqual(res["capabilities"]["resume"]["state"], "unknown")
        self.assertEqual(res["capabilities"]["cancel"]["state"], "supported")
        self.assertEqual(self._caps("workbuddy")["start"]["state"], "unknown")

    def test_live_success_marks_supported_and_verifies_resume(self):
        channel = self._channel("workbuddy", "ok")
        with mock.patch.object(acc_control, "resolve_channel", return_value=channel):
            res = acc_control.verify_channel(self.conn, "workbuddy", live=True, timeout=10)
        caps = {c: res["capabilities"][c]["state"] for c in acc_control.SESSION_CONTROL_CAPS}
        self.assertEqual(caps, {"start": "supported", "resume": "supported", "cancel": "supported",
                                "read_status": "supported", "send_message": "supported"})
        self.assertIn("sess_abc123456", res["capabilities"]["resume"]["evidence"])
        self.assertEqual(self._caps("workbuddy")["resume"]["state"], "supported")

    def test_zcode_appserver_probe_verifies_read_status_and_cancel(self):
        channel = self._channel("zcode", "zcode", {"FAKE_TOTAL": "150"})
        with mock.patch.object(acc_control, "resolve_channel", return_value=channel):
            res = acc_control.verify_channel(self.conn, "zcode", live=False, timeout=10)
        caps = {c: res["capabilities"][c]["state"] for c in acc_control.SESSION_CONTROL_CAPS}
        self.assertEqual(caps["read_status"], "supported")
        self.assertEqual(caps["cancel"], "supported")
        self.assertEqual(caps["start"], "unknown")
        self.assertIn("session/list 返回 1 个会话", res["capabilities"]["read_status"]["evidence"])
        self.assertIn("getState=unloaded", res["capabilities"]["read_status"]["evidence"])
        self.assertIn("cancel_pid", res["capabilities"]["cancel"]["evidence"])

    def test_no_channel_agent_is_unsupported(self):
        res = acc_control.verify_channel(self.conn, "qianwen", live=False)
        caps = {c: res["capabilities"][c]["state"] for c in acc_control.SESSION_CONTROL_CAPS}
        self.assertEqual(set(caps.values()), {"unsupported"})
        self.assertTrue(all(res["capabilities"][c]["evidence"] for c in caps))
        self.assertEqual(self._caps("qianwen")["start"]["state"], "unsupported")


class TestZCodeUsageSync(ControlVerifyCase):
    def test_sync_creates_updates_and_is_idempotent(self):
        channel = self._channel("zcode", "zcode", {"FAKE_TOTAL": "150"})
        first = acc_control.sync_zcode_usage(self.conn, channel, timeout=10)
        self.assertEqual((first["sessions"], first["created"], first["updated"], first["unchanged"]),
                         (1, 1, 0, 0))
        row = self.conn.execute("SELECT * FROM host_usage").fetchone()
        self.assertEqual(row["agent_id"], "zcode")
        self.assertEqual(row["source"], "zcode.session_usage")
        self.assertEqual(row["adapter"], "zcode-app-server")
        self.assertEqual(row["total_tokens"], 150)
        self.assertEqual(row["confidence"], "reported")
        self.assertIsNone(row["cost_amount"], "ZCode usage 不返回金额，成本必须保持 unknown")
        self.assertEqual(row["dedupe_key"], "zcode:session_usage:sess_fake_1")

        # 相同数据再次同步：幂等 unchanged，不新增行
        second = acc_control.sync_zcode_usage(self.conn, channel, timeout=10)
        self.assertEqual((second["created"], second["updated"], second["unchanged"]), (0, 0, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM host_usage").fetchone()[0], 1)

        # 累计值变化：更新同一行（updated），不新增行
        channel["env"]["FAKE_TOTAL"] = "300"
        third = acc_control.sync_zcode_usage(self.conn, channel, timeout=10)
        self.assertEqual((third["created"], third["updated"], third["unchanged"]), (0, 1, 0))
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM host_usage").fetchall()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], row["id"])
        self.assertEqual(rows[0]["total_tokens"], 300)

        # summary 中 zcode 状态 known（tokens 已知、cost unknown → partial？这里 tokens 已知 cost 缺失）
        import acc_host_usage
        summary = acc_host_usage.summarize(self.conn, agent_id="zcode")
        self.assertEqual(summary["agents"][0]["tokens"], 300)
        self.assertIsNone(summary["agents"][0]["cost"])

    def test_sync_rejects_missing_channel(self):
        with self.assertRaises(ValueError):
            acc_control.sync_zcode_usage(self.conn, {"node": None, "script": None}, timeout=5)


class TestBoardControlCapabilities(ControlVerifyCase):
    def test_board_shows_control_states_and_degradation(self):
        zchannel = self._channel("zcode", "zcode", {"FAKE_TOTAL": "150"})
        with mock.patch.object(acc_control, "resolve_channel", return_value=zchannel):
            acc_control.verify_channel(self.conn, "zcode", live=False, timeout=10)
        acc_control.verify_channel(self.conn, "qianwen", live=False)
        data = acc_board.build_dashboard(self.conn)
        by_agent = {c["agent_id"]: c for c in data["control"]}
        self.assertEqual(by_agent["zcode"]["capabilities"]["read_status"], "supported")
        self.assertEqual(by_agent["zcode"]["capabilities"]["start"], "unknown")
        self.assertEqual(by_agent["qianwen"]["capabilities"]["start"], "unsupported")
        html_out = acc_board.render_html(data)
        self.assertIn("控制通道能力", html_out)
        self.assertIn("unknown", html_out)
        self.assertIn("unsupported", html_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
