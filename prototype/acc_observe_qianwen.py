#!/usr/bin/env python3
"""ACC v1.1 千问桌面本地只读观察适配器（qianwen-local-v1）。

只读 `%LOCALAPPDATA%/Qianwen/User Data/qwen-agent/*/projects/*/sessions/`：
sessions.json（会话元数据）+ thread-events.jsonl（轮次事件）。不调用模型、不改外部数据。
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import acc as kernel
import acc_observe as ao
import acc_observe_common as common

ADAPTER_ID = "qianwen-local-v1"
SOURCE_PRODUCT = "千问"
OBSERVER_PREFIX = "qianwen-local"
DEFAULT_AGENT = "qianwen"


def _default_home() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Qianwen" / "User Data" / "qwen-agent"
    return Path.home() / ".qwen-agent"


def _resolve_paths(args) -> tuple[Path, Path | None]:
    home = Path(args.home or _default_home()).expanduser()
    project_filter = Path(args.events_dir).expanduser() if getattr(args, "events_dir", None) else None
    return home, project_filter


def _text(value, limit: int = 180) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _parse_iso_ms(value) -> int:
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value) if value > 10_000_000_000 else int(value * 1000)
    s = str(value).strip()
    if not s:
        return 0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _failure_reason(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("rate limit", "rate_limit", "ratelimit", "too many requests", "429")):
        return "rate_limited"
    if any(k in low for k in ("quota", "余额不足", "insufficient", "credit", "balance", "billing", "subscription", "额度")):
        return "quota_exhausted"
    if any(k in low for k in ("timeout", "timed out", "unresponsive", "connection reset", "econnreset")):
        return "agent_unresponsive"
    return "other"


def _event_error(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("errorMessage", "error_message", "error", "failureReason", "reason"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return _text(val, 200)
        if isinstance(val, dict):
            for sub in ("message", "code", "type", "detail"):
                subv = val.get(sub)
                if isinstance(subv, str) and subv.strip():
                    return _text(subv, 200)
    return ""


# 进程内增量读取缓存：path -> {size, mtime_ns, offset, state}。
# daemon/--loop 每 15 秒扫一轮，千问线程事件单文件可达数 MB；未变化时只 stat 不读，
# 追加时只读新增字节（未写完的半行留到下一轮），避免每轮全量重读。
_READ_CACHE: dict[str, dict] = {}
_READ_CACHE_LIMIT = 256


def _new_event_state() -> dict:
    return {
        "last_event_type": None, "last_event_ts": None, "phase": None,
        "turn_status": None, "turn_started_ts": None, "turn_completed_ts": None,
        "error_text": "", "assistant_error": None,
    }


def _apply_event(state: dict, ev: dict) -> None:
    ev_type = str(ev.get("type") or "")
    ts = _parse_iso_ms(ev.get("timestamp"))
    if ts:
        state["last_event_ts"] = max(state["last_event_ts"] or 0, ts)
    state["last_event_type"] = ev_type
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    if ev_type == "turn_started":
        state["phase"] = "started"
        state["turn_status"] = "running"
        state["turn_started_ts"] = ts or state["turn_started_ts"]
        state["turn_completed_ts"] = None
        state["error_text"] = ""
        state["assistant_error"] = None
    elif ev_type in ("turn_completed", "turn_failed", "turn_cancelled", "turn_canceled", "turn_error"):
        status = str(payload.get("status") or "").lower()
        if not status:
            status = {"turn_completed": "completed", "turn_failed": "error",
                      "turn_error": "error", "turn_cancelled": "cancelled",
                      "turn_canceled": "cancelled"}.get(ev_type, "unknown")
        state["phase"] = status
        state["turn_status"] = status
        state["turn_completed_ts"] = _parse_iso_ms(payload.get("finishedAt")) or ts or state["turn_completed_ts"]
        err = _event_error(payload)
        state["error_text"] = err
        if err:
            state["assistant_error"] = _text(err, 160)
    elif ev_type in ("turn_aborted", "turn_interrupted"):
        state["phase"] = "cancelled"
        state["turn_status"] = "cancelled"
        state["turn_completed_ts"] = ts or state["turn_completed_ts"]


def _parse_event_lines(state: dict, text: str) -> None:
    for line in text.split("\n"):
        line = line.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(ev, dict):
            _apply_event(state, ev)


def _read_events(events_path: Path | None, stats: dict | None = None) -> dict:
    state = _new_event_state()
    if events_path is None:
        return state
    try:
        st = events_path.stat()
    except OSError:
        return state
    if not events_path.is_file():
        return state
    key = str(events_path)
    cached = _READ_CACHE.get(key)
    if cached and cached["size"] == st.st_size and cached["mtime_ns"] == st.st_mtime_ns:
        return dict(cached["state"])
    start = 0
    offset = 0
    if cached and st.st_size >= cached["offset"] and st.st_mtime_ns >= cached["mtime_ns"]:
        start = cached["offset"]
        offset = cached["offset"]
        state = dict(cached["state"])
    try:
        with events_path.open("rb") as fh:
            fh.seek(start)
            data = fh.read()
    except OSError:
        return state
    if stats is not None:
        stats["bytes_read"] += len(data)
    cut = data.rfind(b"\n")
    if cut >= 0:
        chunk = data[: cut + 1]
        _parse_event_lines(state, chunk.decode("utf-8", errors="replace"))
        offset = start + cut + 1
    if len(_READ_CACHE) >= _READ_CACHE_LIMIT:
        _READ_CACHE.pop(next(iter(_READ_CACHE)), None)
    _READ_CACHE[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                        "offset": offset, "state": dict(state)}
    return state


def _classify_qianwen(thread: dict, state: dict, events_path: Path | None,
                      stale_seconds: int, active_seconds: int) -> tuple[dict, dict]:
    now_ms = int(time.time() * 1000)
    updated_ms = _parse_iso_ms(thread.get("lastActiveAt"))
    created_ms = _parse_iso_ms(thread.get("createdAt"))
    last_event_ms = state.get("last_event_ts") or updated_ms
    phase = (state.get("phase") or "").lower()
    turn_status = (state.get("turn_status") or "").lower()
    error_text = state.get("error_text") or ""
    evidence = {
        "adapter": ADAPTER_ID,
        "data_source": "qianwen-local",
        "session_id": thread.get("id"),
        "phase": phase or None,
        "turn_status": turn_status or None,
        "last_event_type": state.get("last_event_type"),
        "last_event_ts": state.get("last_event_ts"),
        "error_message": error_text or None,
        "message_count": thread.get("messageCount"),
        "model": thread.get("model"),
        "events_path": str(events_path) if events_path else None,
    }

    def _base(classification: str, confidence: str, failure_reason=None,
              failure_detail=None, stop_reason=None):
        result = {
            "classification": classification, "confidence": confidence,
            "failure_reason": failure_reason, "failure_detail": failure_detail, "evidence": evidence,
        }
        st = {
            "last_event_ts": last_event_ms or None,
            "last_stop_reason": stop_reason,
            "last_stop_ts": state.get("turn_completed_ts") or state.get("turn_started_ts") or None,
            "last_assistant_status": phase or None,
            "last_assistant_error": _text(error_text, 160) if error_text else None,
            "jsonl_path": str(events_path) if events_path else None,
            "jsonl_size": events_path.stat().st_size if events_path and events_path.is_file() else 0,
            "jsonl_mtime": events_path.stat().st_mtime if events_path and events_path.is_file() else None,
        }
        if stop_reason:
            evidence["stop_reason"] = stop_reason
        if phase:
            evidence["assistant_status"] = phase
        if error_text:
            evidence["assistant_error"] = _text(error_text, 160)
        return result, st

    if phase == "started" or phase == "running" or (turn_status == "running" and phase not in ("completed", "error", "cancelled")):
        age_ms = now_ms - last_event_ms if last_event_ms else None
        if age_ms is None or age_ms <= active_seconds * 1000:
            return _base("running", "high" if age_ms is not None else "low")
        if age_ms <= stale_seconds * 1000:
            return _base("running", "medium")
        return _base("stale", "medium")

    if phase in ("completed", "complete", "success", "succeeded") or turn_status in ("completed", "complete", "success", "succeeded"):
        return _base("completed_normal", "high", stop_reason="completed")

    if phase in ("error", "failed", "failure") or turn_status in ("error", "failed", "failure"):
        reason = _failure_reason(error_text)
        detail = f"qianwen turn status={turn_status or phase}" + (f" detail={_text(error_text, 160)}" if error_text else "")
        return _base("needs_takeover", "high", failure_reason=reason,
                     failure_detail=detail, stop_reason="error")

    if phase in ("cancelled", "canceled", "aborted", "interrupted") or turn_status in ("cancelled", "canceled", "aborted", "interrupted"):
        return _base("needs_takeover", "high", failure_reason="other",
                     failure_detail=f"qianwen turn status={turn_status or phase}",
                     stop_reason="cancelled")

    if not state.get("last_event_type"):
        age_ms = now_ms - updated_ms if updated_ms else None
        if age_ms is not None and age_ms <= stale_seconds * 1000:
            return _base("idle", "low")
        if age_ms is not None:
            return _base("stale", "medium")
        return _base("unknown", "low")
    return _base("unknown", "low")


def _thread_candidates(home: Path, project_filter: Path | None, since_hours: float,
                       known: set[str], max_sessions: int):
    files = sorted(home.glob("*/projects/*/sessions/sessions.json")) if home.is_dir() else []
    if project_filter is not None:
        files = [f for f in files if project_filter in f.parents or f == project_filter]
    since_ms = int((time.time() - since_hours * 3600) * 1000)
    candidates = []
    seen = set()
    for sessions_json in files:
        try:
            data = json.loads(sessions_json.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        threads = data.get("threads") if isinstance(data, dict) else None
        if not isinstance(threads, list):
            continue
        for thread in threads:
            if not isinstance(thread, dict) or not thread.get("id"):
                continue
            tid = str(thread["id"])
            if tid in seen or thread.get("archived"):
                continue
            last_ms = _parse_iso_ms(thread.get("lastActiveAt"))
            if tid not in known and last_ms and last_ms < since_ms:
                continue
            seen.add(tid)
            events_path = sessions_json.parent / tid / "thread-events.jsonl"
            candidates.append((last_ms, thread, events_path))
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[:max_sessions]


def scan_once(conn: sqlite3.Connection, *, home: Path, project_filter: Path | None,
              observer_id: str, agent_id: str, since_hours: float, stale_seconds: int,
              active_seconds: int, max_sessions: int,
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
    data_source = str(home)
    ao._ensure_agent(conn, agent_id, home, display_name=SOURCE_PRODUCT,
                     product=SOURCE_PRODUCT, adapter_id=ADAPTER_ID)
    known = {
        r["external_session_id"] for r in conn.execute(
            "SELECT external_session_id FROM observed_sessions WHERE observer_id=? AND agent_id=?"
            " AND classification IN ('running','stale','idle','unknown')",
            (observer_id, agent_id),
        ).fetchall()
    }
    try:
        entries = _thread_candidates(home, project_filter, since_hours, known, max_sessions)
    except OSError as exc:
        stats["errors"] += 1
        entries = []
        stats["note"] = f"读取千问数据源失败：{exc}"

    sessions_out = []
    watermarks = []
    for _last_ms, thread, events_path in entries:
        stats["sessions_scanned"] += 1
        try:
            size = 0
            mtime = None
            if events_path is not None and events_path.is_file():
                st = events_path.stat()
                size, mtime = st.st_size, st.st_mtime
                stats["files_read"] += 1
            state = _read_events(events_path, stats)
            result, cursor_state = _classify_qianwen(thread, state, events_path,
                                                     stale_seconds, active_seconds)
            if cursor_state.get("jsonl_size") != size:
                cursor_state["jsonl_size"] = size
            if cursor_state.get("jsonl_mtime") != mtime:
                cursor_state["jsonl_mtime"] = mtime
            updated_ms = _parse_iso_ms(thread.get("lastActiveAt"))
            cand = {
                "id": str(thread["id"]),
                "title": thread.get("title") or str(thread["id"]),
                "status": state.get("phase") or "idle",
                "cwd": thread.get("cwd") or "",
                "created_ms": _parse_iso_ms(thread.get("createdAt")),
                "updated_ms": updated_ms,
                "activity_ms": state.get("last_event_ts") or updated_ms,
            }
            sessions_out.append(common.record_observation(
                conn, observer_id=observer_id, agent_id=agent_id, adapter_id=ADAPTER_ID,
                source_product=SOURCE_PRODUCT, data_source=data_source,
                cand=cand, result=result, state=cursor_state, stats=stats,
                auto_handoff=auto_handoff, request_approval=request_approval,
            ))
            if cand.get("activity_ms"):
                watermarks.append(cand["activity_ms"])
        except (OSError, sqlite3.Error, ValueError) as exc:
            stats["errors"] += 1
            sessions_out.append({"error": str(exc), "external_session_id": thread.get("id")})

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
            "data_source": data_source, "sessions": sessions_out,
            "takeover_handoffs": takeover_handoffs, **stats}


def cmd_observe_qianwen(args):
    home, project_filter = _resolve_paths(args)
    if not home.exists():
        kernel.die(f"找不到千问本地数据目录：{home}")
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
                conn, home=home, project_filter=project_filter, observer_id=observer_id,
                agent_id=args.agent, since_hours=args.since_hours, stale_seconds=args.stale_seconds,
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
    x = po.add_parser("qianwen", help="单轮/常驻扫描真实千问桌面本地会话（qianwen-local-v1；只读）")
    x.add_argument("--home", default=None, help="qwen-agent 数据根目录（默认本机 LOCALAPPDATA 下的 Qianwen 目录）")
    x.add_argument("--events-dir", default=None, help="只扫描指定 project/sessions 目录（调试用）")
    x.add_argument("--observer-id", default=None, help="观察者 ID（默认 qianwen-local:<hostname>）")
    x.add_argument("--agent", default=DEFAULT_AGENT, help="ACC Agent ID（默认 qianwen）")
    x.add_argument("--once", action="store_true", help="单轮扫描（默认行为）")
    x.add_argument("--loop", action="store_true", help="常驻循环扫描")
    x.add_argument("--interval", type=int, default=15, help="循环间隔秒（默认 15）")
    x.add_argument("--since-hours", type=float, default=24, help="首轮候选时间窗（默认 24 小时）")
    x.add_argument("--stale-seconds", type=int, default=900, help="进行中会话 stale 阈值（默认 900 秒）")
    x.add_argument("--active-seconds", type=int, default=120, help="active 判定阈值（默认 120 秒）")
    x.add_argument("--max-sessions", type=int, default=200, help="单轮最多扫描会话数（默认 200）")
    x.add_argument("--auto-handoff", action="store_true", help="needs_takeover 时自动生成 draft 交接提案")
    x.add_argument("--request-approval", action="store_true", help="配合 --auto-handoff 创建 pending 接管审批")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_qianwen)
    return x