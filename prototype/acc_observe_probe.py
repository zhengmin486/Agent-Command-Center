#!/usr/bin/env python3
"""ACC v1.1 首批 6 个 Agent 的本地只读数据源探测（不写外部数据、不调用模型）。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import acc as kernel

SQLITE_MAGIC = b"SQLite format 3\x00"


def _sqlite_header(path: Path) -> bytes:
    try:
        with path.open("rb") as fh:
            return fh.read(16)
    except OSError:
        return b""


def _sqlite_probe(path: Path, count_sql: str | None = None) -> dict:
    header = _sqlite_header(path)
    if not header:
        return {"exists": path.is_file(), "plaintext_sqlite": False, "error": "unreadable"}
    if not header.startswith(SQLITE_MAGIC):
        return {"exists": True, "plaintext_sqlite": False, "error": "encrypted_or_unknown_format"}
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            out = {"exists": True, "plaintext_sqlite": True, "tables": len(tables)}
            if count_sql:
                try:
                    out["row_count"] = conn.execute(count_sql).fetchone()[0]
                except sqlite3.Error as exc:
                    out["count_error"] = str(exc)[:120]
            return out
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"exists": True, "plaintext_sqlite": True, "error": str(exc)[:120]}


def _workbuddy_entry(home: Path, name: str, folder: str, adapter: str, observed_cmd: str) -> dict:
    root = home / folder
    db = root / "workbuddy.db"
    projects = root / "projects"
    entry = {
        "agent_id": "workbuddy-ai" if folder == ".workbuddy-ai" else "workbuddy",
        "name": name, "adapter": adapter, "observe_mode": "local-sqlite+jsonl",
        "data_source": str(db), "command": observed_cmd,
        "local_read": "unavailable", "status": "missing",
    }
    if not db.is_file():
        return entry
    probe = _sqlite_probe(db, "SELECT COUNT(*) FROM sessions")
    entry["sqlite"] = probe
    if not probe.get("plaintext_sqlite"):
        entry["status"] = "unreadable"
        entry["notes"] = ["workbuddy.db 存在但不是可读的明文 SQLite"]
        return entry
    if "row_count" in probe:
        entry["local_read"] = "supported"
        entry["status"] = "ready" if probe["row_count"] > 0 else "empty"
        entry["projects_dir_exists"] = projects.is_dir()
        entry["notes"] = ["只读本地 SQLite/JSONL；控制会话仍需单独适配器"]
    else:
        entry["status"] = "unreadable"
        entry["notes"] = [probe.get("count_error") or probe.get("error") or "读取失败"]
    return entry


def _doubao_entry(localappdata: Path) -> dict:
    root = localappdata / "Doubao" / "User Data" / "sdk_storage"
    entry = {
        "agent_id": "doubao", "name": "豆包桌面", "adapter": None,
        "observe_mode": "unavailable-local; ui-ax-only",
        "data_source": str(root), "command": None,
        "local_read": "unavailable", "status": "missing",
    }
    if not root.is_dir():
        return entry
    dbs = sorted(root.glob("*/messages.db")) + sorted(root.glob("*/im.db"))
    if not dbs:
        entry["status"] = "empty"
        entry["notes"] = ["未发现 im.db/messages.db"]
        return entry
    probes = {}
    encrypted = False
    for db in dbs[:6]:
        pr = _sqlite_probe(db)
        probes[db.name] = {k: v for k, v in pr.items() if k != "tables"}
        if pr.get("plaintext_sqlite") is False and pr.get("exists"):
            encrypted = True
    entry["sqlite"] = probes
    if encrypted and not any(p.get("plaintext_sqlite") for p in probes.values()):
        entry["status"] = "encrypted"
        entry["local_read"] = "unavailable"
        entry["notes"] = ["本地消息库不是明文 SQLite，当前无法只读结构化会话；仅保留桌面 UI/AX 路径"]
    elif any(p.get("plaintext_sqlite") for p in probes.values()):
        entry["status"] = "partial"
        entry["local_read"] = "candidate"
        entry["notes"] = ["发现明文 SQLite，但尚未验证会话结构；需单独适配并核对"]
    return entry


def _trae_entry(appdata: Path) -> dict:
    root = appdata / "Trae CN"
    agent_dir = root / "ModularData" / "ai-agent"
    entry = {
        "agent_id": "trae-cn", "name": "TRAE CN 免费版", "adapter": None,
        "observe_mode": "unavailable-local; ui-ax-only",
        "data_source": str(agent_dir), "command": None,
        "local_read": "unavailable", "status": "missing",
    }
    if not root.is_dir():
        return entry
    candidate_dbs = [agent_dir / "database.db", root / "Local Storage" / "config.db",
                     root / "User" / "globalStorage" / "state.vscdb"]
    probes = {}
    encrypted = False
    plaintext_with_sessions = False
    for db in candidate_dbs:
        if not db.is_file():
            continue
        pr = _sqlite_probe(db)
        probes[db.name] = {k: v for k, v in pr.items() if k != "tables"}
        if pr.get("plaintext_sqlite") is False:
            encrypted = True
        if pr.get("plaintext_sqlite") and db.name == "database.db":
            plaintext_with_sessions = True
    entry["sqlite"] = probes
    if plaintext_with_sessions:
        entry["status"] = "partial"
        entry["local_read"] = "candidate"
        entry["notes"] = ["发现明文 ai-agent/database.db，但尚未验证会话结构；需单独适配"]
    elif encrypted:
        entry["status"] = "encrypted"
        entry["notes"] = ["ai-agent/database.db 与 Local Storage/config.db 非明文 SQLite；state.vscdb 仅配置无会话"]
    else:
        entry["status"] = "empty"
        entry["notes"] = ["未发现可读会话库"]
    return entry


def _qianwen_entry(localappdata: Path) -> dict:
    root = localappdata / "Qianwen" / "User Data" / "qwen-agent"
    entry = {
        "agent_id": "qianwen", "name": "千问桌面", "adapter": "qianwen-local-v1",
        "observe_mode": "local-json+jsonl", "data_source": str(root),
        "command": "acc observe qianwen",
        "local_read": "unavailable", "status": "missing",
    }
    if not root.is_dir():
        return entry
    files = sorted(root.glob("*/projects/*/sessions/sessions.json"))
    if not files:
        entry["status"] = "empty"
        entry["notes"] = ["未发现 sessions.json / thread-events.jsonl"]
        return entry
    threads = 0
    parse_errors = 0
    event_files = 0
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            value = data.get("threads") if isinstance(data, dict) else []
            threads += len(value) if isinstance(value, list) else 0
        except (OSError, ValueError, json.JSONDecodeError):
            parse_errors += 1
        event_files += len(list(f.parent.glob("*/thread-events.jsonl")))
    entry["local_read"] = "supported"
    entry["status"] = "ready" if threads else "empty"
    entry["session_files"] = len(files)
    entry["threads_declared"] = threads
    entry["event_files"] = event_files
    if parse_errors:
        entry["parse_errors"] = parse_errors
    entry["notes"] = ["只读 sessions.json + thread-events.jsonl；控制会话仍需单独适配器"]
    return entry


def _zcode_entry(home: Path) -> dict:
    db = home / ".zcode" / "cli" / "db" / "db.sqlite"
    entry = {
        "agent_id": "zcode", "name": "ZCode", "adapter": "zcode-local-v1",
        "observe_mode": "local-sqlite", "data_source": str(db),
        "command": "acc observe zcode",
        "local_read": "unavailable", "status": "missing",
    }
    if not db.is_file():
        return entry
    probe = _sqlite_probe(db, "SELECT COUNT(*) FROM session")
    entry["sqlite"] = probe
    if not probe.get("plaintext_sqlite"):
        entry["status"] = "unreadable"
        entry["notes"] = ["db.sqlite 不是可读的明文 SQLite"]
        return entry
    if "row_count" in probe:
        entry["local_read"] = "supported"
        entry["status"] = "ready" if probe["row_count"] > 0 else "empty"
        entry["sessions_declared"] = probe["row_count"]
        entry["notes"] = ["只读 ZCode session/turn_usage/model_usage 等表；控制会话仍需单独适配器"]
    else:
        entry["status"] = "unreadable"
        entry["notes"] = [probe.get("count_error") or probe.get("error") or "读取失败"]
    return entry


def probe_first_batch(home: Path | None = None, appdata: Path | None = None,
                      localappdata: Path | None = None) -> dict:
    home = Path(home).expanduser() if home else Path.home()
    appdata = Path(appdata).expanduser() if appdata else Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    localappdata = (Path(localappdata).expanduser() if localappdata
                    else Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")))
    rows = [
        _workbuddy_entry(home, "WorkBuddy", ".workbuddy", "workbuddy-local-v1", "acc observe workbuddy"),
        _workbuddy_entry(home, "WorkBuddy AI", ".workbuddy-ai", "workbuddy-ai-local-v1", "acc observe workbuddy-ai"),
        _doubao_entry(localappdata),
        _trae_entry(appdata),
        _qianwen_entry(localappdata),
        _zcode_entry(home),
    ]
    return {
        "scope": "first-batch-6", "llm_calls": 0,
        "summary": {
            "total": len(rows),
            "ready": sum(1 for r in rows if r["status"] == "ready"),
            "encrypted": sum(1 for r in rows if r["status"] == "encrypted"),
            "missing": sum(1 for r in rows if r["status"] == "missing"),
            "other": sum(1 for r in rows if r["status"] not in ("ready", "encrypted", "missing")),
        },
        "agents": rows,
    }


def cmd_observe_first_batch(args) -> int:
    result = probe_first_batch(home=args.home, appdata=args.appdata, localappdata=args.localappdata)
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    summary = result["summary"]
    print(f"首批 6 个 Agent 本地只读探测：ready {summary['ready']}，encrypted {summary['encrypted']}，"
          f"missing {summary['missing']}，other {summary['other']}（llm_calls=0）")
    for row in result["agents"]:
        extra = ""
        if row.get("threads_declared") is not None:
            extra = f" threads={row['threads_declared']}"
        if row.get("sessions_declared") is not None:
            extra = f" sessions={row['sessions_declared']}"
        if row.get("sqlite", {}).get("row_count") is not None and not extra:
            extra = f" rows={row['sqlite']['row_count']}"
        cmd = f" cmd={row['command']}" if row.get("command") else ""
        print(f"  {row['agent_id']:<12} {row['status']:<10} local_read={row['local_read']:<11}{extra}{cmd}")
        for note in row.get("notes", []):
            print(f"      - {note}")
    return 0


def add_parser(po):
    x = po.add_parser("first-batch", help="探测首批 6 个 Agent 的本地只读数据源（不写外部数据）")
    x.add_argument("--home", default=None, help="用户主目录覆盖（测试/调试）")
    x.add_argument("--appdata", default=None, help="APPDATA 覆盖（测试/调试）")
    x.add_argument("--localappdata", default=None, help="LOCALAPPDATA 覆盖（测试/调试）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_first_batch)
    return x