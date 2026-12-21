#!/usr/bin/env python3
"""ACC v1.1 首批 6 个 Agent 本地只读观察适配器测试（合成 fixture，不碰真实数据源）。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FirstBatchCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        self.env["ACC_QIANWEN_PROCESS_ALIVE"] = "1"
        self.now_ms = int(time.time() * 1000)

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


class TestWorkBuddyAIProfile(FirstBatchCase):
    def setUp(self):
        super().setUp()
        self.home = self.root / ".workbuddy-ai"
        self.projects = self.home / "projects"
        self.projects.mkdir(parents=True)
        self.wb_db = self.home / "workbuddy.db"
        conn = sqlite3.connect(str(self.wb_db))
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
        pdir = self.projects / "D-demo"
        pdir.mkdir()
        for sid, events in {
            "wbai-normal": [
                {"timestamp": self.now_ms - 1000, "type": "assistant", "role": "assistant",
                 "status": "completed", "providerData": {"error": False}},
                {"timestamp": self.now_ms - 500, "type": "acp-terminal-state", "stopReason": "end_turn"},
            ],
            "wbai-cancel": [
                {"timestamp": self.now_ms - 1000, "type": "assistant", "role": "assistant",
                 "status": "incomplete", "providerData": {"error": True}},
                {"timestamp": self.now_ms - 500, "type": "acp-terminal-state", "stopReason": "cancelled"},
            ],
        }.items():
            (pdir / f"{sid}.jsonl").write_text(
                "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")

    def test_workbuddy_ai_scan_uses_dedicated_adapter_and_product(self):
        out = self.run_acc(
            "observe", "workbuddy-ai", "--home", str(self.home), "--observer-id", "test-wbai",
            "--since-hours", "24", "--format", "json",
        )
        result = json.loads(out)
        self.assertEqual(result["adapter"], "workbuddy-ai-local-v1")
        self.assertEqual(result["sessions_scanned"], 2)
        by_id = {s["external_session_id"]: s for s in result["sessions"]}
        self.assertEqual(by_id["wbai-normal"]["classification"], "completed_normal")
        self.assertEqual(by_id["wbai-cancel"]["classification"], "needs_takeover")
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        agent = dict(conn.execute("SELECT * FROM agents WHERE id='workbuddy-ai'").fetchone())
        self.assertEqual(agent["product"], "WorkBuddy AI")
        self.assertEqual(agent["adapter"], "workbuddy-ai-local-v1")
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM sessions WHERE external_ref='wbai-normal'").fetchall()]
        conn.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_product"], "WorkBuddy AI")
        self.assertEqual(rows[0]["observed_via"], "workbuddy-ai-local-v1")

    def test_ai_profile_rejects_domestic_workbuddy_agent_id(self):
        out = self.run_acc(
            "observe", "workbuddy-ai", "--home", str(self.home), "--agent", "workbuddy",
            "--format", "json", expect=1,
        )
        self.assertIn("workbuddy", out)


class TestZCodeObserver(FirstBatchCase):
    def setUp(self):
        super().setUp()
        self.home = self.root / "zcode-home"
        self.db_path = self.home / "cli" / "db" / "db.sqlite"
        self.db_path.parent.mkdir(parents=True)
        conn = sqlite3.connect(str(self.db_path))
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
        sessions = [
            ("sess-done", "ZCode 正常完成", "D:/demo", "completed", now - 3600_000, now - 300_000),
            ("sess-quota", "ZCode 余额不足", "D:/demo", "error", now - 3600_000, now - 200_000),
            ("sess-stale", "ZCode 卡住", "D:/demo", None, now - 7200_000, now - 3600_000),
            ("sess-run", "ZCode 运行中", "D:/demo", None, now - 1000_000, now - 1000),
            ("sess-idle", "ZCode 空闲", "D:/demo", None, now - 300_000, now - 60_000),
        ]
        conn.executemany(
            "INSERT INTO session(id,title,directory,last_outcome,time_created,time_updated,"
            "time_archived,time_deleted) VALUES (?,?,?,?,?,?,NULL,NULL)", sessions)
        conn.executemany(
            "INSERT INTO turn_usage(session_id,turn_id,status,started_at,completed_at,cancelled_by_user,"
            "error_type,error_code) VALUES (?,?,?,?,?,?,?,?)",
            [
                ("sess-done", "t1", "completed", now - 400_000, now - 300_000, 0, None, None),
                ("sess-quota", "t2", "error", now - 300_000, now - 200_000, 0, "unknown_error", "UNKNOWN_ERROR"),
                ("sess-stale", "t3", "running", now - 3600_000, None, 0, None, None),
                ("sess-run", "t4", "running", now - 1000, None, 0, None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO model_usage(session_id,status,started_at,completed_at,error_message)"
            " VALUES (?,?,?,?,?)",
            [
                ("sess-done", "completed", now - 400_000, now - 300_000, None),
                ("sess-quota", "error", now - 300_000, now - 200_000, "余额不足，请充值后重试"),
                ("sess-run", "completed", now - 2_000, now - 1_000, None),
            ],
        )
        conn.execute(
            "INSERT INTO message(session_id,data,time_created) VALUES (?,?,?)",
            ("sess-quota", json.dumps({"role": "assistant", "error": {"message": "余额不足，请充值"}},
                                      ensure_ascii=False), now - 200_000),
        )
        conn.execute("INSERT INTO session_runtime_presence(session_id,owner_id,process_id) VALUES (?,?,?)",
                     ("sess-run", "owner-1", os.getpid()))
        conn.commit()
        conn.close()

    def observe(self, *extra):
        out = self.run_acc(
            "observe", "zcode", "--home", str(self.home), "--db", str(self.db_path),
            "--observer-id", "test-zcode", "--since-hours", "24", "--stale-seconds", "900",
            "--active-seconds", "120", "--format", "json", *extra,
        )
        return json.loads(out)

    def test_classification_and_zero_llm(self):
        result = self.observe()
        self.assertEqual(result["adapter"], "zcode-local-v1")
        self.assertEqual(result["llm_calls"], 0)
        self.assertEqual(result["errors"], 0)
        by_id = {s["external_session_id"]: s for s in result["sessions"]}
        self.assertEqual(by_id["sess-done"]["classification"], "completed_normal")
        self.assertEqual(by_id["sess-quota"]["classification"], "needs_takeover")
        self.assertEqual(by_id["sess-quota"]["failure_reason"], "quota_exhausted")
        self.assertEqual(by_id["sess-stale"]["classification"], "stale")
        self.assertEqual(by_id["sess-run"]["classification"], "running")
        self.assertEqual(by_id["sess-idle"]["classification"], "idle")
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute(
            "SELECT * FROM observed_sessions WHERE external_session_id='sess-quota'").fetchone())
        conn.close()
        self.assertEqual(row["source_product"], "ZCode")
        self.assertEqual(row["observed_via"], "zcode-local-v1")
        evidence = json.loads(row["evidence"])
        self.assertIn("余额不足", evidence["error_message"])
        self.assertEqual(evidence["last_outcome"], "error")

    def test_second_scan_emits_no_duplicate_events(self):
        first = self.observe()
        self.assertGreater(first["events_emitted"], 0)
        conn = sqlite3.connect(str(self.db))
        before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        conn.close()
        second = self.observe()
        conn = sqlite3.connect(str(self.db))
        after = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        conn.close()
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(after, before)

    def test_auto_handoff_for_quota_failure(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "zcode", "--name", "ZCode")
        self.run_acc("work", "create", "--title", "ZCode 接管工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "zcode", "--title", "quota", "--ref", "sess-quota")
        conn = sqlite3.connect(str(self.db))
        sid = conn.execute(
            "SELECT id FROM sessions WHERE agent_id='zcode' AND external_ref='sess-quota'").fetchone()[0]
        conn.close()
        self.run_acc("attempt", "start", "--work", "W-1", "--session", sid)
        result = self.observe("--auto-handoff")
        self.assertEqual(result["takeover_handoffs"], 1)
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        attempt = dict(conn.execute("SELECT * FROM attempts WHERE session_id=?", (sid,)).fetchone())
        handoff = dict(conn.execute("SELECT * FROM handoffs").fetchone())
        conn.close()
        self.assertEqual(attempt["status"], "failed")
        self.assertEqual(attempt["failure_reason"], "quota_exhausted")
        self.assertEqual(handoff["status"], "draft")
        self.assertEqual(handoff["to_agent"], "workbuddy")


class TestQianwenObserver(FirstBatchCase):
    def setUp(self):
        super().setUp()
        self.home = self.root / "qianwen-home"
        self.project_dir = self.home / "profile1" / "projects" / "proj1" / "sessions"
        self.project_dir.mkdir(parents=True)
        now = time.time()
        threads = [
            {"id": "qw-done", "title": "千问正常", "createdAt": _iso(now - 3600),
             "lastActiveAt": _iso(now - 300), "messageCount": 4, "model": "qwen-test"},
            {"id": "qw-error", "title": "千问失败", "createdAt": _iso(now - 3600),
             "lastActiveAt": _iso(now - 200), "messageCount": 2, "model": "qwen-test"},
            {"id": "qw-stale", "title": "千问卡住", "createdAt": _iso(now - 7200),
             "lastActiveAt": _iso(now - 3600), "messageCount": 1, "model": "qwen-test"},
            {"id": "qw-run", "title": "千问运行中", "createdAt": _iso(now - 60),
             "lastActiveAt": _iso(now - 10), "messageCount": 1, "model": "qwen-test"},
        ]
        (self.project_dir / "sessions.json").write_text(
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
            "qw-stale": [
                {"timestamp": _iso(now - 3600), "type": "turn_started", "payload": {}},
            ],
            "qw-run": [
                {"timestamp": _iso(now - 10), "type": "turn_started", "payload": {}},
            ],
        }
        for tid, items in events.items():
            d = self.project_dir / tid
            d.mkdir()
            (d / "thread-events.jsonl").write_text(
                "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")

    def observe(self):
        out = self.run_acc(
            "observe", "qianwen", "--home", str(self.home), "--observer-id", "test-qw",
            "--since-hours", "24", "--stale-seconds", "900", "--active-seconds", "120",
            "--format", "json",
        )
        return json.loads(out)

    def test_classification_and_jsonl_read_only(self):
        result = self.observe()
        self.assertEqual(result["adapter"], "qianwen-local-v1")
        self.assertEqual(result["llm_calls"], 0)
        self.assertEqual(result["errors"], 0)
        self.assertGreater(result["bytes_read"], 0)
        by_id = {s["external_session_id"]: s for s in result["sessions"]}
        self.assertEqual(by_id["qw-done"]["classification"], "completed_normal")
        self.assertEqual(by_id["qw-error"]["classification"], "needs_takeover")
        self.assertEqual(by_id["qw-error"]["failure_reason"], "quota_exhausted")
        self.assertEqual(by_id["qw-stale"]["classification"], "stale")
        self.assertEqual(by_id["qw-run"]["classification"], "running")

    def test_second_scan_no_duplicate_events(self):
        self.observe()
        conn = sqlite3.connect(str(self.db))
        before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        conn.close()
        second = self.observe()
        conn = sqlite3.connect(str(self.db))
        after = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        conn.close()
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(after, before)

    def test_incremental_event_read_and_partial_line(self):
        sys.path.insert(0, str(HERE))
        import acc_observe_qianwen as qw
        old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        qw._READ_CACHE.clear()
        conn = qw.kernel.connect()
        try:
            kwargs = dict(home=self.home, project_filter=None, observer_id="inc-qw",
                          agent_id="qianwen", since_hours=24, stale_seconds=900,
                          active_seconds=120, max_sessions=200)
            first = qw.scan_once(conn, **kwargs)
            self.assertGreater(first["bytes_read"], 0)
            second = qw.scan_once(conn, **kwargs)
            self.assertEqual(second["bytes_read"], 0)

            # qw-run 追加 turn_completed：先写半行（不能误解析），再补全
            ev_path = self.project_dir / "qw-run" / "thread-events.jsonl"
            now = time.time()
            full_line = json.dumps({"timestamp": _iso(now), "type": "turn_completed",
                                    "payload": {"status": "completed", "finishedAt": _iso(now)}},
                                   ensure_ascii=False) + "\n"
            half = len(full_line) // 2
            with ev_path.open("a", encoding="utf-8", newline="") as fh:
                fh.write(full_line[:half])
            partial = qw.scan_once(conn, **kwargs)
            by_id = {s["external_session_id"]: s for s in partial["sessions"]}
            self.assertEqual(by_id["qw-run"]["classification"], "running")
            with ev_path.open("a", encoding="utf-8", newline="") as fh:
                fh.write(full_line[half:])
            done = qw.scan_once(conn, **kwargs)
            by_id = {s["external_session_id"]: s for s in done["sessions"]}
            self.assertEqual(by_id["qw-run"]["classification"], "completed_normal")
            self.assertLessEqual(done["bytes_read"], len(full_line.encode("utf-8")))
        finally:
            conn.close()
            qw._READ_CACHE.clear()
            if old_db is None:
                os.environ.pop("ACC_DB", None)
            else:
                os.environ["ACC_DB"] = old_db

    def _add_thread(self, thread: dict, events: list):
        path = self.project_dir / "sessions.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["threads"].append(thread)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        d = self.project_dir / thread["id"]
        d.mkdir()
        (d / "thread-events.jsonl").write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")

    def _observed(self, external_id: str) -> dict:
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute(
            "SELECT * FROM observed_sessions WHERE external_session_id=?", (external_id,)).fetchone())
        conn.close()
        row["evidence"] = json.loads(row["evidence"] or "{}")
        return row

    def test_host_restart_after_unfinished_turn_marks_takeover(self):
        log = self.home / "state" / "logs" / "qwen-agent.log"
        log.parent.mkdir(parents=True)
        now = time.time()
        log.write_text(
            f"{_iso(now - 7200)} [info] [boot] start() called\n"
            f"{_iso(now - 60)} [info] [boot] start() called\n",
            encoding="utf-8",
        )
        result = self.observe()
        by_id = {s["external_session_id"]: s for s in result["sessions"]}
        stale = by_id["qw-stale"]
        self.assertEqual(stale["classification"], "needs_takeover")
        self.assertEqual(stale["failure_reason"], "process_exit")
        row = self._observed("qw-stale")
        self.assertEqual(row["confidence"], "high")
        ev = row["evidence"]
        self.assertEqual(ev["interruption_kind"], "host_restart")
        self.assertEqual(ev["boot_generation"], 2)
        self.assertIn("boot #2", row["failure_detail"])
        # 启动早于本次 boot 的进行中会话（最后事件在 boot 之后）不应被误判
        self.assertEqual(by_id["qw-run"]["classification"], "running")

    def test_long_running_tool_timeout_keeps_running(self):
        now = time.time()
        last = now - 1500
        self._add_thread(
            {"id": "qw-longtool", "title": "千问长命令", "createdAt": _iso(now - 3600),
             "lastActiveAt": _iso(last), "messageCount": 1, "model": "qwen-test"},
            [
                {"timestamp": _iso(last), "type": "turn_started", "promptSeq": 7, "payload": {}},
                {"timestamp": _iso(last), "type": "tool_execution_started", "promptSeq": 7,
                 "payload": {"callId": "call_long", "toolName": "Bash",
                             "input": {"command": "du -sh", "timeout_ms": 3000000}}},
            ],
        )
        result = self.observe()
        by_id = {s["external_session_id"]: s for s in result["sessions"]}
        row = by_id["qw-longtool"]
        self.assertEqual(row["classification"], "running")
        self.assertEqual(self._observed("qw-longtool")["confidence"], "medium")
        ev = self._observed("qw-longtool")["evidence"]
        self.assertEqual(ev["prompt_seq"], 7)
        self.assertEqual(ev["last_tool_name"], "Bash")
        self.assertEqual(ev["effective_stale_seconds"], 3030)
        self.assertEqual(len(ev["active_tools"]), 1)
        self.assertEqual(ev["active_tools"][0]["timeout_ms"], 3000000)

    def test_process_not_running_marks_unfinished_turn_takeover(self):
        self.env["ACC_QIANWEN_PROCESS_ALIVE"] = "0"
        result = self.observe()
        by_id = {s["external_session_id"]: s for s in result["sessions"]}
        stale = by_id["qw-stale"]
        self.assertEqual(stale["classification"], "needs_takeover")
        self.assertEqual(stale["failure_reason"], "process_exit")
        ev = self._observed("qw-stale")["evidence"]
        self.assertEqual(ev["interruption_kind"], "process_exit")
        self.assertIs(ev["process_alive"], False)
        # 刚启动/仍在 active 阈值内的会话保持 running，不因进程探测抖动误判
        self.assertEqual(by_id["qw-run"]["classification"], "running")


class TestFirstBatchProbe(FirstBatchCase):
    def _sqlite(self, path: Path, script: str, rows_sql: str = ""):
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        conn.executescript(script)
        if rows_sql:
            conn.executescript(rows_sql)
        conn.commit()
        conn.close()

    def test_probe_reports_ready_and_encrypted_sources(self):
        home = self.root / "home"
        appdata = home / "AppData" / "Roaming"
        localappdata = home / "AppData" / "Local"
        schema = ("CREATE TABLE sessions(id TEXT PRIMARY KEY, title TEXT, status TEXT, cwd TEXT,"
                  " created TEXT, updated TEXT, last_activity TEXT, deleted_at TEXT);")
        self._sqlite(home / ".workbuddy" / "workbuddy.db", schema,
                     "INSERT INTO sessions VALUES ('w1','t','completed','D:/x','','','',NULL);")
        self._sqlite(home / ".workbuddy-ai" / "workbuddy.db", schema,
                     "INSERT INTO sessions VALUES ('w2','t','active','D:/x','','','',NULL);")
        zpath = home / ".zcode" / "cli" / "db" / "db.sqlite"
        self._sqlite(zpath, "CREATE TABLE session(id TEXT PRIMARY KEY, title TEXT);",
                     "INSERT INTO session VALUES ('z1','t');")
        qsession = localappdata / "Qianwen" / "User Data" / "qwen-agent" / "p" / "projects" / "pr" / "sessions"
        qsession.mkdir(parents=True)
        (qsession / "sessions.json").write_text(json.dumps(
            {"threads": [{"id": "q1", "title": "t", "lastActiveAt": _iso(time.time())}]}), encoding="utf-8")
        (qsession / "q1").mkdir()
        (qsession / "q1" / "thread-events.jsonl").write_text("", encoding="utf-8")
        doubao_db = localappdata / "Doubao" / "User Data" / "sdk_storage" / "x" / "messages.db"
        doubao_db.parent.mkdir(parents=True)
        doubao_db.write_bytes(b"not-a-plaintext-sqlite-file")
        trae_db = appdata / "Trae CN" / "ModularData" / "ai-agent" / "database.db"
        trae_db.parent.mkdir(parents=True)
        trae_db.write_bytes(b"not-a-plaintext-sqlite-file")

        out = self.run_acc(
            "observe", "first-batch", "--home", str(home), "--appdata", str(appdata),
            "--localappdata", str(localappdata), "--format", "json",
        )
        result = json.loads(out)
        self.assertEqual(result["scope"], "first-batch-6")
        self.assertEqual(result["llm_calls"], 0)
        self.assertEqual(result["summary"], {"total": 6, "ready": 4, "encrypted": 2,
                                             "missing": 0, "other": 0})
        rows = {r["agent_id"]: r for r in result["agents"]}
        self.assertEqual(rows["workbuddy"]["status"], "ready")
        self.assertEqual(rows["workbuddy-ai"]["adapter"], "workbuddy-ai-local-v1")
        self.assertEqual(rows["zcode"]["status"], "ready")
        self.assertEqual(rows["qianwen"]["threads_declared"], 1)
        self.assertEqual(rows["doubao"]["status"], "encrypted")
        self.assertEqual(rows["trae-cn"]["status"], "encrypted")


if __name__ == "__main__":
    unittest.main(verbosity=2)