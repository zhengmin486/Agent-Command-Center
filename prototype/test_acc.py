#!/usr/bin/env python3
"""ACC v0.1 端到端回归测试（标准库 unittest，不依赖第三方包）。"""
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


class AccTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def run_acc(self, *args, expect=0):
        p = subprocess.run(
            [sys.executable, ACC, *args], env=self.env, capture_output=True, text=True, encoding="utf-8"
        )
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败但成功了：\n{out}")
        return out

    def seed_agents(self):
        self.run_acc("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer",
                     "--formats", "skill", "--capabilities", "observe,verify")
        self.run_acc("agent", "add", "--id", "workbuddy-1", "--name", "WorkBuddy-1", "--role", "executor",
                     "--formats", "manual,skill", "--capabilities", "observe")
        self.run_acc("agent", "add", "--id", "workbuddy-2", "--name", "WorkBuddy-2", "--role", "executor",
                     "--formats", "manual,skill", "--capabilities", "observe")

    def make_work(self, wid=None, title="测试工作项", reviewer="doubao"):
        self.run_acc("work", "create", "--title", title, "--goal", "目标", "--acceptance", "验收标准",
                     "--reviewer", reviewer)


class TestAcceptance(AccTestCase):
    def test_normal_accept_and_reject_flow(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "complete", "--attempt", "A-1", "--fence", "1", "--summary", "完成")
        self.assertIn("[in_review]", self.run_acc("status", "--work", "W-1"))

        # 执行者不能自验；未指定验收人时非 reviewer 角色也不能验
        self.run_acc("work", "accept", "--work", "W-1", "--agent", "workbuddy-1", "--note", "自验", expect=1)
        self.run_acc("work", "accept", "--work", "W-1", "--agent", "doubao", "--note", "通过")
        self.assertIn("[done]", self.run_acc("status", "--work", "W-1"))

        # 退回路径：in_review → open → 新 Attempt
        self.make_work(title="会被退回的工作项")
        self.run_acc("attempt", "start", "--work", "W-2", "--session", "S-1")
        self.run_acc("attempt", "complete", "--attempt", "A-2", "--fence", "1", "--summary", "完成")
        self.run_acc("work", "reject", "--work", "W-2", "--agent", "doubao", "--note", "缺少验收命令输出")
        self.assertIn("[open]", self.run_acc("status", "--work", "W-2"))
        self.run_acc("attempt", "start", "--work", "W-2", "--session", "S-1")
        out = self.run_acc("status", "--work", "W-2")
        self.assertIn("A-3", out)
        self.assertIn("fence=2", out)

    def test_reviewer_mismatch_rejected(self):
        self.seed_agents()
        self.run_acc("work", "create", "--title", "指定验收人", "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "doubao", "--title", "review")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "complete", "--attempt", "A-1", "--fence", "1", "--summary", "自述")
        # doubao 既是执行者又是 reviewer：禁止自验
        self.run_acc("work", "accept", "--work", "W-1", "--agent", "doubao", expect=1)


class TestHandoff(AccTestCase):
    def _to_in_review_with_handoff(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "progress", "--attempt", "A-1", "--fence", "1",
                     "--done", "完成 6/8", "--next", "补齐剩余 2 个工具", "--blocked", "需要上一版 schema 样例")
        self.run_acc("attempt", "artifact", "--attempt", "A-1", "--fence", "1", "--kind", "file",
                     "--locator", "draft.json", "--desc", "草稿")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1",
                     "--reason", "quota_exhausted", "--detail", "今日免费额度已用完")
        self.run_acc("agent", "quota", "--id", "workbuddy-1", "--state", "exhausted",
                     "--reset-at", "2026-12-21T00:00:00+08:00")
        out = self.run_acc("route", "--work", "W-1")
        self.assertIn("暂不可用", out)
        self.assertIn("workbuddy-2", out)
        self.assertIn("2026-12-21", out)

        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2",
                     "--entry-commit", "abc1234", "--verify-cmd", "python3 -m json.tool draft.json",
                     "--next", "补齐剩余 2 个工具", "--do-not-redo", "不要重写已有 6 个工具", "--unknown", "未自检")
        payload = json.loads(self.run_acc("handoff", "show", "--id", "H-1", "--format", "json"))
        self.assertEqual(payload["entry_commit"], "abc1234")
        self.assertEqual(payload["next_action"], "补齐剩余 2 个工具")
        self.assertEqual(payload["facts"][0]["verification"], "registered")
        self.assertEqual(payload["self_reports"][0], "已完成：完成 6/8；下一步：补齐剩余 2 个工具；阻塞：需要上一版 schema 样例")

        self.run_acc("session", "register", "--agent", "workbuddy-2", "--title", "wb2")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-2")
        self.run_acc("handoff", "deliver", "--id", "H-1", "--to-attempt", "A-2")
        self.assertIn("H-1", self.run_acc("inbox", "--agent", "workbuddy-2"))
        self.run_acc("handoff", "ack", "--id", "H-1", "--attempt", "A-2", "--fence", "2", "--note", "我理解：补齐并自检")

    def test_artifact_verify_and_handoff_verify_gates(self):
        self._to_in_review_with_handoff()
        # 未 complete 时不能 verify
        self.run_acc("handoff", "verify", "--id", "H-1", "--agent", "doubao", expect=1)

        # 核验产物：交接包 show 同步更新
        self.run_acc("artifact", "verify", "--id", "ART-1", "--by", "doubao", "--note", "已核对内容")
        payload = json.loads(self.run_acc("handoff", "show", "--id", "H-1", "--format", "json"))
        self.assertEqual(payload["facts"][0]["verification"], "verified")
        self.assertEqual(payload["facts"][0]["verified_by"], "doubao")

        self.run_acc("attempt", "progress", "--attempt", "A-2", "--fence", "2",
                     "--done", "已补齐 2 个工具", "--next", "自检 5 个字段")
        self.run_acc("attempt", "artifact", "--attempt", "A-2", "--fence", "2", "--kind", "file",
                     "--locator", "final.json", "--desc", "最终文件")
        self.run_acc("attempt", "complete", "--attempt", "A-2", "--fence", "2", "--summary", "完成")
        self.assertIn("[in_review]", self.run_acc("status", "--work", "W-1"))

        # 执行者/错误验收人不能 verify
        self.run_acc("handoff", "verify", "--id", "H-1", "--agent", "workbuddy-2", "--note", "x", expect=1)
        self.run_acc("handoff", "verify", "--id", "H-1", "--agent", "workbuddy-1", "--note", "x", expect=1)
        self.run_acc("handoff", "verify", "--id", "H-1", "--agent", "doubao", "--note", "验收通过")
        status = self.run_acc("status", "--work", "W-1")
        self.assertIn("[done]", status)
        self.assertIn("H-1  [verified]", status)
        self.assertIn("[已核验·doubao]", status)

    def test_work_accept_auto_verifies_handoff(self):
        self._to_in_review_with_handoff()
        self.run_acc("attempt", "complete", "--attempt", "A-2", "--fence", "2", "--summary", "完成")
        self.run_acc("work", "accept", "--work", "W-1", "--agent", "doubao", "--note", "通过")
        status = self.run_acc("status", "--work", "W-1")
        self.assertIn("[done]", status)
        self.assertIn("H-1  [verified]", status)

    def test_fence_and_old_writer_rejected(self):
        self._to_in_review_with_handoff()
        self.run_acc("attempt", "progress", "--attempt", "A-1", "--fence", "1", "--note", "迟到", expect=1)
        self.run_acc("attempt", "progress", "--attempt", "A-2", "--fence", "1", "--note", "旧 fence", expect=1)
        self.run_acc("attempt", "progress", "--attempt", "A-2", "--fence", "2", "--note", "合法进度")


class TestQuotaAndCapabilities(AccTestCase):
    def test_capabilities_default_unknown_and_quota_route(self):
        self.run_acc("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer")
        self.run_acc("agent", "add", "--id", "workbuddy-1", "--name", "WorkBuddy-1", "--role", "executor")
        self.run_acc("agent", "add", "--id", "workbuddy-2", "--name", "WorkBuddy-2", "--role", "executor")
        listing = self.run_acc("agent", "list")
        self.assertIn("unknown", listing)

        self.run_acc("agent", "capabilities", "--id", "workbuddy-2", "--capabilities", "observe,resume",
                     "--note", "真实 Adapter 验证后声明")
        self.assertIn("observe,resume", self.run_acc("agent", "list"))
        self.run_acc("agent", "quota", "--id", "workbuddy-2", "--state", "exhausted",
                     "--reset-at", "2026-12-21T00:00:00+08:00")

        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1", "--reason", "quota_exhausted")
        out = self.run_acc("route", "--work", "W-1")
        self.assertIn("当前没有可用执行者", out)
        self.assertIn("重置时间", out)

        # 目标 Agent 额度耗尽时拒绝生成交接包
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2", expect=1)
        self.run_acc("agent", "quota", "--id", "workbuddy-2", "--state", "available")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2")

    def test_quota_exhausted_blocks_new_attempt(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("agent", "quota", "--id", "workbuddy-1", "--state", "exhausted")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1", expect=1)


class TestResumeAndSnapshot(AccTestCase):
    def test_resume_compact_json_and_write(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "progress", "--attempt", "A-1", "--fence", "1",
                     "--done", "完成 6/8", "--next", "补齐剩余 2 个工具")
        self.run_acc("attempt", "artifact", "--attempt", "A-1", "--fence", "1", "--kind", "file",
                     "--locator", "draft.json", "--desc", "草稿")
        self.run_acc("snapshot", "--work", "W-1", "--path", str(HERE))
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1", "--reason", "quota_exhausted")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2",
                     "--entry-commit", "abc1234", "--next-action", "补齐最后 2 个工具",
                     "--verify-cmd", "python3 -m json.tool draft.json",
                     "--do-not-redo", "不要重写已有 6 个工具", "--unknown", "未自检")

        out = self.run_acc("resume", "--work", "W-1")
        self.assertIn("接手入口", out)
        self.assertIn("abc1234", out)
        self.assertIn("补齐最后 2 个工具", out)
        self.assertIn("python3 -m json.tool draft.json", out)
        self.assertIn("仅登记", out)
        self.assertLess(len(out), 4000, "resume 输出应保持精简")

        data = json.loads(self.run_acc("resume", "--work", "W-1", "--format", "json"))
        self.assertEqual(data["handoff"]["entry_commit"], "abc1234")
        kinds = {a["kind"] for a in data["artifacts"]}
        self.assertIn("snapshot", kinds)

        project = Path(self.tmp.name) / "project"
        self.run_acc("resume", "--work", "W-1", "--write", str(project))
        target = project / ".acc" / "resume.md"
        self.assertTrue(target.exists())
        self.assertIn("接手入口", target.read_text(encoding="utf-8"))

    def test_intent_idempotency_and_unknown(self):
        self.seed_agents()
        self.make_work()
        out1 = self.run_acc("intent", "record", "--work", "W-1", "--action", "push", "--idem-key", "k1")
        self.assertIn("I-1", out1)
        out2 = self.run_acc("intent", "record", "--work", "W-1", "--action", "push", "--idem-key", "k1")
        self.assertIn("幂等命中", out2)
        out3 = self.run_acc("intent", "settle", "--id", "I-1", "--outcome", "unknown")
        self.assertIn("禁止自动重试", out3)


class TestMigration(AccTestCase):
    def test_old_v0_database_is_migrated(self):
        conn = sqlite3.connect(self.db)
        conn.executescript(
            """
            CREATE TABLE agents (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, product TEXT, plan TEXT DEFAULT 'free',
              managed_by TEXT DEFAULT 'host', formats TEXT DEFAULT 'skill', role TEXT DEFAULT 'executor',
              capabilities TEXT DEFAULT 'observe,resume', note TEXT, created_at TEXT
            );
            INSERT INTO agents(id,name,product,plan,managed_by,formats,role,capabilities,note,created_at)
            VALUES ('old-agent','旧 Agent','','free','user','skill','executor','observe,resume','', 'x');
            """
        )
        conn.commit()
        conn.close()
        out = self.run_acc("status")
        self.assertIn("quota_state", out)
        self.assertIn("old-agent", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)