#!/usr/bin/env python3
"""ACC v1.19 持久任务队列（jobs）。

借鉴 coding-fleet / acpx / harnessmux 的回执语义：
- 幂等 key：同一 key 重复提交返回同一 job，不重复执行；
- lease：worker claim 后持有限期租约，崩溃后租约过期可被重新 claim；
- 状态机：queued -> claimed -> processed / failed / cancelled；
- `control send --enqueue` 可把一次 headless 调用落成 `control.send` job，
  `control acp --enqueue` 把一轮带工具的 ACP 调用落成 `control.acp` job；
  `job run [ID]` 执行并写回结果。

不调用 LLM；所有状态在 SQLite，适合被 daemon / 外部 worker 共同消费。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import acc as kernel

JOB_STATES = ("queued", "claimed", "processed", "failed", "cancelled")
FINISH_STATES = ("processed", "failed")
SUPPORTED_KINDS = ("control.send", "control.acp")


def _iso_after(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=float(seconds))).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_text(value, *, default: str = "{}") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return default
        try:
            json.loads(s)
        except ValueError as e:
            raise ValueError(f"不是有效 JSON：{e}")
        return s
    return json.dumps(value, ensure_ascii=False)


def _decode(row: sqlite3.Row | dict | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for key in ("payload", "result"):
        raw = d.get(key)
        if raw is None:
            d[key] = {} if key == "payload" else None
            if key == "payload":
                d[key] = {}
            continue
        try:
            d[key] = json.loads(raw)
        except ValueError:
            d[key] = raw
    return d


def get_job(conn: sqlite3.Connection, job_id: str) -> dict | None:
    return _decode(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def submit_job(conn: sqlite3.Connection, agent_id: str | None, kind: str, payload, *,
               key: str | None = None, work_id: str | None = None, max_attempts: int = 3,
               actor: str = "acc") -> dict:
    kind = str(kind or "control.send").strip()
    if not kind:
        raise ValueError("job kind 不能为空")
    if int(max_attempts) < 1:
        raise ValueError("max_attempts 必须 >= 1")
    payload_text = _json_text(payload, default="{}")
    idem = str(key).strip() if key else None
    if idem:
        existing = conn.execute("SELECT * FROM jobs WHERE idempotency_key=?", (idem,)).fetchone()
        if existing is not None:
            d = _decode(existing)
            d["deduplicated"] = True
            return d
    jid = kernel.next_id(conn, "jobs", "JOB")
    try:
        conn.execute(
            "INSERT INTO jobs(id, idempotency_key, agent_id, kind, payload, state, attempts, max_attempts,"
            " work_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (jid, idem, agent_id, kind, payload_text, "queued", 0, int(max_attempts), work_id, kernel.now()),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        if idem:
            existing = conn.execute("SELECT * FROM jobs WHERE idempotency_key=?", (idem,)).fetchone()
            if existing is not None:
                d = _decode(existing)
                d["deduplicated"] = True
                return d
        raise
    kernel.log(conn, "job.submitted", actor, agent_id=agent_id, work_id=work_id, payload={
        "job": jid, "kind": kind, "idempotency_key": idem, "max_attempts": int(max_attempts),
    })
    conn.commit()
    return get_job(conn, jid)


def list_jobs(conn: sqlite3.Connection, *, state: str | None = None, agent_id: str | None = None,
              kind: str | None = None, limit: int = 50) -> list[dict]:
    sql = "SELECT * FROM jobs WHERE 1=1"
    args: list = []
    if state:
        sql += " AND state=?"
        args.append(state)
    if agent_id:
        sql += " AND agent_id=?"
        args.append(agent_id)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
    args.append(max(1, int(limit)))
    return [_decode(r) for r in conn.execute(sql, args).fetchall()]


def claim_job(conn: sqlite3.Connection, worker: str, *, lease_seconds: float = 60.0,
              agent_id: str | None = None, kind: str | None = None) -> dict | None:
    """原子领取下一个 queued 或租约过期的 claimed job；无任务返回 None。"""
    worker = str(worker or "").strip()
    if not worker:
        raise ValueError("worker 不能为空")
    if float(lease_seconds) <= 0:
        raise ValueError("lease_seconds 必须大于 0")
    now = kernel.now()
    sql = ("SELECT * FROM jobs WHERE (state='queued' OR"
           " (state='claimed' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?))")
    args: list = [now]
    if agent_id:
        sql += " AND agent_id=?"
        args.append(agent_id)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY created_at ASC, id ASC LIMIT 1"
    conn.execute("BEGIN IMMEDIATE")
    try:
        for _ in range(20):
            row = conn.execute(sql, args).fetchone()
            if row is None:
                conn.commit()
                return None
            d = _decode(row)
            if d["state"] == "claimed" and int(d["attempts"]) >= int(d["max_attempts"]):
                conn.execute(
                    "UPDATE jobs SET state='failed', error=?, finished_at=?, lease_owner=NULL,"
                    " lease_expires_at=NULL WHERE id=?",
                    ("lease_expired: max_attempts reached", now, d["id"]),
                )
                kernel.log(conn, "job.failed", worker, agent_id=d.get("agent_id"), work_id=d.get("work_id"),
                           payload={"job": d["id"], "error": "lease_expired", "attempts": d["attempts"]})
                continue
            lease = _iso_after(lease_seconds)
            cur = conn.execute(
                "UPDATE jobs SET state='claimed', attempts=attempts+1, lease_owner=?, lease_expires_at=?,"
                " claimed_at=COALESCE(claimed_at, ?), error=NULL WHERE id=? AND state=?",
                (worker, lease, now, d["id"], d["state"]),
            )
            if cur.rowcount != 1:
                continue
            kernel.log(conn, "job.claimed", worker, agent_id=d.get("agent_id"), work_id=d.get("work_id"),
                       payload={"job": d["id"], "lease_owner": worker, "lease_expires_at": lease,
                                "attempt": int(d["attempts"]) + 1})
            conn.commit()
            return get_job(conn, d["id"])
        conn.rollback()
        return None
    except Exception:
        conn.rollback()
        raise


def heartbeat_job(conn: sqlite3.Connection, job_id: str, worker: str, lease_seconds: float = 60.0) -> dict:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Job 不存在：{job_id}")
    d = _decode(row)
    if d["state"] != "claimed":
        raise ValueError(f"Job {job_id} 状态为 {d['state']}，不是 claimed")
    if d.get("lease_owner") != worker:
        raise ValueError(f"Job {job_id} 的 lease_owner 是 {d.get('lease_owner')}，不是 {worker}")
    lease = _iso_after(lease_seconds)
    conn.execute("UPDATE jobs SET lease_expires_at=? WHERE id=?", (lease, job_id))
    kernel.log(conn, "job.heartbeat", worker, agent_id=d.get("agent_id"), work_id=d.get("work_id"),
               payload={"job": job_id, "lease_expires_at": lease})
    conn.commit()
    return get_job(conn, job_id)


def finish_job(conn: sqlite3.Connection, job_id: str, state: str = "processed", *,
               result=None, error: str = "", worker: str | None = None) -> dict:
    if state not in FINISH_STATES:
        raise ValueError(f"state 只能是 {' / '.join(FINISH_STATES)}")
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Job 不存在：{job_id}")
    d = _decode(row)
    if d["state"] != "claimed":
        raise ValueError(f"Job {job_id} 状态为 {d['state']}，只有 claimed 才能结束")
    if worker and d.get("lease_owner") and d.get("lease_owner") != worker:
        raise ValueError(f"Job {job_id} 的 lease_owner 是 {d.get('lease_owner')}，不是 {worker}")
    result_text = None
    if result is not None:
        result_text = result if isinstance(result, str) and _looks_json(result) else json.dumps(result, ensure_ascii=False)
    conn.execute(
        "UPDATE jobs SET state=?, result=?, error=?, finished_at=?, lease_owner=NULL, lease_expires_at=NULL"
        " WHERE id=?",
        (state, result_text, error or None, kernel.now(), job_id),
    )
    kernel.log(conn, "job.processed" if state == "processed" else "job.failed", worker or "job", agent_id=d.get("agent_id"),
               work_id=d.get("work_id"), payload={
                   "job": job_id, "state": state, "error": error or "",
                   **({"result_preview": str(result)[:300]} if result is not None else {}),
               })
    conn.commit()
    return get_job(conn, job_id)


def _looks_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


def retry_job(conn: sqlite3.Connection, job_id: str, actor: str = "user") -> dict:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Job 不存在：{job_id}")
    d = _decode(row)
    if d["state"] in ("processed", "cancelled"):
        raise ValueError(f"Job {job_id} 状态为 {d['state']}，不能重试")
    conn.execute(
        "UPDATE jobs SET state='queued', attempts=0, lease_owner=NULL, lease_expires_at=NULL,"
        " result=NULL, error=NULL, finished_at=NULL WHERE id=?",
        (job_id,),
    )
    kernel.log(conn, "job.retried", actor, agent_id=d.get("agent_id"), work_id=d.get("work_id"),
               payload={"job": job_id})
    conn.commit()
    return get_job(conn, job_id)


def cancel_job(conn: sqlite3.Connection, job_id: str, reason: str = "", actor: str = "user") -> dict:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Job 不存在：{job_id}")
    d = _decode(row)
    if d["state"] in ("processed", "cancelled"):
        raise ValueError(f"Job {job_id} 状态为 {d['state']}，不能取消")
    conn.execute(
        "UPDATE jobs SET state='cancelled', error=?, finished_at=?, lease_owner=NULL, lease_expires_at=NULL"
        " WHERE id=?",
        (reason or "cancelled", kernel.now(), job_id),
    )
    kernel.log(conn, "job.cancelled", actor, agent_id=d.get("agent_id"), work_id=d.get("work_id"),
               payload={"job": job_id, "reason": reason or "cancelled"})
    conn.commit()
    return get_job(conn, job_id)


def _run_control_send_job(conn: sqlite3.Connection, job: dict, payload: dict, worker: str) -> dict:
    im = __import__("acc_control")
    channel = im.resolve_channel(
        payload.get("agent"), install_dir=payload.get("install_dir"), conn=conn,
        cli_path=payload.get("cli"),
    )
    result = im.run_headless(
        channel, prompt=payload.get("prompt", ""), timeout=float(payload.get("timeout") or 300.0),
        cwd=payload.get("cwd"), dry_run=bool(payload.get("dry_run")),
        resume=payload.get("resume"), session_id=payload.get("session_id"),
        cont=bool(payload.get("continue_latest")),
        permission_mode=payload.get("permission_mode"), surface=payload.get("surface"),
    )
    if result.get("ok"):
        return finish_job(conn, job["id"], "processed", result=result, worker=worker)
    return finish_job(conn, job["id"], "failed", result=result,
                      error=str(result.get("failure_reason") or result.get("detail") or "control failed"),
                      worker=worker)


def _run_control_acp_job(conn: sqlite3.Connection, job: dict, payload: dict, worker: str) -> dict:
    """control.acp：经 ACP 让外部 Agent 带工具跑一轮；授权门禁与事件记录与 CLI 路径共用。"""
    im = __import__("acc_control")
    timeout = float(payload.get("timeout") or 600.0)
    # ACP 一轮可能跑满 timeout；把 lease 续到 timeout+120s，避免长任务被其他 worker 误判过期重领
    heartbeat_job(conn, job["id"], worker, lease_seconds=timeout + 120.0)
    channel = im.resolve_channel(
        payload.get("agent"), install_dir=payload.get("install_dir"), conn=conn,
        cli_path=payload.get("cli"),
    )
    if not channel.get("executable") and not channel.get("script"):
        return finish_job(conn, job["id"], "failed",
                          error=f"{channel.get('agent_id')} 没有可用的 ACP 入口："
                                f"{channel.get('probe_error') or channel.get('reason')}",
                          worker=worker)
    allow = im.parse_allow(payload.get("allow"))
    result = im.run_acp(
        channel, prompt=payload.get("prompt", ""), cwd=payload.get("cwd"),
        model=payload.get("model"), timeout=timeout, allow=allow,
        resume_session=payload.get("resume_session"), event_log=payload.get("event_log"),
        conn=conn, require_grant=bool(payload.get("require_grant", True)),
        consume_grant=True,
    )
    im._record_acp_turn(conn, channel, result, session=payload.get("session"))
    if result.get("ok"):
        im._record_acp_caps(conn, channel, result)
        return finish_job(conn, job["id"], "processed", result=result, worker=worker)
    return finish_job(conn, job["id"], "failed", result=result,
                      error=str(result.get("failure_reason") or result.get("detail") or "acp failed"),
                      worker=worker)


def run_job(conn: sqlite3.Connection, job_id: str | None = None, *, worker: str = "acc-job-run",
            lease_seconds: float = 300.0) -> dict | None:
    """领取并执行一个 job。内置 control.send（一次性 headless）与 control.acp（带工具循环）。"""
    if job_id:
        with conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise ValueError(f"Job 不存在：{job_id}")
            d = _decode(row)
            if d["state"] != "queued":
                raise ValueError(f"Job {job_id} 状态为 {d['state']}，只有 queued 可由 job run 直接执行")
            lease = _iso_after(lease_seconds)
            conn.execute(
                "UPDATE jobs SET state='claimed', attempts=attempts+1, lease_owner=?, lease_expires_at=?,"
                " claimed_at=COALESCE(claimed_at, ?), error=NULL WHERE id=?",
                (worker, lease, kernel.now(), job_id),
            )
            kernel.log(conn, "job.claimed", worker, agent_id=d.get("agent_id"), work_id=d.get("work_id"),
                       payload={"job": job_id, "lease_owner": worker, "lease_expires_at": lease,
                                "attempt": int(d["attempts"]) + 1})
        job = get_job(conn, job_id)
    else:
        job = claim_job(conn, worker, lease_seconds=lease_seconds)
    if job is None:
        return None
    if job["kind"] not in SUPPORTED_KINDS:
        return finish_job(conn, job["id"], "failed", error=f"unsupported job kind: {job['kind']}", worker=worker)
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    try:
        if job["kind"] == "control.acp":
            return _run_control_acp_job(conn, job, payload, worker)
        return _run_control_send_job(conn, job, payload, worker)
    except Exception as e:
        return finish_job(conn, job["id"], "failed", error=str(e), worker=worker)


def _print_job(job: dict, fmt: str = "text") -> None:
    if fmt == "json":
        print(json.dumps(job, ensure_ascii=False, indent=2))
        return
    extra = ""
    if job.get("lease_owner"):
        extra = f" · lease={job['lease_owner']}@{job.get('lease_expires_at')}"
    print(f"{job['id']} [{job['state']}] {job.get('kind')} agent={job.get('agent_id') or '-'}"
          f" attempts={job.get('attempts', 0)}/{job.get('max_attempts', 0)}{extra}")
    if job.get("idempotency_key"):
        print(f"  key: {job['idempotency_key']}")
    if job.get("error"):
        print(f"  error: {job['error']}")
    if job.get("result") is not None:
        print("  result: " + json.dumps(job["result"], ensure_ascii=False)[:500])


def cmd_job_submit(args) -> int:
    conn = kernel.connect()
    try:
        payload = args.payload
        if payload and str(payload).startswith("@"):
            from pathlib import Path
            payload = Path(str(payload)[1:]).read_text(encoding="utf-8")
        try:
            job = submit_job(conn, args.agent, args.kind, payload, key=args.key,
                             work_id=args.work, max_attempts=args.max_attempts)
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(job, ensure_ascii=False, indent=2))
        else:
            suffix = "（幂等命中，未重复创建）" if job.get("deduplicated") else ""
            print(f"已提交 {job['id']} [{job['state']}] {job['kind']}{suffix}")
            if job.get("idempotency_key"):
                print(f"  key: {job['idempotency_key']}")
        return 0
    finally:
        conn.close()


def cmd_job_list(args) -> int:
    conn = kernel.connect()
    try:
        jobs = list_jobs(conn, state=args.state, agent_id=args.agent, kind=args.kind, limit=args.limit)
        if args.format == "json":
            print(json.dumps({"jobs": jobs}, ensure_ascii=False, indent=2))
        elif not jobs:
            print("没有匹配的 job。")
        else:
            for j in jobs:
                _print_job(j, "text")
        return 0
    finally:
        conn.close()


def cmd_job_show(args) -> int:
    conn = kernel.connect()
    try:
        job = get_job(conn, args.id)
        if job is None:
            kernel.die(f"Job 不存在：{args.id}")
        _print_job(job, args.format)
        return 0
    finally:
        conn.close()


def cmd_job_claim(args) -> int:
    conn = kernel.connect()
    try:
        try:
            job = claim_job(conn, args.worker, lease_seconds=args.lease, agent_id=args.agent, kind=args.kind)
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps({"job": job}, ensure_ascii=False, indent=2))
        elif job is None:
            print("没有可领取的 job。")
        else:
            _print_job(job, "text")
        return 0
    finally:
        conn.close()


def cmd_job_ack(args) -> int:
    conn = kernel.connect()
    try:
        try:
            result = args.result
            if result and str(result).startswith("@"):
                from pathlib import Path
                result = Path(str(result)[1:]).read_text(encoding="utf-8")
            job = finish_job(conn, args.id, args.state, result=result, error=args.error or "", worker=args.worker)
        except ValueError as e:
            kernel.die(str(e))
        _print_job(job, args.format)
        return 0 if job["state"] == "processed" else 1
    finally:
        conn.close()


def cmd_job_heartbeat(args) -> int:
    conn = kernel.connect()
    try:
        try:
            job = heartbeat_job(conn, args.id, args.worker, args.lease)
        except ValueError as e:
            kernel.die(str(e))
        _print_job(job, args.format)
        return 0
    finally:
        conn.close()


def cmd_job_retry(args) -> int:
    conn = kernel.connect()
    try:
        try:
            job = retry_job(conn, args.id, actor=args.by or "user")
        except ValueError as e:
            kernel.die(str(e))
        _print_job(job, args.format)
        return 0
    finally:
        conn.close()


def cmd_job_cancel(args) -> int:
    conn = kernel.connect()
    try:
        try:
            job = cancel_job(conn, args.id, reason=args.reason or "", actor=args.by or "user")
        except ValueError as e:
            kernel.die(str(e))
        _print_job(job, args.format)
        return 0
    finally:
        conn.close()


def cmd_job_run(args) -> int:
    conn = kernel.connect()
    try:
        try:
            job = run_job(conn, args.id, worker=args.worker, lease_seconds=args.lease)
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps({"job": job}, ensure_ascii=False, indent=2))
        elif job is None:
            print("没有可执行的 job。")
        else:
            _print_job(job, "text")
        return 0 if job is None or job["state"] == "processed" else 1
    finally:
        conn.close()


def add_parser(sub):
    p = sub.add_parser("job", help="v1.19 持久任务队列：幂等提交 + lease 领取 + 回执 ack（control.send 可直接 run）")
    sp = p.add_subparsers(dest="sub", required=True)

    x = sp.add_parser("submit", help="提交一个 job（幂等 key 相同则返回原 job）")
    x.add_argument("--agent", default=None)
    x.add_argument("--kind", default="control.send")
    x.add_argument("--payload", required=True, help="JSON 字符串，或 @文件路径")
    x.add_argument("--key", default=None, help="幂等 key")
    x.add_argument("--work", default=None)
    x.add_argument("--max-attempts", type=int, default=3)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_submit)

    x = sp.add_parser("list", help="列出 job")
    x.add_argument("--state", default=None, choices=list(JOB_STATES))
    x.add_argument("--agent", default=None)
    x.add_argument("--kind", default=None)
    x.add_argument("--limit", type=int, default=50)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_list)

    x = sp.add_parser("show", help="查看单个 job")
    x.add_argument("--id", required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_show)

    x = sp.add_parser("claim", help="原子领取下一个 queued 或租约过期的 job")
    x.add_argument("--worker", required=True)
    x.add_argument("--lease", type=float, default=60.0)
    x.add_argument("--agent", default=None)
    x.add_argument("--kind", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_claim)

    x = sp.add_parser("ack", help="结束一个已 claim 的 job（processed / failed）")
    x.add_argument("--id", required=True)
    x.add_argument("--state", default="processed", choices=list(FINISH_STATES))
    x.add_argument("--result", default=None, help="JSON 字符串或 @文件")
    x.add_argument("--error", default="")
    x.add_argument("--worker", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_ack)

    x = sp.add_parser("heartbeat", help="续租一个已 claim 的 job")
    x.add_argument("--id", required=True)
    x.add_argument("--worker", required=True)
    x.add_argument("--lease", type=float, default=60.0)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_heartbeat)

    x = sp.add_parser("retry", help="把 failed/claimed/cancelled 的 job 重置为 queued")
    x.add_argument("--id", required=True)
    x.add_argument("--by", default="user")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_retry)

    x = sp.add_parser("cancel", help="取消未完成的 job")
    x.add_argument("--id", required=True)
    x.add_argument("--reason", default="")
    x.add_argument("--by", default="user")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_cancel)

    x = sp.add_parser("run", help="直接执行 queued 的 control.send / control.acp job；省略 ID 则领取下一个")
    x.add_argument("id", nargs="?", default=None)
    x.add_argument("--worker", default="acc-job-run")
    x.add_argument("--lease", type=float, default=300.0)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_job_run)
    return p