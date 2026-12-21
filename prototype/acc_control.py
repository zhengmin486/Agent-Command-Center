#!/usr/bin/env python3
"""ACC v1.2 首批 6 个 Agent 的控制通道发现与受控调用（不依赖桌面 UI）。

本模块只回答两件事：
1. 这台机器上，哪个 Agent 存在**非桌面 UI** 的控制入口（CLI / 本地协议服务），入口在哪、被什么门挡住；
2. 用这个入口执行一次受控调用（新会话 / 续会话 / 取消 / 读状态）需要什么 argv、环境变量。

不写外部应用数据、不改外部应用配置、不代用户登录。桌面授权仍走 ACC approval。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import acc as kernel
import acc_continuity

# ---------------------------------------------------------------- 通道规格
# transport：
#   cli-headless   自带无头 CLI（-p/--print），可用 argv 直接驱动
#   cli+app-server 无头 CLI + stdio JSON-RPC 常驻服务
#   none           没有可用的非 UI 控制入口（只读观察以外的动作只能走 UI/AX）
#
# caps：以帮助文本/实测为准；未端到端验证过的一律 unknown，不写 supported。
CHANNEL_SPECS: dict[str, dict] = {
    "workbuddy": {
        "display": "WorkBuddy 国内版",
        "product": "WorkBuddy",
        "transport": "cli+app-server",
        "home_dir": ".workbuddy",
        "script_rel": "resources/app.asar.unpacked/cli/bin/codebuddy",
        "version_args": ["--version"],
        "env": {"CODEBUDDY_FORCE_LITE_WB_BUNDLE": "1"},
        "env_note": "只有 lite-wb 产物随包发布，缺此变量会 MODULE_NOT_FOUND",
        "registry_names": ["WorkBuddy"],
        "flags": {
            "prompt_flag": "-p", "prompt_extra": ["--output-format", "json"],
            "resume": ["--resume"], "session_id": ["--session-id"],
            "continue": ["-c"], "stream_in": ["--input-format", "stream-json"],
            "acp": ["--acp"], "serve": ["--serve"], "bg": ["--bg"],
            "session_cli": ["ps", "logs", "attach", "kill", "respawn", "daemon"],
        },
        "gate": "登录：CLI 与桌面端凭据不共享，需一次性 codebuddy login（浏览器授权）",
        "caps": {
            "start": ("unknown", "CLI 可启动（--version=2.185.0），-p 被 Authentication required 挡住"),
            "resume": ("unknown", "-r/--resume/--session-id 在帮助中，但受同一登录门限制"),
            "cancel": ("supported", "ACC 自己 spawn 的子进程拥有 PID，taskkill /T /F 可终止"),
            "read_status": ("supported", "子进程退出码 + --output-format json 结构化结果"),
            "send_message": ("unknown", "--input-format stream-json 存在，未端到端验证"),
        },
    },
    "workbuddy-ai": {
        "display": "WorkBuddy AI 国际版",
        "product": "WorkBuddy AI",
        "transport": "cli+app-server",
        "home_dir": ".workbuddy-ai",
        "script_rel": "resources/app.asar.unpacked/cli/bin/codebuddy",
        "version_args": ["--version"],
        "env": {"CODEBUDDY_FORCE_LITE_WB_BUNDLE": "1"},
        "env_note": "与国内版同一 CLI 产物，独立 home 目录隔离",
        "registry_names": ["WorkBuddy AI", "WorkBuddyAI"],
        "flags": {
            "prompt_flag": "-p", "prompt_extra": ["--output-format", "json"],
            "resume": ["--resume"], "session_id": ["--session-id"],
            "continue": ["-c"], "stream_in": ["--input-format", "stream-json"],
            "acp": ["--acp"], "serve": ["--serve"], "bg": ["--bg"],
            "session_cli": ["ps", "logs", "attach", "kill", "respawn", "daemon"],
        },
        "gate": "登录：需一次性 codebuddy login（浏览器授权）",
        "caps": {
            "start": ("unknown", "CLI 可启动，-p 被 Authentication required 挡住"),
            "resume": ("unknown", "-r/--resume 在帮助中，受同一登录门限制"),
            "cancel": ("supported", "ACC 自己 spawn 的子进程拥有 PID，可 taskkill /T /F"),
            "read_status": ("supported", "子进程退出码 + --output-format json 结构化结果"),
            "send_message": ("unknown", "--input-format stream-json 存在，未端到端验证"),
        },
    },
    "zcode": {
        "display": "ZCode",
        "product": "ZCode",
        "transport": "cli+app-server",
        "home_dir": ".zcode",
        "script_rel": "resources/glm/zcode.cjs",
        "version_args": ["--version"],
        "env_rel": {"ZCODE_BUILTIN_PROVIDER_CONFIG_FILE": "resources/config/provider/zcode-builtin.json"},
        "env_note": "缺此变量会报“无法定位 CLI ZCode Built-in Provider Config”",
        "registry_names": ["ZCode"],
        "prompt_mode": "inline",
        "flags": {
            "prompt_flag": "-p", "prompt_extra": ["--json"],
            "resume": ["--resume"], "continue": ["-c"],
            "cwd": ["--cwd"], "mode": ["--mode"], "surface": ["--surface"],
            "app_server": ["app-server", "--stdio"],
        },
        "gate": "模型：-p 需要会话已选模型（报 Select a model before sending a message）",
        "app_server": {
            "argv": ["app-server", "--stdio"],
            "envelope": '{"id":<n>,"method":"<name>","params":{...}}（newline-JSON，非 JSON-RPC：带 jsonrpc 字段会被 -32600 拒绝）',
            "methods": ["session/create", "session/send", "session/resume", "session/stop",
                        "session/setModel", "session/list", "session/read", "session/events",
                        "session/subscribe", "session/usage", "session/lifecycle/getState"],
            "server_requests": ["session/requestRuntimePreferences（session/create 期间由服务端反向请求，客户端 15s 内不答即超时）"],
            "create_params": '{"workspace":{"workspacePath":"<abs dir>","workspaceKey":"<key>"}}',
            "blocker": "客户端必须实现反向请求应答（模型清单/偏好），当前仅完成协议与参数形状探测",
        },
        "caps": {
            "start": ("unknown", "CLI 可启动（--version=0.18.4）且凭据可用，但 -p 缺模型选择"),
            "resume": ("unknown", "--resume <sess_...> 在帮助中，未端到端验证"),
            "cancel": ("supported", "ACC 自己 spawn 的子进程拥有 PID，可终止"),
            "read_status": ("supported", "子进程退出码 + --json；另可只读 SQLite 会话状态"),
            "send_message": ("unknown", "无流式输入入口，未验证"),
        },
    },
    "qianwen": {
        "display": "千问桌面",
        "product": "Qianwen",
        "transport": "none",
        "home_dir": "AppData/Local/Qianwen",
        "registry_names": ["千问", "Qianwen", "通义"],
        "reason": "agent_host.exe 是 Node SEA，只暴露命名管道 + 内部 ticket；无公开 CLI/本地 HTTP 会话接口",
        "caps": {},
    },
    "doubao": {
        "display": "豆包桌面",
        "product": "Doubao",
        "transport": "none",
        "home_dir": "AppData/Local/Doubao",
        "registry_names": ["豆包", "Doubao"],
        "reason": "本地消息库非明文（加密），本地端口只回 404 未知路由；无公开会话控制 API",
        "caps": {},
    },
    "trae": {
        "display": "TRAE CN 免费版",
        "product": "TRAE CN",
        "transport": "none",
        "home_dir": "AppData/Roaming/Trae CN",
        "registry_names": ["Trae"],
        "reason": "CLI 只能开窗口（--mode ide|agent），无会话控制子命令；无本地监听端口；会话库非明文",
        "caps": {},
    },
}

SESSION_CONTROL_CAPS = ("start", "resume", "cancel", "read_status", "send_message")
GATE_PATTERNS = (
    (re.compile(r"Authentication required", re.I), "auth_required"),
    (re.compile(r"请先登录|未登录|not logged in", re.I), "auth_required"),
    (re.compile(r"余额不足|quota|insufficient", re.I), "quota_exhausted"),
    (re.compile(r"Select a model", re.I), "model_not_selected"),
    (re.compile(r"无法定位 CLI ZCode Built-in Provider Config"), "config_missing"),
)


def spec(agent_id: str) -> dict:
    if agent_id not in CHANNEL_SPECS:
        raise ValueError(f"未登记的控制通道 Agent：{agent_id}；可选：{', '.join(CHANNEL_SPECS)}")
    return CHANNEL_SPECS[agent_id]


# ---------------------------------------------------------------- 路径发现
def _registry_install_dirs(names: list[str]) -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[str] = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    lowered = [n.lower() for n in names]
    for hive, path in roots:
        try:
            with winreg.OpenKey(hive, path) as uninstall:
                count = winreg.QueryInfoKey(uninstall)[0]
                for idx in range(count):
                    try:
                        sub_name = winreg.EnumKey(uninstall, idx)
                        with winreg.OpenKey(uninstall, sub_name) as entry:
                            def _get(name):
                                try:
                                    return str(winreg.QueryValueEx(entry, name)[0])
                                except OSError:
                                    return ""
                            display = _get("DisplayName")
                            if not display or not any(n in display.lower() for n in lowered):
                                continue
                            loc = _get("InstallLocation").strip('"')
                            if loc and Path(loc).is_dir():
                                found.append(loc)
                                continue
                            icon = _get("DisplayIcon").strip('"')
                            if icon:
                                parent = Path(icon.split(",")[0]).parent
                                if parent.is_dir():
                                    found.append(str(parent))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _script_candidates(root: Path, script_rel: str) -> list[Path]:
    rel = Path(*script_rel.split("/"))
    candidates = [root / rel]
    # WorkBuddy 安装根下按版本号分目录：<root>/versions/<ver>/resources/...
    versions = root / "versions"
    if versions.is_dir():
        for sub in sorted(versions.iterdir(), reverse=True):
            candidates.append(sub / rel)
    return candidates


def _find_node(home: Path | None, root: Path | None) -> str | None:
    if home:
        node_root = home / "binaries" / "node" / "versions"
        if node_root.is_dir():
            for sub in sorted(node_root.iterdir(), reverse=True):
                exe = sub / "node.exe" if sys.platform == "win32" else sub / "bin" / "node"
                if exe.is_file():
                    return str(exe)
        bundled = home / "binaries" / "node" / "node.exe"
        if bundled.is_file():
            return str(bundled)
    if root:
        for cand in root.rglob("node-runtime/**/node.exe"):
            return str(cand)
    if sys.platform == "win32":
        standard = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe"
        if standard.is_file():
            return str(standard)
    return shutil.which("node")


def _settings_get(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def _settings_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def resolve_channel(agent_id: str, *, install_dir: str | None = None,
                    conn: sqlite3.Connection | None = None, probe: bool = True) -> dict:
    """解析某 Agent 的控制入口：安装根、启动脚本、解释器、环境变量。只读探测。"""
    sp = spec(agent_id)
    channel = {
        "agent_id": agent_id, "display": sp["display"], "product": sp["product"],
        "transport": sp["transport"], "install_root": None, "script": None, "node": None,
        "env": dict(sp.get("env") or {}), "version": None, "probe_error": None,
        "gate": sp.get("gate", ""), "reason": sp.get("reason", ""),
        "home_dir": str(Path(os.path.expanduser("~")) / sp["home_dir"]) if sp.get("home_dir") else None,
        "caps": {}, "evidence": [],
    }
    if sp["transport"] == "none":
        channel["available"] = False
        channel["caps"] = {cap: ("unsupported", sp["reason"]) for cap in SESSION_CONTROL_CAPS}
        channel["evidence"].append(sp["reason"])
        return channel

    roots: list[str] = []
    if install_dir:
        roots.append(install_dir)
    if conn is not None:
        stored = _settings_get(conn, f"control.install_root.{agent_id}")
        if stored:
            roots.append(stored)
    env_key = f"ACC_{agent_id.upper().replace('-', '_')}_INSTALL"
    if os.environ.get(env_key):
        roots.append(os.environ[env_key])
    roots.extend(_registry_install_dirs(sp.get("registry_names") or []))
    home = Path(channel["home_dir"]) if channel["home_dir"] else None
    if home:
        roots.append(str(home.parent / sp["home_dir"].split("/")[-1]))

    script_path = None
    for root in roots:
        if not root:
            continue
        for cand in _script_candidates(Path(root), sp["script_rel"]):
            if cand.is_file():
                channel["install_root"] = str(Path(root))
                script_path = cand
                break
        if script_path:
            break
    if not script_path:
        channel["available"] = False
        channel["probe_error"] = "未找到 CLI 启动脚本"
        channel["caps"] = {cap: ("unknown", f"未找到 {sp['script_rel']}") for cap in SESSION_CONTROL_CAPS}
        return channel

    channel["script"] = str(script_path)
    root = Path(channel["install_root"])
    channel["node"] = _find_node(home, root)
    for env_name, rel in (sp.get("env_rel") or {}).items():
        target = root / Path(*rel.split("/"))
        if target.is_file():
            channel["env"][env_name] = str(target)
        else:
            channel["probe_error"] = f"{rel} 缺失"
    if probe:
        channel["version"], channel["probe_error"] = _probe_version(channel, sp)
        if conn is not None and channel["version"]:
            _settings_set(conn, f"control.version.{agent_id}", channel["version"])
    else:
        channel["version"] = (_settings_get(conn, f"control.version.{agent_id}")
                              if conn is not None else None) or None
    channel["available"] = bool(channel["node"] and channel["version"] and not channel["probe_error"])
    channel["caps"] = dict(sp["caps"])
    channel["evidence"].append(
        f"script={channel['script']}; node={channel['node']}; version={channel['version'] or '?'}")
    if conn is not None and channel["install_root"]:
        _settings_set(conn, f"control.install_root.{agent_id}", channel["install_root"])
    return channel


def _run(argv: list[str], *, env: dict | None = None, cwd: str | None = None,
         timeout: float = 30.0) -> dict:
    full_env = os.environ.copy()
    if env:
        full_env.update({k: str(v) for k, v in env.items()})
    started = time.time()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=full_env, cwd=cwd, timeout=timeout)
        return {"exit_code": proc.returncode, "stdout": proc.stdout or "",
                "stderr": proc.stderr or "", "duration_ms": int((time.time() - started) * 1000),
                "timed_out": False}
    except subprocess.TimeoutExpired as exc:
        return {"exit_code": None, "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
                "stderr": (exc.stderr or "") if isinstance(exc.stderr, str) else "",
                "duration_ms": int((time.time() - started) * 1000), "timed_out": True}
    except OSError as exc:
        return {"exit_code": None, "stdout": "", "stderr": str(exc),
                "duration_ms": int((time.time() - started) * 1000), "timed_out": False}


def _probe_version(channel: dict, sp: dict) -> tuple[str | None, str | None]:
    if not channel.get("node") or not channel.get("script"):
        return None, "缺少 node 或启动脚本"
    argv = [channel["node"], channel["script"], *sp.get("version_args", ["--version"])]
    res = _run(argv, env=channel["env"], timeout=45)
    text = (res["stdout"] or "") + (res["stderr"] or "")
    if res["timed_out"]:
        return None, "版本探测超时"
    match = re.search(r"\b(\d+\.\d+\.\d+)\b", text)
    if match:
        return match.group(1), None
    tail = " ".join(text.split())[:200]
    return None, f"版本探测失败：{tail or '无输出'}"


# ---------------------------------------------------------------- argv 组装
def plan_command(channel: dict, *, prompt: str, resume: str | None = None,
                 session_id: str | None = None, cont: bool = False,
                 cwd: str | None = None, permission_mode: str | None = None,
                 surface: str | None = None, extra_args: list[str] | None = None) -> list[str]:
    """组装一次受控调用的 argv（不执行）。

    prompt_mode:
      positional  无头开关是布尔（`-p`），提示词作为位置参数放在末尾（WorkBuddy）
      inline      无头开关自带参数（`-p <text>`），提示词紧跟其后（ZCode）
    """
    sp = spec(channel["agent_id"])
    flags = sp.get("flags") or {}
    if channel.get("transport") == "none" or not channel.get("node"):
        raise ValueError(f"{channel['agent_id']} 没有可用的无头控制入口：{sp.get('reason')}")
    inline = sp.get("prompt_mode", "positional") == "inline"
    argv = [channel["node"], channel["script"], flags.get("prompt_flag", "-p")]
    if inline:
        argv.append(prompt)
    argv.extend(flags.get("prompt_extra") or [])
    if session_id and flags.get("session_id"):
        argv.extend([*flags["session_id"], session_id])
    if resume:
        argv.extend([*flags.get("resume", ["--resume"]), resume])
    elif cont and flags.get("continue"):
        argv.extend(flags["continue"])
    if cwd and flags.get("cwd"):
        argv.extend([*flags["cwd"], cwd])
    if permission_mode and channel["agent_id"].startswith("workbuddy"):
        argv.extend(["--permission-mode", permission_mode])
    if surface and flags.get("surface"):
        argv.extend([*flags["surface"], surface])
    if extra_args:
        argv.extend(extra_args)
    if not inline:
        argv.append(prompt)
    return argv


def _classify_failure(text: str) -> str | None:
    for pattern, kind in GATE_PATTERNS:
        if pattern.search(text):
            return kind
    return None


def run_headless(channel: dict, *, prompt: str, timeout: float = 300.0,
                 cwd: str | None = None, dry_run: bool = False, **kwargs) -> dict:
    """执行一次受控调用。dry_run 只返回 argv。"""
    argv = plan_command(channel, prompt=prompt, cwd=cwd, **kwargs)
    result = {"agent_id": channel["agent_id"], "argv": argv, "dry_run": dry_run,
              "cmd_env": channel.get("env") or {}, "ok": False, "exit_code": None,
              "failure_reason": None, "detail": None, "stdout": "", "stderr": "",
              "duration_ms": 0, "result_json": None, "pid": None}
    if dry_run:
        return result
    res = _run(argv, env=channel.get("env"), cwd=cwd, timeout=timeout)
    result.update(exit_code=res["exit_code"], stdout=res["stdout"], stderr=res["stderr"],
                  duration_ms=res["duration_ms"])
    text = (res["stdout"] or "") + "\n" + (res["stderr"] or "")
    gate = _classify_failure(text)
    if res["timed_out"]:
        result["failure_reason"] = "timeout"
        result["detail"] = f"超过 {int(timeout)}s 未结束"
    elif gate:
        result["failure_reason"] = gate
        result["detail"] = " ".join(text.split())[:300]
    elif res["exit_code"] != 0:
        result["failure_reason"] = "agent_error"
        result["detail"] = " ".join(text.split())[:300]
    else:
        result["ok"] = True
        result["result_json"] = _parse_result_json(res["stdout"])
    return result


def _parse_result_json(stdout: str) -> dict | None:
    stripped = (stdout or "").strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    for line in reversed(stripped.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    return None


def cancel_pid(pid: int, *, wait: float = 5.0) -> dict:
    """终止 ACC 自己 spawn 的受控进程（含子进程树）。"""
    out = {"pid": pid, "killed": False, "detail": ""}
    if pid <= 0:
        out["detail"] = "非法 pid"
        return out
    if sys.platform == "win32":
        res = _run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=wait + 5)
        text = (res["stdout"] + res["stderr"]).strip()
        out["killed"] = res["exit_code"] == 0 or "not found" in text.lower()
        out["detail"] = text[:200]
        return out
    try:
        os.killpg(os.getpgid(pid), 15)
        out["killed"] = True
        out["detail"] = "SIGTERM 到进程组"
    except OSError as exc:
        out["detail"] = str(exc)[:200]
    return out


# ---------------------------------------------------------------- 能力落库
def record_capabilities(conn: sqlite3.Connection, channel: dict,
                        verified_by: str = "acc control discover") -> int:
    """把通道探测结果写进 adapter_capabilities（supported 必须带证据）。"""
    written = 0
    caps = channel.get("caps") or {}
    for cap in SESSION_CONTROL_CAPS:
        state, note = caps.get(cap, ("unknown", "未探测"))
        evidence = "; ".join(filter(None, [
            f"transport={channel['transport']}",
            f"script={channel.get('script')}",
            f"version={channel.get('version')}",
            channel.get("gate") or "",
            channel.get("reason") or "",
        ]))
        if state == "supported" and not evidence:
            state = "unknown"
        acc_continuity.set_capability(conn, channel["agent_id"], "session_control", cap,
                                      state, evidence, verified_by=verified_by, note=note)
        written += 1
    conn.commit()
    return written


def matrix(conn: sqlite3.Connection, *, agents: list[str] | None = None,
           install_dir: str | None = None, probe: bool = True) -> list[dict]:
    ids = agents or list(CHANNEL_SPECS)
    rows = []
    for agent_id in ids:
        channel = resolve_channel(agent_id, install_dir=install_dir, conn=conn, probe=probe)
        record_capabilities(conn, channel)
        stored = {}
        for cap in SESSION_CONTROL_CAPS:
            stored[cap] = acc_continuity.get_capability(conn, agent_id, "session_control", cap)
        rows.append({
            "agent_id": agent_id, "display": channel["display"], "transport": channel["transport"],
            "install_root": channel.get("install_root"), "script": channel.get("script"),
            "version": channel.get("version"), "gate": channel.get("gate"),
            "reason": channel.get("reason"), "probe_error": channel.get("probe_error"),
            "capabilities": {cap: stored[cap]["state"] for cap in SESSION_CONTROL_CAPS},
            "notes": {cap: stored[cap].get("note", "") for cap in SESSION_CONTROL_CAPS},
        })
    return rows


# ---------------------------------------------------------------- CLI
def cmd_control_matrix(args) -> None:
    conn = kernel.connect()
    ids = [args.agent] if args.agent else None
    rows = matrix(conn, agents=ids, install_dir=args.install_dir, probe=args.probe)
    if args.format == "json":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for row in rows:
        print(f"\n{row['agent_id']}  {row['display']}  [{row['transport']}]")
        if row["script"]:
            print(f"  入口: {row['script']}")
            print(f"  版本: {row['version'] or '?'}   安装根: {row['install_root'] or '?'}")
        if row["gate"]:
            print(f"  门禁: {row['gate']}")
        if row["reason"]:
            print(f"  结论: {row['reason']}")
        if row["probe_error"]:
            print(f"  探测: {row['probe_error']}")
        caps = "  ".join(f"{cap}={state}" for cap, state in row["capabilities"].items())
        print(f"  能力: {caps}")


def cmd_control_plan(args) -> None:
    conn = kernel.connect()
    channel = resolve_channel(args.agent, install_dir=args.install_dir, conn=conn)
    try:
        argv = plan_command(channel, prompt=args.prompt, resume=args.resume,
                            session_id=args.session_id, cont=args.continue_latest,
                            cwd=args.cwd, permission_mode=args.permission_mode,
                            surface=args.surface)
    except ValueError as exc:
        raise SystemExit(str(exc))
    payload = {"agent_id": args.agent, "argv": argv, "env": channel.get("env") or {},
               "cwd": args.cwd, "gate": channel.get("gate")}
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print("命令：")
    print("  " + " ".join(argv))
    if channel.get("env"):
        print("环境：")
        for k, v in channel["env"].items():
            print(f"  {k}={v}")
    if args.cwd:
        print(f"工作目录：{args.cwd}")
    if channel.get("gate"):
        print(f"已知门禁：{channel['gate']}")


def cmd_control_send(args) -> None:
    conn = kernel.connect()
    channel = resolve_channel(args.agent, install_dir=args.install_dir, conn=conn)
    result = run_headless(channel, prompt=args.prompt, timeout=args.timeout, cwd=args.cwd,
                          dry_run=args.dry_run, resume=args.resume, session_id=args.session_id,
                          cont=args.continue_latest, permission_mode=args.permission_mode,
                          surface=args.surface)
    if args.session:
        _record_turn(conn, channel, result, session_id=args.session)
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "OK" if result["ok"] else f"失败({result['failure_reason']})"
        print(f"{args.agent} -> {status}  {result['duration_ms']}ms")
        if result["detail"]:
            print(f"  {result['detail']}")
        if result["result_json"]:
            print("  结果: " + json.dumps(result["result_json"], ensure_ascii=False)[:600])
    raise SystemExit(0 if result["ok"] or args.dry_run else 1)


def _record_turn(conn: sqlite3.Connection, channel: dict, result: dict, *, session_id: str) -> None:
    payload = {
        "agent_id": channel["agent_id"], "transport": channel["transport"],
        "ok": result["ok"], "failure_reason": result["failure_reason"],
        "detail": result["detail"], "duration_ms": result["duration_ms"],
        "argv": result["argv"],
    }
    key = f"control:{channel['agent_id']}:{session_id}:{int(time.time() * 1000)}"
    conn.execute(
        "INSERT OR IGNORE INTO events(ts,type,work_id,attempt_id,agent_id,actor,payload,dedupe_key)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (kernel.now(), "control.turn_finished" if not result["ok"] else "control.turn_completed",
         None, None, channel["agent_id"], "control_adapter",
         json.dumps(payload, ensure_ascii=False), key),
    )
    conn.commit()


def cmd_control_cancel(args) -> None:
    out = cancel_pid(args.pid)
    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    print(f"pid={out['pid']} killed={out['killed']} {out['detail']}")


def add_parser(sub) -> None:
    pc = sub.add_parser(
        "control",
        help="控制通道：首批 Agent 的非 UI 入口发现 / 调用计划 / 受控调用 / 取消",
    ).add_subparsers(dest="sub", required=True)

    x = pc.add_parser("matrix", help="控制通道矩阵（入口、版本、门禁、session_control 能力）")
    x.add_argument("--agent", default=None, choices=list(CHANNEL_SPECS))
    x.add_argument("--install-dir", default=None)
    x.add_argument("--no-probe", dest="probe", action="store_false",
                   help="不重新跑 --version，用上次探测结果")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_matrix, probe=True)

    x = pc.add_parser("plan", help="只打印一次受控调用的 argv/环境，不执行")
    x.add_argument("--agent", required=True, choices=list(CHANNEL_SPECS))
    x.add_argument("--prompt", required=True)
    x.add_argument("--resume", default=None, help="原生会话 ID（如 sess_...）")
    x.add_argument("--session-id", default=None, help="以指定 ID 新建会话")
    x.add_argument("--continue-latest", dest="continue_latest", action="store_true")
    x.add_argument("--cwd", default=None)
    x.add_argument("--permission-mode", default=None)
    x.add_argument("--surface", default=None)
    x.add_argument("--install-dir", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_plan)

    x = pc.add_parser("send", help="执行一次受控调用（默认 dry-run 关闭；不含桌面 UI 操作）")
    x.add_argument("--agent", required=True, choices=list(CHANNEL_SPECS))
    x.add_argument("--prompt", required=True)
    x.add_argument("--resume", default=None)
    x.add_argument("--session-id", default=None)
    x.add_argument("--continue-latest", dest="continue_latest", action="store_true")
    x.add_argument("--session", default=None, help="记录事件用的 ACC Session ID")
    x.add_argument("--cwd", default=None)
    x.add_argument("--permission-mode", default=None)
    x.add_argument("--surface", default=None)
    x.add_argument("--install-dir", default=None)
    x.add_argument("--timeout", type=float, default=300.0)
    x.add_argument("--dry-run", action="store_true")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_send)

    x = pc.add_parser("cancel", help="终止 ACC 自己 spawn 的受控进程树")
    x.add_argument("--pid", type=int, required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_cancel)
