#!/usr/bin/env python3
"""ACC v0.11 本地只读观察层端到端测试（标准库 unittest，临时 WorkBuddy fixture）。"""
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
NORMAL = "a1b2c3d4"
CANCELLED = "redacted-session-01"
STALE = "d4e5f6a7"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ObserverTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.home = self.root / "wb-home"
        self.wb_db = self.home / "workbuddy.db"
        self.projects = self.home / "projects"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        self.now_ms = int(time.time() * 1000)
        self._make_fixture()

    def tearDown(self):
        self.tmp.cleanup()

    def _make_fixture(self):
        self.projects.mkdir(parents=True)
        conn = sqlite3.connect(str(self.wb_db))
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, title TEXT, status TEXT, cwd TEXT,"
                     " created TEXT, updated TEXT, last_activity TEXT, deleted_at TEXT)")
        conn.execute("CREATE TABLE session_turn_interruptions(session_id TEXT, reason_code TEXT, created_at TEXT)")
        now = time.time()
        conn.executemany(
            "INSERT INTO sessions(id,title,status,cwd,created,updated,last_activity,deleted_at) VALUES (?,?,?,?,?,?,?,?)",
            [
                (NORMAL, "正常完结会话", "completed", "D:/projects/demo", _iso(now - 7200), _iso(now - 1000), _iso(now - 1000), None),
                (CANCELLED, "被取消会话", "working", "D:/projects/demo", _iso(now - 7200), _iso(now - 1000), _iso(now - 1000), None),
                (STALE, "久未活动会话", "working", "D:/projects/demo", _iso(now - 72000), _iso(now - 3600), _iso(now - 3600), None),
            ],
        )
        conn.execute("INSERT INTO session_turn_interruptions(session_id,reason_code,created_at) VALUES (?,?,?)",
                     (CANCELLED, "user_cancelled", _iso(now - 1000)))
        conn.commit()
        conn.close()

        project_dir = self.projects / "D-projects-demo"
        project_dir.mkdir()
        self._write_jsonl(project_dir / f"{NORMAL}.jsonl", [
            {"timestamp": self.now_ms - 2000, "type": "assistant", "role": "assistant", "status": "completed",
             "providerData": {"error": False}},
            {"timestamp": self.now_ms - 1000, "type": "acp-terminal-state", "stopReason": "end_turn"},
        ])
        self._write_jsonl(project_dir / f"{CANCELLED}.jsonl", [
            {"timestamp": self.now_ms - 3000, "type": "assistant", "role": "assistant", "status": "incomplete",
             "providerData": {"error": True}},
            {"timestamp": self.now_ms - 1000, "type": "acp-terminal-state", "stopReason": "cancelled"},
        ])
        self._write_jsonl(project_dir / f"{STALE}.jsonl", [
            {"timestamp": self.now_ms - 3602000, "type": "assistant", "role": "assistant", "status": "completed",
             "providerData": {"error": False}},
        ])

    @staticmethod
    def _write_jsonl(path: Path, events):
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")

    def run_acc(self, *args, expect=0):
        p = subprocess.run([sys.executable, ACC, *args], env=self.env, capture_output=True,
                           text=True, encoding="utf-8")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败但成功了：\n{out}")
        return out

    def observe(self, *extra):
        out = self.run_acc(
            "observe", "workbuddy", "--home", str(self.home), "--db", str(self.wb_db),
            "--projects-dir", str(self.projects), "--observer-id", "test-observer",
            "--since-hours", "24", "--stale-seconds", "900", "--active-seconds", "120",
            "--format", "json", *extra,
        )
        return json.loads(out)

    def acc_rows(self, sql, params=()):
        conn = sqlite3.connect(str(self.db))
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()


class TestObserverIdentity(ObserverTestCase):
    def test_same_external_id_does_not_overwrite_other_product(self):
        self.run_acc("agent", "add", "--id", "workbuddy-ai", "--name", "WorkBuddy AI", "--role", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy-ai", "--title", "AI 同名会话", "--ref", NORMAL)
        before = self.acc_rows("SELECT * FROM sessions WHERE agent_id='workbuddy-ai'")[0]

        result = self.observe()
        self.assertEqual(result["sessions_scanned"], 3)
        rows = self.acc_rows("SELECT * FROM sessions WHERE external_ref=? ORDER BY agent_id", (NORMAL,))
        self.assertEqual(len(rows), 2)
        ai_after = [r for r in rows if r["agent_id"] == "workbuddy-ai"][0]
        self.assertEqual(ai_after["title"], before["title"])
        self.assertIsNone(ai_after["source_product"])
        self.assertIsNone(ai_after["observed_via"])
        wb = [r for r in rows if r["agent_id"] == "workbuddy"][0]
        self.assertEqual(wb["source_product"], "WorkBuddy")
        self.assertEqual(wb["observed_via"], "workbuddy-local-v1")
        agent = self.acc_rows("SELECT * FROM agents WHERE id='workbuddy'")[0]
        self.assertEqual(agent["host"], "local-pc")
        self.assertEqual(agent["adapter"], "workbuddy-local-v1")
        self.assertEqual(agent["data_source"], str(self.wb_db))

    def test_refuses_workbuddy_ai_home(self):
        self.run_acc("observe", "workbuddy", "--home", str(self.root / ".workbuddy-ai"), expect=1)


class TestObserverClassification(ObserverTestCase):
    def test_terminal_signals_and_stale_threshold(self):
        result = self.observe()
        classified = {s["external_session_id"]: s for s in result["sessions"]}
        self.assertEqual(classified[NORMAL]["classification"], "completed_normal")
        self.assertEqual(classified[NORMAL]["confidence"], "high")
        self.assertEqual(classified[CANCELLED]["classification"], "needs_takeover")
        self.assertEqual(classified[CANCELLED]["stop_reason"], "cancelled")
        self.assertEqual(classified[STALE]["classification"], "stale")
        self.assertEqual(result["llm_calls"], 0)

        observed = {r["external_session_id"]: r for r in self.acc_rows("SELECT * FROM observed_sessions")}
        self.assertEqual(observed[NORMAL]["confidence"], "high")
        self.assertEqual(observed[CANCELLED]["failure_reason"], "other")
        self.assertIn("stopReason=cancelled", observed[CANCELLED]["failure_detail"])
        self.assertIsNone(observed[STALE]["failure_reason"])
        evidence = json.loads(observed[NORMAL]["evidence"])
        self.assertNotIn("providerData", json.dumps(evidence, ensure_ascii=False))
        self.assertNotIn("正常完结会话", json.dumps(evidence, ensure_ascii=False))


class TestObserverIncremental(ObserverTestCase):
    def test_second_scan_reads_zero_bytes_and_emits_no_events(self):
        first = self.observe()
        before = len(self.acc_rows("SELECT seq FROM events"))
        self.assertGreater(first["files_read"], 0)
        self.assertGreater(first["bytes_read"], 0)
        second = self.observe()
        after = len(self.acc_rows("SELECT seq FROM events"))
        self.assertEqual(second["files_read"], 0)
        self.assertEqual(second["bytes_read"], 0)
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(after, before)


class TestObserverAttemptLinkage(ObserverTestCase):
    def _prepare_work(self, wid, ref):
        self.run_acc("work", "create", "--title", f"工作项 {wid}", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", ref, "--ref", ref)
        self.run_acc("attempt", "start", "--work", wid, "--session", self._session_id(ref))

    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def test_completed_normal_failed_and_stale_linkage(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer")
        self._prepare_work("W-1", NORMAL)
        self._prepare_work("W-2", CANCELLED)
        self._prepare_work("W-3", STALE)

        self.observe()
        attempts = {a["session_id"]: a for a in self.acc_rows("SELECT * FROM attempts")}
        self.assertEqual(attempts[self._session_id(NORMAL)]["status"], "delivered")
        self.assertEqual(attempts[self._session_id(CANCELLED)]["status"], "failed")
        self.assertEqual(attempts[self._session_id(CANCELLED)]["failure_reason"], "other")
        self.assertEqual(attempts[self._session_id(STALE)]["status"], "running")

        works = {w["id"]: w for w in self.acc_rows("SELECT * FROM work_items")}
        self.assertEqual(works["W-1"]["status"], "in_review")
        self.assertEqual(works["W-2"]["status"], "blocked")
        self.assertEqual(works["W-3"]["status"], "in_progress")

        events = self.acc_rows("SELECT type,payload FROM events")
        auto = [e for e in events if "adapter_observation" in e["payload"]]
        types = {e["type"] for e in auto}
        self.assertIn("attempt.completed", types)
        self.assertIn("attempt.failed", types)
        self.assertIn("failure.detected", types)


class TestObserverAutoHandoff(ObserverTestCase):
    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def _work_with_cancelled(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("work", "create", "--title", "自动接管工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

    def test_prepares_draft_handoff_for_available_executor_and_is_idempotent(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "自动接管工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

        # 先不开启开关：Attempt 照常失败，但不应产生交接包。
        default_result = self.observe()
        self.assertEqual(default_result["takeover_handoffs"], 0)
        self.assertEqual(self.acc_rows("SELECT * FROM handoffs"), [])
        failed = self.acc_rows("SELECT * FROM attempts WHERE work_id='W-1'")[0]
        self.assertEqual(failed["status"], "failed")

        first = self.observe("--auto-handoff")
        self.assertEqual(first["takeover_handoffs"], 1)
        cancelled = [s for s in first["sessions"] if s["external_session_id"] == CANCELLED][0]
        self.assertEqual(cancelled["takeover_proposals"][0]["status"], "prepared")
        handoffs = self.acc_rows("SELECT * FROM handoffs")
        self.assertEqual(len(handoffs), 1)
        h = handoffs[0]
        self.assertEqual(h["status"], "draft")
        self.assertEqual(h["work_id"], "W-1")
        self.assertEqual(h["from_attempt"], failed["id"])
        self.assertEqual(h["to_agent"], "workai")
        payload = json.loads(h["payload"])
        self.assertEqual(payload["source"]["observer_id"], "test-observer")
        self.assertEqual(payload["source"]["external_session_id"], CANCELLED)
        self.assertTrue(payload["from"]["failure"].startswith("other"))
        self.assertEqual(payload["to"]["agent"], "workai")
        self.assertIn("next_steps", payload)
        self.assertIn("acceptance_checks", payload)
        self.assertEqual(self.acc_rows("SELECT COUNT(*) AS n FROM work_items")[0]["n"], 1)
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts WHERE work_id='W-1'")), 1)
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")

        second = self.observe("--auto-handoff")
        self.assertEqual(second["takeover_handoffs"], 0)
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(len(self.acc_rows("SELECT * FROM handoffs")), 1)
        takeover_events = self.acc_rows(
            "SELECT * FROM events WHERE type='takeover.handoff_prepared'")
        self.assertEqual(len(takeover_events), 1)

    def test_records_unassigned_event_when_no_executor_candidate(self):
        self._work_with_cancelled()
        result = self.observe("--auto-handoff")
        self.assertEqual(result["takeover_handoffs"], 0)
        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        proposal = cancelled["takeover_proposals"][0]
        self.assertEqual(proposal["status"], "unassigned")
        self.assertEqual(proposal["reason"], "no_available_executor")
        self.assertEqual(self.acc_rows("SELECT * FROM handoffs"), [])
        events = self.acc_rows("SELECT * FROM events WHERE type='takeover.unassigned'")
        self.assertEqual(len(events), 1)
        self.assertEqual(json.loads(events[0]["payload"])["source"], "adapter_observation")
        second = self.observe("--auto-handoff")
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(len(self.acc_rows("SELECT * FROM events WHERE type='takeover.unassigned'")), 1)

    def test_skips_unavailable_quota_candidate(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "自动接管工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE agents SET quota_state='exhausted' WHERE id='workai'")
        conn.commit()
        conn.close()
        result = self.observe("--auto-handoff")
        self.assertEqual(result["takeover_handoffs"], 0)
        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        self.assertEqual(cancelled["takeover_proposals"][0]["status"], "unassigned")
        self.assertEqual(self.acc_rows("SELECT * FROM handoffs"), [])


class TestObserverAutoRequestApproval(ObserverTestCase):
    def _session_id(self, ref):
        rows = self.acc_rows("SELECT id FROM sessions WHERE external_ref=? AND agent_id='workbuddy'", (ref,))
        return rows[-1]["id"]

    def _prepare_cancelled_work(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "自动审批工作项", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", self._session_id(CANCELLED))

    def test_auto_creates_pending_approval_and_reuses_without_duplicates(self):
        self._prepare_cancelled_work()
        first = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(first["takeover_handoffs"], 1)
        self.assertEqual(first["takeover_approvals_created"], 1)
        self.assertEqual(first["takeover_approvals_reused"], 0)
        self.assertEqual(first["takeover_approvals_skipped"], 0)
        cancelled = [s for s in first["sessions"] if s["external_session_id"] == CANCELLED][0]
        proposal = cancelled["takeover_proposals"][0]
        self.assertEqual(proposal["status"], "prepared")
        self.assertEqual(proposal["approval"]["outcome"], "created")
        self.assertEqual(proposal["approval"]["approval_id"], "AP-1")
        self.assertEqual(proposal["approval"]["approval_status"], "pending")

        approvals = self.acc_rows("SELECT * FROM approvals")
        self.assertEqual(len(approvals), 1)
        ap = approvals[0]
        self.assertEqual(ap["action"], "takeover.execute")
        self.assertEqual(ap["status"], "pending")
        self.assertEqual(ap["work_id"], "W-1")
        self.assertEqual(ap["agent_id"], "workai")
        self.assertEqual(ap["requested_by"], "test-observer")
        self.assertEqual(json.loads(ap["payload"])["handoff"], "H-1")
        # 自动审批仍然只是 pending：交接包与工作项不被自动推进。
        self.assertEqual(self.acc_rows("SELECT status FROM handoffs WHERE id='H-1'")[0]["status"], "draft")
        self.assertEqual(self.acc_rows("SELECT status FROM work_items WHERE id='W-1'")[0]["status"], "blocked")
        self.assertEqual(len(self.acc_rows("SELECT * FROM attempts WHERE work_id='W-1'")), 1)
        self.assertEqual(len(self.acc_rows(
            "SELECT * FROM events WHERE type='approval.requested'")), 1)
        self.assertEqual(len(self.acc_rows(
            "SELECT * FROM events WHERE type='takeover.requested'")), 1)

        second = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(second["takeover_approvals_created"], 0)
        self.assertEqual(second["takeover_approvals_reused"], 1)
        self.assertEqual(second["takeover_approvals_skipped"], 0)
        self.assertEqual(second["events_emitted"], 0)
        self.assertEqual(len(self.acc_rows("SELECT * FROM approvals")), 1)
        cancelled2 = [s for s in second["sessions"] if s["external_session_id"] == CANCELLED][0]
        self.assertEqual(cancelled2["takeover_proposals"][0]["status"], "existing")
        self.assertEqual(cancelled2["takeover_proposals"][0]["approval"]["outcome"], "reused")
        self.assertEqual(cancelled2["takeover_proposals"][0]["approval"]["approval_id"], "AP-1")

    def test_rejected_approval_is_not_retried(self):
        self._prepare_cancelled_work()
        self.observe("--auto-handoff", "--request-approval")
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE approvals SET status='rejected', decided_by='user', decision_note='测试拒绝'"
                     " WHERE id='AP-1'")
        conn.commit()
        conn.close()

        result = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(result["takeover_approvals_created"], 0)
        self.assertEqual(result["takeover_approvals_reused"], 0)
        self.assertEqual(result["takeover_approvals_skipped"], 1)
        self.assertEqual(result["events_emitted"], 0)
        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        approval = cancelled["takeover_proposals"][0]["approval"]
        self.assertEqual(approval["outcome"], "skipped")
        self.assertEqual(approval["reason"], "prior_rejected")
        approvals = self.acc_rows("SELECT * FROM approvals")
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["status"], "rejected")
        self.assertEqual(len(self.acc_rows(
            "SELECT * FROM events WHERE type='takeover.requested'")), 1)

    def test_expired_approval_is_not_retried(self):
        self._prepare_cancelled_work()
        self.observe("--auto-handoff", "--request-approval")
        conn = sqlite3.connect(str(self.db))
        conn.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00Z' WHERE id='AP-1'")
        conn.commit()
        conn.close()

        result = self.observe("--auto-handoff", "--request-approval")
        self.assertEqual(result["takeover_approvals_created"], 0)
        self.assertEqual(result["takeover_approvals_reused"], 0)
        self.assertEqual(result["takeover_approvals_skipped"], 1)
        self.assertEqual(result["events_emitted"], 1)  # 仅 approval.expired；不重新发起审批
        cancelled = [s for s in result["sessions"] if s["external_session_id"] == CANCELLED][0]
        approval = cancelled["takeover_proposals"][0]["approval"]
        self.assertEqual(approval["outcome"], "skipped")
        self.assertEqual(approval["reason"], "prior_expired")
        approvals = self.acc_rows("SELECT * FROM approvals")
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["status"], "expired")
        self.assertEqual(len(self.acc_rows(
            "SELECT * FROM events WHERE type='takeover.requested'")), 1)

    def test_request_approval_requires_auto_handoff(self):
        out = self.run_acc(
            "observe", "workbuddy", "--home", str(self.home), "--db", str(self.wb_db),
            "--projects-dir", str(self.projects), "--request-approval", expect=1,
        )
        self.assertIn("--auto-handoff", out)
        self.assertFalse(self.db.exists())


class TestObserverReporting(ObserverTestCase):
    def test_list_and_status_report_zero_llm_calls(self):
        self.observe()
        listing = json.loads(self.run_acc("observe", "list", "--format", "json"))
        self.assertEqual(len(listing), 3)
        self.assertTrue(all(r["observed_via"] == "workbuddy-local-v1" for r in listing))
        status = json.loads(self.run_acc("observe", "status", "--observer-id", "test-observer", "--format", "json"))
        self.assertEqual(status["observed_sessions"], 3)
        self.assertEqual(status["totals"]["llm_calls"], 0)
        self.assertEqual(status["last_scan"]["adapter"], "workbuddy-local-v1")
        text = self.run_acc("observe", "status")
        self.assertIn("llm_calls=0", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
