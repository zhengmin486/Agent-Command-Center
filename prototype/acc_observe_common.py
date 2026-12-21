#!/usr/bin/env python3
"""Shared read-only observation projection for first-batch local adapters."""
from __future__ import annotations

import json
import sqlite3
import time

import acc_observe as ao
import acc_takeover
import acc as kernel


def _iso_ms(ms):
    if not ms:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ms) / 1000.0))


def record_observation(conn: sqlite3.Connection, *, observer_id: str, agent_id: str,
                       adapter_id: str, source_product: str, data_source: str,
                       cand: dict, result: dict, state: dict, stats: dict,
                       auto_handoff: bool = False, request_approval: bool = False) -> dict:
    """把已分类的单个外部会话投影进 ACC；不写外部数据源、不调用模型。"""
    external_id = cand["id"]
    sess = ao._ensure_session(conn, agent_id, cand, product=source_product, adapter_id=adapter_id)
    existing = conn.execute(
        "SELECT * FROM observed_sessions WHERE observer_id=? AND agent_id=? AND external_session_id=?",
        (observer_id, agent_id, external_id),
    ).fetchone()
    previous = existing["classification"] if existing else None
    details = {
        "observer_id": observer_id, "agent_id": agent_id,
        "session_id": sess["id"], "external_session_id": external_id,
        "source_product": source_product, "observed_via": adapter_id, "data_source": data_source,
        "title": cand["title"], "external_status": cand["status"],
        "classification": result["classification"], "confidence": result["confidence"],
        "failure_reason": result["failure_reason"], "failure_detail": result["failure_detail"],
        "external_created_at": _iso_ms(cand.get("created_ms")),
        "external_updated_at": _iso_ms(cand.get("updated_ms")),
        "external_last_activity_at": _iso_ms(cand.get("activity_ms")),
        "last_seen_at": kernel.now(), "last_event_ts": state.get("last_event_ts"),
        "last_stop_reason": state.get("last_stop_reason"), "last_stop_ts": state.get("last_stop_ts"),
        "last_assistant_status": state.get("last_assistant_status"),
        "last_assistant_error": state.get("last_assistant_error"),
        "jsonl_path": state.get("jsonl_path"), "jsonl_size": state.get("jsonl_size") or 0,
        "jsonl_mtime": state.get("jsonl_mtime"),
        "evidence": json.dumps(result["evidence"], ensure_ascii=False, sort_keys=True),
        "updated_at": kernel.now(),
    }
    cols = ",".join(details.keys())
    marks = ",".join("?" for _ in details)
    updates = ",".join(f"{k}=excluded.{k}" for k in details
                       if k not in ("observer_id", "agent_id", "external_session_id"))
    conn.execute(
        f"INSERT INTO observed_sessions({cols}) VALUES ({marks})"
        f" ON CONFLICT(observer_id,agent_id,external_session_id) DO UPDATE SET {updates}",
        tuple(details.values()),
    )
    conn.execute(
        "UPDATE sessions SET source_product=?, observed_via=?, last_seen_at=?, observed_status=?,"
        " observed_classification=?, state_confidence=?, observation_evidence=? WHERE id=?",
        (source_product, adapter_id, details["last_seen_at"], cand["status"],
         result["classification"], result["confidence"], details["evidence"], sess["id"]),
    )
    payload = {
        "previous": previous, "current": result["classification"],
        "confidence": result["confidence"], "external_status": cand["status"],
        "stop_reason": state.get("last_stop_reason"), "interruptions": [],
        "failure_reason": result["failure_reason"], "failure_detail": result["failure_detail"],
        "external_session_id": external_id, "acc_session": sess["id"],
        "data_source": data_source, "jsonl_path": state.get("jsonl_path"),
        "evidence": result["evidence"],
    }
    if existing is None:
        stats["events_emitted"] += ao._emit(
            conn, "observation.session_discovered", adapter_id, payload,
            f"observe-discovered:{observer_id}:{agent_id}:{external_id}", agent_id=agent_id,
        )
    emitted = ao._emit(
        conn, f"observation.{result['classification']}", adapter_id, payload,
        ao._event_key(observer_id, agent_id, external_id, result, cand), agent_id=agent_id,
    )
    stats["events_emitted"] += emitted
    if emitted:
        stats["sessions_changed"] += 1
    linked = ao._link_attempts(conn, sess["id"], result["classification"], result, external_id)
    takeover_proposals = []
    if auto_handoff and result["classification"] == "needs_takeover":
        takeover_proposals, takeover_events = ao._propose_takeover(
            conn, observer_id=observer_id, agent_id=agent_id, external_id=external_id,
            acc_session_id=sess["id"], result=result, linked=linked, adapter_id=adapter_id,
        )
        stats["events_emitted"] += takeover_events
        if request_approval:
            for proposal in takeover_proposals:
                handoff_id = proposal.get("handoff")
                if not handoff_id:
                    continue
                try:
                    approval_result = acc_takeover.request_takeover(
                        conn, handoff_id, auto=True, requested_by=observer_id,
                        actor="adapter_observation", source="adapter_observation",
                        note=f"observer {observer_id} auto request for {external_id}",
                    )
                except (ValueError, sqlite3.Error, OSError) as exc:
                    proposal["approval"] = {"outcome": "skipped", "reason": "error", "error": str(exc)}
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
    return {
        "external_session_id": external_id, "acc_session": sess["id"],
        "classification": result["classification"], "confidence": result["confidence"],
        "external_status": cand["status"], "failure_reason": result["failure_reason"],
        "stop_reason": state.get("last_stop_reason"), "bytes_read": 0,
        "linked_attempts": linked, "takeover_proposals": takeover_proposals,
    }