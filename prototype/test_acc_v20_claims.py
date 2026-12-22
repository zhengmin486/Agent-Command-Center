#!/usr/bin/env python3
"""ACC v1.20 工作项认领与乐观锁测试（claim / release / version / CAS）。"""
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
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc as kernel  # noqa: E402
import acc_claims  # noqa: E402

ACC = str(HERE / "acc.py")


class WorkClaimsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        self.cli("agent", "add", "--id", "exec-1", "--name", "Executor 1", "--role", "executor")
        self.cli("agent", "add", "--id", "exec-2", "--name", "Executor 2", "--role", "executor")
        self.cli("agent", "add", "--id", "rev-1", "--name", "Reviewer 1", "--role", "reviewer")
        self.cli("session", "register", "--agent", "exec-1", "--title", "s1")
        self.cli("session", "register", "--agent", "exec-2", "--title", "s2")
        self.cli("work", "create", "--title", "实现登录", "--reviewer", "rev-1")

    def tearDown(self):
        if self.old_db is None:
            os.environ.pop("ACC_DB", None)
        else:
            os.environ["ACC_DB"] = self.old_db
        self.tmp.cleanup()

    def cli(self, *args, expect=0):
        p = subprocess.run([sys.executable, ACC, *args], env=os.environ.copy(),
                           capture_output=True, text=True, encoding="utf-8")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败：\n{out}")
        return out

    def conn(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        return c

    def work_row(self, wid="W-1"):
        conn = self.conn()
        try:
            return dict(conn.execute("SELECT * FROM work_items WHERE id=?", (wid,)).fetchone())
        finally:
            conn.close()

    # ---------------- claim / renewal / overlap ----------------

    def test_claim_basic_renew_and_conflict(self):
        out = json.loads(self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1",
                                  "--session", "S-1", "--ttl-minutes", "30", "--note", "开始实现",
                                  "--format", "json"))
        self.assertEqual(out["id"], "C-1")
        self.assertEqual(out["status"], "active")
        self.assertFalse(out["renewed"])
        self.assertEqual(out["version"], 2)
        self.assertEqual(self.work_row()["version"], 2)

        # 同一 Agent 重复认领 = 续租，不产生第二条 active claim
        renew = json.loads(self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1",
                                    "--ttl-minutes", "120", "--format", "json"))
        self.assertTrue(renew["renewed"])
        self.assertEqual(renew["id"], "C-1")
        self.assertEqual(renew["version"], 3)
        c = kernel.connect()
        try:
            self.assertEqual(len(acc_claims.list_claims(c, work_id="W-1")), 1)
        finally:
            c.close()

        # 另一个 Agent 不能重叠认领
        err = self.cli("work", "claim", "--work", "W-1", "--agent", "exec-2", expect=1)
        self.assertIn("已被 exec-1 认领", err)
        self.assertEqual(self.work_row()["version"], 3)

    def test_release_then_other_agent_can_claim(self):
        self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1")
        # 指定错误 Agent 释放会失败
        err = self.cli("work", "release", "--work", "W-1", "--agent", "exec-2", expect=1)
        self.assertIn("没有匹配的 active 认领", err)
        released = json.loads(self.cli("work", "release", "--work", "W-1", "--agent", "exec-1",
                                       "--note", "交接给 exec-2", "--format", "json"))
        self.assertEqual(released["status"], "released")
        self.assertEqual(released["version"], 3)
        # 释放后可以被另一个 Agent 认领
        c2 = json.loads(self.cli("work", "claim", "--work", "W-1", "--agent", "exec-2", "--format", "json"))
        self.assertEqual(c2["id"], "C-2")
        self.assertEqual(c2["agent_id"], "exec-2")
        self.assertEqual(c2["version"], 4)
        # --all 能看到历史
        all_claims = json.loads(self.cli("work", "claims", "--work", "W-1", "--all", "--format", "json"))
        self.assertEqual({c["status"] for c in all_claims["claims"]}, {"active", "released"})

    def test_expired_lease_is_reclaimed(self):
        self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1")
        conn = self.conn()
        conn.execute("UPDATE work_claims SET lease_expires_at='2000-01-01T00:00:00Z' WHERE id='C-1'")
        conn.commit()
        conn.close()
        # 过期后 exec-2 可以认领，旧 claim 标 expired
        c2 = json.loads(self.cli("work", "claim", "--work", "W-1", "--agent", "exec-2", "--format", "json"))
        self.assertEqual(c2["id"], "C-2")
        conn = self.conn()
        old = conn.execute("SELECT status, release_reason FROM work_claims WHERE id='C-1'").fetchone()
        conn.close()
        self.assertEqual(old["status"], "expired")
        self.assertEqual(old["release_reason"], "lease_expired")

    # ---------------- optimistic lock ----------------

    def test_expected_version_rejects_stale_claim_and_attempt(self):
        # 当前 version=1；先用错误版本认领 → 冲突
        err = self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1",
                       "--expected-version", "99", expect=1)
        self.assertIn("版本冲突", err)
        self.assertEqual(self.work_row()["version"], 1)
        # 正确版本认领后 version=2
        self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1", "--expected-version", "1")
        self.assertEqual(self.work_row()["version"], 2)
        # 旧版本（1）再启动 Attempt → 冲突，且不会创建 Attempt
        err = self.cli("attempt", "start", "--work", "W-1", "--session", "S-1",
                       "--expected-version", "1", expect=1)
        self.assertIn("版本冲突", err)
        conn = self.conn()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        conn.close()
        # 用最新版本 2 启动成功 → version=3，work 状态 in_progress
        self.cli("attempt", "start", "--work", "W-1", "--session", "S-1", "--expected-version", "2")
        w = self.work_row()
        self.assertEqual(w["status"], "in_progress")
        self.assertEqual(w["version"], 3)

    def test_full_flow_versions_and_accept_reject_cas(self):
        # start → complete（in_review）→ reject（open）→ start → complete → accept（done）
        self.cli("attempt", "start", "--work", "W-1", "--session", "S-1", "--expected-version", "1")
        self.assertEqual(self.work_row()["version"], 2)
        self.cli("attempt", "complete", "--attempt", "A-1", "--fence", "1", "--summary", "第一版")
        self.assertEqual(self.work_row()["status"], "in_review")
        self.assertEqual(self.work_row()["version"], 3)

        # 拒绝用旧版本 2 → 冲突，状态保持 in_review
        err = self.cli("work", "reject", "--work", "W-1", "--agent", "rev-1", "--note", "缺测试",
                       "--expected-version", "2", expect=1)
        self.assertIn("版本冲突", err)
        self.assertEqual(self.work_row()["status"], "in_review")
        # 用版本 3 退回 → open，version=4
        self.cli("work", "reject", "--work", "W-1", "--agent", "rev-1", "--note", "缺测试",
                 "--expected-version", "3")
        self.assertEqual(self.work_row()["status"], "open")
        self.assertEqual(self.work_row()["version"], 4)

        self.cli("attempt", "start", "--work", "W-1", "--session", "S-1", "--expected-version", "4")
        self.assertEqual(self.work_row()["version"], 5)
        self.cli("attempt", "complete", "--attempt", "A-2", "--fence", "2", "--summary", "补测试")
        self.assertEqual(self.work_row()["version"], 6)

        err = self.cli("work", "accept", "--work", "W-1", "--agent", "rev-1",
                       "--expected-version", "5", expect=1)
        self.assertIn("版本冲突", err)
        self.cli("work", "accept", "--work", "W-1", "--agent", "rev-1", "--expected-version", "6")
        w = self.work_row()
        self.assertEqual(w["status"], "done")
        self.assertEqual(w["version"], 7)
        # done 后不能再认领
        err = self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1", expect=1)
        self.assertIn("已完成", err)

    def test_fail_bumps_version(self):
        self.cli("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.assertEqual(self.work_row()["version"], 2)
        self.cli("attempt", "fail", "--attempt", "A-1", "--fence", "1", "--reason", "agent_unresponsive",
                 "--detail", "超时")
        w = self.work_row()
        self.assertEqual(w["status"], "blocked")
        self.assertEqual(w["version"], 3)

    # ---------------- show / claims / migration ----------------

    def test_show_json_and_status_include_version(self):
        self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1")
        state = json.loads(self.cli("work", "show", "--work", "W-1", "--format", "json"))
        self.assertEqual(state["version"], 2)
        self.assertEqual(len(state["claims"]), 1)
        self.assertEqual(state["claims"][0]["agent_id"], "exec-1")
        status_out = self.cli("status", "--work", "W-1")
        self.assertIn("v2", status_out)
        list_out = self.cli("work", "list")
        self.assertIn("version", list_out)

    def test_old_database_gets_version_and_claims_table(self):
        # 模拟 v1.19 的旧库：work_items 没有 version 列
        old = self.root / "old.db"
        c = sqlite3.connect(old)
        c.executescript("""
        CREATE TABLE work_items (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, goal TEXT, acceptance TEXT,
          acceptance_checks TEXT, status TEXT DEFAULT 'open', reviewer TEXT,
          created_at TEXT, updated_at TEXT
        );
        INSERT INTO work_items(id,title,status,created_at,updated_at)
          VALUES('W-1','旧工作项','open','2026-12-20T00:00:00Z','2026-12-20T00:00:00Z');
        """)
        c.commit()
        c.close()
        os.environ["ACC_DB"] = str(old)
        try:
            conn = kernel.connect()
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(work_items)").fetchall()}
                self.assertIn("version", cols)
                w = conn.execute("SELECT version FROM work_items WHERE id='W-1'").fetchone()
                self.assertEqual(w["version"], 1)
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                self.assertIn("work_claims", tables)
            finally:
                conn.close()
        finally:
            os.environ["ACC_DB"] = str(self.db)

    def test_unknown_agent_or_invalid_ttl_rejected(self):
        err = self.cli("work", "claim", "--work", "W-1", "--agent", "ghost", expect=1)
        self.assertIn("Agent 不存在", err)
        err = self.cli("work", "claim", "--work", "W-1", "--agent", "exec-1", "--ttl-minutes", "0", expect=1)
        self.assertIn("大于 0", err)
        err = self.cli("work", "claim", "--work", "W-9", "--agent", "exec-1", expect=1)
        self.assertIn("工作项不存在", err)


if __name__ == "__main__":
    unittest.main()