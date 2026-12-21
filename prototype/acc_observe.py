#!/usr/bin/env python3
"""ACC v0.11 WorkBuddy 本地只读观察层（workbuddy-local-v1）。

只读取 WorkBuddy 本地 SQLite（mode=ro）与 projects/**/*.jsonl 的尾部/增量字节，
不写 WorkBuddy 数据源、不调用模型、不把对话正文复制进 ACC。观察结果落 ACC 的
observed_sessions / observer_cursors / observer_file_cursors / observer_scans，
事件写 events 并用 dedupe_key 幂等；只有显式终止信号才联动 Attempt。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import acc as kernel

ADAPTER_ID = "workbuddy-local-v1"
SOURCE_PRODUCT = "WorkBuddy"
DEFAULT_AGENT = "workbuddy"
DEFAULT_HOST = "local-pc"
OBSERVER_PREFIX = "workbuddy-local"

NON_TERMINAL = ("running", "stale", "idle", "unknown")
STOP_REASON_REASONS = {
    "rate_limited": "rate_limited",
    "timeout": "agent_unresponsive",
    "unresponsive": "agent_unresponsive",
    "max_steps": "agent_unresponsive",
    "protocol": "protocol_error",
    "refused": "protocol_error",
    "error": "protocol_error",
}
INTERRUPTION_REASONS = {
    "rate_limited": "rate_limited",
    "quota_exhausted": "quota_exhausted",
    "timeout": "agent_unresponsive",
    "unresponsive": "agent_unresponsive",
    "max_steps": "agent_unresponsive",
    "protocol": "protocol_error",
    "refused": "protocol_error",
    "error": "protocol_error",
}


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def _iso(ts=None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(value):
    """把 ISO 字符串 / epoch 秒 / epoch 毫秒统一转成 float 秒；失败返回 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000 if abs(value) > 1e11 else float(value)
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return _parse_ts(float(s))
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _ms(value) -> int | None:
    sec = _parse_ts(value)
    return None if sec is None else int(round(sec * 1000))


def _project_segment(cwd) -> str:
    """WorkBuddy projects 目录编码：D:/projects/demo → D-projects-demo。"""
    text = str(cwd or "").replace("\\", "/").replace(":", "")
    return re.sub(r"/+", "-", text).strip("-")


def _open_ro(path: Path) -> sqlite3.Connection:
    """严格只读打开外部 SQLite；绝不写 WorkBuddy 数据源。"""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"WorkBuddy 数据源不存在：{p}")
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set:
    try:
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _pick(cols: set, names):
    for name in names:
        if name in cols:
            return name
    return None


def _resolve_paths(args) -> tuple[Path, Path, Path]:
    home = Path(args.home or os.path.expanduser("~/.workbuddy")).expanduser()
    if home.name.lower() in ("workbuddy-ai", ".workbuddy-ai"):
        kernel.die("workbuddy-local-v1 不观察 WorkBuddy AI 的 .workbuddy-ai 数据目录。")
    db = Path(args.db).expanduser() if args.db else home / "workbuddy.db"
    projects = Path(args.projects_dir).expanduser() if args.projects_dir else home / "projects"
    for label, path in (("数据源", db), ("projects 目录", projects)):
        if ".workbuddy-ai" in path.parts or ".workbuddy-ai" in str(path):
            kernel.die(f"{label} 指向 WorkBuddy AI 数据目录，拒绝观察：{path}")
    return home, db, projects


# --------------------------------------------------------------------------- #
# 外部数据读取（只读）
# --------------------------------------------------------------------------- #

def _read_workbuddy_db(db_path: Path, since_hours: float, cursor_ts, known_non_terminal, max_sessions: int):
    """返回 (候选会话列表, {session_id: [reason_code]})；表缺失时容错。"""
    conn = _open_ro(db_path)
    try:
        cols = _columns(conn, "sessions")
        if not cols:
            return [], {}
        id_c = _pick(cols, ("id", "session_id", "sessionId"))
        if not id_c:
            return [], {}
        title_c = _pick(cols, ("title", "name", "summary"))
        status_c = _pick(cols, ("status", "state"))
        cwd_c = _pick(cols, ("cwd", "working_directory", "project_path"))
        deleted_c = _pick(cols, ("deleted_at", "deletedAt", "deleted"))
        activity_c = _pick(cols, ("last_activity_at", "last_activity", "last_active_at",
                                  "updated_at", "updated", "created_at", "created"))
        created_c = _pick(cols, ("created_at", "created"))
        updated_c = _pick(cols, ("updated_at", "updated"))

        cutoff = (cursor_ts - 300) if cursor_ts is not None else (time.time() - since_hours * 3600)
        candidates = []
        for row in conn.execute("SELECT * FROM sessions").fetchall():
            if deleted_c and row[deleted_c] not in (None, "", 0, "0", "null", "NULL"):
                continue
            sid = str(row[id_c] or "")
            if not sid:
                continue
            stamps = [_parse_ts(row[c]) for c in (activity_c, updated_c, created_c) if c]
            stamps = [x for x in stamps if x is not None]
            activity = max(stamps) if stamps else None
            if sid not in known_non_terminal and not (activity is not None and activity >= cutoff):
                continue
            candidates.append({
                "id": sid,
                "title": str(row[title_c] or "") if title_c else "",
                "status": str(row[status_c] or "").strip().lower() if status_c else "",
                "cwd": str(row[cwd_c] or "") if cwd_c else "",
                "activity_ts": activity,
                "created_ts": _parse_ts(row[created_c]) if created_c else None,
                "updated_ts": _parse_ts(row[updated_c]) if updated_c else None,
            })
        candidates.sort(key=lambda x: (x["activity_ts"] or 0), reverse=True)
        if max_sessions and max_sessions > 0:
            candidates = candidates[:max_sessions]

        interrupts = {}
        icols = _columns(conn, "session_turn_interruptions")
        if icols:
            i_sid = _pick(icols, ("session_id", "sessionId", "sid"))
            i_reason = _pick(icols, ("reason_code", "reason", "code"))
            if i_sid and i_reason:
                for row in conn.execute("SELECT * FROM session_turn_interruptions").fetchall():
                    key = str(row[i_sid] or "")
                    reason = str(row[i_reason] or "").strip()
                    if key and reason:
                        interrupts.setdefault(key, [])
                        if reason not in interrupts[key]:
                            interrupts[key].append(reason)
        return candidates, interrupts
    finally:
        conn.close()


def _find_jsonl(projects_dir: Path, cwd: str, sid: str) -> Path | None:
    segment = _project_segment(cwd)
    if segment:
        direct = projects_dir / segment / f"{sid}.jsonl"
        if direct.is_file():
            return direct
    try:
        for pattern in (f"*/{sid}.jsonl", f"**/{sid}.jsonl"):
            for found in projects_dir.glob(pattern):
                if found.is_file():
                    return found
    except (OSError, ValueError):
        pass
    return None


def _state_from_cursor(row) -> dict:
    if row is None:
        return {"last_event_ts": None, "last_stop_reason": None, "last_stop_ts": None,
                "last_assistant_status": None, "last_assistant_error": 0}
    return {
        "last_event_ts": row["last_event_ts"],
        "last_stop_reason": row["last_stop_reason"],
        "last_stop_ts": row["last_stop_ts"],
        "last_assistant_status": row["last_assistant_status"],
        "last_assistant_error": row["last_assistant_error"],
    }


def _dig(event: dict, *keys):
    cur = event
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _read_jsonl(path: Path | None, cursor_row, max_tail_bytes: int, stats: dict):
    """返回 (state, size, mtime, bytes_read, next_offset)；不完整末行留待下次。"""
    state = _state_from_cursor(cursor_row)
    if path is None or not path.is_file():
        return state, None, None, 0, 0
    st = path.stat()
    size, mtime = st.st_size, _iso(st.st_mtime)
    prev_offset = int(cursor_row["offset"] or 0) if cursor_row else 0
    if cursor_row and cursor_row["size"] == size and cursor_row["mtime"] == mtime:
        return state, size, mtime, 0, prev_offset
    start = prev_offset if cursor_row and size >= prev_offset else max(0, size - max_tail_bytes)
    if start >= size:
        return state, size, mtime, 0, size
    with path.open("rb") as fh:
        fh.seek(start)
        data = fh.read(size - start)
    stats["files_read"] += 1
    stats["bytes_read"] += len(data)

    lines = data.splitlines(keepends=True)
    if start > 0 and lines:  # 尾部起点可能落在行中间
        lines = lines[1:]
    complete = lines
    if lines and not lines[-1].endswith((b"\n", b"\r")):
        complete = lines[:-1]
    next_offset = start + sum(len(line) for line in complete)

    assistant_ts = None
    parsed = 0
    for raw in complete:
        try:
            event = json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue
        parsed += 1
        ts = _ms(_dig(event, "timestamp") if "timestamp" in event else _dig(event, "ts"))
        ev_type = str(_dig(event, "type") or "").lower()
        if ts is not None and (state["last_event_ts"] is None or ts >= state["last_event_ts"]):
            state["last_event_ts"] = ts

        stop = _dig(event, "stopReason")
        if stop is None and "terminal" in ev_type:
            stop = _dig(event, "stop_reason")
        if stop is not None and ("terminal" in ev_type or not ev_type):
            state["last_stop_reason"] = str(stop)
            state["last_stop_ts"] = ts if ts is not None else _ms(time.time())

        status = _dig(event, "status")
        role = str(_dig(event, "role") or "").lower()
        if status is not None and (role == "assistant" or "assistant" in ev_type or "message" in ev_type):
            if assistant_ts is None or ts is None or ts >= assistant_ts:
                assistant_ts = ts
                state["last_assistant_status"] = str(status)
                err = _dig(event, "providerData", "error")
                if err is None:
                    err = _dig(event, "error")
                state["last_assistant_error"] = 1 if err not in (None, False, "", "false", 0) else 0
    state["events_parsed"] = parsed
    return state, size, mtime, len(data), next_offset


def _terminal_at_tail(state: dict) -> bool:
    if not state.get("last_stop_reason"):
        return False
    last_event, last_stop = state.get("last_event_ts"), state.get("last_stop_ts")
    if last_event is None or last_stop is None:
        return False
    return (last_event - last_stop) <= 3000


def _failure_reason(reason: str, mapping: dict) -> str:
    key = str(reason or "").strip().lower()
    for prefix, mapped in mapping.items():
        if prefix in key:
            return mapped
    return "other"


# --------------------------------------------------------------------------- #
# 分类
# --------------------------------------------------------------------------- #

def _classify(cand: dict, state: dict, reasons: list, jsonl_mtime,
              stale_seconds: int, active_seconds: int) -> dict:
    now_ts = time.time()
    evidence = {
        "adapter": ADAPTER_ID,
        "data_source": "workbuddy-local",
        "db_status": cand["status"],
        "cwd": cand["cwd"],
        "activity_ts": cand["activity_ts"],
        "jsonl_mtime": jsonl_mtime,
        "last_event_ts": state.get("last_event_ts"),
        "stop_reason": state.get("last_stop_reason"),
        "assistant_status": state.get("last_assistant_status"),
        "assistant_error": state.get("last_assistant_error"),
        "interruptions": reasons,
    }
    result = {"classification": "unknown", "confidence": "low",
              "failure_reason": None, "failure_detail": "", "evidence": evidence}

    if _terminal_at_tail(state):
        stop = str(state.get("last_stop_reason") or "")
        key = stop.strip().lower()
        assistant = str(state.get("last_assistant_status") or "").strip().lower()
        errored = bool(state.get("last_assistant_error"))
        normal = key in ("end_turn", "endturn", "completed", "done") and assistant in ("completed", "complete") and not errored
        evidence["terminal_at_tail"] = True
        if normal:
            result.update(classification="completed_normal", confidence="high")
        else:
            result.update(
                classification="needs_takeover",
                confidence="high",
                failure_reason=_failure_reason(key, STOP_REASON_REASONS),
                failure_detail=f"workbuddy stopReason={stop or 'unknown'}; assistant_status={assistant or 'unknown'}; error={str(errored).lower()}",
            )
        return result

    evidence["terminal_at_tail"] = False
    status = cand["status"]
    last_event = state.get("last_event_ts")
    last_event_sec = last_event / 1000 if last_event is not None else None
    recent_activity = [x for x in (cand["activity_ts"], last_event_sec) if x is not None]
    newest = max(recent_activity) if recent_activity else None

    if status == "error":
        mapped = _failure_reason("|".join(reasons), INTERRUPTION_REASONS)
        result.update(classification="needs_takeover", confidence="medium", failure_reason=mapped,
                      failure_detail="workbuddy db status=error; interruptions=" + (",".join(reasons) or "none"))
    elif status == "completed":
        assistant = str(state.get("last_assistant_status") or "").strip().lower()
        errored = bool(state.get("last_assistant_error"))
        if assistant in ("incomplete", "error", "failed") or errored:
            result.update(classification="needs_takeover", confidence="medium", failure_reason="other",
                          failure_detail=f"workbuddy db status=completed 但 assistant_status={assistant or 'unknown'}; error={str(errored).lower()}")
        else:
            result.update(classification="completed_normal", confidence="medium")
    elif status == "working":
        if newest is not None and (now_ts - newest) <= stale_seconds:
            result.update(classification="running", confidence="high")
        else:
            result.update(classification="stale", confidence="medium")
    elif status == "active":
        if reasons:
            result.update(classification="needs_takeover", confidence="medium",
                          failure_reason=_failure_reason("|".join(reasons), INTERRUPTION_REASONS),
                          failure_detail="workbuddy db status=active; interruptions=" + ",".join(reasons))
        elif last_event_sec is not None and (now_ts - last_event_sec) <= active_seconds:
            result.update(classification="running", confidence="medium")
        else:
            result.update(classification="idle", confidence="medium")
    elif status in ("archived", "deleted"):
        result.update(classification="closed", confidence="high")
    return result


# --------------------------------------------------------------------------- #
# ACC 投影与事件
# --------------------------------------------------------------------------- #

def _ensure_agent(conn, agent_id: str, db_path: Path) -> None:
    ag = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
    if ag is None:
        conn.execute(
            "INSERT INTO agents(id,name,product,plan,managed_by,formats,role,capabilities,quota_state,host,adapter,data_source,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (agent_id, "WorkBuddy", SOURCE_PRODUCT, "free", "user", "manual", "executor", "unknown",
             "unknown", DEFAULT_HOST, ADAPTER_ID, str(db_path), kernel.now()),
        )
    else:
        # 只写身份四元组，不覆盖用户自定义的 quota/role/capabilities。
        conn.execute("UPDATE agents SET product=?, host=?, adapter=?, data_source=? WHERE id=?",
                     (SOURCE_PRODUCT, DEFAULT_HOST, ADAPTER_ID, str(db_path), agent_id))


def _ensure_session(conn, agent_id: str, cand: dict) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sessions WHERE agent_id=? AND external_ref=?",
                       (agent_id, cand["id"])).fetchone()
    if row is not None:
        return row
    sid = kernel.next_id(conn, "sessions", "S")
    conn.execute(
        "INSERT INTO sessions(id,agent_id,title,external_ref,managed_by,status,created_at,source_product,observed_via)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (sid, agent_id, cand["title"] or cand["id"], cand["id"], "user", "active", kernel.now(),
         SOURCE_PRODUCT, ADAPTER_ID),
    )
    return conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()


def _emit(conn, type_: str, actor: str, payload: dict, dedupe_key: str | None,
          work_id=None, attempt_id=None, agent_id=None) -> int:
    cur = conn.execute(
        "INSERT OR IGNORE INTO events(ts,type,work_id,attempt_id,agent_id,actor,payload,dedupe_key)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (kernel.now(), type_, work_id, attempt_id, agent_id, actor,
         json.dumps(payload, ensure_ascii=False), dedupe_key),
    )
    return cur.rowcount


def _event_key(observer_id: str, agent_id: str, external_id: str, result: dict, cand: dict) -> str:
    ev = result["evidence"]
    stable = {
        "classification": result["classification"], "confidence": result["confidence"],
        "failure_reason": result["failure_reason"], "failure_detail": result["failure_detail"],
        "db_status": cand["status"], "stop_reason": ev.get("stop_reason"),
        "assistant_status": ev.get("assistant_status"), "assistant_error": ev.get("assistant_error"),
        "interruptions": ev.get("interruptions"),
    }
    digest = hashlib.sha256(json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return f"observe:{observer_id}:{agent_id}:{external_id}:{digest}"


def _link_attempts(conn, session_id: str, classification: str, result: dict, external_id: str) -> list:
    """只联动该 ACC Session 上已存在的 running Attempt；不自动创建 Work/Attempt。"""
    linked = []
    attempts = conn.execute(
        "SELECT * FROM attempts WHERE session_id=? AND status='running'", (session_id,)
    ).fetchall()
    for a in attempts:
        ts = kernel.now()
        source = "adapter_observation"
        if classification == "completed_normal":
            summary = (f"adapter observation: {external_id} stopReason="
                       f"{result['evidence'].get('stop_reason') or 'none'}")
            conn.execute("UPDATE attempts SET status='delivered', ended_at=?, note=?, summary=? WHERE id=?",
                         (ts, summary, summary, a["id"]))
            conn.execute("UPDATE work_items SET status='in_review', updated_at=? WHERE id=?", (ts, a["work_id"]))
            _emit(conn, "attempt.completed", source,
                  {"attempt": a["id"], "classification": classification, "summary": summary, "source": source},
                  None, work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"])
        elif classification == "needs_takeover":
            reason = result["failure_reason"] or "other"
            detail = result["failure_detail"] or f"adapter observation: {external_id}"
            conn.execute(
                "UPDATE attempts SET status='failed', ended_at=?, note=?, failure_reason=?, failure_detail=? WHERE id=?",
                (ts, f"{reason}: {detail}", reason, detail, a["id"]),
            )
            conn.execute("UPDATE work_items SET status='blocked', updated_at=? WHERE id=?", (ts, a["work_id"]))
            conn.execute("UPDATE attempt_watches SET status='detected', last_check_at=? WHERE attempt_id=?",
                         (ts, a["id"]))
            _emit(conn, "attempt.failed", source,
                  {"attempt": a["id"], "reason": reason, "detail": detail, "source": source},
                  None, work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"])
            _emit(conn, "failure.detected", source,
                  {"attempt": a["id"], "reason": reason, "detail": detail, "source": source,
                   "detected_at": ts},
                  None, work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"])
        else:
            continue
        linked.append({"attempt": a["id"], "classification": classification})
    return linked


# --------------------------------------------------------------------------- #
# 单轮扫描
# --------------------------------------------------------------------------- #

def scan_once(conn: sqlite3.Connection, *, home: Path, db_path: Path, projects_dir: Path,
              observer_id: str, agent_id: str, since_hours: float, stale_seconds: int,
              active_seconds: int, max_sessions: int, max_tail_bytes: int) -> dict:
    started = time.time()
    stats = {"sessions_scanned": 0, "sessions_changed": 0, "files_read": 0, "bytes_read": 0,
             "events_emitted": 0, "errors": 0, "llm_calls": 0}
    _ensure_agent(conn, agent_id, db_path)

    source_key = f"{ADAPTER_ID}:{db_path}"
    cursor = conn.execute("SELECT * FROM observer_cursors WHERE observer_id=? AND source_key=?",
                          (observer_id, source_key)).fetchone()
    cursor_ts = _parse_ts(cursor["cursor"]) if cursor and cursor["cursor"] else None
    known = {
        r["external_session_id"] for r in conn.execute(
            "SELECT external_session_id FROM observed_sessions WHERE observer_id=? AND agent_id=?"
            " AND classification IN ('running','stale','idle','unknown')",
            (observer_id, agent_id),
        ).fetchall()
    }
    try:
        candidates, interruptions = _read_workbuddy_db(db_path, since_hours, cursor_ts, known, max_sessions)
    except (OSError, sqlite3.Error) as exc:
        stats["errors"] += 1
        candidates, interruptions = [], {}
        stats["note"] = f"读取 WorkBuddy 数据源失败：{exc}"

    sessions_out = []
    watermarks = []
    for cand in candidates:
        stats["sessions_scanned"] += 1
        try:
            external_id = cand["id"]
            sess = _ensure_session(conn, agent_id, cand)
            jsonl = _find_jsonl(projects_dir, cand["cwd"], external_id)
            fc = None
            if jsonl is not None:
                fc = conn.execute(
                    "SELECT * FROM observer_file_cursors WHERE observer_id=? AND path=?",
                    (observer_id, str(jsonl)),
                ).fetchone()
            state, size, mtime, bytes_read, next_offset = _read_jsonl(jsonl, fc, max_tail_bytes, stats)
            reasons = interruptions.get(external_id, [])
            result = _classify(cand, state, reasons, mtime, stale_seconds, active_seconds)
            result["evidence"]["data_source"] = str(db_path)
            result["evidence"]["jsonl_path"] = str(jsonl) if jsonl else None
            result["evidence"]["jsonl_size"] = size

            existing = conn.execute(
                "SELECT * FROM observed_sessions WHERE observer_id=? AND agent_id=? AND external_session_id=?",
                (observer_id, agent_id, external_id),
            ).fetchone()
            previous = existing["classification"] if existing else None
            details = {
                "observer_id": observer_id, "agent_id": agent_id,
                "session_id": sess["id"], "external_session_id": external_id,
                "source_product": SOURCE_PRODUCT, "observed_via": ADAPTER_ID, "data_source": str(db_path),
                "title": cand["title"], "external_status": cand["status"],
                "classification": result["classification"], "confidence": result["confidence"],
                "failure_reason": result["failure_reason"], "failure_detail": result["failure_detail"],
                "external_created_at": _iso(cand["created_ts"]) if cand["created_ts"] else None,
                "external_updated_at": _iso(cand["updated_ts"]) if cand["updated_ts"] else None,
                "external_last_activity_at": _iso(cand["activity_ts"]) if cand["activity_ts"] else None,
                "last_seen_at": kernel.now(), "last_event_ts": state.get("last_event_ts"),
                "last_stop_reason": state.get("last_stop_reason"), "last_stop_ts": state.get("last_stop_ts"),
                "last_assistant_status": state.get("last_assistant_status"),
                "last_assistant_error": state.get("last_assistant_error"),
                "jsonl_path": str(jsonl) if jsonl else None, "jsonl_size": size, "jsonl_mtime": mtime,
                "evidence": json.dumps(result["evidence"], ensure_ascii=False, sort_keys=True),
                "updated_at": kernel.now(),
            }
            cols = ",".join(details.keys())
            marks = ",".join("?" for _ in details)
            updates = ",".join(f"{k}=excluded.{k}" for k in details
                               if k not in ("observer_id", "agent_id", "external_session_id"))
            conn.execute(f"INSERT INTO observed_sessions({cols}) VALUES ({marks})"
                         f" ON CONFLICT(observer_id,agent_id,external_session_id) DO UPDATE SET {updates}",
                         tuple(details.values()))

            conn.execute(
                "UPDATE sessions SET source_product=?, observed_via=?, last_seen_at=?, observed_status=?,"
                " observed_classification=?, state_confidence=?, observation_evidence=? WHERE id=?",
                (SOURCE_PRODUCT, ADAPTER_ID, details["last_seen_at"], cand["status"],
                 result["classification"], result["confidence"], details["evidence"], sess["id"]),
            )
            if jsonl is not None:
                conn.execute(
                    "INSERT INTO observer_file_cursors(observer_id,path,offset,size,mtime,last_event_ts,"
                    "last_stop_reason,last_stop_ts,last_assistant_status,last_assistant_error,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(observer_id,path) DO UPDATE SET offset=excluded.offset,size=excluded.size,"
                    "mtime=excluded.mtime,last_event_ts=excluded.last_event_ts,last_stop_reason=excluded.last_stop_reason,"
                    "last_stop_ts=excluded.last_stop_ts,last_assistant_status=excluded.last_assistant_status,"
                    "last_assistant_error=excluded.last_assistant_error,updated_at=excluded.updated_at",
                    (observer_id, str(jsonl), next_offset, size, mtime, state.get("last_event_ts"),
                     state.get("last_stop_reason"), state.get("last_stop_ts"),
                     state.get("last_assistant_status"), state.get("last_assistant_error"), kernel.now()),
                )

            payload = {
                "previous": previous, "current": result["classification"],
                "confidence": result["confidence"], "external_status": cand["status"],
                "stop_reason": state.get("last_stop_reason"), "interruptions": reasons,
                "failure_reason": result["failure_reason"], "failure_detail": result["failure_detail"],
                "external_session_id": external_id, "acc_session": sess["id"],
                "data_source": str(db_path), "jsonl_path": str(jsonl) if jsonl else None,
                "evidence": result["evidence"],
            }
            if existing is None:
                emitted = _emit(conn, "observation.session_discovered", ADAPTER_ID, payload,
                                f"observe-discovered:{observer_id}:{agent_id}:{external_id}",
                                agent_id=agent_id)
                stats["events_emitted"] += emitted
            emitted = _emit(conn, f"observation.{result['classification']}", ADAPTER_ID, payload,
                            _event_key(observer_id, agent_id, external_id, result, cand), agent_id=agent_id)
            stats["events_emitted"] += emitted
            if emitted:
                stats["sessions_changed"] += 1
            linked = _link_attempts(conn, sess["id"], result["classification"], result, external_id)
            sessions_out.append({
                "external_session_id": external_id, "acc_session": sess["id"],
                "classification": result["classification"], "confidence": result["confidence"],
                "external_status": cand["status"], "failure_reason": result["failure_reason"],
                "stop_reason": state.get("last_stop_reason"), "bytes_read": bytes_read,
                "linked_attempts": linked,
            })
            if cand["activity_ts"]:
                watermarks.append(cand["activity_ts"])
        except (OSError, sqlite3.Error, ValueError) as exc:
            stats["errors"] += 1
            sessions_out.append({"error": str(exc), "external_session_id": cand.get("id")})

    watermark = max(watermarks) if watermarks else (cursor_ts or time.time())
    conn.execute(
        "INSERT INTO observer_cursors(observer_id,source_key,cursor,updated_at) VALUES (?,?,?,?)"
        " ON CONFLICT(observer_id,source_key) DO UPDATE SET cursor=excluded.cursor,updated_at=excluded.updated_at",
        (observer_id, source_key, str(int(watermark * 1000)), kernel.now()),
    )
    finished = time.time()
    conn.execute(
        "INSERT INTO observer_scans(observer_id,adapter,started_at,finished_at,duration_ms,sessions_scanned,"
        "sessions_changed,files_read,bytes_read,events_emitted,errors,llm_calls,note)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (observer_id, ADAPTER_ID, _iso(started), _iso(finished), round((finished - started) * 1000, 3),
         stats["sessions_scanned"], stats["sessions_changed"], stats["files_read"], stats["bytes_read"],
         stats["events_emitted"], stats["errors"], 0, stats.get("note", "")),
    )
    conn.commit()
    return {"observer_id": observer_id, "adapter": ADAPTER_ID, "agent": agent_id,
            "data_source": str(db_path), "projects_dir": str(projects_dir),
            "sessions": sessions_out, **stats}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _default_observer_id() -> str:
    return f"{OBSERVER_PREFIX}:{socket.gethostname()}"


def cmd_observe_workbuddy(args):
    _, db_path, projects_dir = _resolve_paths(args)
    observer_id = args.observer_id or _default_observer_id()
    conn = kernel.connect()
    if args.loop:
        try:
            while True:
                result = scan_once(
                    conn, home=Path(args.home or os.path.expanduser("~/.workbuddy")).expanduser(),
                    db_path=db_path, projects_dir=projects_dir, observer_id=observer_id,
                    agent_id=args.agent, since_hours=args.since_hours, stale_seconds=args.stale_seconds,
                    active_seconds=args.active_seconds, max_sessions=args.max_sessions,
                    max_tail_bytes=args.max_tail_bytes,
                )
                _print_scan(result, args.format)
                time.sleep(max(1, args.interval))
        except KeyboardInterrupt:
            print("\n观察循环已停止（ACC 数据已落库）。")
        finally:
            conn.close()
        return
    result = scan_once(
        conn, home=Path(args.home or os.path.expanduser("~/.workbuddy")).expanduser(),
        db_path=db_path, projects_dir=projects_dir, observer_id=observer_id, agent_id=args.agent,
        since_hours=args.since_hours, stale_seconds=args.stale_seconds, active_seconds=args.active_seconds,
        max_sessions=args.max_sessions, max_tail_bytes=args.max_tail_bytes,
    )
    _print_scan(result, args.format)
    conn.close()


def _print_scan(result: dict, fmt: str):
    if fmt == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"观察适配器 {result['adapter']}：扫描 {result['sessions_scanned']} 个会话，变更 {result['sessions_changed']}，"
          f"读取 {result['files_read']} 文件 / {result['bytes_read']} 字节，事件 {result['events_emitted']}，"
          f"错误 {result['errors']}，LLM 调用 {result['llm_calls']}")
    for s in result["sessions"]:
        if "error" in s:
            print(f"  [error] {s.get('external_session_id') or '?'}：{s['error']}")
            continue
        line = (f"  {s['external_session_id']} [{s['classification']}/{s['confidence']}] "
                f"DB={s['external_status']} stopReason={s['stop_reason'] or 'none'}")
        if s["failure_reason"]:
            line += f" reason={s['failure_reason']}"
        print(line)


def cmd_observe_list(args):
    conn = kernel.connect()
    sql = "SELECT * FROM observed_sessions"
    params = []
    if args.agent:
        sql += " WHERE agent_id=?"
        params.append(args.agent)
    sql += " ORDER BY updated_at DESC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    if args.format == "json":
        print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
    else:
        kernel.print_table(
            [[r["external_session_id"], r["agent_id"], r["classification"], r["confidence"],
              r["external_status"] or "", r["last_stop_reason"] or "", r["last_seen_at"] or ""] for r in rows],
            ["external", "agent", "classification", "confidence", "db_status", "stop_reason", "last_seen"],
        )
    conn.close()


def cmd_observe_status(args):
    conn = kernel.connect()
    sql = "SELECT * FROM observer_scans"
    params = []
    if args.observer_id:
        sql += " WHERE observer_id=?"
        params.append(args.observer_id)
    sql += " ORDER BY id"
    scans = conn.execute(sql, tuple(params)).fetchall()
    if args.observer_id:
        observed = conn.execute("SELECT COUNT(*) FROM observed_sessions WHERE observer_id=?",
                                (args.observer_id,)).fetchone()[0]
    else:
        observed = conn.execute("SELECT COUNT(*) FROM observed_sessions").fetchone()[0]
    totals = {k: sum(int(s[k] or 0) for s in scans) for k in
              ("sessions_scanned", "sessions_changed", "files_read", "bytes_read", "events_emitted", "errors")}
    last = dict(scans[-1]) if scans else {}
    result = {
        "observed_sessions": observed, "scans": len(scans), "last_scan": last,
        "totals": {**totals, "llm_calls": 0},
        "observers": sorted({s["observer_id"] for s in scans}),
    }
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"观察会话 {observed}，扫描 {len(scans)} 次；累计 "
              f"sessions_scanned={totals['sessions_scanned']} files_read={totals['files_read']} "
              f"bytes_read={totals['bytes_read']} events_emitted={totals['events_emitted']} "
              f"errors={totals['errors']} llm_calls=0")
        if last:
            print(f"最近扫描：{last['finished_at']}（{last['adapter']}，{last['duration_ms']} ms，note={last['note'] or '-'}）")
    conn.close()
