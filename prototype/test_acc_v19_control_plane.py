#!/usr/bin/env python3
"""ACC v1.19 控制面可靠性测试：作用域授权 / 持久任务队列 / 脱敏 checkpoint。"""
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
import acc_checkpoint  # noqa: E402
import acc_decisions  # noqa: E402
import acc_grants  # noqa: E402
import acc_jobs  # noqa: E402

ACC = str(HERE / "acc.py")

FAKE_QWEN = r'''import json, sys
args = sys.argv[1:]
if "--version" in args:
    print("Qwen Code 9.9.9"); sys.exit(0)
if "--help" in args:
    print("Usage: qwen -p --resume --output-format json"); sys.exit(0)
print(json.dumps({"type": "result", "session_id": "qwen_sess_v19",
                  "result": "V19_OK", "args": args}, ensure_ascii=False))
'''


def _make_cli(root: Path, name: str, body: str) -> str:
    script = root / f"{name}.py"
    script.write_text(body, encoding="utf-8")
    py = sys.executable
    if sys.platform == "win32":
        wrapper = root / f"{name}.cmd"
        wrapper.write_text(f'@"{py}" "{script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = root / name
        wrapper.write_text(f"#!/bin/sh\nexec '{py}' '{script}' \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)
    return str(wrapper)


class ControlPlaneCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "acc.db"
        self.old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        self.qwen = _make_cli(self.root, "qwen", FAKE_QWEN)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.workspace = self.root / "ws"
        (self.workspace / "allowed").mkdir(parents=True)
        (self.workspace / "secret").mkdir(parents=True)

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

    def conn(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        return c

    # ---------------- consent grants ----------------

    def test_grant_check_workspace_path_and_consumption(self):
        conn = kernel.connect()
        try:
            g = acc_grants.add_grant(
                conn, "qianwen", "control.*", workspace=str(self.workspace),
                allowed_paths=[str(self.workspace / "allowed")],
                denied_paths=[str(self.workspace / "secret")],
                max_runs=2, max_spend_usd=1.0, reason="test",
            )
            self.assertEqual(g["id"], "GR-1")
            self.assertEqual(g["remaining_runs"], 2)
            ok = acc_grants.check_grant(
                conn, "qianwen", "control.send", workspace=str(self.workspace),
                path=str(self.workspace / "allowed" / "a.txt"), cost=0.25, consume=True,
            )
            self.assertTrue(ok["allowed"])
            self.assertEqual(ok["grant"]["remaining_runs"], 1)
            self.assertAlmostEqual(ok["grant"]["remaining_spend_usd"], 0.75)
            bad = acc_grants.check_grant(
                conn, "qianwen", "control.send", workspace=str(self.workspace),
                path=str(self.workspace / "secret" / "x"), consume=False,
            )
            self.assertFalse(bad["allowed"])
            self.assertEqual(bad["reason"], "no_matching_grant")
            self.assertIn("path_denied", {r["reason"] for r in bad["rejections"]})
            bad_action = acc_grants.check_grant(conn, "qianwen", "fs.write", workspace=str(self.workspace))
            self.assertFalse(bad_action["allowed"])
            bad_ws = acc_grants.check_grant(conn, "qianwen", "control.send", workspace=str(self.root))
            self.assertFalse(bad_ws["allowed"])
            acc_grants.revoke_grant(conn, g["id"], "done")
            revoked = acc_grants.check_grant(conn, "qianwen", "control.send", workspace=str(self.workspace),
                                             path=str(self.workspace / "allowed" / "a.txt"))
            self.assertFalse(revoked["allowed"])
        finally:
            conn.close()

    def test_grant_spend_expiry_and_cli(self):
        conn = kernel.connect()
        try:
            g = acc_grants.add_grant(conn, "doubao", "shell.*", workspace="*", max_spend_usd=0.5)
            first = acc_grants.check_grant(conn, "doubao", "shell.exec", cost=0.4, consume=True)
            self.assertTrue(first["allowed"])
            second = acc_grants.check_grant(conn, "doubao", "shell.exec", cost=0.2)
            self.assertFalse(second["allowed"])
            self.assertEqual(second["rejections"][0]["reason"], "spend_exhausted")
            conn.execute("UPDATE consent_grants SET expires_at='2000-01-01T00:00:00Z' WHERE id=?", (g["id"],))
            conn.commit()
            expired = acc_grants.check_grant(conn, "doubao", "shell.exec")
            self.assertFalse(expired["allowed"])
        finally:
            conn.close()
        out = self.run_acc("grant", "add", "--agent", "doubao", "--action", "control.send",
                           "--workspace", str(self.workspace), "--max-runs", "1", "--format", "json")
        self.assertIn("GR-2", out)
        out = self.run_acc("grant", "check", "--agent", "doubao", "--action", "control.send",
                           "--workspace", str(self.workspace), "--consume", "--format", "json")
        self.assertIn('"allowed": true', out)
        out = self.run_acc("grant", "check", "--agent", "doubao", "--action", "control.send",
                           "--workspace", str(self.workspace), expect=1)
        self.assertIn("拒绝", out)

    def test_approval_request_auto_grant(self):
        self.run_acc("agent", "add", "--id", "qianwen", "--name", "Qianwen")
        out = self.run_acc("work", "create", "--title", "v19 test")
        self.assertIn("W-1", out)
        conn = kernel.connect()
        try:
            target = self.workspace / "allowed" / "note.md"
            acc_grants.add_grant(conn, "qianwen", "fs.write", workspace=str(self.workspace),
                                 allowed_paths=[str(self.workspace / "allowed")], max_runs=1)
        finally:
            conn.close()
        payload = json.dumps({"path": str(target)}, ensure_ascii=False)
        out = self.run_acc("approval", "request", "--work", "W-1", "--agent", "qianwen",
                           "--action", "fs.write", "--scope", "repo", "--payload", payload, "--auto-grant")
        self.assertIn("自动批准", out)
        conn = self.conn()
        try:
            ap = conn.execute("SELECT * FROM approvals WHERE id='AP-1'").fetchone()
            self.assertEqual(ap["status"], "approved")
            self.assertEqual(ap["proof_type"], "scoped_grant")
            self.assertEqual(ap["proof_ref"], "GR-1")
            self.assertTrue(ap["decided_by"].startswith("grant:GR-1"))
            grant = conn.execute("SELECT used_runs FROM consent_grants WHERE id='GR-1'").fetchone()
            self.assertEqual(grant["used_runs"], 1)
        finally:
            conn.close()
        # 没有匹配 grant 时回退 pending，不报错
        out = self.run_acc("approval", "request", "--work", "W-1", "--agent", "qianwen",
                           "--action", "git.push", "--scope", "repo", "--auto-grant")
        self.assertIn("状态=pending", out)

    # ---------------- jobs ----------------

    def test_job_idempotency_claim_lease_and_finish(self):
        conn = kernel.connect()
        try:
            j1 = acc_jobs.submit_job(conn, "qianwen", "control.send", {"prompt": "a"}, key="k-1")
            j2 = acc_jobs.submit_job(conn, "qianwen", "control.send", {"prompt": "b"}, key="k-1")
            self.assertEqual(j1["id"], j2["id"])
            self.assertTrue(j2.get("deduplicated"))
            got = acc_jobs.claim_job(conn, "worker-1", lease_seconds=60)
            self.assertEqual(got["id"], j1["id"])
            self.assertEqual(got["state"], "claimed")
            self.assertEqual(got["attempts"], 1)
            self.assertIsNone(acc_jobs.claim_job(conn, "worker-2"))
            conn.execute("UPDATE jobs SET lease_expires_at='2000-01-01T00:00:00Z', attempts=1 WHERE id=?", (j1["id"],))
            conn.commit()
            got2 = acc_jobs.claim_job(conn, "worker-2", lease_seconds=60)
            self.assertEqual(got2["id"], j1["id"])
            self.assertEqual(got2["attempts"], 2)
            self.assertEqual(got2["lease_owner"], "worker-2")
            done = acc_jobs.finish_job(conn, j1["id"], "processed", result={"ok": True}, worker="worker-2")
            self.assertEqual(done["state"], "processed")
            self.assertTrue(done["result"]["ok"])
            with self.assertRaises(ValueError):
                acc_jobs.finish_job(conn, j1["id"], "processed", worker="worker-2")
        finally:
            conn.close()

    def test_job_max_attempts_retry_cancel_and_cli(self):
        conn = kernel.connect()
        try:
            j = acc_jobs.submit_job(conn, "doubao", "custom", {"x": 1}, key="k-max", max_attempts=1)
            got = acc_jobs.claim_job(conn, "w1")
            self.assertEqual(got["id"], j["id"])
            conn.execute("UPDATE jobs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE id=?", (j["id"],))
            conn.commit()
            self.assertIsNone(acc_jobs.claim_job(conn, "w2"))
            failed = acc_jobs.get_job(conn, j["id"])
            self.assertEqual(failed["state"], "failed")
            self.assertIn("lease_expired", failed["error"])
            retried = acc_jobs.retry_job(conn, j["id"])
            self.assertEqual(retried["state"], "queued")
            self.assertEqual(retried["attempts"], 0)
            cancelled = acc_jobs.cancel_job(conn, j["id"], "stop")
            self.assertEqual(cancelled["state"], "cancelled")
        finally:
            conn.close()
        out = self.run_acc("job", "submit", "--agent", "doubao", "--kind", "custom",
                           "--payload", '{"a":1}', "--key", "cli-k", "--format", "json")
        self.assertIn("JOB-2", out)
        out = self.run_acc("job", "claim", "--worker", "cli-w", "--format", "json")
        self.assertIn("JOB-2", out)
        out = self.run_acc("job", "ack", "--id", "JOB-2", "--state", "processed",
                           "--result", '{"done":true}', "--worker", "cli-w", "--format", "json")
        self.assertIn("processed", out)
        out = self.run_acc("job", "list", "--format", "json")
        self.assertIn("JOB-2", out)

    def test_control_enqueue_and_job_run(self):
        out = self.run_acc("control", "send", "--agent", "qianwen", "--prompt", "hello v19",
                           "--cli", self.qwen, "--enqueue", "--idempotency-key", "ctl-1", "--format", "json")
        data = json.loads(out)
        self.assertEqual(data["id"], "JOB-1")
        self.assertEqual(data["state"], "queued")
        out = self.run_acc("control", "send", "--agent", "qianwen", "--prompt", "hello v19",
                           "--cli", self.qwen, "--enqueue", "--idempotency-key", "ctl-1", "--format", "json")
        data2 = json.loads(out)
        self.assertEqual(data2["id"], "JOB-1")
        self.assertTrue(data2.get("deduplicated"))
        out = self.run_acc("job", "run", "JOB-1", "--format", "json")
        data = json.loads(out)
        self.assertEqual(data["job"]["state"], "processed")
        self.assertIn("qwen_sess_v19", json.dumps(data["job"]["result"], ensure_ascii=False))

    # ---------------- checkpoint ----------------

    def test_checkpoint_redacts_caps_and_sections(self):
        (self.repo / "guide.md").write_text("# Guide\n\n## 1. A\n\n## 3. C\n", encoding="utf-8")
        secret = "sk-abcdefghijklmnop123456"
        acc_decisions.merge_decisions_jsonl(
            self.repo, [], [{"kind": "do_not_revert", "text": f"不要恢复 §8 内参 {secret}",
                             "time": "01:42", "ts_ms": 1}],
        )
        cp = acc_checkpoint.build_checkpoint(self.repo, max_chars=500)
        self.assertEqual(cp["llm_calls"], 0)
        self.assertIn("已决策", cp["text"])
        self.assertIn("进行中", cp["text"])
        self.assertIn("禁止回滚", cp["text"])
        self.assertIn("压力", cp["text"])
        self.assertLessEqual(len(cp["text"]), 500)
        self.assertNotIn(secret, cp["text"])
        self.assertNotIn(secret, json.dumps(cp, ensure_ascii=False))
        self.assertGreaterEqual(cp["redactions"], 1)
        self.assertGreaterEqual(cp["pressure"]["doc_gaps"], 1)
        res = acc_checkpoint.write_checkpoint(self.repo, max_chars=500)
        self.assertTrue(Path(res["md_path"]).is_file())
        self.assertTrue(Path(res["json_path"]).is_file())
        self.assertLessEqual(len(Path(res["md_path"]).read_text(encoding="utf-8")), 500)
        out = self.run_acc("checkpoint", "show", "--repo", str(self.repo))
        self.assertIn("ACC CHECKPOINT", out)
        out = self.run_acc("checkpoint", "build", "--repo", str(self.repo), "--max-chars", "400", "--format", "json")
        data = json.loads(out)
        self.assertLessEqual(data["chars"], 400)

    def test_redact_patterns(self):
        raw = "Authorization: Bearer abcdefgh12345678; api_key=supersecret; ghp_abcdefgh12345678"
        text, n = acc_checkpoint.redact_text(raw)
        self.assertNotIn("abcdefgh12345678", text)
        self.assertNotIn("supersecret", text)
        self.assertNotIn("ghp_abcdefgh12345678", text)
        self.assertGreaterEqual(n, 3)


if __name__ == "__main__":
    unittest.main()