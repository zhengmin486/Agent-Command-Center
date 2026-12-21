#!/usr/bin/env python3
"""ACC v0.10 本地远程 MCP（Streamable HTTP + OAuth 2.1 Resource Server）。

默认只监听 127.0.0.1；不提供公网隧道、不暴露本地 stdio 的审批/唤醒/Node 工具。
Phase 1 只暴露协调者只读工具（12 个），每次调用都校验 OAuth scope 与 allowed_work_ids，
并写入 remote_audit；缺少 scope 或 Work 越权时拒绝且不泄露越权数据。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import acc as kernel  # noqa: E402
import acc_coordinator as coordinator  # noqa: E402
import acc_oauth as oauth  # noqa: E402

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _call_tool(tool: str, work_id: str, fn) -> str:
    """执行一次只读协调工具：认证 → scope → Work allowlist → 审计。"""
    required_scope = oauth.TOOL_SCOPES[tool]
    token = get_access_token()
    if token is None:
        raise ToolError("unauthorized: missing or invalid bearer token")
    claims = token.claims or {}
    agent_id = str(claims.get("agent_id") or "")
    grant_id = str(claims.get("grant_id") or "")
    client_id = token.client_id
    allowed = [str(x) for x in (claims.get("allowed_work_ids") or [])]
    conn = kernel.connect()
    try:
        agent_row = conn.execute("SELECT role FROM agents WHERE id=?", (agent_id,)).fetchone()
        if agent_id == "" or agent_row is None or agent_row["role"] != "coordinator":
            oauth.audit(conn, agent_id or "unknown", tool, client_id=client_id, grant_id=grant_id,
                        scope=required_scope, work_id=work_id, allowed=0, ok=0,
                        detail="unauthorized_agent")
            conn.commit()
            raise ToolError("unauthorized_agent: token is not mapped to a coordinator agent")
        if required_scope not in token.scopes:
            oauth.audit(conn, agent_id, tool, client_id=client_id, grant_id=grant_id,
                        scope=required_scope, work_id=work_id, allowed=1, ok=0,
                        detail="insufficient_scope")
            conn.commit()
            raise ToolError(f"insufficient_scope: {tool} requires {required_scope}")
        try:
            result = fn(allowed)
        except PermissionError as e:
            oauth.audit(conn, agent_id, tool, client_id=client_id, grant_id=grant_id,
                        scope=required_scope, work_id=work_id, allowed=0, ok=0, detail=str(e))
            conn.commit()
            raise ToolError(str(e)) from e
        except ValueError as e:
            oauth.audit(conn, agent_id, tool, client_id=client_id, grant_id=grant_id,
                        scope=required_scope, work_id=work_id, allowed=1, ok=0, detail=str(e))
            conn.commit()
            raise ToolError(str(e)) from e
        oauth.audit(conn, agent_id, tool, client_id=client_id, grant_id=grant_id,
                    scope=required_scope, work_id=work_id, allowed=1, ok=1, detail="ok")
        conn.commit()
        return _json(result)
    finally:
        conn.close()


def build_server(public_url: str, *, dcr_enabled: bool = True) -> MCPServer:
    public_url = public_url.rstrip("/")
    provider = oauth.AccOAuthProvider(public_url, dcr_enabled=dcr_enabled)
    auth = AuthSettings(
        issuer_url=public_url,
        resource_server_url=f"{public_url}/mcp",
        scopes_supported=list(oauth.READ_SCOPES),
        required_scopes=[],
        validate_token_resource=True,
        client_registration_options=ClientRegistrationOptions(
            enabled=dcr_enabled,
            valid_scopes=list(oauth.READ_SCOPES),
            default_scopes=list(oauth.READ_SCOPES),
        ),
        revocation_options=RevocationOptions(enabled=True),
    )
    mcp = MCPServer(
        name="acc",
        title="Agent Command Center（Coordinator Read-Only）",
        description="ACC 外部协调者只读 MCP：状态、Agent、Session、Work、Attempt、Artifact、Handoff。",
        instructions=(
            "ACC 是确定性的本地协调内核。你是外部协调者（coordinator），只能读取已授权 Work 的数据，"
            "不能批准审批、唤醒 Agent、执行桌面操作、修改 ACC 状态或代替独立 reviewer 验收。"
            "先调用 acc_status / acc_work_list 了解授权范围，再读取具体 Work / Attempt / Artifact / Handoff。"
        ),
        version=kernel.ACC_VERSION,
        auth=auth,
        auth_server_provider=provider,
    )

    # ---- OAuth 授权页与状态 ---------------------------------------------- #

    @mcp.custom_route("/oauth/consent/{request_id}", methods=["GET"])
    async def consent_page(request: Request) -> Response:
        request_id = str(request.path_params.get("request_id", ""))
        try:
            view = oauth.get_consent_view(request_id)
        except ValueError as e:
            return HTMLResponse(
                f"<!doctype html><meta charset='utf-8'><p>{e}</p>", status_code=404, headers=SECURITY_HEADERS
            )
        return HTMLResponse(oauth.render_consent_html(view), headers=SECURITY_HEADERS)

    @mcp.custom_route("/oauth/consent/{request_id}/status", methods=["GET"])
    async def consent_status(request: Request) -> Response:
        request_id = str(request.path_params.get("request_id", ""))
        return JSONResponse(oauth.get_consent_status(request_id), headers=SECURITY_HEADERS)

    @mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])
    async def protected_resource_root(_: Request) -> Response:
        return JSONResponse({
            "resource": f"{public_url}/mcp",
            "authorization_servers": [public_url],
            "scopes_supported": list(oauth.READ_SCOPES),
            "bearer_methods_supported": ["header"],
        }, headers=SECURITY_HEADERS)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> Response:
        return JSONResponse({"status": "ok", "service": "acc-oauth-mcp"})

    # ---- 只读协调工具（12 个）-------------------------------------------- #

    @mcp.tool()
    def acc_status() -> str:
        """查看 ACC 总览与授权范围内的 Work / 待审批 / Node 状态。"""
        return _call_tool("acc_status", "", lambda allowed: coordinator.status(allowed))

    @mcp.tool()
    def acc_agent_list() -> str:
        """列出已登记 Agent、角色、能力与配额状态（不返回唤醒命令）。"""
        return _call_tool("acc_agent_list", "", lambda _allowed: coordinator.agent_list())

    @mcp.tool()
    def acc_adapter_matrix(agent: str = "") -> str:
        """查看 Agent 接入能力矩阵（四层能力边界），可按 agent 过滤。"""
        return _call_tool("acc_adapter_matrix", "", lambda _allowed: coordinator.adapter_matrix(agent))

    @mcp.tool()
    def acc_session_list(agent: str = "") -> str:
        """列出 Session（可按 agent 过滤），用于查看会话与外部引用。"""
        return _call_tool("acc_session_list", "", lambda _allowed: coordinator.session_list(agent))

    @mcp.tool()
    def acc_work_list() -> str:
        """列出当前授权允许访问的 Work（不在 allowed_work_ids 的 Work 不会返回）。"""
        return _call_tool("acc_work_list", "", lambda allowed: coordinator.work_list(allowed))

    @mcp.tool()
    def acc_work_show(work: str) -> str:
        """读取一个授权 Work 的详情、Attempt、Handoff 摘要与审批摘要。"""
        return _call_tool("acc_work_show", work, lambda allowed: coordinator.work_show(work, allowed))

    @mcp.tool()
    def acc_attempt_list(work: str) -> str:
        """列出一个授权 Work 的 Attempt。"""
        return _call_tool("acc_attempt_list", work, lambda allowed: coordinator.attempt_list(work, allowed))

    @mcp.tool()
    def acc_attempt_show(attempt: str) -> str:
        """读取一个授权范围内 Attempt 的详情与最近事件。"""
        return _call_tool("acc_attempt_show", "", lambda allowed: coordinator.attempt_show(attempt, allowed))

    @mcp.tool()
    def acc_artifact_list(work: str = "") -> str:
        """列出授权范围内的产物；可按 work 过滤。"""
        return _call_tool("acc_artifact_list", work, lambda allowed: coordinator.artifact_list(allowed, work))

    @mcp.tool()
    def acc_artifact_show(artifact: str) -> str:
        """读取一个授权范围内产物的登记与核验状态。"""
        return _call_tool("acc_artifact_show", "", lambda allowed: coordinator.artifact_show(artifact, allowed))

    @mcp.tool()
    def acc_handoff_list(work: str = "") -> str:
        """列出授权范围内的交接包；可按 work 过滤。"""
        return _call_tool("acc_handoff_list", work, lambda allowed: coordinator.handoff_list(allowed, work))

    @mcp.tool()
    def acc_handoff_show(handoff: str) -> str:
        """读取一个授权范围内交接包的完整 payload（事实/自述/推断/未知）。"""
        return _call_tool("acc_handoff_show", "", lambda allowed: coordinator.handoff_show(handoff, allowed))

    return mcp


def _transport_security(public_url: str, host: str) -> TransportSecuritySettings:
    """允许本机与显式公网入口 Host，同时保留 DNS rebinding 防护。"""
    allowed = ["127.0.0.1", "localhost", "[::1]", "127.0.0.1:*", "localhost:*", "[::1]:*"]
    parsed = urlparse(public_url)
    if parsed.hostname:
        allowed.extend([parsed.hostname, f"{parsed.hostname}:*"])
    if host and host not in oauth.LOOPBACK_HOSTS:
        allowed.extend([host, f"{host}:*"])
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(dict.fromkeys(allowed)),
        allowed_origins=[],
    )


def build_app(public_url: str, *, dcr_enabled: bool = True, host: str = "127.0.0.1"):
    public_url = public_url.rstrip("/")
    mcp = build_server(public_url, dcr_enabled=dcr_enabled)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=_transport_security(public_url, host),
        host=host,
    )
    return app, mcp


def serve(host: str = "127.0.0.1", port: int = 8765, public_url: str | None = None,
          *, dcr_enabled: bool = True) -> None:
    if host not in LOCAL_HOSTS:
        raise SystemExit("本地模式只允许监听 127.0.0.1 / localhost / ::1；公网入口请显式设计反向代理与安全边界。")
    base = (public_url or f"http://127.0.0.1:{port}").rstrip("/")
    if not base.startswith("https://"):
        parsed_host = base.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
        if not base.startswith("http://") or parsed_host not in LOCAL_HOSTS:
            raise SystemExit("本地 OAuth issuer 必须是 http://127.0.0.1 或 HTTPS 固定地址。")
    import uvicorn

    conn = kernel.connect()
    conn.close()
    app, _mcp = build_app(base, dcr_enabled=dcr_enabled, host=host)
    print("ACC OAuth 2.1 + MCP 已启动：")
    print(f"  Bind address        : {host}:{port}")
    print(f"  Public issuer base  : {base}")
    print(f"  MCP endpoint        : {base}/mcp")
    print("  授权页只展示请求与一次性配对码；请把配对码发到当前聊天，明确回复「批准/拒绝」后执行：")
    print("    acc oauth pending --code <配对码>")
    print("    acc oauth reply --code <配对码> --reply \"批准\" --work <允许的 Work id>")
    print("  安全边界：只暴露只读协调工具；不暴露审批决定、唤醒、Node 或桌面执行。")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    serve()