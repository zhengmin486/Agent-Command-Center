#!/usr/bin/env python3
"""ACC 一键工作台测试（v1.9）：单实例守护、子进程崩溃自动重启、stop/status、登录自启。"""
from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

from test_acc_observe import ACC, ObserverTestCase


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _health(port: int) -> bool:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
    try:
        conn.request("GET", "/api/board")
        r = conn.getresponse()
        r.read(64)
        return r.status == 200
    except Exception:
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _wait(pred, timeout: float = 15.0, interval: float = 0.2):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = pred()
        except Exception:
            v = None
        if v:
            return v
        time.sleep(interval)
    return None


class WorkbenchTestCase(ObserverTestCase):
    def setUp(self):
        super().setUp()
        self.wb_dir = self.root / "wb"
        self.wb_log = self.root / "wb.log"
        self.wb_env = self.env.copy()
        self.wb_env["ACC_WORKBENCH_DIR"] = str(self.wb_dir)
        self.wb_env["ACC_WORKBENCH_LOG"] = str(self.wb_log)

    def acc_wb(self, *args, expect=0):
        p = subprocess.run([sys.executable, ACC, *args], env=self.wb_env, capture_output=True,
                           text=True, encoding="utf-8", timeout=30)
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败：\n{out}")
        return out

    def wb_status(self):
        return json.loads(self.acc_wb("workbench", "status", "--format", "json"))

    def test_start_idempotent_auto_restart_and_stop(self):
        port = _free_port()
        cmd = [sys.executable, ACC, "workbench", "--port", str(port), "--interval", "2",
               "--no-open", "--quiet"]
        proc = subprocess.Popen(cmd, env=self.wb_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8")
        try:
            ready = _wait(lambda: _health(port), timeout=20)
            log_tail = ""
            if not ready:
                if self.wb_log.exists():
                    log_tail = self.wb_log.read_text(encoding="utf-8", errors="replace")[-800:]
                self.fail(f"工作台未就绪；proc={proc.poll()}；日志：\n{log_tail}")

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                conn.request("GET", "/")
                resp = conn.getresponse()
                html = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("ACC 工作台", html)
                self.assertIn('data-live="1"', html)
            finally:
                conn.close()

            st = self.wb_status()
            self.assertTrue(st["running"], msg=st)
            self.assertTrue(st["pid"])
            self.assertIsNone(proc.poll())
            self.assertEqual(st["url"], f"http://127.0.0.1:{port}/")
            self.assertEqual(st["restarts"], 0)
            child_pid = st["child_pid"]
            self.assertTrue(child_pid)
            self.assertNotEqual(st["pid"], child_pid)

            # 再次执行：已有实例存活时不重复启动，直接成功返回。
            dup = subprocess.run([sys.executable, ACC, "workbench", "--port", str(port),
                                  "--no-open", "--quiet"], env=self.wb_env, capture_output=True,
                                 text=True, encoding="utf-8", timeout=15)
            self.assertEqual(dup.returncode, 0, msg=dup.stdout + dup.stderr)
            self.assertEqual(self.wb_status()["pid"], st["pid"])

            # 模拟 HTTP 子进程崩溃：守护应自动拉起新子进程并恢复健康。
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(child_pid), "/F"], capture_output=True)
            else:
                os.kill(int(child_pid), signal.SIGKILL)

            def restarted():
                if not _health(port):
                    return None
                s = self.wb_status()
                if s.get("running") and s.get("child_pid") and s.get("child_pid") != child_pid and s.get("restarts", 0) >= 1:
                    return s
                return None

            st2 = _wait(restarted, timeout=20)
            if not st2:
                tail = self.wb_log.read_text(encoding="utf-8", errors="replace")[-800:] if self.wb_log.exists() else ""
                self.fail(f"子进程崩溃后未自动恢复；status={self.wb_status()}；日志：\n{tail}")
            self.assertGreaterEqual(st2["restarts"], 1)

            out = self.acc_wb("workbench", "stop")
            self.assertIn("已停止", out)
            self.assertTrue(_wait(lambda: proc.poll() is not None, timeout=10), msg="守护进程未退出")
            self.assertTrue(_wait(lambda: not _health(port), timeout=5), msg="工作台端口仍在响应")
            st3 = self.wb_status()
            self.assertFalse(st3["running"])
        finally:
            if proc.poll() is None:
                try:
                    self.acc_wb("workbench", "stop", expect=0)
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
            if proc.stdout:
                proc.stdout.close()

    def test_autostart_enable_status_disable(self):
        reg_path = None
        if os.name == "nt":
            import winreg
            reg_path = "Software\\ACC-Workbench-Test-" + uuid.uuid4().hex
            self.wb_env["ACC_WORKBENCH_REG_PATH"] = reg_path
        else:
            self.wb_env["ACC_WORKBENCH_AUTOSTART_FILE"] = str(self.root / "acc-workbench.desktop")
        try:
            out = self.acc_wb("workbench", "autostart", "enable")
            self.assertIn("已开启工作台登录自启", out)
            st = self.wb_status()
            self.assertTrue(st["autostart"]["enabled"])
            self.assertIn("workbench --no-open --quiet", st["autostart"]["command"])
            self.assertEqual(st["autostart"]["location"],
                             (f"HKCU\\{reg_path}\\ACCWorkbench" if os.name == "nt"
                              else str(self.root / "acc-workbench.desktop")))
            out = self.acc_wb("workbench", "autostart", "status")
            self.assertIn("已开启", out)
            out = self.acc_wb("workbench", "autostart", "disable")
            self.assertIn("已关闭工作台登录自启", out)
            self.assertFalse(self.wb_status()["autostart"]["enabled"])
            events = self.acc_rows("SELECT type FROM events WHERE type='workbench.autostart'")
            self.assertEqual(len(events), 2)
        finally:
            if os.name == "nt" and reg_path:
                import winreg
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, reg_path)
                except OSError:
                    pass

    def test_non_loopback_requires_explicit_flag(self):
        out = self.acc_wb("workbench", "--host", "0.0.0.0", "--port", str(_free_port()), "--no-open",
                          expect=1)
        self.assertIn("--allow-remote", out)


if __name__ == "__main__":
    unittest.main()