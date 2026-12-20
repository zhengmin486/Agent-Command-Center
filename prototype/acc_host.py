#!/usr/bin/env python3
"""ACC v0.3 远程宿主客户端（官方 MCP Python SDK）。

作为“手机宿主 / 云主机 Agent / 另一台电脑上的宿主”的替身：通过 Streamable HTTP + Bearer token
调用 ACC MCP 壳；协议与鉴权来自官方 MCP SDK，远程网关使用 Supergateway / mcp-proxy。

示例：
    python prototype/acc_host.py --url http://127.0.0.1:8765/mcp --token "$env:ACC_MCP_TOKEN" tools
    python prototype/acc_host.py --token "$env:ACC_MCP_TOKEN" status --work W-1
    python prototype/acc_host.py --token "$env:ACC_MCP_TOKEN" approvals --work W-1 --status pending
    python prototype/acc_host.py --token "$env:ACC_MCP_TOKEN" decide --id AP-1 --decision approve --by user
    python prototype/acc_host.py --token "$env:ACC_MCP_TOKEN" wake --agent workbuddy-2 --work W-1 --approval AP-1 --execute
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from mcp import Client

try:  # MCP 2.x 使用 httpx2；1.x 使用 httpx，二者都提供 FunctionAuth
    import httpx2 as httpx
except ImportError:  # pragma: no cover
    import httpx  # type: ignore


def _auth(token: str):
    if not token:
        return None

    def add_bearer(request):
        request.headers["Authorization"] = f"Bearer {token}"
        return request

    return httpx.FunctionAuth(add_bearer)


def _result_text(result) -> str:
    parts = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
    if parts:
        return "\n".join(parts)
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return str(structured)
    return str(result)


async def _call(args, tool: str, arguments: dict) -> int:
    url = args.url or os.environ.get("ACC_MCP_URL") or "http://127.0.0.1:8765/mcp"
    token = args.token if args.token is not None else os.environ.get("ACC_MCP_TOKEN", "")
    async with Client(url, auth=_auth(token), mode=args.mode) as client:
        result = await client.call_tool(tool, arguments)
        text = _result_text(result)
        if getattr(result, "is_error", False):
            print(text or f"工具 {tool} 调用失败", file=sys.stderr)
            return 1
        print(text)
        return 0


async def _list_tools(args) -> int:
    url = args.url or os.environ.get("ACC_MCP_URL") or "http://127.0.0.1:8765/mcp"
    token = args.token if args.token is not None else os.environ.get("ACC_MCP_TOKEN", "")
    async with Client(url, auth=_auth(token), mode=args.mode) as client:
        result = await client.list_tools()
        for tool in result.tools:
            desc = (tool.description or "").splitlines()[0] if tool.description else ""
            print(f"{tool.name}\t{desc}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="acc-host", description="ACC v0.3 远程宿主客户端（MCP over Streamable HTTP）")
    p.add_argument("--url", default=None, help="MCP Streamable HTTP URL（默认 $ACC_MCP_URL 或 http://127.0.0.1:8765/mcp）")
    p.add_argument("--token", default=None, help="Bearer token（默认 $ACC_MCP_TOKEN）")
    p.add_argument("--mode", choices=["auto", "legacy"], default="auto")
    sub = p.add_subparsers(dest="cmd", required=True)

    x = sub.add_parser("tools", help="列出远程暴露的 MCP 工具")
    x.set_defaults(handler=_list_tools)

    def add_tool_parser(name, tool, help_text):
        x = sub.add_parser(name, help=help_text)
        x.set_defaults(handler=_call, _tool=tool)
        return x

    x = add_tool_parser("status", "acc_status", "查看总览或某个工作项状态")
    x.add_argument("--work", default="")

    x = add_tool_parser("resume", "acc_resume", "接手方精简入口")
    x.add_argument("--work", required=True)

    x = add_tool_parser("agent-list", "acc_agent_list", "列出 Agent")
    x = add_tool_parser("approvals", "acc_approval_list", "列出审批")
    x.add_argument("--work", default="")
    x.add_argument("--status", default="")

    x = add_tool_parser("request", "acc_approval_request", "发起审批请求")
    x.add_argument("--work", required=True)
    x.add_argument("--agent", required=True)
    x.add_argument("--action", required=True)
    x.add_argument("--scope", required=True)
    x.add_argument("--requested-by", dest="requested_by", default="")
    x.add_argument("--risk", default="medium")
    x.add_argument("--expires-at", dest="expires_at", default="")
    x.add_argument("--note", default="")

    x = add_tool_parser("decide", "acc_approval_decide", "决定 pending 审批")
    x.add_argument("--id", dest="approval_id", required=True)
    x.add_argument("--decision", choices=["approve", "reject"], required=True)
    x.add_argument("--by", default="user")
    x.add_argument("--note", default="")
    x.add_argument("--fingerprint", default="")

    x = add_tool_parser("heartbeat", "acc_node_heartbeat", "记录节点心跳")
    x.add_argument("--node", dest="node_id", required=True)
    x.add_argument("--status", default="online")
    x.add_argument("--note", default="")

    x = add_tool_parser("wake", "acc_wake", "唤醒计划/执行")
    x.add_argument("--agent", required=True)
    x.add_argument("--work", default="")
    x.add_argument("--approval", dest="approval_id", default="")
    x.add_argument("--execute", action="store_true")

    x = add_tool_parser("wake-list", "acc_wake_list", "查看唤醒记录")
    x.add_argument("--work", default="")
    x.add_argument("--agent", default="")

    x = add_tool_parser("work-create", "acc_work_create", "创建工作项")
    x.add_argument("--title", required=True)
    x.add_argument("--goal", required=True)
    x.add_argument("--acceptance", required=True)
    x.add_argument("--reviewer", required=True)

    return p


def _exception_messages(exc: BaseException) -> list[str]:
    """展开 ExceptionGroup，保留底层可读错误（如 401 Unauthorized）。"""
    nested = getattr(exc, "exceptions", None)
    if nested:
        messages: list[str] = []
        for child in nested:
            messages.extend(_exception_messages(child))
        return messages
    text = str(exc).strip()
    return [text] if text else [exc.__class__.__name__]


def _run(coro) -> int:
    try:
        return asyncio.run(coro)
    except Exception as exc:  # noqa: BLE001 - 给宿主/用户一条可读错误，不打印整页 traceback
        messages = _exception_messages(exc)
        tail = messages[-1] if messages else exc.__class__.__name__
        print(f"ACC 远程调用失败：{tail[:500]}", file=sys.stderr)
        return 1


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.handler is _list_tools:
        return _run(args.handler(args))
    arguments = {}
    for key, value in vars(args).items():
        if key in ("url", "token", "mode", "cmd", "handler", "_tool"):
            continue
        if value in ("", None, False):
            continue
        arguments[key] = value
    return _run(args.handler(args, args._tool, arguments))


if __name__ == "__main__":
    raise SystemExit(main())