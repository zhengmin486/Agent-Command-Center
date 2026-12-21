#!/usr/bin/env python3
"""ACC v0.10 本地 OAuth 2.1 授权服务（MCP Authorization）。

设计约束（对应 docs/DECISIONS.md DEC-033）：
- ACC 同时是 Authorization Server 与 Resource Server；协议端点复用官方 MCP SDK，
  本模块只实现 provider、CIMD/DCR 客户端校验、一次性配对码 + 当前聊天批准、
  不透明 token 存储/轮换/撤销与 scope/work allowlist。
- 不透明 access/refresh token 只存 sha256 哈希；不存明文 token。
- 外部协调者映射到预置的 coordinator Agent（如 chatgpt / doubao-cloud）；客户端注册不等于授权，
  必须经配对码在当前聊天里由用户明确回复「批准」后才产生 grant。
- CIMD 优先，DCR 仅作兼容兜底；CIMD 拉取严格 HTTPS（本地测试可显式放开 loopback）、
  禁止内网/保留地址、禁止重定向并限制响应体与超时。
- 只支持自定义 Authorization 头的宿主（如豆包工作自定义连接器）可使用本机签发的可撤销
  connector token；它同样绑定独立 coordinator Agent、scope、Work allowlist 与审计。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import acc as kernel
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

DEFAULT_AGENT_ID = "chatgpt"
DEFAULT_AGENT_NAME = "ChatGPT"
COORDINATOR_PROFILES = {
    "chatgpt": ("ChatGPT", "ChatGPT", "External Coordinator Agent（OAuth 2.1 / remote MCP）"),
    "doubao": ("豆包", "Doubao", "External Coordinator Agent（豆包 / remote MCP）"),
    "doubao-cloud": ("豆包（云端）", "Doubao", "External Coordinator Agent（云端豆包 / remote MCP）"),
}
CONNECTOR_CLIENT_PREFIX = "connector:"
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")

READ_SCOPES = (
    "core:read",
    "agent:read",
    "session:read",
    "work:read",
    "handoff:read",
    "artifact:read",
)
ALLOWED_SCOPES = set(READ_SCOPES)

TOOL_SCOPES = {
    "acc_status": "core:read",
    "acc_agent_list": "agent:read",
    "acc_adapter_matrix": "core:read",
    "acc_session_list": "session:read",
    "acc_work_list": "work:read",
    "acc_work_show": "work:read",
    "acc_attempt_list": "work:read",
    "acc_attempt_show": "work:read",
    "acc_artifact_list": "artifact:read",
    "acc_artifact_show": "artifact:read",
    "acc_handoff_list": "handoff:read",
    "acc_handoff_show": "handoff:read",
}

PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CIMD_MAX_BYTES = 64 * 1024
CIMD_TIMEOUT_S = 5.0
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def _settings() -> dict:
    return {
        "access_ttl": _env_int("ACC_OAUTH_ACCESS_TTL_SECONDS", 900),
        "refresh_ttl": _env_int("ACC_OAUTH_REFRESH_TTL_SECONDS", 30 * 24 * 3600),
        "pair_ttl": _env_int("ACC_OAUTH_PAIR_TTL_SECONDS", 600),
        "code_ttl": _env_int("ACC_OAUTH_CODE_TTL_SECONDS", 300),
        "cimd_ttl": _env_int("ACC_OAUTH_CIMD_TTL_SECONDS", 3600),
        "allow_loopback_cimd": os.environ.get("ACC_OAUTH_ALLOW_LOOPBACK_CIMD") == "1",
    }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _expires_iso(seconds: int) -> str:
    return _iso(_utcnow() + timedelta(seconds=seconds))


def _iso_epoch(value: str) -> float:
    d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _expired(value: str | None) -> bool:
    return bool(value) and _iso_epoch(value) <= time.time()


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _new_secret(nbytes: int = 32) -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=")


def _ref(value: str) -> str:
    return _hash_secret(value)[:12]


def _normalize_pair_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def _make_pair_code() -> str:
    raw = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _pair_hash(code: str) -> str:
    return _hash_secret(_normalize_pair_code(code))


def audit(conn, actor: str, tool: str, *, client_id: str = "", grant_id: str = "",
          scope: str = "", work_id: str = "", allowed: int = 1, ok: int = 1, detail: Any = "") -> None:
    if isinstance(detail, (dict, list)):
        detail = json.dumps(detail, ensure_ascii=False)
    conn.execute(
        "INSERT INTO remote_audit(ts, actor, client_id, grant_id, tool, scope, work_id, allowed, ok, detail)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (kernel.now(), actor, client_id, grant_id, tool, scope, work_id, allowed, ok, str(detail)[:1000]),
    )


def _expire_auth_requests(conn) -> None:
    ts = kernel.now()
    conn.execute(
        "UPDATE oauth_auth_requests SET status='expired', pairing_code_hash=NULL, redirect_url=NULL"
        " WHERE status='pending' AND expires_at IS NOT NULL AND expires_at <= ?",
        (ts,),
    )
    # 批准/拒绝后 redirect_url 可能含短时授权码；超过授权码 TTL 即清理，避免长期落库。
    cutoff = _iso(_utcnow() - timedelta(seconds=_settings()["code_ttl"]))
    conn.execute(
        "UPDATE oauth_auth_requests SET redirect_url=NULL"
        " WHERE status IN ('approved','rejected') AND redirect_url IS NOT NULL AND decided_at IS NOT NULL"
        " AND decided_at <= ?",
        (cutoff,),
    )


def _client_scopes(row) -> list[str]:
    scopes = (row["scopes"] or "").split() if row else []
    return [s for s in scopes if s in ALLOWED_SCOPES]


def _client_redirect_uris(row) -> list[str]:
    try:
        return [str(x) for x in json.loads(row["redirect_uris"] or "[]")]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _client_grant_types(row) -> list[str]:
    try:
        return [str(x) for x in json.loads(row["grant_types"] or '["authorization_code","refresh_token"]')]
    except (TypeError, ValueError, json.JSONDecodeError):
        return ["authorization_code"]


def _client_model_from_row(row) -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=row["client_id"],
        client_name=row["client_name"],
        redirect_uris=_client_redirect_uris(row),
        token_endpoint_auth_method=row["token_endpoint_auth_method"] or "none",
        grant_types=_client_grant_types(row),
        response_types=["code"],
        scope=" ".join(_client_scopes(row)) or None,
        client_secret=row["client_secret"],
    )


def _build_redirect_url(redirect_uri: str, params: dict[str, Any]) -> str:
    parts = urllib.parse.urlsplit(redirect_uri)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    for key, value in params.items():
        if value is not None:
            query.append((key, str(value)))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
    )


# --------------------------------------------------------------------------- #
# CIMD（Client ID Metadata Document）与 DCR 校验
# --------------------------------------------------------------------------- #

def _is_loopback_host(host: str) -> bool:
    return (host or "").lower() in LOOPBACK_HOSTS


def _validate_redirect_uri(value: str) -> str:
    try:
        parts = urllib.parse.urlsplit(str(value))
    except ValueError as e:
        raise ValueError(f"redirect_uri 无效：{e}") from e
    if not parts.scheme or not parts.netloc or not parts.hostname:
        raise ValueError("redirect_uri 必须是绝对地址。")
    if parts.username or parts.password:
        raise ValueError("redirect_uri 不允许包含 userinfo。")
    if parts.fragment:
        raise ValueError("redirect_uri 不允许包含 fragment。")
    if parts.scheme == "https":
        return str(value)
    if parts.scheme == "http" and _is_loopback_host(parts.hostname):
        return str(value)
    raise ValueError("redirect_uri 必须是 HTTPS（或本机 loopback HTTP）。")


def _validate_cimd_url(client_id: str) -> None:
    if not isinstance(client_id, str) or not client_id.startswith(("https://", "http://")):
        raise ValueError("CIMD client_id 必须是 HTTPS URL。")
    parts = urllib.parse.urlsplit(client_id)
    if parts.username or parts.password or parts.fragment:
        raise ValueError("CIMD client_id 不允许 userinfo 或 fragment。")
    if not parts.hostname:
        raise ValueError("CIMD client_id 缺少主机名。")
    allow_loopback = _settings()["allow_loopback_cimd"]
    if parts.scheme == "http":
        if not (allow_loopback and _is_loopback_host(parts.hostname)):
            raise ValueError("CIMD client_id 必须是 HTTPS（仅测试模式允许 loopback HTTP）。")
    elif parts.scheme != "https":
        raise ValueError("CIMD client_id 必须是 HTTPS URL。")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as e:
        raise ValueError(f"CIMD client_id 端口无效：{e}") from e
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f"CIMD 主机无法解析：{parts.hostname}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if allow_loopback and _is_loopback_host(parts.hostname) and ip.is_loopback:
            continue
        if (not ip.is_global) or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError("CIMD 地址不允许指向内网、回环或保留地址。")


def _allowed_cimd_ip(ip: ipaddress._BaseAddress, loopback: bool) -> bool:
    if loopback and ip.is_loopback:
        return True
    return bool(
        ip.is_global and not ip.is_private and not ip.is_loopback and not ip.is_link_local
        and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified
    )


def _peer_ip_of(resp):
    """尽力从 urllib 响应取出实际连接的对端 IP，用于缓解 DNS rebinding 后的私网访问。"""
    try:
        sock = resp.fp.raw._sock  # type: ignore[attr-defined]
        return sock.getpeername()[0]
    except Exception:
        return None


def _fetch_cimd_metadata(client_id: str) -> dict:
    _validate_cimd_url(client_id)
    parts = urllib.parse.urlsplit(client_id)
    allow_loopback = _settings()["allow_loopback_cimd"] and _is_loopback_host(parts.hostname or "")
    req = urllib.request.Request(
        client_id,
        headers={"Accept": "application/json", "User-Agent": "acc-oauth/0.10"},
        method="GET",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(req, timeout=CIMD_TIMEOUT_S) as resp:
            peer = _peer_ip_of(resp)
            if peer:
                try:
                    ip = ipaddress.ip_address(str(peer).split("%", 1)[0])
                    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                        ip = ip.ipv4_mapped
                    if not _allowed_cimd_ip(ip, allow_loopback):
                        raise ValueError("CIMD 实际连接的对端地址落在内网/保留地址。")
                except ValueError:
                    raise
            if getattr(resp, "status", 200) != 200:
                raise ValueError(f"CIMD 元数据返回 HTTP {getattr(resp, 'status', '?')}")
            raw = resp.read(CIMD_MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ValueError(f"CIMD 元数据拉取失败：HTTP {e.code}") from e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ValueError(f"CIMD 元数据拉取失败：{e}") from e
    if len(raw) > CIMD_MAX_BYTES:
        raise ValueError("CIMD 元数据响应过大。")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"CIMD 元数据不是有效 JSON：{e}") from e
    if not isinstance(data, dict):
        raise ValueError("CIMD 元数据必须是 JSON 对象。")
    if data.get("client_id") != client_id:
        raise ValueError("CIMD 元数据的 client_id 与请求 URL 不一致。")

    redirect_uris = data.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris:
        raise ValueError("CIMD 元数据缺少 redirect_uris。")
    normalized_redirects = []
    for uri in redirect_uris:
        if not isinstance(uri, str):
            raise ValueError("CIMD redirect_uris 必须是字符串数组。")
        normalized_redirects.append(_validate_redirect_uri(uri))

    response_types = data.get("response_types", ["code"])
    if not isinstance(response_types, list) or "code" not in response_types or any(x != "code" for x in response_types):
        raise ValueError("CIMD response_types 只支持 code。")

    grant_types = data.get("grant_types", ["authorization_code", "refresh_token"])
    if not isinstance(grant_types, list) or "authorization_code" not in grant_types:
        raise ValueError("CIMD grant_types 必须包含 authorization_code。")
    supported_grants = [g for g in ("authorization_code", "refresh_token") if g in grant_types]
    if "authorization_code" not in supported_grants:
        raise ValueError("CIMD grant_types 不支持 authorization_code。")

    auth_method = data.get("token_endpoint_auth_method", "none")
    if auth_method != "none":
        raise ValueError("CIMD 公共客户端必须使用 token_endpoint_auth_method=none。")

    name = data.get("client_name")
    if name is not None and not isinstance(name, str):
        raise ValueError("CIMD client_name 必须是字符串。")
    return {
        "client_id": client_id,
        "client_name": (name or "")[:200],
        "redirect_uris": normalized_redirects,
        "token_endpoint_auth_method": "none",
        "grant_types": supported_grants,
        "response_types": ["code"],
        "scope": " ".join(READ_SCOPES),
    }


def _revoke_client_tokens_and_grants(conn, client_id: str, reason: str) -> None:
    ts = kernel.now()
    conn.execute(
        "UPDATE agent_grants SET status='revoked', revoked_at=?, revoked_reason=? WHERE client_id=? AND status='active'",
        (ts, reason, client_id),
    )
    conn.execute(
        "UPDATE oauth_tokens SET revoked_at=? WHERE client_id=? AND revoked_at IS NULL",
        (ts, client_id),
    )


# --------------------------------------------------------------------------- #
# Provider（MCP SDK OAuth 2.1 Authorization Server + Resource Server）
# --------------------------------------------------------------------------- #

class AccAuthorizationCode(AuthorizationCode):
    grant_id: str
    agent_id: str
    request_id: str | None = None


class AccRefreshToken(RefreshToken):
    grant_id: str
    agent_id: str


class AccOAuthProvider(OAuthAuthorizationServerProvider[AccAuthorizationCode, AccRefreshToken, AccessToken]):
    def __init__(self, public_url: str, *, dcr_enabled: bool = True):
        self.public_url = public_url.rstrip("/")
        self.resource = self.public_url + "/mcp"
        self.dcr_enabled = dcr_enabled

    # ---- 客户端加载：CIMD 优先，DCR 兜底 --------------------------------- #

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id.startswith(("https://", "http://")):
            return await self._get_cimd_client(client_id)
        return self._get_dcr_client(client_id)

    async def _get_cimd_client(self, client_id: str) -> OAuthClientInformationFull | None:
        conn = kernel.connect()
        try:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
            if row is not None and row["status"] == "revoked":
                return None
            cfg = _settings()
            fresh = False
            if row is not None and row["metadata"] and row["metadata_fetched_at"]:
                age = time.time() - _iso_epoch(row["metadata_fetched_at"])
                fresh = age < cfg["cimd_ttl"]
            if not fresh:
                try:
                    meta = await asyncio.to_thread(_fetch_cimd_metadata, client_id)
                except ValueError as e:
                    audit(conn, "oauth", "cimd.fetch", client_id=client_id, allowed=0, ok=0, detail=str(e))
                    conn.commit()
                    return None
                self._save_cimd_client(conn, meta)
                row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
            if row is None or row["status"] == "revoked":
                return None
            return _client_model_from_row(row)
        finally:
            conn.close()

    def _save_cimd_client(self, conn, meta: dict) -> None:
        ts = kernel.now()
        existing = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (meta["client_id"],)).fetchone()
        redirects_json = json.dumps(meta["redirect_uris"], ensure_ascii=False)
        grants_json = json.dumps(meta["grant_types"], ensure_ascii=False)
        snapshot = json.dumps(meta, ensure_ascii=False)
        if existing is None:
            conn.execute(
                "INSERT INTO oauth_clients(client_id, client_type, client_name, metadata, redirect_uris,"
                " token_endpoint_auth_method, grant_types, scopes, status, metadata_fetched_at, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (meta["client_id"], "cimd", meta["client_name"], snapshot, redirects_json,
                 "none", grants_json, " ".join(READ_SCOPES), "pending", ts, ts),
            )
            kernel.log(conn, "oauth.client_seen", "oauth", payload={"client_id": meta["client_id"], "client_type": "cimd"})
        else:
            changed = _client_redirect_uris(existing) != meta["redirect_uris"]
            if changed and existing["status"] == "approved":
                _revoke_client_tokens_and_grants(conn, existing["client_id"], "CIMD redirect_uris changed")
                conn.execute(
                    "UPDATE oauth_clients SET client_name=?, metadata=?, redirect_uris=?, grant_types=?,"
                    " status='pending', agent_id=NULL, approved_at=NULL, metadata_fetched_at=? WHERE client_id=?",
                    (meta["client_name"], snapshot, redirects_json, grants_json, ts, meta["client_id"]),
                )
                kernel.log(conn, "oauth.client_metadata_changed", "oauth",
                           payload={"client_id": existing["client_id"], "reapproval_required": True})
            else:
                conn.execute(
                    "UPDATE oauth_clients SET client_name=?, metadata=?, redirect_uris=?, grant_types=?,"
                    " metadata_fetched_at=? WHERE client_id=?",
                    (meta["client_name"], snapshot, redirects_json, grants_json, ts, meta["client_id"]),
                )
        conn.commit()

    def _get_dcr_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if not self.dcr_enabled:
            return None
        conn = kernel.connect()
        try:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=? AND client_type='dcr'", (client_id,)).fetchone()
            if row is None or row["status"] == "revoked":
                return None
            return _client_model_from_row(row)
        finally:
            conn.close()

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not self.dcr_enabled:
            raise RegistrationError("invalid_client_metadata", "Dynamic Client Registration is disabled.")
        redirects = [str(u) for u in (client_info.redirect_uris or [])]
        if not redirects:
            raise RegistrationError("invalid_redirect_uri", "redirect_uris is required.")
        try:
            redirects = [_validate_redirect_uri(u) for u in redirects]
        except ValueError as e:
            raise RegistrationError("invalid_redirect_uri", str(e)) from e
        auth_method = client_info.token_endpoint_auth_method or "none"
        if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
            raise RegistrationError("invalid_client_metadata", f"Unsupported token_endpoint_auth_method: {auth_method}")
        grants = [g for g in (client_info.grant_types or []) if g in ("authorization_code", "refresh_token")]
        if "authorization_code" not in grants:
            raise RegistrationError("invalid_client_metadata", "grant_types must include authorization_code.")
        scopes = [s for s in (client_info.scope or " ".join(READ_SCOPES)).split() if s in ALLOWED_SCOPES]
        if not scopes:
            scopes = list(READ_SCOPES)
        conn = kernel.connect()
        try:
            now = kernel.now()
            snapshot = client_info.model_dump(mode="json", exclude_none=True)
            snapshot.pop("client_secret", None)
            conn.execute(
                "INSERT INTO oauth_clients(client_id, client_type, client_name, metadata, redirect_uris,"
                " client_secret, token_endpoint_auth_method, grant_types, scopes, status, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (client_info.client_id, "dcr", client_info.client_name or "", json.dumps(snapshot, ensure_ascii=False),
                 json.dumps(redirects, ensure_ascii=False), client_info.client_secret, auth_method,
                 json.dumps(grants, ensure_ascii=False), " ".join(scopes), "pending", now),
            )
            audit(conn, "oauth", "dcr.register", client_id=client_info.client_id, detail={
                "redirect_uris": redirects, "token_endpoint_auth_method": auth_method, "status": "pending",
            })
            kernel.log(conn, "oauth.client_registered", "oauth",
                       payload={"client_id": client_info.client_id, "client_type": "dcr", "status": "pending"})
            conn.commit()
        finally:
            conn.close()

    # ---- 授权请求与用户同意 ---------------------------------------------- #

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        conn = kernel.connect()
        try:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client.client_id,)).fetchone()
            if row is None or row["status"] == "revoked":
                raise AuthorizeError("unauthorized_client", "Client is not registered or has been revoked.")
            resource = str(params.resource).rstrip("/") if params.resource else self.resource
            if resource != self.resource:
                raise AuthorizeError("invalid_target", "resource does not identify this ACC MCP server.")
            scopes = list(params.scopes) if params.scopes else list(READ_SCOPES)
            scopes = list(dict.fromkeys(scopes))
            if any(s not in ALLOWED_SCOPES for s in scopes):
                raise AuthorizeError("invalid_scope", "Requested scope is not supported for this coordinator.")
            if not scopes:
                scopes = list(READ_SCOPES)
            cfg = _settings()
            request_id = _new_secret(32)
            expires_at = _expires_iso(cfg["pair_ttl"])
            conn.execute(
                "INSERT INTO oauth_auth_requests(id, pairing_code_hash, client_id, redirect_uri,"
                " redirect_uri_explicit, code_challenge, state, scopes, resource, issuer, status, expires_at, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (request_id, None, client.client_id, str(params.redirect_uri),
                 int(params.redirect_uri_provided_explicitly), params.code_challenge, params.state,
                 " ".join(scopes), self.resource, self.public_url, "pending", expires_at, kernel.now()),
            )
            kernel.log(conn, "oauth.requested", "oauth", payload={
                "request_ref": _ref(request_id), "client_id": client.client_id,
                "scopes": scopes, "resource": self.resource,
            })
            conn.commit()
            return f"{self.public_url}/oauth/consent/{request_id}"
        finally:
            conn.close()

    # ---- 授权码 ----------------------------------------------------------- #

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AccAuthorizationCode | None:
        conn = kernel.connect()
        try:
            code_hash = _hash_secret(authorization_code)
            row = conn.execute("SELECT * FROM oauth_codes WHERE code_hash=?", (code_hash,)).fetchone()
            if row is None or row["used_at"] or row["client_id"] != client.client_id:
                return None
            if _expired(row["expires_at"]):
                return None
            return AccAuthorizationCode(
                code=code_hash,
                scopes=(row["scopes"] or "").split(),
                expires_at=_iso_epoch(row["expires_at"]),
                client_id=row["client_id"],
                code_challenge=row["code_challenge"],
                redirect_uri=AnyUrl(row["redirect_uri"]),
                redirect_uri_provided_explicitly=bool(row["redirect_uri_explicit"]),
                resource=row["resource"],
                subject=row["subject"],
                grant_id=row["grant_id"],
                agent_id=row["agent_id"],
                request_id=row["request_id"],
            )
        finally:
            conn.close()

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AccAuthorizationCode) -> OAuthToken:
        conn = kernel.connect()
        try:
            cur = conn.execute(
                "UPDATE oauth_codes SET used_at=? WHERE code_hash=? AND used_at IS NULL",
                (kernel.now(), authorization_code.code),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise TokenError("invalid_grant", "authorization code has already been used")
            if authorization_code.request_id:
                conn.execute(
                    "UPDATE oauth_auth_requests SET redirect_url=NULL, consumed_at=COALESCE(consumed_at, ?)"
                    " WHERE id=?",
                    (kernel.now(), authorization_code.request_id),
                )
            grant = self._active_grant(conn, authorization_code.grant_id)
            if grant is None:
                conn.rollback()
                raise TokenError("invalid_grant", "grant is revoked or expired")
            client_row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client.client_id,)).fetchone()
            if (client_row is None or client_row["status"] != "approved"
                    or client_row["agent_id"] != authorization_code.agent_id):
                conn.rollback()
                raise TokenError("unauthorized_client", "client is not approved")
            token = self._issue_tokens(
                conn, client.client_id, authorization_code.grant_id, authorization_code.agent_id,
                authorization_code.scopes, authorization_code.resource or self.resource,
                authorization_code.subject,
                include_refresh="refresh_token" in _client_grant_types(client_row),
            )
            kernel.log(conn, "oauth.token_issued", "oauth", agent_id=authorization_code.agent_id, payload={
                "client_id": client.client_id, "grant_id": authorization_code.grant_id,
                "scopes": authorization_code.scopes, "grant": "authorization_code",
            })
            conn.commit()
            return token
        finally:
            conn.close()

    # ---- Refresh / Access token ------------------------------------------ #

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> AccRefreshToken | None:
        conn = kernel.connect()
        try:
            token_hash = _hash_secret(refresh_token)
            row = conn.execute("SELECT * FROM oauth_tokens WHERE token_hash=? AND token_type='refresh'", (token_hash,)).fetchone()
            if row is None or row["client_id"] != client.client_id:
                return None
            if row["revoked_at"]:
                if row["replaced_by_hash"]:
                    # 已轮换的 refresh token 被重放：撤销整个 grant 家族。
                    conn.execute(
                        "UPDATE oauth_tokens SET revoked_at=? WHERE grant_id=? AND revoked_at IS NULL",
                        (kernel.now(), row["grant_id"]),
                    )
                    audit(conn, row["agent_id"], "oauth.refresh_reuse", client_id=row["client_id"],
                          grant_id=row["grant_id"], allowed=1, ok=0, detail="refresh token reuse detected")
                    conn.commit()
                return None
            if _expired(row["expires_at"]):
                return None
            if self._active_grant(conn, row["grant_id"]) is None:
                return None
            return AccRefreshToken(
                token=row["token_hash"],
                client_id=row["client_id"],
                scopes=(row["scopes"] or "").split(),
                expires_at=int(_iso_epoch(row["expires_at"])),
                resource=row["resource"],
                subject=row["subject"],
                grant_id=row["grant_id"],
                agent_id=row["agent_id"],
            )
        finally:
            conn.close()

    async def exchange_refresh_token(self, client: OAuthClientInformationFull,
                                     refresh_token: AccRefreshToken, scopes: list[str]) -> OAuthToken:
        conn = kernel.connect()
        try:
            if self._active_grant(conn, refresh_token.grant_id) is None:
                raise TokenError("invalid_grant", "grant is revoked or expired")
            allowed = set((refresh_token.scopes or []))
            if any(s not in allowed for s in scopes):
                raise TokenError("invalid_scope", "requested scope exceeds the refresh token scope")
            cur = conn.execute(
                "UPDATE oauth_tokens SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (kernel.now(), refresh_token.token),
            )
            if cur.rowcount != 1:
                conn.execute(
                    "UPDATE oauth_tokens SET revoked_at=? WHERE grant_id=? AND revoked_at IS NULL",
                    (kernel.now(), refresh_token.grant_id),
                )
                conn.commit()
                raise TokenError("invalid_grant", "refresh token has already been rotated")
            client_row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client.client_id,)).fetchone()
            if client_row is None or client_row["status"] != "approved":
                conn.rollback()
                raise TokenError("unauthorized_client", "client is not approved")
            token = self._issue_tokens(
                conn, client.client_id, refresh_token.grant_id, refresh_token.agent_id,
                scopes, refresh_token.resource or self.resource, refresh_token.subject,
                include_refresh=True,
                previous_refresh_hash=refresh_token.token,
            )
            kernel.log(conn, "oauth.token_refreshed", "oauth", agent_id=refresh_token.agent_id, payload={
                "client_id": client.client_id, "grant_id": refresh_token.grant_id, "scopes": scopes,
            })
            conn.commit()
            return token
        finally:
            conn.close()

    async def load_access_token(self, token: str) -> AccessToken | None:
        conn = kernel.connect()
        try:
            token_hash = _hash_secret(token)
            row = conn.execute("SELECT * FROM oauth_tokens WHERE token_hash=? AND token_type='access'", (token_hash,)).fetchone()
            if row is None or row["revoked_at"] or _expired(row["expires_at"]):
                return None
            grant = self._active_grant(conn, row["grant_id"])
            if grant is None:
                return None
            client_row = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (row["client_id"],)).fetchone()
            if client_row is None or client_row["status"] != "approved":
                return None
            agent_row = conn.execute("SELECT role FROM agents WHERE id=?", (row["agent_id"],)).fetchone()
            if agent_row is None or agent_row["role"] != "coordinator":
                return None
            try:
                allowed_works = json.loads(grant["allowed_work_ids"] or "[]")
            except json.JSONDecodeError:
                allowed_works = []
            return AccessToken(
                token=token_hash,
                client_id=row["client_id"],
                scopes=(row["scopes"] or "").split(),
                expires_at=int(_iso_epoch(row["expires_at"])),
                resource=row["resource"],
                subject=row["subject"],
                claims={
                    "agent_id": row["agent_id"],
                    "grant_id": row["grant_id"],
                    "allowed_work_ids": [str(x) for x in allowed_works],
                    "client_type": client_row["client_type"],
                },
            )
        finally:
            conn.close()

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        conn = kernel.connect()
        try:
            token_hash = token.token if isinstance(token, AccessToken) else token.token
            # AccessToken.token / RefreshToken.token 在本 provider 中都保存的是数据库哈希。
            row = conn.execute("SELECT * FROM oauth_tokens WHERE token_hash=?", (token_hash,)).fetchone()
            if row is None:
                return
            conn.execute(
                "UPDATE oauth_tokens SET revoked_at=? WHERE grant_id=? AND revoked_at IS NULL",
                (kernel.now(), row["grant_id"]),
            )
            audit(conn, row["agent_id"], "oauth.revoke", client_id=row["client_id"],
                  grant_id=row["grant_id"], allowed=1, ok=1, detail="token revoked")
            kernel.log(conn, "oauth.token_revoked", "oauth", agent_id=row["agent_id"], payload={
                "client_id": row["client_id"], "grant_id": row["grant_id"],
            })
            conn.commit()
        finally:
            conn.close()

    # ---- 内部辅助 --------------------------------------------------------- #

    def _active_grant(self, conn, grant_id: str | None):
        if not grant_id:
            return None
        row = conn.execute("SELECT * FROM agent_grants WHERE id=?", (grant_id,)).fetchone()
        if row is None or row["status"] != "active":
            return None
        if row["expires_at"] and _expired(row["expires_at"]):
            conn.execute("UPDATE agent_grants SET status='expired' WHERE id=?", (grant_id,))
            return None
        return row

    def _issue_tokens(self, conn, client_id: str, grant_id: str, agent_id: str, scopes: list[str],
                      resource: str, subject: str | None, *, include_refresh: bool,
                      previous_refresh_hash: str | None = None) -> OAuthToken:
        cfg = _settings()
        now = kernel.now()
        access = _new_secret(32)
        access_hash = _hash_secret(access)
        access_exp = _expires_iso(cfg["access_ttl"])
        conn.execute(
            "INSERT INTO oauth_tokens(token_hash, token_type, client_id, grant_id, agent_id, scopes,"
            " resource, subject, expires_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (access_hash, "access", client_id, grant_id, agent_id, " ".join(scopes), resource, subject, access_exp, now),
        )
        refresh_plain = None
        if include_refresh:
            refresh_plain = _new_secret(32)
            refresh_hash = _hash_secret(refresh_plain)
            refresh_exp = _expires_iso(cfg["refresh_ttl"])
            conn.execute(
                "INSERT INTO oauth_tokens(token_hash, token_type, client_id, grant_id, agent_id, scopes,"
                " resource, subject, expires_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (refresh_hash, "refresh", client_id, grant_id, agent_id, " ".join(scopes), resource, subject, refresh_exp, now),
            )
            if previous_refresh_hash:
                conn.execute(
                    "UPDATE oauth_tokens SET replaced_by_hash=? WHERE token_hash=?",
                    (refresh_hash, previous_refresh_hash),
                )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=cfg["access_ttl"],
            scope=" ".join(scopes),
            refresh_token=refresh_plain,
        )


# --------------------------------------------------------------------------- #
# 配对码 / 当前聊天批准 CLI 与浏览器授权页
# --------------------------------------------------------------------------- #

def pending_summary(code: str) -> dict:
    conn = kernel.connect()
    try:
        _expire_auth_requests(conn)
        conn.commit()
        row = conn.execute(
            "SELECT * FROM oauth_auth_requests WHERE pairing_code_hash=?", (_pair_hash(code),)
        ).fetchone()
        if row is None:
            raise ValueError("配对码无效或已使用；请刷新浏览器授权页获取新的配对码。")
        if row["status"] != "pending":
            raise ValueError(f"该 OAuth 请求当前状态为 {row['status']}，不能再批准。")
        client = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (row["client_id"],)).fetchone()
        audit(conn, "chat", "oauth.pending", client_id=row["client_id"], scope=row["scopes"] or "",
              allowed=1, ok=1, detail={"request_ref": _ref(row["id"])})
        conn.commit()
        return {
            "request_ref": _ref(row["id"]),
            "client_id": row["client_id"],
            "client_name": client["client_name"] if client else "",
            "client_type": client["client_type"] if client else "",
            "redirect_uri": row["redirect_uri"],
            "scopes": (row["scopes"] or "").split(),
            "resource": row["resource"],
            "expires_at": row["expires_at"],
        }
    finally:
        conn.close()


def _ensure_coordinator_agent(conn, agent_id: str = DEFAULT_AGENT_ID) -> None:
    agent_id = (agent_id or "").strip()
    if not AGENT_ID_RE.match(agent_id):
        raise ValueError("Agent id 需为 2–32 位小写字母、数字、短横线或下划线（例如 doubao-cloud）。")
    name, product, note = COORDINATOR_PROFILES.get(
        agent_id, (agent_id, "", "External Coordinator Agent（remote MCP）")
    )
    ag = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
    if ag is None:
        conn.execute(
            "INSERT INTO agents(id, name, product, plan, managed_by, formats, role, capabilities, note, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (agent_id, name, product, "free", "user", "mcp",
             "coordinator", "unknown", note, kernel.now()),
        )
        kernel.log(conn, "agent.registered", "user", agent_id=agent_id, payload={
            "name": name, "formats": "mcp", "role": "coordinator",
            "capabilities": "unknown", "capabilities_source": "declared", "managed_by": "user",
            "via": "oauth.approval",
        })
    elif ag["role"] != "coordinator":
        raise ValueError(
            f"Agent {agent_id} 已存在但 role={ag['role']}；OAuth 协调者要求 role=coordinator，拒绝覆盖既有权限。"
            "请换一个独立 Agent id（如 doubao-cloud），不要覆盖既有豆包/执行者身份。"
        )


def record_chat_reply(code: str, reply: str, *, allowed_work_ids: list[str] | None = None,
                      agent_id: str = DEFAULT_AGENT_ID) -> dict:
    try:
        decision = kernel._parse_chat_reply(reply)
    except ValueError as e:
        raise ValueError(str(e)) from e
    raw = (reply or "").strip()
    conn = kernel.connect()
    try:
        _expire_auth_requests(conn)
        conn.commit()
        row = conn.execute(
            "SELECT * FROM oauth_auth_requests WHERE pairing_code_hash=?", (_pair_hash(code),)
        ).fetchone()
        if row is None:
            raise ValueError("配对码无效或已使用；请刷新浏览器授权页获取新的配对码。")
        if row["status"] != "pending":
            raise ValueError(f"该 OAuth 请求当前状态为 {row['status']}，不能再处理。")
        if _expired(row["expires_at"]):
            conn.execute("UPDATE oauth_auth_requests SET status='expired', pairing_code_hash=NULL WHERE id=?", (row["id"],))
            conn.commit()
            raise ValueError("该 OAuth 请求已过期；请回到客户端重新发起连接。")
        client = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (row["client_id"],)).fetchone()
        if client is None or client["status"] == "revoked":
            raise ValueError("该 OAuth 客户端已撤销，不能授权。")
        scopes = [s for s in (row["scopes"] or "").split() if s in ALLOWED_SCOPES]
        if not scopes:
            raise ValueError("OAuth 请求未包含任何允许的只读 scope。")
        now = kernel.now()
        summary = {
            "request_ref": _ref(row["id"]),
            "client_id": row["client_id"],
            "client_name": client["client_name"] or "",
            "client_type": client["client_type"],
            "redirect_uri": row["redirect_uri"],
            "scopes": scopes,
            "resource": row["resource"],
        }

        if decision == "reject":
            redirect_url = _build_redirect_url(row["redirect_uri"], {
                "error": "access_denied",
                "error_description": "user denied authorization",
                "state": row["state"],
                "iss": row["issuer"],
            })
            cur = conn.execute(
                "UPDATE oauth_auth_requests SET status='rejected', decision_reply=?, decided_at=?,"
                " decided_by='user', pairing_code_hash=NULL, redirect_url=? WHERE id=? AND status='pending'",
                (raw[:400], now, redirect_url, row["id"]),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ValueError("该 OAuth 请求已被处理。")
            consent_id = kernel.next_id(conn, "oauth_consents", "C")
            conn.execute(
                "INSERT INTO oauth_consents(id, request_id, client_id, agent_id, scopes, allowed_work_ids,"
                " decision, decided_by, via, reply_text, summary, decided_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (consent_id, _ref(row["id"]), row["client_id"], None, " ".join(scopes), "[]", "rejected",
                 "user", "chat", raw[:400], json.dumps(summary, ensure_ascii=False), now),
            )
            kernel.log(conn, "oauth.rejected", "user", payload={
                "request_ref": _ref(row["id"]), "client_id": row["client_id"], "via": "chat",
            })
            audit(conn, "user", "oauth.reply", client_id=row["client_id"], scope=" ".join(scopes),
                  allowed=1, ok=1, detail={"decision": "rejected", "request_ref": _ref(row["id"])})
            conn.commit()
            return {
                "status": "rejected", "client_id": row["client_id"], "agent_id": None, "grant_id": None,
                "scopes": scopes, "allowed_work_ids": [], "decided_by": "user", "via": "chat",
                "reply_text": raw, "request_ref": _ref(row["id"]),
            }

        works: list[str] = []
        for wid in (allowed_work_ids or []):
            wid = str(wid).strip()
            if not wid:
                continue
            if wid not in works:
                works.append(wid)
        for wid in works:
            if conn.execute("SELECT 1 FROM work_items WHERE id=?", (wid,)).fetchone() is None:
                raise ValueError(f"允许的工作项不存在：{wid}")
        _ensure_coordinator_agent(conn, agent_id)
        grant_id = kernel.next_id(conn, "agent_grants", "G")
        conn.execute(
            "INSERT INTO agent_grants(id, agent_id, client_id, scopes, allowed_work_ids, status,"
            " created_at, approved_by, approved_via) VALUES (?,?,?,?,?,?,?,?,?)",
            (grant_id, agent_id, row["client_id"], " ".join(scopes),
             json.dumps(works, ensure_ascii=False), "active", now, "user", "chat"),
        )
        conn.execute(
            "UPDATE oauth_clients SET status='approved', agent_id=?, approved_at=?, revoked_at=NULL"
            " WHERE client_id=?",
            (agent_id, now, row["client_id"]),
        )
        cfg = _settings()
        auth_code = _new_secret(32)
        code_hash = _hash_secret(auth_code)
        code_exp = _expires_iso(cfg["code_ttl"])
        conn.execute(
            "INSERT INTO oauth_codes(code_hash, request_id, client_id, grant_id, agent_id, scopes, code_challenge,"
            " redirect_uri, redirect_uri_explicit, resource, subject, expires_at, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code_hash, row["id"], row["client_id"], grant_id, agent_id, " ".join(scopes), row["code_challenge"],
             row["redirect_uri"], row["redirect_uri_explicit"], row["resource"], f"agent:{agent_id}",
             code_exp, now),
        )
        redirect_url = _build_redirect_url(row["redirect_uri"], {
            "code": auth_code, "state": row["state"], "iss": row["issuer"],
        })
        cur = conn.execute(
            "UPDATE oauth_auth_requests SET status='approved', decision_reply=?, decided_at=?,"
            " decided_by='user', pairing_code_hash=NULL, grant_id=?, redirect_url=?"
            " WHERE id=? AND status='pending'",
            (raw[:400], now, grant_id, redirect_url, row["id"]),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise ValueError("该 OAuth 请求已被处理。")
        consent_id = kernel.next_id(conn, "oauth_consents", "C")
        conn.execute(
            "INSERT INTO oauth_consents(id, request_id, grant_id, client_id, agent_id, scopes,"
            " allowed_work_ids, decision, decided_by, via, reply_text, summary, decided_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (consent_id, _ref(row["id"]), grant_id, row["client_id"], agent_id, " ".join(scopes),
             json.dumps(works, ensure_ascii=False), "approved", "user", "chat", raw[:400],
             json.dumps(summary, ensure_ascii=False), now),
        )
        kernel.log(conn, "oauth.approved", "user", agent_id=agent_id, payload={
            "request_ref": _ref(row["id"]), "client_id": row["client_id"], "grant_id": grant_id,
            "scopes": scopes, "allowed_work_ids": works, "via": "chat",
        })
        kernel.log(conn, "grant.created", "user", agent_id=agent_id, payload={
            "grant_id": grant_id, "client_id": row["client_id"], "scopes": scopes,
            "allowed_work_ids": works, "via": "chat", "approved_by": "user",
        })
        audit(conn, "user", "oauth.reply", client_id=row["client_id"], grant_id=grant_id,
              scope=" ".join(scopes), work_id=",".join(works), allowed=1, ok=1,
              detail={"decision": "approved", "request_ref": _ref(row["id"])})
        conn.commit()
        return {
            "status": "approved", "client_id": row["client_id"], "agent_id": agent_id,
            "grant_id": grant_id, "scopes": scopes, "allowed_work_ids": works,
            "decided_by": "user", "via": "chat", "reply_text": raw, "request_ref": _ref(row["id"]),
        }
    finally:
        conn.close()


def list_grants() -> list[dict]:
    conn = kernel.connect()
    try:
        rows = conn.execute("SELECT * FROM agent_grants ORDER BY created_at, id").fetchall()
        out = []
        for r in rows:
            try:
                works = json.loads(r["allowed_work_ids"] or "[]")
            except json.JSONDecodeError:
                works = []
            out.append({
                "id": r["id"], "status": r["status"], "agent_id": r["agent_id"], "client_id": r["client_id"],
                "scopes": r["scopes"] or "", "allowed_work_ids": works, "expires_at": r["expires_at"],
                "created_at": r["created_at"], "revoked_at": r["revoked_at"], "revoked_reason": r["revoked_reason"],
            })
        return out
    finally:
        conn.close()


def revoke_grant(grant_id: str, reason: str = "") -> dict:
    conn = kernel.connect()
    try:
        row = conn.execute("SELECT * FROM agent_grants WHERE id=?", (grant_id,)).fetchone()
        if row is None:
            raise ValueError(f"Grant 不存在：{grant_id}")
        ts = kernel.now()
        conn.execute(
            "UPDATE agent_grants SET status='revoked', revoked_at=?, revoked_reason=? WHERE id=?",
            (ts, reason or "revoked by user", grant_id),
        )
        cur = conn.execute(
            "UPDATE oauth_tokens SET revoked_at=? WHERE grant_id=? AND revoked_at IS NULL", (ts, grant_id)
        )
        kernel.log(conn, "grant.revoked", "user", agent_id=row["agent_id"], payload={
            "grant_id": grant_id, "client_id": row["client_id"], "reason": reason, "revoked_tokens": cur.rowcount,
        })
        audit(conn, "user", "oauth.revoke", client_id=row["client_id"] or "", grant_id=grant_id,
              allowed=1, ok=1, detail={"reason": reason})
        conn.commit()
        return {"grant_id": grant_id, "revoked_tokens": cur.rowcount, "reason": reason}
    finally:
        conn.close()


def issue_connector_token(agent_id: str = "doubao-cloud", *, allowed_work_ids: list[str] | None = None,
                          scopes: list[str] | None = None, ttl_days: int = 30,
                          public_url: str | None = None, note: str = "") -> dict:
    """为只支持自定义 Authorization 头的宿主签发可撤销的静态 Bearer 凭证。

    仍然使用独立 coordinator Agent、grant、scope、Work allowlist 与审计；
    明文 token 只在本次返回值中出现一次，数据库只存 sha256。
    """
    agent_id = (agent_id or "").strip()
    requested = [str(s).strip() for s in (scopes or READ_SCOPES) if str(s).strip()]
    bad = [s for s in requested if s not in ALLOWED_SCOPES]
    if bad:
        raise ValueError(f"不支持的 scope：{', '.join(bad)}")
    requested = list(dict.fromkeys(requested)) or list(READ_SCOPES)
    base = (public_url or os.environ.get("ACC_OAUTH_PUBLIC_URL") or "").strip().rstrip("/")
    parsed_base = urllib.parse.urlparse(base)
    if not (base.startswith("https://") or (
        base.startswith("http://") and parsed_base.hostname in LOOPBACK_HOSTS
    )):
        raise ValueError("签发 connector token 需要 HTTPS 的 --public-url 或 ACC_OAUTH_PUBLIC_URL，用于绑定 resource /mcp。")
    try:
        ttl_days = int(ttl_days)
    except (TypeError, ValueError) as e:
        raise ValueError("--ttl-days 必须是正整数。") from e
    if ttl_days < 1 or ttl_days > 3650:
        raise ValueError("--ttl-days 需在 1–3650 天之间。")
    conn = kernel.connect()
    try:
        _ensure_coordinator_agent(conn, agent_id)
        name = COORDINATOR_PROFILES.get(agent_id, (agent_id,))[0]
        works: list[str] = []
        for wid in (allowed_work_ids or []):
            wid = str(wid).strip()
            if wid and wid not in works:
                works.append(wid)
        for wid in works:
            if conn.execute("SELECT 1 FROM work_items WHERE id=?", (wid,)).fetchone() is None:
                raise ValueError(f"允许的工作项不存在：{wid}")
        now = kernel.now()
        expires_at = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        resource = base + "/mcp"
        client_id = CONNECTOR_CLIENT_PREFIX + agent_id
        # 同一 Agent 只保留最新一个 connector token：重签即轮换并使旧 token 失效。
        old_grants = conn.execute(
            "SELECT id FROM agent_grants WHERE client_id=? AND status='active'", (client_id,)
        ).fetchall()
        for old in old_grants:
            conn.execute(
                "UPDATE agent_grants SET status='revoked', revoked_at=?, revoked_reason=? WHERE id=?",
                (now, "replaced by new connector token", old["id"]),
            )
            conn.execute(
                "UPDATE oauth_tokens SET revoked_at=? WHERE grant_id=? AND revoked_at IS NULL", (now, old["id"])
            )
        existing = conn.execute("SELECT 1 FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
        metadata = json.dumps({"client_type": "connector", "agent_id": agent_id, "note": note[:200]}, ensure_ascii=False)
        if existing is None:
            conn.execute(
                "INSERT INTO oauth_clients(client_id, client_type, client_name, metadata, redirect_uris,"
                " client_secret, token_endpoint_auth_method, grant_types, scopes, agent_id, status,"
                " approved_at, revoked_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (client_id, "connector", f"{name} 自定义连接器", metadata, "[]", None, "none",
                 "[]", " ".join(requested), agent_id, "approved", now, None, now),
            )
        else:
            conn.execute(
                "UPDATE oauth_clients SET client_type='connector', client_name=?, metadata=?, scopes=?,"
                " agent_id=?, status='approved', approved_at=?, revoked_at=NULL WHERE client_id=?",
                (f"{name} 自定义连接器", metadata, " ".join(requested), agent_id, now, client_id),
            )
        grant_id = kernel.next_id(conn, "agent_grants", "G")
        conn.execute(
            "INSERT INTO agent_grants(id, agent_id, client_id, scopes, allowed_work_ids, status,"
            " expires_at, created_at, approved_by, approved_via) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (grant_id, agent_id, client_id, " ".join(requested), json.dumps(works, ensure_ascii=False),
             "active", expires_at, now, "user", "cli"),
        )
        token_plain = "acc_conn_" + _new_secret(32)
        token_hash = _hash_secret(token_plain)
        conn.execute(
            "INSERT INTO oauth_tokens(token_hash, token_type, client_id, grant_id, agent_id, scopes,"
            " resource, subject, expires_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (token_hash, "access", client_id, grant_id, agent_id, " ".join(requested),
             resource, f"agent:{agent_id}", expires_at, now),
        )
        kernel.log(conn, "oauth.connector_token_issued", "user", agent_id=agent_id, payload={
            "client_id": client_id, "grant_id": grant_id, "scopes": requested,
            "allowed_work_ids": works, "expires_at": expires_at, "note": note[:200],
        })
        audit(conn, "user", "oauth.connector_token_issued", client_id=client_id, grant_id=grant_id,
              scope=" ".join(requested), work_id=",".join(works), allowed=1, ok=1,
              detail={"agent_id": agent_id, "expires_at": expires_at})
        conn.commit()
        return {
            "token": token_plain, "grant_id": grant_id, "agent_id": agent_id, "client_id": client_id,
            "scopes": requested, "allowed_work_ids": works, "resource": resource,
            "expires_at": expires_at, "note": note[:200],
        }
    finally:
        conn.close()


def _rotate_pairing_code(conn, request_id: str) -> str:
    row = conn.execute("SELECT * FROM oauth_auth_requests WHERE id=?", (request_id,)).fetchone()
    if row is None:
        raise ValueError("授权请求不存在。")
    if row["status"] != "pending":
        return ""
    if _expired(row["expires_at"]):
        conn.execute("UPDATE oauth_auth_requests SET status='expired', pairing_code_hash=NULL WHERE id=?", (request_id,))
        conn.commit()
        return ""
    for _ in range(5):
        code = _make_pair_code()
        try:
            conn.execute("UPDATE oauth_auth_requests SET pairing_code_hash=? WHERE id=?", (_pair_hash(code), request_id))
            conn.commit()
            return code
        except Exception:
            conn.rollback()
            continue
    raise RuntimeError("无法生成唯一配对码，请重试。")


def get_consent_view(request_id: str) -> dict:
    conn = kernel.connect()
    try:
        _expire_auth_requests(conn)
        conn.commit()
        row = conn.execute("SELECT * FROM oauth_auth_requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            raise ValueError("授权请求不存在。")
        code = _rotate_pairing_code(conn, request_id) if row["status"] == "pending" else ""
        row = conn.execute("SELECT * FROM oauth_auth_requests WHERE id=?", (request_id,)).fetchone()
        client = conn.execute("SELECT * FROM oauth_clients WHERE client_id=?", (row["client_id"],)).fetchone()
        return {
            "request_id": request_id,
            "status": row["status"],
            "pairing_code": code,
            "client_id": row["client_id"],
            "client_name": client["client_name"] if client else "",
            "client_type": client["client_type"] if client else "",
            "redirect_uri": row["redirect_uri"],
            "scopes": (row["scopes"] or "").split(),
            "resource": row["resource"],
            "expires_at": row["expires_at"],
            "redirect_url": row["redirect_url"] if row["status"] in ("approved", "rejected") else None,
        }
    finally:
        conn.close()


def get_consent_status(request_id: str) -> dict:
    conn = kernel.connect()
    try:
        _expire_auth_requests(conn)
        conn.commit()
        row = conn.execute("SELECT * FROM oauth_auth_requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            return {"status": "missing", "redirect_url": None}
        return {
            "status": row["status"],
            "redirect_url": row["redirect_url"] if row["status"] in ("approved", "rejected") else None,
        }
    finally:
        conn.close()


def render_consent_html(view: dict) -> str:
    status = view["status"]
    client_name = html.escape(view["client_name"] or "（未命名客户端）")
    client_id = html.escape(view["client_id"])
    redirect_uri = html.escape(view["redirect_uri"])
    scopes = html.escape(" ".join(view["scopes"]))
    resource = html.escape(view["resource"] or "")
    expires_at = html.escape(view["expires_at"] or "")
    if status == "pending":
        code = html.escape(view["pairing_code"])
        body = f"""
        <p class="hint">此页面不提供直接批准按钮。请在当前豆包聊天中发送下面的一次性配对码，并明确回复「批准」或「拒绝」。</p>
        <div class="code" id="pair">{code}</div>
        <p class="small">配对码一次性、短时有效；刷新本页会生成新码并使旧码失效。</p>
        <div class="waiting">等待当前聊天中的确认 <span id="status">…</span></div>
        """
        status_json = json.dumps(f"/oauth/consent/{view['request_id']}/status")
        script = f"""
        <script>
        const statusUrl = {status_json};
        async function poll() {{
          try {{
            const r = await fetch(statusUrl, {{cache: "no-store"}});
            const d = await r.json();
            if (d.redirect_url) {{ window.location.replace(d.redirect_url); return; }}
            if (d.status === "expired" || d.status === "rejected") {{ window.location.reload(); return; }}
            document.getElementById("status").textContent = d.status || "";
          }} catch (e) {{}}
          setTimeout(poll, 1500);
        }}
        setTimeout(poll, 1000);
        </script>
        """
    elif status in ("approved", "rejected"):
        redirect_json = json.dumps(view.get("redirect_url") or "").replace("</", "<\\/")
        body = '<p class="ok">已批准，正在跳回客户端…</p>' if status == "approved" else '<p class="bad">已拒绝，正在跳回客户端…</p>'
        script = f"<script>const target = {redirect_json}; if (target) window.location.replace(target);</script>"
    else:
        body = '<p class="bad">该授权请求已过期或已失效；请回到客户端重新发起连接。</p>'
        script = ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ACC OAuth 授权</title>
<style>
body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background:#f6f7f9; color:#1f2328; margin:0; }}
main {{ max-width: 620px; margin: 48px auto; background:#fff; border:1px solid #d0d7de; border-radius:12px; padding:28px 32px; }}
h1 {{ font-size:20px; margin:0 0 8px; }}
.hint {{ color:#4b5563; line-height:1.6; }}
.code {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size:32px; letter-spacing:4px; text-align:center; background:#f3f4f6; border:1px dashed #9ca3af; border-radius:10px; padding:16px; margin:18px 0; user-select:all; }}
.small {{ font-size:13px; color:#6b7280; }}
.waiting {{ margin-top:18px; color:#2563eb; font-weight:600; }}
table {{ width:100%; border-collapse:collapse; margin-top:18px; font-size:14px; }}
td {{ padding:8px 0; border-top:1px solid #e5e7eb; vertical-align:top; word-break:break-all; }}
td.k {{ width:96px; color:#6b7280; }}
.ok {{ color:#15803d; font-weight:600; }}
.bad {{ color:#b91c1c; font-weight:600; }}
</style>
</head>
<body>
<main>
<h1>Agent Command Center · OAuth 授权</h1>
{body}
<table>
<tr><td class="k">客户端</td><td>{client_name}</td></tr>
<tr><td class="k">client_id</td><td>{client_id}</td></tr>
<tr><td class="k">回调地址</td><td>{redirect_uri}</td></tr>
<tr><td class="k">申请 scope</td><td>{scopes}</td></tr>
<tr><td class="k">资源</td><td>{resource}</td></tr>
<tr><td class="k">有效期至</td><td>{expires_at}</td></tr>
</table>
</main>
{script}
</body>
</html>"""