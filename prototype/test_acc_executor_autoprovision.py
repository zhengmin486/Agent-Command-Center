#!/usr/bin/env python3
"""ACC v1.3 桌面执行器自动就绪测试：用户本人在会话/移动端确认 desktop.task 后，
ACC 代替用户在 PC 完成 Node 登记 + 一次性授权 + 启动执行器（合成 fixture，不拉起真实后台进程）。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")


class ExecutorProvisionCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        home = self.root / "home"
        home.mkdir()
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        self.env["HOME"] = str(home)
        self.env["USERPROFILE"] = str(home)
        self.env["ACC_EXECUTOR_AUTO_PROVISION"] = "1"
        self.env["ACC_EXECUTOR_AUTOSPAWN"] = "0"  # 不真正拉起后台轮询进程
        self.home = home

    def tearDown(self):
        self.tmp.cleanup()

    def run_acc(self, *args, expect=0, env=None):
        p = subprocess.run([sys.executable, ACC, *args], env=env or self.env, capture_output=True,
                           text=True, encoding="utf-8")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败：\n{out}")
        return out

    def seed(self):
        self.run_acc("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer", "--formats", "skill")
        self.run_acc("agent", "add", "--id", "workbuddy-1", "--name", "WorkBuddy-1", "--role", "executor",
                     "--formats", "manual")
        self.run_acc("agent", "add", "--id", "workbuddy-2", "--name", "WorkBuddy-2", "--role", "executor",
                     "--formats", "manual")
        self.run_acc("work", "create", "--title", "桌面任务", "--goal", "目标", "--acceptance", "验收", "--reviewer", "doubao")

    def request_task(self, scope="sora:desktop", task="接管桌面"):
        payload = json.dumps({"task": task, "actions": ["desktop.screenshot", "desktop.click"], "max_actions": 5},
                             ensure_ascii=False)
        out = self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1", "--requested-by", "workbuddy-2",
                           "--action", "desktop.task", "--scope", scope, "--payload", payload, "--risk", "medium")
        apid = out.split("已提交审批 ", 1)[1].split("：", 1)[0]
        fp = out.split("fingerprint=", 1)[1].split("；", 1)[0]
        return apid, fp, out

    def q(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def setting(self, key):
        rows = self.q("SELECT value FROM settings WHERE key=?", (key,))
        return rows[0]["value"] if rows else None

    def test_request_prints_readiness_hint(self):
        self.seed()
        _apid, _fp, out = self.request_task()
        self.assertIn("桌面执行器：尚未就绪", out)
        self.assertIn("无需再到 PC 确认", out)

    def test_chat_reply_approve_provisions_node_and_enrollment(self):
        self.seed()
        apid, fp, _ = self.request_task()
        out = self.run_acc("approval", "reply", "--id", apid, "--reply", "批准", "--fingerprint", fp)
        self.assertIn("已自动登记 Node sora", out)
        self.assertIn("已在 PC 自动完成一次性授权：Node sora", out)
        self.assertIn("无需再到 PC 操作", out)
        # Node 自动登记为 online
        nodes = self.q("SELECT * FROM nodes WHERE id=?", ("sora",))
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["status"], "online")
        # 一次性授权落库，并记录来源是用户对 AP-x 的批准
        self.assertEqual(self.setting("executor_enrolled_node"), "sora")
        self.assertEqual(self.setting("executor_enrolled_via"), f"chat-reply:{apid}")
        enrolled = self.q("SELECT * FROM events WHERE type='executor.enrolled' ORDER BY seq DESC LIMIT 1")[0]
        payload = json.loads(enrolled["payload"])
        self.assertEqual(enrolled["actor"], "acc")
        self.assertTrue(payload["auto"])
        self.assertEqual(payload["approval"], apid)
        self.assertEqual(payload["via"], "chat-reply")
        # 授权后任务内动作可以正常排队
        out = self.run_acc("executor", "act", "--approval", apid, "--action", "desktop.screenshot", "--payload", "{}")
        self.assertIn("已排队 EX-1", out)
        self.assertIn("已授权 Node sora", self.run_acc("executor", "status"))

    def test_reject_or_agent_decision_does_not_provision(self):
        self.seed()
        apid, fp, _ = self.request_task()
        # 非 user 本人决定（Agent 批准）不触发自动授权
        self.run_acc("approval", "decide", "--id", apid, "--decision", "approve", "--by", "doubao", "--fingerprint", fp)
        self.assertIsNone(self.setting("executor_enrolled_node"))
        self.assertEqual(self.q("SELECT * FROM nodes"), [])
        # user 拒绝同样不触发
        apid2, fp2, _ = self.request_task(task="第二个任务")
        self.run_acc("approval", "reply", "--id", apid2, "--reply", "拒绝", "--fingerprint", fp2)
        self.assertIsNone(self.setting("executor_enrolled_node"))
        self.assertEqual(self.q("SELECT * FROM nodes"), [])

    def test_autoprovision_switch_off_keeps_manual_gate(self):
        self.seed()
        apid, fp, _ = self.request_task()
        env = dict(self.env)
        env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"
        out = self.run_acc("approval", "reply", "--id", apid, "--reply", "批准", "--fingerprint", fp, env=env)
        self.assertNotIn("自动完成一次性授权", out)
        self.assertIsNone(self.setting("executor_enrolled_node"))
        out = self.run_acc("executor", "act", "--approval", apid, "--action", "desktop.screenshot", "--payload", "{}",
                           env=env, expect=1)
        self.assertIn("PC 一次性授权", out)
        self.assertIn("executor up", out)

    def test_executor_up_is_idempotent_and_requires_user_approval(self):
        self.seed()
        env = dict(self.env)
        env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"  # 模拟旧库里“已批准但未就绪”的历史任务
        apid, fp, _ = self.request_task()
        self.run_acc("approval", "decide", "--id", apid, "--decision", "approve", "--by", "user",
                     "--fingerprint", fp, env=env)
        self.assertIsNone(self.setting("executor_enrolled_node"))

        out = self.run_acc("executor", "up", "--approval", apid, "--no-spawn", "--format", "json", env=env)
        info = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(info["node"], "sora")
        self.assertEqual(info["approval"], apid)
        self.assertIn("node.registered:sora", info["actions"])
        self.assertIn("executor.enrolled:sora", info["actions"])
        self.assertEqual(self.setting("executor_enrolled_node"), "sora")

        again = json.loads(self.run_acc("executor", "up", "--approval", apid, "--no-spawn", "--format", "json",
                                        env=env).strip().splitlines()[-1])
        self.assertEqual(again["actions"], [], "幂等：重复 up 不应重复登记/授权")

        # 未获 user 批准的任务不能用来授权
        apid2, _fp2, _ = self.request_task(task="未批任务")
        out = self.run_acc("executor", "up", "--approval", apid2, "--no-spawn", expect=1)
        self.assertIn("必须由 user 本人批准", out)
        # 没批准过任何 desktop.task 且没有已登记 Node 时直接报错
        empty_db = self.root / "empty.db"
        env3 = dict(env, ACC_DB=str(empty_db))
        out = self.run_acc("executor", "up", "--no-spawn", env=env3, expect=1)
        self.assertIn("找不到要授权的 Node", out)

    def test_enrollment_for_other_node_is_not_silently_switched(self):
        self.seed()
        self.run_acc("node", "register", "--id", "other", "--name", "Other", "--platform", "windows")
        self.run_acc("executor", "enroll", "--node", "other", "--confirm-pc")
        apid, fp, _ = self.request_task()
        out = self.run_acc("approval", "reply", "--id", apid, "--reply", "批准", "--fingerprint", fp)
        self.assertIn("当前授权的是 Node other", out)
        self.assertEqual(self.setting("executor_enrolled_node"), "other")
        # 新 Node sora 已登记，但仍是 other 在授权
        self.assertEqual(len(self.q("SELECT * FROM nodes WHERE id=?", ("sora",))), 1)

    def test_request_reports_ready_when_process_alive(self):
        self.seed()
        apid, fp, _ = self.request_task()
        self.run_acc("approval", "reply", "--id", apid, "--reply", "批准", "--fingerprint", fp)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO settings(key, value) VALUES('executor_serve_pid', ?)"
                     " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(os.getpid()),))
        conn.commit()
        conn.close()
        _apid2, _fp2, out = self.request_task(task="第二个任务")
        self.assertIn("桌面执行器：已就绪", out)


    def test_autostart_enable_status_disable_in_isolated_location(self):
        self.seed()
        env = dict(self.env)
        reg_path = f"Software\\ACC-Selftest-{os.getpid()}\\Run"
        env["ACC_AUTOSTART_REG_PATH"] = reg_path
        launcher = (self.home / ".config" / "autostart" / "acc-executor.desktop")
        reg_sub = f"Software\\ACC-Selftest-{os.getpid()}"
        try:
            self.assertIn("登录自启：未开启", self.run_acc("executor", "autostart", "status", env=env))
            out = self.run_acc("executor", "autostart", "enable", env=env)
            self.assertIn("已开启登录自启", out)
            self.assertIn("executor up --quiet", out)
            self.assertIn("不会自动批准任何审批", out)

            st = self.run_acc("executor", "autostart", "status", env=env)
            self.assertIn("登录自启：已开启", st)
            self.assertIn("executor up --quiet", st)
            self.assertNotIn("注意：", st)

            if os.name == "nt":
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_READ) as k:
                    val, _t = winreg.QueryValueEx(k, "ACCExecutor")
                self.assertIn("executor up --quiet", val)
                self.assertTrue(val.startswith('"') and "python" in val.lower())
            else:
                self.assertTrue(launcher.exists())
                self.assertIn("Exec=", launcher.read_text(encoding="utf-8"))
            # executor status 也会显示登录自启状态
            self.assertIn("登录自启：已开启", self.run_acc("executor", "status", env=env))

            self.assertIn("已关闭登录自启", self.run_acc("executor", "autostart", "disable", env=env))
            self.assertIn("登录自启：未开启", self.run_acc("executor", "autostart", "status", env=env))
            self.assertIn("原本就未开启", self.run_acc("executor", "autostart", "disable", env=env))
            if os.name != "nt":
                self.assertFalse(launcher.exists())
        finally:
            if os.name == "nt":
                import winreg
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, reg_sub + "\\Run")
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, reg_sub)
                except OSError:
                    pass

    def test_executor_up_quiet_is_silent_even_on_failure(self):
        # 空库：没有 Node / 没有批准，quiet 模式退出 0 且无输出，失败只写 executor-autostart.log
        out = self.run_acc("executor", "up", "--quiet")
        self.assertEqual(out.strip(), "")
        log_file = self.home / ".acc" / "logs" / "executor-autostart.log"
        self.assertTrue(log_file.exists(), "quiet 失败应写入 executor-autostart.log")
        self.assertIn("找不到要授权的 Node", log_file.read_text(encoding="utf-8"))

    def test_executor_keepalive_reasons_without_spawning(self):
        script = (
            "import json, acc;"
            "conn = acc.connect();"
            "print(json.dumps(acc._executor_keepalive(conn), ensure_ascii=False))"
        )
        # 未授权：不动
        p = subprocess.run([sys.executable, "-c", script], env=self.env, capture_output=True, text=True,
                           encoding="utf-8", cwd=str(HERE))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1])["reason"], "not_enrolled")
        # 已授权但开关关闭：不拉起
        self.run_acc("node", "register", "--id", "sora", "--name", "Sora", "--platform", "windows")
        self.run_acc("executor", "enroll", "--node", "sora", "--confirm-pc")
        p = subprocess.run([sys.executable, "-c", script], env=self.env, capture_output=True, text=True,
                           encoding="utf-8", cwd=str(HERE))
        self.assertEqual(p.returncode, 0, p.stderr)
        info = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(info["reason"], "spawn_disabled")
        self.assertIsNone(info["spawned"])
        # 进程存活（pid 指向当前活着的进程）：不重复拉起
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO settings(key, value) VALUES('executor_serve_pid', ?)"
                     " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(os.getpid()),))
        conn.commit()
        conn.close()
        env_on = dict(self.env)
        env_on["ACC_EXECUTOR_AUTOSPAWN"] = "1"
        p = subprocess.run([sys.executable, "-c", script], env=env_on, capture_output=True, text=True,
                           encoding="utf-8", cwd=str(HERE))
        self.assertEqual(p.returncode, 0, p.stderr)
        info = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(info["reason"], "alive")
        self.assertEqual(info["node"], "sora")


if __name__ == "__main__":
    unittest.main(verbosity=2)
