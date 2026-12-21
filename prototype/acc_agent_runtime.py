#!/usr/bin/env python3
"""ACC v0.9 Agent 两层运行时：宿主驱动层（默认）+ 可选独立 API 层（v0.9 版本信息同步）。

两层严格分开：
1. 宿主驱动层（hosted，默认可用）：豆包等宿主 Agent 通过 Skill / MCP / CLI 调用 ACC；
   ACC 只做确定性协调内核，不调用任何模型 API，模型成本归宿主。
2. 独立 API 层（standalone_api，显式启用）：`acc agent run` 由 ACC 自己调用用户配置的
   OpenAI 兼容 Chat Completions API，在同一个内核/数据库上作为独立 Agent 运行，不需要其他宿主。

安全与诚实边界：
- 默认零 LLM：不执行 `acc agent run` 就不会发起任何模型调用。
- API Key 只从环境变量读取（默认 `ACC_API_KEY`，可指定环境变量名），不写数据库、不打印、
  不进入事件 payload；模型调用与 token 消耗记录在 `model_calls`。
- 独立 Agent 只能使用窄工具白名单；不能批准审批、核验产物、验收/退回工作项、执行桌面动作、
  修改唤醒命令或执行任意 shell。需要审批只能发起 pending 请求，由用户/宿主决定。
- 仅支持 OpenAI 兼容 `/chat/completions` 协议；除本机回环测试/本地网关外，API 地址必须 HTTPS。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import acc as kernel

VERSION = kernel.ACC_VERSION
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_API_KEY_ENV = "ACC_API_KEY"
DEFAULT_AGENT_ID = "acc-standalone"
MAX_TOOL_OUTPUT = 12000
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ACC_PY = Path(__file__).resolve().parent / "acc.py"


# --------------------------------------------------------------------------- #
# 配置解析（绝不打印/落库 API Key）
# --------------------------------------------------------------------------- #

def _normalize_endpoint(base_url: str) -> str:
    base = (base_url or "").strip()
    if not base:
        raise ValueError("API 地址为空")
    if not re.match(r"^https?://", base, re.IGNORECASE):
        raise ValueError("API 地址必须以 https:// 开头（仅本机回环允许 http://）")
    parts = urlsplit(base)
    if not parts.hostname:
        raise ValueError("API 地址缺少主机名")
    if parts.username or parts.password:
        raise ValueError("API 地址不要内嵌凭据；请通过环境变量提供 API Key")
    if parts.query or parts.fragment:
        raise ValueError("API 地址不要带查询参数或片段")
    if parts.scheme.lower() == "http" and parts.hostname.lower() not in LOOPBACK_HOSTS:
        raise ValueError("独立 API 层只允许 HTTPS；HTTP 仅允许本机回环地址（localhost/127.0.0.1/::1）")
    if parts.scheme.lower() == "https" and not parts.hostname:
        raise ValueError("API 地址无效")
    path = parts.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        path = path + "/chat/completions"
    return urlunsplit(("https" if parts.scheme.lower() == "https" else "http", parts.netloc, path, "", ""))


def _safe_url(endpoint_or_base: str) -> str:
    """去掉 userinfo / query，只展示协议、主机与路径。"""
    try:
        p = urlsplit(endpoint_or_base or "")
        host = p.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if p.port:
            netloc = f"{host}:{p.port}"
        else:
            netloc = host
        return urlunsplit((p.scheme, netloc, p.path, "", ""))
    except Exception:
        return ""


def resolve_config(api_key_env=None, model=None, base_url=None) -> dict:
    key_env = (api_key_env or DEFAULT_API_KEY_ENV).strip() or DEFAULT_API_KEY_ENV
    missing = []
    if not ENV_NAME_RE.match(key_env):
        missing.append("API Key 环境变量名无效（需为合法环境变量名）")
        key_env = DEFAULT_API_KEY_ENV
    base = (base_url if base_url is not None and str(base_url).strip() else
            (os.environ.get("ACC_API_BASE_URL") or DEFAULT_BASE_URL)).strip()
    chosen_model = (model if model is not None and str(model).strip() else
                    (os.environ.get("ACC_API_MODEL") or "")).strip()
    api_key = (os.environ.get(key_env) or "").strip()
    endpoint = ""
    try:
        endpoint = _normalize_endpoint(base)
    except ValueError as exc:
        missing.append(str(exc))
    if not api_key:
        missing.append(f"未设置 API Key（环境变量 {key_env}）")
    if not chosen_model:
        missing.append("未设置模型（--model 或环境变量 ACC_API_MODEL）")
    return {
        "provider": "openai-compatible",
        "base_url": base,
        "safe_base_url": _safe_url(base) if base else "",
        "endpoint": endpoint,
        "api_key": api_key,
        "api_key_env": key_env,
        "api_key_present": bool(api_key),
        "model": chosen_model,
        "configured": not missing,
        "missing": missing,
    }


def _redact(text, secret: str) -> str:
    s = str(text or "")
    if secret and len(secret) >= 3:
        s = s.replace(secret, "***")
    return re.sub(r"\bsk-[A-Za-z0-9_\-]{8,}\b", "sk-***", s)


def _short(value, limit: int = 500) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= limit else s[:limit - 1] + "…"


# --------------------------------------------------------------------------- #
# 窄工具白名单（复用 acc.py CLI；禁止审批决定/验收/桌面执行/任意 shell）
# --------------------------------------------------------------------------- #

def _need(args: dict, *names):
    missing = [n for n in names if args.get(n) is None or str(args.get(n)).strip() == ""]
    if missing:
        raise ValueError("缺少参数：" + "、".join(missing))


def _str(args: dict, name: str, default: str = "") -> str:
    value = args.get(name, default)
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        raise ValueError(f"参数 {name} 必须是字符串")
    return str(value)


def _int_arg(args: dict, name: str) -> int:
    _need(args, name)
    try:
        return int(args[name])
    except (TypeError, ValueError):
        raise ValueError(f"参数 {name} 必须是整数")


def _build_status(a, ctx):
    argv = ["status"]
    work = _str(a, "work")
    if work:
        argv += ["--work", work]
    return argv


def _build_resume(a, ctx):
    _need(a, "work")
    return ["resume", "--work", _str(a, "work"), "--format", "json"]


def _build_work_list(a, ctx):
    return ["work", "list"]


def _build_agent_list(a, ctx):
    return ["agent", "list"]


def _build_approval_list(a, ctx):
    argv = ["approval", "list"]
    for key, flag in (("work", "--work"), ("status", "--status")):
        value = _str(a, key)
        if value:
            if key == "status" and value not in ("pending", "approved", "rejected", "expired", "all"):
                raise ValueError("status 必须是 pending/approved/rejected/expired/all")
            argv += [flag, value]
    return argv


def _build_handoff_show(a, ctx):
    _need(a, "id")
    return ["handoff", "show", "--id", _str(a, "id"), "--format", "json"]


def _build_work_create(a, ctx):
    _need(a, "title", "goal", "acceptance", "reviewer")
    return ["work", "create", "--title", _str(a, "title"), "--goal", _str(a, "goal"),
            "--acceptance", _str(a, "acceptance"), "--reviewer", _str(a, "reviewer")]


def _build_approval_request(a, ctx):
    _need(a, "work", "agent", "action", "scope")
    risk = _str(a, "risk", "medium") or "medium"
    if risk not in ("low", "medium", "high"):
        raise ValueError("risk 必须是 low/medium/high")
    argv = ["approval", "request", "--work", _str(a, "work"), "--agent", _str(a, "agent"),
            "--requested-by", ctx["agent_id"], "--action", _str(a, "action"),
            "--scope", _str(a, "scope"), "--risk", risk]
    payload = _str(a, "payload")
    if payload:
        try:
            obj = json.loads(payload)
        except Exception:
            raise ValueError("payload 必须是合法 JSON 对象字符串")
        if not isinstance(obj, dict):
            raise ValueError("payload 必须是 JSON 对象")
        argv += ["--payload", json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))]
    expires_at = _str(a, "expires_at")
    if expires_at:
        argv += ["--expires-at", expires_at]
    note = _str(a, "note")
    if note:
        argv += ["--note", note]
    return argv


def _build_attempt_progress(a, ctx):
    _need(a, "attempt", "fence")
    argv = ["attempt", "progress", "--attempt", _str(a, "attempt"), "--fence", str(_int_arg(a, "fence"))]
    provided = False
    for key in ("done", "next", "blocked", "note"):
        value = _str(a, key)
        if value:
            argv += [f"--{key}", value]
            provided = True
    if not provided:
        raise ValueError("至少提供 done/next/blocked/note 之一")
    return argv


def _build_attempt_artifact(a, ctx):
    _need(a, "attempt", "fence", "locator")
    kind = _str(a, "kind", "file") or "file"
    argv = ["attempt", "artifact", "--attempt", _str(a, "attempt"), "--fence", str(_int_arg(a, "fence")),
            "--kind", kind, "--locator", _str(a, "locator")]
    desc = _str(a, "desc")
    if desc:
        argv += ["--desc", desc]
    return argv


def _obj(properties=None, required=None):
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }


def _s(desc: str, enum=None):
    out = {"type": "string", "description": desc}
    if enum:
        out["enum"] = enum
    return out


def _i(desc: str):
    return {"type": "integer", "description": desc}


TOOL_SPECS = {
    "acc_status": {
        "description": "查看 ACC 总览，或指定工作项的状态（工作项、Attempt、审批、产物等）。",
        "parameters": _obj({"work": _s("工作项 ID（如 W-1）；省略则看总览")}),
        "build": _build_status,
    },
    "acc_resume": {
        "description": "接手方精简入口：读取某工作项的 resume（约 1–2 KB，含交接、待审批）。",
        "parameters": _obj({"work": _s("工作项 ID")}, ["work"]),
        "build": _build_resume,
    },
    "acc_work_list": {
        "description": "列出全部工作项及状态。",
        "parameters": _obj(),
        "build": _build_work_list,
    },
    "acc_agent_list": {
        "description": "列出已登记 Agent、能力、配额与节点信息。",
        "parameters": _obj(),
        "build": _build_agent_list,
    },
    "acc_approval_list": {
        "description": "列出审批（可按工作项/状态过滤）；只读，不能决定审批。",
        "parameters": _obj({
            "work": _s("工作项 ID"),
            "status": _s("状态过滤", ["pending", "approved", "rejected", "expired", "all"]),
        }),
        "build": _build_approval_list,
    },
    "acc_handoff_show": {
        "description": "读取指定交接包完整 JSON（H-1 等）。",
        "parameters": _obj({"id": _s("交接包 ID，如 H-1")}, ["id"]),
        "build": _build_handoff_show,
    },
    "acc_work_create": {
        "description": "创建一个工作项（不拆解任务），登记目标、验收标准与验收 reviewer。",
        "parameters": _obj({
            "title": _s("标题"),
            "goal": _s("目标"),
            "acceptance": _s("验收标准"),
            "reviewer": _s("验收人 Agent ID，如 doubao"),
        }, ["title", "goal", "acceptance", "reviewer"]),
        "build": _build_work_create,
    },
    "acc_approval_request": {
        "description": "发起一个 pending 审批（只请求，不批准；返回审批号与指纹，需用户/宿主决定）。",
        "parameters": _obj({
            "work": _s("工作项 ID"),
            "agent": _s("被授权 Agent ID"),
            "action": _s("动作，如 wake:workbuddy-2"),
            "scope": _s("作用域，如 work:W-1"),
            "risk": _s("风险", ["low", "medium", "high"]),
            "payload": _s("可选 JSON 对象字符串；desktop.task 策略为 {task, actions(白名单 desktop.screenshot/desktop.click/desktop.type_text/desktop.press_key), max_actions}"),
            "expires_at": _s("可选过期时间 ISO 8601"),
            "note": _s("备注"),
        }, ["work", "agent", "action", "scope"]),
        "build": _build_approval_request,
    },
    "acc_attempt_progress": {
        "description": "记录某次 Attempt 的小步进度（自述，写入后刷新心跳）；仅限归属当前独立 Agent 的 Attempt，需要对应 fence。",
        "parameters": _obj({
            "attempt": _s("Attempt ID，如 A-1"),
            "fence": _i("Attempt fence（fence 不匹配会被内核拒绝）"),
            "done": _s("已完成的小步"),
            "next": _s("下一步"),
            "blocked": _s("阻塞或未知项"),
            "note": _s("自由文本备注"),
        }, ["attempt", "fence"]),
        "build": _build_attempt_progress,
    },
    "acc_attempt_artifact": {
        "description": "登记一个产物（仅 registered，不代表已核验；仅限归属当前独立 Agent 的 Attempt；核验/验收不在本工具权限内）。",
        "parameters": _obj({
            "attempt": _s("Attempt ID"),
            "fence": _i("Attempt fence"),
            "kind": _s("类型，如 file/commit/patch/pr/report/link/snapshot"),
            "locator": _s("产物定位（路径/commit/URL）"),
            "desc": _s("描述"),
        }, ["attempt", "fence", "locator"]),
        "build": _build_attempt_artifact,
    },
}

FORBIDDEN_TOOL_NAMES = [
    "acc_approval_decide", "acc_work_accept", "acc_work_reject", "acc_artifact_verify",
    "acc_executor_act", "acc_wake", "acc_agent_wake_config", "shell/任意命令",
]


def tool_schemas():
    return [
        {"type": "function", "function": {
            "name": name,
            "description": spec["description"],
            "parameters": spec["parameters"],
        }}
        for name, spec in TOOL_SPECS.items()
    ]


def _run_acc_cli(*args, timeout: int = 60):
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    try:
        proc = subprocess.run(
            [sys.executable, str(ACC_PY), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"ERROR: ACC 工具命令超时（{timeout}s）"
    except OSError as exc:
        return 1, f"ERROR: 无法启动 ACC 工具命令：{exc}"
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    text = "\n".join(x for x in (out, err) if x) or "（无输出）"
    if proc.returncode != 0:
        text = "ERROR: " + text
    return proc.returncode, text


def _execute_tool(conn, run_id: str, agent_id: str, work_id, name: str, raw_args) -> tuple[bool, str, bool]:
    """返回 (ok, content_for_model, denied)。"""
    if name not in TOOL_SPECS:
        content = (f"ERROR: 工具 {name} 不在 ACC 独立 Agent 白名单中（禁止审批决定、验收、核验产物、"
                   "桌面执行、唤醒配置或任意 shell）。")
        kernel.log(conn, "agent.tool_denied", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "tool": name, "reason": "not_in_whitelist"})
        conn.commit()
        return False, content, True
    spec = TOOL_SPECS[name]
    if isinstance(raw_args, str):
        raw = raw_args.strip()
        if not raw:
            parsed = {}
        else:
            try:
                parsed = json.loads(raw)
            except Exception as exc:
                content = f"ERROR: 工具参数不是合法 JSON：{exc}"
                kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                           payload={"run": run_id, "tool": name, "ok": False, "error": "invalid_json"})
                conn.commit()
                return False, content, False
    elif raw_args is None:
        parsed = {}
    elif isinstance(raw_args, dict):
        parsed = raw_args
    else:
        parsed = None
    if not isinstance(parsed, dict):
        content = "ERROR: 工具参数必须是 JSON 对象。"
        kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "tool": name, "ok": False, "error": "non_object_args"})
        conn.commit()
        return False, content, False
    ctx = {"agent_id": agent_id, "work_id": work_id, "run_id": run_id}
    # 尝试级归属校验：独立 Agent 只能推进属于自己的 Attempt（fence 仍由内核二次校验）。
    if name in ("acc_attempt_progress", "acc_attempt_artifact"):
        target = parsed.get("attempt")
        row = conn.execute("SELECT agent_id FROM attempts WHERE id=?", (str(target or ""),)).fetchone()
        if not row or row["agent_id"] != agent_id:
            content = (f"ERROR: 权限拒绝——只能更新归属 {agent_id} 的 Attempt；"
                       f"{target or '（空）'} 不存在或属于其他 Agent。")
            kernel.log(conn, "agent.tool_denied", agent_id, work_id=work_id, agent_id=agent_id,
                       payload={"run": run_id, "tool": name, "reason": "attempt_not_owned"})
            conn.commit()
            return False, content, True
    try:
        argv = spec["build"](parsed, ctx)
    except ValueError as exc:
        content = f"ERROR: 工具参数无效：{exc}"
        kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "tool": name, "ok": False, "error": str(exc)[:300]})
        conn.commit()
        return False, content, False
    rc, text = _run_acc_cli(*argv, timeout=60)
    ok = rc == 0
    if len(text) > MAX_TOOL_OUTPUT:
        text = text[:MAX_TOOL_OUTPUT] + "\n…（输出已截断）"
    kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
               payload={"run": run_id, "tool": name, "ok": ok, "arguments": _short(parsed, 600)})
    conn.commit()
    return ok, text, False


# --------------------------------------------------------------------------- #
# OpenAI 兼容 Chat Completions 调用
# --------------------------------------------------------------------------- #

class ApiCallError(Exception):
    def __init__(self, message: str, http_status=None, category: str = "network_error"):
        super().__init__(message)
        self.message = message
        self.http_status = http_status
        self.category = category


def _usage_tokens(usage) -> tuple[int, int, int]:
    if not isinstance(usage, dict):
        return 0, 0, 0
    def _n(key):
        try:
            return max(0, int(usage.get(key) or 0))
        except (TypeError, ValueError):
            return 0
    prompt = _n("prompt_tokens")
    completion = _n("completion_tokens")
    total = _n("total_tokens") or (prompt + completion)
    return prompt, completion, total


def _chat_completion(cfg: dict, messages: list, tools: list, timeout_s: float) -> dict:
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        cfg["endpoint"], data=body, method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
            "User-Agent": f"ACC-Standalone-Agent/{VERSION}",
        },
    )
    t0 = time.time()
    try:
        host = (urlsplit(cfg["endpoint"]).hostname or "").lower()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if host in LOOPBACK_HOSTS else urllib.request.build_opener()
        with opener.open(req, timeout=timeout_s) as resp:
            http_status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(2000).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        msg = _redact(f"HTTP {exc.code}：{detail[:800] or exc.reason}", cfg["api_key"])
        raise ApiCallError(msg, http_status=exc.code, category="http_error")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ApiCallError(_redact(f"网络/超时错误：{reason}", cfg["api_key"]), http_status=None,
                           category="network_error")
    latency_ms = int((time.time() - t0) * 1000)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ApiCallError(f"API 返回的不是合法 JSON：{exc}", http_status=http_status, category="invalid_response")
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ApiCallError("API 响应缺少 choices[0]", http_status=http_status, category="invalid_response")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ApiCallError("API 响应缺少 choices[0].message", http_status=http_status, category="invalid_response")
    return {
        "message": message,
        "usage": data.get("usage") or {},
        "http_status": http_status,
        "latency_ms": latency_ms,
    }


def _record_model_call(conn, run_id, cfg, status, http_status, tokens, latency_ms, error=""):
    p, c, t = tokens
    conn.execute(
        "INSERT INTO model_calls(run_id, ts, provider, model, base_url, purpose, status, http_status,"
        " prompt_tokens, completion_tokens, total_tokens, latency_ms, error)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, kernel.now(), cfg["provider"], cfg["model"], cfg["safe_base_url"], "chat.completions",
         status, http_status, p, c, t, latency_ms, _redact(error, cfg["api_key"])[:1000]),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# 两层状态与运行命令
# --------------------------------------------------------------------------- #

def build_layers(conn=None, api_key_env=None, model=None, base_url=None) -> dict:
    cfg = resolve_config(api_key_env, model, base_url)
    recent = []
    if conn is not None:
        for r in conn.execute(
            "SELECT id, agent_id, work_id, model, status, steps, tool_calls, total_tokens, started_at, ended_at"
            " FROM agent_runs ORDER BY id DESC LIMIT 5"
        ).fetchall():
            recent.append(dict(r))
    return {
        "version": VERSION,
        "layers": {
            "hosted": {
                "id": "hosted",
                "label": "宿主驱动层（默认）",
                "status": "available",
                "default": True,
                "who_drives": "豆包等宿主 Agent 通过 Skill / MCP / CLI 调用 ACC",
                "entry_points": ["Skill (prototype/SKILL.md)", "MCP (prototype/acc_mcp.py)", "CLI (prototype/acc.py)"],
                "acc_role": "确定性协调内核（零 LLM、零 API Key）",
                "api_key_required": False,
                "model_cost_owner": "宿主 Agent",
                "note": "ACC 不调用模型；状态/审批/交接/验收由宿主驱动并经内核约束。",
            },
            "standalone_api": {
                "id": "standalone_api",
                "label": "独立 API Agent 层（显式启用）",
                "status": "configured" if cfg["configured"] else "unconfigured",
                "default": False,
                "who_drives": "ACC 内置最小 Agent loop 直接调用用户配置的 OpenAI 兼容 API",
                "entry_points": ["acc agent run --prompt ..."],
                "acc_role": "独立 Agent（同内核 + 窄工具白名单 + 审计/计量）",
                "api_key_required": True,
                "api_key_env": cfg["api_key_env"],
                "api_key_present": cfg["api_key_present"],
                "provider": cfg["provider"],
                "base_url": cfg["safe_base_url"],
                "model": cfg["model"],
                "missing": cfg["missing"],
                "model_cost_owner": "ACC 独立 API 层（记录在 model_calls，不保存 API Key）",
                "tool_whitelist": list(TOOL_SPECS),
                "forbidden": FORBIDDEN_TOOL_NAMES,
                "audit": {"tables": ["agent_runs", "model_calls", "events"], "stores_api_key": False},
                "note": "只有显式执行 acc agent run 才会调用模型；批准/验收/核验/桌面执行不在工具权限内。",
            },
        },
        "recent_runs": recent,
    }


def cmd_agent_layers(args):
    conn = kernel.connect()
    try:
        out = build_layers(conn, getattr(args, "api_key_env", None), getattr(args, "model", None),
                           getattr(args, "base_url", None))
        if getattr(args, "format", "text") == "json":
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return
        print(f"ACC v{VERSION} Agent 两层能力")
        print("=" * 58)
        h = out["layers"]["hosted"]
        print(f"[1] {h['label']}：{h['status']}（default={h['default']}）")
        print(f"    驱动方：{h['who_drives']}")
        print(f"    入口：{' / '.join(h['entry_points'])}")
        print(f"    模型成本：{h['model_cost_owner']}；API Key 不需要")
        s = out["layers"]["standalone_api"]
        print(f"[2] {s['label']}：{s['status']}（default={s['default']}）")
        print(f"    驱动方：{s['who_drives']}")
        print(f"    入口：{' / '.join(s['entry_points'])}")
        print(f"    配置：provider={s['provider']} base_url={s['base_url'] or '-'} model={s['model'] or '-'} "
              f"api_key_env={s['api_key_env']} key_present={'yes' if s['api_key_present'] else 'no'}")
        if s["missing"]:
            print("    未就绪：" + "；".join(s["missing"]))
        print(f"    工具白名单（{len(s['tool_whitelist'])}）：{', '.join(s['tool_whitelist'])}")
        print(f"    禁止：{', '.join(s['forbidden'])}")
        print(f"    审计：{', '.join(s['audit']['tables'])}（不保存 API Key）")
        if out["recent_runs"]:
            print("    最近独立运行：")
            for r in out["recent_runs"]:
                print(f"      - {r['id']} [{r['status']}] agent={r['agent_id']} work={r['work_id'] or '-'} "
                      f"model={r['model']} steps={r['steps']} tools={r['tool_calls']} tokens={r['total_tokens']}")
    finally:
        conn.close()


def _ensure_agent(conn, agent_id: str):
    row = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
    if row:
        return row
    conn.execute(
        "INSERT INTO agents(id, name, product, plan, managed_by, formats, role, capabilities, note, node_id, wake_command, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (agent_id, "ACC 独立 Agent", "ACC", "free", "acc", "api", "executor", "unknown",
         "v0.8 standalone_api 自动登记（按实际运行记录审计；不自称原生商业 Agent）", None, None, kernel.now()),
    )
    kernel.log(conn, "agent.registered", "acc", agent_id=agent_id,
               payload={"name": "ACC 独立 Agent", "formats": "api", "managed_by": "acc",
                        "capabilities": "unknown", "auto_registered": True, "layer": "standalone_api"})
    conn.commit()
    return conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()


def _message_content_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(x for x in parts if x)
    return str(content)


def cmd_agent_run(args):
    cfg = resolve_config(getattr(args, "api_key_env", None), getattr(args, "model", None),
                         getattr(args, "base_url", None))
    if not cfg["configured"]:
        kernel.die("独立 API Agent 层未就绪：" + "；".join(cfg["missing"]) +
                   "。宿主驱动层（Skill/MCP/CLI）无需 API Key；只有显式 `acc agent run` 才调用模型。")
    try:
        max_steps = int(args.max_steps)
        timeout_s = float(args.timeout)
    except (TypeError, ValueError):
        kernel.die("--max-steps/--timeout 必须是数字。")
    if max_steps < 1 or max_steps > 20:
        kernel.die("--max-steps 范围 1–20。")
    if timeout_s <= 0 or timeout_s > 600:
        kernel.die("--timeout 范围 1–600 秒。")
    prompt = args.prompt
    if prompt == "-":
        prompt = sys.stdin.read()
    if not str(prompt or "").strip():
        kernel.die("需要 --prompt \"...\"（或 --prompt - 从标准输入读取），不能为空。")
    agent_id = (getattr(args, "agent", None) or DEFAULT_AGENT_ID).strip()
    if not agent_id or re.search(r"\s", agent_id):
        kernel.die("--agent 不能含空白字符。")
    work_id = (getattr(args, "work", None) or "").strip() or None
    work_exists = False

    conn = kernel.connect()
    run_id = None
    started = kernel.now()
    final_text = ""
    status = "failed"
    error = ""
    steps = 0
    tool_count = 0
    prompt_tokens = completion_tokens = total_tokens = 0
    call_count = 0
    tool_summaries = []
    try:
        if work_id:
            kernel.get_row(conn, "work_items", work_id, "工作项")
            work_exists = True
        _ensure_agent(conn, agent_id)
        run_id = kernel.next_id(conn, "agent_runs", "RUN")
        conn.execute(
            "INSERT INTO agent_runs(id, ts, agent_id, work_id, layer, provider, model, base_url, api_key_env,"
            " status, steps, tool_calls, prompt_tokens, completion_tokens, total_tokens, final_text, error,"
            " started_at, ended_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, started, agent_id, work_id, "standalone_api", cfg["provider"], cfg["model"],
             cfg["safe_base_url"], cfg["api_key_env"], "running", 0, 0, 0, 0, 0, "", "", started, None),
        )
        kernel.log(conn, "agent.run.started", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "layer": "standalone_api", "provider": cfg["provider"],
                            "model": cfg["model"], "base_url": cfg["safe_base_url"],
                            "api_key_env": cfg["api_key_env"], "max_steps": max_steps})
        conn.commit()

        system_prompt = (
            "你是 ACC 的独立 Agent 层（standalone_api），直接由用户配置的 OpenAI 兼容模型 API 驱动，"
            "不依赖豆包或其他宿主。ACC 内核是确定性协调系统：状态必须来自工具结果，不得编造。\n"
            "规则：\n"
            "1. 先查询再回答；涉及工作项状态时先调用 acc_status / acc_resume 等只读工具。\n"
            "2. 只可使用提供的工具白名单；不得尝试审批决定、验收/退回工作项、核验产物、执行桌面动作、"
            "修改唤醒命令或执行任意 shell。\n"
            "3. 需要审批时只能调用 acc_approval_request 创建 pending 请求，不能自己批准。\n"
            "4. 工具返回 ERROR 时如实说明失败原因，不要假装成功；不要编造用户批准。\n"
            "5. 回答简洁中文；当前 agent_id=" + agent_id + (f"，work_id={work_id}" if work_id else "") + "。"
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": str(prompt)},
        ]
        tools = tool_schemas()

        while steps < max_steps:
            steps += 1
            try:
                resp = _chat_completion(cfg, messages, tools, timeout_s)
            except ApiCallError as exc:
                call_count += 1
                _record_model_call(conn, run_id, cfg, exc.category, exc.http_status, (0, 0, 0), 0, exc.message)
                status = "failed"
                error = exc.message
                final_text = ""
                break
            call_count += 1
            p, c, t = _usage_tokens(resp.get("usage"))
            prompt_tokens += p
            completion_tokens += c
            total_tokens += t
            _record_model_call(conn, run_id, cfg, "ok", resp.get("http_status"), (p, c, t),
                               resp.get("latency_ms", 0), "")
            msg = resp["message"]
            tool_calls = msg.get("tool_calls") or []
            content_text = _message_content_text(msg.get("content"))
            if not tool_calls:
                if not content_text.strip():
                    status = "failed"
                    error = "模型返回空内容且无工具调用"
                else:
                    final_text = content_text
                    status = "completed"
                break

            assistant_msg = {"role": "assistant", "content": content_text, "tool_calls": []}
            pending_calls = []
            for idx, tc in enumerate(tool_calls):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = str(fn.get("name") or "")
                raw_args = fn.get("arguments")
                if raw_args is None:
                    args_json = "{}"
                elif isinstance(raw_args, str):
                    args_json = raw_args
                else:
                    args_json = json.dumps(raw_args, ensure_ascii=False)
                call_id = str(tc.get("id") or f"call_{steps}_{idx}")
                assistant_msg["tool_calls"].append({
                    "id": call_id, "type": "function",
                    "function": {"name": name, "arguments": args_json},
                })
                pending_calls.append((call_id, name, raw_args if raw_args is not None else args_json))
            if not pending_calls:
                status = "failed"
                error = "模型返回了空工具调用列表"
                break
            messages.append(assistant_msg)
            for call_id, name, raw_args in pending_calls:
                tool_count += 1
                ok, content, denied = _execute_tool(conn, run_id, agent_id, work_id if work_exists else None,
                                                     name, raw_args)
                tool_summaries.append({"name": name, "ok": bool(ok), "denied": bool(denied)})
                messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": content})
        else:
            status = "max_steps"
            error = f"达到 max_steps={max_steps} 仍未得到最终回复"

        # 状态收尾（失败也保留已发生的调用/token/工具审计）
        conn.execute(
            "UPDATE agent_runs SET status=?, steps=?, tool_calls=?, prompt_tokens=?, completion_tokens=?,"
            " total_tokens=?, final_text=?, error=?, ended_at=? WHERE id=?",
            (status, steps, tool_count, prompt_tokens, completion_tokens, total_tokens,
             final_text, error[:1000], kernel.now(), run_id),
        )
        event_type = "agent.run.completed" if status == "completed" else "agent.run.failed"
        kernel.log(conn, event_type, agent_id, work_id=work_id if work_exists else None, agent_id=agent_id,
                   payload={"run": run_id, "status": status, "steps": steps, "model_calls": call_count,
                            "tool_calls": tool_count, "total_tokens": total_tokens,
                            "error": error[:500] if error else ""})
        conn.commit()
    except SystemExit:
        raise
    except Exception as exc:
        if run_id:
            err = _redact(str(exc), cfg["api_key"])[:1000]
            conn.execute(
                "UPDATE agent_runs SET status='failed', steps=?, tool_calls=?, prompt_tokens=?, completion_tokens=?,"
                " total_tokens=?, final_text=?, error=?, ended_at=? WHERE id=?",
                (steps, tool_count, prompt_tokens, completion_tokens, total_tokens, final_text, err, kernel.now(), run_id),
            )
            kernel.log(conn, "agent.run.failed", agent_id, work_id=work_id if work_exists else None, agent_id=agent_id,
                       payload={"run": run_id, "status": "failed", "error": err[:500]})
            conn.commit()
        kernel.die("独立 API Agent 运行异常：" + _redact(str(exc), cfg["api_key"]))
    finally:
        conn.close()

    if status != "completed":
        if getattr(args, "format", "text") == "json":
            print(json.dumps({
                "version": VERSION, "run_id": run_id, "layer": "standalone_api", "agent_id": agent_id,
                "work_id": work_id, "status": status, "steps": steps, "model_calls": call_count,
                "tool_calls": tool_summaries, "tokens": {"prompt": prompt_tokens, "completion": completion_tokens,
                                                         "total": total_tokens},
                "final": final_text, "error": error,
            }, ensure_ascii=False, indent=2))
        kernel.die(f"独立 API Agent 运行未完成（run={run_id}, status={status}）：{error}")
    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "version": VERSION, "run_id": run_id, "layer": "standalone_api", "agent_id": agent_id,
            "work_id": work_id, "status": status, "steps": steps, "model_calls": call_count,
            "tool_calls": tool_summaries, "tokens": {"prompt": prompt_tokens, "completion": completion_tokens,
                                                     "total": total_tokens},
            "final": final_text,
        }, ensure_ascii=False, indent=2))
    else:
        print(final_text)
        print(f"\n[ACC standalone_api] run={run_id} agent={agent_id} steps={steps} "
              f"model_calls={call_count} tool_calls={tool_count} tokens={total_tokens}")