#!/usr/bin/env python3
"""ACC v1.7 本地环境补丁账本测试（合成 fixture，不碰真实宿主文件）。"""
from __future__ import annotations

import hashlib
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


class PatchCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        self.env["ACC_QIANWEN_PROCESS_ALIVE"] = "1"
        self.run_acc("agent", "add", "--id", "qianwen", "--name", "千问")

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

    def _files(self):
        target = self.root / "app" / "bundle.asar"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"patched-bundle-bytes")
        version_dir = self.root / "app" / "5.5.0.349"
        version_dir.mkdir()
        backup = self.root / "backup.asar"
        backup.write_bytes(b"original-bundle-bytes")
        script = self.root / "apply_patch.py"
        script.write_text("# idempotent patch script\n", encoding="utf-8")
        return target, version_dir, backup, script

    def _add(self, target, version_marker, backup=None, script=None, extra=()):
        args = ["patch", "add", "--agent", "qianwen", "--name", "qw-asar-fix",
                "--target", str(target), "--baseline-version", "5.5.0.349",
                "--version-marker", str(version_marker), "--format", "json", *extra]
        if backup:
            args += ["--rollback-backup", str(backup)]
        if script:
            args += ["--patch-script", str(script)]
        return json.loads(self.run_acc(*args))

    def _events(self, type_=None):
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        if type_:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM events WHERE type=? ORDER BY rowid", (type_,)).fetchall()]
        else:
            rows = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY rowid").fetchall()]
        conn.close()
        for r in rows:
            r["payload"] = json.loads(r["payload"] or "{}")
        return rows

    def test_patch_lifecycle_and_events(self):
        target, version_dir, backup, script = self._files()
        added = self._add(target, version_dir, backup, script, ["--idempotent-check", "python apply_patch.py"])
        self.assertEqual(added["id"], "P-1")
        self.assertEqual(added["status"], "verified")
        self.assertEqual(added["patched_sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertEqual(len(self._events("patch.registered")), 1)

        listed = json.loads(self.run_acc("patch", "list", "--agent", "qianwen", "--format", "json"))
        self.assertEqual(len(listed["patches"]), 1)
        self.assertEqual(listed["patches"][0]["status"], "verified")
        self.assertEqual(listed["patches"][0]["rollback_backup"], str(backup))

        checked = json.loads(self.run_acc("patch", "check", "--format", "json"))
        self.assertEqual(checked["checked"], 1)
        self.assertEqual(checked["invalidated"], [])

        # 模拟升级/覆盖：目标文件 sha256 变化 → stale + patch.invalidated 事件
        target.write_bytes(b"new-version-without-patch")
        checked = json.loads(self.run_acc("patch", "check", "--format", "json"))
        self.assertEqual(checked["patches"][0]["status"], "stale")
        self.assertEqual(len(checked["invalidated"]), 1)
        self.assertIn("apply_patch.py", checked["invalidated"][0]["detail"])
        invalid = self._events("patch.invalidated")
        self.assertEqual(len(invalid), 1)
        self.assertEqual(invalid[0]["payload"]["patch"], "P-1")
        self.assertEqual(invalid[0]["payload"]["previous"], "verified")
        self.assertEqual(invalid[0]["payload"]["status"], "stale")

        # 重复校验不重复发事件
        before = len(self._events())
        again = json.loads(self.run_acc("patch", "check", "--format", "json"))
        self.assertEqual(again["patches"][0]["status"], "stale")
        self.assertFalse(again["patches"][0]["event_emitted"])
        self.assertEqual(len(self._events()), before)

        # 重打补丁恢复期望 sha → verified + patch.verified 事件
        target.write_bytes(b"patched-bundle-bytes")
        recovered = json.loads(self.run_acc("patch", "check", "--format", "json"))
        self.assertEqual(recovered["patches"][0]["status"], "verified")
        self.assertEqual(recovered["invalidated"], [])
        self.assertEqual(len(self._events("patch.verified")), 1)

    def test_version_change_and_missing_target(self):
        target, _version_dir, backup, script = self._files()
        marker = self.root / "version.txt"
        marker.write_text("5.5.0.349\n", encoding="utf-8")
        added = self._add(target, marker, backup, script)
        self.assertEqual(added["status"], "verified")

        marker.write_text("5.6.0.0\n", encoding="utf-8")
        checked = json.loads(self.run_acc("patch", "check", "--format", "json"))
        row = checked["patches"][0]
        self.assertEqual(row["status"], "version_changed")
        self.assertEqual(row["current_version"], "5.6.0.0")
        self.assertIn("当前版本=5.6.0.0", row["detail"])

        marker.write_text("5.5.0.349\n", encoding="utf-8")
        target.unlink()
        checked = json.loads(self.run_acc("patch", "check", "--format", "json"))
        row = checked["patches"][0]
        self.assertEqual(row["status"], "missing")
        self.assertIn("目标文件不存在", row["detail"])

    def test_qianwen_observe_surfaces_patch_invalidation(self):
        target, version_dir, backup, script = self._files()
        self._add(target, version_dir, backup, script)
        home = self.root / "qwen-home"
        home.mkdir()
        first = json.loads(self.run_acc("observe", "qianwen", "--home", str(home),
                                        "--observer-id", "test-patch", "--format", "json"))
        self.assertEqual(first["patches_checked"], 1)
        self.assertEqual(first["patches_invalidated"], [])

        target.write_bytes(b"replaced-after-upgrade")
        second = json.loads(self.run_acc("observe", "qianwen", "--home", str(home),
                                         "--observer-id", "test-patch", "--format", "json"))
        self.assertEqual(second["patches_checked"], 1)
        self.assertEqual(len(second["patches_invalidated"]), 1)
        self.assertEqual(second["patches_invalidated"][0]["id"], "P-1")
        self.assertEqual(second["patches_invalidated"][0]["status"], "stale")
        self.assertGreaterEqual(second["events_emitted"], 1)
        self.assertEqual(len(self._events("patch.invalidated")), 1)

        # 状态未再变化：不再产生新事件
        third = json.loads(self.run_acc("observe", "qianwen", "--home", str(home),
                                        "--observer-id", "test-patch", "--format", "json"))
        self.assertEqual(len(third["patches_invalidated"]), 1)
        self.assertEqual(third["events_emitted"], 0)
        self.assertEqual(len(self._events("patch.invalidated")), 1)

    def test_patch_add_rejects_duplicate_and_missing_target(self):
        missing = self.root / "no-such-file.asar"
        out = self.run_acc("patch", "add", "--agent", "qianwen", "--name", "bad",
                           "--target", str(missing), expect=1)
        self.assertIn("目标文件不存在", out)

        target, version_dir, backup, script = self._files()
        self._add(target, version_dir, backup, script)
        out = self.run_acc("patch", "add", "--agent", "qianwen", "--name", "qw-asar-fix",
                           "--target", str(target), expect=1)
        self.assertIn("同名补丁", out)

        self.run_acc("patch", "remove", "--id", "P-1")
        listed = json.loads(self.run_acc("patch", "list", "--format", "json"))
        self.assertEqual(listed["patches"], [])
        self.assertEqual(len(self._events("patch.removed")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)