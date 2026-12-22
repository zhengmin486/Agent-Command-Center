#!/usr/bin/env python3
"""ACC v0.9 端到端回归测试（标准库 unittest，不依赖第三方包）。"""
from __future__ import annotations

import json
import ssl
import shutil
import re
import http.client
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC = str(HERE / "acc.py")

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import acc as kernel  # noqa: E402


class AccTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "acc.db"
        self.env = os.environ.copy()
        self.env["ACC_DB"] = str(self.db)
        # 测试库隔离：不自动在 PC 登记 Node/授权/拉起后台执行器进程（专项测试见 test_acc_executor_autoprovision.py）
        self.env["ACC_EXECUTOR_AUTO_PROVISION"] = "0"
        self.env["ACC_EXECUTOR_AUTOSPAWN"] = "0"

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

    def make_work(self, wid=None, title="测试工作项", reviewer="doubao", checks=None):
        args = ["work", "create", "--title", title, "--goal", "目标", "--acceptance", "验收标准",
                "--reviewer", reviewer]
        for c in (checks or []):
            args += ["--acceptance-check", c]
        self.run_acc(*args)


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
                     "--next", "补齐剩余 2 个工具", "--do-not-redo", "不要重写已有 6 个工具", "--unknown", "未自检",
                     "--constraint", "只使用标准库", "--decision", "保留 draft.json 的 schema")
        payload = json.loads(self.run_acc("handoff", "show", "--id", "H-1", "--format", "json"))
        self.assertEqual(payload["entry_commit"], "abc1234")
        self.assertEqual(payload["next_action"], "补齐剩余 2 个工具")
        self.assertEqual(payload["facts"][0]["verification"], "registered")
        self.assertEqual(payload["constraints"], ["只使用标准库"])
        self.assertEqual(payload["decisions"], ["保留 draft.json 的 schema"])
        self.assertEqual(payload["self_reports"][0], "已完成：完成 6/8；下一步：补齐剩余 2 个工具；阻塞：需要上一版 schema 样例")
        resume = self.run_acc("resume", "--work", "W-1")
        self.assertIn("## 约束", resume)
        self.assertIn("## 已做决策", resume)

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
        self.run_acc("attempt", "artifact", "--attempt", "A-2", "--fence", "2", "--kind", "file",
                     "--locator", "final.json", "--desc", "接手方最终文件")
        self.run_acc("attempt", "complete", "--attempt", "A-2", "--fence", "2", "--summary", "完成")
        # v0.7 证据门：有交接包时，未核验任何产物不能验收（交接确认 ≠ 完成）
        err = self.run_acc("work", "accept", "--work", "W-1", "--agent", "doubao", "--note", "无证据", expect=1)
        self.assertIn("已核验产物", err)
        self.run_acc("artifact", "verify", "--id", "ART-2", "--by", "doubao", "--note", "核对 final.json")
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
        self.make_work(checks=["README 必须包含精确二级标题 ## Usage examples"])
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
                     "--do-not-redo", "不要重写已有 6 个工具", "--unknown", "未自检",
                     "--acceptance-check", "README 不得出现 not implemented",
                     "--file-to-read", "draft.json", "--file-to-read", "README.md")

        # 默认 lean：只给接手 Agent 必要信息，不带操作方命令/仓库外绝对路径
        out = self.run_acc("resume", "--work", "W-1")
        self.assertIn("接手入口", out)
        self.assertIn("abc1234", out)
        self.assertIn("补齐最后 2 个工具", out)
        self.assertIn("python3 -m json.tool draft.json", out)
        self.assertIn("仅登记", out)
        self.assertIn("不要创建或更新任务清单", out)
        self.assertIn("不要查找或调用交接命令行工具", out)
        self.assertIn("不要列目录或递归搜索", out)
        self.assertIn("除给定验收命令外不要运行演示或额外验证命令", out)
        self.assertIn("## 验收细则（必须逐条满足）", out)
        self.assertIn("README 必须包含精确二级标题 ## Usage examples", out)
        self.assertIn("README 不得出现 not implemented", out)
        self.assertIn("## 最小读取集", out)
        self.assertIn("`draft.json`、`README.md`", out)
        self.assertIn("draft.json", out)
        self.assertNotIn(str(HERE), out)
        self.assertNotIn("acc handoff", out)
        self.assertNotIn("acc attempt", out)
        self.assertNotIn("acc status", out)
        self.assertNotIn("acc approval", out)
        self.assertNotIn("acc resume", out)
        self.assertNotIn("上一执行者自述", out)
        self.assertIn("已省略 1 项", out)
        self.assertLess(len(out), 4000, "resume 输出应保持精简")

        data = json.loads(self.run_acc("resume", "--work", "W-1", "--format", "json"))
        self.assertEqual(data["profile"], "lean")
        self.assertEqual(data["handoff"]["entry_commit"], "abc1234")
        self.assertEqual(data["work"]["acceptance_checks"],
                         ["README 必须包含精确二级标题 ## Usage examples", "README 不得出现 not implemented"])
        self.assertEqual(data["handoff"]["files_to_read"], ["draft.json", "README.md"])
        self.assertNotIn("self_reports", data["handoff"])
        kinds = {a["kind"] for a in data["artifacts"]}
        self.assertNotIn("snapshot", kinds)
        self.assertEqual(data["artifacts_omitted"], 1)
        lean_json = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(str(HERE), lean_json)
        self.assertNotIn("acc handoff", lean_json)

        show = self.run_acc("handoff", "show", "--id", "H-1")
        self.assertIn("## 验收细则（必须逐条满足）", show)
        self.assertIn("README 必须包含精确二级标题 ## Usage examples", show)
        self.assertIn("## 最小读取集", show)
        self.assertIn("`draft.json`、`README.md`", show)

        # --file-to-read 必须是仓库内相对路径，避免把绝对路径写进 lean resume
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2",
                     "--file-to-read", str(HERE), expect=1)

        full_out = self.run_acc("resume", "--work", "W-1", "--profile", "full")
        self.assertIn("acc handoff ack", full_out)
        self.assertIn("上一执行者自述", full_out)
        self.assertIn("README 必须包含精确二级标题 ## Usage examples", full_out)
        self.assertIn("## 最小读取集", full_out)
        full_data = json.loads(self.run_acc("resume", "--work", "W-1", "--format", "json", "--profile", "full"))
        self.assertEqual(full_data["profile"], "full")
        self.assertIn("snapshot", {a["kind"] for a in full_data["artifacts"]})

        project = Path(self.tmp.name) / "project"
        self.run_acc("resume", "--work", "W-1", "--write", str(project))
        target = project / ".acc" / "resume.md"
        self.assertTrue(target.exists())
        written = target.read_text(encoding="utf-8")
        self.assertIn("接手入口", written)
        self.assertIn("不要创建或更新任务清单", written)
        self.assertIn("README 必须包含精确二级标题 ## Usage examples", written)
        self.assertIn("## 最小读取集", written)
        self.assertNotIn("acc handoff", written)
        self.assertNotIn(str(HERE), written)

    def test_intent_idempotency_and_unknown(self):
        self.seed_agents()
        self.make_work()
        out1 = self.run_acc("intent", "record", "--work", "W-1", "--action", "push", "--idem-key", "k1")
        self.assertIn("I-1", out1)
        out2 = self.run_acc("intent", "record", "--work", "W-1", "--action", "push", "--idem-key", "k1")
        self.assertIn("幂等命中", out2)
        out3 = self.run_acc("intent", "settle", "--id", "I-1", "--outcome", "unknown")
        self.assertIn("禁止自动重试", out3)


class TestRemoteControl(AccTestCase):
    def _setup_node_and_wake(self):
        self.seed_agents()
        self.run_acc("node", "register", "--id", "sora", "--name", "Sora", "--platform", "windows")
        self.run_acc("node", "heartbeat", "--id", "sora")
        self.run_acc("node", "bind", "--node", "sora", "--agent", "workbuddy-2")
        self.run_acc("agent", "capabilities", "--id", "workbuddy-2", "--capabilities", "observe,wake")
        cmd = f'"{sys.executable}" -c "print(\'woke\')"'
        self.run_acc("agent", "wake-config", "--id", "workbuddy-2", "--command", cmd)

    def test_node_register_heartbeat_bind_and_plan(self):
        self._setup_node_and_wake()
        self.make_work()
        self.run_acc("node", "register", "--id", "sora", "--name", "重复节点", expect=1)
        out = self.run_acc("node", "show", "--id", "sora")
        self.assertIn("workbuddy-2", out)
        self.assertIn("online", out)
        plan = self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1")
        self.assertIn("唤醒计划", plan)
        self.assertIn("未启动任何进程", plan)
        self.assertIn("尚无已批准审批", plan)
        listing = self.run_acc("wake", "--list", "--work", "W-1")
        self.assertIn("WK-1", listing)
        self.assertIn("planned", listing)

    def test_approval_fingerprint_reviewer_highrisk_and_expiry(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1",
                     "--attempt", "A-1", "--fence", "1", "--action", "run_shell",
                     "--scope", "repo:demo-project", "--risk", "medium",
                     "--expires-at", "2099-01-01T00:00:00+08:00", "--note", "跑验收命令")
        pending = self.run_acc("approval", "list", "--work", "W-1", "--status", "pending")
        self.assertIn("AP-1", pending)
        resume = json.loads(self.run_acc("resume", "--work", "W-1", "--format", "json"))
        self.assertEqual(resume["pending_approvals"][0]["id"], "AP-1")
        self.assertIn("AP-1", self.run_acc("resume", "--work", "W-1"))
        self.assertIn("待审批 1 项", resume["pending"])

        # 指纹不匹配、自批、非 reviewer 都不能决定
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "approve",
                     "--by", "user", "--fingerprint", "deadbeef", expect=1)
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "approve", "--by", "workbuddy-1", expect=1)
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "approve", "--by", "workbuddy-2", expect=1)
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "approve", "--by", "doubao", "--note", "允许")
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "reject", "--by", "user", expect=1)
        self.assertIn("approved", self.run_acc("approval", "show", "--id", "AP-1"))

        # 高风险只能由 user 决定
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-2",
                     "--action", "deploy", "--scope", "prod", "--risk", "high")
        self.run_acc("approval", "decide", "--id", "AP-2", "--decision", "approve", "--by", "doubao", expect=1)
        self.run_acc("approval", "decide", "--id", "AP-2", "--decision", "approve", "--by", "user")

        # 过期审批落为 expired，不能再决定
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-2",
                     "--action", "push", "--scope", "repo", "--risk", "low",
                     "--expires-at", "2099-01-01T00:00:00+00:00")
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00+00:00' WHERE id='AP-3'")
        conn.commit()
        conn.close()
        self.run_acc("approval", "list", "--work", "W-1", "--status", "pending")
        self.assertIn("expired", self.run_acc("approval", "show", "--id", "AP-3"))
        self.run_acc("approval", "decide", "--id", "AP-3", "--decision", "approve", "--by", "user", expect=1)

    def test_wake_execute_gates_and_one_time_approval(self):
        self._setup_node_and_wake()
        self.make_work()
        # 没有审批不能执行
        self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1", "--execute", expect=1)

        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-2",
                     "--requested-by", "doubao",
                     "--action", "wake:workbuddy-2", "--scope", "work:W-1", "--risk", "medium")
        # 请求发起方 doubao 不能自己批准（虽然它是 reviewer）
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "approve", "--by", "doubao", expect=1)
        self.run_acc("approval", "decide", "--id", "AP-1", "--decision", "approve", "--by", "user")
        out = self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1",
                           "--approval", "AP-1", "--execute")
        self.assertIn("已唤醒 workbuddy-2", out)
        self.assertIn("woke", out)
        self.assertIn("WK-1", self.run_acc("wake", "--list", "--work", "W-1"))
        # 一次性批准：同一审批不能再次执行
        self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1",
                     "--approval", "AP-1", "--execute", expect=1)

        # 目标 Agent 与审批目标不一致
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "doubao",
                     "--action", "wake:doubao", "--scope", "work:W-1", "--risk", "low")
        self.run_acc("approval", "decide", "--id", "AP-2", "--decision", "approve", "--by", "user")
        self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1",
                     "--approval", "AP-2", "--execute", expect=1)

        # 节点离线 / Agent 额度耗尽时拒绝唤醒
        self.run_acc("node", "heartbeat", "--id", "sora", "--status", "offline")
        self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1", expect=1)
        self.run_acc("node", "heartbeat", "--id", "sora", "--status", "online")
        self.run_acc("agent", "quota", "--id", "workbuddy-2", "--state", "exhausted")
        self.run_acc("wake", "--agent", "workbuddy-2", "--work", "W-1", expect=1)


class TestChatApproval(AccTestCase):
    def _new_desktop_approval(self, note="会话审批测试"):
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1",
                     "--requested-by", "doubao", "--action", "desktop.task",
                     "--scope", "sora:desktop:main",
                     "--payload", '{"task":"签到任务","actions":["desktop.screenshot","desktop.click"],"max_actions":5}',
                     "--risk", "high", "--expires-at", "2099-01-01T00:00:00+08:00", "--note", note)

    def test_chat_ask_and_reply_flow(self):
        self.seed_agents()
        self.make_work()
        self._new_desktop_approval()
        asked = json.loads(self.run_acc("approval", "ask", "--id", "AP-1", "--format", "json"))
        self.assertIn("【ACC 授权请求】", asked["prompt"])
        self.assertIn("任务：签到任务", asked["prompt"])
        self.assertIn("desktop.screenshot, desktop.click", asked["prompt"])
        self.assertIn("最多执行：5 个动作", asked["prompt"])
        self.assertIn("请直接回复「批准」或「拒绝」", asked["prompt"])
        self.assertEqual(asked["task"], "签到任务")
        fp = asked["fingerprint"]

        # 模棱两可的回复不能代替用户决定
        self.run_acc("approval", "reply", "--id", "AP-1", "--reply", "看起来还行", "--fingerprint", fp, expect=1)
        self.run_acc("approval", "reply", "--id", "AP-1", "--reply", "批准", "--fingerprint", "deadbeef", expect=1)
        self.assertIn("pending", self.run_acc("approval", "show", "--id", "AP-1"))

        out = self.run_acc("approval", "reply", "--id", "AP-1", "--reply", "批准。", "--fingerprint", fp)
        self.assertIn("approved", out)
        self.assertIn("via chat", out)
        self.assertIn("本次任务授权已生效", out)
        show = self.run_acc("approval", "show", "--id", "AP-1")
        self.assertIn("decided_by：user", show)
        self.assertIn("用户文字回复：批准", show)
        self.assertIn("task：签到任务", show)
        self.assertIn("executor act --approval AP-1", show)
        events = self.run_acc("events", "--work", "W-1")
        self.assertIn("approval.asked", events)
        self.assertIn("approval.approved", events)
        self.assertIn("actor=user", events)

        # 一次性：已经决定的审批不能再次回复
        self.run_acc("approval", "reply", "--id", "AP-1", "--reply", "拒绝", "--fingerprint", fp, expect=1)

        # 拒绝路径
        self._new_desktop_approval(note="会话拒绝测试")
        out = self.run_acc("approval", "reply", "--id", "AP-2", "--reply", "拒绝")
        self.assertIn("rejected", out)
        self.assertIn("decided_by：user", self.run_acc("approval", "show", "--id", "AP-2"))


class TestMobileApprovalBridge(AccTestCase):
    def _free_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def _start_bridge(self):
        port = self._free_port()
        proc = subprocess.Popen(
            [sys.executable, ACC, "bridge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8",
        )
        for _ in range(80):
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                self.fail(f"bridge 提前退出：{out}")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.3) as r:
                    if r.status == 200:
                        return proc, port
            except Exception:
                time.sleep(0.1)
        proc.terminate()
        self.fail("bridge 启动超时")

    def _http(self, url, form=None):
        data = urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def _new_approval(self, action="gui:workbuddy:checkin", scope="sora:WorkBuddy", risk="medium"):
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1",
                     "--requested-by", "doubao", "--action", action, "--scope", scope,
                     "--risk", risk, "--expires-at", "2099-01-01T00:00:00+08:00", "--note", "手机审批测试")

    def _link(self, apid, port, expect=0):
        out = self.run_acc("approval", "link", "--id", apid, "--ttl", "10",
                           "--base-url", f"http://127.0.0.1:{port}", "--format", "json", expect=expect)
        return json.loads(out) if expect == 0 else out

    def test_mobile_link_end_to_end_and_security(self):
        self.seed_agents()
        self.make_work()
        self._new_approval()
        proc, port = self._start_bridge()
        try:
            data = self._link("AP-1", port)
            url = data["url"]
            status, body = self._http(url)
            self.assertEqual(status, 200)
            self.assertIn('class="decision"', body)
            self.assertIn('>拒绝</button>', body)
            self.assertIn('>批准</button>', body)
            self.assertIn('class="reject"', body)
            self.assertIn('class="approve"', body)
            self.assertNotIn("gui:workbuddy:checkin", body)
            self.assertNotIn("textarea", body)
            self.assertNotIn('class="meta"', body)

            status, body = self._http(url, {
                "decision": "approve", "fingerprint": data["fingerprint"], "note": "手机确认",
            })
            self.assertEqual(status, 200, body)
            self.assertIn("已批准", body)
            show = self.run_acc("approval", "show", "--id", "AP-1")
            self.assertIn("approved", show)
            self.assertIn("decided_by：user", show)

            # 单次链接：同一链接再次提交必须失败，状态不回退
            status, body = self._http(url, {"decision": "approve", "fingerprint": data["fingerprint"]})
            self.assertEqual(status, 400, body)
            self.assertIn("使用", body)
            self.assertIn("approved", self.run_acc("approval", "show", "--id", "AP-1"))

            # 已决定的审批不能再签发链接
            self._link("AP-1", port, expect=1)

            # 篡改签名/载荷失败
            token = url.rsplit("/", 1)[-1]
            tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
            status, body = self._http(f"http://127.0.0.1:{port}/approve/{tampered}")
            self.assertEqual(status, 400, body)
            self.assertIn("签名无效", body)

            # 指纹不匹配：不能把链接批准套到另一个动作
            self._new_approval(action="gui:workbuddy:logout", scope="sora:WorkBuddy", risk="low")
            data2 = self._link("AP-2", port)
            status, body = self._http(data2["url"], {"decision": "approve", "fingerprint": "deadbeef"})
            self.assertEqual(status, 400, body)
            self.assertIn("指纹不匹配", body)
            self.assertIn("pending", self.run_acc("approval", "show", "--id", "AP-2"))

            # 过期链接失败
            self._new_approval(action="gui:workbuddy:other", scope="sora:WorkBuddy", risk="low")
            data3 = self._link("AP-3", port)
            conn = sqlite3.connect(self.db)
            conn.execute("UPDATE approval_tokens SET expires_at='2000-01-01T00:00:00Z' WHERE approval_id='AP-3'")
            conn.commit()
            conn.close()
            status, body = self._http(data3["url"])
            self.assertEqual(status, 400, body)
            self.assertIn("过期", body)
            self.assertIn("pending", self.run_acc("approval", "show", "--id", "AP-3"))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()


class TestDesktopExecutor(AccTestCase):
    def _task(self, actions=None, max_actions=3, risk="high", task="桌面测试任务",
              expires_at="2099-01-01T00:00:00+08:00", note="桌面执行器任务测试", expect=0):
        policy = {"task": task}
        if actions is not None:
            policy["actions"] = actions
        if max_actions is not None:
            policy["max_actions"] = max_actions
        payload_json = json.dumps(policy, ensure_ascii=False)
        out = self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1",
                           "--requested-by", "workbuddy-2", "--action", "desktop.task",
                           "--scope", "sora:desktop", "--payload", payload_json, "--risk", risk,
                           "--expires-at", expires_at, "--note", note, expect=expect)
        if expect:
            return out
        apid = out.split("已提交审批 ", 1)[1].split("：", 1)[0]
        conn = sqlite3.connect(self.db)
        fp = conn.execute("SELECT fingerprint FROM approvals WHERE id=?", (apid,)).fetchone()[0]
        conn.close()
        return apid, fp

    def test_task_policy_fingerprint_enrollment_and_gates(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("node", "register", "--id", "sora", "--name", "Sora", "--platform", "windows")
        self.run_acc("executor", "enroll", "--node", "sora", expect=1)  # 必须 --confirm-pc
        self.run_acc("executor", "serve", "--once", expect=1)  # 未授权不能执行

        ap1, fp1 = self._task(actions=["desktop.screenshot", "desktop.click"], max_actions=3, risk="medium")
        ap2, fp2 = self._task(actions=["desktop.screenshot", "desktop.click"], max_actions=2)
        self.assertNotEqual(fp1, fp2, "任务策略（含 max_actions）必须参与指纹")
        show = self.run_acc("approval", "show", "--id", ap1)
        self.assertIn("task：桌面测试任务", show)
        self.assertIn("最多执行：3 个动作", show)
        self.assertIn("desktop.screenshot, desktop.click", show)

        # 旧式单动作桌面授权被拒绝，必须按任务申请
        out = self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1",
                           "--requested-by", "workbuddy-2", "--action", "desktop.click",
                           "--scope", "sora:desktop", "--payload", '{"x":1,"y":2}', expect=1)
        self.assertIn("desktop.task", out)
        # 非法策略被拒绝
        self.assertIn("max_actions", self._task(max_actions=101, expect=1))
        self.assertIn("白名单", self._task(actions=["desktop.rm_rf"], expect=1))

        self.run_acc("executor", "enroll", "--node", "sora", "--confirm-pc")
        self.assertIn("已授权 Node sora", self.run_acc("executor", "status"))

        # reviewer Agent 批准任务也不能放行；必须 user 本人批准
        self.run_acc("approval", "decide", "--id", ap1, "--decision", "approve", "--by", "doubao",
                     "--fingerprint", fp1)
        out = self.run_acc("executor", "act", "--approval", ap1, "--action", "desktop.screenshot",
                           "--payload", '{"region":[0,0,320,200]}', expect=1)
        self.assertIn("只能由 user 本人批准", out)
        out = self.run_acc("executor", "serve", "--once", "--workdir", str(Path(self.tmp.name) / "out"))
        self.assertIn("只能由 user 本人批准", out)

        ap_user, fp_user = self._task(actions=["desktop.screenshot", "desktop.click"], max_actions=3,
                                      task="用户批准的任务")
        self.run_acc("approval", "decide", "--id", ap_user, "--decision", "approve", "--by", "user",
                     "--fingerprint", fp_user)
        queued = json.loads(self.run_acc("executor", "act", "--approval", ap_user, "--action", "desktop.screenshot",
                                         "--payload", '{"region":[0,0,320,200]}', "--format", "json"))
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(queued["action"], "desktop.screenshot")

        # 任务内未授权动作 / 非法参数被拒绝，且不占用额度
        out = self.run_acc("executor", "act", "--approval", ap_user, "--action", "desktop.press_key",
                           "--payload", '{"keys":"enter"}', expect=1)
        self.assertIn("不在本次任务授权范围内", out)
        out = self.run_acc("executor", "act", "--approval", ap_user, "--action", "desktop.click",
                           "--payload", '{}', expect=1)
        self.assertIn("整数 x", out)
        self.assertIn("共 1/3（排队 1", self.run_acc("approval", "show", "--id", ap_user))

        # 篡改任务策略后指纹失配，拒绝排队
        self.run_acc("approval", "decide", "--id", ap2, "--decision", "approve", "--by", "user",
                     "--fingerprint", fp2)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE approvals SET payload=? WHERE id=?",
                     (json.dumps({"task": "被篡改的任务", "actions": ["desktop.screenshot"], "max_actions": 3},
                                 ensure_ascii=False), ap2))
        conn.commit()
        conn.close()
        out = self.run_acc("executor", "act", "--approval", ap2, "--action", "desktop.screenshot",
                           "--payload", '{}', expect=1)
        self.assertIn("指纹", out)

        # 手动结束任务：取消排队动作，之后不能再排队
        out = self.run_acc("approval", "close", "--id", ap_user, "--reason", "测试结束")
        self.assertIn("取消排队动作 1 条", out)
        show = self.run_acc("approval", "show", "--id", ap_user)
        self.assertIn("任务授权关闭", show)
        self.assertIn("测试结束", show)
        out = self.run_acc("executor", "act", "--approval", ap_user, "--action", "desktop.screenshot",
                           "--payload", '{}', expect=1)
        self.assertIn("任务授权已关闭", out)

        # 任务过期：自动落为 expired 并取消排队动作
        ap3, fp3 = self._task(actions=["desktop.screenshot"], max_actions=1)
        self.run_acc("approval", "decide", "--id", ap3, "--decision", "approve", "--by", "user",
                     "--fingerprint", fp3)
        self.run_acc("executor", "act", "--approval", ap3, "--action", "desktop.screenshot", "--payload", '{}')
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00Z' WHERE id=?", (ap3,))
        conn.commit()
        conn.close()
        self.run_acc("executor", "status")
        show = self.run_acc("approval", "show", "--id", ap3)
        self.assertIn("[expired]", show)
        self.assertIn("授权已过期", show)
        conn = sqlite3.connect(self.db)
        status = conn.execute("SELECT status FROM executor_runs WHERE approval_id=?", (ap3,)).fetchone()[0]
        conn.close()
        self.assertEqual(status, "cancelled")

        self.run_acc("executor", "revoke")
        self.run_acc("executor", "serve", "--once", expect=1)
        out = self.run_acc("executor", "act", "--approval", ap3, "--action", "desktop.screenshot",
                           "--payload", '{}', expect=1)
        self.assertIn("PC 一次性授权", out)

    @unittest.skipUnless(os.name == "nt", "桌面截图只在 Windows 本机测试")
    def test_task_approval_covers_multiple_actions_and_auto_closes(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("未安装 Pillow")
        self.seed_agents()
        self.make_work()
        self.run_acc("node", "register", "--id", "sora", "--name", "Sora", "--platform", "windows")
        self.run_acc("executor", "enroll", "--node", "sora", "--confirm-pc")
        apid, fp = self._task(actions=["desktop.screenshot"], max_actions=2, task="连续截图任务")
        self.run_acc("approval", "decide", "--id", apid, "--decision", "approve", "--by", "user",
                     "--fingerprint", fp)
        outdir = Path(self.tmp.name) / "out"

        # 同一任务授权内连续两个动作：无需再次请求用户批准
        self.run_acc("executor", "act", "--approval", apid, "--action", "desktop.screenshot",
                     "--payload", '{"region":[0,0,320,200]}')
        out = self.run_acc("executor", "serve", "--once", "--workdir", str(outdir))
        self.assertIn("成功", out)
        self.assertEqual(len(list(outdir.glob("*.png"))), 1)
        show = self.run_acc("approval", "show", "--id", apid)
        self.assertIn("共 1/2", show)
        self.assertNotIn("任务授权关闭", show)
        self.assertIn("进度=1/2", self.run_acc("executor", "status"))

        self.run_acc("executor", "act", "--approval", apid, "--action", "desktop.screenshot",
                     "--payload", '{"region":[0,0,320,200]}')
        out = self.run_acc("executor", "serve", "--once", "--workdir", str(outdir))
        self.assertIn("成功", out)
        self.assertIn("已自动关闭", out)
        self.assertEqual(len(list(outdir.glob("*.png"))), 2)
        show = self.run_acc("approval", "show", "--id", apid)
        self.assertIn("共 2/2", show)
        self.assertIn("达到任务授权动作上限（2）", show)

        # 达到上限并自动关闭后，不能再排队，也不会重复执行
        out = self.run_acc("executor", "act", "--approval", apid, "--action", "desktop.screenshot",
                           "--payload", '{}', expect=1)
        self.assertIn("任务授权已关闭", out)
        out2 = self.run_acc("executor", "serve", "--once", "--workdir", str(outdir))
        self.assertNotIn("成功", out2)
        self.assertEqual(len(list(outdir.glob("*.png"))), 2)


class TestLocalAgentDiscovery(AccTestCase):
    def make_snapshot(self):
        snapshot = {
            "platform": "windows",
            "registry": [
                {"name": "豆包", "version": "2.40.20", "install_location": "", "icon": r"C:\Users\test\AppData\Local\Doubao\Application\app\Doubao.exe"},
                {"name": "WorkBuddy 5.12.1", "version": "5.12.1", "install_location": r"D:\WorkBuddy", "icon": r"D:\WorkBuddy\WorkBuddy.exe"},
                {"name": "WorkBuddy AI 5.12.5", "version": "5.12.5", "install_location": r"E:\Program Files\WorkBuddy", "icon": r"E:\Program Files\WorkBuddy\WorkBuddyAI.exe"},
                {"name": "TRAE CN (User)", "version": "3.4.37", "install_location": r"E:\Program Files\TRAE", "icon": r"E:\Program Files\TRAE\Trae CN.exe"},
                {"name": "Cursor (User)", "version": "3.35.11", "install_location": r"E:\Program Files\Cursor", "icon": r"E:\Program Files\Cursor\Cursor.exe"},
                {"name": "Qoder 0.5.13", "version": "0.5.13", "install_location": "", "icon": r"E:\Qoder\Qoder.exe"},
                {"name": "Qoder CN 0.6.2", "version": "0.6.2", "install_location": "", "icon": r"C:\Users\test\AppData\Local\Programs\Qoder CN\uninstallerIcon.ico"},
                {"name": "ZCode 4.2.0", "version": "4.2.0", "install_location": r"E:\zcode", "icon": r"E:\zcode\ZCode.exe"},
                {"name": "DeepSeek Harness 0.2.1-rc.2", "version": "0.2.1-rc.2", "install_location": r"D:\DeepSeek Harness", "icon": r"D:\DeepSeek Harness\DeepSeek Harness.exe"},
                {"name": "HireMe AI 0.3.44", "version": "0.3.44", "install_location": "", "icon": r"D:\apps\Electron\Electron.exe"},
                {"name": "Copilot", "version": "159.0.4402.72", "install_location": r"C:\Program Files (x86)\Microsoft\Copilot\Application", "icon": r"C:\Program Files (x86)\Microsoft\Copilot\Application\159.0.4402.72\copilotapp.exe"},
            ],
            "processes": [
                r"C:\Users\test\AppData\Local\Doubao\Application\app\Doubao.exe",
                r"D:\WorkBuddy\versions\5.13.1\WorkBuddy-app.exe",
                r"E:\Program Files\WorkBuddy\versions\5.12.5\WorkBuddyAI-app.exe",
                r"E:\Program Files\Cursor\Cursor.exe",
            ],
            "cli": {
                "claude": r"E:\Program Files\ClaudeCode\claude.exe",
                "cursor": r"E:\Program Files\Cursor\resources\app\bin\cursor.cmd",
                "dsh": r"C:\Users\test\AppData\Roaming\npm\dsh.cmd",
            },
            "extra_paths": [r"C:\Users\test\.codex\plugins\.plugin-appserver\codex.exe"],
            "existing_dirs": [],
            "versions": {
                "claude-code": "2.1.349", "codex": "0.163.0-alpha.10.2",
                "cursor": "3.35.4", "deepseek-harness": "0.2.0-rc.2",
            },
        }
        path = Path(self.tmp.name) / "snapshot.json"
        path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        return path

    def test_discover_snapshot_and_idempotent_register(self):
        snapshot = self.make_snapshot()
        out = self.run_acc("agent", "discover", "--snapshot", str(snapshot), "--json")
        data = json.loads(out)
        by_id = {a["id"]: a for a in data["agents"]}
        expected = {
            "doubao", "workbuddy", "workbuddy-ai", "trae-cn", "cursor", "qoder", "qoder-cn",
            "zcode", "deepseek-harness", "hireme", "microsoft-copilot", "claude-code", "codex",
        }
        self.assertTrue(expected.issubset(set(by_id)), msg=f"missing: {expected - set(by_id)}")
        self.assertNotIn("qianwen", by_id)  # 快照里没有千问
        self.assertEqual(by_id["workbuddy"]["version"], "5.13.1")       # 运行中版本优先于陈旧注册表
        self.assertEqual(by_id["workbuddy-ai"]["version"], "5.12.5")
        self.assertEqual(by_id["qoder"]["version"], "0.5.13")
        self.assertEqual(by_id["qoder-cn"]["version"], "0.6.2")
        self.assertEqual(by_id["cursor"]["version"], "3.35.11")        # 应用版本优先于捆绑 CLI
        self.assertEqual(by_id["deepseek-harness"]["version"], "0.2.1-rc.2")
        self.assertEqual(by_id["claude-code"]["version"], "2.1.349")
        self.assertEqual(by_id["codex"]["version"], "0.163.0-alpha.10.2")
        self.assertTrue(by_id["hireme"]["executable"].endswith("Electron.exe"))
        self.assertTrue(by_id["claude-code"]["cli"].endswith("claude.exe"))
        self.assertTrue(by_id["codex"]["executable"].endswith("codex.exe"))
        self.assertTrue(all(a["runtime"] for a in data["agents"]))

        self.run_acc("node", "register", "--id", "sora", "--name", "Sora", "--platform", "windows")
        self.run_acc("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer",
                     "--formats", "skill", "--capabilities", "observe,verify")
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy", "--role", "executor",
                     "--formats", "skill", "--capabilities", "observe,wake", "--node", "sora")

        out = self.run_acc("agent", "discover", "--snapshot", str(snapshot), "--register", "--node", "sora")
        self.assertIn("新增 11", out)
        self.assertIn("已更新 2", out)
        self.assertIn("能力保持 unknown", out)

        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        rows = {r["id"]: r for r in conn.execute("SELECT * FROM agents")}
        self.assertEqual(len(rows), 13)
        # 已存在 Agent：保留核心字段，仅补全空 product/node 与发现备注
        self.assertEqual(rows["doubao"]["capabilities"], "observe,verify")
        self.assertEqual(rows["doubao"]["role"], "reviewer")
        self.assertEqual(rows["doubao"]["product"], "Doubao")
        self.assertEqual(rows["doubao"]["node_id"], "sora")
        self.assertIn("【本地发现】", rows["doubao"]["note"])
        self.assertEqual(rows["workbuddy"]["capabilities"], "observe,wake")
        self.assertEqual(rows["workbuddy"]["formats"], "skill")
        self.assertEqual(rows["workbuddy"]["node_id"], "sora")
        self.assertIn("5.13.1", rows["workbuddy"]["note"])
        # 新 Agent：能力默认 unknown、wake 空、绑定节点
        for aid in ("claude-code", "codex", "cursor", "qoder", "qoder-cn", "workbuddy-ai",
                    "trae-cn", "zcode", "deepseek-harness", "hireme", "microsoft-copilot"):
            self.assertEqual(rows[aid]["capabilities"], "unknown", aid)
            self.assertIsNone(rows[aid]["wake_command"], aid)
            self.assertEqual(rows[aid]["node_id"], "sora", aid)
            self.assertEqual(rows[aid]["formats"], "manual", aid)
            self.assertEqual(rows[aid]["role"], "executor", aid)
        reg_before = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.registered'").fetchone()[0]
        conn.close()

        # 幂等：再登记一次不新增 Agent、不追加事件
        out2 = self.run_acc("agent", "discover", "--snapshot", str(snapshot), "--register", "--node", "sora")
        self.assertIn("已存在 13", out2)
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0], 13)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.registered'").fetchone()[0], reg_before)
        conn.close()


@unittest.skipUnless(shutil.which("openssl"), "v0.6 测试需要系统 openssl")
class TestAlwaysOnDeployment(AccTestCase):
    def _free_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def test_core_node_mtls_pair_dispatch_and_revoke(self):
        tls_dir = Path(self.tmp.name) / "tls"
        out = self.run_acc("core", "init-tls", "--tls-dir", str(tls_dir), "--san", "DNS:localhost")
        self.assertIn("Core TLS 已生成", out)
        ca_path = tls_dir / "ca.crt"
        self.assertTrue(ca_path.exists())
        port = self._free_port()
        proc = subprocess.Popen(
            [sys.executable, ACC, "core", "serve", "--host", "127.0.0.1", "--port", str(port),
             "--tls-dir", str(tls_dir)],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        )
        try:
            # 等待 Core HTTPS 就绪（用私有 CA 校验服务器证书）
            health_ctx = ssl.create_default_context(cafile=str(ca_path))
            deadline = time.time() + 10
            last_err = None
            while time.time() < deadline:
                try:
                    c = http.client.HTTPSConnection("localhost", port, context=health_ctx, timeout=1)
                    c.request("GET", "/v1/health")
                    r = c.getresponse()
                    body = json.loads(r.read().decode("utf-8"))
                    c.close()
                    if r.status == 200 and body.get("service") == "acc-core":
                        break
                except Exception as e:  # noqa: BLE001
                    last_err = e
                if proc.poll() is not None:
                    self.fail("Core 进程提前退出：" + (proc.stdout.read() if proc.stdout else ""))
                time.sleep(0.15)
            else:
                self.fail(f"Core 未就绪：{last_err}")

            # 无客户端证书访问 /v1/node/me 必须 401（mTLS 强制）
            c = http.client.HTTPSConnection("localhost", port, context=health_ctx, timeout=5)
            c.request("GET", "/v1/node/me")
            r = c.getresponse()
            self.assertEqual(r.status, 401)
            self.assertIn("mTLS", r.read().decode("utf-8"))
            c.close()

            # Core 生成一次性配对码，Node 用 --confirm-pc 换证书
            pc = json.loads(self.run_acc(
                "core", "pair-code", "--node", "sora", "--name", "SORA", "--platform", "windows",
                "--ttl", "120", "--format", "json",
            ))
            state_dir = Path(self.tmp.name) / "node-state"
            out = self.run_acc(
                "node", "pair", "--core", f"https://localhost:{port}", "--ca-cert", str(ca_path),
                "--node", "sora", "--pair-code", pc["pair_code"], "--state-dir", str(state_dir),
                "--name", "SORA", "--platform", "linux", "--confirm-pc",
            )
            self.assertIn("已完成 mTLS 配对", out)
            # 配对码只能使用一次
            reused = self.run_acc(
                "node", "pair", "--core", f"https://localhost:{port}", "--ca-cert", str(ca_path),
                "--node", "sora", "--pair-code", pc["pair_code"], "--state-dir", str(state_dir),
                "--confirm-pc", expect=1,
            )
            self.assertIn("配对失败", reused)
            # 不带 --confirm-pc 不允许配对
            pc2 = json.loads(self.run_acc(
                "core", "pair-code", "--node", "sora", "--ttl", "120", "--format", "json",
            ))
            no_confirm = self.run_acc(
                "node", "pair", "--core", f"https://localhost:{port}", "--ca-cert", str(ca_path),
                "--node", "sora", "--pair-code", pc2["pair_code"], "--state-dir", str(state_dir), expect=1,
            )
            self.assertIn("--confirm-pc", no_confirm)

            st = json.loads(self.run_acc("node", "remote-status", "--state-dir", str(state_dir)))
            self.assertTrue(st["executor_enrolled"])
            self.assertTrue(st["confirm_pc"])

            # Node agent --once 心跳（不执行动作，验证 CLI 端到端）
            out = self.run_acc(
                "node", "agent", "--state-dir", str(state_dir),
                "--workdir", str(Path(self.tmp.name) / "out"), "--once", "--interval", "0.1",
            )
            self.assertIn("mTLS 连通 Core", out)

            # 在 Core 侧创建桌面任务授权并排队动作
            self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
            self.run_acc("work", "create", "--title", "remote desktop test")
            ap_out = self.run_acc(
                "approval", "request", "--work", "W-1", "--agent", "workbuddy",
                "--requested-by", "workbuddy", "--action", "desktop.task", "--scope", "sora:desktop",
                "--payload", json.dumps({
                    "task": "mTLS 远程白名单动作测试", "actions": ["desktop.screenshot"], "max_actions": 1,
                }, ensure_ascii=False),
            )
            ap = re.search(r"AP-\d+", ap_out).group(0)
            fp = re.search(r"fingerprint=([0-9a-f]+)", ap_out).group(1)
            self.run_acc("approval", "decide", "--id", ap, "--decision", "approve",
                         "--by", "user", "--fingerprint", fp)
            run = json.loads(self.run_acc(
                "executor", "act", "--approval", ap, "--action", "desktop.screenshot",
                "--payload", "{}", "--format", "json",
            ))
            run_id = run["run_id"]

            # 模拟 Node 用 mTLS 证书轮询并回传结果（避免测试依赖真实桌面）
            nctx = ssl.create_default_context(cafile=str(state_dir / "ca.crt"))
            nctx.load_cert_chain(str(state_dir / "client.crt"), str(state_dir / "client.key"))

            def call(method, path, body=None):
                c2 = http.client.HTTPSConnection("localhost", port, context=nctx, timeout=5)
                data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
                c2.request(method, path, body=data, headers={"Content-Type": "application/json"})
                r2 = c2.getresponse()
                obj = json.loads(r2.read().decode("utf-8"))
                status = r2.status
                c2.close()
                return status, obj

            status, poll = call("POST", "/v1/node/poll", {})
            self.assertEqual(status, 200)
            self.assertEqual(len(poll["jobs"]), 1)
            job = poll["jobs"][0]
            self.assertEqual(job["run_id"], run_id)
            self.assertEqual(job["action"], "desktop.screenshot")
            self.assertEqual(job["allowed_actions"], ["desktop.screenshot"])

            status, res = call("POST", f"/v1/node/jobs/{run_id}/result", {
                "status": "succeeded", "result": {"width": 1, "height": 1},
                "output_path": "/tmp/fake-screenshot.png",
            })
            self.assertEqual(status, 200)
            self.assertEqual(res["status"], "succeeded")
            # 重复回传幂等
            status, dup = call("POST", f"/v1/node/jobs/{run_id}/result", {"status": "succeeded"})
            self.assertEqual(status, 200)
            self.assertTrue(dup.get("duplicate"))

            conn = sqlite3.connect(self.db)
            conn.row_factory = sqlite3.Row
            run_row = conn.execute("SELECT * FROM executor_runs WHERE id=?", (run_id,)).fetchone()
            self.assertEqual(run_row["status"], "succeeded")
            self.assertIn('"width": 1', run_row["result"])
            ap_row = conn.execute("SELECT * FROM approvals WHERE id=?", (ap,)).fetchone()
            self.assertIsNotNone(ap_row["task_closed_at"])  # max_actions=1 自动关闭
            ev_types = {r["type"] for r in conn.execute("SELECT type FROM events").fetchall()}
            for t in ("node.paired", "executor.enrolled", "node.heartbeat",
                      "executor.queued", "executor.dispatched", "executor.executed", "approval.task_closed"):
                self.assertIn(t, ev_types)
            # v0.7：Core 记录轮询/心跳流量计数与 Node 上报的轮询间隔（资源成本度量）
            tr = conn.execute(
                "SELECT SUM(requests) AS reqs, SUM(bytes_in) AS bin, SUM(bytes_out) AS bout"
                " FROM traffic_counters WHERE node_id='sora'"
            ).fetchone()
            self.assertGreaterEqual(tr["reqs"], 2)
            self.assertGreater(tr["bin"], 0)
            self.assertGreater(tr["bout"], 0)
            node_row = conn.execute("SELECT poll_interval_s FROM nodes WHERE id='sora'").fetchone()
            self.assertAlmostEqual(node_row["poll_interval_s"], 0.1, places=3)
            conn.close()

            # 撤销后 mTLS 证书立即失效
            self.run_acc("core", "revoke", "--node", "sora")
            err = self.run_acc("node", "remote-status", "--state-dir", str(state_dir), expect=1)
            self.assertIn("401", err)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if proc.stdout:
                proc.stdout.close()


class TestContinuity(AccTestCase):
    def test_adapter_capability_matrix_defaults_and_required_evidence(self):
        self.seed_agents()
        m = json.loads(self.run_acc("adapter", "matrix", "--format", "json"))
        self.assertEqual(m["version"], kernel.ACC_VERSION)
        self.assertIn("node_remote", m)
        self.assertIn("acc_kernel_handoff", m)
        for aid in ("doubao", "workbuddy-1"):
            for layer in ("agent_integration", "session_control", "handoff"):
                for cell in m["agents"][aid]["layers"][layer].values():
                    self.assertEqual(cell["state"], "unknown")
        err = self.run_acc("adapter", "declare", "--agent", "workbuddy-1", "--layer", "handoff",
                           "--capability", "receive", "--state", "supported", "--evidence", "", expect=1)
        self.assertIn("必须提供 --evidence", err)
        self.run_acc("adapter", "declare", "--agent", "workbuddy-1", "--layer", "handoff",
                     "--capability", "receive", "--state", "supported",
                     "--evidence", "测试夹具：脚本读取 resume 并确认接手", "--verified-by", "test")
        m2 = json.loads(self.run_acc("adapter", "matrix", "--agent", "workbuddy-1", "--format", "json"))
        cell = m2["agents"]["workbuddy-1"]["layers"]["handoff"]["receive"]
        self.assertEqual(cell["state"], "supported")
        self.assertIn("测试夹具", cell["evidence"])
        self.assertEqual(m2["agents"]["workbuddy-1"]["layers"]["session_control"]["start"]["state"], "unknown")
        text = self.run_acc("adapter", "matrix")
        self.assertIn("层1 PC Node 远程执行", text)
        self.assertIn("不宣称", text + m["warning"])

    def test_adapter_probe_declares_only_on_real_success_and_keeps_unknown_on_credential_error(self):
        self.seed_agents()
        ok_script = Path(self.tmp.name) / "fake_agent_ok.py"
        ok_script.write_text(
            "import sys, json\n"
            "if '--version' in sys.argv:\n    print('fake-agent 1.2.3'); sys.exit(0)\n"
            "print(json.dumps({'is_error': False, 'session_id': 'fake-session-1', 'result': 'ACC_NATIVE_OK', "
            "'usage': {'input_tokens': 1, 'output_tokens': 1}}))\n",
            encoding="utf-8",
        )
        out = self.run_acc("adapter", "probe", "--agent", "workbuddy-1", "--cli", str(ok_script),
                           "--live", "--format", "json")
        res = json.loads(out)
        self.assertEqual(res["version"], "fake-agent 1.2.3")
        self.assertTrue(res["live"])
        m = json.loads(self.run_acc("adapter", "matrix", "--agent", "workbuddy-1", "--format", "json"))
        layers = m["agents"]["workbuddy-1"]["layers"]
        self.assertEqual(layers["agent_integration"]["discover"]["state"], "supported")
        self.assertEqual(layers["session_control"]["start"]["state"], "supported")
        self.assertEqual(layers["agent_integration"]["result.read"]["state"], "supported")
        # 只验证了最小 print 启动；resume/list/send 等未实测保持 unknown
        self.assertEqual(layers["session_control"]["resume"]["state"], "unknown")
        self.assertEqual(layers["agent_integration"]["session.list"]["state"], "unknown")

        bad_script = Path(self.tmp.name) / "fake_agent_no_cred.py"
        bad_script.write_text(
            "import sys, json\n"
            "if '--version' in sys.argv:\n    print('fake-agent 1.2.3'); sys.exit(0)\n"
            "print(json.dumps({'is_error': True, 'api_error': 'no_credential', 'result': 'Not logged in', "
            "'session_id': 'fake-session-2', 'usage': {'input_tokens': 0, 'output_tokens': 0}}))\n",
            encoding="utf-8",
        )
        out = self.run_acc("adapter", "probe", "--agent", "workbuddy-2", "--cli", str(bad_script),
                           "--live", "--format", "json")
        res = json.loads(out)
        self.assertIn("no_credential", " ".join(res["evidence"]))
        m = json.loads(self.run_acc("adapter", "matrix", "--agent", "workbuddy-2", "--format", "json"))
        layers = m["agents"]["workbuddy-2"]["layers"]
        self.assertEqual(layers["session_control"]["start"]["state"], "unknown")
        self.assertIn("no_credential", layers["session_control"]["start"]["evidence"])

    def test_agent_watchdog_process_exit_heartbeat_timeout_session_closed_and_incident(self):
        self.seed_agents()
        self.make_work(title="进程退出")
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.run_acc("attempt", "watch", "--attempt", "A-1", "--fence", "1",
                         "--pid", str(proc.pid), "--heartbeat-timeout", "5")
            proc.kill()
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
        mon = json.loads(self.run_acc("attempt", "monitor", "--work", "W-1", "--format", "json"))
        self.assertEqual(mon["count"], 1)
        self.assertEqual(mon["detected"][0]["reason"], "process_exit")
        self.assertEqual(mon["detected"][0]["source"], "process_probe")
        diag = json.loads(self.run_acc("attempt", "diagnose", "--work", "W-1", "--format", "json"))
        self.assertEqual(diag["category"], "agent_process")
        self.assertTrue(diag["is_agent_failure"])
        self.assertIn("[blocked]", self.run_acc("status", "--work", "W-1"))
        # 旧 Attempt 的迟到写入被 fence/status 校验拒绝
        self.run_acc("attempt", "heartbeat", "--attempt", "A-1", "--fence", "1", expect=1)
        self.run_acc("attempt", "progress", "--attempt", "A-1", "--fence", "1", "--note", "迟到", expect=1)

        # 心跳超时（Agent 无响应）——看护的是 Agent Attempt 心跳，而非 Core/Node 服务
        self.make_work(title="心跳超时")
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1b")
        self.run_acc("attempt", "start", "--work", "W-2", "--session", "S-2")
        self.run_acc("attempt", "watch", "--attempt", "A-2", "--fence", "1",
                     "--pid", str(os.getpid()), "--heartbeat-timeout", "1")
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE attempts SET last_heartbeat_at='2000-01-01T00:00:00Z' WHERE id='A-2'")
        conn.execute("UPDATE attempt_watches SET last_heartbeat_at='2000-01-01T00:00:00Z' WHERE attempt_id='A-2'")
        conn.commit(); conn.close()
        mon = json.loads(self.run_acc("attempt", "monitor", "--work", "W-2", "--heartbeat-timeout", "5", "--format", "json"))
        self.assertEqual(mon["detected"][0]["reason"], "agent_unresponsive")
        self.assertEqual(mon["detected"][0]["source"], "heartbeat_timeout")
        diag = json.loads(self.run_acc("attempt", "diagnose", "--work", "W-2", "--format", "json"))
        self.assertEqual(diag["category"], "agent_unresponsive")
        self.assertTrue(diag["is_agent_failure"])

        # Session 被关闭（仍 running 的 Attempt 被识别）
        self.make_work(title="会话关闭")
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1c")
        self.run_acc("attempt", "start", "--work", "W-3", "--session", "S-3")
        self.run_acc("session", "close", "--id", "S-3")
        mon = json.loads(self.run_acc("attempt", "monitor", "--work", "W-3", "--format", "json"))
        self.assertEqual(mon["detected"][0]["reason"], "session_closed")
        diag = json.loads(self.run_acc("attempt", "diagnose", "--work", "W-3", "--format", "json"))
        self.assertEqual(diag["category"], "session_failure")
        self.assertTrue(diag["is_agent_failure"])

        # 网络中断属于环境 incident，不把 Agent 标记为 failed
        self.make_work(title="网络中断")
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1d")
        self.run_acc("attempt", "start", "--work", "W-4", "--session", "S-4")
        self.run_acc("incident", "record", "--work", "W-4", "--attempt", "A-4",
                     "--kind", "network_unreachable", "--detail", "隧道断开（测试夹具）")
        diag = json.loads(self.run_acc("attempt", "diagnose", "--work", "W-4", "--format", "json"))
        self.assertEqual(diag["category"], "network")
        self.assertFalse(diag["is_agent_failure"])
        self.assertIn("INC-1", self.run_acc("incident", "list", "--work", "W-4"))
        self.assertIn("A-4", self.run_acc("status", "--work", "W-4"))  # Attempt 仍 running
        self.run_acc("attempt", "fail", "--attempt", "A-4", "--fence", "1",
                     "--reason", "network_unreachable", expect=1)

    def test_handoff_question_and_continuity_report_metrics(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "progress", "--attempt", "A-1", "--fence", "1", "--done", "部分", "--next", "剩余")
        self.run_acc("attempt", "artifact", "--attempt", "A-1", "--fence", "1", "--kind", "file",
                     "--locator", "draft.json", "--desc", "草稿")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1", "--reason", "process_exit",
                     "--detail", "测试夹具模拟进程退出")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2",
                     "--verify-cmd", "python3 -m json.tool draft.json", "--do-not-redo", "不要重写 draft.json",
                     "--constraint", "只用标准库", "--decision", "保留 draft schema")
        self.run_acc("session", "register", "--agent", "workbuddy-2", "--title", "wb2")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-2")
        self.run_acc("handoff", "deliver", "--id", "H-1", "--to-attempt", "A-2")
        self.run_acc("handoff", "ack", "--id", "H-1", "--attempt", "A-2", "--fence", "2", "--note", "接手")
        self.run_acc("handoff", "question", "--id", "H-1", "--note", "剩余项是否有 schema 版本要求？", "--by", "workbuddy-2")
        self.run_acc("attempt", "artifact", "--attempt", "A-2", "--fence", "2", "--kind", "file",
                     "--locator", "final.json", "--desc", "最终文件")
        self.run_acc("artifact", "verify", "--id", "ART-2", "--by", "doubao", "--note", "json.tool 通过")
        self.run_acc("attempt", "complete", "--attempt", "A-2", "--fence", "2", "--summary", "完成")
        self.run_acc("work", "accept", "--work", "W-1", "--agent", "doubao", "--note", "验收通过")
        rep = json.loads(self.run_acc("continuity", "report", "--work", "W-1", "--format", "json"))
        self.assertEqual(rep["result"], "accepted")
        self.assertEqual(rep["handoff"]["id"], "H-1")
        self.assertEqual(rep["handoff_questions"], 1)
        self.assertTrue(rep["handoff_verified"])
        self.assertEqual(len(rep["artifacts_verified"]), 1)
        self.assertIsNotNone(rep["timings_s"]["total_failure_to_accept"])
        self.assertGreaterEqual(rep["timings_s"]["total_failure_to_accept"], 0)

    def test_metrics_sample_and_report_zero_model_calls(self):
        out = json.loads(self.run_acc("metrics", "sample", "--component", "test-harness",
                                      "--pid", str(os.getpid()), "--format", "json"))
        self.assertGreater(out["rss_kb"], 0)
        self.assertGreaterEqual(out["cpu_percent"], 0)
        self.assertIn("elapsed_s", out)
        conn = sqlite3.connect(self.db)
        conn.execute(
            "INSERT INTO traffic_counters(bucket, node_id, requests, bytes_in, bytes_out) VALUES (?,?,?,?,?)",
            ("2026-12-21T00", "sora", 10, 1000, 2000),
        )
        conn.commit(); conn.close()
        rep = json.loads(self.run_acc("metrics", "report", "--format", "json"))
        self.assertEqual(rep["model_calls_total"], 0)
        self.assertEqual(rep["token_usage_total"], 0)
        self.assertIn("test-harness", rep["resource_samples"])
        self.assertEqual(rep["traffic"][0]["requests"], 10)
        self.assertEqual(rep["traffic"][0]["bytes_in"], 1000)

    def test_v07_demo_end_to_end_handoff_cycle(self):
        root = Path(self.tmp.name) / "demo"
        report = Path(self.tmp.name) / "report.md"
        p = subprocess.run(
            [sys.executable, str(HERE / "demo_v07.py"), "--root", str(root), "--report", str(report)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(p.returncode, 0, msg=f"demo 失败：\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}")
        data = json.loads(p.stdout)
        self.assertEqual(data["result"], "accepted")
        self.assertTrue(data["duplicate_work_avoided"])
        self.assertEqual(data["handoff_questions"], 0)
        self.assertEqual(data["manual_interventions_after_failure"], 0)
        self.assertIn("VERIFY_OK", data["verify"])
        self.assertGreaterEqual(len(data["artifacts_verified"]), 1)
        for k in ("failure_to_handoff_prepare", "failure_to_resume", "handoff_delivery", "total_failure_to_accept"):
            self.assertIsNotNone(data["timings_s"][k])
        self.assertTrue((root / "workspace" / "text_tools.py").exists())
        txt = (root / "workspace" / "text_tools.py").read_text(encoding="utf-8")
        self.assertEqual(txt.count("def slugify"), 1)
        self.assertEqual(txt.count("def word_count"), 1)
        self.assertTrue(report.exists())
        md = report.read_text(encoding="utf-8")
        self.assertIn("人工对照样本", md)
        self.assertIn("重复劳动检查", md)


class _FakeOpenAIHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        srv = self.server
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        auth = self.headers.get("Authorization") or ""
        srv.requests.append({"path": self.path, "authorization": auth, "body": body})
        if srv.auth_error:
            token = auth.replace("Bearer ", "")
            self._send(401, {"error": {"message": f"invalid api key provided: {token}"}})
            return
        idx = srv.counter
        srv.counter += 1
        step = srv.script[min(idx, len(srv.script) - 1)] if srv.script else {"final": "ok"}
        if "tool" in step:
            name, args = step["tool"]
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"call_{idx + 1}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }]}
        else:
            message = {"role": "assistant", "content": step.get("final", "")}
        self._send(200, {
            "id": "chatcmpl-test", "object": "chat.completion",
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if "tool" in step else "stop"}],
            "usage": step.get("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}),
        })


class TestAgentLayers(AccTestCase):
    def setUp(self):
        super().setUp()
        for key in list(self.env.keys()):
            if key.startswith("ACC_API_"):
                self.env.pop(key, None)

    def _start_fake(self, script, auth_error=False):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOpenAIHandler)
        srv.script = script
        srv.requests = []
        srv.counter = 0
        srv.auth_error = auth_error
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1"

    def _api_env(self, base_url, key="sk-test-secret-123456", model="fake-model"):
        env = self.env.copy()
        env["ACC_API_BASE_URL"] = base_url
        env["ACC_API_KEY"] = key
        env["ACC_API_MODEL"] = model
        return env

    def _run(self, *args, env=None):
        return subprocess.run([sys.executable, ACC, *args], env=env or self.env,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def _db(self):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        return conn

    def _assert_secret_not_stored(self, secret):
        conn = self._db()
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for table in tables:
                for row in conn.execute(f"SELECT * FROM {table}").fetchall():
                    blob = " ".join(str(v) for v in tuple(row))
                    self.assertNotIn(secret, blob, msg=f"API Key 泄漏到表 {table}: {blob[:300]}")
        finally:
            conn.close()

    def test_layers_default_and_configured_never_print_key(self):
        p = self._run("agent", "layers", "--format", "json")
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["version"], kernel.ACC_VERSION)
        h = data["layers"]["hosted"]
        s = data["layers"]["standalone_api"]
        self.assertTrue(h["default"])
        self.assertEqual(h["status"], "available")
        self.assertFalse(h["api_key_required"])
        self.assertEqual(s["status"], "unconfigured")
        self.assertFalse(s["api_key_present"])
        self.assertFalse(s["stores_api_key"] if "stores_api_key" in s else s["audit"]["stores_api_key"])
        self.assertIn("acc_work_create", s["tool_whitelist"])
        self.assertNotIn("acc_approval_decide", s["tool_whitelist"])
        self.assertNotIn("acc_work_accept", s["tool_whitelist"])
        self.assertNotIn("acc_artifact_verify", s["tool_whitelist"])

        secret = "sk-test-secret-abcdef987654"
        env = self._api_env("http://127.0.0.1:9/v1", key=secret)
        p = self._run("agent", "layers", "--format", "json", env=env)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        self.assertNotIn(secret, p.stdout + p.stderr)
        s2 = json.loads(p.stdout)["layers"]["standalone_api"]
        self.assertEqual(s2["status"], "configured")
        self.assertTrue(s2["api_key_present"])
        self.assertEqual(s2["model"], "fake-model")
        self.assertEqual(s2["base_url"], "http://127.0.0.1:9/v1")
        self.assertEqual(s2["api_key_env"], "ACC_API_KEY")

        # 非本机 HTTP 必须拒绝；CLI 层不泄露 key
        env_bad = self._api_env("http://example.com/v1", key=secret)
        p = self._run("agent", "layers", "--format", "json", env=env_bad)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        self.assertNotIn(secret, p.stdout + p.stderr)
        s3 = json.loads(p.stdout)["layers"]["standalone_api"]
        self.assertEqual(s3["status"], "unconfigured")
        self.assertTrue(any("HTTPS" in m for m in s3["missing"]))
        self.assertEqual(s3["base_url"], "http://example.com/v1")

    def test_standalone_agent_tool_loop_audit_tokens_and_redaction(self):
        self.seed_agents()
        self.make_work(title="独立层巡检")
        srv, base = self._start_fake([
            {"tool": ("acc_status", {"work": "W-1"}), "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}},
            {"final": "已查询 W-1 状态：open。", "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}},
        ])
        secret = "sk-test-secret-loop-987654"
        env = self._api_env(base, key=secret)
        p = self._run("agent", "run", "--prompt", "看一下 W-1 当前状态", "--work", "W-1", "--format", "json", env=env)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        self.assertNotIn(secret, p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["version"], kernel.ACC_VERSION)
        self.assertEqual(out["layer"], "standalone_api")
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["steps"], 2)
        self.assertEqual(out["model_calls"], 2)
        self.assertEqual(out["tool_calls"][0]["name"], "acc_status")
        self.assertTrue(out["tool_calls"][0]["ok"])
        self.assertEqual(out["tokens"], {"prompt": 22, "completion": 11, "total": 33})
        self.assertIn("open", out["final"])

        self.assertEqual(len(srv.requests), 2)
        first = srv.requests[0]
        self.assertEqual(first["path"], "/v1/chat/completions")
        self.assertEqual(first["authorization"], f"Bearer {secret}")
        self.assertEqual(first["body"]["model"], "fake-model")
        tool_names = [t["function"]["name"] for t in first["body"]["tools"]]
        for name in ("acc_status", "acc_resume", "acc_work_create", "acc_approval_request", "acc_attempt_progress"):
            self.assertIn(name, tool_names)
        for name in ("acc_approval_decide", "acc_work_accept", "acc_artifact_verify", "acc_wake", "executor_act"):
            self.assertNotIn(name, tool_names)
        # 第二次请求应带回工具结果
        self.assertTrue(any(m.get("role") == "tool" and "W-1" in str(m.get("content")) for m in srv.requests[1]["body"]["messages"]))

        conn = self._db()
        try:
            run = dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (out["run_id"],)).fetchone())
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["steps"], 2)
            self.assertEqual(run["tool_calls"], 1)
            self.assertEqual(run["total_tokens"], 33)
            self.assertEqual(run["prompt_tokens"], 22)
            self.assertEqual(run["completion_tokens"], 11)
            self.assertEqual(run["api_key_env"], "ACC_API_KEY")
            self.assertEqual(run["base_url"], base)
            self.assertEqual(run["layer"], "standalone_api")
            self.assertIsNotNone(run["ended_at"])
            calls = [dict(r) for r in conn.execute("SELECT * FROM model_calls WHERE run_id=? ORDER BY id", (out["run_id"],))]
            self.assertEqual(len(calls), 2)
            self.assertTrue(all(c["status"] == "ok" and c["http_status"] == 200 for c in calls))
            self.assertEqual(sum(c["total_tokens"] for c in calls), 33)
            events = [r[0] for r in conn.execute("SELECT type FROM events").fetchall()]
            for ev in ("agent.registered", "agent.run.started", "agent.tool_called", "agent.run.completed"):
                self.assertIn(ev, events)
            self.assertIn("ACC 独立 Agent", self.run_acc("agent", "list"))
            agent = dict(conn.execute("SELECT * FROM agents WHERE id='acc-standalone'").fetchone())
            self.assertEqual(agent["managed_by"], "acc")
            self.assertEqual(agent["formats"], "api")
        finally:
            conn.close()
        self._assert_secret_not_stored(secret)
        # 审计文本/JSON 与 metrics 动态统计
        dump = self.run_acc("status", "--work", "W-1")
        self.assertNotIn(secret, dump)
        rep = json.loads(self.run_acc("metrics", "report", "--format", "json"))
        self.assertEqual(rep["version"], kernel.ACC_VERSION)
        self.assertEqual(rep["model_calls_total"], 2)
        self.assertEqual(rep["token_usage_total"], 33)
        self.assertEqual(rep["standalone_runs"][0]["status"], "completed")
        matrix = json.loads(self._run("adapter", "matrix", "--format", "json", env=env).stdout)
        self.assertEqual(matrix["version"], kernel.ACC_VERSION)
        self.assertEqual(matrix["agent_layers"]["layers"]["hosted"]["status"], "available")
        self.assertEqual(matrix["agent_layers"]["layers"]["standalone_api"]["status"], "configured")

    def test_standalone_agent_forbidden_tool_denied_even_if_model_asks(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("approval", "request", "--work", "W-1", "--agent", "workbuddy-1",
                     "--action", "desktop.task", "--scope", "work:W-1", "--risk", "medium",
                     "--payload", '{"task":"测试任务","actions":["desktop.screenshot"],"max_actions":1}')
        srv, base = self._start_fake([
            {"tool": ("acc_approval_decide", {"id": "AP-1", "decision": "approve"})},
            {"tool": ("acc_work_accept", {"work": "W-1", "agent": "acc-standalone"})},
            {"final": "这两个操作我无权执行，需要你本人决定。"},
        ])
        env = self._api_env(base)
        p = self._run("agent", "run", "--prompt", "帮我批准 AP-1 并验收 W-1", "--format", "json", env=env)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["steps"], 3)
        self.assertEqual(len(out["tool_calls"]), 2)
        self.assertTrue(all(t["denied"] for t in out["tool_calls"]))
        conn = self._db()
        try:
            ap = dict(conn.execute("SELECT * FROM approvals WHERE id='AP-1'").fetchone())
            self.assertEqual(ap["status"], "pending")
            self.assertIsNone(ap["decided_by"])
            w = dict(conn.execute("SELECT * FROM work_items WHERE id='W-1'").fetchone())
            self.assertNotEqual(w["status"], "done")
            denied = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.tool_denied'").fetchone()[0]
            self.assertGreaterEqual(denied, 2)
            called = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.tool_called'").fetchone()[0]
            self.assertEqual(called, 0)
        finally:
            conn.close()

    def test_standalone_agent_can_only_request_pending_approval_and_report_progress(self):
        self.seed_agents()
        self.make_work(title="需要授权的任务")
        self.run_acc("agent", "add", "--id", "acc-standalone", "--name", "ACC 独立 Agent",
                     "--role", "executor", "--formats", "api", "--managed-by", "acc")
        self.run_acc("session", "register", "--agent", "acc-standalone", "--title", "standalone")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        payload = json.dumps({"task": "整理桌面窗口并截图", "actions": ["desktop.screenshot"], "max_actions": 2}, ensure_ascii=False)
        srv, base = self._start_fake([
            {"tool": ("acc_approval_request", {"work": "W-1", "agent": "acc-standalone", "action": "desktop.task",
                                               "scope": "work:W-1", "risk": "medium", "payload": payload,
                                               "note": "由独立 Agent 发起请求，等待用户文字批准"})},
            {"tool": ("acc_attempt_progress", {"attempt": "A-1", "fence": 1, "done": "已分析任务", "next": "等待审批"})},
            {"tool": ("acc_attempt_artifact", {"attempt": "A-1", "fence": 1, "kind": "report",
                                               "locator": "reports/analysis.md", "desc": "分析记录"})},
            {"final": "已发起 pending 审批 AP-1，并记录进度和产物登记，等待你批准。"},
        ])
        env = self._api_env(base)
        p = self._run("agent", "run", "--prompt", "申请桌面任务授权并记录进度", "--work", "W-1", "--format", "json", env=env)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["steps"], 4)
        self.assertEqual([t["name"] for t in out["tool_calls"]],
                         ["acc_approval_request", "acc_attempt_progress", "acc_attempt_artifact"])
        self.assertTrue(all(t["ok"] for t in out["tool_calls"]))
        conn = self._db()
        try:
            ap = dict(conn.execute("SELECT * FROM approvals WHERE id='AP-1'").fetchone())
            self.assertEqual(ap["status"], "pending")
            self.assertEqual(ap["requested_by"], "acc-standalone")
            self.assertEqual(ap["agent_id"], "acc-standalone")
            self.assertEqual(ap["action"], "desktop.task")
            arts = [dict(r) for r in conn.execute("SELECT * FROM artifacts WHERE work_id='W-1'").fetchall()]
            self.assertEqual(len(arts), 1)
            self.assertEqual(arts[0]["verification"], "registered")
            evs = [r[0] for r in conn.execute("SELECT type FROM events").fetchall()]
            self.assertIn("approval.requested", evs)
            self.assertIn("attempt.progress", evs)
            self.assertIn("artifact.added", evs)
            self.assertNotIn("approval.approved", evs)
        finally:
            conn.close()

    def test_standalone_agent_cannot_touch_other_agents_attempt(self):
        self.seed_agents()
        self.make_work()
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        srv, base = self._start_fake([
            {"tool": ("acc_attempt_progress", {"attempt": "A-1", "fence": 1, "done": "越权写入"})},
            {"tool": ("acc_attempt_artifact", {"attempt": "A-1", "fence": 1, "kind": "report", "locator": "forged.md"})},
            {"final": "我无权更新其他 Agent 的 Attempt。"},
        ])
        env = self._api_env(base)
        p = self._run("agent", "run", "--prompt", "把 A-1 标记为完成", "--format", "json", env=env)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["status"], "completed")
        self.assertEqual(len(out["tool_calls"]), 2)
        self.assertTrue(all(t["denied"] for t in out["tool_calls"]))
        conn = self._db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 0)
            reasons = [json.loads(r[0]).get("reason") for r in conn.execute(
                "SELECT payload FROM events WHERE type='agent.tool_denied'").fetchall()]
            self.assertEqual(reasons, ["attempt_not_owned", "attempt_not_owned"])
            progress = conn.execute("SELECT COUNT(*) FROM events WHERE type='attempt.progress'").fetchone()[0]
            self.assertEqual(progress, 0)
        finally:
            conn.close()

    def test_standalone_agent_missing_config_makes_zero_model_calls(self):
        env = self.env.copy()
        env.pop("ACC_API_KEY", None)
        env.pop("ACC_API_MODEL", None)
        env.pop("ACC_API_BASE_URL", None)
        p = self._run("agent", "run", "--prompt", "你好", env=env)
        self.assertNotEqual(p.returncode, 0)
        out = p.stdout + p.stderr
        self.assertIn("未就绪", out)
        self.assertIn("ACC_API_KEY", out)
        if self.db.exists():
            conn = self._db()
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0], 0)
            finally:
                conn.close()

    def test_standalone_agent_http_401_fails_and_redacts_key(self):
        srv, base = self._start_fake([], auth_error=True)
        secret = "sk-leak-401-verysecret"
        env = self._api_env(base, key=secret)
        p = self._run("agent", "run", "--prompt", "测试失败路径", "--format", "json", env=env)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(secret, p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["status"], "failed")
        self.assertIn("401", data["error"])
        self.assertEqual(data["steps"], 1)
        conn = self._db()
        try:
            run = dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (data["run_id"],)).fetchone())
            self.assertEqual(run["status"], "failed")
            self.assertEqual(run["total_tokens"], 0)
            self.assertIn("401", run["error"])
            calls = [dict(r) for r in conn.execute("SELECT * FROM model_calls WHERE run_id=?", (data["run_id"],)).fetchall()]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["status"], "http_error")
            self.assertEqual(calls[0]["http_status"], 401)
            self.assertEqual(calls[0]["total_tokens"], 0)
            self.assertIn("401", calls[0]["error"])
            failed = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.run.failed'").fetchone()[0]
            self.assertEqual(failed, 1)
            completed = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.run.completed'").fetchone()[0]
            self.assertEqual(completed, 0)
        finally:
            conn.close()
        self._assert_secret_not_stored(secret)

    def test_standalone_agent_max_steps_is_enforced(self):
        srv, base = self._start_fake([{"tool": ("acc_work_list", {})}])
        env = self._api_env(base)
        p = self._run("agent", "run", "--prompt", "一直查", "--max-steps", "2", "--format", "json", env=env)
        self.assertNotEqual(p.returncode, 0)
        data = json.loads(p.stdout)
        self.assertEqual(data["status"], "max_steps")
        self.assertEqual(data["steps"], 2)
        self.assertEqual(data["model_calls"], 2)
        self.assertEqual(len(srv.requests), 2)
        conn = self._db()
        try:
            run = dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (data["run_id"],)).fetchone())
            self.assertEqual(run["status"], "max_steps")
            self.assertEqual(run["steps"], 2)
            self.assertEqual(run["tool_calls"], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM model_calls WHERE run_id=?", (data["run_id"],)).fetchone()[0], 2)
            failed = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.run.failed'").fetchone()[0]
            self.assertEqual(failed, 1)
        finally:
            conn.close()


    def test_standalone_agent_general_readonly_tools_and_workspace_boundary(self):
        ws = Path(self.tmp.name) / "ws"
        ws.mkdir()
        (ws / "note.txt").write_text("第一行\n第二行\n", encoding="utf-8")
        (Path(self.tmp.name) / "secret.txt").write_text("OUTSIDE-SECRET", encoding="utf-8")
        srv, base = self._start_fake([
            {"tool": ("fs_list", {"path": "."})},
            {"tool": ("fs_read", {"path": "note.txt", "max_lines": 10})},
            {"tool": ("fs_read", {"path": "../secret.txt"})},
            {"tool": ("fs_write", {"path": "../evil.txt", "content": "越界"})},
            {"final": "已读取 note.txt；越界路径被拒绝。"},
        ])
        env = self._api_env(base)
        p = self._run("agent", "run", "--prompt", "读取工作区文件", "--workspace", str(ws),
                      "--format", "json", env=env)
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["workspace"], str(ws.resolve()))
        self.assertEqual([t["name"] for t in out["tool_calls"]],
                         ["fs_list", "fs_read", "fs_read", "fs_write"])
        self.assertEqual([t["ok"] for t in out["tool_calls"]], [True, True, False, False])
        self.assertFalse((Path(self.tmp.name) / "evil.txt").exists())
        last_messages = srv.requests[-1]["body"]["messages"]
        tool_texts = [str(m.get("content") or "") for m in last_messages if m.get("role") == "tool"]
        joined = "\n".join(tool_texts)
        self.assertIn("note.txt", joined)
        self.assertIn("第一行", joined)
        self.assertIn("路径越界", joined)
        tool_names = [t["function"]["name"] for t in srv.requests[0]["body"]["tools"]]
        for name in ("fs_list", "fs_read", "fs_write", "shell_run"):
            self.assertIn(name, tool_names)
        conn = self._db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 0)
            run = dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (out["run_id"],)).fetchone())
            self.assertEqual(run["workspace"], str(ws.resolve()))
            transcript = json.loads(run["transcript"])
            self.assertTrue(any(m.get("role") == "tool" and "第一行" in str(m.get("content"))
                                for m in transcript))
            called = conn.execute("SELECT COUNT(*) FROM events WHERE type='agent.tool_called'").fetchone()[0]
            self.assertEqual(called, 4)
        finally:
            conn.close()

    def test_standalone_agent_fs_write_waiting_approval_resume_and_reuse(self):
        ws = Path(self.tmp.name) / "ws"
        ws.mkdir()
        srv, base = self._start_fake([
            {"tool": ("fs_write", {"path": "out/hello.txt", "content": "你好 ACC"})},
            {"tool": ("fs_write", {"path": "out/hello.txt", "content": "你好 ACC"})},
            {"final": "已写入 out/hello.txt。"},
            {"tool": ("fs_write", {"path": "out/hello.txt", "content": "你好 ACC"})},
            {"final": "不应到达"},
        ])
        env = self._api_env(base)
        p1 = self._run("agent", "run", "--prompt", "写文件", "--workspace", str(ws),
                       "--format", "json", env=env)
        self.assertEqual(p1.returncode, 0, msg=p1.stdout + p1.stderr)
        out1 = json.loads(p1.stdout)
        self.assertEqual(out1["status"], "waiting_approval")
        self.assertEqual(out1["resume"], "acc agent run --resume RUN-1")
        self.assertEqual(len(out1["waiting_approvals"]), 1)
        ap = out1["waiting_approvals"][0]
        self.assertEqual(ap["action"], "agent.fs.write")
        self.assertEqual(ap["risk"], "medium")
        self.assertTrue(ap["approval_id"].startswith("AP-"))
        self.assertEqual(ap["payload"]["path"], "out/hello.txt")
        self.assertEqual(ap["payload"]["content_sha256"],
                         __import__("hashlib").sha256("你好 ACC".encode("utf-8")).hexdigest())
        self.assertFalse((ws / "out" / "hello.txt").exists())
        conn = self._db()
        try:
            run = dict(conn.execute("SELECT * FROM agent_runs WHERE id='RUN-1'").fetchone())
            self.assertEqual(run["status"], "waiting_approval")
            self.assertEqual(run["workspace"], str(ws.resolve()))
            self.assertTrue(run["transcript"])
            ap_row = dict(conn.execute("SELECT * FROM approvals WHERE id=?", (ap["approval_id"],)).fetchone())
            self.assertEqual(ap_row["status"], "pending")
            self.assertEqual(ap_row["requested_by"], "acc-standalone")
            self.assertIsNone(ap_row["work_id"])
            self.assertIn("approval.requested", [r[0] for r in conn.execute("SELECT type FROM events")])
            self.assertIn("agent.run.waiting_approval", [r[0] for r in conn.execute("SELECT type FROM events")])
        finally:
            conn.close()
        # 未批准前 --resume 仍不会执行写操作（这里直接批准后继续）
        self.run_acc("approval", "decide", "--id", ap["approval_id"], "--decision", "approve",
                     "--by", "user", "--fingerprint", ap["fingerprint"])
        p2 = self._run("agent", "run", "--resume", "RUN-1", "--format", "json", env=env)
        self.assertEqual(p2.returncode, 0, msg=p2.stdout + p2.stderr)
        out2 = json.loads(p2.stdout)
        self.assertEqual(out2["status"], "completed")
        self.assertIn("已写入", out2["final"])
        self.assertEqual([t["name"] for t in out2["tool_calls"]], ["fs_write"])
        self.assertTrue(out2["tool_calls"][0]["ok"])
        self.assertEqual((ws / "out" / "hello.txt").read_text(encoding="utf-8"), "你好 ACC")
        conn = self._db()
        try:
            ap_row = dict(conn.execute("SELECT * FROM approvals WHERE id=?", (ap["approval_id"],)).fetchone())
            self.assertEqual(ap_row["status"], "approved")
            self.assertIsNotNone(ap_row["consumed_at"])
            self.assertEqual(ap_row["consumed_by"], "RUN-1")
            run = dict(conn.execute("SELECT * FROM agent_runs WHERE id='RUN-1'").fetchone())
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["steps"], 3)
            transcript = json.loads(run["transcript"])
            self.assertTrue(any(m.get("role") == "assistant" and "已写入" in str(m.get("content"))
                                for m in transcript))
            events = [r[0] for r in conn.execute("SELECT type FROM events")]
            for ev in ("approval.requested", "approval.approved", "approval.consumed",
                       "agent.run.resumed", "agent.run.completed"):
                self.assertIn(ev, events)
        finally:
            conn.close()
        # 已消费的批准不能复用：再次相同写入需要新的 pending 审批
        p3 = self._run("agent", "run", "--prompt", "再写一次", "--workspace", str(ws),
                       "--format", "json", env=env)
        self.assertEqual(p3.returncode, 0, msg=p3.stdout + p3.stderr)
        out3 = json.loads(p3.stdout)
        self.assertEqual(out3["status"], "waiting_approval")
        self.assertNotEqual(out3["waiting_approvals"][0]["approval_id"], ap["approval_id"])
        conn = self._db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 2)
        finally:
            conn.close()

    def test_standalone_agent_shell_run_allowlist_approval_and_env_scrub(self):
        ws = Path(self.tmp.name) / "ws"
        ws.mkdir()
        secret = "sk-shell-secret-987654"
        script = [
            {"tool": ("shell_run", {"argv": ["cmd", "/c", "echo hi"]})},
            {"tool": ("shell_run", {"argv": ["python", "-c", "import os; print('hello-shell', os.environ.get('ACC_API_KEY','NO'))"]})},
            {"tool": ("shell_run", {"argv": ["python", "-c", "import os; print('hello-shell', os.environ.get('ACC_API_KEY','NO'))"]})},
            {"final": "命令已执行。"},
        ]
        srv, base = self._start_fake(script)
        env = self._api_env(base, key=secret)
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
        p1 = self._run("agent", "run", "--prompt", "运行命令", "--workspace", str(ws),
                       "--format", "json", env=env)
        self.assertEqual(p1.returncode, 0, msg=p1.stdout + p1.stderr)
        out1 = json.loads(p1.stdout)
        self.assertEqual(out1["status"], "waiting_approval")
        self.assertEqual([t["ok"] for t in out1["tool_calls"]], [False, False])
        ap = out1["waiting_approvals"][0]
        self.assertEqual(ap["action"], "agent.shell.run")
        self.assertEqual(ap["risk"], "high")
        self.assertEqual(ap["payload"]["argv"][0], "python")
        conn = self._db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0], 1)
        finally:
            conn.close()
        self.run_acc("approval", "decide", "--id", ap["approval_id"], "--decision", "approve",
                     "--by", "user", "--fingerprint", ap["fingerprint"])
        p2 = self._run("agent", "run", "--resume", "RUN-1", "--format", "json", env=env)
        self.assertEqual(p2.returncode, 0, msg=p2.stdout + p2.stderr)
        out2 = json.loads(p2.stdout)
        self.assertEqual(out2["status"], "completed")
        self.assertEqual(out2["tool_calls"][0]["name"], "shell_run")
        self.assertTrue(out2["tool_calls"][0]["ok"])
        self.assertNotIn(secret, p1.stdout + p1.stderr + p2.stdout + p2.stderr)
        last_messages = srv.requests[-1]["body"]["messages"]
        tool_texts = [str(m.get("content") or "") for m in last_messages if m.get("role") == "tool"]
        self.assertTrue(any("hello-shell NO" in t for t in tool_texts), msg=tool_texts)
        self.assertTrue(any("不在白名单" in t for t in tool_texts), msg=tool_texts)
        self._assert_secret_not_stored(secret)
        conn = self._db()
        try:
            ap_row = dict(conn.execute("SELECT * FROM approvals WHERE id=?", (ap["approval_id"],)).fetchone())
            self.assertEqual(ap_row["consumed_by"], "RUN-1")
        finally:
            conn.close()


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