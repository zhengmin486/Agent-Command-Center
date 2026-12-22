#!/usr/bin/env python3
"""ACC v1.15 测试：用户决策 / 进行中 / 禁止回滚、resume 确认门禁、build 落盘、完整性自检与回滚冲突率。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ACC = str(HERE / "acc.py")


def _git(repo: Path, *args: str):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class HandoffSemanticsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "inner-ref-repo"
        (self.repo / "docs").mkdir(parents=True)
        (self.repo / "docs" / "guide.md").write_text(
            "# 指南\n\n## 1. 开场\n内容\n\n## 2. 面试追问\n§8 面试追问预案（内参）\n\n## 3. 收尾\n内容\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# Inner Ref\n", encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Tester")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "init")
        # 会话删除 §8/§2 后留下未提交改动（章节缺号），另有一个未在会话记录中的改动
        (self.repo / "docs" / "guide.md").write_text(
            "# 指南\n\n## 1. 开场\n内容\n\n## 3. 收尾\n内容\n", encoding="utf-8")
        (self.repo / "docs" / "extra.md").write_text("未在会话记录中的改动\n", encoding="utf-8")

        self.qhome = self.root / "qhome"
        prof = self.qhome / "u1"
        sdir = prof / "projects" / "p1" / "sessions"
        sdir.mkdir(parents=True)
        (prof / "projects.json").write_text(json.dumps({
            "projects": [{"id": "p1", "name": self.repo.name, "projectPath": str(self.repo)}]
        }, ensure_ascii=False), encoding="utf-8")
        now = datetime.now().astimezone()
        t1 = now - timedelta(minutes=30)
        t2 = now - timedelta(minutes=28)
        t3 = now - timedelta(minutes=5)
        (sdir / "sessions.json").write_text(json.dumps({
            "schemaVersion": 3,
            "threads": [{
                "id": "qw-cleanup", "title": "清理内参", "cwd": str(self.repo),
                "createdAt": _iso(t1), "lastActiveAt": _iso(t3), "messageCount": 6,
                "model": "qwen-test", "projectId": "p1", "archived": False,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        events = [
            {"timestamp": _iso(t1 - timedelta(minutes=1)), "type": "turn_started", "payload": {}},
            {"timestamp": _iso(t1), "type": "canonical_item", "payload": {"item": {
                "kind": "user-input",
                "input": {"content": [{"type": "text", "text": "§8 面试追问预案属内参，移出仓库，勿恢复"}]}}}},
            {"timestamp": _iso(t1 + timedelta(seconds=10)), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-call", "toolName": "Edit", "callId": "c1",
                "input": {"file_path": str(self.repo / "docs" / "guide.md"), "old_string": "## 8", "new_string": ""}}}},
            {"timestamp": _iso(t1 + timedelta(seconds=11)), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-output", "callId": "c1", "isError": False}}},
            {"timestamp": _iso(t2), "type": "turn_completed",
             "payload": {"status": "completed", "assistantText": "已移出 §8。接下来继续清理 §5.5/§6.4 面试口吻与题号。"}},
            {"timestamp": _iso(t3 - timedelta(minutes=1)), "type": "turn_started", "payload": {}},
            {"timestamp": _iso(t3), "type": "canonical_item", "payload": {"item": {
                "kind": "user-input",
                "input": {"content": [{"type": "text", "text": "接下来继续清理 §5.5/§6.4 面试口吻与题号"}]}}}},
            {"timestamp": _iso(t3 + timedelta(seconds=20)), "type": "canonical_item", "payload": {"item": {
                "kind": "message", "role": "assistant",
                "text": "回滚了 §8 内参；接下来继续清理 §5.5/§6.4 面试口吻、题号、ai-prompts、issues、assignment 文档。"}}},
            {"timestamp": _iso(t3 + timedelta(seconds=25)), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-call", "toolName": "Edit", "callId": "c2",
                "input": {"file_path": str(self.repo / "docs" / "guide.md")}}}},
            # 最后一个 turn 没有 turn_completed，且 c2 未闭合
        ]
        d = sdir / "qw-cleanup"
        d.mkdir()
        (d / "thread-events.jsonl").write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.root / "acc.db")
        self.env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"
        self.env["ACC_EXECUTOR_AUTOSPAWN"] = "0"

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args, expect=0, cwd=None, env=None):
        p = subprocess.run([sys.executable, ACC, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=cwd, env=env or self.env)
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, out)
        else:
            self.assertNotEqual(p.returncode, 0, out)
        return out

    def test_qianwen_extracts_decisions_in_progress_do_not_revert_and_builds(self):
        js = self._run("handoff", "from", "qianwen", "--repo", str(self.repo),
                       "--home", str(self.qhome), "--since-hours", "24", "--format", "json")
        data = json.loads(js)
        self.assertEqual(len(data["user_decisions"]), 1)
        d = data["user_decisions"][0]
        self.assertIn("§8", d["quote"])
        self.assertIn("勿恢复", d["quote"])
        self.assertIn("§8", d["terms"])
        self.assertEqual(len(data["do_not_revert"]), 1)
        self.assertIn("勿恢复", data["do_not_revert"][0]["quote"])
        ip_text = " ".join(x["text"] + " " + x.get("evidence", "") for x in data["in_progress"])
        self.assertIn("未完成", ip_text)
        self.assertIn("继续清理", ip_text)
        self.assertIn("未在会话记录中", ip_text)
        self.assertIn("缺 §2", ip_text)
        self.assertEqual(data["completeness"]["status"], "ok")
        brief = self._run("handoff", "from", "qianwen", "--repo", str(self.repo),
                          "--home", str(self.qhome), "--since-hours", "24")
        self.assertLessEqual(len(brief), 800)
        for token in ("已决策约束：", "进行中：", "禁止回滚：", "继续清理"):
            self.assertIn(token, brief)

        # 零安装：在任意目录用 python -m acc handoff build 落盘
        env = dict(self.env)
        env["PYTHONPATH"] = str(ROOT)
        p = subprocess.run([sys.executable, "-m", "acc", "handoff", "build", "--repo", str(self.repo),
                            "--source", "qianwen", "--home", str(self.qhome), "--since-hours", "24"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=str(self.root), env=env)
        out = (p.stdout or "") + (p.stderr or "")
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("已落盘", out)
        handoff_md = self.repo / ".acc" / "HANDOFF.md"
        handoff_json = self.repo / ".acc" / "HANDOFF.json"
        dec_file = self.repo / ".acc" / "decisions.jsonl"
        self.assertTrue(handoff_md.is_file())
        self.assertTrue(handoff_json.is_file())
        self.assertTrue(dec_file.is_file())
        md = handoff_md.read_text(encoding="utf-8")
        self.assertIn("## 已决策", md)
        self.assertIn("## 进行中", md)
        self.assertIn("## 禁止回滚", md)
        entries = [json.loads(x) for x in dec_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        kinds = {e["kind"] for e in entries}
        self.assertEqual(kinds, {"decision", "do_not_revert"})
        dnr = next(e for e in entries if e["kind"] == "do_not_revert")
        self.assertEqual(dnr["baseline_present"], [])  # 落盘时 §8/内参 已被移出

        # 完整且无冲突：verify --repo 通过
        out = self._run("handoff", "verify", "--repo", str(self.repo))
        self.assertIn("状态：ok", out)
        self.assertIn("回滚冲突：0 处", out)

        # 接手方把 §8 内参恢复回来 → 回滚冲突
        (self.repo / "docs" / "guide.md").write_text(
            "# 指南\n\n## 1. 开场\n## 3. 收尾\n## 8. 面试追问预案（内参）\n§8 面试追问预案属内参\n",
            encoding="utf-8")
        p = subprocess.run([sys.executable, ACC, "handoff", "verify", "--repo", str(self.repo),
                            "--format", "json"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", cwd=str(ROOT), env=env)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        comp = json.loads(p.stdout)
        self.assertEqual(comp["status"], "needs_review")
        self.assertIn("rollback", comp["failed"])
        self.assertEqual(comp["rollback_conflict_count"], 3)
        self.assertEqual(comp["rollback_conflict_rate"], 1.0)
        self.assertEqual(comp["rollback_conflicts"][0]["path"], "docs/guide.md")
        self.assertIn("docs/guide.md", p.stdout)

    def test_observer_syncs_decisions_jsonl_without_full_build(self):
        (self.repo / ".acc" / "decisions.jsonl").unlink(missing_ok=True)
        out = self._run("observe", "qianwen", "--home", str(self.qhome), "--repo", str(self.repo),
                        "--since-hours", "24", "--observer-id", "v115-test", "--format", "text")
        self.assertIn("ACC 观察简报", out)
        dec_file = self.repo / ".acc" / "decisions.jsonl"
        self.assertTrue(dec_file.is_file(), out)
        entries = [json.loads(x) for x in dec_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertTrue(any(e["kind"] == "do_not_revert" for e in entries))

    def test_work_resume_preflight_gate_and_ack(self):
        # 最小工作项接手流程
        self._run("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer",
                  "--formats", "skill", "--capabilities", "observe,verify")
        self._run("agent", "add", "--id", "wb1", "--name", "WB1", "--role", "executor",
                  "--formats", "skill", "--capabilities", "observe")
        self._run("agent", "add", "--id", "wb2", "--name", "WB2", "--role", "executor",
                  "--formats", "skill", "--capabilities", "observe")
        self._run("work", "create", "--title", "清理内参", "--goal", "移出 §8", "--acceptance", "无 §8 残留",
                  "--reviewer", "doubao")
        self._run("session", "register", "--agent", "wb1", "--title", "wb1-session")
        self._run("attempt", "start", "--work", "W-1", "--session", "S-1")
        self._run("attempt", "artifact", "--attempt", "A-1", "--fence", "1", "--kind", "file",
                  "--locator", "docs/guide.md", "--desc", "清理后文档")
        self._run("attempt", "fail", "--attempt", "A-1", "--fence", "1", "--reason", "quota_exhausted")
        self._run("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "wb2",
                  "--decision", "§8 面试追问预案属内参，移出仓库，勿恢复",
                  "--in-progress", "内参清理（§5.5/§6.4 面试口吻、题号）",
                  "--do-not-revert", "禁止恢复 §8 面试追问预案")
        self._run("session", "register", "--agent", "wb2", "--title", "wb2-session")
        self._run("attempt", "start", "--work", "W-1", "--session", "S-2")
        self._run("handoff", "deliver", "--id", "H-1", "--to-attempt", "A-2")

        # 写操作在 ack 前挂起
        blocked = self._run("attempt", "artifact", "--attempt", "A-2", "--fence", "2", "--kind", "file",
                            "--locator", "docs/guide.md", "--desc", "试图先写", expect=1)
        self.assertIn("接手门禁", blocked)
        self.assertIn("acc resume --work W-1 --ack", blocked)

        resume = self._run("resume", "--work", "W-1")
        self.assertIn("## 接手前必读", resume)
        self.assertIn("已决策约束：§8 面试追问预案属内参", resume)
        self.assertIn("进行中：内参清理", resume)
        self.assertIn("禁止回滚：禁止恢复 §8", resume)
        self.assertIn("尚未确认", resume)

        self._run("resume", "--work", "W-1", "--ack")
        resume2 = self._run("resume", "--work", "W-1", "--format", "json")
        self.assertTrue(json.loads(resume2)["resume_ack"]["acked"])
        self._run("attempt", "artifact", "--attempt", "A-2", "--fence", "2", "--kind", "file",
                  "--locator", "docs/guide.md", "--desc", "确认后写入")
        self._run("attempt", "complete", "--attempt", "A-2", "--fence", "2", "--summary", "已移出 §8")
        self._run("artifact", "verify", "--id", "ART-2", "--by", "doubao", "--note", "检查无 §8")
        out = self._run("handoff", "verify", "--id", "H-1", "--agent", "doubao", "--require-complete")
        self.assertIn("回滚冲突率 0.0", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)