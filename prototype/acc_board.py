#!/usr/bin/env python3
"""ACC 基础工作台：单文件 HTML / JSON 快照（零外部依赖、无 CDN/JS）。

展示：工作项（目标/验收/Attempt/Handoff/Approval/Artifact）、Agent 与 Session、
观察层会话、值守守护状态、最近事件。只读生成，不修改数据库。
"""
from __future__ import annotations

import html
import json
from collections import Counter
from pathlib import Path

import acc as kernel


def _rows(conn, sql: str, params=()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def build_dashboard(conn, *, work_id: str | None = None, limit: int = 20) -> dict:
    limit = max(1, min(int(limit), 500))
    if work_id:
        work = conn.execute("SELECT * FROM work_items WHERE id=?", (work_id,)).fetchone()
        if work is None:
            raise ValueError(f"工作项不存在：{work_id}")
        works = [dict(work)]
    else:
        works = _rows(conn, "SELECT * FROM work_items ORDER BY id")
    work_ids = [w["id"] for w in works]
    work_filter = ""
    work_params: tuple = ()
    if work_id:
        work_filter = " WHERE work_id=?"
        work_params = (work_id,)

    out_works = []
    for w in works:
        wid = w["id"]
        attempts = _rows(conn, "SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no", (wid,))
        handoffs = _rows(conn, "SELECT id, work_id, from_attempt, to_agent, to_attempt, status, updated_at"
                               " FROM handoffs WHERE work_id=? ORDER BY id", (wid,))
        approvals = _rows(conn, "SELECT id, work_id, attempt_id, agent_id, action, risk, status, expires_at,"
                                " consumed_at, consumed_by, requested_by, created_at"
                                " FROM approvals WHERE work_id=? ORDER BY id", (wid,))
        artifacts = _rows(conn, "SELECT id, kind, locator, verification, verified_by, attempt_id"
                               " FROM artifacts WHERE work_id=? ORDER BY id", (wid,))
        recent_events = _rows(conn, "SELECT seq, ts, type, attempt_id, agent_id, actor, payload"
                                    " FROM events WHERE work_id=? ORDER BY seq DESC LIMIT ?",
                              (wid, min(limit, 10)))
        out_works.append({
            **w,
            "acceptance_checks": _json_list(w.get("acceptance_checks")),
            "attempts": attempts, "handoffs": handoffs, "approvals": approvals,
            "artifacts": artifacts, "recent_events": list(reversed(recent_events)),
        })

    agents = _rows(conn, "SELECT id, name, plan, role, formats, capabilities, quota_state, node_id,"
                         " quota_reset_at, wake_command IS NOT NULL AND wake_command != '' AS has_wake_cmd"
                         " FROM agents ORDER BY id")
    control_rows = _rows(conn, "SELECT agent_id, capability, state, evidence, verified_by, verified_at, note"
                               " FROM adapter_capabilities WHERE layer='session_control'"
                               " ORDER BY agent_id, capability")
    control_by_agent: dict[str, dict] = {}
    for r in control_rows:
        control_by_agent.setdefault(r["agent_id"], {})[r["capability"]] = r
    control = []
    control_caps = ("start", "resume", "cancel", "read_status", "send_message")
    for aid in sorted({a["id"] for a in agents} | set(control_by_agent)):
        caps = control_by_agent.get(aid, {})
        control.append({
            "agent_id": aid,
            "capabilities": {c: (caps.get(c) or {}).get("state", "unknown") for c in control_caps},
            "notes": {c: (caps.get(c) or {}).get("note", "") for c in control_caps},
            "evidence": {c: (caps.get(c) or {}).get("evidence", "") for c in control_caps},
            "verified_by": sorted({(caps.get(c) or {}).get("verified_by", "") for c in caps
                                   if (caps.get(c) or {}).get("verified_by")}),
            "verified_at": max([(caps.get(c) or {}).get("verified_at") or "" for c in caps] or [""]) or None,
        })
    sessions = _rows(conn, "SELECT id, agent_id, title, external_ref, managed_by, status,"
                           " source_product, observed_classification, last_seen_at"
                           " FROM sessions ORDER BY rowid DESC LIMIT ?", (limit,))
    observed = _rows(conn, "SELECT observer_id, agent_id, external_session_id, classification, confidence,"
                           " external_status, failure_reason, last_seen_at, updated_at"
                           " FROM observed_sessions ORDER BY updated_at DESC LIMIT ?", (limit,))
    cont_sql = ("SELECT id, handoff_id, work_id, to_agent, attempt_id, session_id, approval_id, mode,"
                " status, gate, failure_reason, receipt, output, created_at, started_at, ended_at"
                " FROM continuations")
    if work_id:
        cont_total = conn.execute("SELECT COUNT(*) FROM continuations WHERE work_id=?", (work_id,)).fetchone()[0]
        cont_rows = _rows(conn, cont_sql + " WHERE work_id=? ORDER BY id DESC LIMIT ?", (work_id, limit))
    else:
        cont_total = conn.execute("SELECT COUNT(*) FROM continuations").fetchone()[0]
        cont_rows = _rows(conn, cont_sql + " ORDER BY id DESC LIMIT ?", (limit,))
    continuations = []
    for c in cont_rows:
        d = dict(c)
        receipt = {}
        if d.get("receipt"):
            try:
                receipt = json.loads(d["receipt"]) or {}
            except (TypeError, ValueError):
                receipt = {}
        d["receipt"] = receipt
        d["receipt_summary"] = _short(" ".join(filter(None, [
            f"{receipt.get('kind') or d.get('mode')}: {'ok' if receipt.get('ok') else 'not-ok'}",
            receipt.get("detail") or "", receipt.get("failure_reason") or "",
            d.get("gate") or "", d.get("output") or "",
        ])), 200)
        continuations.append(d)
    daemon_states = []
    for r in conn.execute("SELECT value FROM settings WHERE key LIKE 'daemon:%' ORDER BY key").fetchall():
        try:
            v = json.loads(r["value"])
            if isinstance(v, dict):
                daemon_states.append(v)
        except (TypeError, ValueError):
            continue
    if work_id:
        recent_events = _rows(conn, "SELECT seq, ts, type, work_id, attempt_id, agent_id, actor, payload"
                                    " FROM events WHERE work_id=? ORDER BY seq DESC LIMIT ?",
                              (work_id, limit))
    else:
        recent_events = _rows(conn, "SELECT seq, ts, type, work_id, attempt_id, agent_id, actor, payload"
                                    " FROM events ORDER BY seq DESC LIMIT ?", (limit,))
    recent_events = list(reversed(recent_events))

    counts = {
        "work_items": len(works),
        "work_by_status": dict(Counter(w["status"] for w in works)),
        "agents": len(agents),
        "sessions": len(sessions),
        "pending_approvals": sum(1 for w in out_works for a in w["approvals"] if a["status"] == "pending"),
        "running_daemons": sum(1 for d in daemon_states if d.get("status") in ("running", "starting")),
        "observed_sessions": len(observed),
        "continuations": cont_total,
    }
    return {
        "generated_at": kernel.now(),
        "database": kernel.db_path(),
        "scope": {"work": work_id, "limit": limit},
        "counts": counts,
        "work_items": out_works,
        "agents": agents,
        "control": control,
        "continuations": continuations,
        "sessions": sessions,
        "observed_sessions": observed,
        "daemons": daemon_states,
        "recent_events": recent_events,
        "work_ids": work_ids,
    }


def _json_list(value) -> list:
    if not value:
        return []
    try:
        v = json.loads(value)
        return v if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


def _e(value) -> str:
    if value is None:
        return "—"
    return html.escape(str(value), quote=True)


def _short(value, n: int = 160) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= n else text[: n - 1] + "…"


def _badge(value) -> str:
    v = str(value or "unknown")
    cls = "badge"
    lowered = v.lower()
    if lowered in ("done", "verified", "approved", "online", "running", "active", "completed_normal", "succeeded"):
        cls += " ok"
    elif lowered in ("blocked", "failed", "rejected", "expired", "error", "needs_takeover", "offline"):
        cls += " bad"
    elif lowered in ("pending", "in_review", "in_progress", "stale", "draft", "delivered", "starting",
                     "observed", "manual", "planned"):
        cls += " warn"
    elif lowered == "unknown":
        cls += " warn"
    elif lowered == "unsupported":
        cls += " bad"
    return f'<span class="{cls}">{_e(v)}</span>'


def _table(headers: list[str], rows: list[list[str]], empty: str = "（无）") -> str:
    if not rows:
        return f'<p class="muted">{_e(empty)}</p>'
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def render_html(data: dict) -> str:
    counts = data["counts"]
    cards = [
        ("工作项", counts["work_items"], " · ".join(f"{k} {v}" for k, v in sorted(counts["work_by_status"].items()))),
        ("Agents", counts["agents"], "已登记执行者/验收者"),
        ("会话", counts["sessions"], "最近会话"),
        ("待审批", counts["pending_approvals"], "等待用户明确批准/拒绝"),
        ("守护进程", counts["running_daemons"], "运行中/启动中"),
        ("观察会话", counts["observed_sessions"], "WorkBuddy 只读观察层"),
        ("接管续接", counts["continuations"], "manual/blocked 需人工桥接"),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="k">{_e(k)}</div><div class="v">{_e(v)}</div>'
        f'<div class="sub">{_e(sub)}</div></div>' for k, v, sub in cards
    )

    works_html = []
    for w in data["work_items"]:
        checks = "".join(f"<li>{_e(c)}</li>" for c in w.get("acceptance_checks") or [])
        checks_html = f'<ul class="checks">{checks}</ul>' if checks else '<span class="muted">（未登记机器可判定验收细则）</span>'
        attempts = _table(
            ["Attempt", "Agent", "Session", "Fence", "状态", "开始", "备注"],
            [[_e(a.get("id")), _e(a.get("agent_id")), _e(a.get("session_id")), _e(a.get("fence")),
              _badge(a.get("status")), _e(a.get("started_at")), _e(_short(a.get("note"), 80))]
             for a in w["attempts"]],
        )
        handoffs = _table(
            ["Handoff", "From", "Target", "To Attempt", "状态", "更新时间"],
            [[_e(h.get("id")), _e(h.get("from_attempt")), _e(h.get("to_agent")), _e(h.get("to_attempt")),
              _badge(h.get("status")), _e(h.get("updated_at"))] for h in w["handoffs"]],
        )
        approvals = _table(
            ["审批", "Agent", "动作", "风险", "状态", "过期", "消费", "来源"],
            [[_e(a.get("id")), _e(a.get("agent_id")), _e(a.get("action")), _e(a.get("risk")),
              _badge(a.get("status")), _e(a.get("expires_at")),
              _e(a.get("consumed_by") or ""), _e(a.get("requested_by") or "")] for a in w["approvals"]],
        )
        artifacts = _table(
            ["产物", "类型", "位置", "核验", "Attempt"],
            [[_e(x.get("id")), _e(x.get("kind")), f"<code>{_e(_short(x.get('locator'), 120))}</code>",
              f'{_badge(x.get("verification") or "registered")} {_e(x.get("verified_by") or "")}',
              _e(x.get("attempt_id"))] for x in w["artifacts"]],
        )
        events = _table(
            ["#", "时间", "事件", "Actor", "摘要"],
            [[_e(e.get("seq")), _e(e.get("ts")), f'<code>{_e(e.get("type"))}</code>', _e(e.get("actor")),
              _e(_short(e.get("payload"), 120))] for e in w.get("recent_events", [])],
        )
        works_html.append(f"""
        <article class="work">
          <header class="work-head">
            <div><span class="wid">{_e(w['id'])}</span> <strong>{_e(w.get('title'))}</strong> {_badge(w.get('status'))}</div>
            <div class="muted">验收人：{_e(w.get('reviewer'))} · 更新时间：{_e(w.get('updated_at'))}</div>
          </header>
          <dl class="meta">
            <dt>目标</dt><dd>{_e(w.get('goal'))}</dd>
            <dt>验收</dt><dd>{_e(w.get('acceptance'))}</dd>
            <dt>验收细则</dt><dd>{checks_html}</dd>
          </dl>
          <h4>执行尝试</h4>{attempts}
          <h4>交接包</h4>{handoffs}
          <h4>审批</h4>{approvals}
          <h4>产物</h4>{artifacts}
          <h4>最近事件</h4>{events}
        </article>""")

    agents_table = _table(
        ["Agent", "名称", "角色", "能力", "配额", "节点", "唤醒命令"],
        [[_e(a.get("id")), _e(a.get("name")), _e(a.get("role")),
          f"<code>{_e(a.get('capabilities') or '')}</code>", _badge(a.get("quota_state")),
          _e(a.get("node_id")), "已配置" if a.get("has_wake_cmd") else "—"] for a in data["agents"]],
    )
    control_table = _table(
        ["Agent", "start", "resume", "cancel", "read_status", "send_message", "最近验证", "降级说明"],
        [[_e(c.get("agent_id"))]
         + [_badge(c["capabilities"].get(cap)) for cap in ("start", "resume", "cancel", "read_status", "send_message")]
         + [_e(c.get("verified_at") or "—"),
            _e(_short("；".join(
                f"{cap}: {c['notes'].get(cap) or c['evidence'].get(cap) or '未验证'}"
                for cap in ("start", "resume", "cancel", "read_status", "send_message")
                if c["capabilities"].get(cap) != "supported" and (c["notes"].get(cap) or c["evidence"].get(cap))
            ), 240))]
         for c in data.get("control", [])],
        empty="（尚未声明或验证控制通道能力；运行 acc control matrix / control verify）",
    )
    continuation_table = _table(
        ["续接", "Handoff", "工作项", "Agent", "模式", "状态", "门禁/失败", "审批", "回执/输出", "创建时间"],
        [[_e(c.get("id")), _e(c.get("handoff_id")), _e(c.get("work_id")), _e(c.get("to_agent")),
          _e(c.get("mode")), _badge(c.get("status")), _e(c.get("gate") or c.get("failure_reason") or "—"),
          _e(c.get("approval_id") or "—"), _e(_short(c.get("receipt_summary"), 200)),
          _e(c.get("created_at"))] for c in data.get("continuations", [])],
        empty="（尚未发起接续派发；运行 acc continue request --handoff <H>）",
    )
    sessions_table = _table(
        ["Session", "Agent", "标题", "外部引用", "管理方", "状态", "观察分类", "最近可见"],
        [[_e(s.get("id")), _e(s.get("agent_id")), _e(_short(s.get("title"), 60)), _e(s.get("external_ref")),
          _e(s.get("managed_by")), _badge(s.get("status")), _badge(s.get("observed_classification") or "—"),
          _e(s.get("last_seen_at"))] for s in data["sessions"]],
    )
    observed_table = _table(
        ["观察者", "Agent", "外部会话", "分类", "置信度", "DB 状态", "失败原因", "最近可见"],
        [[_e(o.get("observer_id")), _e(o.get("agent_id")), f"<code>{_e(o.get('external_session_id'))}</code>",
          _badge(o.get("classification")), _e(o.get("confidence")), _e(o.get("external_status")),
          _e(o.get("failure_reason")), _e(o.get("last_seen_at"))] for o in data["observed_sessions"]],
    )
    daemon_table = _table(
        ["观察者", "状态", "PID", "总轮数", "本轮", "最近心跳", "最近错误", "AutoHandoff/Approval/Apply"],
        [[_e(d.get("observer_id")), _badge(d.get("status")), _e(d.get("pid")), _e(d.get("cycles_total")),
          _e(d.get("cycles_this_run")), _e(d.get("heartbeat_at")), _e(_short(d.get("last_error"), 80)),
          " / ".join("on" if (o.get("options") or {}).get(k) else "off"
                     for k in ("auto_handoff", "request_approval", "auto_apply"))]
         for d, o in [(d, d) for d in data["daemons"]]],
    )
    events_table = _table(
        ["#", "时间", "事件", "工作项", "Attempt", "Agent", "Actor", "摘要"],
        [[_e(e.get("seq")), _e(e.get("ts")), f"<code>{_e(e.get('type'))}</code>", _e(e.get("work_id")),
          _e(e.get("attempt_id")), _e(e.get("agent_id")), _e(e.get("actor")),
          _e(_short(e.get("payload"), 140))] for e in data["recent_events"]],
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ACC 工作台</title>
<style>
:root{{color-scheme:light dark;--bg:#f5f7fb;--panel:#fff;--text:#17202a;--muted:#64748b;--line:#dbe3ef;--accent:#2563eb;--ok:#15803d;--bad:#b91c1c;--warn:#b45309}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f172a;--panel:#111c31;--text:#e2e8f0;--muted:#94a3b8;--line:#26344d;--accent:#60a5fa;--ok:#4ade80;--bad:#f87171;--warn:#fbbf24}}}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
main{{max-width:1280px;margin:0 auto;padding:24px}}
h1{{margin:0 0 4px;font-size:24px}} h2{{margin:30px 0 12px;font-size:18px}} h4{{margin:16px 0 6px;font-size:13px;color:var(--muted);letter-spacing:.03em}}
.muted{{color:var(--muted)}} code{{font-family:ui-monospace,Consolas,monospace;font-size:12px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:18px 0}}
.card,.work{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px}}
.card .k{{color:var(--muted);font-size:12px}} .card .v{{font-size:26px;font-weight:700}} .card .sub{{color:var(--muted);font-size:11px;min-height:16px}}
.work{{margin:14px 0}} .work-head{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center}}
.wid{{font-family:ui-monospace,Consolas,monospace;color:var(--accent);font-weight:700}}
.meta{{display:grid;grid-template-columns:88px 1fr;gap:6px 10px;margin:12px 0}} .meta dt{{color:var(--muted)}} .meta dd{{margin:0;white-space:pre-wrap}}
.checks{{margin:0;padding-left:20px}}
.table-wrap{{overflow-x:auto;border:1px solid var(--line);border-radius:8px}} table{{width:100%;border-collapse:collapse;background:var(--panel)}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}} th{{font-size:12px;color:var(--muted);white-space:nowrap}} tr:last-child td{{border-bottom:0}}
.badge{{display:inline-block;padding:1px 7px;border-radius:999px;border:1px solid var(--line);font-size:12px;white-space:nowrap}}
.badge.ok{{color:var(--ok)}} .badge.bad{{color:var(--bad)}} .badge.warn{{color:var(--warn)}}
footer{{margin:28px 0 8px;color:var(--muted);font-size:12px}}
</style>
</head>
<body><main>
<h1>ACC 工作台</h1>
<div class="muted">生成时间：{_e(data['generated_at'])} · 数据库：<code>{_e(data['database'])}</code>{' · 范围：' + _e(data['scope']['work']) if data['scope'].get('work') else ''}</div>
<section class="cards">{cards_html}</section>
<h2>工作项</h2>{''.join(works_html) if works_html else '<p class="muted">（无工作项）</p>'}
<h2>Agents</h2>{agents_table}
<h2>控制通道能力</h2>{control_table}
<h2>接管续接派发</h2>{continuation_table}
<h2>会话</h2>{sessions_table}
<h2>观察层会话</h2>{observed_table}
<h2>值守守护</h2>{daemon_table}
<h2>最近事件</h2>{events_table}
<footer>ACC v{kernel.ACC_VERSION} 基础工作台 · 单文件静态快照 · 零外部依赖 · 只读生成</footer>
</main></body></html>
"""


def cmd_board(args):
    conn = kernel.connect()
    try:
        try:
            data = build_dashboard(conn, work_id=args.work, limit=args.limit)
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return
        page = render_html(data)
        if args.output:
            out = Path(args.output).expanduser()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(page, encoding="utf-8")
            print(f"已生成工作台：{out.resolve()}")
        else:
            print(page)
    finally:
        conn.close()