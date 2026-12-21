#!/usr/bin/env python3
"""ACC v0.10 本地 OAuth 2.1 + HTTP MCP 回归测试。

运行：python prototype/test_acc_oauth.py
依赖：prototype/requirements.txt（官方 MCP Python SDK / Starlette / uvicorn）
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx2
import uvicorn
from mcp import Client

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import acc_oauth  # noqa: E402
import acc_mcp_http  # noqa: E402

ACC = str(HERE / "acc.py")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BearerAuth(httpx2.Auth):
    def __init__(self, token: str):
        self.token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(40)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


class ServerThread:
    def __init__(self, app, port: int):
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                    log_level="error", access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.server.started:
                return
            if not self.thread.is_alive():
                break
            time.sleep(0.05)
        if not self.server.started:
            raise RuntimeError("uvicorn 本地测试服务启动失败")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


class CimdFixture:
    def __init__(self):
        self.metadata = {}
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/client.json":
                    body = json.dumps(fixture.metadata).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.client_id = f"http://127.0.0.1:{self.port}/client.json"

    def set_metadata(self, metadata: dict) -> None:
        self.metadata = metadata

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class OAuthHttpTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "acc.db")
        self.env = os.environ.copy()
        self.env["ACC_DB"] = self.db
        self.env["ACC_OAUTH_ALLOW_LOOPBACK_CIMD"] = "1"
        self.env["PYTHONIOENCODING"] = "utf-8"
        self._old_env = {k: os.environ.get(k) for k in ("ACC_DB", "ACC_OAUTH_ALLOW_LOOPBACK_CIMD")}
        os.environ["ACC_DB"] = self.db
        os.environ["ACC_OAUTH_ALLOW_LOOPBACK_CIMD"] = "1"
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.redirect_uri = f"http://127.0.0.1:{self.port}/callback"
        self.app, self.mcp = acc_mcp_http.build_app(self.base)
        self.server = ServerThread(self.app, self.port)
        self.server.start()
        self.cimd = CimdFixture()
        self.cimd.set_metadata({
            "client_id": self.cimd.client_id,
            "client_name": "ChatGPT 本地测试客户端",
            "redirect_uris": [self.redirect_uri],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        })
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def tearDown(self):
        self.cimd.stop()
        self.server.stop()
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self.tmp.cleanup()

    # ---- helpers ---------------------------------------------------------- #

    def run_acc(self, *args, expect: int = 0, env: dict | None = None) -> str:
        use_env = self.env if env is None else env
        p = subprocess.run([sys.executable, ACC, *args], env=use_env, capture_output=True, text=True,
                           encoding="utf-8")
        out = (p.stdout or "") + (p.stderr or "")
        if expect == 0:
            self.assertEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 失败：\n{out}")
        else:
            self.assertNotEqual(p.returncode, 0, msg=f"acc {' '.join(args)} 本应失败但成功了：\n{out}")
        return out

    def seed(self):
        self.run_acc("init")
        self.run_acc("agent", "add", "--id", "doubao", "--name", "豆包", "--role", "reviewer",
                     "--formats", "skill", "--capabilities", "observe,verify")
        self.run_acc("agent", "add", "--id", "workbuddy-1", "--name", "WorkBuddy-1", "--role", "executor",
                     "--formats", "manual,skill", "--capabilities", "observe")
        self.run_acc("agent", "add", "--id", "workbuddy-2", "--name", "WorkBuddy-2", "--role", "executor",
                     "--formats", "manual,skill", "--capabilities", "observe")
        self.run_acc("work", "create", "--title", "W1 授权测试", "--goal", "goal1", "--acceptance", "acc1",
                     "--reviewer", "doubao")
        self.run_acc("work", "create", "--title", "W2 未授权测试", "--goal", "goal2", "--acceptance", "acc2",
                     "--reviewer", "doubao")
        self.run_acc("session", "register", "--agent", "workbuddy-1", "--title", "wb1 session")
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.run_acc("attempt", "artifact", "--attempt", "A-1", "--fence", "1", "--kind", "file",
                     "--locator", "prototype/demo.txt", "--desc", "demo artifact")
        self.run_acc("attempt", "fail", "--attempt", "A-1", "--fence", "1", "--reason", "other",
                     "--detail", "测试交接")
        self.run_acc("handoff", "prepare", "--work", "W-1", "--from-attempt", "A-1", "--to-agent", "workbuddy-2",
                     "--next", "继续验证")

    def http(self, method: str, url: str, *, data: dict | bytes | None = None, headers: dict | None = None,
             token: str | None = None) -> tuple[int, dict, str]:
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        body = None
        if isinstance(data, dict):
            body = urllib.parse.urlencode(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif isinstance(data, bytes):
            body = data
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    def authorize(self, *, client_id: str, scope: str = " ".join(acc_oauth.READ_SCOPES),
                  challenge: str | None = None, state: str = "st-123") -> tuple[str, str, str]:
        verifier, real_challenge = _pkce()
        challenge = challenge or real_challenge
        q = urllib.parse.urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": self.redirect_uri,
            "scope": scope, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": f"{self.base}/mcp",
        })
        status, headers, body = self.http("GET", f"{self.base}/authorize?{q}")
        self.assertEqual(status, 302, msg=f"authorize 应重定向，实际 {status}: {body}")
        location = headers.get("location") or headers.get("Location")
        self.assertTrue(location.startswith(f"{self.base}/oauth/consent/"), location)
        return verifier, location, state

    def consent_code(self, consent_url: str) -> str:
        status, _headers, html = self.http("GET", consent_url)
        self.assertEqual(status, 200, html)
        m = re.search(r'id="pair">([A-Z0-9-]+)<', html)
        self.assertIsNotNone(m, msg="授权页未找到配对码")
        return m.group(1)

    def approve(self, code: str, reply: str = "批准", works: list[str] | None = None) -> str:
        args = ["oauth", "reply", "--code", code, "--reply", reply]
        for w in (works or ["W-1"]):
            args += ["--work", w]
        return self.run_acc(*args)

    def consent_status(self, consent_url: str) -> dict:
        status, _headers, body = self.http("GET", consent_url + "/status")
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def token_request(self, code: str, verifier: str, client_id: str) -> tuple[int, dict | str]:
        status, _headers, body = self.http("POST", f"{self.base}/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
            "client_id": client_id, "code_verifier": verifier,
        })
        try:
            return status, json.loads(body)
        except json.JSONDecodeError:
            return status, body

    def full_flow(self, *, scope: str = " ".join(acc_oauth.READ_SCOPES), works: list[str] | None = None) -> dict:
        verifier, consent_url, state = self.authorize(client_id=self.cimd.client_id, scope=scope)
        code = self.consent_code(consent_url)
        self.approve(code, works=works or ["W-1"])
        st = self.consent_status(consent_url)
        self.assertIn(st["status"], ("approved", "rejected"))
        self.assertTrue(st["redirect_url"])
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(st["redirect_url"]).query)
        return {
            "verifier": verifier, "consent_url": consent_url, "auth_code": q["code"][0], "state": q.get("state", [""])[0],
            "iss": q.get("iss", [""])[0], "client_id": self.cimd.client_id,
        }

    # ---- tests ------------------------------------------------------------ #

    def test_discovery_cimd_full_flow_scope_work_and_mcp(self):
        self.seed()
        status, _h, body = self.http("GET", f"{self.base}/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(status, 200, body)
        prm = json.loads(body)
        self.assertEqual(prm["resource"], f"{self.base}/mcp")
        self.assertEqual(prm["authorization_servers"], [self.base])
        self.assertTrue(set(prm["scopes_supported"]) >= set(acc_oauth.READ_SCOPES))
        status, _h, body = self.http("GET", f"{self.base}/.well-known/oauth-protected-resource")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["resource"], f"{self.base}/mcp")

        status, _h, body = self.http("GET", f"{self.base}/.well-known/oauth-authorization-server")
        self.assertEqual(status, 200, body)
        asm = json.loads(body)
        self.assertEqual(asm["issuer"], self.base)
        self.assertEqual(asm["authorization_endpoint"], f"{self.base}/authorize")
        self.assertEqual(asm["token_endpoint"], f"{self.base}/token")
        self.assertEqual(asm["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(asm["registration_endpoint"], f"{self.base}/register")
        self.assertIn("revocation_endpoint", asm)

        # 401 必须带 resource_metadata；/mcp 无 token 拒绝
        status, headers, body = self.http("POST", f"{self.base}/mcp", data={}, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 401, body)
        auth = headers.get("www-authenticate") or headers.get("WWW-Authenticate") or ""
        self.assertIn("resource_metadata=", auth)

        flow = self.full_flow()
        self.assertEqual(flow["state"], "st-123")
        self.assertEqual(flow["iss"], self.base)
        # 授权码一次性：先错误 verifier 不消耗 code，再正确 verifier 换 token，再重放失败
        bad_status, bad_body = self.token_request(flow["auth_code"], "wrong-verifier", flow["client_id"])
        self.assertEqual(bad_status, 400, bad_body)
        self.assertEqual(bad_body["error"], "invalid_grant")
        status, tok = self.token_request(flow["auth_code"], flow["verifier"], flow["client_id"])
        self.assertEqual(status, 200, tok)
        self.assertEqual(tok["token_type"], "Bearer")
        self.assertIn("access_token", tok)
        self.assertIn("refresh_token", tok)
        self.assertEqual(tok["scope"], " ".join(acc_oauth.READ_SCOPES))
        replay_status, replay = self.token_request(flow["auth_code"], flow["verifier"], flow["client_id"])
        self.assertEqual(replay_status, 400, replay)

        # 数据库不保存明文 token
        conn = acc_oauth.kernel.connect()
        try:
            stored = [r["token_hash"] for r in conn.execute("SELECT token_hash FROM oauth_tokens").fetchall()]
            self.assertNotIn(tok["access_token"], stored)
            self.assertNotIn(tok["refresh_token"], stored)
            self.assertIn(hashlib.sha256(tok["access_token"].encode()).hexdigest(), stored)
        finally:
            conn.close()

        # MCP：无 token 已测 401；有 token 可列 12 个工具并读取 W-1
        async def call(tool: str, args: dict | None = None):
            async with Client(f"{self.base}/mcp", auth=BearerAuth(tok["access_token"])) as c:
                if tool == "__list__":
                    tools = await c.list_tools()
                    return [t.name for t in tools.tools], None
                r = await c.call_tool(tool, args or {})
                text = "\n".join(getattr(x, "text", "") for x in r.content)
                return text, bool(r.is_error)

        names, _ = asyncio.run(call("__list__"))
        self.assertEqual(set(names), set(acc_oauth.TOOL_SCOPES))

        text, is_err = asyncio.run(call("acc_status"))
        self.assertFalse(is_err, text)
        status_obj = json.loads(text)
        self.assertEqual(status_obj["allowed_work_ids"], ["W-1"])
        self.assertEqual([w["id"] for w in status_obj["works"]], ["W-1"])

        text, is_err = asyncio.run(call("acc_work_show", {"work": "W-1"}))
        self.assertFalse(is_err, text)
        self.assertEqual(json.loads(text)["work"]["id"], "W-1")
        text, is_err = asyncio.run(call("acc_work_show", {"work": "W-2"}))
        self.assertTrue(is_err, text)
        self.assertIn("work_not_allowed", text)

        text, is_err = asyncio.run(call("acc_work_list"))
        self.assertFalse(is_err, text)
        self.assertEqual([w["id"] for w in json.loads(text)["works"]], ["W-1"])
        text, is_err = asyncio.run(call("acc_attempt_list", {"work": "W-1"}))
        self.assertFalse(is_err, text)
        self.assertEqual(len(json.loads(text)["attempts"]), 1)
        text, is_err = asyncio.run(call("acc_artifact_list"))
        self.assertFalse(is_err, text)
        arts = json.loads(text)["artifacts"]
        self.assertEqual([a["id"] for a in arts], ["ART-1"])
        text, is_err = asyncio.run(call("acc_artifact_show", {"artifact": "ART-1"}))
        self.assertFalse(is_err, text)
        self.assertEqual(json.loads(text)["verification"], "registered")
        text, is_err = asyncio.run(call("acc_handoff_list"))
        self.assertFalse(is_err, text)
        handoffs = json.loads(text)["handoffs"]
        self.assertGreaterEqual(len(handoffs), 1)
        text, is_err = asyncio.run(call("acc_handoff_show", {"handoff": handoffs[0]["id"]}))
        self.assertFalse(is_err, text)
        self.assertIn("payload", json.loads(text))

        # refresh rotation：新 token 可用；旧 refresh 重放失败并撤销家族
        status, _h, body = self.http("POST", f"{self.base}/token", data={
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": flow["client_id"],
        })
        self.assertEqual(status, 200, body)
        tok2 = json.loads(body)
        self.assertNotEqual(tok2["refresh_token"], tok["refresh_token"])
        reuse_status, reuse_body = self.http("POST", f"{self.base}/token", data={
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": flow["client_id"],
        })[0::2]
        self.assertEqual(reuse_status, 400, reuse_body)
        # 重用检测后整个 grant 家族被撤销：新 access 也应失效
        status, _h, _b = self.http("POST", f"{self.base}/mcp", data=b"{}",
                                   headers={"Content-Type": "application/json"}, token=tok2["access_token"])
        self.assertEqual(status, 401)

        # 新建一次授权，用于测试 CLI 撤销立即生效
        flow2 = self.full_flow()
        status, tok3 = self.token_request(flow2["auth_code"], flow2["verifier"], flow2["client_id"])
        self.assertEqual(status, 200, tok3)
        grants = json.loads(self.run_acc("oauth", "grants", "--format", "json"))
        active = [g for g in grants if g["status"] == "active"]
        self.assertGreaterEqual(len(active), 1)
        self.run_acc("oauth", "revoke", "--grant", active[-1]["id"], "--reason", "test revoke")
        status, _h, _b = self.http("POST", f"{self.base}/mcp", data=b"{}",
                                   headers={"Content-Type": "application/json"}, token=tok3["access_token"])
        self.assertEqual(status, 401)

        # 审计有记录且不含明文 token
        conn = acc_oauth.kernel.connect()
        try:
            rows = conn.execute("SELECT * FROM remote_audit ORDER BY id").fetchall()
            self.assertGreater(len(rows), 3)
            tools = {r["tool"] for r in rows}
            self.assertIn("acc_work_show", tools)
            self.assertIn("oauth.reply", tools)
            self.assertTrue(any(r["allowed"] == 0 for r in rows))
            dump = json.dumps([dict(r) for r in rows], ensure_ascii=False)
            self.assertNotIn(tok["access_token"], dump)
            self.assertNotIn(tok["refresh_token"], dump)
        finally:
            conn.close()

    def test_scope_enforcement_and_reject(self):
        self.seed()
        # 只申请 work:read：可列 Work，但不能调用 core:read 的 acc_status
        flow = self.full_flow(scope="work:read")
        status, tok = self.token_request(flow["auth_code"], flow["verifier"], flow["client_id"])
        self.assertEqual(status, 200, tok)
        self.assertEqual(tok["scope"], "work:read")

        async def call(tool: str, args: dict | None = None):
            async with Client(f"{self.base}/mcp", auth=BearerAuth(tok["access_token"])) as c:
                r = await c.call_tool(tool, args or {})
                return "\n".join(getattr(x, "text", "") for x in r.content), bool(r.is_error)

        text, is_err = asyncio.run(call("acc_work_list"))
        self.assertFalse(is_err, text)
        text, is_err = asyncio.run(call("acc_status"))
        self.assertTrue(is_err, text)
        self.assertIn("insufficient_scope", text)

        # 拒绝流程：浏览器状态给出 error=access_denied，且配对码一次性
        verifier, consent_url, state = self.authorize(client_id=self.cimd.client_id, scope="work:read")
        code = self.consent_code(consent_url)
        self.run_acc("oauth", "reply", "--code", code, "--reply", "拒绝")
        self.run_acc("oauth", "reply", "--code", code, "--reply", "批准", expect=1)
        st = self.consent_status(consent_url)
        self.assertEqual(st["status"], "rejected")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(st["redirect_url"]).query)
        self.assertEqual(q["error"], ["access_denied"])
        self.assertEqual(q["state"], [state])
        # 未能拿到授权码
        self.assertNotIn("code", q)

        # RFC 7009 /revoke：撤销后 access token 立即失效
        flow2 = self.full_flow(scope="work:read")
        status, tok2 = self.token_request(flow2["auth_code"], flow2["verifier"], flow2["client_id"])
        self.assertEqual(status, 200, tok2)
        status, _h, body = self.http("POST", f"{self.base}/revoke", data={
            "token": tok2["access_token"], "client_id": flow2["client_id"],
        })
        self.assertEqual(status, 200, body)
        status, _h, _b = self.http("POST", f"{self.base}/mcp", data=b"{}",
                                   headers={"Content-Type": "application/json"}, token=tok2["access_token"])
        self.assertEqual(status, 401)

    def test_dcr_pending_requires_approval_and_maps_to_chatgpt(self):
        self.seed()
        reg_body = json.dumps({
            "client_name": "DCR 测试客户端",
            "redirect_uris": [self.redirect_uri],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": " ".join(acc_oauth.READ_SCOPES),
        }).encode("utf-8")
        status, _h, body = self.http("POST", f"{self.base}/register", data=reg_body,
                                     headers={"Content-Type": "application/json"})
        self.assertEqual(status, 201, body)
        info = json.loads(body)
        client_id = info["client_id"]
        self.assertTrue(client_id)
        # 注册尚未批准：不能换 token；先走 authorize + 配对码 + 聊天批准
        conn = acc_oauth.kernel.connect()
        try:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
            self.assertEqual(row["status"], "pending")
            self.assertIsNone(row["agent_id"])
            self.assertIsNone(conn.execute("SELECT 1 FROM agents WHERE id='chatgpt'").fetchone())
        finally:
            conn.close()
        verifier, consent_url, state = self.authorize(client_id=client_id, scope="work:read")
        code = self.consent_code(consent_url)
        self.approve(code, works=["W-1"])
        st = self.consent_status(consent_url)
        self.assertEqual(st["status"], "approved", st)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(st["redirect_url"]).query)
        status, tok = self.token_request(q["code"][0], verifier, client_id)
        self.assertEqual(status, 200, tok)
        self.assertIn("access_token", tok)
        conn = acc_oauth.kernel.connect()
        try:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
            self.assertEqual(row["status"], "approved")
            self.assertEqual(row["agent_id"], "chatgpt")
            ag = conn.execute("SELECT * FROM agents WHERE id='chatgpt'").fetchone()
            self.assertIsNotNone(ag)
            self.assertEqual(ag["role"], "coordinator")
            self.assertEqual(ag["formats"], "mcp")
        finally:
            conn.close()

    def test_connector_token_doubao_cloud_scope_work_revoke_and_audit(self):
        self.seed()
        out = json.loads(self.run_acc(
            "oauth", "connector-token", "--agent", "doubao-cloud", "--work", "W-1",
            "--scope", "work:read", "--ttl-days", "30", "--public-url", self.base,
            "--note", "豆包工作自定义连接器", "--format", "json",
        ))
        token = out["token"]
        self.assertEqual(out["agent_id"], "doubao-cloud")
        self.assertEqual(out["allowed_work_ids"], ["W-1"])
        self.assertEqual(out["resource"], f"{self.base}/mcp")

        async def call(tok: str, tool: str, args: dict | None = None):
            async with Client(f"{self.base}/mcp", auth=BearerAuth(tok)) as c:
                r = await c.call_tool(tool, args or {})
                return "\n".join(getattr(x, "text", "") for x in r.content), bool(r.is_error)

        text, is_err = asyncio.run(call(token, "acc_work_list"))
        self.assertFalse(is_err, text)
        self.assertIn("W-1", text)
        self.assertNotIn("W-2", text)
        text, is_err = asyncio.run(call(token, "acc_work_show", {"work": "W-1"}))
        self.assertFalse(is_err, text)
        text, is_err = asyncio.run(call(token, "acc_work_show", {"work": "W-2"}))
        self.assertTrue(is_err, text)
        text, is_err = asyncio.run(call(token, "acc_status"))
        self.assertTrue(is_err, text)
        self.assertIn("insufficient_scope", text)

        grants = json.loads(self.run_acc("oauth", "grants", "--format", "json"))
        g = [x for x in grants if x["id"] == out["grant_id"]][0]
        self.assertEqual(g["agent_id"], "doubao-cloud")
        self.assertEqual(g["client_id"], "connector:doubao-cloud")
        self.assertEqual(g["status"], "active")
        conn = acc_oauth.kernel.connect()
        try:
            ag = conn.execute("SELECT * FROM agents WHERE id='doubao-cloud'").fetchone()
            self.assertEqual(ag["role"], "coordinator")
            doubao = conn.execute("SELECT * FROM agents WHERE id='doubao'").fetchone()
            self.assertEqual(doubao["role"], "reviewer")
        finally:
            conn.close()

        # 重签即轮换：旧 token 立即失效，新 token 可用
        out2 = json.loads(self.run_acc(
            "oauth", "connector-token", "--agent", "doubao-cloud", "--work", "W-1",
            "--scope", "work:read", "--public-url", self.base, "--format", "json",
        ))
        self.assertNotEqual(out2["grant_id"], out["grant_id"])
        self.assertNotEqual(out2["token"], token)
        status, _h, _b = self.http("POST", f"{self.base}/mcp", data=b"{}",
                                   headers={"Content-Type": "application/json"}, token=token)
        self.assertEqual(status, 401)
        text, is_err = asyncio.run(call(out2["token"], "acc_work_list"))
        self.assertFalse(is_err, text)

        # CLI 撤销 Grant 后 token 立即失效
        self.run_acc("oauth", "revoke", "--grant", out2["grant_id"], "--reason", "test connector revoke")
        status, _h, _b = self.http("POST", f"{self.base}/mcp", data=b"{}",
                                   headers={"Content-Type": "application/json"}, token=out2["token"])
        self.assertEqual(status, 401)

        # 审计/事件可追溯且不落明文 token
        conn = acc_oauth.kernel.connect()
        try:
            audit = conn.execute("SELECT * FROM remote_audit ORDER BY id").fetchall()
            tools = [r["tool"] for r in audit]
            self.assertIn("oauth.connector_token_issued", tools)
            self.assertIn("acc_work_list", tools)
            self.assertTrue(any(r["allowed"] == 0 for r in audit))
            events = conn.execute("SELECT * FROM events ORDER BY rowid").fetchall()
            dump = json.dumps([dict(r) for r in audit] + [dict(r) for r in events], ensure_ascii=False)
            self.assertNotIn(token, dump)
            self.assertNotIn(out2["token"], dump)
        finally:
            conn.close()

    def test_oauth_reply_maps_to_custom_coordinator_agent(self):
        self.seed()
        verifier, consent_url, _state = self.authorize(
            client_id=self.cimd.client_id, scope="work:read"
        )
        code = self.consent_code(consent_url)
        # 已存在的本地 doubao 是 reviewer，不能被覆盖成 coordinator
        self.run_acc("oauth", "reply", "--code", code, "--reply", "批准", "--work", "W-1",
                     "--agent", "doubao", expect=1)
        self.run_acc("oauth", "reply", "--code", code, "--reply", "批准", "--work", "W-1",
                     "--agent", "doubao-cloud")
        st = self.consent_status(consent_url)
        self.assertEqual(st["status"], "approved", st)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(st["redirect_url"]).query)
        status, tok = self.token_request(q["code"][0], verifier, self.cimd.client_id)
        self.assertEqual(status, 200, tok)
        conn = acc_oauth.kernel.connect()
        try:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (self.cimd.client_id,)).fetchone()
            self.assertEqual(row["agent_id"], "doubao-cloud")
            doubao = conn.execute("SELECT * FROM agents WHERE id='doubao'").fetchone()
            self.assertEqual(doubao["role"], "reviewer")
        finally:
            conn.close()

        async def call():
            async with Client(f"{self.base}/mcp", auth=BearerAuth(tok["access_token"])) as c:
                r = await c.call_tool("acc_work_list", {})
                return "\n".join(getattr(x, "text", "") for x in r.content), bool(r.is_error)

        text, is_err = asyncio.run(call())
        self.assertFalse(is_err, text)
        self.assertIn("W-1", text)

    def test_public_host_transport_security(self):
        self.seed()
        public_base = "https://acc-test.example.com"
        out = json.loads(self.run_acc(
            "oauth", "connector-token", "--agent", "doubao-cloud", "--work", "W-1",
            "--public-url", public_base, "--format", "json",
        ))
        app2, _ = acc_mcp_http.build_app(public_base)
        port2 = _free_port()
        server2 = ServerThread(app2, port2)
        server2.start()
        try:
            def request_with_host(host: str, token: str | None = None) -> int:
                conn = http.client.HTTPConnection("127.0.0.1", port2, timeout=5)
                headers = {"Host": host, "Content-Type": "application/json",
                           "Accept": "application/json, text/event-stream"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                conn.request("POST", "/mcp", body=b"{}", headers=headers)
                r = conn.getresponse()
                r.read()
                conn.close()
                return r.status

            # 公网 Host 放行（携带绑定该 public_url 的 token，认证通过后进入工具/协议处理）
            self.assertNotIn(request_with_host("acc-test.example.com", out["token"]), (401, 421))
            self.assertNotIn(request_with_host("acc-test.example.com:443", out["token"]), (401, 421))
            # 未授权域名即使带合法 token 也被 Host 校验拒绝（421）
            self.assertEqual(request_with_host("evil.example.net", out["token"]), 421)
        finally:
            server2.stop()

    def test_cimd_security_and_invalid_metadata(self):
        # 默认（未放开 loopback）禁止 http/loopback/内网/保留地址
        old = os.environ.pop("ACC_OAUTH_ALLOW_LOOPBACK_CIMD", None)
        try:
            bad_urls = [
                self.cimd.client_id,
                "http://example.com/client.json",
                "https://127.0.0.1/client.json",
                "https://10.0.0.1/client.json",
                "https://169.254.169.254/latest/meta-data/",
                "https://user:pass@example.com/client.json",
                "https://example.com/client.json#frag",
            ]
            for url in bad_urls:
                with self.assertRaises(ValueError, msg=url):
                    acc_oauth._fetch_cimd_metadata(url)
        finally:
            if old is not None:
                os.environ["ACC_OAUTH_ALLOW_LOOPBACK_CIMD"] = old
        # 放开 loopback 测试：client_id 不一致、redirect_uri 非法、非 none 认证方式都拒绝
        self.cimd.set_metadata({
            "client_id": "http://127.0.0.1:1/other.json",
            "redirect_uris": [self.redirect_uri],
            "token_endpoint_auth_method": "none",
        })
        with self.assertRaises(ValueError):
            acc_oauth._fetch_cimd_metadata(self.cimd.client_id)
        self.cimd.set_metadata({
            "client_id": self.cimd.client_id,
            "redirect_uris": ["https://example.com/cb"],
            "token_endpoint_auth_method": "client_secret_post",
        })
        with self.assertRaises(ValueError):
            acc_oauth._fetch_cimd_metadata(self.cimd.client_id)
        self.cimd.set_metadata({
            "client_id": self.cimd.client_id,
            "redirect_uris": ["http://example.com/cb"],
            "token_endpoint_auth_method": "none",
        })
        with self.assertRaises(ValueError):
            acc_oauth._fetch_cimd_metadata(self.cimd.client_id)
        self.cimd.set_metadata({
            "client_id": self.cimd.client_id,
            "redirect_uris": [self.redirect_uri],
            "token_endpoint_auth_method": "none",
        })
        ok = acc_oauth._fetch_cimd_metadata(self.cimd.client_id)
        self.assertEqual(ok["client_id"], self.cimd.client_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)