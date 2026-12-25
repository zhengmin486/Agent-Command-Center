#!/usr/bin/env python3
"""ACC v0.13/v0.14 受控接管执行（审批门 + 新接手 Attempt + 交付 draft 交接包）。

设计边界：
- `takeover request` 只创建 pending 审批，不改变 Work/Attempt/Handoff 状态；
  `--with-continue` 会额外创建一条 pending 的 `takeover.continue` 接续派发审批（v1.6）。
- `takeover apply` 必须拿到已批准、未过期、未消费且绑定同一交接包内容的审批；
  校验通过后才创建（或复用目标 Agent 的）running Attempt，并把 draft 交接包
  投递为 delivered，同时一次性消费审批；`--continue-approval` 会在交付后立即派发接续。
- v0.14 `request_takeover` 可由观察层 `observe --auto-handoff --request-approval`
  复用：同一交接包内容只自动发起一次审批；用户拒绝/过期后不自动重试。
- v1.6 `sweep_approved` 交付后默认调用 `acc_continue.sweep_continuations`：只在目标
  Agent 有已验证 send_message 通道或用户配置了 wake_command 时真正派发，否则记录
  manual/blocked 并回写回执；不修改外部产品数据源。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import acc as kernel
from acc_contracts import ApprovalStatus, resolve_prior_approval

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


def _approval_result(row, outcome: str, extra: dict | None = None) -> dict:
    out = {
        "outcome": outcome,
        "approval_id": row["id"],
        "approval_status": row["status"],
        "handoff": row["payload"] and json.loads(row["payload"]).get("handoff", ""),
        "work": row["work_id"],
        "to_agent": row["agent_id"],
        "fingerprint": row["fingerprint"],
        "expires_at": row["expires_at"],
        "consumed_at": row["consumed_at"],
        "events_emitted": 0,
    }
    if extra:
        out.update(extra)
    return out


def request_takeover(conn, handoff_id: str, *, risk: str = "medium", ttl_minutes: int = DEFAULT_TTL_MINUTES,
                     note: str = "", requested_by: str = "acc", actor: str = "acc",
                     source: str = "cli", auto: bool = False) -> dict:
    """为 draft 交接包创建/复用 pending 审批；校验失败抛 ValueError（不退出进程）。

    auto=True 供观察层使用：同一 scope+payload（即同一交接包内容哈希）只自动请求一次；
    已有 pending/approved 则复用，已有 rejected/expired 则跳过，避免自动轮询反复打扰用户。
    """
    h = kernel.get_row(conn, "handoffs", handoff_id, "Handoff")
    if h["status"] != "draft":
        raise ValueError(f"Handoff {h['id']} 状态为 {h['status']}，只有 draft 才能发起接管审批。")
    w = kernel.get_row(conn, "work_items", h["work_id"], "工作项")
    if w["status"] != "blocked":
        raise ValueError(f"工作项 {w['id']} 状态为 {w['status']}，只有 blocked 才能发起接管审批。")
    ag = kernel.get_row(conn, "agents", h["to_agent"], "目标 Agent")
    if ag["quota_state"] in kernel.UNAVAILABLE_QUOTA:
        raise ValueError(f"目标 Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不能接管；"
                         "请先更新配额状态或等待重置。")
    if ttl_minutes <= 0:
        raise ValueError("--ttl-minutes 必须大于 0。")
    if risk not in RISK_LEVELS:
        raise ValueError(f"未知风险级别 {risk}；可选：{', '.join(RISK_LEVELS)}")
    payload = _approval_payload(h)
    payload_text = kernel.canonical_payload(payload)
    scope = _scope(h)
    if auto:
        latest = conn.execute(
            "SELECT * FROM approvals WHERE action=? AND scope=? AND payload=? ORDER BY id DESC LIMIT 1",
            (ACTION, scope, payload_text),
        ).fetchone()
        if latest is not None:
            raw_status = latest["status"]
            try:
                contract_status = ApprovalStatus(raw_status)
            except ValueError:
                contract_status = ApprovalStatus.DENIED
            now_utc = datetime.now(timezone.utc)
            is_expired = kernel._approval_expired(latest)
            exp_utc = (now_utc - timedelta(seconds=1)) if is_expired else (now_utc + timedelta(seconds=1))
            prior_action = resolve_prior_approval(contract_status, expires_at=exp_utc, now=now_utc)
            if prior_action == "skip_expired":
                # 未决定的审批已过期：不自动重试（等待用户/人工重新发起）。
                return _approval_result(latest, "skipped", {"reason": "prior_expired"})
            if prior_action == "request_new":
                # 用户批准后未在有效期内执行：已批准审批已失效，不能复用“死审批”，
                # 允许继续走下面流程重新发起一次 pending 审批（不自动批准）。
                latest = None
            elif prior_action == "reuse":
                return _approval_result(latest, "reused")
            else:
                return _approval_result(latest, "skipped", {"reason": f"prior_{raw_status}"})
    existing = conn.execute(
        "SELECT * FROM approvals WHERE work_id=? AND agent_id=? AND action=? AND scope=?"
        " AND payload=? AND status='pending' ORDER BY id",
        (h["work_id"], h["to_agent"], ACTION, scope, payload_text),
    ).fetchone()
    if existing is not None:
        return _approval_result(existing, "reused")
    expires_at = _expires_at(ttl_minutes)
    fp = kernel.approval_fingerprint(h["work_id"], None, h["to_agent"], ACTION,
                                     scope, risk, expires_at, payload_text)
    apid = kernel.next_id(conn, "approvals", "AP")
    ts = kernel.now()
    conn.execute(
        "INSERT INTO approvals(id, work_id, attempt_id, agent_id, action, scope, payload, risk,"
        " fingerprint, status, expires_at, note, requested_by, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (apid, h["work_id"], None, h["to_agent"], ACTION, scope, payload_text, risk,
         fp, "pending", expires_at, note, requested_by, ts),
    )
    kernel.log(conn, "approval.requested", actor, work_id=h["work_id"], agent_id=h["to_agent"],
               payload={"approval": apid, "action": ACTION, "scope": scope, "risk": risk,
                        "fingerprint": fp, "expires_at": expires_at, "note": note,
                        "payload": payload, "source": source, "requested_by": requested_by})
    kernel.log(conn, "takeover.requested", actor, work_id=h["work_id"], agent_id=h["to_agent"],
               payload={"approval": apid, "handoff": h["id"], "from_attempt": h["from_attempt"],
                        "to_agent": h["to_agent"], "fingerprint": fp, "source": source})
    conn.commit()
    return {
        "outcome": "created", "approval_id": apid, "approval_status": "pending",
        "handoff": h["id"], "work": h["work_id"], "to_agent": h["to_agent"],
        "fingerprint": fp, "expires_at": expires_at, "consumed_at": None, "events_emitted": 2,
    }


def cmd_takeover_request(args):
    conn = kernel.connect()
    try:
        kernel.expire_approvals(conn)
        conn.commit()
        try:
            r = request_takeover(conn, args.handoff, risk=args.risk, ttl_minutes=args.ttl_minutes,
                                 note=args.note, requested_by="acc", actor="acc", source="cli", auto=False)
        except ValueError as e:
            kernel.die(str(e))
        if r["outcome"] == "created":
            print(f"已提交接管审批 {r['approval_id']}：handoff={r['handoff']} → 目标 Agent {r['to_agent']}"
                  f"（[{args.risk}] {ACTION}）")
            print(f"  work={r['work']}；fingerprint={r['fingerprint']}；状态=pending；过期时间={r['expires_at']}")
            print(f"  用户回复：acc approval ask --id {r['approval_id']} 后，由用户明确回复「批准」或「拒绝」，"
                  f"再运行 acc approval reply --id {r['approval_id']} --reply <原话> --fingerprint {r['fingerprint']}")
            print(f"  批准后执行：acc takeover apply --handoff {r['handoff']} --approval {r['approval_id']}")
        else:
            print(f"接管审批已存在：{r['approval_id']}（handoff={r['handoff']}，目标={r['to_agent']}，"
                  f"状态={r['approval_status']}）")
            print(f"  fingerprint={r['fingerprint']}；过期时间={r['expires_at']}")
        if getattr(args, "with_continue", False):
            import acc_continue
            try:
                c = acc_continue.create_continuation(
                    conn, args.handoff, risk=args.risk,
                    ttl_minutes=getattr(args, "continue_ttl_minutes", None) or args.ttl_minutes,
                    note=args.note, requested_by="acc", actor="acc", source="cli", auto=False,
                )
            except ValueError as e:
                print(f"  续接派发计划未创建：{e}")
            else:
                if c["outcome"] == "created":
                    print(f"  已同时创建接续派发审批 {c['approval_id']}（[pending] {acc_continue.ACTION}，"
                          f"mode={c['mode']}，计划={c['continuation_id']}）")
                    print(f"    fingerprint={c['fingerprint']}；过期时间={c['expires_at']}")
                    print(f"    同样用 acc approval ask/reply 批准；批准后：acc takeover apply --handoff "
                          f"{r['handoff']} --approval {r['approval_id']} --continue-approval {c['approval_id']}")
                elif c["outcome"] == "manual_required":
                    print(f"  已登记续接计划 {c['continuation_id']}，但目标 Agent 无自动派发通道：{c['gate']}")
                else:
                    print(f"  续接计划已存在：{c.get('continuation_id', '-')}（状态={c.get('status', '-')}）")
    finally:
        conn.close()


def _row_or_error(conn, table: str, key: str, what: str):
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError(f"{what} 不存在：{key}")
    return row


def apply_takeover(conn, handoff_id: str, approval_id: str, session_id: str | None = None) -> dict:
    """执行已批准的接管（可被 CLI 与值守守护复用）。

    校验失败抛 ValueError 且回滚本事务；成功提交并返回结构化结果。
    只接受用户已批准的审批，不会替用户做审批决定。
    """
    try:
        h = _row_or_error(conn, "handoffs", handoff_id, "Handoff")
        if h["status"] != "draft":
            raise ValueError(f"Handoff {h['id']} 状态为 {h['status']}，只有 draft 才能执行接管。")
        w = _row_or_error(conn, "work_items", h["work_id"], "工作项")
        if w["status"] != "blocked":
            raise ValueError(f"工作项 {w['id']} 状态为 {w['status']}，只有 blocked 才能执行接管。")
        ap = _row_or_error(conn, "approvals", approval_id, "Approval")
        if ap["action"] != ACTION:
            raise ValueError(f"审批 {ap['id']} 的 action 是 {ap['action']}，不是 {ACTION}。")
        if ap["status"] != "approved":
            raise ValueError(f"审批 {ap['id']} 状态为 {ap['status']}，需要 approved 才能执行接管。")
        if kernel._approval_expired(ap):
            raise ValueError(f"审批 {ap['id']} 已过期，不能用于接管。")
        if ap["consumed_at"]:
            raise ValueError(f"审批 {ap['id']} 已在 {ap['consumed_at']} 被 {ap['consumed_by'] or '其他操作'} 使用；"
                             "批准是一次性的，请重新申请。")
        if ap["work_id"] != h["work_id"]:
            raise ValueError(f"审批 {ap['id']} 属于工作项 {ap['work_id']}，与交接包工作项 {h['work_id']} 不一致。")
        if ap["agent_id"] != h["to_agent"]:
            raise ValueError(f"审批 {ap['id']} 的目标 Agent 是 {ap['agent_id']}，与交接包目标 {h['to_agent']} 不一致。")
        if ap["scope"] != _scope(h):
            raise ValueError(f"审批 {ap['id']} 的 scope 与交接包 {h['id']} 不匹配。")
        expected_payload = _approval_payload(h)
        if kernel.canonical_payload(ap["payload"] or {}) != kernel.canonical_payload(expected_payload):
            raise ValueError(f"交接包 {h['id']} 的内容在审批后发生变化，审批 {ap['id']} 已失配；请重新发起接管审批。")
        recomputed = kernel.approval_fingerprint(
            ap["work_id"], ap["attempt_id"], ap["agent_id"], ap["action"], ap["scope"],
            ap["risk"], ap["expires_at"], ap["payload"],
        )
        if recomputed != ap["fingerprint"]:
            raise ValueError(f"审批 {ap['id']} 指纹校验失败（fields={recomputed}，stored={ap['fingerprint']}）。")

        ag = _row_or_error(conn, "agents", h["to_agent"], "目标 Agent")
        if ag["quota_state"] in kernel.UNAVAILABLE_QUOTA:
            raise ValueError(f"目标 Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不能执行接管。")

        # 先原子占住审批，再创建/复用 Attempt；后续任一步失败都会整体回滚。
        claim_ts = kernel.now()
        claim_by = f"takeover:{h['id']}:claim"
        claimed = conn.execute(
            "UPDATE approvals SET consumed_at=?, consumed_by=?"
            " WHERE id=? AND status='approved' AND consumed_at IS NULL",
            (claim_ts, claim_by, ap["id"]),
        )
        if claimed.rowcount != 1:
            raise ValueError(f"审批 {ap['id']} 已被并发消费，不能重复执行接管。")

        running = conn.execute(
            "SELECT * FROM attempts WHERE work_id=? AND status='running' ORDER BY id", (w["id"],)
        ).fetchall()
        created = False
        if running:
            if len(running) > 1:
                raise ValueError(f"工作项 {w['id']} 存在多个 running Attempt："
                                 f"{', '.join(r['id'] for r in running)}，请先人工处理，不能自动接管。")
            attempt = running[0]
            if attempt["agent_id"] != h["to_agent"]:
                raise ValueError(f"工作项 {w['id']} 已有其他 Agent {attempt['agent_id']} 的 running Attempt "
                                 f"{attempt['id']}，与接管目标 {h['to_agent']} 不一致。")
            attempt_id = attempt["id"]
            sid = attempt["session_id"]
            fence = attempt["fence"]
        else:
            if session_id:
                s = _row_or_error(conn, "sessions", session_id, "Session")
                if s["agent_id"] != h["to_agent"]:
                    raise ValueError(f"Session {s['id']} 属于 {s['agent_id']}，不是接管目标 {h['to_agent']}。")
                if s["status"] != "active":
                    raise ValueError(f"Session {s['id']} 状态为 {s['status']}，不是 active。")
            else:
                s = conn.execute(
                    "SELECT * FROM sessions WHERE agent_id=? AND status='active'"
                    " ORDER BY created_at DESC, rowid DESC LIMIT 1", (h["to_agent"],)
                ).fetchone()
                if s is None:
                    raise ValueError(f"目标 Agent {h['to_agent']} 没有 active Session；"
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
            conn.execute("UPDATE work_items SET status='in_progress', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (ts, w["id"]))
            kernel.log(conn, "attempt.started", h["to_agent"], work_id=w["id"], attempt_id=aid,
                       agent_id=h["to_agent"],
                       payload={"session": s["id"], "attempt_no": n, "fence": n,
                                "via": "takeover.apply", "handoff": h["id"], "approval": ap["id"]})
            attempt_id, sid, fence, created = aid, s["id"], n, True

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
        conn.commit()
        return {
            "outcome": "applied", "handoff": h["id"], "work": w["id"], "approval_id": ap["id"],
            "to_agent": h["to_agent"], "to_attempt": attempt_id, "session": sid,
            "created_attempt": created, "fence": fence,
            "has_wake_command": bool(ag["wake_command"]),
        }
    except Exception:
        conn.rollback()
        raise


def sweep_approved(conn, *, work_id: str | None = None, handoff_id: str | None = None,
                   session_id: str | None = None, dispatch_continuations: bool = True,
                   continue_timeout: float = 300.0, continue_cwd: str | None = None) -> dict:
    """批量执行已由用户批准的接管审批（一次清扫，幂等），随后派发已批准的接续。

    - 只处理 status='approved' 且未被消费的 takeover.execute 审批；绝不创建或修改审批决定。
    - 单条失败只记入 skipped，不影响其他接管；过期/失配审批不会被消费。
    - v1.6：交付完成后调用 acc_continue.sweep_continuations（只处理已批准的
      takeover.continue；没有接续审批时为空操作）。
    """
    expired = kernel.expire_approvals(conn)
    conn.commit()
    rows = conn.execute(
        "SELECT * FROM approvals WHERE action=? AND status='approved' AND consumed_at IS NULL ORDER BY id",
        (ACTION,),
    ).fetchall()
    result = {"outcome": "swept", "expired_pending": int(expired or 0), "considered": 0,
              "applied": 0, "skipped": 0, "details": []}
    for ap in rows:
        try:
            payload = json.loads(ap["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        hid = payload.get("handoff", "")
        if work_id and ap["work_id"] != work_id:
            continue
        if handoff_id and hid != handoff_id:
            continue
        result["considered"] += 1
        try:
            r = apply_takeover(conn, hid, ap["id"], session_id=session_id)
            result["applied"] += 1
            result["details"].append(r)
        except (ValueError, json.JSONDecodeError) as exc:
            conn.rollback()
            result["skipped"] += 1
            result["details"].append({"outcome": "skipped", "approval_id": ap["id"],
                                      "handoff": hid, "work": ap["work_id"],
                                      "to_agent": ap["agent_id"], "reason": str(exc)})
        except Exception as exc:  # 单条数据库/状态异常不拖垮长期值守循环
            conn.rollback()
            result["skipped"] += 1
            result["details"].append({"outcome": "skipped", "approval_id": ap["id"],
                                      "handoff": hid, "work": ap["work_id"],
                                      "to_agent": ap["agent_id"],
                                      "reason": f"{type(exc).__name__}: {exc}"})
    if dispatch_continuations:
        import acc_continue
        result["continuations"] = acc_continue.sweep_continuations(
            conn, work_id=work_id, handoff_id=handoff_id, session_id=session_id,
            timeout=continue_timeout, cwd=continue_cwd,
        )
    return result


def _print_continuation_result(d) -> None:
    if d is None:
        return
    if d["outcome"] == "dispatched":
        extra = f"gate={d['gate']}" if d.get("gate") else f"failure={d.get('failure_reason') or '-'}"
        print(f"续接已派发 {d['continuation_id']} → {d['to_agent']} / {d['attempt']}："
              f"[{d['status']}]（{d['mode']}，{extra}）")
        if d.get("output"):
            print(f"  回执输出：{d['output'][:300]}")
        if d.get("action_required") == "manual_bridge":
            print(f"  需要人工桥接：acc resume --work {d['work']}，并由 {d['to_agent']} 执行 acc handoff ack。")
    else:
        print(f"续接派发未完成：{d.get('reason') or d.get('outcome')}")


def cmd_takeover_apply(args):
    conn = kernel.connect()
    try:
        kernel.expire_approvals(conn)
        conn.commit()
        try:
            r = apply_takeover(conn, args.handoff, args.approval, session_id=args.session)
        except ValueError as e:
            kernel.die(str(e))
        print(f"接管已执行：交接包 {r['handoff']} → {r['to_agent']} / {r['to_attempt']}（session={r['session']}，"
              f"{'新建 Attempt' if r['created_attempt'] else '复用 running Attempt'}），状态 delivered；"
              f"审批 {r['approval_id']} 已消费。")
        print(f"  下一步（接手方）：acc resume --work {r['work']}；{r['to_agent']} 确认接手："
              f"acc handoff ack --id {r['handoff']} --attempt {r['to_attempt']} --fence {r['fence']} "
              f"--note \"...\"")
        continue_approval = getattr(args, "continue_approval", None)
        if continue_approval:
            import acc_continue
            ct = conn.execute(
                "SELECT * FROM continuations WHERE approval_id=? ORDER BY id DESC LIMIT 1",
                (continue_approval,),
            ).fetchone()
            if ct is None:
                print(f"  续接派发失败：审批 {continue_approval} 没有对应的续接计划，请先 acc continue request --handoff {r['handoff']}。")
            else:
                try:
                    d = acc_continue.dispatch_continuation(
                        conn, ct["id"], timeout=getattr(args, "continue_timeout", 300.0),
                        cwd=getattr(args, "continue_cwd", None),
                    )
                except ValueError as exc:
                    conn.rollback()
                    print(f"  续接派发失败：{exc}")
                else:
                    _print_continuation_result(d)
        else:
            ct = conn.execute(
                "SELECT * FROM continuations WHERE handoff_id=? ORDER BY id DESC LIMIT 1", (r["handoff"],)
            ).fetchone()
            if ct is not None:
                print(f"  续接计划 {ct['id']}：mode={ct['mode']}，status={ct['status']}，"
                      f"approval={ct['approval_id'] or '-'}；批准后执行：acc continue sweep --handoff {r['handoff']}")
            else:
                print(f"  如需自动续接：acc continue request --handoff {r['handoff']}（会按能力选择控制通道/wake_command，"
                      "都没有则提示人工桥接）。")
        if r["has_wake_command"]:
            print(f"  也可使用手动唤醒：acc wake --agent {r['to_agent']} --work {r['work']} "
                  f"--approval <wake-AP> --execute。")
    finally:
        conn.close()


def cmd_takeover_sweep(args):
    conn = kernel.connect()
    dispatch_continue = getattr(args, "dispatch_continuations", True)
    try:
        r = sweep_approved(conn, work_id=args.work, handoff_id=args.handoff, session_id=args.session,
                           dispatch_continuations=dispatch_continue,
                           continue_timeout=getattr(args, "continue_timeout", 300.0),
                           continue_cwd=getattr(args, "continue_cwd", None))
        if args.format == "json":
            print(json.dumps(r, ensure_ascii=False, indent=2))
            return
        print(f"接管清扫完成：检查已批准审批 {r['considered']} 个，执行 {r['applied']} 个，跳过 {r['skipped']} 个；"
              f"顺带过期 pending 审批 {r['expired_pending']} 个。")
        for d in r["details"]:
            if d["outcome"] == "applied":
                print(f"  [applied] {d['approval_id']} → {d['handoff']} / {d['to_agent']} / {d['to_attempt']}"
                      f"（{'新建 Attempt' if d['created_attempt'] else '复用 running Attempt'}）")
            else:
                print(f"  [skipped] {d.get('approval_id')} / {d.get('handoff')}：{d.get('reason')}")
        c = r.get("continuations")
        if c and (c["considered"] or c["dispatched"] or c["skipped"]):
            print(f"续接清扫：检查已批准续接审批 {c['considered']} 个，派发 {c['dispatched']} 个"
                  f"（成功 {c['succeeded']}，门禁阻塞 {c['blocked']}，失败 {c['failed']}），跳过 {c['skipped']} 个。")
            for d in c["details"]:
                _print_continuation_result(d)
    finally:
        conn.close()
