#!/usr/bin/env python3
"""ACC v1.19 作用域授权（consent_grants）。

把一次性 pending 审批升级为可复用、可约束、可审计的授权：
- agent_id：具体 Agent 或 '*'；
- action：支持 fnmatch（control.* / approval.* / shell.* / '*'）；
- workspace + allowed_paths + denied_paths：路径边界；
- max_runs / max_spend_usd / expires_at：次数、花费与过期约束。

`acc grant check --consume` 在单事务内校验并扣减额度；`validation` 不扣减。
`acc approval request --auto-grant` 与 `acc control send --auto-grant` 复用同一套判定。
"""
from __future__ import annotations

import fnmatch
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import acc as kernel


def _resolve_path(raw) -> Path:
    return Path(str(raw)).expanduser().resolve()


def _is_under(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def _action_matches(pattern: str, action: str) -> bool:
    p = str(pattern or "").strip().lower()
    a = str(action or "").strip().lower()
    if not p or not a:
        return False
    if p == "*":
        return True
    if fnmatch.fnmatchcase(a, p):
        return True
    if not any(ch in p for ch in "*?[]"):
        return a == p or a.startswith(p + ".")
    return False


def _paths(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    out: list[str] = []
    for item in raw or []:
        s = str(item or "").strip()
        if s:
            out.append(str(_resolve_path(s)))
    return list(dict.fromkeys(out))


def _iso_after_minutes(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=float(minutes))).strftime("%Y-%m-%dT%H:%M:%SZ")


def expire_grants(conn: sqlite3.Connection) -> int:
    ts = kernel.now()
    cur = conn.execute(
        "UPDATE consent_grants SET status='expired', revoked_at=COALESCE(revoked_at, ?),"
        " revoked_reason=COALESCE(revoked_reason, 'expired')"
        " WHERE status='active' AND expires_at IS NOT NULL AND expires_at <= ?",
        (ts, ts),
    )
    return cur.rowcount


def _row_dict(row: sqlite3.Row | dict | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["allowed_paths"] = _paths(d.get("allowed_paths"))
    d["denied_paths"] = _paths(d.get("denied_paths"))
    for key in ("max_runs", "used_runs"):
        if d.get(key) is not None:
            d[key] = int(d[key])
    for key in ("max_spend_usd", "spent_usd"):
        if d.get(key) is not None:
            d[key] = float(d[key])
    if d.get("max_runs") is not None:
        d["remaining_runs"] = max(0, d["max_runs"] - (d.get("used_runs") or 0))
    else:
        d["remaining_runs"] = None
    if d.get("max_spend_usd") is not None:
        d["remaining_spend_usd"] = round(max(0.0, d["max_spend_usd"] - (d.get("spent_usd") or 0.0)), 6)
    else:
        d["remaining_spend_usd"] = None
    return d


def add_grant(conn: sqlite3.Connection, agent_id: str, action: str, *,
              workspace: str = "*", allowed_paths: list[str] | None = None,
              denied_paths: list[str] | None = None, max_runs: int | None = None,
              max_spend_usd: float | None = None, expires_in_minutes: float | None = None,
              expires_at: str | None = None, reason: str = "", created_by: str = "user") -> dict:
    agent_id = str(agent_id or "").strip()
    action = str(action or "").strip()
    if not agent_id:
        raise ValueError("--agent 不能为空")
    if not action:
        raise ValueError("--action 不能为空")
    ws = str(workspace or "*").strip() or "*"
    if ws != "*":
        ws = str(_resolve_path(ws))
    if expires_in_minutes is not None and expires_at:
        raise ValueError("--expires-in 与 --expires-at 只能选一个")
    if expires_in_minutes is not None:
        if float(expires_in_minutes) <= 0:
            raise ValueError("--expires-in 必须大于 0")
        expires_at = _iso_after_minutes(expires_in_minutes)
    if expires_at:
        if kernel.parse_iso_dt(expires_at) <= datetime.now(timezone.utc):
            raise ValueError("--expires-at 必须晚于当前时间")
    if max_runs is not None and int(max_runs) < 0:
        raise ValueError("--max-runs 不能为负")
    if max_spend_usd is not None and float(max_spend_usd) < 0:
        raise ValueError("--max-spend 不能为负")
    allowed = _paths(allowed_paths)
    denied = _paths(denied_paths)
    gid = kernel.next_id(conn, "consent_grants", "GR")
    conn.execute(
        "INSERT INTO consent_grants(id, agent_id, action, workspace, allowed_paths, denied_paths,"
        " max_runs, used_runs, max_spend_usd, spent_usd, status, expires_at, reason, created_by, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (gid, agent_id, action, ws, json.dumps(allowed, ensure_ascii=False),
         json.dumps(denied, ensure_ascii=False),
         int(max_runs) if max_runs is not None else None, 0,
         float(max_spend_usd) if max_spend_usd is not None else None, 0.0,
         "active", expires_at, reason or "", created_by or "user", kernel.now()),
    )
    kernel.log(conn, "grant.created", created_by or "user", agent_id=agent_id, payload={
        "grant": gid, "action": action, "workspace": ws, "allowed_paths": allowed,
        "denied_paths": denied, "max_runs": max_runs, "max_spend_usd": max_spend_usd,
        "expires_at": expires_at, "reason": reason or "",
    })
    conn.commit()
    row = conn.execute("SELECT * FROM consent_grants WHERE id=?", (gid,)).fetchone()
    return _row_dict(row)


def get_grant(conn: sqlite3.Connection, grant_id: str) -> dict | None:
    expire_grants(conn)
    return _row_dict(conn.execute("SELECT * FROM consent_grants WHERE id=?", (grant_id,)).fetchone())


def list_grants(conn: sqlite3.Connection, agent_id: str | None = None, include_inactive: bool = False) -> list[dict]:
    expire_grants(conn)
    sql = "SELECT * FROM consent_grants WHERE 1=1"
    args: list = []
    if agent_id:
        sql += " AND (agent_id=? OR agent_id='*')"
        args.append(agent_id)
    if not include_inactive:
        sql += " AND status='active'"
    sql += " ORDER BY created_at DESC, id DESC"
    return [_row_dict(r) for r in conn.execute(sql, args).fetchall()]


def revoke_grant(conn: sqlite3.Connection, grant_id: str, reason: str = "", by: str = "user") -> dict:
    row = conn.execute("SELECT * FROM consent_grants WHERE id=?", (grant_id,)).fetchone()
    if row is None:
        raise ValueError(f"Grant 不存在：{grant_id}")
    if row["status"] == "revoked":
        return _row_dict(row)
    conn.execute(
        "UPDATE consent_grants SET status='revoked', revoked_at=?, revoked_reason=? WHERE id=?",
        (kernel.now(), reason or "revoked", grant_id),
    )
    kernel.log(conn, "grant.revoked", by, agent_id=row["agent_id"], payload={
        "grant": grant_id, "reason": reason or "revoked",
    })
    conn.commit()
    return _row_dict(conn.execute("SELECT * FROM consent_grants WHERE id=?", (grant_id,)).fetchone())


def guess_workspace(payload, scope: str | None = None) -> str | None:
    """从审批/控制 payload 中猜工作区路径；找不到则返回 None（调用方用 cwd）。"""
    obj = payload
    if isinstance(obj, str) and obj.strip():
        try:
            obj = json.loads(obj)
        except ValueError:
            obj = None
    if isinstance(obj, dict):
        for key in ("workspace", "cwd", "workdir", "repo", "path", "target", "file_path"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    if isinstance(scope, str):
        s = scope.strip()
        if s.startswith(("/", "~")) or (len(s) > 2 and s[1] == ":"):
            return s
    return None


def check_grant(conn: sqlite3.Connection, agent_id: str, action: str, *,
                 workspace: str | None = None, path: str | None = None,
                 cost: float = 0.0, consume: bool = False,
                 enforce_paths: bool = True) -> dict:
    """校验是否存在匹配的 active grant；consume=True 时原子扣减一次/花费。

    enforce_paths=False：只校验 agent/action/workspace/配额，跳过 allowed_paths/denied_paths。
    用于“工作区级门禁”——路径边界由下游（例如 ACP 的逐工具调用校验）单独执行，
    避免 allowed_paths 收窄到子目录时，连 cwd 本身都不在 allowed 里而无法启动。
    """
    expire_grants(conn)
    agent_id = str(agent_id or "").strip()
    action = str(action or "").strip()
    cost = float(cost or 0.0)
    if cost < 0:
        raise ValueError("cost 不能为负")
    req_ws = _resolve_path(workspace or os.getcwd())
    req_path = _resolve_path(path) if path else None
    rows = conn.execute(
        "SELECT * FROM consent_grants WHERE status='active' AND (agent_id=? OR agent_id='*')"
        " ORDER BY CASE WHEN agent_id=? THEN 0 ELSE 1 END, created_at DESC, id DESC",
        (agent_id, agent_id),
    ).fetchall()
    rejections: list[dict] = []
    for row in rows:
        g = _row_dict(row)
        if not _action_matches(g["action"], action):
            rejections.append({"grant": g["id"], "reason": "action_mismatch"})
            continue
        gws = str(g.get("workspace") or "*")
        if gws != "*":
            if not _is_under(req_ws, Path(gws)):
                rejections.append({"grant": g["id"], "reason": "workspace_mismatch"})
                continue
        if enforce_paths and g["denied_paths"]:
            target = req_path or req_ws
            if any(_is_under(target, Path(p)) for p in g["denied_paths"]):
                rejections.append({"grant": g["id"], "reason": "path_denied"})
                continue
        if enforce_paths and g["allowed_paths"]:
            if req_path is None:
                rejections.append({"grant": g["id"], "reason": "path_required"})
                continue
            if not any(_is_under(req_path, Path(p)) for p in g["allowed_paths"]):
                rejections.append({"grant": g["id"], "reason": "path_not_allowed"})
                continue
        if g.get("max_runs") is not None and (g.get("used_runs") or 0) >= g["max_runs"]:
            rejections.append({"grant": g["id"], "reason": "runs_exhausted"})
            continue
        if g.get("max_spend_usd") is not None and (g.get("spent_usd") or 0.0) + cost > g["max_spend_usd"] + 1e-9:
            rejections.append({"grant": g["id"], "reason": "spend_exhausted"})
            continue
        if consume:
            cur = conn.execute(
                "UPDATE consent_grants SET used_runs=used_runs+1, spent_usd=spent_usd+?, last_used_at=?"
                " WHERE id=? AND status='active'"
                " AND (max_runs IS NULL OR used_runs < max_runs)"
                " AND (max_spend_usd IS NULL OR spent_usd + ? <= max_spend_usd + 0.000000001)",
                (cost, kernel.now(), g["id"], cost),
            )
            if cur.rowcount != 1:
                rejections.append({"grant": g["id"], "reason": "concurrent_exhausted"})
                continue
            conn.commit()
        fresh = _row_dict(conn.execute("SELECT * FROM consent_grants WHERE id=?", (g["id"],)).fetchone())
        return {
            "allowed": True,
            "reason": "matched",
            "grant": fresh,
            "agent_id": agent_id,
            "action": action,
            "workspace": str(req_ws),
            "path": str(req_path) if req_path else None,
            "cost": cost,
            "consumed": bool(consume),
        }
    return {
        "allowed": False,
        "reason": "no_matching_grant",
        "agent_id": agent_id,
        "action": action,
        "workspace": str(req_ws),
        "path": str(req_path) if req_path else None,
        "cost": cost,
        "rejections": rejections[:20],
    }


def _print_grant(g: dict, fmt: str = "text") -> None:
    if fmt == "json":
        print(json.dumps(g, ensure_ascii=False, indent=2))
        return
    limits = []
    if g.get("max_runs") is not None:
        limits.append(f"runs {g.get('used_runs', 0)}/{g['max_runs']}")
    if g.get("max_spend_usd") is not None:
        limits.append(f"spend {g.get('spent_usd', 0):.4g}/{g['max_spend_usd']}")
    limits.append(f"expires {g.get('expires_at') or 'never'}")
    print(f"{g['id']} [{g['status']}] {g['agent_id']} · {g['action']} · {g['workspace']} · " + " · ".join(limits))
    if g.get("reason"):
        print(f"  reason: {g['reason']}")
    if g.get("allowed_paths"):
        print("  allow: " + ", ".join(g["allowed_paths"]))
    if g.get("denied_paths"):
        print("  deny: " + ", ".join(g["denied_paths"]))


def cmd_grant_add(args) -> int:
    conn = kernel.connect()
    try:
        try:
            g = add_grant(
                conn, args.agent, args.action,
                workspace=args.workspace or os.getcwd(),
                allowed_paths=args.allow_path or [],
                denied_paths=args.deny_path or [],
                max_runs=args.max_runs, max_spend_usd=args.max_spend,
                expires_in_minutes=args.expires_in, expires_at=args.expires_at,
                reason=args.reason or "", created_by=args.by or "user",
            )
        except ValueError as e:
            kernel.die(str(e))
        _print_grant(g, args.format)
        return 0
    finally:
        conn.close()


def cmd_grant_list(args) -> int:
    conn = kernel.connect()
    try:
        grants = list_grants(conn, agent_id=args.agent, include_inactive=args.all)
        if args.format == "json":
            print(json.dumps({"grants": grants}, ensure_ascii=False, indent=2))
        elif not grants:
            print("没有匹配的授权。")
        else:
            for g in grants:
                _print_grant(g, "text")
        return 0
    finally:
        conn.close()


def cmd_grant_show(args) -> int:
    conn = kernel.connect()
    try:
        g = get_grant(conn, args.id)
        if g is None:
            kernel.die(f"Grant 不存在：{args.id}")
        _print_grant(g, args.format)
        return 0
    finally:
        conn.close()


def cmd_grant_revoke(args) -> int:
    conn = kernel.connect()
    try:
        try:
            g = revoke_grant(conn, args.id, reason=args.reason or "", by=args.by or "user")
        except ValueError as e:
            kernel.die(str(e))
        _print_grant(g, args.format)
        return 0
    finally:
        conn.close()


def cmd_grant_check(args) -> int:
    conn = kernel.connect()
    try:
        try:
            res = check_grant(
                conn, args.agent, args.action, workspace=args.workspace, path=args.path,
                cost=args.cost or 0.0, consume=bool(args.consume),
            )
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif res["allowed"]:
            g = res["grant"]
            print(f"允许：{g['id']} ({g['agent_id']} · {g['action']})"
                  f"{'，已扣减' if res['consumed'] else '，未扣减'}")
            if g.get("remaining_runs") is not None:
                print(f"  剩余次数：{g['remaining_runs']}")
            if g.get("remaining_spend_usd") is not None:
                print(f"  剩余额度：{g['remaining_spend_usd']}")
        else:
            print(f"拒绝：{res['reason']}")
            for r in res.get("rejections") or []:
                print(f"  - {r.get('grant')}: {r.get('reason')}")
        return 0 if res["allowed"] else 1
    finally:
        conn.close()


def add_parser(sub):
    p = sub.add_parser("grant", help="v1.19 作用域授权：按 Agent/动作/工作区/路径/次数/花费/过期约束，可复用审批")
    sp = p.add_subparsers(dest="sub", required=True)

    x = sp.add_parser("add", help="新增一条可复用授权")
    x.add_argument("--agent", required=True, help="Agent ID，或 '*' 表示任意 Agent")
    x.add_argument("--action", required=True, help="动作，支持通配：control.send / control.* / *")
    x.add_argument("--workspace", default=None, help="工作区根（默认当前目录；'*' 表示不限）")
    x.add_argument("--allow-path", action="append", default=None, help="允许路径（可重复；在 workspace 内进一步收窄）")
    x.add_argument("--deny-path", action="append", default=None, help="禁止路径（可重复；优先于 allow）")
    x.add_argument("--max-runs", type=int, default=None, help="最多使用次数（省略不限）")
    x.add_argument("--max-spend", type=float, default=None, help="花费上限 USD（省略不限）")
    x.add_argument("--expires-in", type=float, default=None, help="多少分钟后过期")
    x.add_argument("--expires-at", default=None, help="过期时间 ISO 8601")
    x.add_argument("--reason", default="", help="授权原因")
    x.add_argument("--by", default="user", help="授权人（默认 user）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_grant_add)

    x = sp.add_parser("list", help="列出授权（默认仅 active）")
    x.add_argument("--agent", default=None)
    x.add_argument("--all", action="store_true", help="包含 revoked / expired")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_grant_list)

    x = sp.add_parser("show", help="查看单条授权")
    x.add_argument("--id", required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_grant_show)

    x = sp.add_parser("revoke", help="撤销授权")
    x.add_argument("--id", required=True)
    x.add_argument("--reason", default="")
    x.add_argument("--by", default="user")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_grant_revoke)

    x = sp.add_parser("check", help="校验（可选扣减）一个动作是否被授权；允许返回 0，否则 1")
    x.add_argument("--agent", required=True)
    x.add_argument("--action", required=True)
    x.add_argument("--workspace", default=None)
    x.add_argument("--path", default=None)
    x.add_argument("--cost", type=float, default=0.0)
    x.add_argument("--consume", action="store_true", help="原子扣减一次使用与花费")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_grant_check)
    return p