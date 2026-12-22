#!/usr/bin/env python3
"""ACC v0.11/v0.12/v0.14 WorkBuddy 本地只读观察层（workbuddy-local-v1）。

只读取 WorkBuddy 本地 SQLite（mode=ro）与 projects/**/*.jsonl 的尾部/增量字节，
不写 WorkBuddy 数据源、不调用模型、不把对话正文复制进 ACC。观察结果落 ACC 的
observed_sessions / observer_cursors / observer_file_cursors / observer_scans，
事件写 events 并用 dedupe_key 幂等；只有显式终止信号才联动 Attempt。
v0.12 可选 `--auto-handoff`：观察到 needs_takeover 时只生成 draft 交接提案，
不自动交付/唤醒/执行接管。
v0.14 可选 `--request-approval`（需配合 `--auto-handoff`）：为 draft/已有交接提案
自动创建 pending 接管审批；同一交接包内容只自动请求一次，拒绝/过期后不自动重试，
仍须用户批准后才会由 `acc takeover apply` 执行接管。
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
import acc_takeover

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


def _resolve_paths(args, *, profile: str = "workbuddy") -> tuple[Path, Path, Path]:
    is_ai = profile == "workbuddy-ai"
    default_home = "~/.workbuddy-ai" if is_ai else "~/.workbuddy"
    home = Path(args.home or os.path.expanduser(default_home)).expanduser()
    if not is_ai and home.name.lower() in ("workbuddy-ai", ".workbuddy-ai"):
        kernel.die("workbuddy-local-v1 不观察 WorkBuddy AI 的 .workbuddy-ai 数据目录；请使用 observe workbuddy-ai。")
    if is_ai and home.name.lower() == ".workbuddy":
        kernel.die("workbuddy-ai-local-v1 不观察 WorkBuddy 国内版的 .workbuddy 数据目录；请使用 observe workbuddy。")
    db = Path(args.db).expanduser() if args.db else home / "workbuddy.db"
    projects = Path(args.projects_dir).expanduser() if args.projects_dir else home / "projects"
    for label, path in (("数据源", db), ("projects 目录", projects)):
        parts = {p.lower() for p in path.parts}
        if not is_ai and ".workbuddy-ai" in parts:
            kernel.die(f"{label} 指向 WorkBuddy AI 数据目录，拒绝观察：{path}")
        if is_ai and ".workbuddy" in parts:
            kernel.die(f"{label} 指向 WorkBuddy 国内版数据目录，拒绝观察：{path}")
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
              stale_seconds: int, active_seconds: int, *,
              adapter_id: str = ADAPTER_ID, data_source_label: str = "workbuddy-local") -> dict:
    now_ts = time.time()
    evidence = {
        "adapter": adapter_id,
        "data_source": data_source_label,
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

def _ensure_agent(conn, agent_id: str, db_path: Path, *, display_name: str = SOURCE_PRODUCT,
                  product: str = SOURCE_PRODUCT, adapter_id: str = ADAPTER_ID) -> None:
    ag = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
    if ag is None:
        conn.execute(
            "INSERT INTO agents(id,name,product,plan,managed_by,formats,role,capabilities,quota_state,host,adapter,data_source,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (agent_id, display_name, product, "free", "user", "manual", "executor", "unknown",
             "unknown", DEFAULT_HOST, adapter_id, str(db_path), kernel.now()),
        )
    else:
        # 只写身份四元组，不覆盖用户自定义的 quota/role/capabilities。
        conn.execute("UPDATE agents SET product=?, host=?, adapter=?, data_source=? WHERE id=?",
                     (product, DEFAULT_HOST, adapter_id, str(db_path), agent_id))


def _ensure_session(conn, agent_id: str, cand: dict, *, product: str = SOURCE_PRODUCT,
                    adapter_id: str = ADAPTER_ID) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sessions WHERE agent_id=? AND external_ref=?",
                       (agent_id, cand["id"])).fetchone()
    if row is not None:
        return row
    sid = kernel.next_id(conn, "sessions", "S")
    conn.execute(
        "INSERT INTO sessions(id,agent_id,title,external_ref,managed_by,status,created_at,source_product,observed_via)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (sid, agent_id, cand["title"] or cand["id"], cand["id"], "user", "active", kernel.now(),
         product, adapter_id),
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
            conn.execute("UPDATE work_items SET status='in_review', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (ts, a["work_id"]))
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
            conn.execute("UPDATE work_items SET status='blocked', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (ts, a["work_id"]))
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
        linked.append({"attempt": a["id"], "work_id": a["work_id"], "agent_id": a["agent_id"],
                       "classification": classification, "failure_reason": result["failure_reason"]})
    return linked


def _takeover_candidates(conn, failed_agent_id: str):
    """返回可接手的执行者（确定性按 id 排序）和被排除的候选。"""
    unavailable = set(getattr(kernel, "UNAVAILABLE_QUOTA", ("exhausted", "wait_for_reset", "disabled")))
    rows = conn.execute(
        "SELECT * FROM agents WHERE role IN ('executor','both') AND id != ? ORDER BY id",
        (failed_agent_id,),
    ).fetchall()
    available, excluded = [], []
    for r in rows:
        state = r["quota_state"] or "unknown"
        if state in unavailable:
            excluded.append({"agent": r["id"], "reason": f"quota_state={state}"})
        else:
            available.append(r)
    return available, excluded


def _json_list(value) -> list:
    try:
        data = json.loads(value) if value else []
    except (TypeError, json.JSONDecodeError):
        data = []
    return data if isinstance(data, list) else []


def _propose_takeover(conn, *, observer_id: str, agent_id: str, external_id: str,
                      acc_session_id: str, result: dict, linked: list,
                      adapter_id: str = ADAPTER_ID) -> tuple[list, int]:
    """needs_takeover 的失败 Attempt 后生成 draft 交接提案（不自动接管）。

    有可用执行者时写入 handoffs(draft) + takeover.handoff_prepared 事件；
    无候选时写 takeover.unassigned 事件。两种情况都按观察结果幂等。
    若本次扫描前 Attempt 已被观察层标为 failed（例如先关闭开关、后开启），也会
    对仍处于 blocked 的 Work 补生成提案，避免开关切换造成漏接。
    """
    proposals, emitted_total = [], 0
    attempt_ids = [item["attempt"] for item in linked
                   if item.get("classification") == "needs_takeover" and item.get("attempt")]
    if not attempt_ids:
        attempt_ids = [r["id"] for r in conn.execute(
            "SELECT a.id FROM attempts a JOIN work_items w ON w.id=a.work_id"
            " WHERE a.session_id=? AND a.status='failed' AND w.status='blocked'"
            " ORDER BY a.rowid DESC LIMIT 3", (acc_session_id,)
        ).fetchall()]
    for attempt_id in dict.fromkeys(attempt_ids):
        a = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if a is None:
            continue
        w = conn.execute("SELECT * FROM work_items WHERE id=?", (a["work_id"],)).fetchone()
        if w is None:
            continue
        candidates, excluded = _takeover_candidates(conn, a["agent_id"])
        base_key = f"observe:takeover:{observer_id}:{agent_id}:{external_id}:{attempt_id}"
        if not candidates:
            payload = {
                "status": "unassigned", "reason": "no_available_executor",
                "work": w["id"], "attempt": attempt_id, "from_agent": a["agent_id"],
                "failed_session": a["session_id"], "external_session_id": external_id,
                "failure_reason": result["failure_reason"], "failure_detail": result["failure_detail"],
                "excluded": excluded, "observer_id": observer_id,
                "source": "adapter_observation", "auto": True,
            }
            emitted = _emit(conn, "takeover.unassigned", "adapter_observation", payload,
                            base_key + ":unassigned", work_id=w["id"], attempt_id=attempt_id,
                            agent_id=a["agent_id"])
            emitted_total += emitted
            proposals.append({"status": "unassigned", "reason": "no_available_executor",
                              "work": w["id"], "attempt": attempt_id, "event_emitted": bool(emitted)})
            continue

        target = candidates[0]
        existing = conn.execute(
            "SELECT id FROM handoffs WHERE work_id=? AND from_attempt=? AND to_agent=? ORDER BY id LIMIT 1",
            (w["id"], attempt_id, target["id"]),
        ).fetchone()
        if existing is not None:
            proposals.append({"status": "existing", "handoff": existing["id"], "work": w["id"],
                              "attempt": attempt_id, "to_agent": target["id"]})
            continue

        # 与 acc handoff prepare 保持同一 handoff payload 结构；观察层只做最小自动草稿。
        arts = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        facts = [{"kind": x["kind"], "locator": x["locator"], "description": x["description"],
                  "attempt": x["attempt_id"], "verification": x["verification"] or "registered",
                  "verified_by": x["verified_by"], "artifact_id": x["id"]} for x in arts]
        reports = []
        last_progress_next = None
        for e in conn.execute(
            "SELECT payload FROM events WHERE attempt_id=? AND type='attempt.progress' ORDER BY seq",
            (attempt_id,),
        ).fetchall():
            pl = json.loads(e["payload"])
            parts = []
            if pl.get("done"):
                parts.append(f"已完成：{pl['done']}")
            if pl.get("next"):
                parts.append(f"下一步：{pl['next']}")
                last_progress_next = pl["next"]
            if pl.get("blocked"):
                parts.append(f"阻塞：{pl['blocked']}")
            if pl.get("note"):
                parts.append(pl["note"])
            if parts:
                reports.append("；".join(parts))
        reason = a["note"] or result["failure_reason"] or "failed"
        failure_detail = result["failure_detail"] or f"adapter observation: {external_id}"
        next_steps = ["按“下一步动作 / 建议下一步”继续未完成部分。"]
        next_action = last_progress_next
        cap_state = "unknown"
        try:
            cap_state = kernel._import_v06("acc_continuity").get_capability(
                conn, target["id"], "handoff", "receive"
            ).get("state", "unknown")
        except Exception:
            pass
        hid = kernel.next_id(conn, "handoffs", "H")
        fence = conn.execute(
            "SELECT COALESCE(MAX(fence),0) FROM attempts WHERE work_id=?", (w["id"],)
        ).fetchone()[0] + 1
        payload = {
            "handoff_id": hid,
            "work": {"id": w["id"], "title": w["title"], "goal": w["goal"], "acceptance": w["acceptance"]},
            "from": {"agent": a["agent_id"], "attempt": a["id"], "session": a["session_id"],
                     "failure": reason},
            "to": {"agent": target["id"], "handoff_receive_capability": cap_state},
            "fence": fence,
            "entry_commit": None,
            "next_action": next_action,
            "verify_cmd": None,
            "facts": facts,
            "self_reports": reports,
            "inferences": [
                f"上一尝试 {a['id']} 由 {a['agent_id']} 执行，因 {reason} 失效；工作项当前状态为 blocked。",
                "adapter observation: 外部会话被判定为 needs_takeover；未观察到 attempt.completed 事件。",
            ],
            "unknowns": ["本交接包由观察层自动生成草稿；接手前需核对上述产物的当前状态与完整性。"],
            "next_steps": next_steps,
            "do_not_redo": [],
            "constraints": [],
            "decisions": [],
            "acceptance_checks": _json_list(w["acceptance_checks"]),
            "files_to_read": [],
            "source": {"observer_id": observer_id, "adapter": adapter_id,
                       "external_session_id": external_id, "confidence": result["confidence"],
                       "failure_reason": result["failure_reason"], "failure_detail": failure_detail},
        }
        ts = kernel.now()
        conn.execute(
            "INSERT INTO handoffs(id, work_id, from_attempt, to_agent, status, payload, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (hid, w["id"], attempt_id, target["id"], "draft",
             json.dumps(payload, ensure_ascii=False, indent=2), ts, ts),
        )
        event_payload = {
            "handoff": hid, "work": w["id"], "from_attempt": attempt_id, "to_agent": target["id"],
            "fence": fence, "failure_reason": result["failure_reason"],
            "failure_detail": failure_detail, "candidates": [c["id"] for c in candidates],
            "excluded": excluded, "observer_id": observer_id, "external_session_id": external_id,
            "source": "adapter_observation", "auto": True,
        }
        emitted = _emit(conn, "takeover.handoff_prepared", "adapter_observation", event_payload,
                        base_key + f":prepared:{target['id']}", work_id=w["id"],
                        attempt_id=attempt_id, agent_id=target["id"])
        emitted_total += emitted
        proposals.append({"status": "prepared", "handoff": hid, "work": w["id"],
                          "attempt": attempt_id, "to_agent": target["id"],
                          "candidates": [c["id"] for c in candidates],
                          "event_emitted": bool(emitted)})
    return proposals, emitted_total


# --------------------------------------------------------------------------- #
# 单轮扫描
# --------------------------------------------------------------------------- #

def scan_once(conn: sqlite3.Connection, *, home: Path, db_path: Path, projects_dir: Path,
              observer_id: str, agent_id: str, since_hours: float, stale_seconds: int,
              active_seconds: int, max_sessions: int, max_tail_bytes: int,
              auto_handoff: bool = False, request_approval: bool = False,
              adapter_id: str = ADAPTER_ID, source_product: str = SOURCE_PRODUCT,
              display_name: str | None = None, data_source_label: str = "workbuddy-local") -> dict:
    if request_approval and not auto_handoff:
        raise ValueError("request_approval 需要同时启用 auto_handoff。")
    display_name = display_name or source_product
    started = time.time()
    stats = {"sessions_scanned": 0, "sessions_changed": 0, "files_read": 0, "bytes_read": 0,
             "events_emitted": 0, "errors": 0, "llm_calls": 0,
             "takeover_approvals_created": 0, "takeover_approvals_reused": 0,
             "takeover_approvals_skipped": 0}
    if request_approval:
        stats["events_emitted"] += int(kernel.expire_approvals(conn) or 0)
    _ensure_agent(conn, agent_id, db_path, display_name=display_name,
                  product=source_product, adapter_id=adapter_id)

    source_key = f"{adapter_id}:{db_path}"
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
            sess = _ensure_session(conn, agent_id, cand, product=source_product, adapter_id=adapter_id)
            jsonl = _find_jsonl(projects_dir, cand["cwd"], external_id)
            fc = None
            if jsonl is not None:
                fc = conn.execute(
                    "SELECT * FROM observer_file_cursors WHERE observer_id=? AND path=?",
                    (observer_id, str(jsonl)),
                ).fetchone()
            state, size, mtime, bytes_read, next_offset = _read_jsonl(jsonl, fc, max_tail_bytes, stats)
            reasons = interruptions.get(external_id, [])
            result = _classify(cand, state, reasons, mtime, stale_seconds, active_seconds,
                               adapter_id=adapter_id, data_source_label=data_source_label)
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
                "source_product": source_product, "observed_via": adapter_id, "data_source": str(db_path),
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
                (source_product, adapter_id, details["last_seen_at"], cand["status"],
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
                emitted = _emit(conn, "observation.session_discovered", adapter_id, payload,
                                f"observe-discovered:{observer_id}:{agent_id}:{external_id}",
                                agent_id=agent_id)
                stats["events_emitted"] += emitted
            emitted = _emit(conn, f"observation.{result['classification']}", adapter_id, payload,
                            _event_key(observer_id, agent_id, external_id, result, cand), agent_id=agent_id)
            stats["events_emitted"] += emitted
            if emitted:
                stats["sessions_changed"] += 1
            linked = _link_attempts(conn, sess["id"], result["classification"], result, external_id)
            takeover_proposals = []
            if auto_handoff and result["classification"] == "needs_takeover":
                takeover_proposals, takeover_events = _propose_takeover(
                    conn, observer_id=observer_id, agent_id=agent_id, external_id=external_id,
                    acc_session_id=sess["id"], result=result, linked=linked, adapter_id=adapter_id,
                )
                stats["events_emitted"] += takeover_events
                if request_approval:
                    for proposal in takeover_proposals:
                        proposal_handoff = proposal.get("handoff")
                        if not proposal_handoff:
                            continue
                        try:
                            approval_result = acc_takeover.request_takeover(
                                conn, proposal_handoff, auto=True, requested_by=observer_id,
                                actor="adapter_observation", source="adapter_observation",
                                note=f"observer {observer_id} auto request for {external_id}",
                            )
                        except (ValueError, sqlite3.Error, OSError) as exc:
                            proposal["approval"] = {"outcome": "skipped", "reason": "error",
                                                    "error": str(exc)}
                            stats["takeover_approvals_skipped"] += 1
                            continue
                        proposal["approval"] = approval_result
                        stats["events_emitted"] += int(approval_result.get("events_emitted", 0) or 0)
                        outcome = approval_result.get("outcome")
                        if outcome == "created":
                            stats["takeover_approvals_created"] += 1
                        elif outcome == "reused":
                            stats["takeover_approvals_reused"] += 1
                        else:
                            stats["takeover_approvals_skipped"] += 1
            sessions_out.append({
                "external_session_id": external_id, "acc_session": sess["id"],
                "classification": result["classification"], "confidence": result["confidence"],
                "external_status": cand["status"], "failure_reason": result["failure_reason"],
                "stop_reason": state.get("last_stop_reason"), "bytes_read": bytes_read,
                "linked_attempts": linked, "takeover_proposals": takeover_proposals,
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
        (observer_id, adapter_id, _iso(started), _iso(finished), round((finished - started) * 1000, 3),
         stats["sessions_scanned"], stats["sessions_changed"], stats["files_read"], stats["bytes_read"],
         stats["events_emitted"], stats["errors"], 0, stats.get("note", "")),
    )
    conn.commit()
    takeover_handoffs = sum(
        1 for s in sessions_out for p in s.get("takeover_proposals", []) if p.get("status") == "prepared"
    )
    return {"observer_id": observer_id, "adapter": adapter_id, "agent": agent_id,
            "data_source": str(db_path), "projects_dir": str(projects_dir),
            "sessions": sessions_out, "takeover_handoffs": takeover_handoffs, **stats}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _default_observer_id() -> str:
    return f"{OBSERVER_PREFIX}:{socket.gethostname()}"


def _run_observe_workbuddy(args, *, profile: str = "workbuddy"):
    is_ai = profile == "workbuddy-ai"
    adapter_id = "workbuddy-ai-local-v1" if is_ai else ADAPTER_ID
    source_product = "WorkBuddy AI" if is_ai else SOURCE_PRODUCT
    data_source_label = "workbuddy-ai-local" if is_ai else "workbuddy-local"
    observer_prefix = "workbuddy-ai-local" if is_ai else OBSERVER_PREFIX
    home, db_path, projects_dir = _resolve_paths(args, profile=profile)
    if not db_path.is_file():
        kernel.die(f"找不到 {source_product} 数据源：{db_path}（先运行一次 {source_product} 让它建库）")
    agent_id = args.agent
    if is_ai and agent_id == "workbuddy":
        kernel.die("observe workbuddy-ai 不使用 --agent workbuddy；请使用 workbuddy-ai 或独立 ID。")
    observer_id = args.observer_id or f"{observer_prefix}:{socket.gethostname()}"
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
                conn, home=home, db_path=db_path, projects_dir=projects_dir, observer_id=observer_id,
                agent_id=agent_id, since_hours=args.since_hours, stale_seconds=args.stale_seconds,
                active_seconds=args.active_seconds, max_sessions=args.max_sessions,
                max_tail_bytes=args.max_tail_bytes, auto_handoff=auto_handoff,
                request_approval=request_approval, adapter_id=adapter_id,
                source_product=source_product, display_name=source_product,
                data_source_label=data_source_label,
            )
            _print_scan(result, args.format)
            if not args.loop:
                return
            time.sleep(max(1, args.interval))
    except KeyboardInterrupt:
        if args.loop:
            print("\n观察循环已停止（ACC 数据已落库）。")
    finally:
        conn.close()


def cmd_observe_workbuddy(args):
    return _run_observe_workbuddy(args, profile="workbuddy")


def cmd_observe_workbuddy_ai(args):
    return _run_observe_workbuddy(args, profile="workbuddy-ai")


def _print_scan(result: dict, fmt: str):
    if fmt == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"观察适配器 {result['adapter']}：扫描 {result['sessions_scanned']} 个会话，变更 {result['sessions_changed']}，"
          f"读取 {result['files_read']} 文件 / {result['bytes_read']} 字节，事件 {result['events_emitted']}，"
          f"错误 {result['errors']}，LLM 调用 {result['llm_calls']}")
    if result.get("takeover_handoffs"):
        print(f"已生成 {result['takeover_handoffs']} 个 draft 交接提案（未自动交付或执行接管）。")
    for p in result.get("patches_invalidated") or []:
        print(f"  [patch:{p.get('status')}] {p.get('id')} {p.get('name')}：{p.get('detail')}")
    if result.get("takeover_approvals_created") or result.get("takeover_approvals_reused") \
            or result.get("takeover_approvals_skipped"):
        print(f"已自动发起 {result.get('takeover_approvals_created', 0)} 个 pending 接管审批"
              f"（复用 {result.get('takeover_approvals_reused', 0)}，跳过 {result.get('takeover_approvals_skipped', 0)}）。")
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
