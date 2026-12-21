#!/usr/bin/env python3
"""ACC v1.2 控制通道测试（合成 fixture，不依赖任何已安装 Agent、不调用模型）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import acc_control  # noqa: E402

ACC = str(HERE / "acc.py")


def _write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class ControlCase(unittest.TestCase):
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
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败：\n{out}")
        return out


class TestChannelDiscovery(ControlCase):
    def test_workbuddy_script_found_under_versions(self):
        root = self.root / "WorkBuddy"
        _write(root / "versions" / "5.13.1" / "resources" / "app.asar.unpacked" / "cli" / "bin" / "codebuddy")
        channel = acc_control.resolve_channel("workbuddy", install_dir=str(root), probe=False)
        self.assertIsNotNone(channel["script"])
        self.assertIn("versions", channel["script"])
        self.assertEqual(channel["env"]["CODEBUDDY_FORCE_LITE_WB_BUNDLE"], "1")

    def test_zcode_provider_config_env(self):
        root = self.root / "zcode"
        _write(root / "resources" / "glm" / "zcode.cjs")
        _write(root / "resources" / "config" / "provider" / "zcode-builtin.json", "{}")
        channel = acc_control.resolve_channel("zcode", install_dir=str(root), probe=False)
        self.assertIn("ZCODE_BUILTIN_PROVIDER_CONFIG_FILE", channel["env"])
        self.assertTrue(channel["env"]["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"].endswith("zcode-builtin.json"))

    def test_missing_script_is_unknown_not_supported(self):
        channel = acc_control.resolve_channel("zcode", install_dir=str(self.root / "nope"), probe=False)
        self.assertFalse(channel["available"])
        self.assertEqual(channel["caps"]["start"][0], "unknown")

    def test_no_channel_agents_are_unsupported(self):
        for agent_id in ("qianwen", "doubao", "trae"):
            channel = acc_control.resolve_channel(agent_id, probe=False)
            self.assertEqual(channel["transport"], "none")
            for cap in acc_control.SESSION_CONTROL_CAPS:
                self.assertEqual(channel["caps"][cap][0], "unsupported", msg=f"{agent_id}/{cap}")


class TestCommandPlan(ControlCase):
    def _channel(self, agent_id="workbuddy"):
        channel = acc_control.resolve_channel(agent_id, probe=False)
        channel.update(node="/usr/bin/node", script="/opt/app/cli/bin/codebuddy", available=True)
        channel["env"] = {"CODEBUDDY_FORCE_LITE_WB_BUNDLE": "1"}
        return channel

    def test_workbuddy_headless_with_resume(self):
        channel = self._channel()
        argv = acc_control.plan_command(channel, prompt="hi", resume="sess_123")
        self.assertEqual(argv[:2], ["/usr/bin/node", "/opt/app/cli/bin/codebuddy"])
        self.assertIn("--output-format", argv)
        self.assertIn("json", argv)
        self.assertEqual(argv[argv.index("--resume") + 1], "sess_123")
        self.assertEqual(argv[-1], "hi")

    def test_workbuddy_session_id_before_resume(self):
        argv = acc_control.plan_command(self._channel(), prompt="hi", session_id="acc-1", resume="sess_9")
        self.assertLess(argv.index("--session-id"), argv.index("--resume"))

    def test_zcode_plan_uses_json_and_cwd(self):
        channel = self._channel("zcode")
        channel["script"] = "/opt/zcode/resources/glm/zcode.cjs"
        argv = acc_control.plan_command(channel, prompt="hi", cwd="/tmp/work", surface="terminal")
        self.assertEqual(argv[2:4], ["-p", "hi"], msg="ZCode 的 -p 自带参数，提示词必须紧跟其后")
        self.assertIn("--json", argv)
        self.assertEqual(argv[argv.index("--cwd") + 1], "/tmp/work")
        self.assertEqual(argv[argv.index("--surface") + 1], "terminal")

    def test_workbuddy_prompt_is_positional(self):
        argv = acc_control.plan_command(self._channel(), prompt="hi", resume="sess_1")
        self.assertEqual(argv[2], "-p")
        self.assertEqual(argv[-1], "hi")
        self.assertNotEqual(argv[3], "hi", msg="WorkBuddy 的 -p 是布尔开关，提示词应在末尾")

    def test_missing_entry_raises(self):
        channel = acc_control.resolve_channel("qianwen", probe=False)
        with self.assertRaises(ValueError):
            acc_control.plan_command(channel, prompt="hi")


class TestHeadlessRun(ControlCase):
    def _channel(self, body: str, exit_code: int = 0):
        script = _write(self.root / "fake_cli.py", body)
        return {"agent_id": "workbuddy", "display": "fake", "product": "WorkBuddy",
                "transport": "cli+app-server", "install_root": str(self.root), "script": str(script),
                "node": sys.executable, "env": {}, "version": "0.0.0", "probe_error": None,
                "gate": "", "reason": "", "caps": {}, "evidence": [], "available": True}

    def test_json_result_parsed(self):
        channel = self._channel('import json,sys\nprint(json.dumps({"type":"result","result":"pong"}))\n')
        result = acc_control.run_headless(channel, prompt="hi", timeout=30)
        self.assertTrue(result["ok"], msg=result)
        self.assertEqual(result["result_json"]["result"], "pong")

    def test_auth_required_classified(self):
        channel = self._channel('import sys\nprint("Authentication required. Please use /login command", file=sys.stderr)\nsys.exit(1)\n')
        result = acc_control.run_headless(channel, prompt="hi", timeout=30)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failure_reason"], "auth_required")

    def test_model_gate_classified(self):
        channel = self._channel('import sys\nprint("Error: Select a model before sending a message")\nsys.exit(1)\n')
        result = acc_control.run_headless(channel, prompt="hi", timeout=30)
        self.assertEqual(result["failure_reason"], "model_not_selected")

    def test_timeout_classified(self):
        channel = self._channel('import time\ntime.sleep(10)\n')
        result = acc_control.run_headless(channel, prompt="hi", timeout=1)
        self.assertEqual(result["failure_reason"], "timeout")

    def test_dry_run_does_not_execute(self):
        channel = self._channel('raise SystemExit("should not run")\n')
        result = acc_control.run_headless(channel, prompt="hi", dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertIsNone(result["exit_code"])
        self.assertIn("hi", result["argv"])


class TestCancel(ControlCase):
    def test_cancel_pid_terminates_process(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            out = acc_control.cancel_pid(proc.pid)
            self.assertTrue(out["killed"], msg=out)
            for _ in range(40):
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
            self.assertIsNotNone(proc.poll(), "进程未被终止")
        finally:
            if proc.poll() is None:
                proc.kill()


class TestMatrixCli(ControlCase):
    def test_matrix_records_capabilities(self):
        self.run_acc("agent", "add", "--id", "zcode", "--name", "ZCode")
        self.run_acc("agent", "add", "--id", "trae", "--name", "TRAE CN")
        out = self.run_acc("control", "matrix", "--agent", "trae", "--no-probe", "--format", "json")
        row = json.loads(out)[0]
        self.assertEqual(row["transport"], "none")
        self.assertEqual(set(row["capabilities"].values()), {"unsupported"})

        out = self.run_acc("control", "matrix", "--agent", "zcode", "--no-probe", "--format", "json")
        row = json.loads(out)[0]
        self.assertEqual(row["capabilities"]["cancel"], "supported")
        self.assertEqual(row["capabilities"]["read_status"], "supported")
        self.assertEqual(row["capabilities"]["start"], "unknown")

    def test_plan_reports_error_for_no_channel(self):
        self.run_acc("control", "plan", "--agent", "doubao", "--prompt", "hi", expect=1)


if __name__ == "__main__":
    unittest.main()
