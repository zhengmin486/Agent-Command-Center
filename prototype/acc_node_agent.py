#!/usr/bin/env python3
"""ACC v0.9 Sora Node 主动出站 Agent（不监听任何入站端口；复用 v0.7 轮询流量度量，v0.9 版本信息同步）。

职责：
- `acc node pair`：在 PC 本机显式 `--confirm-pc`，用 Core 一次性配对码换取 mTLS 客户端证书；
  证书/私钥/CA 只保存在本机 state-dir（私钥权限 600），并校验 Core 服务器证书与主机名。
- `acc node agent`：主动出站到 Core，定期心跳 + 轮询已批准的 desktop.task 白名单动作；
  在自己本机用现有 `acc_executor.execute()`（pywinauto/Pillow/pywin32）执行并回传结果。
- 本模块不做审批决策；审批、任务策略、上限与事件日志都留在 Core 的 SQLite（唯一真相源）。
- 安全边界：只接受 Core 下发的 desktop.screenshot / click / type_text / press_key；
  本地再次校验白名单、参数与允许动作列表；不执行任意 shell。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import acc as kernel

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
MAX_RESPONSE = 2 * 1024 * 1024


class NodeHTTPError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


def _norm_core_url(raw: str) -> str:
    url = str(raw).strip().rstrip("/")
    if url.startswith("tcp://"):
        url = "https://" + url[len("tcp://"):]
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("--core 必须是 https://host[:port]（TCP 隧道的 tcp://host:port 会自动视为 https://host:port）。")
    return url


def _state_paths(state_dir) -> Path:
    return Path(os.path.expanduser(str(state_dir))).resolve()


def _load_state(state_dir) -> dict:
    d = _state_paths(state_dir)
    f = d / "node.json"
    if not f.exists():
        kernel.die(f"找不到 Node 状态文件：{f}；请先运行 acc node pair。")
    try:
        state = json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:
        kernel.die(f"Node 状态文件损坏：{e}")
    state["_dir"] = str(d)
    return state


def _ssl_context(state: dict) -> ssl.SSLContext:
    d = Path(state["_dir"])
    ca = d / state["ca_cert"]
    cert = d / state["client_cert"]
    key = d / state["client_key"]
    for p in (ca, cert, key):
        if not p.exists():
            kernel.die(f"缺少 Node 凭据文件：{p}；请重新运行 acc node pair。")
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    return ctx


def _https_call(state: dict, method: str, path: str, body=None, timeout=20):
    parsed = urlparse(state["core_url"])
    host = parsed.hostname
    port = parsed.port or 443
    base_path = parsed.path.rstrip("/")
    ctx = _ssl_context(state) if state.get("client_cert") else ssl.create_default_context(
        cafile=str(Path(state["_dir"]) / state["ca_cert"])
    )
    conn = http.client.HTTPSConnection(host, port, context=ctx, timeout=timeout)
    try:
        headers = {"Accept": "application/json", "Connection": "close"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["Content-Length"] = str(len(data))
        conn.request(method, base_path + path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE)
        try:
            obj = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            obj = {"error": raw.decode("utf-8", errors="replace")[:300]}
        if resp.status >= 400:
            msg = obj.get("error") if isinstance(obj, dict) else str(obj)
            raise NodeHTTPError(resp.status, msg or f"request failed ({resp.status})")
        return obj if isinstance(obj, dict) else {"result": obj}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def cmd_node_pair(args):
    if not args.confirm_pc:
        kernel.die("必须在 PC 本机显式加上 --confirm-pc 完成一次性授权；手机审批/Agent 不能代替这一步。")
    if not NODE_ID_RE.match(args.node):
        kernel.die("node_id 只能包含字母、数字、下划线和连字符，长度 1–32。")
    try:
        core_url = _norm_core_url(args.core)
    except ValueError as e:
        kernel.die(str(e))
    ca_path = Path(os.path.expanduser(args.ca_cert)).resolve()
    if not ca_path.exists():
        kernel.die(f"找不到 Core CA 证书：{ca_path}")
    # 配对请求只信任我们指定的 Core 私有 CA（同时做主机名校验）
    ctx = ssl.create_default_context(cafile=str(ca_path))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    parsed = urlparse(core_url)
    conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, context=ctx, timeout=25)
    payload = {
        "node_id": args.node,
        "pair_code": args.pair_code,
        "name": args.name or "",
        "platform": args.platform or "",
        "confirm_pc": True,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        conn.request("POST", parsed.path.rstrip("/") + "/v1/pair", body=data, headers={
            "Content-Type": "application/json; charset=utf-8",
            "Content-Length": str(len(data)),
            "Accept": "application/json",
            "Connection": "close",
        })
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE)
    except Exception as e:
        kernel.die(f"无法连接 Core（{core_url}）：{e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    try:
        obj = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:
        obj = {}
    if resp.status >= 400:
        kernel.die(f"配对失败（HTTP {resp.status}）：{obj.get('error') or raw[:200]!r}")
    cert_pem = obj.get("cert_pem")
    key_pem = obj.get("key_pem")
    ca_pem = obj.get("ca_pem")
    if not (cert_pem and key_pem and ca_pem):
        kernel.die("Core 返回的配对响应缺少证书材料。")
    # 校验 Core 实际签发回来的证书链
    if hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert_pem)).hexdigest() != obj.get("cert_sha256"):
        kernel.die("Core 返回的客户端证书指纹不一致。")
    d = _state_paths(args.state_dir)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    (d / "ca.crt").write_text(ca_pem, encoding="utf-8")
    (d / "client.crt").write_text(cert_pem, encoding="utf-8")
    key_file = d / "client.key"
    key_file.write_text(key_pem, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    state = {
        "version": 1,
        "node_id": obj.get("node_id") or args.node,
        "name": args.name or args.node,
        "platform": args.platform or "",
        "core_url": core_url,
        "ca_cert": "ca.crt",
        "client_cert": "client.crt",
        "client_key": "client.key",
        "confirm_pc": bool(obj.get("confirm_pc")),
        "paired_at": obj.get("paired_at") or kernel.now(),
        "cert_sha256": obj.get("cert_sha256", ""),
    }
    state_file = d / "node.json"
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(state_file, 0o600)
    except OSError:
        pass
    print(f"Node {state['node_id']} 已完成 mTLS 配对：core={core_url}")
    print(f"  状态目录：{d}（client.key 权限 600；node.json 记录 core_url/确认状态）")
    print(f"  证书指纹：{state['cert_sha256'][:16]}…；PC 本机确认：confirm_pc={state['confirm_pc']}")
    print("下一步：")
    print(f"  python prototype/acc.py node agent --state-dir {d} --workdir prototype/.acc-node-out --interval 2")
    print(f"  或先验证连通：python prototype/acc.py node remote-status --state-dir {d}")


def cmd_node_remote_status(args):
    state = _load_state(args.state_dir)
    try:
        me = _https_call(state, "GET", "/v1/node/me", timeout=15)
    except NodeHTTPError as e:
        kernel.die(f"Core 拒绝了当前 Node 证书：{e}")
    except Exception as e:
        kernel.die(f"无法连接 Core：{e}")
    print(json.dumps(me, ensure_ascii=False, indent=2))


def _post_result(state: dict, run_id: str, status: str, result=None, output_path=None, error=None):
    body = {
        "status": status,
        "result": result,
        "output_path": output_path,
        "error": error,
    }
    last = None
    for attempt in range(3):
        try:
            return _https_call(state, "POST", f"/v1/node/jobs/{run_id}/result", body, timeout=30)
        except NodeHTTPError as e:
            # 4xx 不重试（例如证书撤销/参数问题），直接抛出
            if 400 <= e.status < 500:
                raise
            last = e
        except Exception as e:
            last = e
        time.sleep(1.0 + attempt)
    raise last


def _execute_job(state: dict, job: dict, workdir: Path, run_id: str):
    action = str(job.get("action") or "")
    payload = job.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("动作 payload 必须是 JSON 对象。")
    allowed = job.get("allowed_actions")
    if not isinstance(allowed, list) or action not in allowed:
        raise ValueError(f"动作 {action} 不在 Core 本次任务允许列表内。")
    if action not in kernel.EXECUTOR_ACTIONS:
        raise ValueError(f"动作 {action} 不在本地白名单内。")
    kernel.validate_desktop_payload(action, payload)
    if not state.get("confirm_pc"):
        raise ValueError("本机状态未包含 PC --confirm-pc 授权，拒绝执行桌面动作。")
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import acc_executor  # 延迟导入：仅真正执行桌面动作时才需要 pywinauto/Pillow/pywin32
    out = acc_executor.execute(action, payload, str(workdir), run_id)
    result = out.get("result") if isinstance(out, dict) else out
    output_path = out.get("output_path") if isinstance(out, dict) else None
    # 保证可 JSON 序列化
    try:
        json.dumps(result, ensure_ascii=False)
    except Exception:
        result = str(result)
    return result, output_path


def cmd_node_agent(args):
    interval = float(args.interval)
    if interval <= 0:
        kernel.die("--interval 必须大于 0 秒。")
    state = _load_state(args.state_dir)
    if not state.get("confirm_pc"):
        kernel.die("本机状态未包含 PC --confirm-pc 授权；请重新运行 acc node pair ... --confirm-pc。")
    workdir = Path(os.path.expanduser(args.workdir)).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    node_id = state.get("node_id") or "unknown"
    print(f"[node] Node {node_id} 主动出站 Agent 启动：core={state['core_url']}；workdir={workdir}；interval={interval}s", flush=True)
    connected = False
    cycles = 0
    while True:
        cycles += 1
        t0 = time.time()
        try:
            hb = _https_call(state, "POST", "/v1/node/heartbeat", {
                "status": "online",
                "capabilities": list(kernel.EXECUTOR_ACTIONS),
                "meta": {
                    "platform": state.get("platform", ""),
                    "version": kernel.ACC_VERSION,
                    "pc_confirmed": True,
                    "poll_interval_s": interval,
                },
            }, timeout=15)
            if not connected:
                print(f"[node] mTLS 连通 Core：node={hb.get('node_id')} queued={hb.get('queued_runs')} "
                      f"executor_enrolled={hb.get('executor_enrolled')}", flush=True)
                connected = True
            poll = _https_call(state, "POST", "/v1/node/poll", {}, timeout=20)
            jobs = poll.get("jobs") or []
            got = False
            for job in jobs:
                if not isinstance(job, dict):
                    continue
                got = True
                run_id = str(job.get("run_id") or "")
                action = str(job.get("action") or "")
                if not RUN_ID_RE.match(run_id):
                    print(f"[node] 忽略非法 run_id：{run_id!r}", flush=True)
                    continue
                print(f"[node] 执行 {run_id}：{action}（任务授权 {job.get('approval_id')}）", flush=True)
                try:
                    result, output_path = _execute_job(state, job, workdir, run_id)
                except Exception as e:
                    err = f"{type(e).__name__}: {e}"
                    print(f"[node] {run_id} 失败：{err}", flush=True)
                    try:
                        _post_result(state, run_id, "failed", error=err)
                    except Exception as pe:
                        print(f"[node] 回传失败结果也失败：{pe}", flush=True)
                    continue
                try:
                    _post_result(state, run_id, "succeeded", result=result, output_path=output_path)
                    print(f"[node] {run_id} 成功" + (f"：{output_path}" if output_path else ""), flush=True)
                except Exception as pe:
                    print(f"[node] {run_id} 已执行但回传结果失败：{pe}", flush=True)
            if args.once and not got:
                break
        except NodeHTTPError as e:
            if e.status in (401, 403):
                print(f"[node] Core 拒绝认证（{e}）；请确认证书未被撤销，必要时重新配对。", flush=True)
                raise SystemExit(2)
            print(f"[node] HTTP 错误：{e}", flush=True)
            connected = False
        except Exception as e:
            print(f"[node] 连接/心跳失败：{type(e).__name__}: {e}", flush=True)
            connected = False
        if args.once:
            break
        elapsed = time.time() - t0
        time.sleep(max(0.0, interval - elapsed))