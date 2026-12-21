#!/usr/bin/env python3
"""ACC v0.3 MCP 壳（stdio）。

复用官方 MCP Python SDK（MCPServer）把 ACC v0.2 的命令面包装成少量结构化工具；
真正的远程传输交给 MIT 的 Supergateway / mcp-proxy（stdio ↔ Streamable HTTP），
不手写 MCP JSON-RPC、SSE、会话握手或鉴权。

运行：
    python prototype/acc_mcp.py

远程暴露示例（Supergateway 自带 API Key 和工具白名单）：
    npx -y supergateway --stdio "python prototype/acc_mcp.py" \
        --outputTransport streamableHttp --host 127.0.0.1 --port 8765 \
        --apiKey "$env:ACC_MCP_TOKEN" --tools acc_status --tools acc_resume \
        --tools acc_agent_list --tools acc_approval_list --tools acc_work_create \
        --tools acc_approval_request --tools acc_approval_decide \
        --tools acc_node_heartbeat --tools acc_wake --tools acc_wake_list

安全边界：本壳只暴露协调层少量工具，不暴露完整 CLI、events 全量日志、任意 shell；
审批/唤醒仍受 ACC v0.2 内核里的角色、风险、指纹、过期和一次性消费约束。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import acc as kernel  # noqa: E402

ACC_PY = HERE / "acc.py"
MAX_OUTPUT = 12000

mcp = MCPServer(
    name="acc",
    title="Agent Command Center",
    description="ACC v0.3 协调工具：状态、接手入口、审批、唤醒与节点心跳。",
    instructions=(
        "ACC 是确定性的本地协调内核。调用前不需要臆测状态；先 status/resume/approval_list。"
        "approval_decide 只有 user 或合格 reviewer 才能做，且高风险只能由 user 决定。"
        "wake 默认只生成计划；execute 需要已批准且未消费的 approval，并受能力、节点、配额约束。"
    ),
    version=kernel.ACC_VERSION,
)


def _run_acc(*args: str, timeout: int = 120) -> str:
    """通过子进程调用 acc.py（保持 CLI 为单一内核，同时避免 MCP stdio 被 print 污染）。"""
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    try:
        proc = subprocess.run(
            [sys.executable, str(ACC_PY), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"acc 命令超时（{timeout}s）：{' '.join(args)}") from exc
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    text = "\n".join(x for x in (out, err) if x)
    if proc.returncode != 0:
        raise ToolError(text or f"acc 命令失败（exit {proc.returncode}）：{' '.join(args)}")
    return text[:MAX_OUTPUT] + ("\n…（输出已截断）" if len(text) > MAX_OUTPUT else "")


def _add(args: list[str], flag: str, value: str | None) -> list[str]:
    if value is not None and value != "":
        args += [flag, str(value)]
    return args


# ---- 只读/入口工具 --------------------------------------------------------- #

@mcp.tool()
def acc_status(work: str = "") -> str:
    """查看 ACC 总览，或某个工作项的状态（工作项、Attempt、审批、唤醒等）。"""
    args = ["status"]
    _add(args, "--work", work)
    return _run_acc(*args)


@mcp.tool()
def acc_resume(work: str) -> str:
    """接手方的精简入口：返回约 1–2 KB 的接手信息（含待审批）。"""
    return _run_acc("resume", "--work", work)


@mcp.tool()
def acc_agent_list() -> str:
    """列出已登记 Agent、能力、配额状态与绑定节点/唤醒配置。"""
    return _run_acc("agent", "list")


@mcp.tool()
def acc_approval_list(work: str = "", status: str = "") -> str:
    """列出审批；可按工作项和状态（pending/approved/rejected/expired）过滤。"""
    args = ["approval", "list"]
    _add(args, "--work", work)
    _add(args, "--status", status)
    return _run_acc(*args)


@mcp.tool()
def acc_wake_list(work: str = "", agent: str = "") -> str:
    """查看唤醒记录（计划/成功/失败）。"""
    args = ["wake", "--list"]
    _add(args, "--work", work)
    _add(args, "--agent", agent)
    return _run_acc(*args)


# ---- 写入/受控动作工具 ----------------------------------------------------- #

@mcp.tool()
def acc_work_create(title: str, goal: str, acceptance: str, reviewer: str) -> str:
    """创建一个工作项（不拆解任务），指定验收 reviewer。"""
    return _run_acc("work", "create", "--title", title, "--goal", goal, "--acceptance", acceptance, "--reviewer", reviewer)


@mcp.tool()
def acc_approval_request(
    work: str,
    agent: str,
    action: str,
    scope: str,
    requested_by: str = "",
    risk: str = "medium",
    expires_at: str = "",
    note: str = "",
) -> str:
    """发起一次性审批（不批准；返回 AP-id 与动作指纹）。高风险审批只能由 user 决定。"""
    args = ["approval", "request", "--work", work, "--agent", agent,
            "--action", action, "--scope", scope, "--risk", risk]
    _add(args, "--requested-by", requested_by)
    _add(args, "--expires-at", expires_at)
    _add(args, "--note", note)
    return _run_acc(*args)


@mcp.tool()
def acc_approval_decide(
    approval_id: str,
    decision: str,
    by: str = "user",
    note: str = "",
    fingerprint: str = "",
) -> str:
    """决定一个 pending 审批（approve/reject）。高风险只能 by=user；请求方/目标 Agent 不能自批。"""
    args = ["approval", "decide", "--id", approval_id, "--decision", decision, "--by", by]
    _add(args, "--note", note)
    _add(args, "--fingerprint", fingerprint)
    return _run_acc(*args)


@mcp.tool()
def acc_node_heartbeat(node_id: str, status: str = "online", note: str = "") -> str:
    """记录 Sora/云主机节点心跳与状态（online/offline/disabled）。"""
    args = ["node", "heartbeat", "--id", node_id, "--status", status]
    _add(args, "--note", note)
    return _run_acc(*args)


@mcp.tool()
def acc_wake(agent: str, work: str = "", approval_id: str = "", execute: bool = False) -> str:
    """唤醒计划/执行。默认只生成计划；execute=True 时必须提供已批准且未消费的 approval_id。"""
    args = ["wake", "--agent", agent]
    _add(args, "--work", work)
    _add(args, "--approval", approval_id)
    if execute:
        args.append("--execute")
    return _run_acc(*args, timeout=150)


if __name__ == "__main__":
    # 默认 stdio；如宿主要 SSE/Streamable HTTP，请用 Supergateway / mcp-proxy 包一层（自带鉴权/白名单）。
    mcp.run(transport="stdio")