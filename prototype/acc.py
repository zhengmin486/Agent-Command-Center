#!/usr/bin/env python3
"""ACC v0 —— 最小可用的 Agent 协调内核。

设计要点（对应 docs/DECISIONS.md）：
- 确定性内核 + 零 LLM：不含任何模型调用，不含付费 API Key（DEC-016 / DEC-017）。
- 单内核、双入口：本 CLI 即内核；SKILL.md 教宿主 Agent 调用它，MCP 壳将复用同一组命令（DEC-017）。
- 事件日志是唯一真相源（events 表只追加）；其余表是投影。
- Attempt 带 fence（= 该工作项内的第几次尝试）；旧 fence 的写入被拒绝（DEC-014）。
- 交接包区分：已验证事实 / 上一执行者自述 / ACC 推断 / 未知（DEC-014）。
- 额度耗尽（quota_exhausted）是一等失效原因；路由含 wait_for_reset（DEC-016）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = os.environ.get("ACC_DB") or os.path.expanduser("~/.acc/acc.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  product TEXT,
  plan TEXT DEFAULT 'free',
  managed_by TEXT DEFAULT 'host',        -- host=宿主 Agent 拉起的; user=用户自开的 External 会话
  formats TEXT DEFAULT 'skill',           -- skill / mcp / manual
  role TEXT DEFAULT 'executor',           -- executor / reviewer / both
  capabilities TEXT DEFAULT 'observe,resume',
  note TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS work_items (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  goal TEXT,
  acceptance TEXT,
  status TEXT DEFAULT 'open',             -- open / in_progress / blocked / in_review / done
  reviewer TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  title TEXT,
  external_ref TEXT,
  managed_by TEXT DEFAULT 'user',         -- acc / user
  status TEXT DEFAULT 'active',           -- active / closed
  created_at TEXT,
  closed_at TEXT
);
CREATE TABLE IF NOT EXISTS attempts (
  id TEXT PRIMARY KEY,
  work_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  fence INTEGER NOT NULL,
  status TEXT DEFAULT 'running',          -- running / delivered / failed / cancelled
  note TEXT,
  started_at TEXT,
  ended_at TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  attempt_id TEXT,
  kind TEXT,                              -- file / commit / patch / pr / report / link
  locator TEXT,
  description TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS handoffs (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  from_attempt TEXT,
  to_agent TEXT,
  to_attempt TEXT,
  status TEXT DEFAULT 'draft',            -- draft / delivered / acknowledged / verified
  payload TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS intents (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  attempt_id TEXT,
  action TEXT,
  idem_key TEXT UNIQUE,
  status TEXT DEFAULT 'recorded',         -- recorded / succeeded / failed / unknown
  detail TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT,
  type TEXT,
  work_id TEXT,
  attempt_id TEXT,
  agent_id TEXT,
  actor TEXT,
  payload TEXT
);
"""


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def die(msg: str, code: int = 1) -> "NoReturn":
    print(f"错误：{msg}", file=sys.stderr)
    sys.exit(code)


def db_path() -> str:
    p = os.environ.get("ACC_DB") or DEFAULT_DB
    return os.path.abspath(os.path.expanduser(p))


def connect() -> sqlite3.Connection:
    p = db_path()
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def next_id(conn: sqlite3.Connection, table: str, prefix: str) -> str:
    n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] + 1
    return f"{prefix}-{n}"


def log(conn, type_: str, actor: str, work_id=None, attempt_id=None, agent_id=None, payload=None):
    conn.execute(
        "INSERT INTO events(ts, type, work_id, attempt_id, agent_id, actor, payload) VALUES (?,?,?,?,?,?,?)",
        (now(), type_, work_id, attempt_id, agent_id, actor, json.dumps(payload or {}, ensure_ascii=False)),
    )


def get_row(conn, table: str, key: str, what: str) -> sqlite3.Row:
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (key,)).fetchone()
    if row is None:
        die(f"{what} 不存在：{key}")
    return row


def check_fence(conn, attempt_id: str, fence: int, need_running: bool = True) -> sqlite3.Row:
    a = get_row(conn, "attempts", attempt_id, "Attempt")
    if int(fence) != int(a["fence"]):
        die(
            f"fence 不匹配：{attempt_id} 当前 fence={a['fence']}，收到 {fence}。"
            "拒绝迟到/过期写入（旧执行者不能覆盖新接手者）。"
        )
    if need_running and a["status"] != "running":
        die(f"{attempt_id} 状态为 {a['status']}，不是在运行中的 Attempt，不能再写入。")
    return a


# --------------------------------------------------------------------------- #
# 输出格式
# --------------------------------------------------------------------------- #

def render_handoff_md(h: sqlite3.Row) -> str:
    p = json.loads(h["payload"])
    w = p["work"]
    src = p["from"]
    dst = p["to"]
    lines = [
        f"# 交接包 {h['id']} · {w['id']} {w['title']}",
        "",
        f"- 交接：{src['agent']} / {src['attempt']}（{src['failure']}） → {dst['agent']}（新 Attempt，fence {p['fence']}）",
        f"- 工作项目标：{w['goal'] or '（未填写）'}",
        f"- 验收标准：{w['acceptance'] or '（未填写）'}",
        f"- 交接包状态：{h['status']}",
        "",
        "## 已验证事实（ACC 登记）",
    ]
    if p["facts"]:
        for f in p["facts"]:
            lines.append(f"- [{f['kind']}] `{f['locator']}` — {f['description'] or '（无说明）'}")
    else:
        lines.append("- （无已登记产物）")
    lines += ["", "## 上一执行者自述（未经核实）"]
    if p["self_reports"]:
        lines += [f"- {s}" for s in p["self_reports"]]
    else:
        lines.append("- （无）")
    lines += ["", "## ACC 推断"]
    lines += [f"- {s}" for s in p["inferences"]] or ["- （无）"]
    lines += ["", "## 未知 / 待核实"]
    lines += [f"- {s}" for s in p["unknowns"]] if p["unknowns"] else ["- （无）"]
    lines += ["", "## 建议下一步"]
    lines += [f"{i}. {s}" for i, s in enumerate(p["next_steps"], 1)] if p["next_steps"] else ["- （无）"]
    lines += ["", "## 不要重复做"]
    lines += [f"- {s}" for s in p["do_not_redo"]] if p["do_not_redo"] else ["- （无）"]
    lines += [
        "",
        "---",
        "接手者：先用一句话复述“我理解要做什么”，再运行 `acc handoff ack`；完成后运行 `acc attempt complete`。",
    ]
    return "\n".join(lines)


def print_table(rows, headers):
    if not rows:
        print("（空）")
        return
    widths = [len(h) for h in headers]
    str_rows = []
    for r in rows:
        sr = [str(x) if x is not None else "" for x in r]
        str_rows.append(sr)
        for i, c in enumerate(sr):
            widths[i] = max(widths[i], len(c))
    print("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    for sr in str_rows:
        print("  ".join(sr[i].ljust(widths[i]) for i in range(len(headers))))


# --------------------------------------------------------------------------- #
# 命令实现
# --------------------------------------------------------------------------- #

def cmd_init(args):
    conn = connect()
    conn.commit()
    print(f"ACC 已初始化，数据库：{db_path()}")


def cmd_agent_add(args):
    conn = connect()
    if conn.execute("SELECT 1 FROM agents WHERE id=?", (args.id,)).fetchone():
        die(f"Agent 已存在：{args.id}")
    conn.execute(
        "INSERT INTO agents(id, name, product, plan, managed_by, formats, role, capabilities, note, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (args.id, args.name, args.product, args.plan, args.managed_by, args.formats, args.role,
         args.capabilities, args.note, now()),
    )
    log(conn, "agent.registered", "user", agent_id=args.id,
        payload={"name": args.name, "plan": args.plan, "formats": args.formats, "role": args.role})
    conn.commit()
    print(f"已登记 Agent {args.id}（{args.name}，plan={args.plan}，formats={args.formats}，role={args.role}）")


def cmd_agent_list(args):
    conn = connect()
    rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
    print_table(
        [[r["id"], r["name"], r["product"], r["plan"], r["managed_by"], r["formats"], r["role"], r["capabilities"]] for r in rows],
        ["id", "name", "product", "plan", "managed_by", "formats", "role", "capabilities"],
    )


def cmd_work_create(args):
    conn = connect()
    wid = next_id(conn, "work_items", "W")
    t = now()
    conn.execute(
        "INSERT INTO work_items(id, title, goal, acceptance, status, reviewer, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (wid, args.title, args.goal, args.acceptance, "open", args.reviewer, t, t),
    )
    log(conn, "work.created", "user", work_id=wid, payload={"title": args.title, "reviewer": args.reviewer})
    conn.commit()
    print(f"已创建 {wid}：{args.title}")


def cmd_work_list(args):
    conn = connect()
    rows = conn.execute("SELECT * FROM work_items ORDER BY id").fetchall()
    print_table([[r["id"], r["status"], r["title"], r["reviewer"]] for r in rows], ["id", "status", "title", "reviewer"])


def cmd_session_register(args):
    conn = connect()
    get_row(conn, "agents", args.agent, "Agent")
    sid = next_id(conn, "sessions", "S")
    conn.execute(
        "INSERT INTO sessions(id, agent_id, title, external_ref, managed_by, status, created_at) VALUES (?,?,?,?,?,?,?)",
        (sid, args.agent, args.title, args.ref, args.managed_by, "active", now()),
    )
    log(conn, "session.registered", "user", agent_id=args.agent,
        payload={"session": sid, "managed_by": args.managed_by, "ref": args.ref})
    conn.commit()
    print(f"已登记会话 {sid}（agent={args.agent}，managed_by={args.managed_by}）")


def cmd_session_close(args):
    conn = connect()
    s = get_row(conn, "sessions", args.id, "Session")
    conn.execute("UPDATE sessions SET status='closed', closed_at=? WHERE id=?", (now(), s["id"]))
    log(conn, "session.closed", "user", agent_id=s["agent_id"], payload={"session": s["id"]})
    conn.commit()
    print(f"会话 {s['id']} 已关闭")


def cmd_attempt_start(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    s = get_row(conn, "sessions", args.session, "Session")
    if s["status"] != "active":
        die(f"Session {s['id']} 不是 active 状态。")
    running = conn.execute(
        "SELECT id FROM attempts WHERE work_id=? AND status='running'", (w["id"],)
    ).fetchone()
    if running:
        die(f"工作项 {w['id']} 已有运行中的 Attempt {running['id']}；请先 complete / fail 它。")
    n = conn.execute("SELECT COALESCE(MAX(attempt_no), 0) FROM attempts WHERE work_id=?", (w["id"],)).fetchone()[0] + 1
    aid = next_id(conn, "attempts", "A")
    conn.execute(
        "INSERT INTO attempts(id, work_id, session_id, agent_id, attempt_no, fence, status, note, started_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (aid, w["id"], s["id"], s["agent_id"], n, n, "running", args.note, now()),
    )
    conn.execute("UPDATE work_items SET status='in_progress', updated_at=? WHERE id=?", (now(), w["id"]))
    log(conn, "attempt.started", s["agent_id"], work_id=w["id"], attempt_id=aid, agent_id=s["agent_id"],
        payload={"session": s["id"], "attempt_no": n, "fence": n})
    conn.commit()
    print(f"已开始 {aid}（work={w['id']}，agent={s['agent_id']}，session={s['id']}，fence={n}）")


def cmd_attempt_progress(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    log(conn, "attempt.progress", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"note": args.note, "source": "agent_self_report"})
    conn.commit()
    print(f"已记录进度（Agent 自述）：{args.note}")


def cmd_attempt_artifact(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    art = next_id(conn, "artifacts", "ART")
    conn.execute(
        "INSERT INTO artifacts(id, work_id, attempt_id, kind, locator, description, created_at) VALUES (?,?,?,?,?,?,?)",
        (art, a["work_id"], a["id"], args.kind, args.locator, args.desc, now()),
    )
    log(conn, "artifact.added", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"artifact": art, "kind": args.kind, "locator": args.locator})
    conn.commit()
    print(f"已登记产物 {art}：[{args.kind}] {args.locator}")


def cmd_attempt_fail(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    conn.execute("UPDATE attempts SET status='failed', ended_at=?, note=? WHERE id=?",
                 (now(), f"{args.reason}: {args.detail}" if args.detail else args.reason, a["id"]))
    conn.execute("UPDATE work_items SET status='blocked', updated_at=? WHERE id=?", (now(), a["work_id"]))
    log(conn, "attempt.failed", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"reason": args.reason, "detail": args.detail})
    if args.reason == "quota_exhausted":
        log(conn, "quota.exhausted", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
            payload={"detail": args.detail})
    conn.commit()
    print(f"已记录失效：{a['id']}（{args.reason}）。工作项 {a['work_id']} → blocked。")
    print(f"下一步：acc route --work {a['work_id']}；然后 acc handoff prepare --work {a['work_id']} --from-attempt {a['id']} --to-agent <接手 Agent>")


def cmd_attempt_complete(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    conn.execute("UPDATE attempts SET status='delivered', ended_at=?, note=? WHERE id=?",
                 (now(), args.summary, a["id"]))
    conn.execute("UPDATE work_items SET status='in_review', updated_at=? WHERE id=?", (now(), a["work_id"]))
    log(conn, "attempt.completed", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"summary": args.summary, "source": "agent_self_report"})
    conn.commit()
    print(f"已标记 {a['id']} 为 delivered（自述完成）；工作项 {a['work_id']} → in_review，等待验收。")


def cmd_route(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    failed = conn.execute(
        "SELECT * FROM attempts WHERE work_id=? AND status='failed' ORDER BY attempt_no DESC LIMIT 1", (w["id"],)
    ).fetchone()
    if failed is None:
        print(f"工作项 {w['id']} 没有失效的 Attempt，无需路由。")
        return
    candidates = conn.execute(
        "SELECT id, name FROM agents WHERE role IN ('executor','both') AND id != ? ORDER BY id", (failed["agent_id"],)
    ).fetchall()
    print(f"路由建议（{w['id']}，失效尝试 {failed['id']} / {failed['agent_id']}，原因：{failed['note']}）")
    print(f"  1. 同会话换模型        — 仅当该会话由 ACC 管理（Managed）时可用；本例 managed_by 见 session {failed['session_id']}")
    print(f"  2. 同 Agent 新会话     — 需该 Agent 仍有额度；否则只能等重置")
    if candidates:
        print("  3. 换 Agent            — 可切换的免费套餐执行者：" + "、".join(f"{c['id']}（{c['name']}）" for c in candidates))
    else:
        print("  3. 换 Agent            — 当前没有其他可用的执行者")
    print(f"  4. wait_for_reset      — 等待 {failed['agent_id']} 的免费额度重置后再开新会话（豆包工作签到额度按日重置）")
    print("  5. 人工桥接            — 始终可用（把交接包粘贴给任一 Agent）")
    print(f"提示：若选择换 Agent，运行 acc handoff prepare --work {w['id']} --from-attempt {failed['id']} --to-agent <Agent>")


def cmd_handoff_prepare(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    a = get_row(conn, "attempts", args.from_attempt, "Attempt")
    if a["work_id"] != w["id"]:
        die(f"Attempt {a['id']} 不属于工作项 {w['id']}。")
    if a["status"] != "failed":
        die(f"Attempt {a['id']} 状态为 {a['status']}，只有 failed 的尝试才能生成交接包。")
    to_agent = get_row(conn, "agents", args.to_agent, "Agent")
    if to_agent["id"] == a["agent_id"]:
        die("接手 Agent 不能与失效 Agent 相同；同 Agent 续接请直接开新会话。")

    arts = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
    facts = [{"kind": x["kind"], "locator": x["locator"], "description": x["description"], "attempt": x["attempt_id"]}
             for x in arts]
    reports = []
    for e in conn.execute(
        "SELECT payload FROM events WHERE attempt_id=? AND type='attempt.progress' ORDER BY seq", (a["id"],)
    ).fetchall():
        reports.append(json.loads(e["payload"]).get("note", ""))
    reason = a["note"] or "failed"
    inferences = [
        f"上一尝试 {a['id']} 由 {a['agent_id']} 执行，因 {reason} 失效；工作项当前状态为 blocked。",
        "未观察到该工作项的 attempt.completed 事件，因此按 ACC 规则推断：验收标准尚未全部满足。",
    ]
    unknowns = args.unknown or ["接手后需自行核对上述产物的当前状态与完整性（ACC 无法验证文件内容）。"]
    next_steps = args.next or [
        "阅读“已验证事实”中的产物，核对与验收标准的差距。",
        "在“不要重复做”的范围内完成剩余工作，并把新产物用 acc attempt artifact 登记。",
        "完成后运行 acc attempt complete 回报结果，等待验收。",
    ]
    do_not_redo = args.do_not_redo or []
    fence = conn.execute("SELECT COALESCE(MAX(fence),0) FROM attempts WHERE work_id=?", (w["id"],)).fetchone()[0] + 1

    hid = next_id(conn, "handoffs", "H")
    payload = {
        "handoff_id": hid,
        "work": {"id": w["id"], "title": w["title"], "goal": w["goal"], "acceptance": w["acceptance"]},
        "from": {"agent": a["agent_id"], "attempt": a["id"], "session": a["session_id"], "failure": reason},
        "to": {"agent": to_agent["id"]},
        "fence": fence,
        "facts": facts,
        "self_reports": reports,
        "inferences": inferences,
        "unknowns": unknowns,
        "next_steps": next_steps,
        "do_not_redo": do_not_redo,
    }
    t = now()
    conn.execute(
        "INSERT INTO handoffs(id, work_id, from_attempt, to_agent, status, payload, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (hid, w["id"], a["id"], to_agent["id"], "draft", json.dumps(payload, ensure_ascii=False, indent=2), t, t),
    )
    log(conn, "handoff.prepared", "acc", work_id=w["id"], attempt_id=a["id"], agent_id=to_agent["id"],
        payload={"handoff": hid, "to_agent": to_agent["id"], "fence": fence})
    conn.commit()
    print(f"已生成交接包 {hid}（draft，目标 {to_agent['id']}，fence={fence}）")
    print(f"查看：acc handoff show --id {hid} --format md")
    print(f"接手者 {to_agent['id']} 开好新会话后：acc attempt start --work {w['id']} --session <S-id>，再 acc handoff deliver --id {hid} --to-attempt <A-id>")


def cmd_handoff_show(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if args.format == "json":
        print(json.dumps(json.loads(h["payload"]), ensure_ascii=False, indent=2))
    else:
        print(render_handoff_md(h))


def cmd_handoff_deliver(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if h["status"] != "draft":
        die(f"Handoff {h['id']} 状态为 {h['status']}，只有 draft 才能 deliver。")
    a = get_row(conn, "attempts", args.to_attempt, "Attempt")
    if a["work_id"] != h["work_id"]:
        die(f"Attempt {a['id']} 不属于工作项 {h['work_id']}。")
    if a["agent_id"] != h["to_agent"]:
        die(f"Attempt {a['id']} 的 agent 为 {a['agent_id']}，与交接包目标 {h['to_agent']} 不一致。")
    if a["status"] != "running":
        die(f"Attempt {a['id']} 状态为 {a['status']}，不是 running。")
    conn.execute("UPDATE handoffs SET to_attempt=?, status='delivered', updated_at=? WHERE id=?", (a["id"], now(), h["id"]))
    log(conn, "handoff.delivered", "acc", work_id=h["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"handoff": h["id"], "to_attempt": a["id"]})
    conn.commit()
    print(f"交接包 {h['id']} 已投递给 {a['agent_id']} / {a['id']}（delivered）。等待接手者确认。")


def cmd_handoff_ack(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if h["status"] != "delivered":
        die(f"Handoff {h['id']} 状态为 {h['status']}，只有 delivered 才能 ack。")
    a = check_fence(conn, args.attempt, args.fence)
    if a["id"] != h["to_attempt"]:
        die(f"ack 的 Attempt {a['id']} 不是交接包的接手 Attempt {h['to_attempt']}。")
    conn.execute("UPDATE handoffs SET status='acknowledged', updated_at=? WHERE id=?", (now(), h["id"]))
    log(conn, "handoff.acknowledged", a["agent_id"], work_id=h["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"handoff": h["id"], "note": args.note, "source": "agent_self_report"})
    conn.commit()
    print(f"{a['agent_id']} 已确认接手 {h['id']}：“{args.note}”")


def cmd_handoff_verify(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if h["status"] != "acknowledged":
        die(f"Handoff {h['id']} 状态为 {h['status']}，只有 acknowledged 才能 verify。")
    w = get_row(conn, "work_items", h["work_id"], "工作项")
    conn.execute("UPDATE handoffs SET status='verified', updated_at=? WHERE id=?", (now(), h["id"]))
    conn.execute("UPDATE work_items SET status='done', updated_at=? WHERE id=?", (now(), w["id"]))
    log(conn, "handoff.verified", args.agent, work_id=w["id"], attempt_id=h["to_attempt"], agent_id=args.agent,
        payload={"handoff": h["id"], "note": args.note})
    log(conn, "work.done", args.agent, work_id=w["id"], agent_id=args.agent, payload={"note": args.note})
    conn.commit()
    print(f"{args.agent} 已验收 {h['id']}；工作项 {w['id']} → done。")
    if w["reviewer"] and w["reviewer"] != args.agent:
        print(f"提示：工作项登记的验收人是 {w['reviewer']}，当前验收人为 {args.agent}。")


def cmd_inbox(args):
    conn = connect()
    rows = conn.execute(
        "SELECT h.*, w.title FROM handoffs h JOIN work_items w ON w.id = h.work_id "
        "WHERE h.to_agent=? AND h.status != 'verified' ORDER BY h.id",
        (args.agent,),
    ).fetchall()
    if not rows:
        print(f"{args.agent} 的收件箱为空。")
        return
    for h in rows:
        print(f"{h['id']}  [{h['status']}]  {h['work_id']} {h['title']}")
    print("查看交接包：acc handoff show --id <H-id> --format md")


def cmd_events(args):
    conn = connect()
    if args.work:
        rows = conn.execute("SELECT * FROM events WHERE work_id=? ORDER BY seq", (args.work,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
    for e in rows:
        payload = json.loads(e["payload"])
        short = json.dumps(payload, ensure_ascii=False)
        if len(short) > 110:
            short = short[:107] + "..."
        print(f"#{e['seq']:<3} {e['ts']}  {e['type']:<20} actor={e['actor']:<12} {short}")


def cmd_intent_record(args):
    conn = connect()
    get_row(conn, "work_items", args.work, "工作项")
    existing = conn.execute("SELECT * FROM intents WHERE idem_key=?", (args.idem_key,)).fetchone()
    if existing:
        print(f"幂等命中：{existing['id']}（{existing['action']} → {existing['status']}），未重复登记。")
        return
    iid = next_id(conn, "intents", "I")
    t = now()
    conn.execute(
        "INSERT INTO intents(id, work_id, attempt_id, action, idem_key, status, detail, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (iid, args.work, args.attempt, args.action, args.idem_key, "recorded", args.detail, t, t),
    )
    log(conn, "intent.recorded", args.attempt or "acc", work_id=args.work, attempt_id=args.attempt,
        payload={"intent": iid, "action": args.action, "idem_key": args.idem_key})
    conn.commit()
    print(f"已登记副作用意图 {iid}：{args.action}（idem_key={args.idem_key}，status=recorded）。执行后请 settle。")


def cmd_intent_settle(args):
    conn = connect()
    it = get_row(conn, "intents", args.id, "Intent")
    conn.execute("UPDATE intents SET status=?, detail=COALESCE(?, detail), updated_at=? WHERE id=?",
                 (args.outcome, args.detail, now(), it["id"]))
    log(conn, "intent.settled", "acc", work_id=it["work_id"], attempt_id=it["attempt_id"],
        payload={"intent": it["id"], "outcome": args.outcome})
    conn.commit()
    print(f"Intent {it['id']} → {args.outcome}。")
    if args.outcome == "unknown":
        print("outcome 未知 ≠ 失败：禁止自动重试，需人工核对或查询外部状态。")


def cmd_status(args):
    conn = connect()
    if args.work:
        w = get_row(conn, "work_items", args.work, "工作项")
        print(f"{w['id']}  {w['title']}   [{w['status']}]")
        print(f"  目标：{w['goal'] or '（无）'}")
        print(f"  验收：{w['acceptance'] or '（无）'}")
        print(f"  验收人：{w['reviewer'] or '（未指定）'}")
        print("  执行尝试：")
        for a in conn.execute("SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no", (w["id"],)).fetchall():
            print(f"    {a['id']}  {a['agent_id']:<12} {a['session_id']:<4} fence={a['fence']}  {a['status']:<10} {a['note'] or ''}")
        hs = conn.execute("SELECT * FROM handoffs WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        print("  交接：" + ("（无）" if not hs else ""))
        for h in hs:
            print(f"    {h['id']}  [{h['status']}]  {h['from_attempt']} → {h['to_agent']} / {h['to_attempt'] or '（待接手）'}")
        arts = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        print("  产物：" + ("（无）" if not arts else ""))
        for x in arts:
            print(f"    {x['id']}  [{x['kind']}] {x['locator']}  ({x['attempt_id']})")
        last = conn.execute("SELECT * FROM events WHERE work_id=? ORDER BY seq DESC LIMIT 3", (w["id"],)).fetchall()
        print("  最近事件：")
        for e in reversed(last):
            print(f"    #{e['seq']} {e['type']}  {e['ts']}")
    else:
        print(f"数据库：{db_path()}")
        print("Agents：")
        rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
        print_table([[r["id"], r["name"], r["plan"], r["role"], r["formats"]] for r in rows], ["id", "name", "plan", "role", "formats"])
        print("Work items：")
        rows = conn.execute("SELECT * FROM work_items ORDER BY id").fetchall()
        print_table([[r["id"], r["status"], r["title"]] for r in rows], ["id", "status", "title"])


# --------------------------------------------------------------------------- #
# 参数解析
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="acc", description="ACC v0 — 最小 Agent 协调内核（确定性 / 零 LLM / 本地 SQLite）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="初始化数据库").set_defaults(func=cmd_init)

    # agent
    pa = sub.add_parser("agent", help="Agent 登记").add_subparsers(dest="sub", required=True)
    x = pa.add_parser("add"); x.add_argument("--id", required=True); x.add_argument("--name", required=True)
    x.add_argument("--product", default=""); x.add_argument("--plan", default="free")
    x.add_argument("--managed-by", default="host", choices=["host", "user"])
    x.add_argument("--formats", default="skill"); x.add_argument("--role", default="executor", choices=["executor", "reviewer", "both"])
    x.add_argument("--capabilities", default="observe,resume"); x.add_argument("--note", default=None)
    x.set_defaults(func=cmd_agent_add)
    x = pa.add_parser("list"); x.set_defaults(func=cmd_agent_list)

    # work
    pw = sub.add_parser("work", help="工作项").add_subparsers(dest="sub", required=True)
    x = pw.add_parser("create"); x.add_argument("--title", required=True); x.add_argument("--goal", default=None)
    x.add_argument("--acceptance", default=None); x.add_argument("--reviewer", default=None)
    x.set_defaults(func=cmd_work_create)
    x = pw.add_parser("list"); x.set_defaults(func=cmd_work_list)

    # session
    ps = sub.add_parser("session", help="会话").add_subparsers(dest="sub", required=True)
    x = ps.add_parser("register"); x.add_argument("--agent", required=True); x.add_argument("--title", default="")
    x.add_argument("--ref", default=None); x.add_argument("--managed-by", default="user", choices=["acc", "user"])
    x.set_defaults(func=cmd_session_register)
    x = ps.add_parser("close"); x.add_argument("--id", required=True); x.set_defaults(func=cmd_session_close)

    # attempt
    pt = sub.add_parser("attempt", help="执行尝试").add_subparsers(dest="sub", required=True)
    x = pt.add_parser("start"); x.add_argument("--work", required=True); x.add_argument("--session", required=True)
    x.add_argument("--note", default=None); x.set_defaults(func=cmd_attempt_start)
    x = pt.add_parser("progress"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--note", required=True); x.set_defaults(func=cmd_attempt_progress)
    x = pt.add_parser("artifact"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--kind", default="file"); x.add_argument("--locator", required=True); x.add_argument("--desc", default="")
    x.set_defaults(func=cmd_attempt_artifact)
    x = pt.add_parser("fail"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--reason", required=True, choices=["quota_exhausted", "process_exit", "session_closed", "rate_limited", "protocol_error", "other"])
    x.add_argument("--detail", default=None); x.set_defaults(func=cmd_attempt_fail)
    x = pt.add_parser("complete"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--summary", default=""); x.set_defaults(func=cmd_attempt_complete)

    # route / handoff / inbox
    x = sub.add_parser("route", help="根据失效尝试给出续接路径建议"); x.add_argument("--work", required=True)
    x.set_defaults(func=cmd_route)

    ph = sub.add_parser("handoff", help="交接包").add_subparsers(dest="sub", required=True)
    x = ph.add_parser("prepare"); x.add_argument("--work", required=True); x.add_argument("--from-attempt", required=True)
    x.add_argument("--to-agent", required=True)
    x.add_argument("--next", action="append", default=None, help="建议下一步（可多次）")
    x.add_argument("--unknown", action="append", default=None, help="未知/待核实（可多次）")
    x.add_argument("--do-not-redo", action="append", default=None, help="不要重复做（可多次）")
    x.set_defaults(func=cmd_handoff_prepare)
    x = ph.add_parser("show"); x.add_argument("--id", required=True); x.add_argument("--format", default="md", choices=["md", "json"])
    x.set_defaults(func=cmd_handoff_show)
    x = ph.add_parser("deliver"); x.add_argument("--id", required=True); x.add_argument("--to-attempt", required=True)
    x.set_defaults(func=cmd_handoff_deliver)
    x = ph.add_parser("ack"); x.add_argument("--id", required=True); x.add_argument("--attempt", required=True)
    x.add_argument("--fence", type=int, required=True); x.add_argument("--note", required=True)
    x.set_defaults(func=cmd_handoff_ack)
    x = ph.add_parser("verify"); x.add_argument("--id", required=True); x.add_argument("--agent", required=True)
    x.add_argument("--note", default=""); x.set_defaults(func=cmd_handoff_verify)

    x = sub.add_parser("inbox", help="查看某 Agent 待处理的交接包"); x.add_argument("--agent", required=True)
    x.set_defaults(func=cmd_inbox)

    x = sub.add_parser("events", help="查看事件日志"); x.add_argument("--work", default=None); x.set_defaults(func=cmd_events)

    pi = sub.add_parser("intent", help="副作用意图账本").add_subparsers(dest="sub", required=True)
    x = pi.add_parser("record"); x.add_argument("--work", required=True); x.add_argument("--attempt", default=None)
    x.add_argument("--action", required=True); x.add_argument("--idem-key", required=True); x.add_argument("--detail", default="")
    x.set_defaults(func=cmd_intent_record)
    x = pi.add_parser("settle"); x.add_argument("--id", required=True); x.add_argument("--outcome", required=True, choices=["succeeded", "failed", "unknown"])
    x.add_argument("--detail", default=None); x.set_defaults(func=cmd_intent_settle)

    x = sub.add_parser("status", help="总览或单个工作项详情"); x.add_argument("--work", default=None); x.set_defaults(func=cmd_status)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()