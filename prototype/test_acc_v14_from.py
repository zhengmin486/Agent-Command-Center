#!/usr/bin/env python3
"""ACC v1.14 任务导向入口测试：千问→交接摘要、observe brief、仓库过滤、L0/L1/fetch、根 shim。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")
ROOT = HERE.parent


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(repo: Path, *args: str):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


class HandoffFromQianwenTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "demo-repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.repo / "src" / "app.py").write_text("print('old')\n", encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Tester")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "init")
        (self.repo / "src" / "app.py").write_text("print('new login')\n", encoding="utf-8")
        (self.repo / "src" / "new_feature.py").write_text("# untracked source\n", encoding="utf-8")
        today = datetime.now().strftime("%Y-%m-%d")
        mem = self.repo / ".workbuddy" / "memory"
        mem.mkdir(parents=True)
        (mem / f"{today}.md").write_text(
            "# 今天\n- 下一步：补回归测试。\n- 已完成：登录改造已落地。\n", encoding="utf-8")

        self.qhome = self.root / "qianwen-home"
        self.profile = self.qhome / "u1"
        self.other = self.root / "other-project"
        self.other.mkdir()
        self.projects_dir = self.profile / "projects"
        self.sessions_dir = self.projects_dir / "p1" / "sessions"
        self.private_dir = self.projects_dir / "p2" / "sessions"
        self.sessions_dir.mkdir(parents=True)
        self.private_dir.mkdir(parents=True)
        (self.profile / "projects.json").write_text(json.dumps({
            "projects": [
                {"id": "p1", "name": self.repo.name, "projectPath": str(self.repo)},
                {"id": "p2", "name": "other", "projectPath": str(self.other)},
            ]
        }, ensure_ascii=False), encoding="utf-8")
        now = datetime.now().timestamp()
        threads_p1 = [
            {"id": "qw-login", "title": "改登录", "cwd": str(self.repo),
             "createdAt": _iso(now - 600), "lastActiveAt": _iso(now - 60),
             "messageCount": 4, "model": "qwen-test", "projectId": "p1", "archived": False},
            {"id": "qw-by-path", "title": "工具路径匹配", "cwd": str(self.other),
             "createdAt": _iso(now - 500), "lastActiveAt": _iso(now - 30),
             "messageCount": 2, "model": "qwen-test", "projectId": "p1", "archived": False},
        ]
        self._write_sessions(self.sessions_dir, threads_p1)
        events_login = [
            {"timestamp": _iso(now - 120), "type": "turn_started", "payload": {}},
            {"timestamp": _iso(now - 110), "type": "canonical_item", "payload": {"item": {
                "kind": "user-input", "input": {"content": [{"type": "text", "text": "请修复登录并补测试"}]}}}},
            {"timestamp": _iso(now - 100), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-call", "toolName": "Edit", "callId": "c1",
                "input": {"file_path": str(self.repo / "src" / "app.py"), "old_string": "old", "new_string": "new"}}}},
            {"timestamp": _iso(now - 90), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-call", "toolName": "Bash", "callId": "c2",
                "input": {"command": "pytest -q"}}}},
            {"timestamp": _iso(now - 88), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-output", "callId": "c2", "isError": False, "result": {"content": "1 passed"}}}},
            {"timestamp": _iso(now - 80), "type": "canonical_item", "payload": {"item": {
                "kind": "message", "role": "assistant", "text": "已修复登录并补测试。下一步：补文档。临时产物：debug.log"}}},
            {"timestamp": _iso(now - 70), "type": "turn_completed",
             "payload": {"status": "completed", "assistantText": "已修复登录并补测试。下一步：补文档。临时产物：debug.log"}},
        ]
        self._write_events(self.sessions_dir, "qw-login", events_login)
        events_by_path = [
            {"timestamp": _iso(now - 40), "type": "turn_started", "payload": {}},
            {"timestamp": _iso(now - 35), "type": "canonical_item", "payload": {"item": {
                "kind": "user-input", "input": {"content": [{"type": "text", "text": "在该仓库新建一个文件"}]}}}},
            {"timestamp": _iso(now - 30), "type": "canonical_item", "payload": {"item": {
                "kind": "tool-call", "toolName": "Write", "callId": "c3",
                "input": {"file_path": str(self.repo / "src" / "new_feature.py"), "content": "# new"}}}},
            {"timestamp": _iso(now - 20), "type": "turn_completed", "payload": {"status": "completed"}},
        ]
        self._write_events(self.sessions_dir, "qw-by-path", events_by_path)

        threads_p2 = [
            {"id": "qw-private", "title": "私人会话", "cwd": str(self.other),
             "createdAt": _iso(now - 600), "lastActiveAt": _iso(now - 20),
             "messageCount": 2, "model": "qwen-test", "projectId": "p2", "archived": False},
        ]
        self._write_sessions(self.private_dir, threads_p2)
        self._write_events(self.private_dir, "qw-private", [
            {"timestamp": _iso(now - 30), "type": "turn_started", "payload": {}},
            {"timestamp": _iso(now - 25), "type": "canonical_item", "payload": {"item": {
                "kind": "user-input", "input": {"content": [{"type": "text", "text": "私人内容不应输出"}]}}}},
            {"timestamp": _iso(now - 20), "type": "turn_completed", "payload": {"status": "completed"}},
        ])
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.root / "acc.db")
        self.env["ACC_QIANWEN_PROCESS_ALIVE"] = "1"

    def tearDown(self):
        self.tmp.cleanup()

    def _write_sessions(self, folder: Path, threads: list):
        (folder / "sessions.json").write_text(json.dumps(
            {"schemaVersion": 3, "threads": threads}, ensure_ascii=False), encoding="utf-8")

    def _write_events(self, folder: Path, sid: str, events: list):
        d = folder / sid
        d.mkdir(parents=True, exist_ok=True)
        (d / "thread-events.jsonl").write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")

    def _run(self, *args, expect=0):
        p = subprocess.run([sys.executable, ACC, *args], capture_output=True, text=True,
                           env=self.env, encoding="utf-8", errors="replace")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, out)
        else:
            self.assertNotEqual(p.returncode, 0, out)
        return out

    def test_handoff_from_filters_repo_and_renders_brief(self):
        out = self._run("handoff", "from", "qianwen", "--repo", str(self.repo),
                        "--home", str(self.qhome), "--since-hours", "24", "--format", "json")
        data = json.loads(out)
        self.assertEqual(data["llm_calls"], 0)
        ids = [s["id"] for s in data["sessions"]]
        self.assertEqual(ids, ["qw-by-path", "qw-login"])
        self.assertNotIn("qw-private", ids)
        all_text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("私人内容", all_text)
        self.assertNotIn("私人会话", all_text)
        changed = {x["path"]: set(x["sources"]) for x in data["changed_files"]}
        self.assertIn("src/app.py", changed)
        self.assertIn("src/new_feature.py", changed)
        self.assertIn("qianwen", changed["src/app.py"])
        self.assertIn("git", changed["src/app.py"])
        self.assertTrue(any(v["cmd"] == "pytest -q" and v["status"] == "ok" for v in data["verification"]))
        self.assertTrue(any("补文档" in x for x in data["next"]))

        brief = self._run("handoff", "from", "qianwen", "--repo", str(self.repo),
                          "--home", str(self.qhome), "--since-hours", "24")
        self.assertLessEqual(len(brief), 800)
        self.assertIn("ACC 接手摘要", brief)
        self.assertIn("改了：", brief)
        self.assertIn("pytest -q", brief)
        self.assertNotIn("私人", brief)

    def test_observe_qianwen_repo_filter_and_brief(self):
        out = self._run("observe", "qianwen", "--home", str(self.qhome),
                        "--repo", str(self.repo), "--since-hours", "24",
                        "--observer-id", "test-v114", "--format", "text")
        self.assertLessEqual(len(out), 800)
        self.assertIn("ACC 观察简报", out)
        self.assertIn("改登录", out)
        self.assertIn("工具路径匹配", out)
        self.assertNotIn("私人", out)
        full = self._run("observe", "qianwen", "--home", str(self.qhome),
                         "--repo", str(self.repo), "--since-hours", "24",
                         "--observer-id", "test-v114-full", "--full", "--format", "text")
        self.assertIn("观察适配器", full)

    def test_handoff_layers_resume_and_fetch(self):
        self._run("handoff", "snapshot", "--repo", str(self.repo), "--no-agents-md",
                  "--since-hours", "24")
        l0 = self._run("handoff", "resume", "--repo", str(self.repo))
        self.assertLessEqual(len(l0), 1500)
        self.assertIn("L0 交接索引", l0)
        self.assertIn("补回归测试", l0)
        l2 = self._run("handoff", "resume", "--repo", str(self.repo), "--profile", "l2")
        self.assertIn("## 7. 记忆校验", l2)
        self.assertGreater(len(l2), len(l0))
        l1 = self._run("handoff", "fetch", "l1", "--repo", str(self.repo))
        self.assertIn("L1 交接摘要", l1)
        nxt = self._run("handoff", "fetch", "next", "--repo", str(self.repo))
        self.assertIn("下一步", nxt)
        self.assertIn("补回归测试", nxt)
        ws = self._run("handoff", "fetch", "workspace", "--repo", str(self.repo))
        self.assertIn("src/app.py", ws)
        self._run("handoff", "fetch", "no-such-section", "--repo", str(self.repo), expect=2)

    def test_root_zero_install_shim(self):
        shim = ROOT / "acc.cmd"
        self.assertTrue(shim.is_file())
        self.assertTrue((ROOT / "acc").is_file())
        self.assertTrue((ROOT / "acc.ps1").is_file())
        if os.name == "nt":
            p = subprocess.run(["cmd", "/c", str(shim), "--version"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            self.assertIn("ACC 1.15", p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)