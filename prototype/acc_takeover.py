#!/usr/bin/env python3
"""ACC v0.13 受控接管执行（审批门 + 新接手 Attempt + 交付 draft 交接包）。

设计边界：
- `takeover request` 只创建 pending 审批，不改变 Work/Attempt/Handoff 状态。
- `takeover apply` 必须拿到已批准、未过期、未消费且绑定同一交接包内容的审批；
  校验通过后才创建（或复用目标 Agent 的）running Attempt，并把 draft 交接包
  投递为 delivered，同时一次性消费审批。
- 不执行唤醒命令、不调用外部 Agent、不修改外部产品数据源。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import acc as kernel

ACTION = "takeover.execute"
DEFAULT_TTL_MINUTES = 30
RISK_LEVELS = ("low", "medium", "high")


def _approval_payload(handoff_row) -> dict:
    payload_text = handoff_row["payload"] or ""
    return {
        "handoff": handoff_row["id"],
        "work": handoff_row["work_id"],
        "from_attempt": handoff_row["from_attempt"] or "",
        "to_agent": handoff_row["to_agent"],
        "handoff_payload_sha256": hashlib.sha256(payload_text.encode("utf-8")).hexdigest(),
    }


def _scope(handoff_row) -> str:
    return f"takeover:{handoff_row['id']}:{handoff_row['work_id']}->{handoff_row['to_agent']}"


def _expires_at(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_takeover_request(args):
    conn = kernel.connect()
    try:
        kernel.expire_approvals(conn)
        conn.commit()
        h = kernel.get_row(conn, "handoffs", args.handoff, "Handoff")
        if h["status"] != "draft":
            kernel.die(f"Handoff {h['id']} 状态为 {h['status']}，只有 draft 才能发起接管审批。")
        w = kernel.get_row(conn, "work_items", h["work_id"], "工作项")
        if w["status"] != "blocked":
            kernel.die(f"工作项 {w['id']} 状态为 {w['status']}，只有 blocked 才能发起接管审批。")
        ag = kernel.get_row(conn, "agents", h["to_agent"], "目标 Agent")
        if ag["quota_state"] in kernel.UNAVAILABLE_QUOTA:
            kernel.die(f"目标 Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不能接管；"
                       "请先更新配额状态或等待重置。")
        if args.ttl_minutes <= 0:
            kernel.die("--ttl-minutes 必须大于 0。")
        if args.risk not in RISK_LEVELS:
            kernel.die(f"未知风险级别 {args.risk}；可选：{', '.join(RISK_LEVELS)}")
        payload = _approval_payload(h)
        payload_text = kernel.canonical_payload(payload)
        scope = _scope(h)
        expires_at = _expires_at(args.ttl_minutes)
        fp = kernel.approval_fingerprint(h["work_id"], None, h["to_agent"], ACTION,
                                         scope, args.risk, expires_at, payload_text)
        existing = conn.execute(
            "SELECT * FROM approvals WHERE work_id=? AND agent_id=? AND action=? AND scope=?"
            " AND payload=? AND status='pending' ORDER BY id",
            (h["work_id"], h["to_agent"], ACTION, scope, payload_text),
        ).fetchone()
        if existing is not None:
            print(f"接管审批已存在：{existing['id']}（handoff={h['id']}，目标={h['to_agent']}，状态=pending）")
            print(f"  fingerprint={existing['fingerprint']}；过期时间={existing['expires_at']}")
            return
        apid = kernel.next_id(conn, "approvals", "AP")
        ts = kernel.now()
        conn.execute(
            "INSERT INTO approvals(id, work_id, attempt_id, agent_id, action, scope, payload, risk,"
            " fingerprint, status, expires_at, note, requested_by, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (apid, h["work_id"], None, h["to_agent"], ACTION, scope, payload_text, args.risk,
             fp, "pending", expires_at, args.note, "acc", ts),
        )
        kernel.log(conn, "approval.requested", "acc", work_id=h["work_id"], agent_id=h["to_agent"],
                   payload={"approval": apid, "action": ACTION, "scope": scope, "risk": args.risk,
                            "fingerprint": fp, "expires_at": expires_at, "note": args.note,
                            "payload": payload})
        kernel.log(conn, "takeover.requested", "acc", work_id=h["work_id"], agent_id=h["to_agent"],
                   payload={"approval": apid, "handoff": h["id"], "from_attempt": h["from_attempt"],
                            "to_agent": h["to_agent"], "fingerprint": fp})
        conn.commit()
        print(f"已提交接管审批 {apid}：handoff={h['id']} → 目标 Agent {h['to_agent']}（[{args.risk}] {ACTION}）")
        print(f"  work={h['work_id']}；fingerprint={fp}；状态=pending；过期时间={expires_at}")
        print(f"  用户回复：acc approval ask --id {apid} 后，由用户明确回复「批准」或「拒绝」，"
              f"再运行 acc approval reply --id {apid} --reply <原话> --fingerprint {fp}")
        print(f"  批准后执行：acc takeover apply --handoff {h['id']} --approval {apid}")
    finally:
        conn.close()


def cmd_takeover_apply(args):
    conn = kernel.connect()
    try:
        kernel.expire_approvals(conn)
        conn.commit()
        h = kernel.get_row(conn, "handoffs", args.handoff, "Handoff")
        if h["status"] != "draft":
            kernel.die(f"Handoff {h['id']} 状态为 {h['status']}，只有 draft 才能执行接管。")
        w = kernel.get_row(conn, "work_items", h["work_id"], "工作项")
        if w["status"] != "blocked":
            kernel.die(f"工作项 {w['id']} 状态为 {w['status']}，只有 blocked 才能执行接管。")
        ap = kernel.get_row(conn, "approvals", args.approval, "Approval")
        if ap["action"] != ACTION:
            kernel.die(f"审批 {ap['id']} 的 action 是 {ap['action']}，不是 {ACTION}。")
        if ap["status"] != "approved":
            kernel.die(f"审批 {ap['id']} 状态为 {ap['status']}，需要 approved 才能执行接管。")
        if kernel._approval_expired(ap):
            kernel.die(f"审批 {ap['id']} 已过期，不能用于接管。")
        if ap["consumed_at"]:
            kernel.die(f"审批 {ap['id']} 已在 {ap['consumed_at']} 被 {ap['consumed_by'] or '其他操作'} 使用；"
                       "批准是一次性的，请重新申请。")
        if ap["work_id"] != h["work_id"]:
            kernel.die(f"审批 {ap['id']} 属于工作项 {ap['work_id']}，与交接包工作项 {h['work_id']} 不一致。")
        if ap["agent_id"] != h["to_agent"]:
            kernel.die(f"审批 {ap['id']} 的目标 Agent 是 {ap['agent_id']}，与交接包目标 {h['to_agent']} 不一致。")
        if ap["scope"] != _scope(h):
            kernel.die(f"审批 {ap['id']} 的 scope 与交接包 {h['id']} 不匹配。")
        expected_payload = _approval_payload(h)
        if kernel.canonical_payload(ap["payload"] or {}) != kernel.canonical_payload(expected_payload):
            kernel.die(f"交接包 {h['id']} 的内容在审批后发生变化，审批 {ap['id']} 已失配；请重新发起接管审批。")
        recomputed = kernel.approval_fingerprint(
            ap["work_id"], ap["attempt_id"], ap["agent_id"], ap["action"], ap["scope"],
            ap["risk"], ap["expires_at"], ap["payload"],
        )
        if recomputed != ap["fingerprint"]:
            kernel.die(f"审批 {ap['id']} 指纹校验失败（fields={recomputed}，stored={ap['fingerprint']}）。")

        ag = kernel.get_row(conn, "agents", h["to_agent"], "目标 Agent")
        if ag["quota_state"] in kernel.UNAVAILABLE_QUOTA:
            kernel.die(f"目标 Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不能执行接管。")

        running = conn.execute(
            "SELECT * FROM attempts WHERE work_id=? AND status='running' ORDER BY id", (w["id"],)
        ).fetchall()
        created = False
        if running:
            if len(running) > 1:
                kernel.die(f"工作项 {w['id']} 存在多个 running Attempt："
                           f"{', '.join(r['id'] for r in running)}，请先人工处理，不能自动接管。")
            attempt = running[0]
            if attempt["agent_id"] != h["to_agent"]:
                kernel.die(f"工作项 {w['id']} 已有其他 Agent {attempt['agent_id']} 的 running Attempt "
                           f"{attempt['id']}，与接管目标 {h['to_agent']} 不一致。")
            sid = attempt["session_id"]
        else:
            if args.session:
                s = kernel.get_row(conn, "sessions", args.session, "Session")
                if s["agent_id"] != h["to_agent"]:
                    kernel.die(f"Session {s['id']} 属于 {s['agent_id']}，不是接管目标 {h['to_agent']}。")
                if s["status"] != "active":
                    kernel.die(f"Session {s['id']} 状态为 {s['status']}，不是 active。")
            else:
                s = conn.execute(
                    "SELECT * FROM sessions WHERE agent_id=? AND status='active'"
                    " ORDER BY created_at DESC, rowid DESC LIMIT 1", (h["to_agent"],)
                ).fetchone()
                if s is None:
                    kernel.die(f"目标 Agent {h['to_agent']} 没有 active Session；"
                               f"请先运行 acc session register --agent {h['to_agent']} --title \"...\"，"
                               "或用 --session 指定已有 active Session。")
            n = conn.execute(
                "SELECT COALESCE(MAX(attempt_no), 0) FROM attempts WHERE work_id=?", (w["id"],)
            ).fetchone()[0] + 1
            aid = kernel.next_id(conn, "attempts", "A")
            ts = kernel.now()
            conn.execute(
                "INSERT INTO attempts(id, work_id, session_id, agent_id, attempt_no, fence, status, note,"
                " started_at, last_heartbeat_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (aid, w["id"], s["id"], h["to_agent"], n, n, "running",
                 f"takeover via {h['id']} / {ap['id']}", ts, ts),
            )
            conn.execute("UPDATE work_items SET status='in_progress', updated_at=? WHERE id=?", (ts, w["id"]))
            kernel.log(conn, "attempt.started", h["to_agent"], work_id=w["id"], attempt_id=aid,
                       agent_id=h["to_agent"],
                       payload={"session": s["id"], "attempt_no": n, "fence": n,
                                "via": "takeover.apply", "handoff": h["id"], "approval": ap["id"]})
            attempt_id, sid, created = aid, s["id"], True

        ts = kernel.now()
        conn.execute("UPDATE handoffs SET to_attempt=?, status='delivered', updated_at=? WHERE id=?",
                     (attempt_id, ts, h["id"]))
        kernel.log(conn, "handoff.delivered", "acc", work_id=w["id"], attempt_id=attempt_id,
                   agent_id=h["to_agent"],
                   payload={"handoff": h["id"], "to_attempt": attempt_id, "via": "takeover.apply",
                            "approval": ap["id"]})
        conn.execute("UPDATE approvals SET consumed_at=?, consumed_by=? WHERE id=?",
                     (ts, f"takeover:{h['id']}:{attempt_id}", ap["id"]))
        kernel.log(conn, "takeover.applied", "acc", work_id=w["id"], attempt_id=attempt_id,
                   agent_id=h["to_agent"],
                   payload={"handoff": h["id"], "approval": ap["id"], "to_attempt": attempt_id,
                            "session": sid, "created_attempt": created})
        if created:
            fence_display = n
        else:
            fence_display = attempt["fence"] if "attempt" in locals() else 1
        conn.commit()
        print(f"接管已执行：交接包 {h['id']} → {h['to_agent']} / {attempt_id}（session={sid}，"
              f"{'新建 Attempt' if created else '复用 running Attempt'}），状态 delivered；审批 {ap['id']} 已消费。")
        print(f"  下一步（接手方）：acc resume --work {w['id']}；{h['to_agent']} 确认接手："
              f"acc handoff ack --id {h['id']} --attempt {attempt_id} --fence {fence_display} "
              f"--note \"...\"")
        if ag["wake_command"]:
            print(f"  如需唤醒 {h['to_agent']}：使用独立审批 acc wake --agent {h['to_agent']} "
                  f"--work {w['id']} --approval <wake-AP> --execute（本命令不执行唤醒）。")
    finally:
        conn.close()