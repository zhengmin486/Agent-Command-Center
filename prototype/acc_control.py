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
import tempfile
import threading
import time
from datetime import datetime, timezone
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
            "permission_mode": ["--permission-mode"], "acp_probe": ["--acp"],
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
            "permission_mode": ["--permission-mode"], "acp_probe": ["--acp"],
            "session_cli": ["ps", "logs", "attach", "kill", "respawn", "daemon"],
        },
        "external_cli": {
            # 国际版桌面端走 WBIPC 会被渠道校验挡（400/11128），内置 codebuddy 又要求企业权益；
            # 社区 workbuddy-cli 用浏览器 OAuth 直连 www.workbuddy.ai，不需要装国际版桌面 App。
            "commands": ["workbuddy"],
            "transport": "cli-headless",
            "version_args": ["--version"],
            "gate": ("登录：workbuddy login --site workbuddy-ai（浏览器授权一次，"
                     "凭据存 ~/.workbuddy-cli/auth.workbuddy-ai.json）"),
            "acp": ["acp"],
            "acp_prefix": ["--site", "workbuddy-ai"],
            "flags": {
                "prefix_args": ["--site", "workbuddy-ai"],
                "prompt_flag": "-p", "prompt_mode": "positional",
                "prompt_extra": ["--json"],
                "resume": ["--resume"], "session_id": ["--session-id"],
            },
            "caps": {
                "start": ("unknown", "等 acc control acp 实测首轮后再声明 supported"),
                "resume": ("unknown", "--session-id/--resume 在包内有实现，未端到端验证"),
                "cancel": ("supported", "ACC 自己 spawn 的子进程拥有 PID，可 taskkill /T /F"),
                "read_status": ("supported", "子进程退出码 + --json 结构化结果；ACP 侧另有事件流"),
                "send_message": ("unknown", "ACP session/prompt 需实测"),
            },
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
        "external_cli": {
            "commands": ["zcode"],
            "transport": "cli-headless",
            "version_args": ["--version"],
            "gate": "模型：独立 zcode CLI 需先选模型；--prompt 省略 --mode 默认 yolo，脚本调用应显式传 --mode",
        },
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
        "display": "千问 / Qwen Code",
        "product": "Qwen Code",
        "transport": "cli-headless",
        "home_dir": "AppData/Local/Qianwen",
        "registry_names": ["千问", "Qianwen", "通义", "Qwen Code"],
        "external_cli": {
            "commands": ["qwen", "qwen-code"],
            "version_args": ["--version"],
            "gate": "登录/模型：Qwen Code CLI 需先完成 qwen 登录与模型配置",
        },
        "flags": {
            "prompt_flag": "-p", "prompt_mode": "inline",
            "prompt_extra": ["--output-format", "json"],
            "resume": ["--resume"], "continue": ["--continue"],
            "permission_mode": ["--approval-mode"],
        },
        "gate": "登录/模型：需先完成 qwen CLI 登录与模型配置",
        "reason": "桌面端 agent_host.exe 只暴露命名管道；未在 PATH 找到官方 qwen CLI",
        "caps": {
            "start": ("unknown", "官方 qwen CLI 需探测登录/模型后才声明 supported"),
            "resume": ("unknown", "--resume 存在但未验证"),
            "cancel": ("supported", "ACC 自己 spawn 的 CLI 子进程拥有 PID，可终止"),
            "read_status": ("supported", "子进程退出码 + --output-format json"),
            "send_message": ("unknown", "单轮 headless 未验证"),
        },
    },
    "doubao": {
        "display": "豆包 / 豆包 CLI",
        "product": "Doubao CLI",
        "transport": "cli-headless",
        "home_dir": "AppData/Local/Doubao",
        "registry_names": ["豆包", "Doubao"],
        "external_cli": {
            "commands": ["doubao"],
            "version_args": ["--version"],
            "gate": "登录：豆包 CLI 需先完成 doubao 登录（桌面与 headless 凭据可能分离）",
        },
        "flags": {
            "prompt_flag": "-p", "prompt_mode": "inline",
            "resume": ["--resume"], "cwd": ["-C"],
            "permission_mode": ["--permission-mode"],
        },
        "gate": "登录：需先完成 doubao CLI 登录",
        "reason": "桌面消息库非明文；未在 PATH 找到官方 doubao CLI",
        "caps": {
            "start": ("unknown", "官方 doubao CLI 需探测登录后才声明 supported"),
            "resume": ("unknown", "--resume 存在但未验证"),
            "cancel": ("supported", "ACC 自己 spawn 的 CLI 子进程拥有 PID，可终止"),
            "read_status": ("supported", "子进程退出码 + stdout 文本；未提供 JSON 事件流"),
            "send_message": ("unknown", "单轮 headless 未验证"),
        },
    },
    "trae": {
        "display": "TRAE CN / TRAE CLI 2.0",
        "product": "TRAE CLI 2.0",
        "transport": "cli-headless",
        "home_dir": "AppData/Roaming/Trae CN",
        "registry_names": ["Trae"],
        "external_cli": {
            "commands": ["traecli", "trae-cli"],
            "version_args": ["--version"],
            "gate": "权益：TRAE CLI 2.0 需单独安装 traecli 并登录；个人版/企业旗舰版权限需实测",
        },
        "flags": {
            "prefix_args": ["exec", "--json", "--sandbox", "workspace-write"],
            "prompt_flag": None, "prompt_mode": "positional",
            "resume": ["--resume"], "resume_equals": True,
            "cwd": ["-C"], "permission_mode": ["--permission-mode"],
        },
        "gate": "权益：需单独安装 traecli 并拥有 CLI 登录权益",
        "reason": "桌面 trae-cn CLI 只能开窗口；未在 PATH 找到官方 traecli",
        "caps": {
            "start": ("unknown", "官方 traecli 需探测登录与套餐权益后才声明 supported"),
            "resume": ("unknown", "--resume=<session> 存在但未验证"),
            "cancel": ("supported", "ACC 自己 spawn 的 CLI 子进程拥有 PID，可终止"),
            "read_status": ("supported", "子进程退出码 + exec --json JSONL 事件流"),
            "send_message": ("unknown", "单轮 headless 未验证"),
        },
    },
}

SESSION_CONTROL_CAPS = ("start", "resume", "cancel", "read_status", "send_message")
GATE_PATTERNS = (
    (re.compile(r"Authentication required", re.I), "auth_required"),
    (re.compile(r"请先登录|未登录|not logged in|login required|not authenticated|please log ?in", re.I), "auth_required"),
    (re.compile(r"余额不足|quota|insufficient|insufficient balance", re.I), "quota_exhausted"),
    (re.compile(r"Select a model", re.I), "model_not_selected"),
    (re.compile(r"仅企业|企业旗舰版|enterprise plan|not available on your plan|upgrade your plan", re.I), "entitlement_required"),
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


def _external_candidates(cmd: str) -> list[str]:
    """官方独立 CLI 的候选路径：PATH + npm/用户级 bin 常见位置。"""
    found: list[str] = []
    which = shutil.which(cmd)
    if which:
        found.append(which)
    names = [cmd]
    if sys.platform == "win32":
        names = [cmd + ext for ext in (".cmd", ".exe", ".bat")]
        bases = [
            Path(os.environ.get("APPDATA", "")) / "npm",
            Path.home() / "AppData" / "Roaming" / "npm",
            Path.home() / ".local" / "bin",
            Path.home() / ".bun" / "bin",
        ]
    else:
        bases = [
            Path.home() / ".local" / "bin",
            Path.home() / ".npm-global" / "bin",
            Path.home() / ".bun" / "bin",
            Path("/usr/local/bin"),
            Path("/opt/homebrew/bin"),
        ]
    for base in bases:
        if not str(base):
            continue
        for name in names:
            cand = base / name
            if cand.is_file() and str(cand) not in found:
                found.append(str(cand))
    return found


def _resolve_external_cli(agent_id: str, sp: dict, cli_path: str | None = None) -> tuple[str | None, str | None]:
    ext = sp.get("external_cli")
    if not ext:
        return None, None
    env_key = f"ACC_{agent_id.upper().replace('-', '_')}_CLI"
    candidates: list[str] = []
    if cli_path:
        candidates.append(str(Path(cli_path.strip('"'))))
    if os.environ.get(env_key):
        candidates.append(str(Path(os.environ[env_key].strip('"'))))
    for cmd in ext.get("commands") or []:
        candidates.extend(_external_candidates(cmd))
    seen: set[str] = set()
    for cand in candidates:
        key = os.path.normcase(os.path.abspath(cand))
        if key in seen:
            continue
        seen.add(key)
        if Path(cand).is_file():
            return str(Path(cand)), None
    if cli_path:
        return None, f"指定的 CLI 不存在：{cli_path}"
    return None, f"未找到官方 CLI：{' / '.join(ext.get('commands') or [])}"


def _entry_argv(channel: dict, args: list[str] | None = None) -> list[str]:
    """按入口类型组装 argv：独立可执行文件优先，其次 node+script。"""
    extra = [str(a) for a in (args or [])]
    if channel.get("executable"):
        return [channel["executable"], *extra]
    if channel.get("node") and channel.get("script"):
        return [channel["node"], channel["script"], *extra]
    raise ValueError(f"{channel.get('agent_id', '?')} 没有可执行的 CLI 入口")


def resolve_channel(agent_id: str, *, install_dir: str | None = None,
                    conn: sqlite3.Connection | None = None, probe: bool = True,
                    cli_path: str | None = None) -> dict:
    """解析某 Agent 的控制入口：官方独立 CLI 优先，桌面内置脚本回退。只读探测。"""
    sp = spec(agent_id)
    channel = {
        "agent_id": agent_id, "display": sp["display"], "product": sp["product"],
        "transport": sp["transport"], "entry_kind": None, "executable": None,
        "install_root": None, "script": None, "node": None,
        "env": dict(sp.get("env") or {}), "version": None, "probe_error": None,
        "gate": sp.get("gate", ""), "reason": sp.get("reason", ""),
        "home_dir": str(Path(os.path.expanduser("~")) / sp["home_dir"]) if sp.get("home_dir") else None,
        "caps": {}, "evidence": [],
    }
    if agent_id in ("workbuddy", "workbuddy-ai"):
        # 桌面版共享凭据文件是加密的，独立 CLI 进程缺少 keyblob 读不出 token。
        # 登录时让 CLI 写 ACC 专用凭据文件（关闭敏感保护），调用时也读同一文件。
        auth_file = Path(tempfile.gettempdir()) / f"acc_cli_auth_{agent_id}.json"
        channel["env"]["CODEBUDDY_AUTH_FILE_PATH"] = str(auth_file)
        channel["env"]["CODEBUDDY_DISABLE_SENSITIVE_PROTECTION"] = "1"

    exe, ext_error = _resolve_external_cli(agent_id, sp, cli_path=cli_path)
    if exe:
        ext = sp.get("external_cli") or {}
        channel["transport"] = ext.get("transport") or "cli-headless"
        channel["entry_kind"] = "external-cli"
        channel["executable"] = exe
        channel["install_root"] = str(Path(exe).parent)
        # 独立 CLI 自带凭据体系，桌面内置 codebuddy 的两个环境变量必须撤掉
        for key in ("CODEBUDDY_AUTH_FILE_PATH", "CODEBUDDY_DISABLE_SENSITIVE_PROTECTION",
                    "CODEBUDDY_FORCE_LITE_WB_BUNDLE"):
            channel["env"].pop(key, None)
        if ext.get("flags"):
            channel["flags"] = dict(ext["flags"])
        if ext.get("acp"):
            channel["acp_argv"] = [exe, *[str(a) for a in ext["acp"]],
                                   *[str(a) for a in (ext.get("acp_prefix") or [])]]
        channel["env"].update({k: str(v) for k, v in (ext.get("env") or {}).items()})
        channel["gate"] = ext.get("gate") or sp.get("gate", "")
        if probe:
            channel["version"], channel["probe_error"] = _probe_version(channel, sp)
            if conn is not None and channel["version"]:
                _settings_set(conn, f"control.version.{agent_id}", channel["version"])
        else:
            channel["version"] = (_settings_get(conn, f"control.version.{agent_id}")
                                  if conn is not None else None) or None
        channel["available"] = bool(exe and not channel["probe_error"]
                                    and (channel["version"] or not probe))
        channel["caps"] = dict(ext.get("caps") or sp.get("caps") or {})
        channel["evidence"].append(
            f"executable={exe}; kind=external-cli; version={channel['version'] or '?'}")
        if conn is not None and channel["install_root"]:
            _settings_set(conn, f"control.install_root.{agent_id}", channel["install_root"])
        return channel

    if sp["transport"] == "none" or not sp.get("script_rel"):
        channel["transport"] = "none"
        channel["available"] = False
        channel["probe_error"] = ext_error or "未找到可用的非 UI 控制入口"
        reason = sp.get("reason") or channel["probe_error"]
        channel["caps"] = {cap: ("unsupported", reason) for cap in SESSION_CONTROL_CAPS}
        channel["evidence"].append(reason)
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

    channel["entry_kind"] = "bundled-script"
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


def _cli_env(channel: dict | None = None) -> dict:
    """构造外部 CLI 子进程环境。

    WorkBuddy 会话会注入 CODEBUDDY_CREDENTIALS_IN_MEMORY=1，让 CLI 只用内存认证存储。
    ACC 调用外部 CLI 时必须移除，否则 CLI 读不到已落盘的登录凭据，误报 Authentication required。
    """
    env = os.environ.copy()
    env.pop("CODEBUDDY_CREDENTIALS_IN_MEMORY", None)
    if channel:
        env.update({k: str(v) for k, v in (channel.get("env") or {}).items()})
    return env


def _run(argv: list[str], *, env: dict | None = None, cwd: str | None = None,
         timeout: float = 30.0) -> dict:
    full_env = _cli_env()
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
    if not channel.get("executable") and not (channel.get("node") and channel.get("script")):
        return None, "缺少可执行文件或 node+启动脚本"
    argv = _entry_argv(channel, sp.get("version_args", ["--version"]))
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
      inline      无头开关自带参数（`-p <text>`），提示词紧跟其后（ZCode/Qwen/豆包）
    prefix_args 用于子命令型 CLI（如 `traecli exec --json ...`）。
    """
    sp = spec(channel["agent_id"])
    flags = channel.get("flags") or sp.get("flags") or {}
    if channel.get("transport") == "none":
        raise ValueError(f"{channel['agent_id']} 没有可用的无头控制入口：{sp.get('reason')}")
    try:
        argv = _entry_argv(channel)
    except ValueError as exc:
        raise ValueError(f"{channel['agent_id']} 没有可用的无头控制入口：{sp.get('reason')}") from exc
    argv.extend([str(a) for a in (flags.get("prefix_args") or sp.get("prefix_args") or [])])
    inline = (flags.get("prompt_mode") or sp.get("prompt_mode", "positional")) == "inline"
    prompt_flag = flags.get("prompt_flag", "-p")
    if prompt_flag:
        argv.append(prompt_flag)
        if inline:
            argv.append(prompt)
    argv.extend(flags.get("prompt_extra") or [])
    if session_id and flags.get("session_id"):
        argv.extend([*flags["session_id"], session_id])
    if resume:
        resume_flag = flags.get("resume", ["--resume"])[0]
        if flags.get("resume_equals"):
            argv.append(f"{resume_flag}={resume}")
        else:
            argv.extend([*flags.get("resume", ["--resume"]), resume])
    elif cont and flags.get("continue"):
        argv.extend(flags["continue"])
    if cwd and flags.get("cwd"):
        argv.extend([*flags["cwd"], cwd])
    if permission_mode and flags.get("permission_mode"):
        argv.extend([*flags["permission_mode"], permission_mode])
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


def _close_streams(proc) -> None:
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(proc, name, None)
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


def cancel_pid(pid: int, *, wait: float = 5.0) -> dict:
    """终止 ACC 自己 spawn 的受控进程（含子进程树）。"""
    out = {"pid": pid, "killed": False, "detail": ""}
    if pid <= 0:
        out["detail"] = "非法 pid"
        return out
    if sys.platform == "win32":
        res = _run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=wait + 5)
        text = (res["stdout"] + res["stderr"]).strip()
        out["killed"] = (res["exit_code"] in (0, 128) or "not found" in text.lower()
                         or "没有找到" in text)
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
            f"entry_kind={channel.get('entry_kind')}",
            f"executable={channel.get('executable')}",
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
           install_dir: str | None = None, probe: bool = True,
           cli_path: str | None = None) -> list[dict]:
    ids = agents or list(CHANNEL_SPECS)
    rows = []
    for agent_id in ids:
        channel = resolve_channel(agent_id, install_dir=install_dir, conn=conn, probe=probe,
                                  cli_path=cli_path)
        record_capabilities(conn, channel)
        stored = {}
        for cap in SESSION_CONTROL_CAPS:
            stored[cap] = acc_continuity.get_capability(conn, agent_id, "session_control", cap)
        rows.append({
            "agent_id": agent_id, "display": channel["display"], "transport": channel["transport"],
            "entry_kind": channel.get("entry_kind"), "executable": channel.get("executable"),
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
    rows = matrix(conn, agents=ids, install_dir=args.install_dir, probe=args.probe,
                  cli_path=getattr(args, "cli", None))
    if args.format == "json":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    for row in rows:
        print(f"\n{row['agent_id']}  {row['display']}  [{row['transport']}]")
        if row["executable"] or row["script"]:
            print(f"  入口: {row['executable'] or row['script']}")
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
    channel = resolve_channel(args.agent, install_dir=args.install_dir, conn=conn,
                              cli_path=getattr(args, "cli", None))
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
    if getattr(args, "enqueue", False):
        job_mod = __import__("acc_jobs")
        payload = {
            "agent": args.agent, "prompt": args.prompt, "cwd": args.cwd, "timeout": args.timeout,
            "resume": args.resume, "session_id": args.session_id,
            "continue_latest": bool(args.continue_latest), "permission_mode": args.permission_mode,
            "surface": args.surface, "install_dir": args.install_dir, "cli": args.cli,
            "dry_run": bool(args.dry_run), "session": args.session,
        }
        job = job_mod.submit_job(conn, args.agent, "control.send", payload,
                                 key=getattr(args, "idempotency_key", None))
        if args.format == "json":
            print(json.dumps(job, ensure_ascii=False, indent=2))
        else:
            suffix = "（幂等命中，未重复创建）" if job.get("deduplicated") else ""
            print(f"已入队 {job['id']} [{job['state']}] control.send → {args.agent}{suffix}")
        raise SystemExit(0)
    if getattr(args, "auto_grant", False):
        grants = __import__("acc_grants")
        ws = args.cwd or os.getcwd()
        cres = grants.check_grant(conn, args.agent, "control.send", workspace=ws, path=ws, consume=True)
        if not cres.get("allowed"):
            kernel.die("control send 未通过作用域授权校验：" + str(cres.get("reason"))
                       + "（先运行 acc grant add 或去掉 --auto-grant）")
    channel = resolve_channel(args.agent, install_dir=args.install_dir, conn=conn,
                              cli_path=getattr(args, "cli", None))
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


# ---------------------------------------------------------------- ACP 通道
def acp_argv(channel: dict) -> list[str]:
    """ACP 入口 argv：独立 CLI 用规格里的 acp 子命令，内置脚本用 --acp。"""
    if channel.get("acp_argv"):
        return list(channel["acp_argv"])
    sp = spec(channel["agent_id"])
    flags = channel.get("flags") or sp.get("flags") or {}
    acp_flag = flags.get("acp") or (["--acp"] if sp.get("script_rel") else None)
    if not acp_flag:
        raise ValueError(f"{channel['agent_id']} 没有 ACP 入口（规格里既无 acp_argv 也无 acp 标志）")
    return _entry_argv(channel, acp_flag)


ACP_ACTION = "control.acp"


def parse_allow(text) -> tuple[str, ...]:
    acp_mod = __import__("acc_acp")
    if not text:
        return tuple(acp_mod.DEFAULT_ALLOW)
    if isinstance(text, (list, tuple)):
        items = tuple(str(x).strip().lower() for x in text if str(x).strip())
    else:
        items = tuple(x.strip().lower() for x in str(text).split(",") if x.strip())
    if not items:
        return tuple(acp_mod.DEFAULT_ALLOW)
    unknown = [x for x in items if x not in acp_mod.ALLOWABLE]
    if unknown:
        raise ValueError(f"未知工具类别：{unknown}（可选 {list(acp_mod.ALLOWABLE)}）")
    return items


def _grant_summary(grant: dict | None) -> dict | None:
    if not grant:
        return None
    keys = ("id", "agent_id", "action", "workspace", "allowed_paths", "denied_paths",
            "max_runs", "used_runs", "remaining_runs", "expires_at", "status")
    return {k: grant.get(k) for k in keys if k in grant}


def check_acp_grant(conn: sqlite3.Connection, agent_id: str, workdir: str, *,
                    consume: bool = True) -> dict:
    """工作区级门禁：命中一条 active 的 control.acp 授权（路径边界交给逐工具调用校验）。"""
    grants = __import__("acc_grants")
    return grants.check_grant(
        conn, agent_id, ACP_ACTION, workspace=workdir, path=None,
        consume=consume, enforce_paths=False,
    )


def run_acp(channel: dict, *, prompt: str, cwd: str | None = None, model: str | None = None,
            timeout: float = 600.0, allow: tuple[str, ...] | None = None,
            resume_session: str | None = None, dry_run: bool = False,
            event_log: str | None = None, conn: sqlite3.Connection | None = None,
            require_grant: bool = True, consume_grant: bool = True, **kwargs) -> dict:
    """让外部 Agent 通过 ACP 跑一轮带工具的任务。

    两层约束：
      1) 授权（consent_grants）：默认必须命中一条 control.acp 授权（agent + 工作区 + 次数/过期），
         命中后扣减一次；其 allowed_paths/denied_paths 作为本轮工具可触达路径边界。
      2) 工具类别白名单（allow）：read/search/edit/execute... 默认只读。
    """
    acp_mod = __import__("acc_acp")
    argv = acp_argv(channel)
    workdir = os.path.abspath(cwd) if cwd else os.getcwd()
    result = {"agent_id": channel["agent_id"], "transport": "acp", "argv": argv,
              "cwd": workdir, "allow": list(allow or acp_mod.DEFAULT_ALLOW), "dry_run": dry_run,
              "grant": None, "grant_bypassed": False, "scope": {}, "scope_denials": [],
              "ok": False, "failure_reason": None, "detail": None, "text": "",
              "thought": "", "tools": [], "permissions": [], "stop_reason": None,
              "session_id": resume_session, "events": [], "duration_ms": 0}

    def _grant_hint() -> str:
        return (f"未命中 {ACP_ACTION} 授权，拒绝执行。先授权：acc grant add --agent {channel['agent_id']}"
                f" --action {ACP_ACTION} --workspace \"{workdir}\" [--allow-path DIR] [--deny-path DIR]"
                " [--max-runs N] [--expires-in MIN]")

    if require_grant:
        if conn is None:
            result["failure_reason"] = "grant_unavailable"
            result["detail"] = "未提供数据库连接，无法校验 " + ACP_ACTION + " 授权"
            return result
        gres = check_acp_grant(conn, channel["agent_id"], workdir, consume=False)
        if dry_run:
            # 预览不扣减
            if gres.get("allowed"):
                result["grant"] = _grant_summary(gres.get("grant"))
            else:
                result["failure_reason"] = "grant_denied"
                result["detail"] = _grant_hint()
            return result
        if not gres.get("allowed"):
            result["failure_reason"] = "grant_denied"
            rejected = "; ".join(f"{r.get('grant')}:{r.get('reason')}"
                                 for r in (gres.get("rejections") or [])[:6])
            result["detail"] = _grant_hint() + (f"（{rejected}）" if rejected else "")
            return result
        if consume_grant:
            gres = check_acp_grant(conn, channel["agent_id"], workdir, consume=True)
            if not gres.get("allowed"):
                result["failure_reason"] = "grant_denied"
                result["detail"] = "授权在扣减时失效：" + "; ".join(
                    f"{r.get('grant')}:{r.get('reason')}" for r in (gres.get("rejections") or [])[:6])
                return result
        grant = gres.get("grant") or {}
        result["grant"] = _grant_summary(grant)
        result["scope"] = {
            "allowed_paths": grant.get("allowed_paths") or [],
            "denied_paths": grant.get("denied_paths") or [],
        }
    else:
        result["grant_bypassed"] = True

    if dry_run:
        return result

    def _log(event: dict) -> None:
        if not event_log:
            return
        try:
            with open(event_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass
    out = acp_mod.run_turn(
        argv, prompt, cwd=workdir, model=model, timeout=timeout,
        allow=tuple(allow or acp_mod.DEFAULT_ALLOW), env=channel.get("env") or {},
        session_id=resume_session, resume=bool(resume_session), on_event=_log,
        scope=result["scope"] or None,
    )
    for key in ("ok", "failure_reason", "detail", "text", "thought", "tools",
                "permissions", "scope_denials", "stop_reason", "session_id", "events", "duration_ms"):
        result[key] = out.get(key)
    result["agent_info"] = out.get("agent_info") or {}
    return result


def _print_acp_result(agent_id: str, result: dict) -> None:
    status = "OK" if result["ok"] else f"失败({result['failure_reason']})"
    if result["dry_run"]:
        status = "DRY-RUN" if result["failure_reason"] is None else f"DRY-RUN（将被拒绝: {result['failure_reason']}）"
    print(f"{agent_id} -> ACP {status}  {result['duration_ms']}ms  session={result['session_id']}")
    print(f"  argv: {' '.join(result['argv'])}")
    print(f"  cwd: {result['cwd']}")
    print(f"  allow: {','.join(result['allow'])}")
    if result.get("grant_bypassed"):
        print("  授权: 已绕过（--no-grant，仅调试）")
    elif result.get("grant"):
        g = result["grant"]
        left = f"，剩余 {g['remaining_runs']} 次" if g.get("remaining_runs") is not None else ""
        print(f"  授权: {g['id']} {g['action']} · {g['agent_id']} · {g['workspace']}{left}")
        if g.get("allowed_paths") or g.get("denied_paths"):
            print(f"  路径边界: allow={g.get('allowed_paths') or '不限'} deny={g.get('denied_paths') or '无'}")
    if result["detail"]:
        print(f"  detail: {result['detail']}")
    if result["tools"]:
        print("  工具调用:")
        for tool in result["tools"]:
            print(f"    - {tool.get('title') or tool.get('id')} [{tool.get('status')}]")
    if result["permissions"]:
        denied = [p for p in result["permissions"] if not p.get("allowed")]
        print(f"  授权决定 {len(result['permissions'])} 次，拒绝 {len(denied)} 次")
    if result.get("scope_denials"):
        print(f"  路径边界拒绝 {len(result['scope_denials'])} 次")
    if result["text"]:
        print("  回复:")
        print("    " + result["text"].replace("\n", "\n    ")[:2000])


def cmd_control_acp(args) -> None:
    conn = kernel.connect()
    try:
        allow = parse_allow(args.allow)
    except ValueError as exc:
        kernel.die(str(exc))
    if getattr(args, "enqueue", False):
        job_mod = __import__("acc_jobs")
        payload = {
            "agent": args.agent, "prompt": args.prompt, "cwd": args.cwd, "model": args.model,
            "timeout": args.timeout, "allow": list(allow), "resume_session": args.resume_session,
            "install_dir": args.install_dir, "cli": args.cli, "event_log": args.event_log,
            "require_grant": not args.no_grant,
        }
        job = job_mod.submit_job(conn, args.agent, "control.acp", payload,
                                 key=getattr(args, "idempotency_key", None))
        if args.format == "json":
            print(json.dumps(job, ensure_ascii=False, indent=2))
        else:
            suffix = "（幂等命中，未重复创建）" if job.get("deduplicated") else ""
            print(f"已入队 {job['id']} [{job['state']}] control.acp → {args.agent}{suffix}")
            print("  执行: acc job run   （或 acc job run --id " + job["id"] + "）")
        raise SystemExit(0)
    channel = resolve_channel(args.agent, install_dir=args.install_dir, conn=conn,
                              cli_path=getattr(args, "cli", None))
    if not args.dry_run and not channel.get("executable") and not channel.get("script"):
        kernel.die(f"{args.agent} 没有可用的 ACP 入口：{channel.get('probe_error') or channel.get('reason')}")
    result = run_acp(channel, prompt=args.prompt, cwd=args.cwd, model=args.model,
                     timeout=args.timeout, allow=allow, resume_session=args.resume_session,
                     dry_run=args.dry_run, event_log=args.event_log, conn=conn,
                     require_grant=not args.no_grant)
    if not args.dry_run:
        _record_acp_turn(conn, channel, result, session=args.session)
        if result["ok"]:
            _record_acp_caps(conn, channel, result)
    if args.format == "json":
        payload = dict(result)
        if not args.events:
            payload.pop("events", None)
            payload.pop("scope_denials", None)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_acp_result(args.agent, result)
    raise SystemExit(0 if result["ok"] or args.dry_run else 1)


def _record_acp_turn(conn: sqlite3.Connection, channel: dict, result: dict,
                     *, session: str | None = None) -> None:
    grant = result.get("grant") or {}
    payload = {
        "agent_id": channel["agent_id"], "transport": "acp", "ok": result["ok"],
        "failure_reason": result["failure_reason"], "detail": result["detail"],
        "duration_ms": result["duration_ms"], "argv": result["argv"],
        "allow": result["allow"], "session_id": result["session_id"],
        "stop_reason": result["stop_reason"], "tools": result["tools"],
        "permissions": result["permissions"], "cwd": result.get("cwd"),
        "grant_id": grant.get("id"), "grant_bypassed": bool(result.get("grant_bypassed")),
        "scope": result.get("scope") or {},
        "scope_denials": result.get("scope_denials") or [],
        "reply_excerpt": (result["text"] or "")[:1000],
    }
    key = f"acp:{channel['agent_id']}:{result['session_id'] or '-'}:{int(time.time() * 1000)}"
    conn.execute(
        "INSERT OR IGNORE INTO events(ts,type,work_id,attempt_id,agent_id,actor,payload,dedupe_key)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (kernel.now(), "control.acp_turn_completed" if result["ok"] else "control.acp_turn_failed",
         None, None, channel["agent_id"], "acp_client",
         json.dumps(payload, ensure_ascii=False), key),
    )
    conn.commit()


def _record_acp_caps(conn: sqlite3.Connection, channel: dict, result: dict) -> None:
    """ACP 实测通过后，把有证据的能力写成 supported（不猜）。"""
    sid = result["session_id"]
    text_events = sum(1 for e in result["events"] if e.get("kind") == "agent_message_chunk")
    channel["caps"] = dict(channel.get("caps") or {})
    channel["caps"]["start"] = ("supported", f"ACP session/new 返回 sessionId={sid}")
    channel["caps"]["send_message"] = (
        "supported", f"ACP session/prompt → stopReason={result['stop_reason']}，"
                     f"文本事件 {text_events} 条，工具调用 {len(result['tools'])} 次")
    channel["caps"]["read_status"] = (
        "supported", "ACP 事件流（session/update）+ 退出码；每次运行落 events 表供审计")
    record_capabilities(conn, channel, verified_by="acc control acp")


def cmd_control_cancel(args) -> None:
    out = cancel_pid(args.pid)
    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    print(f"pid={out['pid']} killed={out['killed']} {out['detail']}")


class AppServerError(Exception):
    """ZCode app-server 协议调用失败。"""


class ZCodeAppServer:
    """ZCode app-server 最小客户端（newline-JSON，非 JSON-RPC）。

    只做受控的 stdio 调用：按 id 匹配响应、忽略通知、超时抛错，close() 终止自己拉起的进程树。
    """

    def __init__(self, channel: dict, *, timeout: float = 15.0):
        self.channel = channel
        self.timeout = float(timeout)
        self.proc: subprocess.Popen | None = None
        self._next_id = 0
        self._responses: dict = {}
        self._cond = threading.Condition()
        self._stderr_lines: list[str] = []
        self._closed = False

    def start(self):
        if not self.channel.get("executable") and not (self.channel.get("node") and self.channel.get("script")):
            raise AppServerError("ZCode 控制入口缺少可执行文件或 node/脚本")
        env = _cli_env(self.channel)
        try:
            argv = _entry_argv(self.channel, ["app-server", "--stdio"])
        except ValueError as exc:
            raise AppServerError(str(exc))
        try:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", env=env,
                cwd=self.channel.get("cwd") or None,
            )
        except OSError as exc:
            raise AppServerError(f"启动 ZCode app-server 失败：{exc}")
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        return self

    def _read_stdout(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and "id" in obj and ("result" in obj or "error" in obj):
                    with self._cond:
                        self._responses[obj["id"]] = obj
                        self._cond.notify_all()
        except Exception:
            pass
        finally:
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def _read_stderr(self):
        try:
            for line in self.proc.stderr:
                self._stderr_lines.append(line.rstrip())
                if len(self._stderr_lines) > 50:
                    self._stderr_lines = self._stderr_lines[-50:]
        except Exception:
            pass

    def call(self, method: str, params: dict | None = None, *, timeout: float | None = None):
        if self.proc is None or self.proc.poll() is not None:
            raise AppServerError("app-server 未运行或已退出")
        self._next_id += 1
        rid = self._next_id
        payload = {"id": rid, "method": method, "params": params or {}}
        try:
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise AppServerError(f"写入 app-server 失败：{exc}")
        wait_s = self.timeout if timeout is None else float(timeout)
        deadline = time.time() + wait_s
        with self._cond:
            while rid not in self._responses:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise AppServerError(f"{method} 超时（{wait_s}s）")
                if self._closed or self.proc.poll() is not None:
                    if rid in self._responses:
                        break
                    tail = " ".join(self._stderr_lines)[:200]
                    raise AppServerError(f"app-server 已退出（code={self.proc.poll()}）：{tail}")
                self._cond.wait(min(0.2, remaining))
            obj = self._responses.pop(rid)
        if "error" in obj:
            err = obj.get("error") or {}
            raise AppServerError(f"{method} 返回错误 {err.get('code')}: {err.get('message')}")
        return obj.get("result")

    def close(self) -> dict:
        if self.proc is None:
            return {"pid": None, "killed": False, "detail": "not_started"}
        if self.proc.poll() is None:
            res = cancel_pid(self.proc.pid)
            deadline = time.time() + 5
            while self.proc.poll() is None and time.time() < deadline:
                time.sleep(0.1)
            if self.proc.poll() is None:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            out = {"pid": self.proc.pid, "killed": self.proc.poll() is not None,
                   "exited": self.proc.poll() is not None, "detail": res.get("detail", "")}
            _close_streams(self.proc)
            return out
        _close_streams(self.proc)
        return {"pid": self.proc.pid, "killed": True, "exited": True, "detail": "already_exited"}


def zcode_appserver_probe(channel: dict, *, timeout: float = 15.0) -> dict:
    """只读探测 ZCode app-server：session/list + 首个会话 getState + 取消进程。"""
    out = {"ok": False, "sessions": 0, "state": None, "session_id": None,
           "close": None, "error": None}
    client = ZCodeAppServer(channel, timeout=timeout)
    try:
        client.start()
        res = client.call("session/list", {})
        sessions = res.get("sessions") if isinstance(res, dict) else None
        if not isinstance(sessions, list):
            raise AppServerError("session/list 响应缺少 sessions 列表")
        out["sessions"] = len(sessions)
        if sessions and isinstance(sessions[0], dict):
            sid = sessions[0].get("sessionId")
            out["session_id"] = sid
            if sid:
                st = client.call("session/lifecycle/getState", {"sessionId": sid})
                out["state"] = st.get("state") if isinstance(st, dict) else str(st)
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        out["close"] = client.close()
    return out


def sync_zcode_usage(conn, channel: dict, *, max_sessions: int = 100, timeout: float = 15.0) -> dict:
    """只读同步 ZCode app-server session/usage 到 host_usage（累计快照按 dedupe_key 更新）。"""
    import acc_host_usage as hu  # 延迟导入，避免与 acc_host_usage 的 CLI 入口形成循环

    if not channel.get("executable") and not (channel.get("node") and channel.get("script")):
        raise ValueError(f"ZCode 控制入口不可用：{channel.get('probe_error') or '缺少可执行文件或 node/script'}")
    if conn.execute("SELECT id FROM agents WHERE id='zcode'").fetchone() is None:
        conn.execute(
            "INSERT INTO agents(id,name,product,plan,managed_by,formats,role,capabilities,quota_state,"
            "host,adapter,data_source,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("zcode", "ZCode", "ZCode", "free", "user", "manual", "executor", "unknown",
             "unknown", "local-pc", "zcode-local-v1", "zcode-app-server", kernel.now()),
        )
        conn.commit()
    summary = {"agent_id": "zcode", "adapter": "zcode-app-server", "sessions": 0,
               "created": 0, "updated": 0, "unchanged": 0, "skipped": 0,
               "errors": [], "rows": [], "close": None}
    client = ZCodeAppServer(channel, timeout=timeout)
    try:
        client.start()
        res = client.call("session/list", {})
        sessions = res.get("sessions") if isinstance(res, dict) else None
        if not isinstance(sessions, list):
            raise AppServerError("session/list 响应缺少 sessions 列表")
        for s in sessions[:max(1, int(max_sessions))]:
            sid = s.get("sessionId") if isinstance(s, dict) else None
            if not sid:
                continue
            summary["sessions"] += 1
            try:
                usage = client.call("session/usage", {"sessionId": sid})
            except AppServerError as exc:
                summary["skipped"] += 1
                summary["errors"].append(f"{sid}: {exc}")
                continue
            if not isinstance(usage, dict):
                summary["skipped"] += 1
                summary["errors"].append(f"{sid}: session/usage 响应非对象")
                continue
            total = usage.get("totalTokens")
            inp = usage.get("inputTokens")
            outp = usage.get("outputTokens")
            if total is None and inp is None and outp is None:
                summary["skipped"] += 1
                summary["errors"].append(f"{sid}: session/usage 未返回 token 字段")
                continue
            updated_ms = s.get("updatedAt")
            ts = None
            if isinstance(updated_ms, (int, float)) and updated_ms > 0:
                ts = datetime.fromtimestamp(updated_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            workspace = s.get("workspace") if isinstance(s.get("workspace"), dict) else {}
            evidence = {"session_id": sid, "workspace": workspace.get("workspacePath"),
                        "session_status": s.get("status"), "usage": usage}
            rec = hu.record_usage(
                conn, agent_id="zcode", source="zcode.session_usage", adapter="zcode-app-server",
                host="ZCode", model="", prompt_tokens=inp, completion_tokens=outp,
                total_tokens=total, cost_amount=None, confidence="reported", session_id=sid,
                ts=ts, evidence=evidence, note="ZCode app-server session/usage（累计快照）",
                dedupe_key=f"zcode:session_usage:{sid}",
            )
            outcome = rec["outcome"]
            if outcome == "existing":
                outcome = "unchanged"
            if outcome in summary:
                summary[outcome] += 1
            row = rec["row"]
            summary["rows"].append({"id": row["id"], "session_id": sid, "outcome": outcome,
                                    "total_tokens": row["total_tokens"],
                                    "confidence": row["confidence"]})
    finally:
        summary["close"] = client.close()
    return summary


def _probe_spawn_cancel(channel: dict, extra_args: list[str], *, wait: float = 1.0) -> dict:
    """启动真实 CLI 子进程并验证 ACC cancel_pid 能终止它（不触发模型调用）。"""
    if not channel.get("executable") and not (channel.get("node") and channel.get("script")):
        return {"ok": False, "detail": "缺少可执行文件或 node/script", "pid": None}
    env = _cli_env(channel)
    try:
        argv = _entry_argv(channel, extra_args)
    except ValueError as exc:
        return {"ok": False, "detail": str(exc), "pid": None}
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", env=env)
    except OSError as exc:
        return {"ok": False, "detail": f"spawn 失败：{exc}", "pid": None}
    time.sleep(wait)
    if proc.poll() is not None:
        out = ""
        try:
            out = ((proc.stdout.read() if proc.stdout else "") + (proc.stderr.read() if proc.stderr else ""))
        except Exception:
            pass
        _close_streams(proc)
        return {"ok": False, "pid": proc.pid,
                "detail": f"进程提前退出 rc={proc.returncode}：{' '.join(out.split())[:160]}"}
    res = cancel_pid(proc.pid)
    deadline = time.time() + 5
    while proc.poll() is None and time.time() < deadline:
        time.sleep(0.1)
    exited = proc.poll() is not None
    if not exited:
        try:
            proc.kill()
        except Exception:
            pass
    _close_streams(proc)
    return {"ok": exited, "pid": proc.pid,
            "detail": f"spawned pid={proc.pid}（{'+'.join(extra_args)}）存活 {wait}s，"
                      f"cancel_pid killed={res.get('killed')} exit_code={proc.poll()}"}


def _find_session_id(result_json, stdout: str) -> str | None:
    def walk(obj):
        if isinstance(obj, dict):
            for key in ("session_id", "sessionId", "sessionID", "conversation_id", "thread_id"):
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            for val in obj.values():
                got = walk(val)
                if got:
                    return got
        elif isinstance(obj, list):
            for val in obj:
                got = walk(val)
                if got:
                    return got
        return None

    candidates = []
    if result_json is not None:
        candidates.append(result_json)
    for line in (stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                candidates.append(json.loads(line))
            except ValueError:
                continue
    for obj in candidates:
        sid = walk(obj)
        if sid:
            return sid
    match = re.search(r"\bsess_[A-Za-z0-9_-]{6,}\b", stdout or "")
    return match.group(0) if match else None


def _live_probe(channel: dict, *, prompt: str, timeout: float, cwd: str | None) -> tuple[dict, str]:
    caps: dict = {}
    with tempfile.TemporaryDirectory(prefix="acc-control-probe-") as td:
        res = run_headless(channel, prompt=prompt, timeout=timeout, cwd=cwd or td)
    ev = (f"live exit={res['exit_code']} duration_ms={res['duration_ms']} "
          f"failure_reason={res['failure_reason'] or '-'} ok={res['ok']}")
    if res["ok"]:
        caps["start"] = {"state": "supported", "evidence": f"headless 最小调用成功：{ev}",
                         "note": "真实 CLI 调用（临时工作目录）"}
        caps["send_message"] = {"state": "supported", "evidence": f"单次 headless 消息投递成功：{ev}",
                                "note": ""}
        caps["read_status"] = {"state": "supported", "evidence": f"headless 退出码/结构化结果可读：{ev}",
                               "note": ""}
        sid = _find_session_id(res.get("result_json"), res.get("stdout", ""))
        flags = spec(channel["agent_id"]).get("flags") or {}
        if sid and flags.get("resume"):
            with tempfile.TemporaryDirectory(prefix="acc-control-probe-") as td2:
                res2 = run_headless(channel, prompt=prompt, timeout=timeout, cwd=cwd or td2, resume=sid)
            ev2 = (f"resume session={sid} exit={res2['exit_code']} ok={res2['ok']} "
                   f"failure_reason={res2['failure_reason'] or '-'}")
            if res2["ok"]:
                caps["resume"] = {"state": "supported", "evidence": f"续会话最小调用成功：{ev2}", "note": ""}
            else:
                caps["resume"] = {"state": "unknown",
                                  "evidence": f"续会话失败：{ev2} detail={res2.get('detail') or ''}",
                                  "note": "续会话未通过，不声明 supported"}
        else:
            caps["resume"] = {"state": "unknown",
                              "evidence": f"未解析到会话 ID 或该 Agent 无 --resume 开关（{ev}）", "note": ""}
    else:
        detail = res.get("detail") or ""
        reason = res.get("failure_reason") or "unknown"
        caps["start"] = {"state": "unknown",
                         "evidence": f"live 最小调用被门禁/错误挡住：reason={reason} detail={detail}",
                         "note": "未通过端到端验证，不声明 supported"}
        caps["send_message"] = {"state": "unknown",
                                "evidence": f"live 最小调用被门禁/错误挡住：reason={reason}", "note": ""}
        caps["resume"] = {"state": "unknown",
                          "evidence": f"未获得可用会话 ID（reason={reason}）", "note": ""}
        caps["read_status"] = {"state": "unknown",
                               "evidence": f"live 调用未成功，无法验证结构化状态（reason={reason}）", "note": ""}
    return caps, ev


def verify_channel(conn: sqlite3.Connection, agent_id: str, *, install_dir: str | None = None,
                   live: bool = False, timeout: float = 60.0,
                   prompt: str = "只回复 ACC_PROBE_OK", cwd: str | None = None,
                   cli_path: str | None = None) -> dict:
    """按能力逐项验证控制通道并把证据写入 adapter_capabilities。

    - 默认非 live：只做无模型调用探测（version/help、真实进程启动+取消、ZCode app-server 只读握手）；
    - `live=True`：额外执行一次最小 headless 调用（临时工作目录），只有真实成功才声明 supported；
      被登录/模型/额度门禁挡住时保持 unknown 并保存门禁证据。
    """
    channel = resolve_channel(agent_id, install_dir=install_dir, conn=conn, probe=True,
                              cli_path=cli_path)
    caps: dict[str, dict] = {}
    checked_at = kernel.now()
    if channel["transport"] == "none":
        reason = channel.get("reason") or "无可用非 UI 控制入口"
        for cap in SESSION_CONTROL_CAPS:
            caps[cap] = {"state": "unsupported", "evidence": reason, "note": reason}
    else:
        entry_ok = bool(channel.get("available"))
        entry_ev = "; ".join(filter(None, [
            f"entry_kind={channel.get('entry_kind')}",
            f"executable={channel.get('executable')}",
            f"script={channel.get('script')}", f"node={channel.get('node')}",
            f"version={channel.get('version') or '?'}", channel.get("probe_error") or "",
        ]))
        help_res = None
        help_text = ""
        try:
            help_argv = _entry_argv(channel, ["--help"])
        except ValueError:
            help_argv = None
        if help_argv:
            help_res = _run(help_argv, env=channel.get("env"), timeout=20)
            help_text = (help_res["stdout"] or "") + "\n" + (help_res["stderr"] or "")
        flags = {
            "print": bool(re.search(r"(^|\s)(-p|--print)(\s|,|$)", help_text)),
            "resume": bool(re.search(r"(^|\s)(-r|--resume)(\s|,|$)", help_text)),
            "stream": "stream-json" in help_text or "--input-format" in help_text,
            "json": "--output-format" in help_text or "--json" in help_text,
        }
        help_ev = f"help_rc={help_res['exit_code'] if help_res else 'n/a'}; flags={flags}"
        caps["start"] = {"state": "unknown",
                         "evidence": f"未做 live 最小调用（{help_ev}）",
                         "note": "help 中出现无头开关不等于端到端可用"}
        caps["resume"] = {"state": "unknown",
                          "evidence": f"未做 live 续会话调用（{help_ev}）", "note": ""}
        caps["send_message"] = {"state": "unknown",
                                "evidence": f"未做 live 消息发送验证（{help_ev}）", "note": ""}
        if agent_id == "zcode":
            app_probe = zcode_appserver_probe(channel, timeout=min(15.0, max(3.0, timeout)))
            if app_probe.get("ok"):
                close = app_probe.get("close") or {}
                if close.get("killed"):
                    caps["cancel"] = {
                        "state": "supported",
                        "evidence": f"真实 app-server pid={close.get('pid')} 启动并 cancel_pid 终止；{entry_ev}",
                        "note": "真实 ZCode app-server 进程取消",
                    }
                else:
                    caps["cancel"] = {"state": "unknown",
                                      "evidence": f"app-server 进程未能确认终止：{close}", "note": ""}
                caps["read_status"] = {
                    "state": "supported",
                    "evidence": (f"app-server session/list 返回 {app_probe.get('sessions')} 个会话；"
                                 f"getState={app_probe.get('state')}；{entry_ev}"),
                    "note": "真实 app-server 只读响应（session/list + session/lifecycle/getState）",
                }
            else:
                err = app_probe.get("error") or "未知错误"
                caps["cancel"] = {"state": "unknown", "evidence": f"app-server 探测失败：{err}", "note": ""}
                caps["read_status"] = {"state": "unknown", "evidence": f"app-server 探测失败：{err}", "note": ""}
        else:
            acp_probe_args = ((spec(agent_id).get("flags") or {}).get("acp_probe"))
            if acp_probe_args:
                cancel_probe = _probe_spawn_cancel(channel, acp_probe_args)
                if cancel_probe["ok"]:
                    caps["cancel"] = {"state": "supported",
                                      "evidence": f"{cancel_probe['detail']}；{entry_ev}",
                                      "note": "真实 CLI --acp 进程启动并由 ACC 取消"}
                else:
                    caps["cancel"] = {"state": "unknown",
                                      "evidence": f"--acp 进程取消探测未通过：{cancel_probe['detail']}", "note": ""}
            else:
                caps["cancel"] = {"state": "unknown",
                                  "evidence": f"该入口没有非模型的长驻探测参数，未做取消实测（{entry_ev}）",
                                  "note": "需用真实长任务或后续 app-server/daemon 探测补齐"}
            caps["read_status"] = {
                "state": "unknown",
                "evidence": (f"非 live 未验证会话状态读取（{entry_ev}）；"
                             "只读观察状态另由 workbuddy-local-v1/workbuddy-ai-local-v1 提供"),
                "note": "会话状态读取需 --live 或无头调用成功后才声明 supported",
            }
        if live:
            if not entry_ok:
                for cap in ("start", "resume", "send_message", "read_status"):
                    caps[cap] = {"state": "unknown",
                                 "evidence": f"入口不可用：{channel.get('probe_error') or entry_ev}", "note": ""}
            else:
                live_caps, _ = _live_probe(channel, prompt=prompt, timeout=timeout, cwd=cwd)
                for cap, info in live_caps.items():
                    if cap == "read_status" and caps.get(cap, {}).get("state") == "supported" \
                            and info["state"] == "unknown":
                        continue
                    caps[cap] = info
    for cap in SESSION_CONTROL_CAPS:
        info = caps.get(cap) or {"state": "unknown", "evidence": "未验证", "note": ""}
        acc_continuity.set_capability(conn, agent_id, "session_control", cap, info["state"],
                                      info["evidence"], verified_by="acc control verify",
                                      note=info.get("note", ""))
    kernel.log(conn, "control.verified", "acc", agent_id=agent_id,
               payload={"live": bool(live), "version": channel.get("version"),
                        "capabilities": {c: caps[c]["state"] for c in SESSION_CONTROL_CAPS}})
    conn.commit()
    return {
        "agent_id": agent_id, "display": channel["display"], "product": channel["product"],
        "transport": channel["transport"], "entry_kind": channel.get("entry_kind"),
        "executable": channel.get("executable"), "version": channel.get("version"),
        "script": channel.get("script"), "install_root": channel.get("install_root"),
        "gate": channel.get("gate"), "reason": channel.get("reason"),
        "live": bool(live), "checked_at": checked_at, "capabilities": caps,
    }


def cmd_control_verify(args) -> None:
    conn = kernel.connect()
    try:
        result = verify_channel(conn, args.agent, install_dir=args.install_dir, live=args.live,
                                timeout=args.timeout, prompt=args.prompt, cwd=args.cwd,
                                cli_path=getattr(args, "cli", None))
    finally:
        conn.close()
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"{result['agent_id']}  {result['display']}  [{result['transport']}]  "
          f"version={result['version'] or '?'}  live={result['live']}")
    if result.get("gate"):
        print(f"  门禁：{result['gate']}")
    if result.get("reason"):
        print(f"  结论：{result['reason']}")
    for cap in SESSION_CONTROL_CAPS:
        info = result["capabilities"][cap]
        print(f"  {cap}: {info['state']}")
        print(f"    证据：{info['evidence']}")
        if info.get("note"):
            print(f"    说明：{info['note']}")


def add_parser(sub) -> None:
    pc = sub.add_parser(
        "control",
        help="控制通道：首批 Agent 的非 UI 入口发现 / 调用计划 / 受控调用 / 取消",
    ).add_subparsers(dest="sub", required=True)

    x = pc.add_parser("matrix", help="控制通道矩阵（入口、版本、门禁、session_control 能力）")
    x.add_argument("--agent", default=None, choices=list(CHANNEL_SPECS))
    x.add_argument("--install-dir", default=None)
    x.add_argument("--cli", default=None, help="显式指定官方独立 CLI 路径（也可用 ACC_<AGENT>_CLI）")
    x.add_argument("--no-probe", dest="probe", action="store_false",
                   help="不重新跑 --version，用上次探测结果")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_matrix, probe=True)

    x = pc.add_parser("verify", help="按能力逐项验证控制通道并写入 adapter_capabilities（默认不调用模型；--live 做最小真实调用）")
    x.add_argument("--agent", required=True, choices=list(CHANNEL_SPECS))
    x.add_argument("--install-dir", default=None)
    x.add_argument("--cli", default=None, help="显式指定官方独立 CLI 路径")
    x.add_argument("--live", action="store_true", help="执行一次最小 headless 真实调用（临时工作目录；可能受登录/额度门禁限制）")
    x.add_argument("--prompt", default="只回复 ACC_PROBE_OK")
    x.add_argument("--timeout", type=float, default=60.0)
    x.add_argument("--cwd", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_verify)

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
    x.add_argument("--cli", default=None, help="显式指定官方独立 CLI 路径")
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
    x.add_argument("--cli", default=None, help="显式指定官方独立 CLI 路径")
    x.add_argument("--timeout", type=float, default=300.0)
    x.add_argument("--dry-run", action="store_true")
    x.add_argument("--enqueue", action="store_true",
                   help="v1.19：不执行，写入持久 job 队列（配 --idempotency-key 幂等；用 acc job run 执行）")
    x.add_argument("--idempotency-key", default=None, help="v1.19：入队幂等 key")
    x.add_argument("--auto-grant", action="store_true",
                   help="v1.19：执行前按作用域授权校验并扣减一次")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_send)

    x = pc.add_parser(
        "acp",
        help="用 ACP（stdio JSON-RPC）驱动外部 Agent 跑一轮带工具的任务：权限由 ACC 应答，终端由 ACC 托管",
    )
    x.add_argument("--agent", required=True, choices=list(CHANNEL_SPECS))
    x.add_argument("--prompt", required=True)
    x.add_argument("--cwd", default=None, help="Agent 的工作目录（默认当前目录）")
    x.add_argument("--model", default=None, help="ACP session/new 的模型 id")
    x.add_argument("--allow", default="read,search",
                   help="放行的工具类别，逗号分隔：read,search,think,fetch,edit,execute,other（默认只读）")
    x.add_argument("--no-grant", action="store_true",
                   help="绕过 consent_grants 的 control.acp 授权门禁（仅调试；默认必须命中授权）")
    x.add_argument("--resume-session", default=None, help="ACP 原生 sessionId，走 session/load 恢复")
    x.add_argument("--session", default=None, help="记录事件用的 ACC Session ID")
    x.add_argument("--install-dir", default=None)
    x.add_argument("--cli", default=None, help="显式指定 CLI 路径")
    x.add_argument("--timeout", type=float, default=600.0)
    x.add_argument("--event-log", default=None, help="把 ACP 事件流按 JSONL 追加写入该文件")
    x.add_argument("--events", action="store_true", help="--format json 时包含完整事件流")
    x.add_argument("--dry-run", action="store_true", help="只打印入口/授权预览，不扣减、不执行")
    x.add_argument("--enqueue", action="store_true",
                   help="v1.22：不执行，落成 control.acp job 入队（配 --idempotency-key 幂等；用 acc job run 执行）")
    x.add_argument("--idempotency-key", default=None, help="v1.22：入队幂等 key")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_acp)

    x = pc.add_parser("cancel", help="终止 ACC 自己 spawn 的受控进程树")
    x.add_argument("--pid", type=int, required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_control_cancel)
