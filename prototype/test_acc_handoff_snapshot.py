#!/usr/bin/env python3
"""ACC v1.11 项目级自动交接包测试（零 LLM、只读采集、幂等写入 AGENTS.md）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")
sys.path.insert(0, str(HERE))
import acc_handoff_collect as hc


def _encoded(path: Path) -> str:
    import re
    return re.sub(r"[:\\/]+", "-", str(path).rstrip("\\/"))


def _git(repo: Path, *args: str):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


class HandoffSnapshotTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "demo-project"
        self.repo.mkdir()
        (self.repo / "src").mkdir()
        (self.repo / "README.md").write_text("# Demo Project\n\n测试项目。\n", encoding="utf-8")
        (self.repo / "src" / "app.py").write_text("print('old')\n", encoding="utf-8")
        (self.repo / "AGENTS.md").write_text("# AGENTS\n\n已有项目约定。\n", encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Tester")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "init demo")
        (self.repo / "src" / "app.py").write_text("print('new login flow')\n", encoding="utf-8")
        (self.repo / "src" / "new_feature.py").write_text("# new source\n", encoding="utf-8")

        # memory 日志
        today = datetime.now().strftime("%Y-%m-%d")
        mem_dir = self.repo / ".workbuddy" / "memory"
        mem_dir.mkdir(parents=True)
        (mem_dir / "MEMORY.md").write_text("# 项目长期约定\n", encoding="utf-8")
        (mem_dir / f"{today}.md").write_text(
            f"# {today} 工作日志\n\n"
            "## 登录改造\n"
            "- 用户拍板：保留旧接口，因为前端还没发版。\n"
            "- 下一步：补回归测试。\n"
            "- 已完成：核心登录逻辑已落地并通过自检。\n",
            encoding="utf-8",
        )
        ai_mem = self.repo / ".workbuddy-ai" / "memory"
        ai_mem.mkdir(parents=True)
        (ai_mem / "MEMORY.md").write_text("# WorkBuddy AI memory\n", encoding="utf-8")

        # WorkBuddy / WorkBuddy AI 会话日志
        self.wb_home = self.root / "wb-home"
        self.wb_ai_home = self.root / "wb-ai-home"
        self._write_session(self.wb_home, "aaaaaaaa-1111-2222-3333-444444444444", "workbuddy",
                            "修改登录流程", "已完成登录改造。\n根因：旧 token 过期没有刷新。\n下一步：补回归测试。")
        self._write_session(self.wb_ai_home, "bbbbbbbb-5555-6666-7777-888888888888", "workbuddy-ai",
                            "审查登录改造", "审查通过；由于旧接口要兼容，保留双写。")

        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.root / "acc.db")
        self.env["ACC_WORKBUDDY_HOME"] = str(self.wb_home)
        self.env["ACC_WORKBUDDY_AI_HOME"] = str(self.wb_ai_home)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_session(self, home: Path, sid: str, agent: str, user_query: str, assistant_text: str):
        pdir = home / "projects" / _encoded(self.repo)
        pdir.mkdir(parents=True, exist_ok=True)
        f = pdir / f"{sid}.jsonl"
        lines = [
            {"type": "session-meta", "sessionId": sid, "timestamp": 1797900000000},
            {"type": "message", "role": "user", "timestamp": 1797900001000, "content": [
                {"type": "input_text", "text": "<system-reminder data-role=\"user-context\">\nWorkspace Folder: "
                                               + str(self.repo) + "\n</system-reminder>\n<user_query>" + user_query + "</user_query>"}
            ]},
            {"type": "function_call", "timestamp": 1797900002000, "name": "Read",
             "arguments": json.dumps({"file_path": str(self.repo / "src" / "app.py")}, ensure_ascii=False)},
            {"type": "function_call", "timestamp": 1797900003000, "name": "Read",
             "arguments": json.dumps({"file_path": "C:/outside/other-tool/secret.py"}, ensure_ascii=False)},
            {"type": "message", "role": "user", "timestamp": 1797900004000, "content": [
                {"type": "input_text", "text": "<user_query>Please continue with the conversation based on the summarized context above.</user_query>"}
            ]},
            {"type": "message", "role": "assistant", "timestamp": 1797900005000, "content": [
                {"type": "output_text", "text": assistant_text}
            ]},
        ]
        f.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")

    def test_snapshot_collects_sessions_memory_git_and_is_idempotent(self):
        p = subprocess.run([sys.executable, ACC, "handoff", "snapshot", "--repo", str(self.repo),
                            "--since-hours", "24", "--max-sessions", "4"],
                           capture_output=True, text=True, env=self.env, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        md_path = self.repo / ".acc" / "HANDOFF.md"
        json_path = self.repo / ".acc" / "HANDOFF.json"
        self.assertTrue(md_path.is_file())
        self.assertTrue(json_path.is_file())
        md = md_path.read_text(encoding="utf-8")
        self.assertIn("ACC 自动交接包 · demo-project", md)
        self.assertIn("修改登录流程", md)
        self.assertIn("审查登录改造", md)
        self.assertIn("根因：旧 token 过期没有刷新", md)
        self.assertIn("保留旧接口", md)
        self.assertIn("下一步：补回归测试", md)
        self.assertIn("src/app.py", md)
        self.assertIn("未提交", md)
        self.assertIn("1 个已跟踪文件改动", md)
        self.assertNotIn("C:/outside", md)
        self.assertNotIn("Please continue with the conversation", md)
        self.assertNotIn("uvicorn", md)  # 无模型/网络依赖

        snap = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(snap["version"], 3)
        self.assertEqual(snap["llm_calls"], 0)
        self.assertIn("verification", snap)
        self.assertGreaterEqual(snap["verification"]["summary"]["checked"], 1)
        self.assertIn("记忆校验", md)
        self.assertEqual(len(snap["timeline"]), 2)
        self.assertEqual({s["agent"] for s in snap["timeline"]}, {"workbuddy", "workbuddy-ai"})
        self.assertEqual(len(snap["workspace"]["git"]), 1)
        self.assertTrue(snap["workspace"]["git"][0]["dirty"])
        self.assertEqual(snap["workspace"]["git"][0]["diffstat"]["insertions"], 1)
        self.assertTrue(snap["workspace"]["git"][0]["untracked_source"])

        # AGENTS.md 原内容保留，受管块只出现一次；重复运行幂等
        agents = (self.repo / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(agents.count("ACC:HANDOFF:START"), 1)
        self.assertIn("已有项目约定", agents)
        self.assertIn(".acc/HANDOFF.md", agents)
        p2 = subprocess.run([sys.executable, ACC, "handoff", "snapshot", "--repo", str(self.repo),
                             "--since-hours", "24", "--max-sessions", "4", "--no-agents-md"],
                            capture_output=True, text=True, env=self.env, encoding="utf-8", errors="replace")
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        agents2 = (self.repo / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(agents2.count("ACC:HANDOFF:START"), 1)

        # resume 默认 L0 索引；需要完整交接包时显式选 l2
        r = subprocess.run([sys.executable, ACC, "handoff", "resume", "--repo", str(self.repo)],
                           capture_output=True, text=True, env=self.env, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("你正在接手项目", r.stdout)
        self.assertIn("L0 交接索引", r.stdout)
        self.assertLessEqual(len(r.stdout), 1400)
        r2 = subprocess.run([sys.executable, ACC, "handoff", "resume", "--repo", str(self.repo),
                             "--profile", "l2"],
                            capture_output=True, text=True, env=self.env, encoding="utf-8", errors="replace")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("修改登录流程", r2.stdout)
        self.assertLessEqual(len(r2.stdout), 6500)

    def test_dry_run_does_not_write_and_non_git_repo_works(self):
        plain = self.root / "plain"
        plain.mkdir()
        (plain / "README.md").write_text("# Plain\n", encoding="utf-8")
        (plain / "todo.py").write_text("print('todo')\n", encoding="utf-8")
        p = subprocess.run([sys.executable, ACC, "handoff", "snapshot", "--repo", str(plain),
                            "--dry-run", "--format", "json"],
                           capture_output=True, text=True, env=self.env, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["workspace"]["git"], [])
        self.assertEqual(data["llm_calls"], 0)
        self.assertFalse((plain / ".acc").exists())
        self.assertFalse((plain / "AGENTS.md").exists())

        p2 = subprocess.run([sys.executable, ACC, "handoff", "snapshot", "--repo", str(plain),
                             "--no-agents-md", "--since-hours", "1"],
                            capture_output=True, text=True, env=self.env, encoding="utf-8", errors="replace")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertTrue((plain / ".acc" / "HANDOFF.md").is_file())
        self.assertFalse((plain / "AGENTS.md").exists())
        md = (plain / ".acc" / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("未发现 git 仓库", md)
        self.assertIn("todo.py", md)

        # 非 git 项目自动刷新：写入 AGENTS.md 受管块后不应自触发
        plain_auto = self.root / "plain-auto"
        plain_auto.mkdir()
        (plain_auto / "README.md").write_text("# Plain Auto\n", encoding="utf-8")
        (plain_auto / "todo.py").write_text("print('todo')\n", encoding="utf-8")
        first = hc.refresh_snapshot(plain_auto, since_hours=1, workbuddy_home=self.wb_home,
                                    workbuddy_ai_home=self.wb_ai_home)
        self.assertTrue(first["changed"])
        self.assertTrue((plain_auto / "AGENTS.md").is_file())
        second = hc.refresh_snapshot(plain_auto, since_hours=1, workbuddy_home=self.wb_home,
                                     workbuddy_ai_home=self.wb_ai_home)
        self.assertFalse(second["changed"])

    def test_collector_never_requires_network_and_caps_output(self):
        snap = hc.build_snapshot(self.repo, since_hours=24, max_sessions=4,
                                 workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        self.assertEqual(snap["llm_calls"], 0)
        md = hc.render_markdown(snap)
        self.assertLess(len(md), 12000)
        prompt = hc.render_resume(snap, fmt="prompt", max_chars=1500)
        self.assertLessEqual(len(prompt), 1600)
        self.assertIn("已截断", prompt)

    def test_verification_flags_missing_dirty_and_unverified_claims(self):
        today = datetime.now().strftime("%Y-%m-%d")
        mem = self.repo / ".workbuddy" / "memory" / f"{today}.md"
        existing = mem.read_text(encoding="utf-8")
        mem.write_text(
            existing
            + "- 已完成：已提交到 main 分支。\n"
            + "- 已完成：修复 `src/ghost.py`。\n"
            + "- 已完成：更新 `src/app.py`。\n"
            + "- 已完成：记录在 `.workbuddy/memory/MEMORY.md`。\n"
            + "- 已完成：测试全部通过。\n",
            encoding="utf-8",
        )
        snap = hc.build_snapshot(self.repo, since_hours=24, max_sessions=4,
                                 workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        claims = {c["text"]: c for c in snap["verification"]["claims"]}
        self.assertEqual(claims["已完成：已提交到 main 分支。"]["status"], "needs_review")
        self.assertEqual(claims["已完成：修复 `src/ghost.py`。"]["status"], "missing_file")
        self.assertIn("src/ghost.py", claims["已完成：修复 `src/ghost.py`。"]["missing_files"])
        self.assertEqual(claims["已完成：更新 `src/app.py`。"]["status"], "needs_review")
        dotted = claims["已完成：记录在 `.workbuddy/memory/MEMORY.md`。"]
        self.assertNotEqual(dotted["status"], "missing_file")
        self.assertIn(".workbuddy/memory/MEMORY.md", dotted["files"])
        self.assertEqual(claims["已完成：测试全部通过。"]["status"], "unverified")
        summary = snap["verification"]["summary"]
        self.assertGreaterEqual(summary["needs_review"], 2)
        self.assertGreaterEqual(summary["missing_file"], 1)
        self.assertGreaterEqual(summary["unverified"], 1)
        self.assertTrue(any("记忆校验" in u for u in snap["unknowns"]))
        md = hc.render_markdown(snap)
        self.assertIn("记忆校验（自述 vs 工作区事实）", md)
        self.assertIn("[文件缺失]", md)
        self.assertIn("[需复核]", md)

        # 全部提交后，提交声明可由“工作区干净 + HEAD”核对为通过
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "land all changes")
        snap2 = hc.build_snapshot(self.repo, since_hours=24, max_sessions=4,
                                  workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        claims2 = {c["text"]: c for c in snap2["verification"]["claims"]}
        self.assertEqual(claims2["已完成：已提交到 main 分支。"]["status"], "ok")

    def test_auto_refresh_skips_unchanged_and_detects_changes(self):
        first = hc.refresh_snapshot(self.repo, since_hours=24, max_sessions=4,
                                    workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        self.assertTrue(first["changed"])
        self.assertEqual(len(first["fingerprint"]), 64)
        self.assertTrue((self.repo / ".acc" / "HANDOFF.md").is_file())
        self.assertIn("verification_summary", first)
        self.assertGreaterEqual(first["verification_summary"]["checked"], 1)

        second = hc.refresh_snapshot(self.repo, since_hours=24, max_sessions=4,
                                     workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        self.assertFalse(second["changed"])
        self.assertEqual(second["sha256"], first["sha256"])

        # 工作区内容变化（即使仍为 1 个文件改动）→ 指纹变化
        (self.repo / "src" / "app.py").write_text("print('changed content')\n", encoding="utf-8")
        third = hc.refresh_snapshot(self.repo, since_hours=24, max_sessions=4,
                                    workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        self.assertTrue(third["changed"])
        self.assertNotEqual(third["fingerprint"], first["fingerprint"])

        # memory 追加内容 → 指纹变化
        today = datetime.now().strftime("%Y-%m-%d")
        mem = self.repo / ".workbuddy" / "memory" / f"{today}.md"
        mem.write_text(mem.read_text(encoding="utf-8") + "- 下一步：补一个新用例。\n", encoding="utf-8")
        fourth = hc.refresh_snapshot(self.repo, since_hours=24, max_sessions=4,
                                     workbuddy_home=self.wb_home, workbuddy_ai_home=self.wb_ai_home)
        self.assertTrue(fourth["changed"])

    def test_handoff_auto_cli_once_and_event_only_on_change(self):
        args = [sys.executable, ACC, "handoff", "auto", "--repo", str(self.repo),
                "--once", "--since-hours", "24", "--max-sessions", "4", "--format", "json"]
        p1 = subprocess.run(args, capture_output=True, text=True, env=self.env,
                            encoding="utf-8", errors="replace")
        self.assertEqual(p1.returncode, 0, p1.stderr + p1.stdout)
        d1 = json.loads(p1.stdout.strip().splitlines()[-1])
        self.assertTrue(d1["ok"])
        self.assertTrue(d1["changed"])
        self.assertEqual(d1["trigger"], "auto")
        self.assertEqual(d1["llm_calls"], 0)
        self.assertTrue((self.repo / ".acc" / "HANDOFF.json").is_file())

        p2 = subprocess.run(args, capture_output=True, text=True, env=self.env,
                            encoding="utf-8", errors="replace")
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        d2 = json.loads(p2.stdout.strip().splitlines()[-1])
        self.assertFalse(d2["changed"])

        import sqlite3
        conn = sqlite3.connect(self.env["ACC_DB"])
        try:
            count = conn.execute("SELECT COUNT(*) FROM events WHERE type='handoff.snapshot'").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 1)

    def test_daemon_handoff_repo_integration(self):
        old_env = {k: os.environ.get(k) for k in ("ACC_DB", "ACC_WORKBUDDY_HOME", "ACC_WORKBUDDY_AI_HOME")}
        os.environ["ACC_DB"] = str(self.root / "daemon-acc.db")
        os.environ["ACC_WORKBUDDY_HOME"] = str(self.wb_home)
        os.environ["ACC_WORKBUDDY_AI_HOME"] = str(self.wb_ai_home)
        try:
            from types import SimpleNamespace
            import acc as kernel
            import acc_daemon
            conn = kernel.connect()
            try:
                ns = SimpleNamespace(handoff_repo=[str(self.repo)], handoff_since_hours=24)
                out1 = acc_daemon._refresh_handoff_repos(conn, ns)
                self.assertEqual(len(out1), 1)
                self.assertTrue(out1[0]["changed"])
                self.assertTrue((self.repo / ".acc" / "HANDOFF.md").is_file())
                n1 = conn.execute("SELECT COUNT(*) FROM events WHERE type='handoff.snapshot'").fetchone()[0]
                self.assertEqual(n1, 1)
                out2 = acc_daemon._refresh_handoff_repos(conn, ns)
                self.assertFalse(out2[0]["changed"])
                n2 = conn.execute("SELECT COUNT(*) FROM events WHERE type='handoff.snapshot'").fetchone()[0]
                self.assertEqual(n2, 1)
                # 无 --handoff-repo 的老参数对象也能安全调用
                self.assertEqual(acc_daemon._refresh_handoff_repos(conn, SimpleNamespace()), [])
            finally:
                conn.close()
            parser = kernel.build_parser()
            parsed = parser.parse_args(["daemon", "run", "--once", "--handoff-repo", str(self.repo),
                                        "--handoff-since-hours", "48"])
            self.assertEqual(parsed.handoff_repo, [str(self.repo)])
            self.assertEqual(parsed.handoff_since_hours, 48)
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main(verbosity=2)