#!/usr/bin/env python3
"""ACC v0.3 MCP 壳回归测试（复用官方 MCP Python SDK 的 stdio Client）。

运行前：python -m pip install -r prototype/requirements.txt
运行：  python prototype/test_acc_mcp.py
核心 acc.py 的测试仍可脱离 MCP 依赖单独运行：python prototype/test_acc.py
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

HERE = Path(__file__).resolve().parent
ACC_PY = HERE / "acc.py"
ACC_MCP = HERE / "acc_mcp.py"
EXPECTED_TOOLS = {
    "acc_status", "acc_resume", "acc_agent_list", "acc_approval_list", "acc_wake_list",
    "acc_work_create", "acc_approval_request", "acc_approval_decide",
    "acc_node_heartbeat", "acc_wake",
}


def _text(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


class TestAccMcp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "acc.db")
        self.env = os.environ.copy()
        self.env["ACC_DB"] = self.db
        self.env["PYTHONIOENCODING"] = "utf-8"

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def _acc(self, *args):
        return subprocess.run([sys.executable, str(ACC_PY), *args], capture_output=True, text=True,
                              encoding="utf-8", env=self.env, check=True)

    async def _client(self):
        params = StdioServerParameters(command=sys.executable, args=[str(ACC_MCP)], env=self.env)
        return Client(params, mode="legacy")

    async def test_tools_and_remote_flow(self):
        # 用 CLI 预置 Agent / Node / 唤醒命令（这些不是远程宿主暴露的工具）
        self._acc("init")
        self._acc("agent", "add", "--id", "doubao", "--name", "豆包", "--plan", "free",
                  "--formats", "skill", "--role", "reviewer", "--capabilities", "observe,verify")
        self._acc("agent", "add", "--id", "workbuddy-2", "--name", "WorkBuddy-2", "--plan", "free",
                  "--formats", "manual,skill", "--role", "executor", "--capabilities", "observe,wake")
        self._acc("node", "register", "--id", "sora", "--name", "Sora", "--platform", "windows")
        self._acc("node", "bind", "--node", "sora", "--agent", "workbuddy-2")
        cmd = f'"{sys.executable}" -c "print(\'mcp-woke\')"'
        self._acc("agent", "wake-config", "--id", "workbuddy-2", "--command", cmd)

        async with await self._client() as client:
            tools = await client.list_tools()
            names = {t.name for t in tools.tools}
            self.assertEqual(names, EXPECTED_TOOLS)
            self.assertNotIn("acc_events", names)

            r = await client.call_tool("acc_status", {})
            self.assertFalse(r.is_error)
            self.assertIn("数据库", _text(r))

            r = await client.call_tool("acc_work_create", {
                "title": "MCP 远程试运行", "goal": "验证远程宿主经 MCP 创建/审批/唤醒",
                "acceptance": "审批一次性通过且唤醒 exit=0", "reviewer": "doubao",
            })
            self.assertFalse(r.is_error)
            self.assertIn("W-1", _text(r))

            r = await client.call_tool("acc_node_heartbeat", {"node_id": "sora", "status": "online"})
            self.assertFalse(r.is_error)

            r = await client.call_tool("acc_approval_request", {
                "work": "W-1", "agent": "workbuddy-2", "requested_by": "doubao",
                "action": "wake:workbuddy-2", "scope": "work:W-1", "risk": "medium",
                "expires_at": "2099-01-01T00:00:00+00:00", "note": "MCP 请求",
            })
            self.assertFalse(r.is_error)
            body = _text(r)
            m = re.search(r"AP-\d+", body)
            self.assertIsNotNone(m, body)
            apid = m.group(0)

            r = await client.call_tool("acc_approval_list", {"work": "W-1", "status": "pending"})
            self.assertFalse(r.is_error)
            self.assertIn(apid, _text(r))

            # 请求方 doubao 不能自批（即使它是 reviewer）
            r = await client.call_tool("acc_approval_decide", {
                "approval_id": apid, "decision": "approve", "by": "doubao",
            })
            self.assertTrue(r.is_error)
            self.assertIn("不能自己批准", _text(r))

            r = await client.call_tool("acc_approval_decide", {
                "approval_id": apid, "decision": "approve", "by": "user", "note": "远程确认",
            })
            self.assertFalse(r.is_error, _text(r))
            self.assertIn("approved", _text(r))

            r = await client.call_tool("acc_wake", {
                "agent": "workbuddy-2", "work": "W-1", "approval_id": apid, "execute": True,
            })
            self.assertFalse(r.is_error, _text(r))
            self.assertIn("mcp-woke", _text(r))

            r = await client.call_tool("acc_wake_list", {"work": "W-1"})
            self.assertFalse(r.is_error)
            self.assertIn("succeeded", _text(r))

            r = await client.call_tool("acc_resume", {"work": "W-1"})
            self.assertFalse(r.is_error)
            self.assertIn("W-1", _text(r))


if __name__ == "__main__":
    unittest.main(verbosity=2)