#!/usr/bin/env python3
"""ACC v1.1 ZCode 本地只读观察适配器（zcode-local-v1）。

只读 ZCode 自己的 SQLite（~/.zcode/cli/db/db.sqlite），不调用模型、不改外部数据。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import sqlite3
import time
from pathlib import Path

import acc as kernel
import acc_observe as ao
import acc_observe_common as common

ADAPTER_ID = "zcode-local-v1"
SOURCE_PRODUCT = "ZCode"
OBSERVER_PREFIX = "zcode-local"
DEFAULT_AGENT = "zcode"
DEFAULT_HOME = "~/.zcode"


def _resolve_paths(args) -> tuple[Path, Path]:
    home = Path(args.home or os.path.expanduser(DEFAULT_HOME)).expanduser()
    db = Path(args.db).expanduser() if args.db else home / "cli" / "db" / "db.sqlite"
    return home, db


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _table_cols(conn, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}
    except sqlite3.Error:
        return set()


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _as_ms(value):
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def _text(value, limit: int = 180) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _find_error_text(obj, depth: int = 0) -> str | None:
    """只从结构化 error 字段提取错误文本，不读取普通对话正文。"""
    if depth > 4:
        return None
    if isinstance(obj, dict):
        for key in ("error_message", "errorMessage", "error", "errorReason", "failureReason"):
            if key not in obj:
                continue
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                for sub in ("message", "msg", "detail", "code", "type"):
                    subv = value.get(sub)
                    if isinstance(subv, str) and subv.strip():
                        return subv.strip()
            if isinstance(value, bool) and value:
                return "error=true"
        for key, value in obj.items():
            if isinstance(value, (dict, list)) and "error" in str(key).lower():
                found = _find_error_text(value, depth + 1)
                if found:
                    return found
    elif isinstance(obj, list):
        for item in obj[:20]:
            found = _find_error_text(item, depth + 1)
            if found:
                return found
    return None


def _failure_reason(error_type: str, error_code: str, error_text: str, cancelled: bool = False) -> str:
    text = f"{error_type} {error_code} {error_text}".lower()
    if cancelled:
        return "other"
    if any(k in text for k in ("rate limit", "rate_limit", "ratelimit", "too many requests", "429")):
        return "rate_limited"
    if any(k in text for k in ("quota", "余额不足", "insufficient", "credit", "balance", "billing", "subscription", "额度")):
        return "quota_exhausted"
    if any(k in text for k in ("timeout", "timed out", "unresponsive", "connection reset", "econnreset")):
        return "agent_unresponsive"
    return "other"


def _latest_row(conn, table: str, session_id: str, order_cols: str):
    if not _table_cols(conn, table):
        return None
    try:
        return conn.execute(
            f'SELECT * FROM "{table}" WHERE session_id=? ORDER BY {order_cols} LIMIT 1',
            (session_id,),
        ).fetchone()
    except sqlite3.Error:
        return None


def _latest_message_error(conn, session_id: str) -> str:
    if not _table_cols(conn, "message"):
        return ""
    try:
        rows = conn.execute(
            'SELECT data FROM "message" WHERE session_id=? AND data IS NOT NULL'
            " ORDER BY COALESCE(time_created, 0) DESC LIMIT 3",
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return ""
    for row in rows:
        raw = row["data"] if isinstance(row, sqlite3.Row) else row[0]
        try:
            obj = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        found = _find_error_text(obj)
        if found:
            return _text(found, 200)
    return ""


def _classify_zcode(session: dict, turn, model, presence_rows: list[dict], error_text: str,
                    stale_seconds: int, active_seconds: int) -> tuple[dict, dict]:
    now_ms = int(time.time() * 1000)
    last_outcome = (session.get("last_outcome") or "").lower()
    turn_status = (turn["status"].lower() if turn is not None and "status" in turn.keys() and turn["status"] else "")
    model_status = (model["status"].lower() if model is not None and "status" in model.keys() and model["status"] else "")
    model_error = ""
    if model is not None and "error_message" in model.keys() and model["error_message"]:
        model_error = _text(model["error_message"], 200)
    error_text = error_text or model_error
    started_ms = _as_ms(turn["started_at"] if turn is not None and "started_at" in turn.keys() else 0)
    completed_ms = _as_ms(turn["completed_at"] if turn is not None and "completed_at" in turn.keys() else 0)
    updated_ms = _as_ms(session.get("time_updated"))
    activity_ms = max(started_ms, completed_ms, updated_ms)
    presence_alive = any(p["alive"] for p in presence_rows)
    cancelled_by_user = bool(turn is not None and "cancelled_by_user" in turn.keys() and turn["cancelled_by_user"])

    evidence = {
        "adapter": ADAPTER_ID,
        "data_source": "zcode-local",
        "session_id": session.get("id"),
        "last_outcome": last_outcome or None,
        "latest_turn_status": turn_status or None,
        "latest_turn_started_at": started_ms or None,
        "latest_turn_completed_at": completed_ms or None,
        "runtime_presence": [{"owner_id": p["owner_id"], "pid_alive": p["alive"]} for p in presence_rows],
        "latest_model_status": model_status or None,
        "error_type": turn["error_type"] if turn is not None and "error_type" in turn.keys() else None,
        "error_code": turn["error_code"] if turn is not None and "error_code" in turn.keys() else None,
        "error_message": error_text or None,
    }

    def _base(classification: str, confidence: str, failure_reason=None, failure_detail=None, stop_reason=None):
        result = {
            "classification": classification, "confidence": confidence,
            "failure_reason": failure_reason, "failure_detail": failure_detail, "evidence": evidence,
        }
        state = {
            "last_event_ts": activity_ms or None,
            "last_stop_reason": stop_reason,
            "last_stop_ts": completed_ms or None,
            "last_assistant_status": model_status or None,
            "last_assistant_error": _text(error_text, 160) if error_text else None,
            "jsonl_path": None, "jsonl_size": 0, "jsonl_mtime": None,
        }
        if stop_reason:
            evidence["stop_reason"] = stop_reason
        if model_status:
            evidence["assistant_status"] = model_status
        if error_text:
            evidence["assistant_error"] = _text(error_text, 160)
        return result, state

    active_statuses = {"running", "in_progress", "pending", "started", "queued", "in_queue"}
    completed_statuses = {"completed", "complete", "succeeded", "success", "finished", "done"}
    failed_statuses = {"error", "failed", "failure"}
    cancelled_statuses = {"cancelled", "canceled", "aborted", "interrupted"}

    if turn_status in active_statuses:
        age_ms = now_ms - activity_ms if activity_ms else None
        if presence_alive or (age_ms is not None and age_ms <= active_seconds * 1000):
            return _base("running", "high" if presence_alive else "medium")
        if age_ms is not None and age_ms > stale_seconds * 1000:
            return _base("stale", "medium")
        return _base("running", "medium")

    if turn_status in completed_statuses:
        return _base("completed_normal", "high", stop_reason="completed")
    if turn_status in failed_statuses or (not turn_status and last_outcome == "error"):
        error_type = str(evidence.get("error_type") or "")
        error_code = str(evidence.get("error_code") or "")
        reason = _failure_reason(error_type, error_code, error_text)
        detail = f"zcode turn_usage={turn_status or 'none'} error_type={error_type or 'none'} error_code={error_code or 'none'}"
        if error_text:
            detail += f" detail={_text(error_text, 160)}"
        return _base("needs_takeover", "high", failure_reason=reason,
                     failure_detail=detail, stop_reason="error")
    if turn_status in cancelled_statuses or (not turn_status and last_outcome == "cancelled"):
        reason = _failure_reason("", "", "", cancelled=True)
        detail = f"zcode turn_usage={turn_status or 'cancelled'} cancelled_by_user={int(cancelled_by_user)}"
        return _base("needs_takeover", "high", failure_reason=reason,
                     failure_detail=detail, stop_reason="cancelled")

    if last_outcome in completed_statuses:
        return _base("completed_normal", "medium", stop_reason="completed")
    if last_outcome == "error":
        reason = _failure_reason(str(evidence.get("error_type") or ""), "", error_text)
        return _base("needs_takeover", "medium", failure_reason=reason,
                     failure_detail=f"zcode last_outcome=error {_text(error_text, 160)}".strip(),
                     stop_reason="error")

    age_ms = now_ms - updated_ms if updated_ms else None
    if turn_status and ("fail" in turn_status or "error" in turn_status):
        return _base("needs_takeover", "high", failure_reason=_failure_reason("", "", error_text),
                     failure_detail=f"zcode turn_usage={turn_status}", stop_reason=turn_status)
    if turn_status and ("cancel" in turn_status or "abort" in turn_status):
        return _base("needs_takeover", "high", failure_reason="other",
                     failure_detail=f"zcode turn_usage={turn_status} cancelled_by_user={int(cancelled_by_user)}",
                     stop_reason=turn_status)
    if age_ms is not None and age_ms <= stale_seconds * 1000:
        return _base("idle", "low")
    if age_ms is not None:
        return _base("stale", "medium")
    return _base("unknown", "low")


def _read_sessions(db_path: Path, since_hours: float, cursor_ts, known: set[str],
                   max_sessions: int, stale_seconds: int, active_seconds: int):
    conn = _connect_ro(db_path)
    try:
        cols = _table_cols(conn, "session")
        if not cols:
            raise sqlite3.Error("ZCode 数据库缺少 session 表")
        select_cols = [c for c in ("id", "title", "directory", "time_created", "time_updated",
                                   "time_archived", "time_deleted", "last_outcome") if c in cols]
        where = ["COALESCE(time_deleted, 0)=0"] if "time_deleted" in cols else []
        params = []
        if "time_archived" in cols:
            where.append("COALESCE(time_archived, 0)=0")
        since_ms = int((time.time() - since_hours * 3600) * 1000)
        time_filters = []
        fparams = []
        if "time_updated" in cols:
            time_filters.append("COALESCE(time_updated, 0) >= ?")
            fparams.append(since_ms)
            if cursor_ts:
                time_filters.append("COALESCE(time_updated, 0) > ?")
                fparams.append(int(cursor_ts * 1000))
        if known:
            placeholders = ",".join("?" for _ in known)
            time_filters.append(f"id IN ({placeholders})")
            fparams.extend(sorted(known))
        if _table_cols(conn, "session_runtime_presence"):
            time_filters.append("id IN (SELECT session_id FROM session_runtime_presence)")
        if time_filters:
            where.append("(" + " OR ".join(time_filters) + ")")
            params = fparams
        sql = f"SELECT {','.join(select_cols)} FROM session"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY COALESCE(time_updated, time_created, 0) DESC LIMIT ?"
        params.append(max_sessions)
        sessions = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

        has_presence = bool(_table_cols(conn, "session_runtime_presence"))
        out = []
        for s in sessions:
            sid = s["id"]
            turn = _latest_row(conn, "turn_usage", sid,
                               "COALESCE(completed_at, started_at, 0) DESC, COALESCE(started_at, 0) DESC")
            model = _latest_row(conn, "model_usage", sid,
                                "COALESCE(completed_at, started_at, 0) DESC, COALESCE(started_at, 0) DESC")
            presence = []
            if has_presence:
                try:
                    rows = conn.execute(
                        "SELECT * FROM session_runtime_presence WHERE session_id=?", (sid,)
                    ).fetchall()
                except sqlite3.Error:
                    rows = []
                for r in rows:
                    d = dict(r)
                    presence.append({"owner_id": d.get("owner_id"), "pid": d.get("process_id"),
                                     "alive": _pid_alive(d.get("process_id"))})
            msg_error = _latest_message_error(conn, sid) if (turn is not None and str(turn["status"]).lower() == "error") else ""
            result, state = _classify_zcode(s, turn, model, presence, msg_error,
                                            stale_seconds, active_seconds)
            cand = {
                "id": sid,
                "title": s.get("title") or Path(str(s.get("directory") or "")).name or sid,
                "status": (state.get("last_stop_reason") or (turn["status"] if turn is not None else None)
                           or s.get("last_outcome") or "unknown"),
                "cwd": s.get("directory") or "",
                "created_ms": _as_ms(s.get("time_created")),
                "updated_ms": _as_ms(s.get("time_updated")),
                "activity_ms": state.get("last_event_ts") or _as_ms(s.get("time_updated")),
            }
            out.append((cand, result, state))
        return out
    finally:
        conn.close()


def scan_once(conn: sqlite3.Connection, *, db_path: Path, observer_id: str, agent_id: str,
              since_hours: float, stale_seconds: int, active_seconds: int, max_sessions: int,
              auto_handoff: bool = False, request_approval: bool = False) -> dict:
    if request_approval and not auto_handoff:
        raise ValueError("request_approval 需要同时启用 auto_handoff。")
    started = time.time()
    stats = {"sessions_scanned": 0, "sessions_changed": 0, "files_read": 0, "bytes_read": 0,
             "events_emitted": 0, "errors": 0, "llm_calls": 0,
             "takeover_approvals_created": 0, "takeover_approvals_reused": 0,
             "takeover_approvals_skipped": 0}
    if request_approval:
        stats["events_emitted"] += int(kernel.expire_approvals(conn) or 0)
    ao._ensure_agent(conn, agent_id, db_path, display_name=SOURCE_PRODUCT,
                     product=SOURCE_PRODUCT, adapter_id=ADAPTER_ID)
    source_key = f"{ADAPTER_ID}:{db_path}"
    cursor = conn.execute("SELECT * FROM observer_cursors WHERE observer_id=? AND source_key=?",
                          (observer_id, source_key)).fetchone()
    cursor_ts = ao._parse_ts(cursor["cursor"]) if cursor and cursor["cursor"] else None
    known = {
        r["external_session_id"] for r in conn.execute(
            "SELECT external_session_id FROM observed_sessions WHERE observer_id=? AND agent_id=?"
            " AND classification IN ('running','stale','idle','unknown')",
            (observer_id, agent_id),
        ).fetchall()
    }
    try:
        entries = _read_sessions(db_path, since_hours, cursor_ts, known, max_sessions,
                                 stale_seconds, active_seconds)
    except (OSError, sqlite3.Error) as exc:
        stats["errors"] += 1
        entries = []
        stats["note"] = f"读取 ZCode 数据源失败：{exc}"

    sessions_out = []
    watermarks = []
    for cand, result, state in entries:
        stats["sessions_scanned"] += 1
        try:
            sessions_out.append(common.record_observation(
                conn, observer_id=observer_id, agent_id=agent_id, adapter_id=ADAPTER_ID,
                source_product=SOURCE_PRODUCT, data_source=str(db_path),
                cand=cand, result=result, state=state, stats=stats,
                auto_handoff=auto_handoff, request_approval=request_approval,
            ))
            if cand.get("activity_ms"):
                watermarks.append(cand["activity_ms"])
        except (OSError, sqlite3.Error, ValueError) as exc:
            stats["errors"] += 1
            sessions_out.append({"error": str(exc), "external_session_id": cand.get("id")})

    watermark_ms = max(watermarks) if watermarks else int((cursor_ts or time.time()) * 1000)
    conn.execute(
        "INSERT INTO observer_cursors(observer_id,source_key,cursor,updated_at) VALUES (?,?,?,?)"
        " ON CONFLICT(observer_id,source_key) DO UPDATE SET cursor=excluded.cursor,updated_at=excluded.updated_at",
        (observer_id, source_key, str(int(watermark_ms)), kernel.now()),
    )
    finished = time.time()
    conn.execute(
        "INSERT INTO observer_scans(observer_id,adapter,started_at,finished_at,duration_ms,sessions_scanned,"
        "sessions_changed,files_read,bytes_read,events_emitted,errors,llm_calls,note)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (observer_id, ADAPTER_ID, common._iso_ms(started * 1000), common._iso_ms(finished * 1000),
         round((finished - started) * 1000, 3), stats["sessions_scanned"], stats["sessions_changed"],
         stats["files_read"], stats["bytes_read"], stats["events_emitted"], stats["errors"], 0,
         stats.get("note", "")),
    )
    conn.commit()
    takeover_handoffs = sum(
        1 for s in sessions_out for p in s.get("takeover_proposals", []) if p.get("status") == "prepared"
    )
    return {"observer_id": observer_id, "adapter": ADAPTER_ID, "agent": agent_id,
            "data_source": str(db_path), "sessions": sessions_out,
            "takeover_handoffs": takeover_handoffs, **stats}


def cmd_observe_zcode(args):
    _, db_path = _resolve_paths(args)
    if not db_path.is_file():
        kernel.die(f"找不到 ZCode 数据源：{db_path}")
    observer_id = args.observer_id or f"{OBSERVER_PREFIX}:{socket.gethostname()}"
    auto_handoff = bool(getattr(args, "auto_handoff", False))
    request_approval = bool(getattr(args, "request_approval", False))
    if request_approval and not auto_handoff:
        kernel.die("--request-approval 需要与 --auto-handoff 一起使用。")
    if args.once and args.loop:
        kernel.die("--once 与 --loop 不能同时使用。")
    conn = kernel.connect()
    try:
        while True:
            result = scan_once(
                conn, db_path=db_path, observer_id=observer_id, agent_id=args.agent,
                since_hours=args.since_hours, stale_seconds=args.stale_seconds,
                active_seconds=args.active_seconds, max_sessions=args.max_sessions,
                auto_handoff=auto_handoff, request_approval=request_approval,
            )
            ao._print_scan(result, args.format)
            if not args.loop:
                return
            time.sleep(max(1, args.interval))
    except KeyboardInterrupt:
        if args.loop:
            print("\n观察循环已停止（ACC 数据已落库）。")
    finally:
        conn.close()


def add_parser(po):
    x = po.add_parser("zcode", help="单轮/常驻扫描真实 ZCode 本地会话（zcode-local-v1；只读）")
    x.add_argument("--home", default=None, help="ZCode 数据根目录（默认 ~/.zcode）")
    x.add_argument("--db", default=None, help="覆盖 SQLite 路径（默认 <home>/cli/db/db.sqlite）")
    x.add_argument("--observer-id", default=None, help="观察者 ID（默认 zcode-local:<hostname>）")
    x.add_argument("--agent", default=DEFAULT_AGENT, help="ACC Agent ID（默认 zcode）")
    x.add_argument("--once", action="store_true", help="单轮扫描（默认行为）")
    x.add_argument("--loop", action="store_true", help="常驻循环扫描")
    x.add_argument("--interval", type=int, default=15, help="循环间隔秒（默认 15）")
    x.add_argument("--since-hours", type=float, default=24, help="首轮候选时间窗（默认 24 小时）")
    x.add_argument("--stale-seconds", type=int, default=900, help="active 会话 stale 阈值（默认 900 秒）")
    x.add_argument("--active-seconds", type=int, default=120, help="active 判定阈值（默认 120 秒）")
    x.add_argument("--max-sessions", type=int, default=200, help="单轮最多扫描会话数（默认 200）")
    x.add_argument("--auto-handoff", action="store_true", help="needs_takeover 时自动生成 draft 交接提案")
    x.add_argument("--request-approval", action="store_true", help="配合 --auto-handoff 创建 pending 接管审批")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_zcode)
    return x