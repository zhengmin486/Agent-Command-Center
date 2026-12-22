#!/usr/bin/env python3
"""ACC v1.1 千问桌面本地只读观察适配器（qianwen-local-v1）。

只读 `%LOCALAPPDATA%/Qianwen/User Data/qwen-agent/`：
- `*/projects/*/sessions/` 下 sessions.json（会话元数据）+ thread-events.jsonl（轮次/工具事件）；
- `state/logs/qwen-agent.log` 的 `[boot] start() called` 行，用于识别 agent host 重启代次。
不调用模型、不改外部数据。停止判定综合：未闭合 turn、最后事件类型/时间、活跃工具的
timeout_ms、boot 是否晚于未完成 turn 的最后事件（= host 重启中断）、qianwen.exe 进程活性。
"""
from __future__ import annotations

import copy
import json
import os
import re
import socket
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import acc as kernel
import acc_observe as ao
import acc_observe_common as common
import acc_patch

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
        "prompt_seq": None, "terminal_prompt_seq": None,
        "active_tools": {}, "last_tool_name": None, "last_tool_status": None,
        "last_tool_timeout_ms": None,
    }


def _apply_event(state: dict, ev: dict) -> None:
    ev_type = str(ev.get("type") or "")
    ts = _parse_iso_ms(ev.get("timestamp"))
    if ts:
        state["last_event_ts"] = max(state["last_event_ts"] or 0, ts)
    state["last_event_type"] = ev_type
    prompt_seq = ev.get("promptSeq")
    if isinstance(prompt_seq, int):
        state["prompt_seq"] = max(state["prompt_seq"] or 0, prompt_seq)
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    if ev_type == "turn_started":
        state["phase"] = "started"
        state["turn_status"] = "running"
        state["turn_started_ts"] = ts or state["turn_started_ts"]
        state["turn_completed_ts"] = None
        state["error_text"] = ""
        state["assistant_error"] = None
        state["active_tools"] = {}
    elif ev_type in ("turn_completed", "turn_failed", "turn_cancelled", "turn_canceled", "turn_error"):
        status = str(payload.get("status") or "").lower()
        if not status:
            status = {"turn_completed": "completed", "turn_failed": "error",
                      "turn_error": "error", "turn_cancelled": "cancelled",
                      "turn_canceled": "cancelled"}.get(ev_type, "unknown")
        state["phase"] = status
        state["turn_status"] = status
        state["turn_completed_ts"] = _parse_iso_ms(payload.get("finishedAt")) or ts or state["turn_completed_ts"]
        if isinstance(prompt_seq, int):
            state["terminal_prompt_seq"] = max(state["terminal_prompt_seq"] or 0, prompt_seq)
        state["active_tools"] = {}
        err = _event_error(payload)
        state["error_text"] = err
        if err:
            state["assistant_error"] = _text(err, 160)
    elif ev_type in ("turn_aborted", "turn_interrupted"):
        state["phase"] = "cancelled"
        state["turn_status"] = "cancelled"
        state["turn_completed_ts"] = ts or state["turn_completed_ts"]
        if isinstance(prompt_seq, int):
            state["terminal_prompt_seq"] = max(state["terminal_prompt_seq"] or 0, prompt_seq)
        state["active_tools"] = {}
    elif ev_type == "tool_execution_started":
        call_id = str(payload.get("callId") or "")
        tool_input = payload.get("input") if isinstance(payload.get("input"), dict) else {}
        timeout_ms = tool_input.get("timeout_ms")
        try:
            timeout_ms = int(timeout_ms) if timeout_ms is not None else None
        except (TypeError, ValueError):
            timeout_ms = None
        tool_name = str(payload.get("toolName") or "")
        state.setdefault("active_tools", {})[call_id] = {
            "callId": call_id, "toolName": tool_name,
            "timeout_ms": timeout_ms, "started_ts": ts or state.get("last_event_ts"),
        }
        state["last_tool_name"] = tool_name or state.get("last_tool_name")
        state["last_tool_status"] = "started"
        state["last_tool_timeout_ms"] = timeout_ms
    elif ev_type == "tool_execution_finished":
        call_id = str(payload.get("callId") or "")
        active = state.setdefault("active_tools", {})
        tool = active.pop(call_id, None)
        state["last_tool_name"] = str(payload.get("toolName") or (tool or {}).get("toolName") or state.get("last_tool_name"))
        state["last_tool_status"] = str(payload.get("status") or "finished")
    elif ev_type in ("tool_execution_decided", "tool_execution_routed"):
        state["last_tool_name"] = str(payload.get("toolName") or state.get("last_tool_name"))
        state["last_tool_status"] = ev_type.rsplit("_", 1)[-1]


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
        return copy.deepcopy(cached["state"])
    start = 0
    offset = 0
    if cached and st.st_size >= cached["offset"] and st.st_mtime_ns >= cached["mtime_ns"]:
        start = cached["offset"]
        offset = cached["offset"]
        state = copy.deepcopy(cached["state"])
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
                        "offset": offset, "state": copy.deepcopy(state)}
    return state


# qwen-agent.log 的 [boot] start() called 行用于识别 host 重启代次。
# 与事件读取一样增量扫描：首次全读，之后只读新追加字节；日志被截断/轮转时从头重读。
_BOOT_CACHE: dict[str, dict] = {}
_BOOT_MARKER = "[boot] start() called"


def _read_boots(log_path: Path | None) -> dict:
    state = {"boot_count": 0, "last_boot_ts": None}
    if log_path is None:
        return state
    try:
        st = log_path.stat()
    except OSError:
        return state
    if not log_path.is_file():
        return state
    key = str(log_path)
    cached = _BOOT_CACHE.get(key)
    if cached and cached["size"] == st.st_size and cached["mtime_ns"] == st.st_mtime_ns:
        return dict(cached["state"])
    start, state = 0, dict(state)
    if cached and st.st_size >= cached["offset"] and st.st_mtime_ns >= cached["mtime_ns"]:
        start, state = cached["offset"], dict(cached["state"])
    try:
        with log_path.open("rb") as fh:
            fh.seek(start)
            data = fh.read()
    except OSError:
        return state
    cut = data.rfind(b"\n")
    offset = start
    if cut >= 0:
        for line in data[: cut + 1].decode("utf-8", errors="replace").splitlines():
            if _BOOT_MARKER not in line:
                continue
            state["boot_count"] += 1
            head = line.strip().split(" ", 1)[0]
            ts = _parse_iso_ms(head)
            if ts:
                state["last_boot_ts"] = max(state["last_boot_ts"] or 0, ts)
        offset = start + cut + 1
    if len(_BOOT_CACHE) >= _READ_CACHE_LIMIT:
        _BOOT_CACHE.pop(next(iter(_BOOT_CACHE)), None)
    _BOOT_CACHE[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                        "offset": offset, "state": dict(state)}
    return state


_PROC_CACHE = {"checked_at": 0.0, "alive": None}


def _process_alive() -> bool | None:
    """千问宿主进程是否存活；无法判断时返回 None（不凭猜测标记失败）。"""
    override = os.environ.get("ACC_QIANWEN_PROCESS_ALIVE")
    if override in ("0", "1"):
        return override == "1"
    now = time.time()
    if now - _PROC_CACHE["checked_at"] < 5:
        return _PROC_CACHE["alive"]
    alive = None
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq qianwen.exe", "/NH"],
                capture_output=True, text=True, errors="replace", timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                alive = "qianwen.exe" in (proc.stdout or "").lower()
        except (OSError, subprocess.SubprocessError):
            alive = None
    _PROC_CACHE.update(checked_at=now, alive=alive)
    return alive


def _iso_from_ms(ms) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ms) / 1000.0)) if ms else None


TOOL_GRACE_MS = 30_000


def _classify_qianwen(thread: dict, state: dict, events_path: Path | None,
                      stale_seconds: int, active_seconds: int, *,
                      boots: dict | None = None,
                      process_alive: bool | None = None) -> tuple[dict, dict]:
    now_ms = int(time.time() * 1000)
    updated_ms = _parse_iso_ms(thread.get("lastActiveAt"))
    created_ms = _parse_iso_ms(thread.get("createdAt"))
    last_event_ms = state.get("last_event_ts") or updated_ms
    phase = (state.get("phase") or "").lower()
    turn_status = (state.get("turn_status") or "").lower()
    error_text = state.get("error_text") or ""
    boots = boots or {}
    boot_count = boots.get("boot_count") or 0
    last_boot_ts = boots.get("last_boot_ts")
    active_tools = list((state.get("active_tools") or {}).values())
    timeouts = [t["timeout_ms"] for t in active_tools if isinstance(t.get("timeout_ms"), int)]
    max_tool_timeout = max(timeouts) if timeouts else None
    effective_stale_seconds = stale_seconds
    if active_tools and max_tool_timeout:
        effective_stale_seconds = max(stale_seconds, (max_tool_timeout + TOOL_GRACE_MS) / 1000.0)
    evidence = {
        "adapter": ADAPTER_ID,
        "data_source": "qianwen-local",
        "session_id": thread.get("id"),
        "phase": phase or None,
        "turn_status": turn_status or None,
        "last_event_type": state.get("last_event_type"),
        "last_event_ts": state.get("last_event_ts"),
        "prompt_seq": state.get("prompt_seq"),
        "terminal_prompt_seq": state.get("terminal_prompt_seq"),
        "last_tool_name": state.get("last_tool_name"),
        "last_tool_status": state.get("last_tool_status"),
        "last_tool_timeout_ms": max_tool_timeout if max_tool_timeout is not None else state.get("last_tool_timeout_ms"),
        "active_tools": [
            {"callId": t.get("callId"), "toolName": t.get("toolName"),
             "timeout_ms": t.get("timeout_ms"), "started_ts": t.get("started_ts")}
            for t in active_tools
        ],
        "effective_stale_seconds": effective_stale_seconds,
        "boot_generation": boot_count or None,
        "last_boot_ts": last_boot_ts,
        "last_boot_at": _iso_from_ms(last_boot_ts),
        "process_alive": process_alive,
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
        # 1) host 重启（日志里出现新的 [boot] start() 晚于未完成 turn 的最后事件）：
        #    旧 turn 永远不会再收到 turn_completed，是崩溃/重启中断的确凿信号。
        if last_boot_ts and last_event_ms and last_boot_ts > last_event_ms:
            evidence["interruption_kind"] = "host_restart"
            detail = (
                f"qianwen host 重启（boot #{boot_count} at {_iso_from_ms(last_boot_ts)}）晚于未完成 turn 最后事件"
                f"（promptSeq={state.get('prompt_seq')}，{state.get('last_event_type')} at {_iso_from_ms(last_event_ms)}）"
            )
            return _base("needs_takeover", "high", failure_reason="process_exit",
                         failure_detail=detail, stop_reason="process_exit")
        # 2) 宿主进程已不存在，且未完成 turn 超过 active 阈值无事件：进程退出。
        if process_alive is False and age_ms is not None and age_ms > active_seconds * 1000:
            evidence["interruption_kind"] = "process_exit"
            detail = (f"qianwen.exe 进程不存在，未完成 turn（promptSeq={state.get('prompt_seq')}）"
                      f"已 {int(age_ms / 1000)} 秒无新事件")
            return _base("needs_takeover", "high", failure_reason="process_exit",
                         failure_detail=detail, stop_reason="process_exit")
        if age_ms is None or age_ms <= active_seconds * 1000:
            return _base("running", "high" if age_ms is not None else "low")
        if age_ms <= effective_stale_seconds * 1000:
            # 工具声明了 timeout_ms 且仍在执行窗口内：不是卡死，不降级为 stale/中断。
            return _base("running", "medium")
        evidence["freeze_seconds"] = int(age_ms / 1000)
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
                       known: set[str], max_sessions: int,
                       repo_filter: Path | None = None):
    if repo_filter is not None:
        import acc_handoff_from as af
        picked = af.list_qianwen_sessions(home, repo=repo_filter, since_hours=since_hours,
                                          max_sessions=max_sessions)
        if project_filter is not None:
            picked = [x for x in picked
                      if project_filter in x["events_path"].parents or project_filter == x["events_path"].parent]
        return [(x["last_ms"], x["thread"], x["events_path"]) for x in picked]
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
              auto_handoff: bool = False, request_approval: bool = False,
              repo_filter: Path | None = None) -> dict:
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
        entries = _thread_candidates(home, project_filter, since_hours, known, max_sessions,
                                     repo_filter=repo_filter)
    except OSError as exc:
        stats["errors"] += 1
        entries = []
        stats["note"] = f"读取千问数据源失败：{exc}"

    sessions_out = []
    watermarks = []
    boots = _read_boots(home / "state" / "logs" / "qwen-agent.log")
    host_process_alive = _process_alive()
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
                                                     stale_seconds, active_seconds,
                                                     boots=boots, process_alive=host_process_alive)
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
            obs = common.record_observation(
                conn, observer_id=observer_id, agent_id=agent_id, adapter_id=ADAPTER_ID,
                source_product=SOURCE_PRODUCT, data_source=data_source,
                cand=cand, result=result, state=cursor_state, stats=stats,
                auto_handoff=auto_handoff, request_approval=request_approval,
            )
            if isinstance(obs, dict):
                obs.setdefault("title", cand["title"])
            sessions_out.append(obs)
            if cand.get("activity_ms"):
                watermarks.append(cand["activity_ms"])
        except (OSError, sqlite3.Error, ValueError) as exc:
            stats["errors"] += 1
            sessions_out.append({"error": str(exc), "external_session_id": thread.get("id")})

    # 每轮扫描同步校验该 Agent 登记的本地宿主补丁：升级/覆盖后自动标失效并写 patch.invalidated。
    patch_checked = 0
    patch_invalidated = []
    try:
        for patch_result in acc_patch.check_patches(conn, agent_id=agent_id, actor=observer_id):
            patch_checked += 1
            if patch_result.get("event_emitted"):
                stats["events_emitted"] += 1
            if patch_result["status"] != "verified":
                patch_invalidated.append({
                    "id": patch_result["id"], "name": patch_result["name"],
                    "status": patch_result["status"], "detail": patch_result["detail"],
                    "patch_script": patch_result.get("patch_script"),
                })
    except (sqlite3.Error, OSError, ValueError) as exc:
        stats["errors"] += 1
        stats["note"] = (stats.get("note", "") + f" 补丁校验失败：{exc}").strip()

    # v1.15：观察层顺带从 user-input 抽取否定型/明确指令，增量写入仓库 .acc/decisions.jsonl。
    if repo_filter is not None:
        try:
            import acc_handoff_from as hfrom
            added = hfrom.sync_decisions(repo_filter, home=home, since_hours=since_hours)
            stats["decisions_recorded"] = added
        except Exception as exc:
            stats["note"] = (stats.get("note", "") + f" 决策落盘跳过：{exc}").strip()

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
            "takeover_handoffs": takeover_handoffs,
            "patches_checked": patch_checked, "patches_invalidated": patch_invalidated, **stats}


def cmd_observe_qianwen(args):
    home, project_filter = _resolve_paths(args)
    if not home.exists():
        kernel.die(f"找不到千问本地数据目录：{home}")
    repo_filter = None
    if getattr(args, "repo", None):
        repo_filter = Path(args.repo).expanduser()
        try:
            repo_filter = repo_filter.resolve()
        except Exception:
            pass
        if not repo_filter.is_dir():
            kernel.die(f"项目目录不存在：{repo_filter}")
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
                repo_filter=repo_filter,
            )
            if args.format == "text" and not getattr(args, "full", False):
                import acc_handoff_from as af
                print(af.render_observe_brief(result, repo_filter), end="")
            else:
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
    x.add_argument("--repo", default=None, help="v1.14 只扫描/输出与该仓库匹配的会话（按 cwd/projectPath/工具路径过滤）")
    x.add_argument("--brief", action="store_true", help="输出 ≤800 字符状态简报（text 默认行为）")
    x.add_argument("--full", action="store_true", help="输出完整扫描明细（旧版 text 行为）")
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