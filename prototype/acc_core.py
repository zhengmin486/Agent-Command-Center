#!/usr/bin/env python3
"""ACC v0.9 云主机常驻 Core 中继（HTTPS + mTLS + 一次性设备配对；v0.9 版本信息同步，协议与 v0.6 相同）。

设计约束：
- Core 的 SQLite 仍是唯一真相源：审批、任务策略、白名单动作、执行结果都落在这里。
- 设备配对：Core 本机生成一次性短时配对码（只存 sha256）；Sora Node 主动出站到 Core，
  用配对码换由 Core 私有 CA 签发的客户端证书；之后所有 Node API 都必须带有效 mTLS 客户端证书，
  且证书 sha256 必须与 node_credentials 中 active 记录一致（可撤销、可重新配对）。
- `desktop.task` 的任务级授权语义不变：Core 只在任务授权有效、动作在策略白名单内且未超上限时
  才会把 executor_runs 的 queued 动作下发给对应 Node；Node 本地只执行固定白名单 desktop.*。
- 不引入第三方依赖：证书用系统 openssl 生成，HTTP/TLS 用 Python 标准库。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import acc as kernel

NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
MAX_BODY = 1024 * 1024
DEFAULT_SANS = [
    "DNS:localhost",
    "DNS:acc-core.local",
    "IP:127.0.0.1",
    # 便于在沙箱里用临时 TCP 隧道演示真实的端到端 TLS/mTLS；
    # 生产部署请换成 Tailscale/Headscale MagicDNS 或自己的固定域名 SAN。
    "DNS:*.run.pinggy-free.link",
    "DNS:*.lhr.life",
    "DNS:*.trycloudflare.com",
]


# --------------------------------------------------------------------------- #
# TLS 工具
# --------------------------------------------------------------------------- #

def _tls_paths(tls_dir) -> dict:
    d = Path(os.path.expanduser(str(tls_dir)))
    return {
        "dir": d,
        "ca_crt": d / "ca.crt",
        "ca_key": d / "ca.key",
        "server_crt": d / "server.crt",
        "server_key": d / "server.key",
        "meta": d / "meta.json",
    }


def _openssl(args, *, input_text=None):
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("找不到 openssl；请先安装 OpenSSL（云主机/PC 都需要，用于生成证书）。")
    p = subprocess.run(
        [exe, *args],
        input=input_text,
        text=True,
        capture_output=True,
    )
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip().splitlines()
        raise RuntimeError("openssl 失败：" + (" | ".join(detail[-3:]) if detail else f"exit={p.returncode}"))
    return p.stdout


def _pem_sha256(pem: str) -> str:
    der = ssl.PEM_cert_to_DER_cert(pem)
    return hashlib.sha256(der).hexdigest()


def _normalize_san(raw: str) -> str:
    s = str(raw).strip()
    if not s:
        raise ValueError("空的 SAN。")
    if s.startswith(("DNS:", "IP:", "email:", "URI:")):
        return s
    try:
        import ipaddress
        ipaddress.ip_address(s)
        return f"IP:{s}"
    except ValueError:
        return f"DNS:{s}"


def _chmod_600(path: Path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def cmd_core_init_tls(args):
    paths = _tls_paths(args.tls_dir)
    d = paths["dir"]
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    existing = [paths[k] for k in ("ca_crt", "ca_key", "server_crt", "server_key") if paths[k].exists()]
    if existing and not args.force:
        kernel.die(f"TLS 目录已有证书：{d}。如要覆盖请显式加 --force（旧客户端证书将全部失效）。")
    try:
        sans = list(DEFAULT_SANS)
        for raw in (args.san or []):
            s = _normalize_san(raw)
            if s not in sans:
                sans.append(s)
        # 1) 私有 CA（显式 CA:TRUE + keyCertSign/cRLSign；OpenSSL 3.5+ 严格校验必须带 keyUsage）
        _openssl([
            "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-nodes",
            "-days", "3650",
            "-keyout", str(paths["ca_key"]), "-out", str(paths["ca_crt"]),
            "-subj", "/CN=ACC Core Private CA/O=ACC",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", "subjectKeyIdentifier=hash",
        ])
        # 2) 服务器 CSR + 自签 CA 签发（带 SAN）
        _openssl([
            "req", "-newkey", "rsa:2048", "-nodes", "-sha256",
            "-keyout", str(paths["server_key"]), "-out", str(d / "server.csr"),
            "-subj", "/CN=acc-core/O=ACC",
        ])
        ext = (
            "basicConstraints=CA:FALSE\n"
            "keyUsage=digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "subjectAltName=" + ",".join(sans) + "\n"
        )
        ext_path = d / "server.ext"
        ext_path.write_text(ext, encoding="utf-8")
        _openssl([
            "x509", "-req", "-sha256", "-days", "825",
            "-in", str(d / "server.csr"),
            "-CA", str(paths["ca_crt"]), "-CAkey", str(paths["ca_key"]), "-CAcreateserial",
            "-out", str(paths["server_crt"]),
            "-extfile", str(ext_path),
        ])
        for tmp in ("server.csr", "server.ext"):
            try:
                (d / tmp).unlink()
            except FileNotFoundError:
                pass
        _chmod_600(paths["ca_key"])
        _chmod_600(paths["server_key"])
        server_sha = _pem_sha256(paths["server_crt"].read_text(encoding="utf-8"))
        meta = {
            "created_at": kernel.now(),
            "sans": sans,
            "server_cert_sha256": server_sha,
            "ca_cert_sha256": _pem_sha256(paths["ca_crt"].read_text(encoding="utf-8")),
        }
        paths["meta"].write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        kernel.die(str(e))
    print(f"Core TLS 已生成：{d}")
    print(f"  CA 证书：{paths['ca_crt']}（分发给 Node 作为唯一信任根；ca.key 只留在 Core，权限 600）")
    print(f"  服务器证书：{paths['server_crt']}（SHA-256 {server_sha[:16]}…）")
    print(f"  SAN：{', '.join(sans)}")
    print("下一步：")
    print(f"  python prototype/acc.py core pair-code --node sora --name SORA --platform windows --ttl 600")
    print(f"  python prototype/acc.py core serve --host 127.0.0.1 --port 8787 --tls-dir {d}")
    print("  （公网/跨机入口请在其前面放固定 TCP 可达层：Tailscale/Headscale MagicDNS、frp，或临时 TCP 隧道；不要直接把 0.0.0.0 暴露公网。）")


def _issue_node_cert(tls_dir, node_id: str) -> dict:
    """为已通过配对码校验的 Node 签发客户端证书（返回 cert/key PEM 与指纹）。"""
    if not NODE_ID_RE.match(node_id):
        raise ValueError("node_id 只能包含字母、数字、下划线和连字符，长度 1–32。")
    paths = _tls_paths(tls_dir)
    for k in ("ca_crt", "ca_key"):
        if not paths[k].exists():
            raise RuntimeError(f"Core TLS 未初始化：缺少 {paths[k]}；请先运行 acc core init-tls。")
    with tempfile.TemporaryDirectory(prefix="acc-node-cert-") as td:
        t = Path(td)
        csr = t / "node.csr"
        crt = t / "node.crt"
        key = t / "node.key"
        ext = t / "node.ext"
        _openssl([
            "req", "-newkey", "rsa:2048", "-nodes", "-sha256",
            "-keyout", str(key), "-out", str(csr),
            "-subj", f"/CN={node_id}/OU=ACC-Node/O=ACC",
        ])
        ext.write_text(
            "basicConstraints=CA:FALSE\n"
            "keyUsage=digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=clientAuth\n"
            f"subjectAltName=DNS:{node_id}\n",
            encoding="utf-8",
        )
        _openssl([
            "x509", "-req", "-sha256", "-days", "365",
            "-in", str(csr),
            "-CA", str(paths["ca_crt"]), "-CAkey", str(paths["ca_key"]), "-CAcreateserial",
            "-out", str(crt),
            "-extfile", str(ext),
        ])
        cert_pem = crt.read_text(encoding="utf-8")
        key_pem = key.read_text(encoding="utf-8")
    return {"cert_pem": cert_pem, "key_pem": key_pem, "cert_sha256": _pem_sha256(cert_pem)}


# --------------------------------------------------------------------------- #
# Core 命令
# --------------------------------------------------------------------------- #

def cmd_core_pair_code(args):
    node_id = args.node
    if not NODE_ID_RE.match(node_id):
        kernel.die("node_id 只能包含字母、数字、下划线和连字符，长度 1–32。")
    ttl = int(args.ttl)
    if not (30 <= ttl <= 3600):
        kernel.die("--ttl 必须是 30–3600 秒。")
    conn = kernel.connect()
    n = conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
    name = args.name or (n["name"] if n else node_id)
    platform = args.platform or (n["platform"] if n else "") or ""
    if not n:
        conn.execute(
            "INSERT INTO nodes(id, name, platform, endpoint, status, capabilities, note, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (node_id, name, platform, "outbound-mtls", "unknown", "", "等待 Node 主动出站配对", kernel.now()),
        )
    else:
        conn.execute(
            "UPDATE nodes SET name=?, platform=? WHERE id=?",
            (name, platform or n["platform"], node_id),
        )
    code = secrets.token_hex(4).upper()  # 8 位十六进制，一次性短时
    code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO node_pair_codes(code_hash, node_id, node_name, platform, expires_at, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (code_hash, node_id, name, platform, expires_at, kernel.now()),
    )
    kernel.log(conn, "node.pair_code_issued", "user", payload={
        "node": node_id, "expires_at": expires_at, "ttl": ttl,
    })
    conn.commit()
    if args.format == "json":
        print(json.dumps({
            "node_id": node_id, "name": name, "platform": platform,
            "pair_code": code, "expires_at": expires_at, "ttl": ttl,
        }, ensure_ascii=False))
    else:
        print(f"已为 Node {node_id}（{name}）生成一次性配对码：{code}")
        print(f"  有效期至：{expires_at}（{ttl} 秒内有效，仅可使用一次）")
        print("  在 Node 本机（Sora PC）执行：")
        print(f"    python prototype/acc.py node pair --core https://<Core入口> --ca-cert <Core的ca.crt> "
              f"--node {node_id} --pair-code {code} --state-dir .acc-node --confirm-pc")


def cmd_core_status(args):
    conn = kernel.connect()
    conn.execute("PRAGMA journal_mode=WAL")
    enrolled = kernel._setting_get(conn, "executor_enrolled_node")
    print(f"Core 数据库：{kernel.db_path()}")
    print(f"PC 执行器已授权 Node：{enrolled or '（未授权）'}")
    creds = conn.execute("SELECT * FROM node_credentials ORDER BY node_id").fetchall()
    if creds:
        print("设备凭据：")
        for c in creds:
            print(f"  {c['node_id']}  [{c['status']}]  confirm_pc={bool(c['confirm_pc'])}  "
                  f"paired_at={c['paired_at']}  last_seen={c['last_seen_at'] or '-'}  "
                  f"cert={c['cert_sha256'][:12]}…")
    else:
        print("设备凭据：无（等待 Node 用配对码配对）")
    codes = conn.execute(
        "SELECT * FROM node_pair_codes WHERE used_at IS NULL AND expires_at > ? ORDER BY expires_at",
        (kernel.now(),),
    ).fetchall()
    if codes:
        print(f"待使用配对码：{len(codes)} 个（{', '.join(r['node_id'] + '@' + r['expires_at'] for r in codes)}）")
    print("Nodes：")
    rows = conn.execute("SELECT * FROM nodes ORDER BY id").fetchall()
    kernel.print_table(
        [[r["id"], r["name"], r["platform"] or "", r["status"], r["last_seen_at"] or "", r["endpoint"] or ""] for r in rows],
        ["id", "name", "platform", "status", "last_seen_at", "endpoint"],
    )
    runs = conn.execute("SELECT * FROM executor_runs ORDER BY rowid DESC LIMIT 10").fetchall()
    if runs:
        print("最近远程动作：")
        for r in runs:
            print(f"  {r['id']}  {r['approval_id']}  node={r['node_id']}  [{r['status']}]  {r['action']}"
                  + (f"  → {r['output_path']}" if r["output_path"] else "")
                  + (f"  err={r['error']}" if r["error"] else ""))


def cmd_core_revoke(args):
    conn = kernel.connect()
    row = conn.execute("SELECT * FROM node_credentials WHERE node_id=?", (args.node,)).fetchone()
    if not row:
        kernel.die(f"没有 Node {args.node} 的设备凭据。")
    conn.execute("UPDATE node_credentials SET status='revoked', note=? WHERE node_id=?",
                 (args.note or "revoked by user", args.node))
    if kernel._setting_get(conn, "executor_enrolled_node") == args.node:
        kernel._setting_set(conn, "executor_enrolled_node", "")
        kernel._setting_set(conn, "executor_enrolled_at", "")
        kernel.log(conn, "executor.revoked", "user", payload={"node": args.node, "note": args.note or ""})
    # 已下发但未回传的 running 动作标为失败，避免挂死
    running = conn.execute(
        "SELECT * FROM executor_runs WHERE node_id=? AND status='running'", (args.node,)
    ).fetchall()
    for run in running:
        err = f"Node {args.node} 已被撤销，动作未完成"
        conn.execute("UPDATE executor_runs SET status='failed', error=?, ended_at=? WHERE id=?",
                     (err, kernel.now(), run["id"]))
        ap = conn.execute("SELECT * FROM approvals WHERE id=?", (run["approval_id"],)).fetchone()
        kernel.log(conn, "executor.failed", "core", work_id=ap["work_id"] if ap else None,
                   attempt_id=ap["attempt_id"] if ap else None, agent_id=ap["agent_id"] if ap else None,
                   payload={"run": run["id"], "approval": run["approval_id"], "action": run["action"], "error": err})
    kernel.log(conn, "node.revoked", "user", agent_id=args.node, payload={"node": args.node, "note": args.note or ""})
    conn.commit()
    print(f"已撤销 Node {args.node} 的客户端证书与执行器授权；后续 mTLS 请求会被拒绝，已下发的动作标记失败。")


# --------------------------------------------------------------------------- #
# HTTPS + mTLS 中继服务器
# --------------------------------------------------------------------------- #

class AuthError(Exception):
    pass


class CoreHandler(BaseHTTPRequestHandler):
    server_version = f"ACC-Core/{kernel.ACC_VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # 只记录方法与路径，不记录查询串/证书/请求体
        print(f"[core] {self.address_string()} - {fmt % args}", flush=True)

    def _send_json(self, status: int, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self, limit=MAX_BODY):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ValueError("Content-Length 无效。")
        if length < 0 or length > limit:
            raise ValueError(f"请求体过大（上限 {limit} 字节）。")
        raw = self.rfile.read(length) if length else b"{}"
        self._last_read_bytes = len(raw)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise ValueError(f"请求体不是有效 JSON：{e}")
        if not isinstance(obj, dict):
            raise ValueError("请求体必须是 JSON 对象。")
        return obj

    def _authed_node(self, conn) -> str:
        peer = self.connection.getpeercert()
        der = self.connection.getpeercert(binary_form=True)
        if not peer or not der:
            raise AuthError("需要 mTLS 客户端证书；请先在 Node 本机执行 acc node pair。")
        cn = None
        for rdn in peer.get("subject", ()):
            for pair in rdn:
                if pair and pair[0] == "commonName":
                    cn = pair[1]
        if not cn or not NODE_ID_RE.match(cn):
            raise AuthError("客户端证书缺少有效 CN。")
        sha = hashlib.sha256(der).hexdigest()
        row = conn.execute("SELECT * FROM node_credentials WHERE node_id=?", (cn,)).fetchone()
        if not row or row["status"] != "active":
            raise AuthError(f"Node {cn} 未配对或证书已撤销。")
        if not secrets.compare_digest(row["cert_sha256"], sha):
            raise AuthError("客户端证书与已登记凭据不一致。")
        n = conn.execute("SELECT * FROM nodes WHERE id=?", (cn,)).fetchone()
        if n and n["status"] == "disabled":
            raise AuthError(f"Node {cn} 已被禁用。")
        return cn

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/v1/health":
                self._send_json(200, {"ok": True, "service": "acc-core", "version": kernel.ACC_VERSION, "time": kernel.now()})
                return
            if path == "/v1/node/me":
                conn = kernel.connect()
                try:
                    node_id = self._authed_node(conn)
                    n = conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
                    cred = conn.execute("SELECT * FROM node_credentials WHERE node_id=?", (node_id,)).fetchone()
                    enrolled = kernel._setting_get(conn, "executor_enrolled_node")
                    self._send_json(200, {
                        "ok": True,
                        "node": dict(n) if n else {"id": node_id},
                        "paired_at": cred["paired_at"] if cred else None,
                        "confirm_pc": bool(cred["confirm_pc"]) if cred else False,
                        "executor_enrolled": enrolled == node_id,
                        "server_time": kernel.now(),
                    })
                finally:
                    conn.close()
                return
            self._send_json(404, {"ok": False, "error": "not found"})
        except AuthError as e:
            self._send_json(401, {"ok": False, "error": str(e)})
        except Exception as e:
            print(f"[core] ERROR GET {path}: {e}", flush=True)
            self._send_json(500, {"ok": False, "error": "internal error"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path == "/v1/pair":
                self._handle_pair()
                return
            if path == "/v1/node/heartbeat":
                self._handle_heartbeat()
                return
            if path == "/v1/node/poll":
                self._handle_poll()
                return
            m = re.match(r"^/v1/node/jobs/([A-Za-z0-9_-]+)/result$", path)
            if m:
                self._handle_result(m.group(1))
                return
            self._send_json(404, {"ok": False, "error": "not found"})
        except AuthError as e:
            self._send_json(401, {"ok": False, "error": str(e)})
        except ValueError as e:
            self._send_json(400, {"ok": False, "error": str(e)})
        except Exception as e:
            print(f"[core] ERROR POST {path}: {e}", flush=True)
            traceback.print_exc()
            self._send_json(500, {"ok": False, "error": "internal error"})

    # ---- 配对（不要求客户端证书；要求一次性配对码 + 服务器 TLS） ----
    def _handle_pair(self):
        body = self._read_json(limit=64 * 1024)
        node_id = str(body.get("node_id") or "")
        pair_code = str(body.get("pair_code") or "")
        if not NODE_ID_RE.match(node_id):
            raise ValueError("node_id 只能包含字母、数字、下划线和连字符，长度 1–32。")
        if not pair_code:
            raise ValueError("缺少 pair_code。")
        code_hash = hashlib.sha256(pair_code.encode("utf-8")).hexdigest()
        conn = kernel.connect()
        try:
            row = conn.execute("SELECT * FROM node_pair_codes WHERE code_hash=?", (code_hash,)).fetchone()
            if not row or row["node_id"] != node_id or row["used_at"]:
                raise AuthError("配对码无效或已使用。")
            if kernel.parse_iso_dt(row["expires_at"]) <= datetime.now(timezone.utc):
                raise AuthError("配对码已过期，请在 Core 上重新生成。")
            cur = conn.execute(
                "UPDATE node_pair_codes SET used_at=? WHERE code_hash=? AND used_at IS NULL",
                (kernel.now(), code_hash),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise AuthError("配对码已被使用。")
            issued = _issue_node_cert(self.server.tls_dir, node_id)
            name = str(body.get("name") or row["node_name"] or node_id)[:100]
            platform = str(body.get("platform") or row["platform"] or "")[:50]
            confirm_pc = bool(body.get("confirm_pc"))
            ts = kernel.now()
            client_ip = self.client_address[0] if self.client_address else ""
            n = conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
            if n:
                conn.execute(
                    "UPDATE nodes SET name=?, platform=?, endpoint=?, status='online', last_seen_at=?, note=? WHERE id=?",
                    (name, platform, "outbound-mtls", ts, "paired via mTLS", node_id),
                )
            else:
                conn.execute(
                    "INSERT INTO nodes(id, name, platform, endpoint, status, capabilities, note, created_at, last_seen_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (node_id, name, platform, "outbound-mtls", "online", "", "paired via mTLS", ts, ts),
                )
            conn.execute(
                "INSERT INTO node_credentials(node_id, cert_pem, cert_sha256, status, confirm_pc, paired_at, last_seen_at, last_ip, note)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(node_id) DO UPDATE SET cert_pem=excluded.cert_pem, cert_sha256=excluded.cert_sha256,"
                " status='active', confirm_pc=excluded.confirm_pc, paired_at=excluded.paired_at,"
                " last_seen_at=excluded.last_seen_at, last_ip=excluded.last_ip, note=excluded.note",
                (node_id, issued["cert_pem"], issued["cert_sha256"], "active", 1 if confirm_pc else 0,
                 ts, ts, client_ip, "paired via mTLS"),
            )
            if confirm_pc:
                prev = kernel._setting_get(conn, "executor_enrolled_node")
                kernel._setting_set(conn, "executor_enrolled_node", node_id)
                kernel._setting_set(conn, "executor_enrolled_at", ts)
                kernel.log(conn, "executor.enrolled", "user", payload={
                    "node": node_id, "scope": "desktop.*", "via": "node_pair", "confirm_pc": True,
                    "previous": prev or "",
                })
            kernel.log(conn, "node.paired", "node", agent_id=node_id, payload={
                "node": node_id, "name": name, "platform": platform,
                "confirm_pc": confirm_pc, "cert_sha256_prefix": issued["cert_sha256"][:12],
                "peer_ip": client_ip,
            })
            conn.commit()
            ca_pem = _tls_paths(self.server.tls_dir)["ca_crt"].read_text(encoding="utf-8")
            print(f"[core] node paired: {node_id} (confirm_pc={confirm_pc}, cert={issued['cert_sha256'][:12]}…)", flush=True)
            self._send_json(200, {
                "ok": True,
                "node_id": node_id,
                "cert_pem": issued["cert_pem"],
                "key_pem": issued["key_pem"],
                "ca_pem": ca_pem,
                "cert_sha256": issued["cert_sha256"],
                "paired_at": ts,
                "confirm_pc": confirm_pc,
            })
        finally:
            conn.close()

    # ---- 心跳 ----
    def _handle_heartbeat(self):
        body = self._read_json()
        conn = kernel.connect()
        try:
            node_id = self._authed_node(conn)
            ts = kernel.now()
            prev = conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
            capabilities = body.get("capabilities")
            cap_text = None
            if isinstance(capabilities, list):
                cap_text = ",".join(str(x) for x in capabilities if isinstance(x, str))[:500]
            meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
            platform = str(meta.get("platform") or (prev["platform"] if prev else "") or "")[:50]
            poll_interval = meta.get("poll_interval_s")
            try:
                poll_interval = float(poll_interval) if poll_interval is not None else None
            except (TypeError, ValueError):
                poll_interval = None
            client_ip = self.client_address[0] if self.client_address else ""
            if prev:
                conn.execute(
                    "UPDATE nodes SET status='online', last_seen_at=?, platform=?,"
                    " capabilities=COALESCE(?, capabilities), poll_interval_s=COALESCE(?, poll_interval_s) WHERE id=?",
                    (ts, platform, cap_text, poll_interval, node_id),
                )
            else:
                conn.execute(
                    "INSERT INTO nodes(id, name, platform, endpoint, status, capabilities, last_seen_at, created_at, poll_interval_s)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (node_id, node_id, platform, "outbound-mtls", "online", cap_text or "", ts, ts, poll_interval),
                )
            conn.execute(
                "UPDATE node_credentials SET last_seen_at=?, last_ip=? WHERE node_id=? AND status='active'",
                (ts, client_ip, node_id),
            )
            # 心跳事件限频：首次上线或距上次记录 > 60s 才写事件，避免事件日志被心跳淹没
            last_evt = conn.execute(
                "SELECT ts FROM events WHERE type IN ('node.heartbeat','node.connected') AND agent_id=? ORDER BY seq DESC LIMIT 1",
                (node_id,),
            ).fetchone()
            should_log = True
            if last_evt:
                try:
                    should_log = (datetime.now(timezone.utc) - kernel.parse_iso_dt(last_evt["ts"])).total_seconds() >= 60
                except Exception:
                    should_log = True
            if should_log:
                evt_type = "node.connected" if (not prev or prev["status"] != "online") else "node.heartbeat"
                kernel.log(conn, evt_type, "node", agent_id=node_id, payload={
                    "node": node_id, "via": "mtls", "platform": platform, "status": "online",
                })
            conn.commit()
            # 顺便返回是否有待办，便于 Node 端日志/自检（不改变轮询协议）
            queued = conn.execute(
                "SELECT COUNT(*) FROM executor_runs WHERE node_id=? AND status='queued'", (node_id,)
            ).fetchone()[0]
            enrolled = kernel._setting_get(conn, "executor_enrolled_node") == node_id
            resp = {
                "ok": True, "node_id": node_id, "server_time": ts,
                "queued_runs": int(queued), "executor_enrolled": enrolled,
            }
            try:
                import acc_continuity as continuity
                continuity.record_traffic(conn, node_id, getattr(self, "_last_read_bytes", 0), resp)
            except Exception as e:
                print(f"[core] traffic counter error: {e}", flush=True)
            conn.commit()
            self._send_json(200, resp)
        finally:
            conn.close()

    # ---- 轮询 / 下发已批准动作 ----
    def _handle_poll(self):
        _ = self._read_json()
        conn = kernel.connect()
        try:
            node_id = self._authed_node(conn)
            kernel.expire_approvals(conn)
            enrolled = kernel._setting_get(conn, "executor_enrolled_node")
            queued = conn.execute(
                "SELECT * FROM executor_runs WHERE node_id=? AND status='queued' ORDER BY rowid LIMIT 5",
                (node_id,),
            ).fetchall()
            jobs = []
            for run in queued:
                run_id = run["id"]
                ap = conn.execute("SELECT * FROM approvals WHERE id=?", (run["approval_id"],)).fetchone()
                err = None
                policy = None
                if not ap:
                    err = f"找不到审批记录 {run['approval_id']}"
                elif not enrolled or enrolled != node_id:
                    err = f"Node {node_id} 当前未被 PC 授权运行桌面执行器（enrolled={enrolled or '无'}）"
                else:
                    try:
                        policy = kernel._validate_task_approval(ap, node_id)
                        if run["action"] == kernel.TASK_ACTION or run["action"] not in kernel.EXECUTOR_ACTIONS:
                            raise ValueError(f"动作 {run['action']} 不在 ACC 本地执行器白名单中。")
                        if run["action"] not in policy["actions"]:
                            raise ValueError(
                                f"动作 {run['action']} 不在本次任务授权范围内（允许：{', '.join(policy['actions'])}）"
                            )
                        try:
                            payload = json.loads(run["payload"] or "{}")
                        except Exception as e:
                            raise ValueError(f"动作参数 payload 不是有效 JSON：{e}")
                        kernel.validate_desktop_payload(run["action"], payload)
                    except ValueError as e:
                        err = f"ValueError: {e}"
                if err:
                    conn.execute(
                        "UPDATE executor_runs SET status='failed', error=?, ended_at=? WHERE id=? AND status='queued'",
                        (err, kernel.now(), run_id),
                    )
                    kernel.log(conn, "executor.failed", "core",
                               work_id=ap["work_id"] if ap else None,
                               attempt_id=ap["attempt_id"] if ap else None,
                               agent_id=ap["agent_id"] if ap else None,
                               payload={"run": run_id, "approval": run["approval_id"],
                                        "action": run["action"], "error": err, "stage": "dispatch"})
                    conn.commit()
                    print(f"[core] 拒绝下发 {run_id}：{err}", flush=True)
                    if ap and policy:
                        try:
                            kernel._auto_close_task_if_done(conn, ap, policy)
                        except Exception:
                            pass
                    continue
                cur = conn.execute(
                    "UPDATE executor_runs SET status='running', started_at=? WHERE id=? AND status='queued'",
                    (kernel.now(), run_id),
                )
                if cur.rowcount != 1:
                    conn.rollback()
                    continue
                kernel.log(conn, "executor.dispatched", "core",
                           work_id=ap["work_id"], attempt_id=ap["attempt_id"], agent_id=ap["agent_id"],
                           payload={"run": run_id, "approval": ap["id"], "node": node_id,
                                    "action": run["action"], "via": "mtls-poll"})
                conn.commit()
                jobs.append({
                    "run_id": run_id,
                    "approval_id": ap["id"],
                    "action": run["action"],
                    "payload": json.loads(run["payload"] or "{}"),
                    "allowed_actions": policy["actions"],
                    "task": policy["task"],
                    "work_id": ap["work_id"],
                    "attempt_id": ap["attempt_id"],
                    "agent_id": ap["agent_id"],
                })
                print(f"[core] 下发 {run_id} → Node {node_id}：{run['action']}", flush=True)
            resp = {"ok": True, "jobs": jobs, "server_time": kernel.now()}
            try:
                import acc_continuity as continuity
                continuity.record_traffic(conn, node_id, getattr(self, "_last_read_bytes", 0), resp)
            except Exception as e:
                print(f"[core] traffic counter error: {e}", flush=True)
            conn.commit()
            self._send_json(200, resp)
        finally:
            conn.close()

    # ---- 回传执行结果 ----
    def _handle_result(self, run_id: str):
        body = self._read_json(limit=256 * 1024)
        status = str(body.get("status") or "")
        if status not in ("succeeded", "failed"):
            raise ValueError("status 必须是 succeeded 或 failed。")
        conn = kernel.connect()
        try:
            node_id = self._authed_node(conn)
            run = conn.execute("SELECT * FROM executor_runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                self._send_json(404, {"ok": False, "error": f"找不到动作 {run_id}"})
                return
            if run["node_id"] != node_id:
                self._send_json(403, {"ok": False, "error": "该动作不属于当前 Node"})
                return
            if run["status"] in ("succeeded", "failed"):
                self._send_json(200, {"ok": True, "run_id": run_id, "status": run["status"], "duplicate": True})
                return
            if run["status"] != "running":
                self._send_json(409, {"ok": False, "error": f"动作 {run_id} 当前状态为 {run['status']}，尚未下发给 Node。"})
                return
            result = body.get("result")
            if result is not None and not isinstance(result, (dict, list, str, int, float, bool)):
                result = str(result)
            result_text = json.dumps(result, ensure_ascii=False, sort_keys=True) if isinstance(result, (dict, list)) else ("" if result is None else str(result))
            output_path = body.get("output_path")
            output_path = str(output_path)[:1000] if output_path is not None else None
            error = body.get("error")
            error = str(error)[:2000] if error is not None else None
            ts = kernel.now()
            conn.execute(
                "UPDATE executor_runs SET status=?, result=?, output_path=?, error=?, ended_at=? WHERE id=? AND status='running'",
                (status, result_text, output_path, error if status == "failed" else None, ts, run_id),
            )
            ap = conn.execute("SELECT * FROM approvals WHERE id=?", (run["approval_id"],)).fetchone()
            if status == "succeeded":
                kernel.log(conn, "executor.executed", "executor",
                           work_id=ap["work_id"] if ap else None,
                           attempt_id=ap["attempt_id"] if ap else None,
                           agent_id=ap["agent_id"] if ap else None,
                           payload={"run": run_id, "approval": run["approval_id"],
                                    "action": run["action"], "result": result,
                                    "output_path": output_path, "node": node_id, "via": "mtls-result"})
            else:
                kernel.log(conn, "executor.failed", "executor",
                           work_id=ap["work_id"] if ap else None,
                           attempt_id=ap["attempt_id"] if ap else None,
                           agent_id=ap["agent_id"] if ap else None,
                           payload={"run": run_id, "approval": run["approval_id"],
                                    "action": run["action"], "error": error or "unknown error",
                                    "node": node_id, "via": "mtls-result"})
            conn.commit()
            print(f"[core] {run_id} 结果 ← Node {node_id}：{status}"
                  + (f" output={output_path}" if output_path else "")
                  + (f" error={error}" if error else ""), flush=True)
            if ap:
                try:
                    kernel._auto_close_task_if_done(conn, ap, kernel._task_policy_from_row(ap))
                except Exception as e:
                    print(f"[core] 自动关闭任务授权 {ap['id']} 跳过：{e}", flush=True)
            self._send_json(200, {"ok": True, "run_id": run_id, "status": status, "ended_at": ts})
        finally:
            conn.close()


def cmd_core_serve(args):
    paths = _tls_paths(args.tls_dir)
    for k in ("ca_crt", "server_crt", "server_key"):
        if not paths[k].exists():
            kernel.die(f"缺少 {paths[k]}；请先运行 acc core init-tls --tls-dir {args.tls_dir}")
    if not (1 <= int(args.port) <= 65535):
        kernel.die("--port 必须在 1–65535 之间。")
    conn = kernel.connect()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        kernel.log(conn, "core.starting", "core", payload={
            "host": args.host, "port": int(args.port), "tls": str(paths["dir"]),
        })
        conn.commit()
    finally:
        conn.close()

    class CoreHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    httpd = CoreHTTPServer((args.host, int(args.port)), CoreHandler)
    httpd.tls_dir = str(paths["dir"])
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(paths["server_crt"]), keyfile=str(paths["server_key"]))
    ctx.load_verify_locations(cafile=str(paths["ca_crt"]))
    # 先允许不带客户端证书完成 TLS 握手（配对必须如此），再由 handler 对 /v1/node/* 强制校验证书
    ctx.verify_mode = ssl.CERT_OPTIONAL
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

    meta = {}
    try:
        meta = json.loads(paths["meta"].read_text(encoding="utf-8"))
    except Exception:
        pass
    print(f"ACC Core 已监听 https://{args.host}:{args.port}（TLS≥1.2 + mTLS；CA={paths['ca_crt']}）", flush=True)
    print(f"  数据库：{kernel.db_path()}", flush=True)
    print(f"  服务器证书 SHA-256：{meta.get('server_cert_sha256', 'unknown')}", flush=True)
    print("  设备配对：在 Core 本机运行 acc core pair-code；Node 用 acc node pair 主动出站换取客户端证书。", flush=True)
    print("  入口要求：固定 TCP 可达（Tailscale/Headscale MagicDNS、frp 或临时 TCP 隧道）；不要直接暴露公网 0.0.0.0。", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nACC Core 收到停止信号。", flush=True)
    finally:
        httpd.server_close()
        try:
            conn = kernel.connect()
            kernel.log(conn, "core.stopped", "core", payload={"host": args.host, "port": int(args.port)})
            conn.commit()
            conn.close()
        except Exception:
            pass