#!/usr/bin/env python3
"""ACC 宿主 Agent 真实 token/额度用量采集基础（host_usage）。

设计目标（对应独立审查 P1-5）：
- 统一记录宿主 Agent（WorkBuddy 双版 / ZCode / 千问 / 豆包 / TRAE 等）的 token、额度与成本；
- 与独立 API 层的 `model_calls` 分开：宿主用量来自各宿主本地库/CLI/人工/控制通道；
- **未知就是未知**：无法采集的字段存 NULL、无记录的 Agent 在汇总中标 `unknown`，
  绝不用 0 冒充，成本排序不得把 unknown 当作 0；
- 每条记录带 source/adapter/confidence/evidence，便于判断数据可信度与来源；
- `dedupe_key` 支持幂等采集（重复扫描同一用量不会重复累计）。

本模块只提供表写入、查询与汇总；具体宿主适配器（例如 ZCode app-server 的
`session/usage`）后续可复用 `record_usage()` 接入。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import acc as kernel

CONFIDENCE_LEVELS = ("verified", "reported", "estimated", "unknown")


def _normalize_ts(ts: str | None) -> str:
    if not ts:
        return kernel.now()
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"时间格式无效：{ts}（请用 ISO 8601）")
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_nonneg_int(value, name: str):
    if value is None or value == "":
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是非负整数：{value!r}")
    if n < 0:
        raise ValueError(f"{name} 不能为负数：{n}")
    return n


def _as_nonneg_float(value, name: str):
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是非负数：{value!r}")
    if n < 0:
        raise ValueError(f"{name} 不能为负数：{n}")
    return round(n, 6)


def _normalize_evidence(evidence) -> str | None:
    if evidence is None or evidence == "":
        return None
    if isinstance(evidence, str):
        try:
            json.loads(evidence)
            return evidence
        except ValueError:
            return json.dumps({"raw": evidence}, ensure_ascii=False)
    return json.dumps(evidence, ensure_ascii=False)


def record_usage(conn, *, agent_id: str, source: str, adapter: str = "", host: str = "",
                 model: str = "", prompt_tokens=None, completion_tokens=None, total_tokens=None,
                 cost_amount=None, currency: str = "CNY", cost_is_estimate: bool = False,
                 confidence: str = "unknown", work_id: str | None = None,
                 attempt_id: str | None = None, session_id: str | None = None,
                 ts: str | None = None, evidence=None, note: str = "",
                 dedupe_key: str | None = None) -> dict:
    """记录一条宿主用量；dedupe_key 重复时：数值未变返回 existing，累计值变化则更新同一行（updated）。"""
    agent_id = (agent_id or "").strip()
    source = (source or "").strip()
    if not agent_id:
        raise ValueError("--agent 必填。")
    if not source:
        raise ValueError("--source 必填（例如 zcode.session_usage / manual / agent_reported）。")
    ag = conn.execute("SELECT id FROM agents WHERE id=?", (agent_id,)).fetchone()
    if ag is None:
        raise ValueError(f"Agent 不存在：{agent_id}（先运行 acc agent add --id {agent_id} ...）")
    confidence = (confidence or "unknown").strip().lower()
    if confidence not in CONFIDENCE_LEVELS:
        raise ValueError(f"confidence 只能是：{', '.join(CONFIDENCE_LEVELS)}")
    prompt_tokens = _as_nonneg_int(prompt_tokens, "prompt_tokens")
    completion_tokens = _as_nonneg_int(completion_tokens, "completion_tokens")
    total_tokens = _as_nonneg_int(total_tokens, "total_tokens")
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens
    cost_amount = _as_nonneg_float(cost_amount, "cost_amount")
    currency = (currency or "CNY").strip().upper() or "CNY"
    ts_provided = bool(ts)
    ts_norm = _normalize_ts(ts)
    dedupe_key = (dedupe_key or "").strip() or None
    ev = _normalize_evidence(evidence)
    new_values = {
        "ts": ts_norm, "agent_id": agent_id, "work_id": work_id, "attempt_id": attempt_id,
        "session_id": session_id, "host": host or "", "adapter": adapter or "",
        "source": source, "model": model or "", "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens, "total_tokens": total_tokens,
        "cost_amount": cost_amount, "currency": currency,
        "cost_is_estimate": 1 if cost_is_estimate else 0, "confidence": confidence,
        "evidence": ev, "note": note or "",
    }
    if dedupe_key:
        existing = conn.execute("SELECT * FROM host_usage WHERE dedupe_key=?", (dedupe_key,)).fetchone()
        if existing is not None:
            old = dict(existing)
            compare_keys = [k for k in new_values if k != "ts" or ts_provided]
            if all(old.get(k) == new_values[k] for k in compare_keys):
                return {"outcome": "existing", "row": old}
            update_ts = ts_norm if ts_provided else old.get("ts") or ts_norm
            conn.execute(
                "UPDATE host_usage SET ts=?, agent_id=?, work_id=?, attempt_id=?, session_id=?, host=?,"
                " adapter=?, source=?, model=?, prompt_tokens=?, completion_tokens=?, total_tokens=?,"
                " cost_amount=?, currency=?, cost_is_estimate=?, confidence=?, evidence=?, note=?"
                " WHERE id=?",
                (update_ts, agent_id, work_id, attempt_id, session_id, host or "", adapter or "",
                 source, model or "", prompt_tokens, completion_tokens, total_tokens, cost_amount,
                 currency, 1 if cost_is_estimate else 0, confidence, ev, note or "", old["id"]),
            )
            kernel.log(conn, "host_usage.updated", "acc", work_id=work_id, attempt_id=attempt_id,
                       agent_id=agent_id,
                       payload={"usage": old["id"], "source": source, "adapter": adapter or "",
                                "confidence": confidence, "total_tokens": total_tokens,
                                "previous_total_tokens": old.get("total_tokens"),
                                "cost_amount": cost_amount, "currency": currency,
                                "dedupe_key": dedupe_key})
            conn.commit()
            row = conn.execute("SELECT * FROM host_usage WHERE id=?", (old["id"],)).fetchone()
            return {"outcome": "updated", "row": dict(row)}
    hid = kernel.next_id(conn, "host_usage", "HU")
    conn.execute(
        "INSERT INTO host_usage(id, ts, agent_id, work_id, attempt_id, session_id, host, adapter,"
        " source, model, prompt_tokens, completion_tokens, total_tokens, cost_amount, currency,"
        " cost_is_estimate, confidence, evidence, note, dedupe_key, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (hid, ts_norm, agent_id, work_id, attempt_id, session_id, host or "", adapter or "",
         source, model or "", prompt_tokens, completion_tokens, total_tokens, cost_amount,
         currency, 1 if cost_is_estimate else 0, confidence, ev, note or "", dedupe_key,
         kernel.now()),
    )
    kernel.log(conn, "host_usage.recorded", "acc", work_id=work_id, attempt_id=attempt_id,
               agent_id=agent_id,
               payload={"usage": hid, "source": source, "adapter": adapter or "", "model": model or "",
                        "confidence": confidence, "total_tokens": total_tokens,
                        "cost_amount": cost_amount, "currency": currency,
                        "cost_is_estimate": bool(cost_is_estimate),
                        "dedupe_key": dedupe_key})
    conn.commit()
    row = conn.execute("SELECT * FROM host_usage WHERE id=?", (hid,)).fetchone()
    return {"outcome": "created", "row": dict(row)}


def summarize(conn, *, agent_id: str | None = None) -> dict:
    """按 Agent 汇总宿主用量；未知值返回 null，不按 0 计算。"""
    agent_rows = conn.execute("SELECT id FROM agents ORDER BY id").fetchall()
    all_agent_ids = [r["id"] for r in agent_rows]
    if agent_id:
        if agent_id not in all_agent_ids:
            raise ValueError(f"Agent 不存在：{agent_id}")
        target_ids = [agent_id]
    else:
        target_ids = all_agent_ids
    rows = conn.execute("SELECT * FROM host_usage ORDER BY agent_id, ts, id").fetchall()
    by_agent: dict[str, list[dict]] = {}
    for r in rows:
        by_agent.setdefault(r["agent_id"], []).append(dict(r))

    agents_out = []
    unknown_agents = []
    for aid in target_ids:
        items = by_agent.get(aid, [])
        if not items:
            unknown_agents.append({"agent_id": aid, "status": "unknown", "reason": "no_host_usage_rows"})
            continue
        token_vals = [x["total_tokens"] for x in items if x["total_tokens"] is not None]
        cost_vals = [x["cost_amount"] for x in items if x["cost_amount"] is not None]
        confs = sorted({(x["confidence"] or "unknown") for x in items})
        if not token_vals and not cost_vals:
            status = "unknown"
        elif len(token_vals) < len(items) or len(cost_vals) < len(items):
            status = "partial"
        else:
            status = "known"
        currencies = sorted({x["currency"] for x in items if x["currency"]})
        agents_out.append({
            "agent_id": aid,
            "status": status,
            "rows": len(items),
            "tokens": sum(token_vals) if token_vals else None,
            "cost": round(sum(cost_vals), 6) if cost_vals else None,
            "currency": currencies[0] if len(currencies) == 1 else ("mixed:" + ",".join(currencies) if currencies else None),
            "confidence": confs,
            "sources": sorted({x["source"] for x in items if x["source"]}),
            "adapters": sorted({x["adapter"] for x in items if x["adapter"]}),
            "cost_is_estimate": any(bool(x["cost_is_estimate"]) for x in items),
            "last_ts": max((x["ts"] for x in items), default=None),
        })
    known_token_agents = [a for a in agents_out if a["tokens"] is not None]
    known_cost_agents = [a for a in agents_out if a["cost"] is not None]
    tokens_total = sum(a["tokens"] for a in known_token_agents) if known_token_agents else None
    cost_total = round(sum(a["cost"] for a in known_cost_agents), 6) if known_cost_agents else None
    all_known_tokens = bool(agents_out) and len(known_token_agents) == len(agents_out) and not unknown_agents
    all_known_cost = bool(agents_out) and len(known_cost_agents) == len(agents_out) and not unknown_agents
    return {
        "version": kernel.ACC_VERSION,
        "generated_at": kernel.now(),
        "agents": agents_out,
        "unknown_agents": unknown_agents,
        "totals": {
            "agents_with_usage": len(agents_out),
            "agents_unknown": len(unknown_agents),
            "tokens": tokens_total,
            "cost": cost_total,
            "tokens_complete": all_known_tokens,
            "cost_complete": all_known_cost,
            "note": "tokens/cost 为 null 表示 unknown，不是 0；比较与成本排序不得把 unknown 当作 0。",
        },
    }


def _format_num(value, unknown: str = "unknown") -> str:
    if value is None:
        return unknown
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


def cmd_usage_record(args):
    conn = kernel.connect()
    try:
        try:
            result = record_usage(
                conn, agent_id=args.agent, source=args.source, adapter=args.adapter or "",
                host=args.host or "", model=args.model or "",
                prompt_tokens=args.prompt_tokens, completion_tokens=args.completion_tokens,
                total_tokens=args.total_tokens, cost_amount=args.cost, currency=args.currency,
                cost_is_estimate=bool(args.cost_is_estimate), confidence=args.confidence,
                work_id=args.work, attempt_id=args.attempt, session_id=args.session,
                ts=args.ts, evidence=args.evidence, note=args.note or "", dedupe_key=args.dedupe_key,
            )
        except ValueError as e:
            kernel.die(str(e))
        row = result["row"]
        if args.format == "json":
            print(json.dumps({"outcome": result["outcome"], "usage": row}, ensure_ascii=False, indent=2))
            return
        prefix = "已存在（幂等跳过）" if result["outcome"] == "existing" else "已记录"
        print(f"{prefix}宿主用量 {row['id']}：agent={row['agent_id']} source={row['source']} "
              f"tokens={_format_num(row['total_tokens'])} cost={_format_num(row['cost_amount'])} "
              f"{row['currency'] or ''} confidence={row['confidence']}")
    finally:
        conn.close()


def cmd_usage_list(args):
    conn = kernel.connect()
    try:
        sql = "SELECT * FROM host_usage"
        where, params = [], []
        if args.agent:
            where.append("agent_id=?")
            params.append(args.agent)
        if args.work:
            where.append("work_id=?")
            params.append(args.work)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(max(1, int(args.limit)))
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
        if args.format == "json":
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return
        if not rows:
            print("没有宿主用量记录。")
            return
        kernel.print_table(
            [[r["id"], r["ts"], r["agent_id"], r["source"], r["model"] or "-",
              _format_num(r["total_tokens"]), _format_num(r["cost_amount"]),
              r["currency"] or "-", r["confidence"], r["work_id"] or "-"]
             for r in rows],
            ["id", "ts", "agent", "source", "model", "tokens", "cost", "currency", "confidence", "work"],
        )
    finally:
        conn.close()


def cmd_usage_summary(args):
    conn = kernel.connect()
    try:
        try:
            summary = summarize(conn, agent_id=args.agent)
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return
        print(f"ACC v{kernel.ACC_VERSION} 宿主用量汇总（unknown 不按 0 计）")
        if summary["agents"]:
            kernel.print_table(
                [[a["agent_id"], a["status"], a["rows"], _format_num(a["tokens"]),
                  _format_num(a["cost"]), a["currency"] or "-", ",".join(a["confidence"]),
                  ",".join(a["sources"])]
                 for a in summary["agents"]],
                ["agent", "status", "rows", "tokens", "cost", "currency", "confidence", "sources"],
            )
        if summary["unknown_agents"]:
            print("  无用量记录（unknown）：" + "、".join(u["agent_id"] for u in summary["unknown_agents"]))
        t = summary["totals"]
        print(f"  合计：agents_with_usage={t['agents_with_usage']} agents_unknown={t['agents_unknown']} "
              f"tokens={_format_num(t['tokens'])}（完整={t['tokens_complete']}） "
              f"cost={_format_num(t['cost'])}（完整={t['cost_complete']}）")
    finally:
        conn.close()


def cmd_usage_sync(args):
    """从宿主本地协议服务同步真实用量（当前支持 zcode app-server session/usage）。"""
    agent_id = (args.agent or "").strip()
    if agent_id != "zcode":
        kernel.die(f"当前仅支持 --agent zcode（ZCode app-server session/usage）；收到：{agent_id or '（空）'}")
    control = kernel._import_v06("acc_control")
    conn = kernel.connect()
    try:
        channel = control.resolve_channel("zcode", install_dir=args.install_dir, conn=conn, probe=True)
        try:
            summary = control.sync_zcode_usage(conn, channel, max_sessions=args.max_sessions,
                                               timeout=args.timeout)
        except (ValueError, control.AppServerError) as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return
        print(f"ZCode 用量同步完成：sessions={summary['sessions']} created={summary['created']} "
              f"updated={summary['updated']} unchanged={summary['unchanged']} skipped={summary['skipped']}")
        for err in summary.get("errors", []):
            print(f"  跳过：{err}")
        for row in summary.get("rows", []):
            print(f"  {row['id']} session={row['session_id']} tokens={_format_num(row['total_tokens'])} "
                  f"confidence={row['confidence']} outcome={row['outcome']}")
    finally:
        conn.close()
