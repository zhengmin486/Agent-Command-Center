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
- 独立 Agent 只能使用工具白名单；不能批准审批、核验产物、验收/退回工作项、执行桌面动作、
  修改唤醒命令。需要审批只能发起 pending 请求，由用户/宿主决定。
- v1.10 起补受限工作区通用工具：fs_list / fs_read（只读）、fs_write（写文件）与 shell_run
  （白名单命令），全部限定在 --workspace 目录内；fs_write / shell_run 必须先创建 pending 审批，
  用户批准并消费该审批后才能执行，支持 `acc agent run --resume RUN-id` 继续被审批暂停的运行。
- 仅支持 OpenAI 兼容 `/chat/completions` 协议；除本机回环测试/本地网关外，API 地址必须 HTTPS。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import acc as kernel
import acc_agent_context as agent_ctx
import acc_agent_schema as agent_schema

VERSION = kernel.ACC_VERSION
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_API_KEY_ENV = "ACC_API_KEY"
DEFAULT_AGENT_ID = "acc-standalone"
MAX_TOOL_OUTPUT = 12000
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SENSITIVE_ENV_RE = re.compile(r"(API_KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)
ACC_PY = Path(__file__).resolve().parent / "acc.py"

# v1.10 受限工作区通用工具边界
DEFAULT_ALLOWED_COMMANDS = ("python", "python3", "py", "pytest", "node", "npm", "pnpm", "npx", "git")
MAX_READ_BYTES = 512 * 1024
MAX_READ_LINES = 1000
MAX_WRITE_BYTES = 2 * 1024 * 1024
MAX_SHELL_TIMEOUT = 120
APPROVAL_TTL_SECONDS = 24 * 3600

# OpenAI 兼容 API 的瞬态错误重试（与 minimal-agent-runtime 适配器一致）
RETRYABLE_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504}
DEFAULT_LLM_MAX_RETRIES = 2
DEFAULT_LLM_RETRY_BACKOFF_S = 0.5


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


def _build_continue_request(a, ctx):
    _need(a, "handoff")
    handoff = _str(a, "handoff")
    if a.get("preview") is True:
        return ["continue", "plan", "--handoff", handoff, "--format", "json"]
    argv = ["continue", "request", "--handoff", handoff, "--format", "json",
            "--requested-by", ctx.get("agent_id") or "acc"]
    note = _str(a, "note")
    if note:
        argv += ["--note", note]
    if a.get("ttl_minutes") is not None:
        argv += ["--ttl-minutes", str(_int_arg(a, "ttl_minutes"))]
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


def _b(desc: str):
    return {"type": "boolean", "description": desc}


def _a(desc: str):
    return {"type": "array", "items": {"type": "string"}, "description": desc}


# --------------------------------------------------------------------------- #
# v1.10 受限工作区通用工具（文件读写 + 白名单命令）
# --------------------------------------------------------------------------- #

def resolve_workspace(explicit=None) -> str:
    raw = explicit if explicit is not None and str(explicit).strip() else (os.environ.get("ACC_AGENT_WORKSPACE") or "")
    raw = str(raw).strip() or os.getcwd()
    path = Path(os.path.expanduser(raw)).resolve()
    if not path.exists():
        raise ValueError(f"工作区不存在：{path}")
    if not path.is_dir():
        raise ValueError(f"工作区不是目录：{path}")
    return str(path)


def _is_within(root: Path, target: Path) -> bool:
    try:
        root_s = os.path.normcase(str(root))
        target_s = os.path.normcase(str(target))
        return os.path.commonpath([root_s, target_s]) == root_s
    except ValueError:
        return False


def _workspace_rel(workspace: str, raw, default: str = "") -> tuple[Path, str]:
    value = raw if raw is not None else default
    if not isinstance(value, str):
        raise ValueError("路径必须是字符串")
    value = value.strip() or default
    if "\x00" in value:
        raise ValueError("路径包含非法字符")
    root = Path(workspace).resolve()
    target = (root / value).resolve(strict=False)
    if not _is_within(root, target):
        raise PermissionError(f"路径越界：{value}（只允许访问工作区 {root} 内的路径）")
    rel = os.path.relpath(str(target), str(root)).replace(os.sep, "/")
    return target, rel


def _allowed_commands() -> list[str]:
    raw = os.environ.get("ACC_AGENT_ALLOWED_COMMANDS")
    if raw is not None and raw.strip():
        items = [x.strip().lower() for x in raw.split(",") if x.strip()]
    else:
        items = list(DEFAULT_ALLOWED_COMMANDS)
    out = []
    for item in items:
        name = item
        for suffix in (".exe", ".cmd", ".bat"):
            if name.endswith(suffix):
                name = name[:-len(suffix)]
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out


def _decode_output(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _tool_fs_list(a, ctx):
    target, rel = _workspace_rel(ctx["workspace"], a.get("path"), ".")
    if not target.exists():
        raise ValueError(f"目录不存在：{rel}")
    if not target.is_dir():
        raise ValueError(f"不是目录：{rel}")
    limit = 200
    entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    lines = [f"工作区目录 {rel}（共 {len(entries)} 项，最多显示 {limit} 项）："]
    for p in entries[:limit]:
        if p.is_symlink():
            kind = "link"
        elif p.is_dir():
            kind = "dir"
        else:
            kind = "file"
        size = ""
        if kind == "file":
            try:
                size = f"\t{p.stat().st_size}"
            except OSError:
                size = ""
        child_rel = os.path.relpath(str(p), str(Path(ctx["workspace"]).resolve())).replace(os.sep, "/")
        lines.append(f"{kind}\t{child_rel}{size}")
    if len(entries) > limit:
        lines.append(f"…还有 {len(entries) - limit} 项未显示")
    return True, "\n".join(lines)


def _tool_fs_read(a, ctx):
    if not isinstance(a.get("path"), str) or not a.get("path").strip():
        raise ValueError("缺少参数：path")
    target, rel = _workspace_rel(ctx["workspace"], a.get("path"))
    if not target.exists():
        raise ValueError(f"文件不存在：{rel}")
    if target.is_dir():
        raise ValueError(f"是目录不是文件：{rel}；请用 fs_list 查看目录")
    start_line = a.get("start_line", 1)
    max_lines = a.get("max_lines", 200)
    if isinstance(start_line, bool) or not isinstance(start_line, int) or start_line < 1:
        raise ValueError("start_line 必须是 >=1 的整数")
    if isinstance(max_lines, bool) or not isinstance(max_lines, int) or not (1 <= max_lines <= MAX_READ_LINES):
        raise ValueError(f"max_lines 必须是 1–{MAX_READ_LINES} 的整数")
    with target.open("rb") as f:
        data = f.read(MAX_READ_BYTES + 1)
    truncated = len(data) > MAX_READ_BYTES
    data = data[:MAX_READ_BYTES]
    if b"\x00" in data[:8192]:
        raise ValueError(f"二进制文件不支持用 fs_read 读取：{rel}")
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    start_idx = start_line - 1
    selected = lines[start_idx:start_idx + max_lines]
    if start_idx >= total:
        body = "（起始行超出文件总行数）"
    else:
        end_line = start_idx + len(selected)
        body = "\n".join(f"{start_line + i}: {line}" for i, line in enumerate(selected))
        header = (f"文件 {rel}（共 {total} 行；显示第 {start_line}-{end_line} 行"
                  + ("；文件过大已截断" if truncated else "") + "）：")
        body = header + "\n" + body
    return True, body


def _prepare_fs_write(a, ctx):
    if not isinstance(a.get("path"), str) or not a.get("path").strip():
        raise ValueError("缺少参数：path")
    content = a.get("content")
    if not isinstance(content, str):
        raise ValueError("content 必须是字符串")
    create_dirs = a.get("create_dirs", True)
    if not isinstance(create_dirs, bool):
        raise ValueError("create_dirs 必须是布尔值")
    target, rel = _workspace_rel(ctx["workspace"], a.get("path"))
    if rel == ".":
        raise ValueError("path 不能是工作区根目录")
    if target.exists() and target.is_dir():
        raise ValueError(f"目标路径是目录：{rel}")
    parent = target.parent
    if not create_dirs and not parent.exists():
        raise ValueError(f"父目录不存在：{parent}（可设置 create_dirs=true）")
    if parent.exists() and not parent.is_dir():
        raise ValueError(f"父路径不是目录：{parent}")
    data = content.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise ValueError(f"内容过大（{len(data)} 字节，最多 {MAX_WRITE_BYTES} 字节）")
    digest = hashlib.sha256(data).hexdigest()
    payload = {
        "tool": "fs_write",
        "workspace": ctx["workspace"],
        "path": rel,
        "content_bytes": len(data),
        "content_sha256": digest,
        "create_dirs": create_dirs,
        "preview": content[:200],
    }
    return {
        "action": "agent.fs.write",
        "risk": "medium",
        "scope": f"workspace:{rel}",
        "payload": payload,
        "summary": f"写入文件 {rel}（{len(data)} 字节，sha256={digest[:12]}…）",
        "target": str(target),
        "rel": rel,
        "content": content,
        "digest": digest,
        "bytes": len(data),
        "create_dirs": create_dirs,
    }


def _tool_fs_write(prepared, ctx):
    target = Path(prepared["target"])
    if prepared["create_dirs"]:
        target.parent.mkdir(parents=True, exist_ok=True)
    data = prepared["content"].encode("utf-8")
    target.write_bytes(data)
    return True, f"已写入 {prepared['rel']}（{len(data)} 字节，sha256={prepared['digest']}）。"


def _prepare_shell_run(a, ctx):
    argv = a.get("argv")
    if not isinstance(argv, list) or not argv or any(not isinstance(x, str) for x in argv):
        raise ValueError("argv 必须是非空字符串数组，如 [\"python\", \"--version\"]")
    if len(argv) > 64:
        raise ValueError("argv 参数过多（最多 64 项）")
    if any(not x or "\x00" in x for x in argv):
        raise ValueError("argv 不能含空字符串或非法字符")
    if any(len(x) > 4000 for x in argv):
        raise ValueError("argv 单个参数过长（最多 4000 字符）")
    cmd = argv[0].strip()
    if os.path.basename(cmd) != cmd or "/" in cmd or "\\" in cmd or ":" in cmd:
        raise ValueError("命令名不能带路径或盘符；只允许白名单内的命令名")
    norm = cmd.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if norm.endswith(suffix):
            norm = norm[:-len(suffix)]
    allowed = _allowed_commands()
    if norm not in allowed:
        raise ValueError(f"命令 {cmd} 不在白名单内（允许：{', '.join(allowed)}；可用 ACC_AGENT_ALLOWED_COMMANDS 配置）")
    cwd, rel_cwd = _workspace_rel(ctx["workspace"], a.get("cwd"), ".")
    if not cwd.exists() or not cwd.is_dir():
        raise ValueError(f"cwd 不是工作区内的目录：{rel_cwd}")
    timeout_s = a.get("timeout_s", 30)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or not (1 <= timeout_s <= MAX_SHELL_TIMEOUT):
        raise ValueError(f"timeout_s 必须是 1–{MAX_SHELL_TIMEOUT} 的整数")
    exe = shutil.which(cmd)
    if not exe:
        raise ValueError(f"命令 {cmd} 在本机不可用（PATH 中未找到）")
    payload = {
        "tool": "shell_run",
        "workspace": ctx["workspace"],
        "cwd": rel_cwd,
        "argv": list(argv),
        "timeout_s": timeout_s,
    }
    return {
        "action": "agent.shell.run",
        "risk": "high",
        "scope": f"workspace:{rel_cwd}",
        "payload": payload,
        "summary": f"执行命令：{' '.join(argv[:8])}{' …' if len(argv) > 8 else ''}（cwd={rel_cwd}，超时 {timeout_s}s）",
        "exe": exe,
        "argv": list(argv),
        "cwd": str(cwd),
        "rel_cwd": rel_cwd,
        "timeout_s": timeout_s,
    }


def _tool_shell_run(prepared, ctx):
    env = {}
    key_env = ctx.get("api_key_env") or DEFAULT_API_KEY_ENV
    for k, v in os.environ.items():
        if k == key_env or SENSITIVE_ENV_RE.search(k):
            continue
        env[k] = v
    env["ACC_AGENT_WORKSPACE"] = ctx["workspace"]
    env.setdefault("PYTHONIOENCODING", "utf-8")
    kwargs = {}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            [prepared["exe"], *prepared["argv"][1:]],
            cwd=prepared["cwd"], env=env, shell=False,
            capture_output=True, timeout=prepared["timeout_s"], **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        out = _decode_output(exc.stdout or b"")
        err = _decode_output(exc.stderr or b"")
        text = (f"ERROR: 命令超时（{prepared['timeout_s']}s）。\nSTDOUT:\n{out[-4000:] or '（空）'}\n"
                f"STDERR:\n{err[-4000:] or '（空）'}")
        return False, text
    except OSError as exc:
        return False, f"ERROR: 无法启动命令：{exc}"
    out = _decode_output(proc.stdout or b"")
    err = _decode_output(proc.stderr or b"")
    if len(out) > 8000:
        out = out[:8000] + "\n…（stdout 已截断）"
    if len(err) > 4000:
        err = err[:4000] + "\n…（stderr 已截断）"
    text = f"exit_code={proc.returncode}\nSTDOUT:\n{out or '（空）'}\nSTDERR:\n{err or '（空）'}"
    return proc.returncode == 0, text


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
    "acc_continue_request": {
        "description": "为已有交接包创建续接派发计划（continue request）：按目标 Agent 能力选择 control/wake_command/manual；可自动派发时只创建 pending 的 takeover.continue 审批，不能批准也不能执行派发（需用户批准后由宿主运行 acc continue sweep 或 takeover apply）。preview=true 只预览模式与提示词哈希，不写库不建审批。",
        "parameters": _obj({
            "handoff": _s("交接包 ID，如 H-1"),
            "preview": _b("仅预览接续模式与提示词哈希（默认 false）"),
            "note": _s("可选备注"),
            "ttl_minutes": _i("审批有效期分钟数（默认沿用内核设置）"),
        }, ["handoff"]),
        "build": _build_continue_request,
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
    "fs_list": {
        "description": "列出受限工作区内的目录（只读，最多 200 项）。path 为工作区相对路径，默认当前目录。",
        "parameters": _obj({"path": _s("工作区内相对目录路径，默认 .")}),
        "handler": _tool_fs_list,
    },
    "fs_read": {
        "description": "读取受限工作区内的文本文件（只读，按行返回，最多 512KB / 1000 行）。",
        "parameters": _obj({
            "path": _s("工作区内相对文件路径"),
            "start_line": _i("起始行号（从 1 开始，默认 1）"),
            "max_lines": _i("最多读取行数（1–1000，默认 200）"),
        }, ["path"]),
        "handler": _tool_fs_read,
    },
    "fs_write": {
        "description": "写入受限工作区内的文本文件（创建/覆盖）。属于副作用操作：会先创建 pending 审批并暂停运行，用户批准后执行 acc agent run --resume RUN-id 才会真正写入。",
        "parameters": _obj({
            "path": _s("工作区内相对文件路径"),
            "content": _s("要写入的完整文本内容（UTF-8）"),
            "create_dirs": _b("父目录不存在时是否自动创建（默认 true）"),
        }, ["path", "content"]),
        "prepare": _prepare_fs_write,
        "handler": _tool_fs_write,
    },
    "shell_run": {
        "description": "在受限工作区内执行白名单命令（不经过 shell，argv 数组传参）。属于高风险副作用操作：会先创建 pending 审批并暂停运行，用户批准后执行 acc agent run --resume RUN-id 才会真正运行；子进程环境已剔除 API Key/Token 等敏感变量。",
        "parameters": _obj({
            "argv": _a("命令与参数数组，如 [\"python\", \"-c\", \"print(1)\"] 或 [\"git\", \"status\"]"),
            "cwd": _s("工作区内工作目录，默认 ."),
            "timeout_s": _i("超时秒数（1–120，默认 30）"),
        }, ["argv"]),
        "prepare": _prepare_shell_run,
        "handler": _tool_shell_run,
    },
}

FORBIDDEN_TOOL_NAMES = [
    "acc_approval_decide", "acc_work_accept", "acc_work_reject", "acc_artifact_verify",
    "acc_executor_act", "acc_wake", "acc_agent_wake_config", "任意未在白名单内的命令/绕过审批的写操作",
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


def _find_or_create_approval(conn, run_id: str, agent_id: str, work_id, action: str, scope: str,
                             risk: str, payload_obj: dict, summary: str) -> dict:
    """查找同一动作的已批准（一次性消费）或 pending 审批；没有则创建 pending。"""
    payload_text = kernel.canonical_payload(payload_obj)
    try:
        kernel.expire_approvals(conn)
    except Exception:
        pass
    now = kernel.now()
    rows = conn.execute(
        "SELECT * FROM approvals WHERE agent_id=? AND action=? AND status IN ('approved','pending')"
        " AND consumed_at IS NULL ORDER BY CASE status WHEN 'approved' THEN 0 ELSE 1 END, id",
        (agent_id, action),
    ).fetchall()
    for r in rows:
        if r["scope"] != scope or r["risk"] != risk or (r["payload"] or "") != payload_text:
            continue
        if (r["work_id"] or None) != (work_id or None):
            continue
        if r["expires_at"]:
            try:
                expired = kernel.parse_iso_dt(r["expires_at"]) <= datetime.now(timezone.utc)
            except Exception:
                expired = False
            if expired:
                if r["status"] == "approved":
                    conn.execute("UPDATE approvals SET status='expired' WHERE id=? AND status='approved'", (r["id"],))
                    kernel.log(conn, "approval.expired", "acc", work_id=r["work_id"], agent_id=agent_id,
                               payload={"approval": r["id"], "expires_at": r["expires_at"]})
                    conn.commit()
                continue
        if r["status"] == "approved":
            cur = conn.execute(
                "UPDATE approvals SET consumed_at=?, consumed_by=? WHERE id=? AND status='approved' AND consumed_at IS NULL",
                (now, run_id, r["id"]),
            )
            if cur.rowcount == 1:
                kernel.log(conn, "approval.consumed", agent_id, work_id=r["work_id"], agent_id=agent_id,
                           payload={"approval": r["id"], "by": run_id, "via": "agent.tool", "action": action})
                conn.commit()
                return {"approved": True, "id": r["id"], "action": action, "scope": scope, "risk": risk,
                        "fingerprint": r["fingerprint"], "summary": summary}
            continue
        return {"approved": False, "id": r["id"], "action": action, "scope": scope, "risk": risk,
                "fingerprint": r["fingerprint"], "summary": summary}
    rej = conn.execute(
        "SELECT * FROM approvals WHERE agent_id=? AND action=? AND status='rejected' AND scope=? AND risk=?"
        " AND COALESCE(payload,'')=? AND COALESCE(work_id,'')=? ORDER BY id DESC LIMIT 1",
        (agent_id, action, scope, risk, payload_text, work_id or ""),
    ).fetchone()
    if rej:
        return {"approved": False, "rejected": True, "id": rej["id"], "action": action, "scope": scope,
                "risk": risk, "fingerprint": rej["fingerprint"], "summary": summary}
    expires_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + APPROVAL_TTL_SECONDS))
    fp = kernel.approval_fingerprint(work_id, None, agent_id, action, scope, risk, expires_at, payload_text)
    apid = kernel.next_id(conn, "approvals", "AP")
    note = "独立 Agent 通用工具动作，等待用户批准"
    conn.execute(
        "INSERT INTO approvals(id, work_id, attempt_id, agent_id, action, scope, payload, risk, fingerprint,"
        " status, expires_at, note, requested_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (apid, work_id, None, agent_id, action, scope, payload_text, risk, fp,
         "pending", expires_at, note, agent_id, now),
    )
    kernel.log(conn, "approval.requested", agent_id, work_id=work_id, agent_id=agent_id,
               payload={"approval": apid, "action": action, "scope": scope, "risk": risk, "fingerprint": fp,
                        "expires_at": expires_at, "note": note, "payload": payload_text, "via": "agent.tool"})
    conn.commit()
    return {"approved": False, "id": apid, "action": action, "scope": scope, "risk": risk,
            "fingerprint": fp, "summary": summary}


def _execute_tool(conn, run_id: str, agent_id: str, work_id, name: str, raw_args, ctx=None) -> tuple[bool, str, bool]:
    """返回 (ok, content_for_model, denied)。"""
    if name not in TOOL_SPECS:
        content = (f"ERROR: 工具 {name} 不在 ACC 独立 Agent 白名单中（禁止审批决定、验收、核验产物、"
                   "桌面执行、唤醒配置、非白名单命令或绕过审批的写操作）。")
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
    try:
        agent_schema.validate_arguments(spec["parameters"], parsed)
    except ValueError as exc:
        content = f"ERROR: 工具参数校验失败：{exc}"
        kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "tool": name, "ok": False, "error": "invalid_arguments",
                            "detail": str(exc)[:300]})
        conn.commit()
        return False, content, False
    if ctx is None:
        ctx = {}
    ctx.setdefault("agent_id", agent_id)
    ctx.setdefault("work_id", work_id)
    ctx.setdefault("run_id", run_id)
    ctx.setdefault("waiting_approvals", [])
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
    # 需要审批的副作用通用工具：先校验参数/路径边界，再查找或创建 pending 审批。
    if "prepare" in spec:
        try:
            prepared = spec["prepare"](parsed, ctx)
        except Exception as exc:
            content = f"ERROR: 工具参数无效或越界：{exc}"
            kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                       payload={"run": run_id, "tool": name, "ok": False, "error": str(exc)[:300]})
            conn.commit()
            return False, content, False
        approval = _find_or_create_approval(
            conn, run_id, agent_id, work_id, prepared["action"], prepared["scope"], prepared["risk"],
            prepared["payload"], prepared["summary"],
        )
        if approval.get("rejected"):
            content = (f"ERROR: 用户已拒绝此操作（审批 {approval['id']}）：{prepared['summary']}。"
                       "不要再次尝试同一操作；请向用户说明或调整方案。")
            kernel.log(conn, "agent.tool_denied", agent_id, work_id=work_id, agent_id=agent_id,
                       payload={"run": run_id, "tool": name, "reason": "approval_rejected",
                                "approval": approval["id"], "arguments": _short(parsed, 600)})
            conn.commit()
            return False, content, True
        if not approval["approved"]:
            item = {
                "approval_id": approval["id"], "action": approval["action"], "scope": approval["scope"],
                "risk": approval["risk"], "fingerprint": approval["fingerprint"],
                "summary": approval["summary"], "payload": prepared["payload"],
            }
            if not any(x["approval_id"] == item["approval_id"] for x in ctx["waiting_approvals"]):
                ctx["waiting_approvals"].append(item)
            content = (
                f"WAITING_APPROVAL: 操作「{prepared['summary']}」需要用户批准，尚未执行。"
                f"已创建/复用 pending 审批 {approval['id']}（action={approval['action']}，risk={approval['risk']}，"
                f"fingerprint={approval['fingerprint']}）。请提示用户运行 acc approval ask --id {approval['id']}，"
                f"用户回复「批准」后执行 acc approval reply --id {approval['id']} --reply \"批准\" "
                f"--fingerprint {approval['fingerprint']}，再运行 acc agent run --resume {run_id} 继续。"
                "不要声称操作已执行或已获批准。"
            )
            kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                       payload={"run": run_id, "tool": name, "ok": False, "approval_pending": approval["id"],
                                "arguments": _short(parsed, 600)})
            conn.commit()
            return False, content, False
        try:
            ok, text = spec["handler"](prepared, ctx)
            ok = bool(ok)
        except Exception as exc:
            ok, text = False, f"ERROR: 工具执行失败：{exc}"
        if len(text) > MAX_TOOL_OUTPUT:
            text = text[:MAX_TOOL_OUTPUT] + "\n…（输出已截断）"
        kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "tool": name, "ok": ok, "approval": approval["id"],
                            "arguments": _short(parsed, 600)})
        conn.commit()
        return ok, text, False
    # 只读通用工具（fs_list / fs_read）：无需审批，但仍受工作区边界约束。
    if "handler" in spec:
        try:
            ok, text = spec["handler"](parsed, ctx)
            ok = bool(ok)
        except Exception as exc:
            content = f"ERROR: 工具参数无效或越界：{exc}"
            kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                       payload={"run": run_id, "tool": name, "ok": False, "error": str(exc)[:300]})
            conn.commit()
            return False, content, False
        if len(text) > MAX_TOOL_OUTPUT:
            text = text[:MAX_TOOL_OUTPUT] + "\n…（输出已截断）"
        kernel.log(conn, "agent.tool_called", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"run": run_id, "tool": name, "ok": ok, "arguments": _short(parsed, 600)})
        conn.commit()
        return ok, text, False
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


def _extract_reasoning(raw_message) -> str | None:
    """DeepSeek/Qwen 用 reasoning_content，部分兼容网关用 reasoning；只存不回传。"""
    if not isinstance(raw_message, dict):
        return None
    for key in ("reasoning_content", "reasoning"):
        value = raw_message.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _retry_settings() -> tuple[int, float]:
    try:
        retries = int(os.environ.get("ACC_LLM_MAX_RETRIES", str(DEFAULT_LLM_MAX_RETRIES)))
    except (TypeError, ValueError):
        retries = DEFAULT_LLM_MAX_RETRIES
    try:
        backoff = float(os.environ.get("ACC_LLM_RETRY_BACKOFF", str(DEFAULT_LLM_RETRY_BACKOFF_S)))
    except (TypeError, ValueError):
        backoff = DEFAULT_LLM_RETRY_BACKOFF_S
    return max(0, min(retries, 5)), max(0.0, backoff)


def _chat_completion(cfg: dict, messages: list, tools: list, timeout_s: float) -> dict:
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    host = (urlsplit(cfg["endpoint"]).hostname or "").lower()
    max_retries, backoff_s = _retry_settings()
    attempts = max_retries + 1
    last_error = None
    for attempt in range(attempts):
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
            last_error = ApiCallError(msg, http_status=exc.code, category="http_error")
            if exc.code not in RETRYABLE_STATUS_CODES or attempt == attempts - 1:
                raise last_error
            time.sleep(backoff_s * (2 ** attempt))
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            msg = _redact(f"网络/超时错误：{reason}", cfg["api_key"])
            last_error = ApiCallError(msg, http_status=None, category="network_error")
            if attempt == attempts - 1:
                raise last_error
            time.sleep(backoff_s * (2 ** attempt))
            continue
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
    raise last_error or ApiCallError("API 调用失败", category="network_error")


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
                "workspace": {
                    "default": "cwd",
                    "env": "ACC_AGENT_WORKSPACE",
                    "cli": "--workspace",
                    "approval_required_tools": ["fs_write", "shell_run"],
                    "readonly_tools": ["fs_list", "fs_read"],
                    "allowed_commands": _allowed_commands(),
                },
                "audit": {"tables": ["agent_runs", "model_calls", "events"], "stores_api_key": False},
                "note": "只有显式执行 acc agent run 才会调用模型；批准/验收/核验/桌面执行不在工具权限内；通用工具限定在工作区，写文件/执行命令需先创建 pending 审批并消费批准。",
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
        print(f"    通用工具工作区：--workspace / ACC_AGENT_WORKSPACE（默认当前目录）；需审批：{', '.join(s['workspace']['approval_required_tools'])}")
        print(f"    命令白名单：{', '.join(s['workspace']['allowed_commands'])}（可用 ACC_AGENT_ALLOWED_COMMANDS 覆盖）")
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


def _system_prompt_for(agent_id: str, work_id, workspace: str) -> str:
    allowed = ", ".join(_allowed_commands())
    return (
        "你是 ACC 的独立 Agent 层（standalone_api），直接由用户配置的 OpenAI 兼容模型 API 驱动，"
        "不依赖豆包或其他宿主。ACC 内核是确定性协调系统：状态必须来自工具结果，不得编造。\n"
        "规则：\n"
        "1. 先查询再回答；涉及工作项状态时先调用 acc_status / acc_resume 等只读工具。\n"
        "2. 只可使用提供的工具白名单；不得尝试审批决定、验收/退回工作项、核验产物、执行桌面动作、修改唤醒命令。\n"
        "3. 通用工具（fs_list/fs_read/fs_write/shell_run）只能访问工作区内的路径：当前工作区=" + workspace + "。\n"
        "   fs_list/fs_read 只读直接用；fs_write 与 shell_run 是副作用/高风险动作，会创建 pending 审批并暂停运行，"
        "用户批准后按提示执行 acc agent run --resume <RUN> 继续；绝不要声称未执行的动作已成功。\n"
        "   shell_run 不经过 shell，必须用 argv 数组，只允许命令名：" + allowed + "。\n"
        "4. 需要 ACC 审批时只能调用 acc_approval_request 创建 pending 请求，不能自己批准。\n"
        "5. 工具返回 ERROR / WAITING_APPROVAL 时如实说明失败或等待原因，不要编造用户批准。\n"
        "6. 回答简洁中文；当前 agent_id=" + agent_id + (f"，work_id={work_id}" if work_id else "") + "。"
    )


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

    resume_id = (getattr(args, "resume", None) or "").strip()
    prompt = getattr(args, "prompt", None)
    if prompt == "-":
        prompt = sys.stdin.read()
    prompt = str(prompt or "")
    explicit_ws = getattr(args, "workspace", None)
    if not resume_id and not prompt.strip():
        kernel.die("需要 --prompt \"...\"（或 --prompt - 从标准输入读取），或使用 --resume RUN-id 继续等待审批的运行。")
    if resume_id and prompt.strip():
        kernel.die("--resume 时不要再传 --prompt；继续同一运行的对话记录即可。")
    requested_agent = (getattr(args, "agent", None) or "").strip()
    if requested_agent and re.search(r"\s", requested_agent):
        kernel.die("--agent 不能含空白字符。")
    agent_id = requested_agent or DEFAULT_AGENT_ID
    work_id = (getattr(args, "work", None) or "").strip() or None
    workspace = ""
    if not resume_id:
        try:
            workspace = resolve_workspace(explicit_ws)
        except ValueError as exc:
            kernel.die(str(exc))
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
    last_ctx_stats = None
    messages = []
    ctx = {"waiting_approvals": []}
    try:
        if resume_id:
            row = conn.execute("SELECT * FROM agent_runs WHERE id=?", (resume_id,)).fetchone()
            if row is None:
                kernel.die(f"独立 API Agent 运行不存在：{resume_id}")
            if row["status"] != "waiting_approval":
                kernel.die(f"只能 --resume waiting_approval 的运行；{resume_id} 当前状态为 {row['status']}。")
            if requested_agent and requested_agent != row["agent_id"]:
                kernel.die(f"--agent 与运行记录不一致：{requested_agent} != {row['agent_id']}")
            if work_id and row["work_id"] and work_id != row["work_id"]:
                kernel.die(f"--work 与运行记录不一致：{work_id} != {row['work_id']}")
            agent_id = row["agent_id"]
            work_id = row["work_id"]
            if work_id:
                kernel.get_row(conn, "work_items", work_id, "工作项")
                work_exists = True
            stored_ws = row["workspace"] or resolve_workspace(None)
            if explicit_ws is not None and str(explicit_ws).strip():
                try:
                    given_ws = resolve_workspace(explicit_ws)
                except ValueError as exc:
                    kernel.die(str(exc))
                if given_ws != stored_ws:
                    kernel.die("--resume 的 --workspace 与原运行不一致；审批与工作区边界绑定，不能切换。")
            workspace = stored_ws
            try:
                messages = json.loads(row["transcript"] or "[]")
            except Exception:
                messages = None
            if not isinstance(messages, list) or not messages:
                kernel.die(f"运行 {resume_id} 缺少可恢复的对话记录（transcript）。")
            run_id = resume_id
            started = row["started_at"] or started
            steps = int(row["steps"] or 0)
            tool_count = int(row["tool_calls"] or 0)
            prompt_tokens = int(row["prompt_tokens"] or 0)
            completion_tokens = int(row["completion_tokens"] or 0)
            total_tokens = int(row["total_tokens"] or 0)
            conn.execute("UPDATE agent_runs SET status='running', error='', ended_at=NULL WHERE id=?", (run_id,))
            kernel.log(conn, "agent.run.resumed", agent_id, work_id=work_id if work_exists else None, agent_id=agent_id,
                       payload={"run": run_id, "workspace": workspace, "steps": steps, "model": cfg["model"],
                                "base_url": cfg["safe_base_url"]})
            conn.commit()
        else:
            if work_id:
                kernel.get_row(conn, "work_items", work_id, "工作项")
                work_exists = True
            _ensure_agent(conn, agent_id)
            run_id = kernel.next_id(conn, "agent_runs", "RUN")
            conn.execute(
                "INSERT INTO agent_runs(id, ts, agent_id, work_id, layer, provider, model, base_url, api_key_env,"
                " status, steps, tool_calls, prompt_tokens, completion_tokens, total_tokens, final_text, error,"
                " started_at, ended_at, workspace, transcript) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, started, agent_id, work_id, "standalone_api", cfg["provider"], cfg["model"],
                 cfg["safe_base_url"], cfg["api_key_env"], "running", 0, 0, 0, 0, 0, "", "", started, None,
                 workspace, None),
            )
            kernel.log(conn, "agent.run.started", agent_id, work_id=work_id, agent_id=agent_id,
                       payload={"run": run_id, "layer": "standalone_api", "provider": cfg["provider"],
                                "model": cfg["model"], "base_url": cfg["safe_base_url"],
                                "api_key_env": cfg["api_key_env"], "max_steps": max_steps,
                                "workspace": workspace})
            conn.commit()
            messages = [
                {"role": "system", "content": _system_prompt_for(agent_id, work_id, workspace)},
                {"role": "user", "content": prompt},
            ]

        ctx = {"agent_id": agent_id, "work_id": work_id if work_exists else None, "run_id": run_id,
               "workspace": workspace, "api_key_env": cfg["api_key_env"], "waiting_approvals": []}
        tools = tool_schemas()

        while steps < max_steps:
            steps += 1
            # 只把预算内的上下文子集发给模型；完整 transcript 仍持久化用于审计与恢复
            try:
                if messages and messages[0].get("role") == "system":
                    sys_prompt, history = str(messages[0].get("content") or ""), messages[1:]
                else:
                    sys_prompt, history = _system_prompt_for(agent_id, work_id, workspace), list(messages)
                model_messages, last_ctx_stats = agent_ctx.build_context(
                    sys_prompt, history, **agent_ctx.config_from_env())
            except Exception:
                model_messages, last_ctx_stats = messages, None
            try:
                resp = _chat_completion(cfg, model_messages, tools, timeout_s)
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
            reasoning_text = _extract_reasoning(msg)
            tool_calls = msg.get("tool_calls") or []
            content_text = _message_content_text(msg.get("content"))
            if not tool_calls:
                if not content_text.strip():
                    status = "failed"
                    error = "模型返回空内容且无工具调用"
                else:
                    assistant_final = {"role": "assistant", "content": content_text}
                    if reasoning_text:
                        assistant_final["reasoning"] = reasoning_text
                    messages.append(assistant_final)
                    final_text = content_text
                    status = "completed"
                break

            assistant_msg = {"role": "assistant", "content": content_text, "tool_calls": []}
            if reasoning_text:
                assistant_msg["reasoning"] = reasoning_text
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
                                                     name, raw_args, ctx)
                tool_summaries.append({"name": name, "ok": bool(ok), "denied": bool(denied)})
                messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": content})
            if ctx["waiting_approvals"]:
                status = "waiting_approval"
                ap_ids = ", ".join(str(x["approval_id"]) for x in ctx["waiting_approvals"])
                error = f"等待用户批准：{ap_ids}"
                break
        else:
            status = "max_steps"
            error = f"达到 max_steps={max_steps} 仍未得到最终回复"

        # 状态收尾（失败/等待审批也保留已发生的调用/token/工具审计与对话记录）
        try:
            transcript_json = json.dumps(messages, ensure_ascii=False)
        except Exception:
            transcript_json = None
        conn.execute(
            "UPDATE agent_runs SET status=?, steps=?, tool_calls=?, prompt_tokens=?, completion_tokens=?,"
            " total_tokens=?, final_text=?, error=?, ended_at=?, workspace=?, transcript=? WHERE id=?",
            (status, steps, tool_count, prompt_tokens, completion_tokens, total_tokens,
             final_text, error[:1000], kernel.now(), workspace, transcript_json, run_id),
        )
        if status == "completed":
            event_type = "agent.run.completed"
            ev_payload = {"run": run_id, "status": status, "steps": steps, "model_calls": call_count,
                          "tool_calls": tool_count, "total_tokens": total_tokens}
        elif status == "waiting_approval":
            event_type = "agent.run.waiting_approval"
            ev_payload = {"run": run_id, "status": status, "steps": steps, "model_calls": call_count,
                          "tool_calls": tool_count, "total_tokens": total_tokens,
                          "approvals": [x["approval_id"] for x in ctx["waiting_approvals"]]}
        else:
            event_type = "agent.run.failed"
            ev_payload = {"run": run_id, "status": status, "steps": steps, "model_calls": call_count,
                          "tool_calls": tool_count, "total_tokens": total_tokens,
                          "error": error[:500] if error else ""}
        if last_ctx_stats:
            ev_payload["context"] = last_ctx_stats
        kernel.log(conn, event_type, agent_id, work_id=work_id if work_exists else None, agent_id=agent_id,
                   payload=ev_payload)
        conn.commit()
    except SystemExit:
        raise
    except Exception as exc:
        if run_id:
            err = _redact(str(exc), cfg["api_key"])[:1000]
            try:
                transcript_json = json.dumps(messages, ensure_ascii=False) if messages else None
            except Exception:
                transcript_json = None
            conn.execute(
                "UPDATE agent_runs SET status='failed', steps=?, tool_calls=?, prompt_tokens=?, completion_tokens=?,"
                " total_tokens=?, final_text=?, error=?, ended_at=?, transcript=? WHERE id=?",
                (steps, tool_count, prompt_tokens, completion_tokens, total_tokens, final_text, err, kernel.now(),
                 transcript_json, run_id),
            )
            kernel.log(conn, "agent.run.failed", agent_id, work_id=work_id if work_exists else None, agent_id=agent_id,
                       payload={"run": run_id, "status": "failed", "error": err[:500]})
            conn.commit()
        kernel.die("独立 API Agent 运行异常：" + _redact(str(exc), cfg["api_key"]))
    finally:
        conn.close()

    out_format = getattr(args, "format", "text")
    if status == "waiting_approval":
        waiting = ctx.get("waiting_approvals", [])
        if out_format == "json":
            print(json.dumps({
                "version": VERSION, "run_id": run_id, "layer": "standalone_api", "agent_id": agent_id,
                "work_id": work_id, "workspace": workspace, "status": status, "steps": steps,
                "model_calls": call_count, "tool_calls": tool_summaries,
                "tokens": {"prompt": prompt_tokens, "completion": completion_tokens, "total": total_tokens},
                "final": final_text, "error": error, "waiting_approvals": waiting,
                "resume": f"acc agent run --resume {run_id}",
            }, ensure_ascii=False, indent=2))
        else:
            print(f"[ACC standalone_api] run={run_id} 已暂停，等待用户批准：")
            for item in waiting:
                print(f"  - {item['approval_id']} [{item['risk']}] {item['action']}：{item['summary']}"
                      f"（fingerprint={item['fingerprint']}）")
            if waiting:
                apid = waiting[0]["approval_id"]
                print(f"  下一步：acc approval ask --id {apid} → 用户回复「批准」→ acc approval reply --id {apid} "
                      f"--reply \"批准\" --fingerprint <fp> → acc agent run --resume {run_id}")
        return
    if status != "completed":
        if out_format == "json":
            print(json.dumps({
                "version": VERSION, "run_id": run_id, "layer": "standalone_api", "agent_id": agent_id,
                "work_id": work_id, "workspace": workspace, "status": status, "steps": steps,
                "model_calls": call_count, "tool_calls": tool_summaries,
                "tokens": {"prompt": prompt_tokens, "completion": completion_tokens, "total": total_tokens},
                "final": final_text, "error": error,
            }, ensure_ascii=False, indent=2))
        kernel.die(f"独立 API Agent 运行未完成（run={run_id}, status={status}）：{error}")
    if out_format == "json":
        print(json.dumps({
            "version": VERSION, "run_id": run_id, "layer": "standalone_api", "agent_id": agent_id,
            "work_id": work_id, "workspace": workspace, "status": status, "steps": steps,
            "model_calls": call_count, "tool_calls": tool_summaries,
            "tokens": {"prompt": prompt_tokens, "completion": completion_tokens, "total": total_tokens},
            "final": final_text,
        }, ensure_ascii=False, indent=2))
    else:
        print(final_text)
        print(f"\n[ACC standalone_api] run={run_id} agent={agent_id} steps={steps} "
              f"model_calls={call_count} tool_calls={tool_count} tokens={total_tokens}")