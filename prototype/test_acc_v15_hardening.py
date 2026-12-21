#!/usr/bin/env python3
"""ACC v1.5 加固回归测试（标准库 unittest，临时 fixture）。

覆盖：
1. 并发 ID 分配（id_counters 原子自增）与删除后不复用；
2. 审批决定的并发 CAS（只有一个赢家）；
3. takeover apply 的审批原子消费（两个线程同时 apply 同一审批只成功一次）；
4. artifact verify 禁止自验 / 非 reviewer 拒绝 / reviewer 与 user 允许；
5. daemon 多源只读观察（WorkBuddy/WorkBuddy AI/ZCode/千问）：聚合、独立 observer、
   每源异常隔离、单源兼容。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc as kernel  # noqa: E402
import acc_daemon  # noqa: E402
import acc_takeover  # noqa: E402
from test_acc_observe import ObserverTestCase, _iso  # noqa: E402


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        self.env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"
        self.env["ACC_EXECUTOR_AUTOSPAWN"] = "0"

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

    def acc_rows(self, sql, params=()):
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def _connect(self):
        conn = sqlite3.connect(str(self.db), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn


class ConcurrencyHardeningTest(CliCase):
    def test_next_id_concurrent_connections_unique_and_no_reuse(self):
        self.run_acc("init")
        conn = self._connect()
        conn.execute("CREATE TABLE IF NOT EXISTS id_probe(id TEXT PRIMARY KEY)")
        conn.commit()
        conn.close()

        n_threads, per_thread = 8, 5
        barrier = threading.Barrier(n_threads)
        ids, errors = [], []
        lock = threading.Lock()

        def worker():
            c = None
            try:
                c = self._connect()
                barrier.wait(timeout=15)
                local = []
                for _ in range(per_thread):
                    nid = kernel.next_id(c, "id_probe", "T")
                    c.execute("INSERT INTO id_probe(id) VALUES(?)", (nid,))
                    c.commit()
                    local.append(nid)
                with lock:
                    ids.extend(local)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(f"{type(exc).__name__}: {exc}")
            finally:
                if c is not None:
                    c.close()

        threads = [threading.Thread(target=worker) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertEqual(len(ids), n_threads * per_thread)
        self.assertEqual(len(set(ids)), len(ids), msg=f"并发分配出现重复 ID：{sorted(ids)}")
        nums = sorted(int(x.split("-")[1]) for x in ids)
        self.assertEqual(nums, list(range(1, n_threads * per_thread + 1)))

        # 删除全部记录后不能复用旧 ID（旧 COUNT(*)+1 会回到 T-1）
        c = self._connect()
        try:
            c.execute("DELETE FROM id_probe")
            c.commit()
            nxt = kernel.next_id(c, "id_probe", "T")
            c.commit()
        finally:
            c.close()
        self.assertEqual(nxt, f"T-{n_threads * per_thread + 1}")

    def test_decide_approval_concurrent_only_one_wins(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "reviewer", "--name", "Reviewer", "--role", "reviewer")
        self.run_acc("work", "create", "--title", "并发审批", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb", "--ref", "wb-1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy",
                     "--attempt", "A-1", "--fence", "1", "--action", "run_shell",
                     "--scope", "repo:demo", "--risk", "medium")

        barrier = threading.Barrier(2)
        wins, errors = [], []
        lock = threading.Lock()

        def worker():
            c = self._connect()
            try:
                barrier.wait(timeout=15)
                ap = kernel.decide_approval(c, "AP-1", "approve", "reviewer", "并发决定", None)
                c.commit()
                with lock:
                    wins.append(ap["status"])
            except Exception as exc:  # noqa: BLE001
                c.rollback()
                with lock:
                    errors.append(str(exc))
            finally:
                c.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(len(wins), 1, msg=f"应当只有一个赢家：wins={wins} errors={errors}")
        self.assertEqual(len(errors), 1, msg=f"另一个线程应被条件更新拒绝：wins={wins} errors={errors}")
        self.assertEqual(self.acc_rows("SELECT status FROM approvals WHERE id='AP-1'")[0]["status"], "approved")
        approved_events = self.acc_rows("SELECT * FROM events WHERE type='approval.approved'")
        self.assertEqual(len(approved_events), 1, msg="并发决定不应写出多条 approval.approved 事件")

    def test_apply_takeover_concurrent_only_one_consumes(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "并发接管", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb-1", "--ref", "wb-1")
        self.run_acc("session", "register", "--agent", "workai", "--title", "workai 接手会话")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "process_exit", "--detail", "夹具失效")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1",
                     "--to-agent", "workai", "--verify-cmd", "python3 -m json.tool final.json")
        out = self.run_acc("takeover", "request", "--handoff", "H-1")
        m = re.search(r"(AP-\d+)", out)
        self.assertIsNotNone(m, msg=out)
        ap_id = m.group(1)
        ap = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.run_acc("approval", "ask", "--id", ap_id)
        self.run_acc("approval", "reply", "--id", ap_id, "--reply", "批准", "--fingerprint", ap["fingerprint"])

        barrier = threading.Barrier(2)
        wins, errors = [], []
        lock = threading.Lock()

        def worker():
            c = self._connect()
            try:
                barrier.wait(timeout=15)
                r = acc_takeover.apply_takeover(c, "H-1", ap_id)
                with lock:
                    wins.append(r)
            except Exception as exc:  # noqa: BLE001
                c.rollback()
                with lock:
                    errors.append(str(exc))
            finally:
                c.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(len(wins), 1, msg=f"同一审批只能被消费一次：wins={wins} errors={errors}")
        self.assertEqual(len(errors), 1, msg=f"失败方应被原子占位拒绝：wins={wins} errors={errors}")
        self.assertEqual(wins[0]["to_attempt"], "A-2")
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts WHERE status='running'")), 1)
        h = self.acc_rows("SELECT * FROM handoffs WHERE id='H-1'")[0]
        self.assertEqual(h["status"], "delivered")
        ap_after = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap_id,))[0]
        self.assertEqual(ap_after["consumed_by"], "takeover:H-1:A-2")
        applied_events = self.acc_rows("SELECT * FROM events WHERE type='takeover.applied'")
        self.assertEqual(len(applied_events), 1, msg="并发接管不应写出多条 takeover.applied 事件")


class ArtifactVerifyPermissionTest(CliCase):
    def setUp(self):
        super().setUp()
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "reviewer", "--name", "Reviewer", "--role", "reviewer")
        self.run_acc("agent", "add", "--id", "other", "--name", "Other", "--role", "executor")
        self.run_acc("work", "create", "--title", "产物核验权限", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb", "--ref", "wb-1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "artifact", "--attempt", "A-1", "--fence", "1", "--kind", "file",
                     "--locator", "final.json", "--desc", "最终文件")

    def test_executor_cannot_verify_work_artifact(self):
        err = self.run_acc("artifact", "verify", "--id", "ART-1", "--by", "workbuddy",
                           "--note", "自己核验", expect=1)
        self.assertIn("验收人", err)
        self.assertEqual(
            self.acc_rows("SELECT verification FROM artifacts WHERE id='ART-1'")[0]["verification"],
            "registered",
        )

    def test_reviewer_named_self_cannot_verify_own_artifact(self):
        # 即使把执行者登记为 reviewer，也不能核验自己 Attempt 的产物。
        self.run_acc("work", "create", "--title", "禁止自验", "--reviewer", "workbuddy")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb-2", "--ref", "wb-2")
        self.run_acc("attempt", "start", "--work", "W-2", "--session", "S-2")
        self.run_acc("attempt", "artifact", "--attempt", "A-2", "--fence", "1", "--kind", "file",
                     "--locator", "self.json", "--desc", "执行者自己的产物")
        err = self.run_acc("artifact", "verify", "--id", "ART-2", "--by", "workbuddy",
                           "--note", "自验", expect=1)
        self.assertIn("禁止自验", err)
        self.assertEqual(
            self.acc_rows("SELECT verification FROM artifacts WHERE id='ART-2'")[0]["verification"],
            "registered",
        )

    def test_non_reviewer_agent_rejected(self):
        err = self.run_acc("artifact", "verify", "--id", "ART-1", "--by", "other",
                           "--note", "越权核验", expect=1)
        self.assertIn("reviewer", err)
        self.assertEqual(
            self.acc_rows("SELECT verification FROM artifacts WHERE id='ART-1'")[0]["verification"],
            "registered",
        )

    def test_reviewer_and_user_can_verify(self):
        self.run_acc("artifact", "verify", "--id", "ART-1", "--by", "reviewer",
                     "--note", "核对 final.json")
        row = self.acc_rows("SELECT * FROM artifacts WHERE id='ART-1'")[0]
        self.assertEqual((row["verification"], row["verified_by"]), ("verified", "reviewer"))
        self.run_acc("artifact", "verify", "--id", "ART-1", "--by", "user", "--note", "本人复核")
        row = self.acc_rows("SELECT * FROM artifacts WHERE id='ART-1'")[0]
        self.assertEqual((row["verification"], row["verified_by"]), ("verified", "user"))


class ApprovalProofTypeTest(CliCase):
    def setUp(self):
        super().setUp()
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "reviewer", "--name", "Reviewer", "--role", "reviewer")
        self.run_acc("work", "create", "--title", "审批来源记录", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", "wb", "--ref", "wb-1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")

    def _request(self, action):
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy",
                     "--attempt", "A-1", "--fence", "1", "--action", action,
                     "--scope", "repo:demo", "--risk", "medium")

    def test_chat_cli_and_reviewer_decisions_record_distinct_proof_types(self):
        self._request("run_shell:chat")
        ap = self.acc_rows("SELECT * FROM approvals ORDER BY id DESC LIMIT 1")[0]
        self.run_acc("approval", "ask", "--id", ap["id"])
        self.run_acc("approval", "reply", "--id", ap["id"], "--reply", "批准",
                     "--fingerprint", ap["fingerprint"])
        row = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap["id"],))[0]
        self.assertEqual((row["decided_by"], row["proof_type"]), ("user", "chat_reported"))
        self.assertIn("proof_type：chat_reported", self.run_acc("approval", "show", "--id", ap["id"]))

        self._request("run_shell:user-cli")
        ap2 = self.acc_rows("SELECT * FROM approvals ORDER BY id DESC LIMIT 1")[0]
        self.run_acc("approval", "decide", "--id", ap2["id"], "--decision", "approve", "--by", "user")
        row2 = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap2["id"],))[0]
        self.assertEqual((row2["decided_by"], row2["proof_type"]), ("user", "user_cli"))

        self._request("run_shell:reviewer")
        ap3 = self.acc_rows("SELECT * FROM approvals ORDER BY id DESC LIMIT 1")[0]
        self.run_acc("approval", "decide", "--id", ap3["id"], "--decision", "approve", "--by", "reviewer")
        row3 = self.acc_rows("SELECT * FROM approvals WHERE id=?", (ap3["id"],))[0]
        self.assertEqual((row3["decided_by"], row3["proof_type"]), ("reviewer", "agent_reviewer"))


class HostUsageTest(CliCase):
    def setUp(self):
        super().setUp()
        for aid, name in (("zcode", "ZCode"), ("workbuddy", "WorkBuddy"),
                          ("qianwen", "千问"), ("doubao", "豆包")):
            self.run_acc("agent", "add", "--id", aid, "--name", name)

    def test_record_dedupe_summary_and_unknown_not_zero(self):
        out = self.run_acc(
            "usage", "record", "--agent", "zcode", "--source", "zcode.session_usage",
            "--adapter", "zcode-app-server", "--host", "ZCode", "--model", "glm-test",
            "--prompt-tokens", "600", "--completion-tokens", "400",
            "--cost", "0.5", "--confidence", "reported",
            "--dedupe-key", "zcode:sess-1:turn-1", "--evidence", '{"turn":"t1"}',
            "--format", "json",
        )
        first = json.loads(out)
        self.assertEqual(first["outcome"], "created")
        row = first["usage"]
        self.assertEqual(row["id"], "HU-1")
        self.assertEqual(row["total_tokens"], 1000, "未显式给 total 时由 prompt+completion 推导")
        self.assertEqual(row["cost_amount"], 0.5)

        # 幂等：同一 dedupe_key 且数值未变时跳过，不重复累计
        dup = json.loads(self.run_acc(
            "usage", "record", "--agent", "zcode", "--source", "zcode.session_usage",
            "--adapter", "zcode-app-server", "--host", "ZCode", "--model", "glm-test",
            "--prompt-tokens", "600", "--completion-tokens", "400",
            "--cost", "0.5", "--confidence", "reported",
            "--evidence", '{"turn":"t1"}',
            "--dedupe-key", "zcode:sess-1:turn-1", "--format", "json",
        ))
        self.assertEqual(dup["outcome"], "existing")
        self.assertEqual(dup["usage"]["id"], "HU-1")
        # 同一 dedupe_key 的累计值变化时更新同一行（不新增记录）
        upd = json.loads(self.run_acc(
            "usage", "record", "--agent", "zcode", "--source", "zcode.session_usage",
            "--adapter", "zcode-app-server", "--host", "ZCode", "--model", "glm-test",
            "--prompt-tokens", "700", "--completion-tokens", "500",
            "--cost", "0.5", "--confidence", "reported",
            "--evidence", '{"turn":"t1","v":2}',
            "--dedupe-key", "zcode:sess-1:turn-1", "--format", "json",
        ))
        self.assertEqual(upd["outcome"], "updated")
        self.assertEqual(upd["usage"]["id"], "HU-1")
        self.assertEqual(upd["usage"]["total_tokens"], 1200)
        self.assertEqual(len(self.acc_rows("SELECT * FROM host_usage WHERE agent_id='zcode'")), 1)

        # 第二条：只有 token，没有 cost → 该 Agent 汇总为 partial
        self.run_acc(
            "usage", "record", "--agent", "zcode", "--source", "zcode.session_usage",
            "--total-tokens", "500", "--confidence", "reported",
            "--dedupe-key", "zcode:sess-1:turn-2",
        )
        # 千问：显式 unknown 记录（token/cost 都留空，不写 0）
        self.run_acc(
            "usage", "record", "--agent", "qianwen", "--source", "manual",
            "--confidence", "unknown", "--note", "宿主暂未暴露 usage",
        )
        # 豆包：没有任何 host_usage 记录

        summary = json.loads(self.run_acc("usage", "summary", "--format", "json"))
        agents = {a["agent_id"]: a for a in summary["agents"]}
        self.assertEqual(agents["zcode"]["status"], "partial")
        self.assertEqual(agents["zcode"]["tokens"], 1700)
        self.assertEqual(agents["zcode"]["cost"], 0.5)
        self.assertEqual(agents["zcode"]["rows"], 2)
        self.assertEqual(agents["qianwen"]["status"], "unknown")
        self.assertIsNone(agents["qianwen"]["tokens"])
        self.assertIsNone(agents["qianwen"]["cost"])
        unknown_ids = {u["agent_id"] for u in summary["unknown_agents"]}
        self.assertEqual(unknown_ids, {"workbuddy", "doubao"})
        totals = summary["totals"]
        self.assertEqual(totals["tokens"], 1700)
        self.assertEqual(totals["cost"], 0.5)
        self.assertFalse(totals["tokens_complete"], "存在 unknown Agent 时合计不得标完整")
        self.assertFalse(totals["cost_complete"])
        self.assertEqual(totals["agents_unknown"], 2)

    def test_record_validation_rejects_negative_and_unknown_agent(self):
        self.run_acc("usage", "record", "--agent", "zcode", "--source", "manual",
                     "--total-tokens", "-1", expect=1)
        self.run_acc("usage", "record", "--agent", "no-such-agent", "--source", "manual",
                     "--total-tokens", "10", expect=1)
        self.run_acc("usage", "record", "--agent", "zcode", "--source", "manual",
                     "--confidence", "bogus", expect=1)
        self.assertEqual(self.acc_rows("SELECT COUNT(*) AS n FROM host_usage")[0]["n"], 0)

    def test_list_and_metrics_report_include_host_usage(self):
        self.run_acc(
            "usage", "record", "--agent", "zcode", "--source", "zcode.session_usage",
            "--adapter", "zcode-app-server", "--host", "ZCode", "--model", "glm-test",
            "--prompt-tokens", "100", "--completion-tokens", "50",
            "--cost", "0.25", "--cost-is-estimate", "--confidence", "estimated",
            "--work", "W-1", "--dedupe-key", "zcode:sess-2:turn-1",
        )
        rows = json.loads(self.run_acc("usage", "list", "--agent", "zcode", "--format", "json"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["total_tokens"], 150)
        self.assertEqual(rows[0]["cost_is_estimate"], 1)
        self.assertEqual(rows[0]["evidence"], None)

        rep = json.loads(self.run_acc("metrics", "report", "--format", "json"))
        self.assertEqual(rep["version"], kernel.ACC_VERSION)
        hu = rep["host_usage"]
        self.assertNotIn("error", hu)
        zcode = {a["agent_id"]: a for a in hu["agents"]}["zcode"]
        self.assertEqual((zcode["tokens"], zcode["cost"], zcode["status"]), (150, 0.25, "known"))
        self.assertIn("qianwen", {u["agent_id"] for u in hu["unknown_agents"]})

        text = self.run_acc("metrics", "report")
        self.assertIn("宿主用量 zcode", text)
        self.assertIn("unknown（无记录，不按 0 计）", text)
        text_summary = self.run_acc("usage", "summary")
        self.assertIn("unknown 不按 0 计", text_summary)
        self.assertIn("unknown", text_summary)


class MultiSourceDaemonTest(ObserverTestCase):
    """daemon 多源只读观察：复用 ObserverTestCase 的 WorkBuddy fixture，再补另外三个源。"""

    def setUp(self):
        super().setUp()
        self._make_wbai_fixture()
        self._make_zcode_fixture()
        self._make_qianwen_fixture()

    def _make_wbai_fixture(self):
        self.wbai_home = self.root / "wbai-home"
        self.wbai_projects = self.wbai_home / "projects"
        self.wbai_projects.mkdir(parents=True)
        self.wbai_db = self.wbai_home / "workbuddy.db"
        conn = sqlite3.connect(str(self.wbai_db))
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, title TEXT, status TEXT, cwd TEXT,"
                     " created TEXT, updated TEXT, last_activity TEXT, deleted_at TEXT)")
        conn.execute("CREATE TABLE session_turn_interruptions(session_id TEXT, reason_code TEXT, created_at TEXT)")
        now = time.time()
        conn.executemany(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?)",
            [
                ("wbai-normal", "AI 正常会话", "active", "D:/demo",
                 _iso(now - 3600), _iso(now - 300), _iso(now - 300), None),
                ("wbai-cancel", "AI 取消会话", "active", "D:/demo",
                 _iso(now - 3600), _iso(now - 200), _iso(now - 200), None),
            ],
        )
        conn.execute("INSERT INTO session_turn_interruptions VALUES (?,?,?)",
                     ("wbai-cancel", "user_cancelled", _iso(now - 200)))
        conn.commit()
        conn.close()
        pdir = self.wbai_projects / "D-demo"
        pdir.mkdir()
        self._write_jsonl(pdir / "wbai-normal.jsonl", [
            {"timestamp": self.now_ms - 1000, "type": "assistant", "role": "assistant",
             "status": "completed", "providerData": {"error": False}},
            {"timestamp": self.now_ms - 500, "type": "acp-terminal-state", "stopReason": "end_turn"},
        ])
        self._write_jsonl(pdir / "wbai-cancel.jsonl", [
            {"timestamp": self.now_ms - 1000, "type": "assistant", "role": "assistant",
             "status": "incomplete", "providerData": {"error": True}},
            {"timestamp": self.now_ms - 500, "type": "acp-terminal-state", "stopReason": "cancelled"},
        ])

    def _make_zcode_fixture(self):
        self.zcode_home = self.root / "zcode-home"
        self.zcode_db = self.zcode_home / "cli" / "db" / "db.sqlite"
        self.zcode_db.parent.mkdir(parents=True)
        conn = sqlite3.connect(str(self.zcode_db))
        conn.executescript("""
            CREATE TABLE session(id TEXT PRIMARY KEY, title TEXT, directory TEXT, last_outcome TEXT,
                time_created INTEGER, time_updated INTEGER, time_archived INTEGER, time_deleted INTEGER);
            CREATE TABLE turn_usage(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, turn_id TEXT,
                status TEXT, started_at INTEGER, completed_at INTEGER, cancelled_by_user INTEGER,
                error_type TEXT, error_code TEXT);
            CREATE TABLE model_usage(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, status TEXT,
                started_at INTEGER, completed_at INTEGER, error_message TEXT);
            CREATE TABLE message(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, data TEXT,
                time_created INTEGER);
            CREATE TABLE session_runtime_presence(session_id TEXT, owner_id TEXT, process_id INTEGER);
        """)
        now = self.now_ms
        conn.executemany(
            "INSERT INTO session(id,title,directory,last_outcome,time_created,time_updated,"
            "time_archived,time_deleted) VALUES (?,?,?,?,?,?,NULL,NULL)",
            [
                ("sess-done", "ZCode 正常完成", "D:/demo", "completed", now - 3600_000, now - 300_000),
                ("sess-quota", "ZCode 余额不足", "D:/demo", "error", now - 3600_000, now - 200_000),
            ],
        )
        conn.executemany(
            "INSERT INTO turn_usage(session_id,turn_id,status,started_at,completed_at,cancelled_by_user,"
            "error_type,error_code) VALUES (?,?,?,?,?,?,?,?)",
            [
                ("sess-done", "t1", "completed", now - 400_000, now - 300_000, 0, None, None),
                ("sess-quota", "t2", "error", now - 300_000, now - 200_000, 0, "unknown_error", "UNKNOWN_ERROR"),
            ],
        )
        conn.executemany(
            "INSERT INTO model_usage(session_id,status,started_at,completed_at,error_message)"
            " VALUES (?,?,?,?,?)",
            [
                ("sess-done", "completed", now - 400_000, now - 300_000, None),
                ("sess-quota", "error", now - 300_000, now - 200_000, "余额不足，请充值后重试"),
            ],
        )
        conn.commit()
        conn.close()

    def _make_qianwen_fixture(self):
        self.qianwen_home = self.root / "qianwen-home"
        project_dir = self.qianwen_home / "profile1" / "projects" / "proj1" / "sessions"
        project_dir.mkdir(parents=True)
        now = time.time()
        threads = [
            {"id": "qw-done", "title": "千问正常", "createdAt": _iso(now - 3600),
             "lastActiveAt": _iso(now - 300), "messageCount": 4, "model": "qwen-test"},
            {"id": "qw-error", "title": "千问失败", "createdAt": _iso(now - 3600),
             "lastActiveAt": _iso(now - 200), "messageCount": 2, "model": "qwen-test"},
        ]
        (project_dir / "sessions.json").write_text(
            json.dumps({"schemaVersion": 3, "threads": threads}, ensure_ascii=False), encoding="utf-8")
        events = {
            "qw-done": [
                {"timestamp": _iso(now - 320), "type": "turn_started", "payload": {}},
                {"timestamp": _iso(now - 300), "type": "turn_completed",
                 "payload": {"status": "completed", "finishedAt": _iso(now - 300)}},
            ],
            "qw-error": [
                {"timestamp": _iso(now - 220), "type": "turn_started", "payload": {}},
                {"timestamp": _iso(now - 200), "type": "turn_completed",
                 "payload": {"status": "error", "errorMessage": "余额不足"}},
            ],
        }
        for tid, items in events.items():
            d = project_dir / tid
            d.mkdir()
            self._write_jsonl(d / "thread-events.jsonl", items)

    def _daemon(self, *extra):
        out = self.run_acc(
            "daemon", "run",
            "--home", str(self.home), "--db", str(self.wb_db), "--projects-dir", str(self.projects),
            "--workbuddy-ai-home", str(self.wbai_home),
            "--zcode-home", str(self.zcode_home), "--zcode-db", str(self.zcode_db),
            "--qianwen-home", str(self.qianwen_home),
            "--observer-id", "test-multi",
            "--since-hours", "24", "--stale-seconds", "900", "--active-seconds", "120",
            "--interval", "0.1", "--once", "--format", "json", *extra,
        )
        lines = [ln for ln in out.splitlines() if ln.strip().startswith("{")]
        self.assertTrue(lines, msg=f"daemon 未输出 JSON：\n{out}")
        return json.loads(lines[-1])

    def test_daemon_all_sources_aggregates_and_isolates_agents(self):
        rec = self._daemon("--source", "all", "--no-auto-handoff", "--no-request-approval",
                           "--no-auto-apply")
        scan = rec["scan"]
        self.assertEqual([s["source"] for s in scan["sources"]],
                         ["workbuddy", "workbuddy-ai", "zcode", "qianwen"])
        self.assertEqual(scan["llm_calls"], 0)
        self.assertEqual(scan["errors"], 0)
        self.assertEqual(scan["sessions_scanned"], 3 + 2 + 2 + 2)
        by_src = {s["source"]: s for s in scan["sources"]}
        for src in ("workbuddy", "workbuddy-ai", "zcode", "qianwen"):
            self.assertEqual(by_src[src]["observer_id"], f"test-multi:{src}")
            self.assertIsNone(by_src[src]["error"])
            self.assertGreaterEqual(by_src[src]["sessions_scanned"], 2)
        self.assertEqual({s["source"] for s in scan["sessions"]},
                         {"workbuddy", "workbuddy-ai", "zcode", "qianwen"})

        observed_via = [r["observed_via"] for r in self.acc_rows(
            "SELECT DISTINCT observed_via FROM observed_sessions ORDER BY observed_via")]
        self.assertEqual(observed_via, ["qianwen-local-v1", "workbuddy-ai-local-v1",
                                        "workbuddy-local-v1", "zcode-local-v1"])
        agents = {r["id"]: r for r in self.acc_rows("SELECT * FROM agents")}
        self.assertEqual(agents["workbuddy-ai"]["adapter"], "workbuddy-ai-local-v1")
        self.assertEqual(agents["workbuddy-ai"]["product"], "WorkBuddy AI")
        self.assertEqual(agents["zcode"]["adapter"], "zcode-local-v1")
        self.assertEqual(agents["zcode"]["product"], "ZCode")
        self.assertEqual(agents["qianwen"]["adapter"], "qianwen-local-v1")
        self.assertEqual(agents["qianwen"]["product"], "千问")

        status = json.loads(self.run_acc("daemon", "status", "--observer-id", "test-multi",
                                         "--format", "json"))
        self.assertEqual(status["status"], "stopped")
        self.assertEqual(status["sources"], ["workbuddy", "workbuddy-ai", "zcode", "qianwen"])
        self.assertEqual(status["cycles_total"], 1)

        before = self.acc_rows(
            "SELECT COUNT(*) AS n FROM events WHERE type NOT LIKE 'daemon.%'")[0]["n"]
        rec2 = self._daemon("--source", "all", "--no-auto-handoff", "--no-request-approval",
                            "--no-auto-apply")
        after = self.acc_rows(
            "SELECT COUNT(*) AS n FROM events WHERE type NOT LIKE 'daemon.%'")[0]["n"]
        self.assertEqual(rec2["scan"]["events_emitted"], 0)
        self.assertEqual(after, before)

    def test_daemon_missing_source_is_isolated_with_note(self):
        rec = self._daemon(
            "--source", "workbuddy", "--source", "workbuddy-ai",
            "--workbuddy-ai-home", str(self.root / "missing-wbai"),
            "--no-auto-handoff", "--no-request-approval", "--no-auto-apply",
        )
        scan = rec["scan"]
        by_src = {s["source"]: s for s in scan["sources"]}
        self.assertEqual(by_src["workbuddy"]["sessions_scanned"], 3)
        self.assertEqual(by_src["workbuddy"]["errors"], 0)
        self.assertEqual(by_src["workbuddy-ai"]["sessions_scanned"], 0)
        self.assertEqual(by_src["workbuddy-ai"]["errors"], 1)
        self.assertIn("读取 WorkBuddy 数据源失败", by_src["workbuddy-ai"]["note"])
        self.assertEqual(scan["sessions_scanned"], 3)
        self.assertIn("workbuddy-ai", scan["note"])

    def test_daemon_exception_in_one_source_does_not_block_others(self):
        args = kernel.build_parser().parse_args([
            "daemon", "run",
            "--source", "workbuddy", "--source", "zcode",
            "--home", str(self.home), "--db", str(self.wb_db), "--projects-dir", str(self.projects),
            "--zcode-home", str(self.zcode_home), "--zcode-db", str(self.zcode_db),
            "--observer-id", "test-multi-exc", "--interval", "0.1", "--max-cycles", "1",
            "--format", "json", "--no-auto-handoff", "--no-request-approval", "--no-auto-apply",
        ])
        old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        buf = io.StringIO()
        try:
            conn = kernel.connect()
            original = acc_daemon._scan_source

            def flaky(c, cfg, a, **kw):
                if cfg["source"] == "zcode":
                    raise RuntimeError("模拟 zcode 故障")
                return original(c, cfg, a, **kw)

            try:
                with mock.patch.object(acc_daemon, "_scan_source", side_effect=flaky):
                    with contextlib.redirect_stdout(buf):
                        rc = acc_daemon.run_daemon(conn, args)
            finally:
                conn.close()
        finally:
            if old_db is None:
                os.environ.pop("ACC_DB", None)
            else:
                os.environ["ACC_DB"] = old_db
        self.assertEqual(rc, 0)
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip().startswith("{")]
        self.assertTrue(lines, msg=f"daemon 未输出 JSON：\n{buf.getvalue()}")
        rec = json.loads(lines[-1])
        by_src = {s["source"]: s for s in rec["scan"]["sources"]}
        self.assertIsNone(by_src["workbuddy"]["error"])
        self.assertEqual(by_src["workbuddy"]["sessions_scanned"], 3)
        self.assertIn("模拟 zcode 故障", by_src["zcode"]["error"])
        self.assertEqual(rec["scan"]["sessions_scanned"], 3)
        self.assertEqual(rec["scan"]["errors"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
