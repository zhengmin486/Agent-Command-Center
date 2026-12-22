#!/usr/bin/env python3
"""ACC v1.13 运行态轻记忆（runtime）与项目入口接入（integrate）测试。"""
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
import acc_runtime as rt
import acc_integrate as integ


class RuntimeIntegrateTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "demo-project"
        self.repo.mkdir()
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.repo / "AGENTS.md").write_text("# AGENTS\n\n已有项目约定。\n", encoding="utf-8")
        self.wb_home = self.root / "wb-home"
        self.wb_ai_home = self.root / "wb-ai-home"
        self.wb_home.mkdir()
        self.wb_ai_home.mkdir()
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.root / "acc.db")
        self.env["ACC_WORKBUDDY_HOME"] = str(self.wb_home)
        self.env["ACC_WORKBUDDY_AI_HOME"] = str(self.wb_ai_home)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args):
        return subprocess.run([sys.executable, ACC, *args], capture_output=True, text=True,
                              env=self.env, encoding="utf-8", errors="replace")

    def _write_memory(self, text: str):
        today = datetime.now().strftime("%Y-%m-%d")
        mem_dir = self.repo / ".workbuddy" / "memory"
        mem_dir.mkdir(parents=True, exist_ok=True)
        (mem_dir / "MEMORY.md").write_text("# 项目长期约定\n", encoding="utf-8")
        (mem_dir / f"{today}.md").write_text(text, encoding="utf-8")

    def test_runtime_note_brief_refresh_and_char_cap(self):
        for kind, text in [
            ("rule", "所有抓取任务必须遵守站点频率限制，禁止并发超过 2"),
            ("pitfall", "京东搜索接口偶发限流 429，需要退避重试并记录日志"),
            ("open", "BOSS 直聘验证码流程还没适配，待补"),
            ("fixed", "已修复导出 CSV 中文乱码问题"),
        ]:
            p = self._run("runtime", "note", "--repo", str(self.repo), "--kind", kind, "--text", text)
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        md = (self.repo / ".acc" / "RUNTIME.md").read_text(encoding="utf-8")
        self.assertIn("运行规则/口径", md)
        self.assertIn("踩坑/绕过", md)
        self.assertIn("开放/待修", md)
        j = json.loads((self.repo / ".acc" / "RUNTIME.json").read_text(encoding="utf-8"))
        self.assertEqual(j["version"], 1)
        self.assertEqual(j["llm_calls"], 0)
        self.assertEqual(j["counts"]["open"], 1)
        self.assertEqual(j["counts"]["rule"], 1)

        p = self._run("runtime", "brief", "--repo", str(self.repo), "--topic", "限流", "--max-chars", "260")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("限流", p.stdout)
        self.assertLessEqual(len(p.stdout), 300)
        self.assertNotIn("BOSS", p.stdout)

        p = self._run("runtime", "brief", "--repo", str(self.repo), "--format", "json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        data = json.loads(p.stdout)
        self.assertEqual(data["llm_calls"], 0)
        self.assertGreaterEqual(len(data["items"]), 3)

        # refresh 幂等
        p = self._run("runtime", "refresh", "--repo", str(self.repo), "--format", "json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertFalse(json.loads(p.stdout)["changed"])

    def test_runtime_auto_extracts_and_fingerprint_skips(self):
        self._write_memory(
            "# 今天\n\n"
            "- 用户拍板：抓取任务必须串行执行，禁止并发。\n"
            "- 下一步：处理 429 限流重试并补充记录。\n"
            "- 已修复：解决登录态失效后不刷新的问题。\n"
        )
        res = rt.refresh_runtime(self.repo, since_hours=72, force=True)
        self.assertTrue(res["changed"])
        j = json.loads((self.repo / ".acc" / "RUNTIME.json").read_text(encoding="utf-8"))
        texts = [x["text"] for x in j["items"]]
        self.assertTrue(any("必须串行执行" in t for t in texts), texts)
        self.assertTrue(any("429" in t for t in texts), texts)
        self.assertTrue(all(x["origin"] == "auto" for x in j["items"]))
        self.assertEqual(j["llm_calls"], 0)

        again = rt.refresh_runtime(self.repo, since_hours=72)
        self.assertFalse(again["changed"])

        # 修改 memory 文件后指纹变化
        today = datetime.now().strftime("%Y-%m-%d")
        f = self.repo / ".workbuddy" / "memory" / f"{today}.md"
        f.write_text(f.read_text(encoding="utf-8") + "- 踩坑：Cookie 过期导致任务失败，需要先刷新。\n", encoding="utf-8")
        third = rt.refresh_runtime(self.repo, since_hours=72)
        self.assertTrue(third["changed"])

    def test_integrate_install_idempotent_status_and_uninstall(self):
        (self.repo / "CLAUDE.md").write_text("# CLAUDE\n\nClaude 约定。\n", encoding="utf-8")
        mem = self.repo / ".workbuddy" / "memory"
        mem.mkdir(parents=True)
        (mem / "MEMORY.md").write_text("# 项目记忆\n\n重要约定。\n", encoding="utf-8")
        today = datetime.now().strftime("%Y-%m-%d")
        (mem / f"{today}.md").write_text("- 下一步：观察运行状态。\n", encoding="utf-8")

        p = self._run("integrate", "install", "--repo", str(self.repo), "--format", "json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])
        actions = {f["rel"]: f["action"] for f in data["files"]}
        self.assertEqual(actions["AGENTS.md"], "inserted")
        self.assertEqual(actions["CLAUDE.md"], "inserted")
        self.assertEqual(actions[".workbuddy/memory/MEMORY.md"], "inserted")
        self.assertEqual(actions[".workbuddy-ai/memory/MEMORY.md"], "skipped_missing")
        self.assertTrue((self.repo / ".acc" / "HANDOFF.md").is_file())
        self.assertTrue((self.repo / ".acc" / "RUNTIME.md").is_file())

        for rel in ("AGENTS.md", "CLAUDE.md", ".workbuddy/memory/MEMORY.md"):
            text = (self.repo / rel).read_text(encoding="utf-8")
            self.assertEqual(text.count("ACC:ENTRY:START"), 1, rel)
            self.assertIn("acc handoff resume --repo .", text)
            self.assertIn("acc runtime brief --repo . --topic", text)
            self.assertIn("已有项目约定" if rel == "AGENTS.md" else ("Claude" if rel == "CLAUDE.md" else "重要约定"), text)

        # 二次安装幂等
        p2 = self._run("integrate", "install", "--repo", str(self.repo), "--format", "json")
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        d2 = json.loads(p2.stdout)
        actions2 = {f["rel"]: f["action"] for f in d2["files"]}
        self.assertEqual(actions2["AGENTS.md"], "unchanged")
        self.assertEqual(actions2["CLAUDE.md"], "unchanged")
        self.assertEqual(actions2[".workbuddy/memory/MEMORY.md"], "unchanged")

        # 自检
        p3 = self._run("integrate", "status", "--repo", str(self.repo), "--format", "json")
        self.assertEqual(p3.returncode, 0, p3.stderr + p3.stdout)
        st = json.loads(p3.stdout)
        self.assertTrue(st["ok"])
        self.assertTrue(st["entry_ok"])
        self.assertTrue(st["handoff"]["exists"])
        self.assertTrue(st["runtime"]["exists"])
        self.assertGreater(st["recent_usage"]["hits"], 0)

        # 卸载保留原文
        p4 = self._run("integrate", "uninstall", "--repo", str(self.repo), "--format", "json")
        self.assertEqual(p4.returncode, 0, p4.stderr + p4.stdout)
        self.assertNotIn("ACC:ENTRY", (self.repo / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("已有项目约定", (self.repo / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("重要约定", (mem / "MEMORY.md").read_text(encoding="utf-8"))

    def test_integrate_status_missing_everything(self):
        empty = self.root / "empty"
        empty.mkdir()
        res = integ.status(empty)
        self.assertFalse(res["ok"])
        self.assertFalse(res["entry_ok"])
        self.assertFalse(res["files"][0]["exists"])

    def test_handoff_auto_refreshes_runtime(self):
        self._write_memory("- 下一步：处理接口 429 限流重试。\n")
        p = self._run("handoff", "auto", "--repo", str(self.repo), "--once", "--format", "json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        data = json.loads(p.stdout)
        self.assertTrue(data["runtime"]["changed"])
        self.assertTrue((self.repo / ".acc" / "RUNTIME.json").is_file())
        p2 = self._run("handoff", "auto", "--repo", str(self.repo), "--once", "--format", "json")
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        self.assertFalse(json.loads(p2.stdout)["runtime"]["changed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)