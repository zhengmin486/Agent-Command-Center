#!/usr/bin/env python3
"""ACC 工作台：单文件 HTML / JSON 快照，或本地只读 HTTP 服务（自动刷新）。

展示：待处理事项、工作项（目标/验收/Attempt/Handoff/Approval/Artifact/事件）、
Agent 与控制通道、接管续接、会话与观察层、本地补丁账本、值守守护、最近事件。
零外部依赖、无 CDN；静态模式输出单文件，服务模式只读查询并自动刷新。
"""
from __future__ import annotations

import html
import json
import sqlite3
import ipaddress
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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

    try:
        patches = _rows(conn, "SELECT id, agent_id, name, target_path, baseline_version, version_marker,"
                              " patched_sha256, baseline_sha256, patch_script, rollback_backup, status,"
                              " last_check_at, last_check_detail, updated_at FROM agent_patches ORDER BY id")
    except sqlite3.OperationalError:
        patches = []
    invalid_patches = [p for p in patches if p.get("status") != "verified"]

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

    pending_approvals = []
    for w in out_works:
        for a in w["approvals"]:
            if a.get("status") == "pending":
                pending_approvals.append({**a, "work_title": w.get("title")})

    attention = []
    for a in pending_approvals:
        attention.append({
            "kind": "approval",
            "severity": "high" if a.get("risk") == "high" else "warn",
            "id": a["id"],
            "work_id": a["work_id"],
            "agent_id": a.get("agent_id"),
            "title": f"待批准：{a.get('action')}",
            "detail": f"工作项 {a['work_id']} · Agent {a.get('agent_id')} · 风险 {a.get('risk')} ·"
                      f" 过期 {a.get('expires_at') or '—'}",
            "action": f"acc approval ask --id {a['id']}",
            "tab": "works",
        })
    for p in invalid_patches:
        action = f"重打脚本：{p['patch_script']}" if p.get("patch_script") else f"acc patch check --id {p['id']}"
        attention.append({
            "kind": "patch",
            "severity": "bad",
            "id": p["id"],
            "work_id": None,
            "agent_id": p.get("agent_id"),
            "title": f"补丁失效：{p.get('name')}",
            "detail": f"{p.get('status')} · {p.get('last_check_detail') or '尚未校验'}",
            "action": action,
            "tab": "patches",
        })
    for o in observed:
        if o.get("classification") == "needs_takeover":
            attention.append({
                "kind": "observed",
                "severity": "warn",
                "id": o.get("external_session_id"),
                "work_id": None,
                "agent_id": o.get("agent_id"),
                "title": f"会话需要接管：{o.get('agent_id')}",
                "detail": f"外部会话 {o.get('external_session_id')} · {o.get('failure_reason') or o.get('classification')}"
                          f" · 最近可见 {o.get('last_seen_at') or o.get('updated_at') or '—'}",
                "action": "acc observe status",
                "tab": "sessions",
            })
    for c in continuations:
        if c.get("status") in ("blocked", "failed"):
            attention.append({
                "kind": "continuation",
                "severity": "bad" if c.get("status") == "failed" else "warn",
                "id": c.get("id"),
                "work_id": c.get("work_id"),
                "agent_id": c.get("to_agent"),
                "title": f"续接{c.get('status')}：{c.get('to_agent')}",
                "detail": _short(c.get("gate") or c.get("failure_reason") or c.get("receipt_summary") or "", 180),
                "action": f"acc continue show --id {c.get('id')}",
                "tab": "continuations",
            })

    counts = {
        "work_items": len(works),
        "work_by_status": dict(Counter(w["status"] for w in works)),
        "agents": len(agents),
        "sessions": len(sessions),
        "pending_approvals": len(pending_approvals),
        "running_daemons": sum(1 for d in daemon_states if d.get("status") in ("running", "starting")),
        "observed_sessions": len(observed),
        "needs_takeover": sum(1 for o in observed if o.get("classification") == "needs_takeover"),
        "continuations": cont_total,
        "patches": len(patches),
        "invalid_patches": len(invalid_patches),
        "attention": len(attention),
    }
    return {
        "generated_at": kernel.now(),
        "database": kernel.db_path(),
        "scope": {"work": work_id, "limit": limit},
        "counts": counts,
        "attention": attention,
        "pending_approvals": pending_approvals,
        "work_items": out_works,
        "agents": agents,
        "control": control,
        "continuations": continuations,
        "sessions": sessions,
        "observed_sessions": observed,
        "patches": patches,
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
    if lowered in ("done", "verified", "approved", "online", "running", "active", "completed_normal",
                   "succeeded", "supported"):
        cls += " ok"
    elif lowered in ("blocked", "failed", "rejected", "expired", "error", "needs_takeover", "offline",
                     "stale", "version_changed", "missing", "unsupported"):
        cls += " bad"
    elif lowered in ("pending", "in_review", "in_progress", "draft", "delivered", "starting",
                     "observed", "manual", "planned", "unknown"):
        cls += " warn"
    return f'<span class="{cls}">{_e(v)}</span>'


def _table(headers: list[str], rows: list[list[str]], empty: str = "（无）") -> str:
    if not rows:
        return f'<p class="empty">{_e(empty)}</p>'
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _pill(label: str, value) -> str:
    return f'<span class="chip">{_e(label)} <b>{_e(value)}</b></span>'


def _work_card(w: dict) -> str:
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
        empty="（无交接包）",
    )
    approvals = _table(
        ["审批", "Agent", "动作", "风险", "状态", "过期", "消费", "来源"],
        [[_e(a.get("id")), _e(a.get("agent_id")), _e(a.get("action")), _badge(a.get("risk")),
          _badge(a.get("status")), _e(a.get("expires_at")),
          _e(a.get("consumed_by") or ""), _e(a.get("requested_by") or "")] for a in w["approvals"]],
        empty="（无审批）",
    )
    artifacts = _table(
        ["产物", "类型", "位置", "核验", "Attempt"],
        [[_e(x.get("id")), _e(x.get("kind")), f"<code>{_e(_short(x.get('locator'), 120))}</code>",
          f'{_badge(x.get("verification") or "registered")} {_e(x.get("verified_by") or "")}',
          _e(x.get("attempt_id"))] for x in w["artifacts"]],
        empty="（无产物）",
    )
    events = _table(
        ["#", "时间", "事件", "Actor", "摘要"],
        [[_e(e.get("seq")), _e(e.get("ts")), f'<code>{_e(e.get("type"))}</code>', _e(e.get("actor")),
          _e(_short(e.get("payload"), 120))] for e in w.get("recent_events", [])],
        empty="（无事件）",
    )
    pending_count = sum(1 for a in w["approvals"] if a.get("status") == "pending")
    running_attempts = sum(1 for a in w["attempts"] if a.get("status") in ("running", "in_progress"))
    chips = "".join([
        _pill("Attempts", len(w["attempts"])),
        _pill("运行中", running_attempts),
        _pill("交接", len(w["handoffs"])),
        _pill("审批", f'{len(w["approvals"])}' + (f"（待批 {pending_count}）" if pending_count else "")),
        _pill("产物", len(w["artifacts"])),
    ])
    return f"""
        <article class="work-card" id="work-{_e(w['id'])}" data-work-id="{_e(w['id'])}">
          <header class="work-head">
            <div class="work-title"><span class="wid">{_e(w['id'])}</span> <strong>{_e(w.get('title'))}</strong> {_badge(w.get('status'))}</div>
            <div class="muted">验收人：{_e(w.get('reviewer'))} · 更新时间：{_e(w.get('updated_at'))}</div>
          </header>
          <div class="chips">{chips}</div>
          <dl class="meta">
            <dt>目标</dt><dd>{_e(w.get('goal'))}</dd>
            <dt>验收</dt><dd>{_e(w.get('acceptance'))}</dd>
            <dt>验收细则</dt><dd>{checks_html}</dd>
          </dl>
          <details class="sub" open><summary>执行尝试 <span class="cnt">{len(w['attempts'])}</span></summary>{attempts}</details>
          <details class="sub"><summary>交接包 <span class="cnt">{len(w['handoffs'])}</span></summary>{handoffs}</details>
          <details class="sub" open><summary>审批 <span class="cnt">{len(w['approvals'])}</span></summary>{approvals}</details>
          <details class="sub"><summary>产物 <span class="cnt">{len(w['artifacts'])}</span></summary>{artifacts}</details>
          <details class="sub"><summary>最近事件 <span class="cnt">{len(w.get('recent_events', []))}</span></summary>{events}</details>
        </article>"""


def _attention_html(data: dict) -> str:
    items = data.get("attention") or []
    if not items:
        return '<p class="empty ok-empty">当前没有待处理事项。</p>'
    out = []
    for item in items:
        sev = item.get("severity") or "warn"
        tab = item.get("tab") or "overview"
        wid = item.get("work_id") or ""
        link = (f'<button type="button" class="linkbtn" data-goto-tab="{_e(tab)}"'
                f' data-goto-work="{_e(wid)}">查看 →</button>')
        out.append(f"""
        <div class="attention-item sev-{_e(sev)}" data-work-id="{_e(wid)}">
          <div class="attention-head">
            <span class="kind">{_e(item.get('kind'))}</span>
            <strong>{_e(item.get('title'))}</strong>
            <span class="muted mono">{_e(item.get('id'))}</span>
          </div>
          <div class="muted">{_e(item.get('detail'))}</div>
          <div class="attention-foot"><code>{_e(item.get('action'))}</code>{link}</div>
        </div>""")
    return f'<div class="attention-list">{"".join(out)}</div>'


def _toolbar(data: dict, *, live: bool, interval: int) -> str:
    counts = data["counts"]
    options = ['<option value="">全部工作项</option>']
    for w in data["work_items"]:
        label = f"{w['id']} · {_short(w.get('title') or '', 28)}"
        options.append(f'<option value="{_e(w["id"])}">{_e(label)}</option>')
    pause_btn = '<button type="button" id="board-pause" class="btn">暂停刷新</button>' if live and interval > 0 else ""
    fresh = (f"自动刷新 · 每 {interval}s" if live and interval > 0 else "静态快照")
    scope = f' · 范围 {_e(data["scope"]["work"])}' if data["scope"].get("work") else ""
    return f"""
    <div class="toolbar">
      <input id="board-search" type="search" placeholder="搜索当前面板：ID、标题、Agent、动作…" autocomplete="off" aria-label="搜索">
      <select id="board-work-filter" aria-label="按工作项筛选">{''.join(options)}</select>
      <button type="button" id="board-refresh" class="btn">刷新</button>{pause_btn}
      <span id="board-freshness" class="fresh">{_e(fresh)} · 快照 {_e(data['generated_at'])}{scope}</span>
    </div>"""


def render_content(data: dict, *, live: bool = False, interval: int = 5) -> str:
    counts = data["counts"]
    cards = [
        ("工作项", counts["work_items"], " · ".join(f"{k} {v}" for k, v in sorted(counts["work_by_status"].items())), ""),
        ("Agents", counts["agents"], "已登记执行者/验收者", ""),
        ("会话", counts["sessions"], "最近会话", ""),
        ("待处理", counts["attention"], "审批 / 补丁 / 接管 / 续接", " alert" if counts["attention"] else ""),
        ("待审批", counts["pending_approvals"], "等待用户明确批准/拒绝", " alert" if counts["pending_approvals"] else ""),
        ("失效补丁", counts["invalid_patches"], f"共登记 {counts['patches']} 条", " alert" if counts["invalid_patches"] else ""),
        ("需接管会话", counts["needs_takeover"], f"观察会话 {counts['observed_sessions']} 条",
         " alert" if counts["needs_takeover"] else ""),
        ("接管续接", counts["continuations"], "manual/blocked 需人工桥接", ""),
        ("守护进程", counts["running_daemons"], "运行中/启动中", ""),
    ]
    cards_html = "".join(
        f'<div class="card{cls}"><div class="k">{_e(k)}</div><div class="v">{_e(v)}</div>'
        f'<div class="sub">{_e(sub)}</div></div>' for k, v, sub, cls in cards
    )

    overview_works = []
    for w in data["work_items"]:
        pending = sum(1 for a in w["approvals"] if a.get("status") == "pending")
        pending_note = f" · 待批 {pending}" if pending else ""
        overview_works.append(f"""
        <div class="mini-work" data-work-id="{_e(w['id'])}">
          <div><span class="wid">{_e(w['id'])}</span> {_badge(w.get('status'))}</div>
          <div class="mini-title">{_e(_short(w.get('title'), 70))}</div>
          <div class="muted">Attempts {len(w['attempts'])} · 交接 {len(w['handoffs'])} · 审批 {len(w['approvals'])}{pending_note}</div>
          <button type="button" class="linkbtn" data-goto-tab="works" data-goto-work="{_e(w['id'])}">打开工作项 →</button>
        </div>""")
    overview_html = f'<div class="mini-grid">{"".join(overview_works)}</div>' if overview_works else '<p class="empty">（无工作项）</p>'

    works_html = "".join(_work_card(w) for w in data["work_items"]) or '<p class="empty">（无工作项）</p>'

    agents_table = _table(
        ["Agent", "名称", "角色", "能力", "配额", "节点", "唤醒命令"],
        [[_e(a.get("id")), _e(a.get("name")), _e(a.get("role")),
          f"<code>{_e(a.get('capabilities') or '')}</code>", _badge(a.get("quota_state")),
          _e(a.get("node_id")), "已配置" if a.get("has_wake_cmd") else "—"] for a in data["agents"]],
        empty="（尚未登记 Agent）",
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
        empty="（无会话）",
    )
    observed_table = _table(
        ["观察者", "Agent", "外部会话", "分类", "置信度", "DB 状态", "失败原因", "最近可见"],
        [[_e(o.get("observer_id")), _e(o.get("agent_id")), f"<code>{_e(o.get('external_session_id'))}</code>",
          _badge(o.get("classification")), _e(o.get("confidence")), _e(o.get("external_status")),
          _e(o.get("failure_reason")), _e(o.get("last_seen_at"))] for o in data["observed_sessions"]],
        empty="（尚无观察会话；运行 acc observe --help）",
    )
    patches_table = _table(
        ["补丁", "Agent", "名称", "状态", "基线版本", "目标文件", "最近校验", "详情 / 重打"],
        [[_e(p.get("id")), _e(p.get("agent_id")), _e(p.get("name")), _badge(p.get("status")),
          _e(p.get("baseline_version")), f"<code>{_e(_short(p.get('target_path'), 64))}</code>",
          _e(p.get("last_check_at")),
          _e(_short(p.get("last_check_detail"), 120))
          + (f'<div class="hint">重打：<code>{_e(_short(p.get("patch_script"), 100))}</code></div>'
             if p.get("status") != "verified" and p.get("patch_script") else "")]
         for p in data.get("patches", [])],
        empty="（尚未登记补丁；运行 acc patch add ...）",
    )
    daemon_table = _table(
        ["观察者", "状态", "PID", "总轮数", "本轮", "最近心跳", "最近错误", "AutoHandoff/Approval/Apply"],
        [[_e(d.get("observer_id")), _badge(d.get("status")), _e(d.get("pid")), _e(d.get("cycles_total")),
          _e(d.get("cycles_this_run")), _e(d.get("heartbeat_at")), _e(_short(d.get("last_error"), 80)),
          " / ".join("on" if (d.get("options") or {}).get(k) else "off"
                     for k in ("auto_handoff", "request_approval", "auto_apply"))]
         for d in data["daemons"]],
        empty="（守护未运行；启动：acc daemon run --source all）",
    )
    events_table = _table(
        ["#", "时间", "事件", "工作项", "Attempt", "Agent", "Actor", "摘要"],
        [[_e(e.get("seq")), _e(e.get("ts")), f"<code>{_e(e.get('type'))}</code>", _e(e.get("work_id")),
          _e(e.get("attempt_id")), _e(e.get("agent_id")), _e(e.get("actor")),
          _e(_short(e.get("payload"), 140))] for e in data["recent_events"]],
        empty="（无事件）",
    )

    tabs = [
        ("overview", "总览", counts["attention"]),
        ("works", "工作项", counts["work_items"]),
        ("agents", "Agents / 控制通道", counts["agents"]),
        ("continuations", "续接", counts["continuations"]),
        ("sessions", "会话 / 观察层", counts["sessions"]),
        ("patches", "补丁账本", counts["patches"]),
        ("daemons", "值守", counts["running_daemons"]),
        ("events", "最近事件", len(data["recent_events"])),
    ]
    tabs_html = "".join(
        f'<button type="button" class="tab{" active" if key == "overview" else ""}" data-tab="{_e(key)}">'
        f'{_e(label)}<span class="cnt">{_e(cnt)}</span></button>' for key, label, cnt in tabs
    )

    def panel(key: str, body: str) -> str:
        active = " active" if key == "overview" else ""
        return f'<section class="panel{active}" data-panel="{_e(key)}">{body}</section>'

    return f"""
      {_toolbar(data, live=live, interval=interval)}
      <nav class="tabs" aria-label="工作台分区">{tabs_html}</nav>
      {panel("overview", f'<h2>需要你处理 <span class="cnt">{counts["attention"]}</span></h2>{_attention_html(data)}<h2>概览</h2><section class="cards">{cards_html}</section><h2>工作项速览</h2>{overview_html}')}
      {panel("works", f'<h2>工作项 <span class="cnt">{counts["work_items"]}</span></h2>{works_html}')}
      {panel("agents", f'<h2>Agents</h2>{agents_table}<h2>控制通道能力</h2>{control_table}')}
      {panel("continuations", f'<h2>接管续接派发</h2>{continuation_table}')}
      {panel("sessions", f'<h2>会话</h2>{sessions_table}<h2>观察层会话</h2>{observed_table}')}
      {panel("patches", f'<h2>本地补丁账本</h2><p class="muted">升级或覆盖后状态会变为 stale / version_changed / missing，并提示重打脚本；账本只读展示，不自动改动宿主文件。</p>{patches_table}')}
      {panel("daemons", f'<h2>值守守护</h2>{daemon_table}')}
      {panel("events", f'<h2>最近事件</h2>{events_table}')}
    """


def render_html(data: dict, *, live: bool = False, interval: int = 5) -> str:
    scope = f" · 范围：{_e(data['scope']['work'])}" if data["scope"].get("work") else ""
    footer = (f"ACC v{_e(kernel.ACC_VERSION)} 工作台 · 本地只读服务"
              + (f" · 每 {int(interval)} 秒自动刷新" if live and interval > 0 else "")
              + " · 零外部依赖 · 只读生成"
              if live else
              f"ACC v{_e(kernel.ACC_VERSION)} 工作台 · 单文件静态快照 · 零外部依赖 · 只读生成")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ACC 工作台</title>
<style>{_CSS}</style>
<noscript><style>.panel{{display:block!important}}</style></noscript>
</head>
<body data-live="{'1' if live else '0'}" data-interval="{int(interval)}">
<header class="topbar">
  <div class="brand">
    <span class="logo">ACC</span>
    <div><h1>ACC 工作台</h1><div class="sub">Agent Command Center · 只读运行视图</div></div>
  </div>
  <div class="topmeta">
    <span>数据库：<code>{_e(data['database'])}</code>{scope}</span>
    <span>生成时间：<span id="board-generated">{_e(data['generated_at'])}</span></span>
  </div>
</header>
<main id="board-content">{render_content(data, live=live, interval=interval)}</main>
<footer>{footer}</footer>
<script>{_JS}</script>
</body></html>
"""


_CSS = """
:root{color-scheme:light dark;--bg:#f1f5f9;--panel:#fff;--panel2:#f8fafc;--text:#0f172a;--muted:#64748b;
--line:#dbe3ef;--accent:#2563eb;--accent-bg:rgba(37,99,235,.10);--ok:#15803d;--ok-bg:rgba(21,128,61,.12);
--bad:#b91c1c;--bad-bg:rgba(185,28,28,.10);--warn:#b45309;--warn-bg:rgba(180,83,9,.12);--shadow:0 1px 2px rgba(15,23,42,.05)}
@media (prefers-color-scheme:dark){:root{--bg:#0b1220;--panel:#111c31;--panel2:#0f192b;--text:#e2e8f0;--muted:#94a3b8;
--line:#26344d;--accent:#60a5fa;--accent-bg:rgba(96,165,250,.14);--ok:#4ade80;--ok-bg:rgba(74,222,128,.12);
--bad:#f87171;--bad-bg:rgba(248,113,113,.12);--warn:#fbbf24;--warn-bg:rgba(251,191,36,.12);--shadow:none}}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
code{font-family:ui-monospace,Consolas,monospace;font-size:12px;background:var(--panel2);border:1px solid var(--line);border-radius:4px;padding:1px 4px;word-break:break-all}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
.muted{color:var(--muted)}
.topbar{position:sticky;top:0;z-index:20;display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;
padding:14px 24px;background:color-mix(in srgb,var(--panel) 92%,transparent);backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:12px}
.logo{display:inline-flex;align-items:center;justify-content:center;width:42px;height:42px;border-radius:11px;background:var(--accent);color:#fff;font-weight:800;letter-spacing:.04em;font-size:14px}
h1{margin:0;font-size:20px;line-height:1.2}
.sub{color:var(--muted);font-size:12px}
.topmeta{display:flex;flex-direction:column;gap:2px;align-items:flex-end;color:var(--muted);font-size:12px;max-width:100%;word-break:break-all}
main{max-width:1380px;margin:0 auto;padding:0 24px 24px}
.toolbar{position:sticky;top:71px;z-index:15;display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:12px 0;background:var(--bg)}
#board-search{flex:1 1 260px;min-width:180px;max-width:520px;padding:8px 11px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text);font-size:13px}
#board-work-filter{padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text);font-size:13px;max-width:260px}
.btn{padding:8px 12px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text);font-size:13px;cursor:pointer}
.btn:hover{border-color:var(--accent);color:var(--accent)}
.fresh{margin-left:auto;color:var(--muted);font-size:12px}
.tabs{position:sticky;top:122px;z-index:14;display:flex;gap:4px;overflow-x:auto;padding:4px 0 8px;background:var(--bg);border-bottom:1px solid var(--line);scrollbar-width:thin}
.tab{white-space:nowrap;padding:7px 12px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--muted);font-size:13px;cursor:pointer}
.tab:hover{color:var(--text);background:var(--panel)}
.tab.active{color:var(--accent);background:var(--accent-bg);border-color:color-mix(in srgb,var(--accent) 30%,transparent);font-weight:600}
.tab .cnt,.cnt{display:inline-block;margin-left:5px;padding:0 6px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);color:var(--muted);font-size:11px;font-weight:500}
.panel{display:none;padding-top:4px}
.panel.active{display:block}
h2{margin:26px 0 12px;font-size:16px;display:flex;align-items:center;gap:4px}
.empty{margin:8px 0;padding:14px;border:1px dashed var(--line);border-radius:10px;color:var(--muted);background:var(--panel)}
.ok-empty{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 40%,var(--line));background:var(--ok-bg)}
.attention-list{display:grid;gap:10px}
.attention-item{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--warn);border-radius:10px;padding:12px 14px;box-shadow:var(--shadow)}
.attention-item.sev-high,.attention-item.sev-bad{border-left-color:var(--bad)}
.attention-item.sev-bad{background:color-mix(in srgb,var(--bad-bg) 45%,var(--panel))}
.attention-item.sev-warn{background:color-mix(in srgb,var(--warn-bg) 35%,var(--panel))}
.attention-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:3px}
.kind{font-size:11px;text-transform:uppercase;letter-spacing:.05em;padding:1px 6px;border-radius:4px;background:var(--panel2);border:1px solid var(--line);color:var(--muted)}
.attention-foot{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:8px}
.linkbtn{border:0;background:transparent;color:var(--accent);cursor:pointer;font-size:12px;padding:0;font-weight:600}
.linkbtn:hover{text-decoration:underline}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));gap:12px;margin:12px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;box-shadow:var(--shadow)}
.card.alert{border-color:color-mix(in srgb,var(--warn) 45%,var(--line))}
.card .k{color:var(--muted);font-size:12px}.card .v{font-size:26px;font-weight:700;line-height:1.25}.card .sub{color:var(--muted);font-size:11px}
.mini-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.mini-work{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;box-shadow:var(--shadow);display:flex;flex-direction:column;gap:4px}
.mini-title{font-weight:600}
.work-card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0;box-shadow:var(--shadow)}
.work-head{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center}
.work-title{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:15px}
.wid{font-family:ui-monospace,Consolas,monospace;color:var(--accent);font-weight:700}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0 4px}
.chip{font-size:12px;padding:2px 8px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);color:var(--muted)}
.chip b{color:var(--text)}
.meta{display:grid;grid-template-columns:88px 1fr;gap:6px 10px;margin:12px 0}
.meta dt{color:var(--muted)}.meta dd{margin:0;white-space:pre-wrap}
.checks{margin:0;padding-left:20px}
details.sub{margin-top:12px;border:1px solid var(--line);border-radius:8px;background:var(--panel2)}
details.sub>summary{cursor:pointer;padding:8px 11px;font-size:13px;color:var(--muted);font-weight:600;user-select:none}
details.sub[open]>summary{border-bottom:1px solid var(--line)}
details.sub>*:not(summary){margin:0;padding:8px 11px;background:var(--panel);border-radius:0 0 8px 8px}
.table-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;background:var(--panel)}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);white-space:nowrap;background:var(--panel2)}
tr:last-child td{border-bottom:0}
tbody tr:hover{background:color-mix(in srgb,var(--accent-bg) 45%,transparent)}
.badge{display:inline-block;padding:1px 7px;border-radius:999px;border:1px solid var(--line);font-size:12px;white-space:nowrap;background:var(--panel2)}
.badge.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 35%,var(--line));background:var(--ok-bg)}
.badge.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 35%,var(--line));background:var(--bad-bg)}
.badge.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 35%,var(--line));background:var(--warn-bg)}
.hint{margin-top:4px;color:var(--warn);font-size:12px}
footer{max-width:1380px;margin:0 auto;padding:8px 24px 24px;color:var(--muted);font-size:12px}
@media (max-width:720px){
  .topbar{position:static;padding:12px 14px}.topmeta{align-items:flex-start}
  main{padding:0 14px 18px}.toolbar,.tabs{position:static}.fresh{width:100%;margin-left:0}
  .meta{grid-template-columns:1fr;gap:2px}.meta dt{margin-top:8px}
  footer{padding:8px 14px 18px}
}
"""


_JS = r"""
(function () {
  var state = { tab: "overview", query: "", work: "", paused: false };
  var live = document.body.dataset.live === "1";
  var interval = Number(document.body.dataset.interval || 0);

  function root() { return document.getElementById("board-content"); }
  function panelNames() { return Array.prototype.map.call(document.querySelectorAll(".panel"), function (p) { return p.dataset.panel; }); }

  function setTab(name) {
    var panels = document.querySelectorAll(".panel");
    if (!panels.length) return;
    var exists = Array.prototype.some.call(panels, function (p) { return p.dataset.panel === name; });
    if (!exists) name = panels[0].dataset.panel;
    state.tab = name;
    Array.prototype.forEach.call(panels, function (p) { p.classList.toggle("active", p.dataset.panel === name); });
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (b) { b.classList.toggle("active", b.dataset.tab === name); });
  }

  function applyFilters() {
    var q = state.query.trim().toLowerCase();
    var wf = state.work;
    Array.prototype.forEach.call(document.querySelectorAll(".work-card"), function (card) {
      var matchW = !wf || card.dataset.workId === wf;
      var matchQ = !q || card.textContent.toLowerCase().indexOf(q) !== -1;
      card.style.display = matchW && matchQ ? "" : "none";
    });
    Array.prototype.forEach.call(document.querySelectorAll(".mini-work"), function (el) {
      var matchW = !wf || el.dataset.workId === wf;
      var matchQ = !q || el.textContent.toLowerCase().indexOf(q) !== -1;
      el.style.display = matchW && matchQ ? "" : "none";
    });
    Array.prototype.forEach.call(document.querySelectorAll(".attention-item"), function (el) {
      var matchW = !wf || !el.dataset.workId || el.dataset.workId === wf;
      var matchQ = !q || el.textContent.toLowerCase().indexOf(q) !== -1;
      el.style.display = matchW && matchQ ? "" : "none";
    });
    Array.prototype.forEach.call(document.querySelectorAll("table tbody tr"), function (tr) {
      if (tr.closest(".work-card")) return;
      var matchQ = !q || tr.textContent.toLowerCase().indexOf(q) !== -1;
      tr.style.display = matchQ ? "" : "none";
    });
  }

  function updatePauseButton() {
    var btn = document.getElementById("board-pause");
    if (btn) btn.textContent = state.paused ? "继续刷新" : "暂停刷新";
  }

  function restore() {
    var search = document.getElementById("board-search");
    var sel = document.getElementById("board-work-filter");
    if (search) search.value = state.query;
    if (sel) {
      sel.value = state.work;
      if (sel.value !== state.work) state.work = sel.value;
    }
    setTab(state.tab);
    applyFilters();
    updatePauseButton();
  }

  function capture() {
    var search = document.getElementById("board-search");
    var sel = document.getElementById("board-work-filter");
    if (search) state.query = search.value;
    if (sel) state.work = sel.value;
  }

  function setFreshness(text) {
    var el = document.getElementById("board-freshness");
    if (el) el.textContent = text;
  }

  function refresh(force) {
    if (!live) {
      setFreshness("静态快照；重新运行 acc board 或 acc board serve 可刷新");
      return Promise.resolve();
    }
    var active = document.activeElement;
    if (!force && active && /^(INPUT|SELECT|TEXTAREA)$/.test(active.tagName)) {
      return Promise.resolve();
    }
    capture();
    var base = location.pathname.replace(/\/?(index\.html)?$/, "");
    var url = (base || "") + "/partial" + location.search;
    return fetch(url, { cache: "no-store" }).then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.text();
    }).then(function (html) {
      var el = root();
      if (el) el.innerHTML = html;
      restore();
      var t = new Date().toLocaleTimeString();
      setFreshness((state.paused ? "已暂停自动刷新" : "自动刷新 · 每 " + interval + "s") + " · 最近同步 " + t);
    }).catch(function () {
      setFreshness("刷新失败，稍后自动重试");
    });
  }

  document.addEventListener("click", function (ev) {
    var tabBtn = ev.target.closest ? ev.target.closest("[data-tab]") : null;
    if (tabBtn) { setTab(tabBtn.dataset.tab); return; }
    var gotoBtn = ev.target.closest ? ev.target.closest("[data-goto-tab]") : null;
    if (gotoBtn) {
      var wid = gotoBtn.dataset.gotoWork || "";
      if (wid) {
        state.work = wid;
        var sel = document.getElementById("board-work-filter");
        if (sel) sel.value = wid;
      }
      setTab(gotoBtn.dataset.gotoTab || "overview");
      var target = wid ? document.getElementById("work-" + wid) : null;
      if (target && target.scrollIntoView) target.scrollIntoView({ block: "start" });
      return;
    }
    var id = ev.target && ev.target.id;
    if (id === "board-refresh") { refresh(true); return; }
    if (id === "board-pause") {
      state.paused = !state.paused;
      capture();
      restore();
      if (!state.paused) refresh(true);
    }
  });

  document.addEventListener("input", function (ev) {
    if (ev.target && ev.target.id === "board-search") {
      state.query = ev.target.value;
      applyFilters();
    }
  });
  document.addEventListener("change", function (ev) {
    if (ev.target && ev.target.id === "board-work-filter") {
      state.work = ev.target.value;
      applyFilters();
    }
  });

  restore();
  if (live && interval > 0) {
    window.setInterval(function () { if (!state.paused) refresh(false); }, interval * 1000);
  }
})();
"""


def _open_readonly():
    p = Path(kernel.db_path())
    if not p.exists():
        raise FileNotFoundError(f"数据库不存在：{p}")
    conn = sqlite3.connect(str(p), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def make_server(host: str = "127.0.0.1", port: int = 8767, *, work_id: str | None = None,
                limit: int = 20, interval: int = 5) -> ThreadingHTTPServer:
    work_id = work_id or None
    limit = max(1, min(int(limit), 500))
    interval = max(0, int(interval))

    class Handler(BaseHTTPRequestHandler):
        server_version = "ACBBoard/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 静默常规访问日志
            return

        def _send(self, code: int, body: bytes, content_type: str):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            want_work = (qs.get("work", [None])[0] or work_id)
            try:
                want_limit = int(qs.get("limit", [limit])[0])
            except (TypeError, ValueError):
                want_limit = limit
            if parsed.path not in ("/", "/index.html", "/partial", "/api/board", "/api/board/partial"):
                self._send(404, "404 Not Found".encode("utf-8"), "text/plain; charset=utf-8")
                return
            try:
                conn = _open_readonly()
                try:
                    data = build_dashboard(conn, work_id=want_work, limit=want_limit)
                finally:
                    conn.close()
            except ValueError as e:
                self._send(404, str(e).encode("utf-8"), "text/plain; charset=utf-8")
                return
            except FileNotFoundError as e:
                self._send(503, str(e).encode("utf-8"), "text/plain; charset=utf-8")
                return
            except Exception as e:  # 保持服务可用，返回可读错误
                self._send(500, f"工作台生成失败：{e}".encode("utf-8"), "text/plain; charset=utf-8")
                return
            if parsed.path == "/api/board":
                body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
                return
            if parsed.path in ("/partial", "/api/board/partial"):
                body = render_content(data, live=True, interval=interval).encode("utf-8")
                self._send(200, body, "text/html; charset=utf-8")
                return
            body = render_html(data, live=True, interval=interval).encode("utf-8")
            self._send(200, body, "text/html; charset=utf-8")

    return ThreadingHTTPServer((host, port), Handler)


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def cmd_board_serve(args):
    host = args.host
    if not _is_loopback(host) and not getattr(args, "allow_remote", False):
        kernel.die(f"绑定非回环地址需要显式 --allow-remote：{host}")
    try:
        server = make_server(host, args.port, work_id=args.work, limit=args.limit, interval=args.interval)
    except OSError as e:
        kernel.die(f"无法启动工作台服务：{e}")
    actual_host, actual_port = server.server_address[0], server.server_address[1]
    shown = "127.0.0.1" if actual_host in ("0.0.0.0", "::") else actual_host
    print(f"ACC 工作台已启动：http://{shown}:{actual_port}/")
    if args.interval > 0:
        print(f"自动刷新：每 {args.interval} 秒（只读）")
    print("按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("工作台服务已停止")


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