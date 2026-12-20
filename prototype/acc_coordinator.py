#!/usr/bin/env python3
"""ACC v0.10 外部协调者（coordinator）只读查询层。

只暴露结构化只读数据，所有按工作项取数的入口都必须校验 allowed_work_ids；
本模块不修改 Work / Attempt / Artifact / Handoff / Approval 状态。
"""
from __future__ import annotations

import json

import acc as kernel


def _allowed_set(allowed_work_ids) -> set[str]:
    return {str(x) for x in (allowed_work_ids or [])}


def _require_allowed(allowed_work_ids, work_id: str) -> None:
    if str(work_id) not in _allowed_set(allowed_work_ids):
        raise PermissionError(f"work_not_allowed: {work_id} 不在该授权允许的 Work 列表中。")


def _work_dict(row) -> dict:
    checks = []
    if row["acceptance_checks"]:
        try:
            checks = json.loads(row["acceptance_checks"])
        except json.JSONDecodeError:
            checks = []
    return {
        "id": row["id"], "title": row["title"], "goal": row["goal"],
        "acceptance": row["acceptance"], "acceptance_checks": checks,
        "status": row["status"], "reviewer": row["reviewer"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def _attempt_dict(row) -> dict:
    return {
        "id": row["id"], "work_id": row["work_id"], "session_id": row["session_id"],
        "agent_id": row["agent_id"], "attempt_no": row["attempt_no"], "fence": row["fence"],
        "status": row["status"], "note": row["note"], "started_at": row["started_at"],
        "ended_at": row["ended_at"], "last_heartbeat_at": row["last_heartbeat_at"],
        "failure_reason": row["failure_reason"], "failure_detail": row["failure_detail"],
        "summary": row["summary"],
    }


def _artifact_dict(row) -> dict:
    return {
        "id": row["id"], "work_id": row["work_id"], "attempt_id": row["attempt_id"],
        "kind": row["kind"], "locator": row["locator"], "description": row["description"],
        "verification": row["verification"], "verified_by": row["verified_by"],
        "verified_at": row["verified_at"], "verification_note": row["verification_note"],
        "created_at": row["created_at"],
    }


def _handoff_dict(row, include_payload: bool = False) -> dict:
    out = {
        "id": row["id"], "work_id": row["work_id"], "from_attempt": row["from_attempt"],
        "to_agent": row["to_agent"], "to_attempt": row["to_attempt"], "status": row["status"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
    if include_payload:
        try:
            out["payload"] = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            out["payload"] = {}
    return out


def status(allowed_work_ids) -> dict:
    conn = kernel.connect()
    try:
        allowed = sorted(_allowed_set(allowed_work_ids))
        works = []
        if allowed:
            qs = ",".join("?" for _ in allowed)
            rows = conn.execute(f"SELECT * FROM work_items WHERE id IN ({qs}) ORDER BY id", allowed).fetchall()
            works = [_work_dict(r) for r in rows]
        pending = []
        if allowed:
            qs = ",".join("?" for _ in allowed)
            rows = conn.execute(
                f"SELECT * FROM approvals WHERE status='pending' AND work_id IN ({qs}) ORDER BY id", allowed
            ).fetchall()
            pending = [
                {"id": r["id"], "work_id": r["work_id"], "agent_id": r["agent_id"], "action": r["action"],
                 "risk": r["risk"], "expires_at": r["expires_at"]}
                for r in rows
            ]
        nodes = [
            {"id": r["id"], "name": r["name"], "platform": r["platform"], "status": r["status"],
             "last_seen_at": r["last_seen_at"]}
            for r in conn.execute("SELECT * FROM nodes ORDER BY id").fetchall()
        ]
        return {
            "scope": "coordinator.read_only",
            "allowed_work_ids": allowed,
            "agent_count": conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0],
            "works": works,
            "pending_approvals": pending,
            "nodes": nodes,
        }
    finally:
        conn.close()


def agent_list() -> dict:
    conn = kernel.connect()
    try:
        rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
        return {"agents": [
            {"id": r["id"], "name": r["name"], "product": r["product"], "plan": r["plan"],
             "managed_by": r["managed_by"], "formats": r["formats"], "role": r["role"],
             "capabilities": r["capabilities"], "quota_state": r["quota_state"],
             "quota_reset_at": r["quota_reset_at"], "node_id": r["node_id"],
             "wake_configured": bool(r["wake_command"]), "note": r["note"]}
            for r in rows
        ]}
    finally:
        conn.close()


def adapter_matrix(agent_id: str = "") -> dict:
    conn = kernel.connect()
    try:
        if agent_id:
            rows = conn.execute("SELECT * FROM adapter_capabilities WHERE agent_id=? ORDER BY layer, capability",
                                (agent_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM adapter_capabilities ORDER BY agent_id, layer, capability").fetchall()
        return {"rows": [
            {"agent_id": r["agent_id"], "layer": r["layer"], "capability": r["capability"],
             "state": r["state"], "evidence": r["evidence"], "verified_by": r["verified_by"],
             "verified_at": r["verified_at"], "note": r["note"]}
            for r in rows
        ]}
    finally:
        conn.close()


def session_list(agent_id: str = "") -> dict:
    conn = kernel.connect()
    try:
        if agent_id:
            rows = conn.execute("SELECT * FROM sessions WHERE agent_id=? ORDER BY id", (agent_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sessions ORDER BY id").fetchall()
        return {"sessions": [
            {"id": r["id"], "agent_id": r["agent_id"], "title": r["title"],
             "external_ref": r["external_ref"], "managed_by": r["managed_by"], "status": r["status"],
             "created_at": r["created_at"], "closed_at": r["closed_at"]}
            for r in rows
        ]}
    finally:
        conn.close()


def work_list(allowed_work_ids) -> dict:
    conn = kernel.connect()
    try:
        allowed = sorted(_allowed_set(allowed_work_ids))
        if not allowed:
            return {"works": []}
        qs = ",".join("?" for _ in allowed)
        rows = conn.execute(f"SELECT * FROM work_items WHERE id IN ({qs}) ORDER BY id", allowed).fetchall()
        return {"works": [_work_dict(r) for r in rows]}
    finally:
        conn.close()


def work_show(work_id: str, allowed_work_ids) -> dict:
    _require_allowed(allowed_work_ids, work_id)
    conn = kernel.connect()
    try:
        w = conn.execute("SELECT * FROM work_items WHERE id=?", (work_id,)).fetchone()
        if w is None:
            raise ValueError(f"工作项不存在：{work_id}")
        attempts = conn.execute("SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no", (work_id,)).fetchall()
        handoffs = conn.execute("SELECT * FROM handoffs WHERE work_id=? ORDER BY id", (work_id,)).fetchall()
        approvals = conn.execute("SELECT * FROM approvals WHERE work_id=? ORDER BY id", (work_id,)).fetchall()
        events = conn.execute("SELECT seq, ts, type, actor FROM events WHERE work_id=? ORDER BY seq DESC LIMIT 10",
                              (work_id,)).fetchall()
        return {
            "work": _work_dict(w),
            "attempts": [_attempt_dict(a) for a in attempts],
            "handoffs": [_handoff_dict(h) for h in handoffs],
            "approvals": [
                {"id": a["id"], "agent_id": a["agent_id"], "action": a["action"], "scope": a["scope"],
                 "risk": a["risk"], "status": a["status"], "expires_at": a["expires_at"],
                 "decided_by": a["decided_by"], "decided_at": a["decided_at"]}
                for a in approvals
            ],
            "recent_events": [dict(e) for e in reversed(events)],
        }
    finally:
        conn.close()


def attempt_list(work_id: str, allowed_work_ids) -> dict:
    _require_allowed(allowed_work_ids, work_id)
    conn = kernel.connect()
    try:
        rows = conn.execute("SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no", (work_id,)).fetchall()
        return {"attempts": [_attempt_dict(r) for r in rows]}
    finally:
        conn.close()


def attempt_show(attempt_id: str, allowed_work_ids) -> dict:
    conn = kernel.connect()
    try:
        a = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if a is None:
            raise ValueError(f"Attempt 不存在：{attempt_id}")
        _require_allowed(allowed_work_ids, a["work_id"])
        events = conn.execute(
            "SELECT seq, ts, type, actor FROM events WHERE attempt_id=? ORDER BY seq DESC LIMIT 20", (attempt_id,)
        ).fetchall()
        out = _attempt_dict(a)
        out["recent_events"] = [dict(e) for e in reversed(events)]
        return out
    finally:
        conn.close()


def artifact_list(allowed_work_ids, work_id: str = "") -> dict:
    conn = kernel.connect()
    try:
        allowed = sorted(_allowed_set(allowed_work_ids))
        if work_id:
            _require_allowed(allowed, work_id)
            rows = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (work_id,)).fetchall()
        elif allowed:
            qs = ",".join("?" for _ in allowed)
            rows = conn.execute(f"SELECT * FROM artifacts WHERE work_id IN ({qs}) ORDER BY id", allowed).fetchall()
        else:
            rows = []
        return {"artifacts": [_artifact_dict(r) for r in rows]}
    finally:
        conn.close()


def artifact_show(artifact_id: str, allowed_work_ids) -> dict:
    conn = kernel.connect()
    try:
        row = conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        if row is None:
            raise ValueError(f"产物不存在：{artifact_id}")
        if row["work_id"]:
            _require_allowed(allowed_work_ids, row["work_id"])
        elif str(row["work_id"]) not in _allowed_set(allowed_work_ids):
            raise PermissionError("work_not_allowed: 该产物未绑定允许的 Work。")
        return _artifact_dict(row)
    finally:
        conn.close()


def handoff_list(allowed_work_ids, work_id: str = "") -> dict:
    conn = kernel.connect()
    try:
        allowed = sorted(_allowed_set(allowed_work_ids))
        if work_id:
            _require_allowed(allowed, work_id)
            rows = conn.execute("SELECT * FROM handoffs WHERE work_id=? ORDER BY id", (work_id,)).fetchall()
        elif allowed:
            qs = ",".join("?" for _ in allowed)
            rows = conn.execute(f"SELECT * FROM handoffs WHERE work_id IN ({qs}) ORDER BY id", allowed).fetchall()
        else:
            rows = []
        return {"handoffs": [_handoff_dict(r) for r in rows]}
    finally:
        conn.close()


def handoff_show(handoff_id: str, allowed_work_ids) -> dict:
    conn = kernel.connect()
    try:
        row = conn.execute("SELECT * FROM handoffs WHERE id=?", (handoff_id,)).fetchone()
        if row is None:
            raise ValueError(f"交接包不存在：{handoff_id}")
        _require_allowed(allowed_work_ids, row["work_id"])
        return _handoff_dict(row, include_payload=True)
    finally:
        conn.close()