#!/usr/bin/env python3
"""ACC v1.20 工作项认领与乐观锁。

借鉴 Concord 的 claim / overlap / expected_version：
- `work claim`：Agent 在动手前显式认领工作项，带租约；同一工作项同时只允许一个 active claim；
- `work release`：释放/放弃认领；
- `work claims` / `work show`：查看版本、活跃认领与租约到期时间；
- 所有认领/释放/状态流转都递增 `work_items.version`，调用方可用 `--expected-version` 做 CAS，
  版本不匹配直接拒绝，避免“旧页面/旧会话覆盖新接手者”。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import acc as kernel

CLAIM_STATUSES = ("active", "released", "expired")
DEFAULT_TTL_MINUTES = 60


def _iso_after_minutes(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=float(minutes))).strftime("%Y-%m-%dT%H:%M:%SZ")


def _claim_dict(row: sqlite3.Row | dict | None) -> dict | None:
    if row is None:
        return None
    return dict(row)


def expire_claims(conn: sqlite3.Connection) -> int:
    now = kernel.now()
    rows = conn.execute(
        "SELECT * FROM work_claims WHERE status='active' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?",
        (now,),
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE work_claims SET status='expired', updated_at=?, released_at=?, release_reason=?"
            " WHERE id=? AND status='active'",
            (now, now, "lease_expired", row["id"]),
        )
        kernel.log(conn, "work.claim_expired", "acc", work_id=row["work_id"], agent_id=row["agent_id"],
                   payload={"claim": row["id"], "lease_expires_at": row["lease_expires_at"]})
    return len(rows)


def check_work_version(work: sqlite3.Row | dict, expected_version) -> None:
    if expected_version is None:
        return
    try:
        expected = int(expected_version)
    except (TypeError, ValueError):
        kernel.die("--expected-version 必须是整数。")
    current = int(work["version"] or 1)
    if current != expected:
        kernel.die(
            f"版本冲突：工作项 {work['id']} 当前 version={current}，收到 expected-version={expected}。"
            f"请先运行 acc work show --work {work['id']} 读取最新状态后再操作。"
        )


def _bump_work(conn: sqlite3.Connection, work_id: str) -> None:
    conn.execute(
        "UPDATE work_items SET version=COALESCE(version, 1) + 1, updated_at=? WHERE id=?",
        (kernel.now(), work_id),
    )


def claim_work(conn: sqlite3.Connection, work_id: str, agent_id: str, *,
               session_id: str | None = None, ttl_minutes: float = DEFAULT_TTL_MINUTES,
               expected_version=None, note: str = "") -> dict:
    if float(ttl_minutes) <= 0:
        raise ValueError("--ttl-minutes 必须大于 0")
    expire_claims(conn)
    w = conn.execute("SELECT * FROM work_items WHERE id=?", (work_id,)).fetchone()
    if w is None:
        raise ValueError(f"工作项不存在：{work_id}")
    check_work_version(w, expected_version)
    if w["status"] == "done":
        raise ValueError(f"工作项 {work_id} 已完成（done），不能再认领。")
    ag = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
    if ag is None:
        raise ValueError(f"Agent 不存在：{agent_id}")
    if ag["quota_state"] in getattr(kernel, "UNAVAILABLE_QUOTA", ()):
        raise ValueError(f"Agent {agent_id} 当前 quota_state={ag['quota_state']}，不可认领。")
    if session_id:
        s = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if s is None:
            raise ValueError(f"Session 不存在：{session_id}")
        if s["agent_id"] != agent_id:
            raise ValueError(f"Session {session_id} 属于 {s['agent_id']}，不是 {agent_id}")
        if s["status"] != "active":
            raise ValueError(f"Session {session_id} 不是 active 状态。")
    active = conn.execute(
        "SELECT * FROM work_claims WHERE work_id=? AND status='active' ORDER BY created_at DESC LIMIT 1",
        (work_id,),
    ).fetchone()
    if active is not None:
        if active["agent_id"] != agent_id:
            raise ValueError(
                f"工作项 {work_id} 已被 {active['agent_id']} 认领（{active['id']}，租约至 {active['lease_expires_at']}）；"
                "先 release 或等租约过期。"
            )
        lease = _iso_after_minutes(ttl_minutes)
        conn.execute(
            "UPDATE work_claims SET lease_expires_at=?, note=?, session_id=COALESCE(?, session_id), updated_at=?"
            " WHERE id=? AND status='active'",
            (lease, note or active["note"] or "", session_id, kernel.now(), active["id"]),
        )
        _bump_work(conn, work_id)
        kernel.log(conn, "work.claim_renewed", agent_id, work_id=work_id, agent_id=agent_id,
                   payload={"claim": active["id"], "lease_expires_at": lease, "session_id": session_id})
        conn.commit()
        row = conn.execute("SELECT * FROM work_claims WHERE id=?", (active["id"],)).fetchone()
        out = _claim_dict(row)
        out["renewed"] = True
        out["version"] = int(w["version"] or 1) + 1
        return out
    claim_id = kernel.next_id(conn, "work_claims", "C")
    lease = _iso_after_minutes(ttl_minutes)
    ts = kernel.now()
    try:
        conn.execute(
            "INSERT INTO work_claims(id, work_id, agent_id, session_id, status, lease_expires_at, note,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (claim_id, work_id, agent_id, session_id, "active", lease, note or "", ts, ts),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        raise ValueError(f"工作项 {work_id} 已被其他 Agent 认领（并发冲突）；请重新执行 acc work claims --work {work_id}。")
    _bump_work(conn, work_id)
    kernel.log(conn, "work.claimed", agent_id, work_id=work_id, agent_id=agent_id, payload={
        "claim": claim_id, "session_id": session_id, "lease_expires_at": lease, "note": note or "",
    })
    conn.commit()
    out = _claim_dict(conn.execute("SELECT * FROM work_claims WHERE id=?", (claim_id,)).fetchone())
    out["renewed"] = False
    out["version"] = int(w["version"] or 1) + 1
    return out


def release_claim(conn: sqlite3.Connection, work_id: str, *,
                  agent_id: str | None = None, claim_id: str | None = None,
                  expected_version=None, note: str = "", actor: str = "user") -> dict:
    expire_claims(conn)
    w = conn.execute("SELECT * FROM work_items WHERE id=?", (work_id,)).fetchone()
    if w is None:
        raise ValueError(f"工作项不存在：{work_id}")
    check_work_version(w, expected_version)
    sql = "SELECT * FROM work_claims WHERE work_id=? AND status='active'"
    args: list = [work_id]
    if claim_id:
        sql += " AND id=?"
        args.append(claim_id)
    if agent_id:
        sql += " AND agent_id=?"
        args.append(agent_id)
    sql += " ORDER BY created_at DESC LIMIT 1"
    row = conn.execute(sql, args).fetchone()
    if row is None:
        raise ValueError(f"工作项 {work_id} 没有匹配的 active 认领。")
    ts = kernel.now()
    conn.execute(
        "UPDATE work_claims SET status='released', released_at=?, updated_at=?, release_reason=?"
        " WHERE id=? AND status='active'",
        (ts, ts, note or "released", row["id"]),
    )
    _bump_work(conn, work_id)
    kernel.log(conn, "work.released", actor, work_id=work_id, agent_id=row["agent_id"], payload={
        "claim": row["id"], "reason": note or "released", "released_agent": agent_id or "",
    })
    conn.commit()
    out = _claim_dict(conn.execute("SELECT * FROM work_claims WHERE id=?", (row["id"],)).fetchone())
    out["version"] = int(w["version"] or 1) + 1
    return out


def list_claims(conn: sqlite3.Connection, *, work_id: str | None = None,
                include_inactive: bool = False) -> list[dict]:
    expire_claims(conn)
    sql = "SELECT * FROM work_claims WHERE 1=1"
    args: list = []
    if work_id:
        sql += " AND work_id=?"
        args.append(work_id)
    if not include_inactive:
        sql += " AND status='active'"
    sql += " ORDER BY created_at DESC, id DESC"
    return [_claim_dict(r) for r in conn.execute(sql, args).fetchall()]


def work_state(conn: sqlite3.Connection, work_id: str) -> dict:
    expire_claims(conn)
    w = conn.execute("SELECT * FROM work_items WHERE id=?", (work_id,)).fetchone()
    if w is None:
        raise ValueError(f"工作项不存在：{work_id}")
    claims = list_claims(conn, work_id=work_id, include_inactive=False)
    attempts = [dict(r) for r in conn.execute(
        "SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no DESC LIMIT 5", (work_id,)
    ).fetchall()]
    return {"work": dict(w), "version": int(w["version"] or 1), "claims": claims, "attempts": attempts}


def _print_claim(c: dict, fmt: str = "text") -> None:
    if fmt == "json":
        print(json.dumps(c, ensure_ascii=False, indent=2))
        return
    extra = f" lease={c.get('lease_expires_at')}" if c.get("lease_expires_at") else ""
    print(f"{c['id']} [{c['status']}] work={c['work_id']} agent={c['agent_id']} "
          f"session={c.get('session_id') or '-'}{extra}")
    if c.get("note"):
        print(f"  note: {c['note']}")


def cmd_work_claim(args) -> int:
    conn = kernel.connect()
    try:
        try:
            c = claim_work(conn, args.work, args.agent, session_id=args.session,
                           ttl_minutes=args.ttl_minutes, expected_version=args.expected_version,
                           note=args.note or "")
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(c, ensure_ascii=False, indent=2))
        else:
            suffix = "（续租）" if c.get("renewed") else ""
            print(f"已认领 {c['work_id']}：{c['id']} by {c['agent_id']}{suffix}；租约至 {c['lease_expires_at']}；version={c['version']}")
        return 0
    finally:
        conn.close()


def cmd_work_release(args) -> int:
    conn = kernel.connect()
    try:
        try:
            c = release_claim(conn, args.work, agent_id=args.agent, claim_id=args.claim,
                              expected_version=args.expected_version, note=args.note or "",
                              actor=args.by or "user")
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(c, ensure_ascii=False, indent=2))
        else:
            print(f"已释放 {c['work_id']}：{c['id']}（原 agent={c['agent_id']}）；version={c['version']}")
        return 0
    finally:
        conn.close()


def cmd_work_claims(args) -> int:
    conn = kernel.connect()
    try:
        claims = list_claims(conn, work_id=args.work, include_inactive=args.all)
        conn.commit()
        if args.format == "json":
            print(json.dumps({"claims": claims}, ensure_ascii=False, indent=2))
        elif not claims:
            print("没有匹配的认领。")
        else:
            for c in claims:
                _print_claim(c, "text")
        return 0
    finally:
        conn.close()


def cmd_work_show(args) -> int:
    conn = kernel.connect()
    try:
        try:
            state = work_state(conn, args.work)
        except ValueError as e:
            kernel.die(str(e))
        conn.commit()
        if args.format == "json":
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        w = state["work"]
        print(f"{w['id']} [{w['status']}] v{state['version']} · {w['title']}")
        if w.get("goal"):
            print(f"  goal: {w['goal']}")
        if w.get("reviewer"):
            print(f"  reviewer: {w['reviewer']}")
        if state["claims"]:
            print("  claims:")
            for c in state["claims"]:
                print(f"    - {c['id']} agent={c['agent_id']} lease={c['lease_expires_at']} session={c.get('session_id') or '-'}")
        else:
            print("  claims: 无")
        if state["attempts"]:
            a = state["attempts"][0]
            print(f"  latest_attempt: {a['id']} [{a['status']}] agent={a['agent_id']} fence={a['fence']}")
        return 0
    finally:
        conn.close()


def add_parser(work_parser):
    """在 acc work 子命令下挂 claim / release / claims / show。"""
    x = work_parser.add_parser("claim", help="v1.20 认领工作项（带租约；同一工作项只允许一个 active claim）")
    x.add_argument("--work", required=True)
    x.add_argument("--agent", required=True)
    x.add_argument("--session", default=None)
    x.add_argument("--ttl-minutes", type=float, default=DEFAULT_TTL_MINUTES)
    x.add_argument("--expected-version", type=int, default=None, help="乐观锁：必须等于当前 work version")
    x.add_argument("--note", default="")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_work_claim)

    x = work_parser.add_parser("release", help="v1.20 释放工作项认领")
    x.add_argument("--work", required=True)
    x.add_argument("--agent", default=None, help="只释放该 Agent 的认领")
    x.add_argument("--claim", default=None, help="按认领 ID 释放")
    x.add_argument("--expected-version", type=int, default=None)
    x.add_argument("--note", default="")
    x.add_argument("--by", default="user")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_work_release)

    x = work_parser.add_parser("claims", help="v1.20 查看工作项认领")
    x.add_argument("--work", default=None)
    x.add_argument("--all", action="store_true", help="包含 released / expired")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_work_claims)

    x = work_parser.add_parser("show", help="v1.20 查看工作项版本、活跃认领与最近 Attempt")
    x.add_argument("--work", required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_work_show)
    return work_parser