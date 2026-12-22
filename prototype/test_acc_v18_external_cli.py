#!/usr/bin/env python3
"""ACC v1.18 官方独立 CLI 控制通道测试（合成 wrapper，不依赖真实安装、不调用模型）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc as kernel  # noqa: E402
import acc_control  # noqa: E402

ACC = str(HERE / "acc.py")

FAKE_QWEN = r'''import json, os, sys
args = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "ok")
if "--version" in args:
    print("Qwen Code 9.9.9"); sys.exit(0)
if "--help" in args:
    print("Usage: qwen -p --resume --output-format json --continue --approval-mode"); sys.exit(0)
if mode == "auth":
    print("Please log in to continue", file=sys.stderr); sys.exit(1)
if mode == "entitlement":
    print("TRAE CLI 仅企业旗舰版可用", file=sys.stderr); sys.exit(1)
print(json.dumps({"type": "result", "session_id": "qwen_sess_0001",
                  "result": "ACC_PROBE_OK", "args": args}, ensure_ascii=False))
'''

FAKE_TRAE = r'''import json, sys
args = sys.argv[1:]
if "--version" in args:
    print("traecli 2.0.1"); sys.exit(0)
if "--help" in args:
    print("Usage: traecli exec --json --resume --permission-mode"); sys.exit(0)
if args[:1] == ["exec"]:
    print(json.dumps({"type": "thread.started", "session_id": "trae_sess_0001"}))
    print(json.dumps({"type": "result", "result": "ACC_PROBE_OK",
                      "session_id": "trae_sess_0001"}))
    sys.exit(0)
sys.exit(2)
'''


def _make_cli(root: Path, name: str, body: str, python: str | None = None) -> str:
    script = root / f"{name}.py"
    script.write_text(body, encoding="utf-8")
    py = python or sys.executable
    if sys.platform == "win32":
        wrapper = root / f"{name}.cmd"
        wrapper.write_text(f'@"{py}" "{script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = root / name
        wrapper.write_text(f"#!/bin/sh\nexec '{py}' '{script}' \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)
    return str(wrapper)


class ExternalCliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        self.qwen = _make_cli(self.root, "qwen", FAKE_QWEN)
        self.trae = _make_cli(self.root, "traecli", FAKE_TRAE)

    def tearDown(self):
        if self.old_db is None:
            os.environ.pop("ACC_DB", None)
        else:
            os.environ["ACC_DB"] = self.old_db
        self.tmp.cleanup()

    def run_acc(self, *args, expect=0):
        p = subprocess.run([sys.executable, ACC, *args], env=os.environ.copy(),
                           capture_output=True, text=True, encoding="utf-8")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败：\n{out}")
        return out


class TestExternalDiscovery(ExternalCliCase):
    def test_external_cli_discovery_and_version(self):
        ch = acc_control.resolve_channel("qianwen", cli_path=self.qwen, probe=True)
        self.assertEqual(ch["transport"], "cli-headless")
        self.assertEqual(ch["entry_kind"], "external-cli")
        self.assertEqual(ch["executable"], self.qwen)
        self.assertEqual(ch["version"], "9.9.9")
        self.assertTrue(ch["available"])
        self.assertEqual(ch["caps"]["start"][0], "unknown")

    def test_missing_external_cli_falls_back_to_unsupported(self):
        with mock.patch.object(acc_control, "_resolve_external_cli",
                               return_value=(None, "未找到官方 CLI：fake")):
            for agent_id in ("qianwen", "doubao", "trae"):
                ch = acc_control.resolve_channel(agent_id, probe=False)
                self.assertEqual(ch["transport"], "none", msg=agent_id)
                self.assertFalse(ch["available"])
                for cap in acc_control.SESSION_CONTROL_CAPS:
                    self.assertEqual(ch["caps"][cap][0], "unsupported", msg=f"{agent_id}/{cap}")

    def test_zcode_prefers_external_and_falls_back_to_bundled(self):
        root = self.root / "zcode-install"
        (root / "resources" / "glm").mkdir(parents=True)
        (root / "resources" / "glm" / "zcode.cjs").write_text("", encoding="utf-8")
        zcli = _make_cli(self.root, "zcode", FAKE_QWEN)
        ch = acc_control.resolve_channel("zcode", install_dir=str(root), cli_path=zcli, probe=False)
        self.assertEqual(ch["entry_kind"], "external-cli")
        self.assertEqual(ch["transport"], "cli-headless")
        with mock.patch.object(acc_control, "_resolve_external_cli", return_value=(None, "missing")):
            bundled = acc_control.resolve_channel("zcode", install_dir=str(root), probe=False)
        self.assertEqual(bundled["entry_kind"], "bundled-script")
        self.assertEqual(bundled["transport"], "cli+app-server")
        self.assertTrue(bundled["script"].endswith("zcode.cjs"))


class TestExternalPlan(ExternalCliCase):
    def _channel(self, agent_id, cli):
        return acc_control.resolve_channel(agent_id, cli_path=cli, probe=False)

    def test_qianwen_plan(self):
        argv = acc_control.plan_command(
            self._channel("qianwen", self.qwen), prompt="hi", resume="qwen_sess_1",
            permission_mode="auto")
        self.assertEqual(argv[0], self.qwen)
        self.assertEqual(argv[1:4], ["-p", "hi", "--output-format"])
        self.assertIn("json", argv)
        self.assertEqual(argv[argv.index("--resume") + 1], "qwen_sess_1")
        self.assertEqual(argv[argv.index("--approval-mode") + 1], "auto")
        self.assertEqual(argv.count("hi"), 1)

    def test_doubao_plan(self):
        doubao = _make_cli(self.root, "doubao", FAKE_QWEN)
        cwd = str(self.root / "work")
        argv = acc_control.plan_command(
            self._channel("doubao", doubao), prompt="hi", resume="doubao_sess_1",
            cwd=cwd, permission_mode="always_ask")
        self.assertEqual(argv[0], doubao)
        self.assertEqual(argv[1:3], ["-p", "hi"])
        self.assertEqual(argv[argv.index("--resume") + 1], "doubao_sess_1")
        self.assertEqual(argv[argv.index("-C") + 1], cwd)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "always_ask")
        self.assertEqual(argv.count("hi"), 1)

    def test_trae_plan_uses_exec_jsonl_and_resume_equals(self):
        cwd = str(self.root / "work")
        argv = acc_control.plan_command(
            self._channel("trae", self.trae), prompt="hi", resume="trae_sess_1",
            cwd=cwd, permission_mode="auto")
        self.assertEqual(argv[0], self.trae)
        self.assertEqual(argv[1:3], ["exec", "--json"])
        self.assertEqual(argv[argv.index("--sandbox") + 1], "workspace-write")
        self.assertIn("--resume=trae_sess_1", argv)
        self.assertEqual(argv[argv.index("-C") + 1], cwd)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertEqual(argv[-1], "hi")
        self.assertNotIn("trae_sess_1", argv[:-1])

    def test_zcode_external_plan(self):
        zcli = _make_cli(self.root, "zcode", FAKE_QWEN)
        cwd = str(self.root / "work")
        argv = acc_control.plan_command(
            self._channel("zcode", zcli), prompt="hi", resume="zcode_sess_1",
            cwd=cwd, surface="terminal")
        self.assertEqual(argv[0], zcli)
        self.assertEqual(argv[1:3], ["-p", "hi"])
        self.assertIn("--json", argv)
        self.assertEqual(argv[argv.index("--resume") + 1], "zcode_sess_1")
        self.assertEqual(argv[argv.index("--cwd") + 1], cwd)
        self.assertEqual(argv[argv.index("--surface") + 1], "terminal")


class TestExternalRun(ExternalCliCase):
    def test_qwen_run_and_session_id(self):
        ch = acc_control.resolve_channel("qianwen", cli_path=self.qwen, probe=True)
        res = acc_control.run_headless(ch, prompt="hi", timeout=10)
        self.assertTrue(res["ok"], msg=res)
        self.assertEqual(res["result_json"]["result"], "ACC_PROBE_OK")
        self.assertEqual(acc_control._find_session_id(res["result_json"], res["stdout"]),
                         "qwen_sess_0001")

    def test_auth_gate_classified(self):
        ch = acc_control.resolve_channel("qianwen", cli_path=self.qwen, probe=False)
        ch["env"]["FAKE_MODE"] = "auth"
        res = acc_control.run_headless(ch, prompt="hi", timeout=10)
        self.assertFalse(res["ok"])
        self.assertEqual(res["failure_reason"], "auth_required")

    def test_entitlement_gate_classified(self):
        ch = acc_control.resolve_channel("qianwen", cli_path=self.qwen, probe=False)
        ch["env"]["FAKE_MODE"] = "entitlement"
        res = acc_control.run_headless(ch, prompt="hi", timeout=10)
        self.assertFalse(res["ok"])
        self.assertEqual(res["failure_reason"], "entitlement_required")

    def test_trae_jsonl_session_id(self):
        ch = acc_control.resolve_channel("trae", cli_path=self.trae, probe=True)
        res = acc_control.run_headless(ch, prompt="hi", timeout=10)
        self.assertTrue(res["ok"], msg=res)
        self.assertEqual(res["result_json"]["result"], "ACC_PROBE_OK")
        self.assertEqual(acc_control._find_session_id(res["result_json"], res["stdout"]),
                         "trae_sess_0001")

    def test_verify_live_external_cli_marks_supported_without_cancel_claim(self):
        conn = kernel.connect()
        try:
            res = acc_control.verify_channel(conn, "qianwen", live=True, timeout=10,
                                            cli_path=self.qwen)
        finally:
            conn.close()
        caps = {c: res["capabilities"][c]["state"] for c in acc_control.SESSION_CONTROL_CAPS}
        self.assertEqual(caps["start"], "supported")
        self.assertEqual(caps["resume"], "supported")
        self.assertEqual(caps["send_message"], "supported")
        self.assertEqual(caps["read_status"], "supported")
        self.assertEqual(caps["cancel"], "unknown")

    def test_verify_non_live_external_cli_keeps_model_caps_unknown(self):
        conn = kernel.connect()
        try:
            res = acc_control.verify_channel(conn, "trae", live=False, timeout=10,
                                             cli_path=self.trae)
        finally:
            conn.close()
        caps = {c: res["capabilities"][c]["state"] for c in acc_control.SESSION_CONTROL_CAPS}
        self.assertEqual(caps["start"], "unknown")
        self.assertEqual(caps["resume"], "unknown")
        self.assertEqual(caps["send_message"], "unknown")
        self.assertEqual(caps["cancel"], "unknown")

    def test_control_matrix_cli_accepts_cli_path(self):
        out = self.run_acc("control", "matrix", "--agent", "trae", "--cli", self.trae,
                           "--format", "json")
        row = json.loads(out)[0]
        self.assertEqual(row["transport"], "cli-headless")
        self.assertEqual(row["entry_kind"], "external-cli")
        self.assertEqual(row["executable"], self.trae)
        self.assertEqual(row["version"], "2.0.1")
        self.assertEqual(row["capabilities"]["start"], "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)