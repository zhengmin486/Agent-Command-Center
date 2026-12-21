#!/usr/bin/env python3
"""ACC v1.7 本地环境补丁账本（agent_patches）。

记录对 Agent 宿主做的本地补丁：目标文件、期望 sha256、版本基线/版本标记、重打脚本、回滚备份。
`patch check` 与千问观察器每轮扫描会校验补丁是否仍生效；Agent 升级或文件被覆盖时把状态
标为 stale / version_changed / missing 并写入 patch.invalidated 事件，提示重打补丁。
只读外部文件，不改宿主二进制，不调用模型。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import acc as kernel

PATCH_STATUSES = ("active", "verified", "stale", "version_changed", "missing")
INVALID_STATUSES = ("stale", "version_changed", "missing")
_SHA_CACHE: dict[str, tuple] = {}
_SHA_CACHE_LIMIT = 128


def sha256_file(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _SHA_CACHE.get(key)
    if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
        return cached[2]
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    digest = h.hexdigest()
    if len(_SHA_CACHE) >= _SHA_CACHE_LIMIT:
        _SHA_CACHE.pop(next(iter(_SHA_CACHE)), None)
    _SHA_CACHE[key] = (st.st_size, st.st_mtime_ns, digest)
    return digest


def _read_version(marker: str | None) -> tuple[str | None, bool]:
    """版本标记：目录取其 basename（如 .../5.5.0.349），文件取首行非空内容。"""
    if not marker:
        return None, False
    p = Path(marker).expanduser()
    if not p.exists():
        return None, False
    if p.is_dir():
        return p.name, True
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip():
                return line.strip()[:120], True
    except OSError:
        return None, False
    return None, True


def evaluate_patch(row) -> dict:
    """校验一条补丁登记：版本标记 → 目标文件存在 → sha256；辅助件缺失只提示不降级。"""
    target = Path(row["target_path"]).expanduser()
    issues: list[str] = []
    cur_ver, marker_exists = _read_version(row["version_marker"])
    expected_sha = (row["patched_sha256"] or "").lower()
    status = "verified"
    actual_sha = None

    if row["version_marker"] and row["baseline_version"]:
        if not marker_exists:
            status = "version_changed"
            issues.append(f"版本标记不存在：{row['version_marker']}")
        elif cur_ver != row["baseline_version"]:
            status = "version_changed"
            issues.append(
                f"版本标记 {row['version_marker']} 当前版本={cur_ver or '未知'} ≠ 基线={row['baseline_version']}"
            )

    if not target.exists():
        status = "missing"
        issues.append(f"目标文件不存在：{target}")
    else:
        actual_sha = sha256_file(target)
        if actual_sha is None:
            status = "missing"
            issues.append(f"目标文件不可读：{target}")
        elif expected_sha and actual_sha != expected_sha:
            if status == "verified":
                status = "stale"
            issues.append(
                f"目标文件 sha256 变化：当前={actual_sha[:16]}… 期望={expected_sha[:16]}…（升级/回滚/覆盖导致补丁失效）"
            )

    if row["patch_script"] and not Path(row["patch_script"]).expanduser().exists():
        issues.append(f"重打脚本不存在：{row['patch_script']}")
    if row["rollback_backup"] and not Path(row["rollback_backup"]).expanduser().exists():
        issues.append(f"回滚备份不存在：{row['rollback_backup']}")

    if issues:
        hint = ""
        if status in INVALID_STATUSES and row["patch_script"]:
            hint = f"；请重新执行补丁脚本：{row['patch_script']}"
        detail = "；".join(issues) + hint
    else:
        detail = f"目标文件 sha256 匹配；版本={row['baseline_version'] or '未登记'}"
    return {"status": status, "detail": detail, "actual_sha256": actual_sha,
            "current_version": cur_ver, "issues": issues}


def check_patches(conn: sqlite3.Connection, *, agent_id: str | None = None,
                  patch_id: str | None = None, actor: str = "user",
                  emit: bool = True) -> list[dict]:
    """校验补丁并把状态/事件写回 DB（不 commit，由调用方提交）。"""
    sql = "SELECT * FROM agent_patches WHERE 1=1"
    params: list = []
    if agent_id:
        sql += " AND agent_id=?"
        params.append(agent_id)
    if patch_id:
        sql += " AND id=?"
        params.append(patch_id)
    sql += " ORDER BY id"
    rows = conn.execute(sql, tuple(params)).fetchall()
    results = []
    ts = kernel.now()
    for row in rows:
        ev = evaluate_patch(row)
        prev = row["status"]
        status = ev["status"]
        changed = prev != status
        if changed or row["last_check_detail"] != ev["detail"] or row["last_check_at"] is None:
            conn.execute(
                "UPDATE agent_patches SET status=?, last_check_at=?, last_check_detail=?, updated_at=? WHERE id=?",
                (status, ts, ev["detail"], ts, row["id"]),
            )
        emitted = False
        if changed and emit:
            ev_type = "patch.verified" if status == "verified" else "patch.invalidated"
            kernel.log(conn, ev_type, actor, agent_id=row["agent_id"], payload={
                "patch": row["id"], "name": row["name"], "agent": row["agent_id"],
                "previous": prev, "status": status, "target_path": row["target_path"],
                "baseline_version": row["baseline_version"], "current_version": ev["current_version"],
                "detail": ev["detail"], "patch_script": row["patch_script"],
            })
            emitted = True
        results.append({
            "id": row["id"], "agent_id": row["agent_id"], "name": row["name"],
            "status": status, "previous": prev, "changed": changed, "event_emitted": emitted,
            "detail": ev["detail"], "issues": ev["issues"],
            "target_path": row["target_path"], "baseline_version": row["baseline_version"],
            "current_version": ev["current_version"], "actual_sha256": ev["actual_sha256"],
            "patch_script": row["patch_script"], "last_check_at": ts,
        })
    return results


def cmd_patch_add(args):
    conn = kernel.connect()
    try:
        if conn.execute("SELECT id FROM agents WHERE id=?", (args.agent,)).fetchone() is None:
            kernel.die(f"Agent {args.agent} 未登记；请先 acc agent add --id {args.agent} --name <名称>。")
        if conn.execute("SELECT id FROM agent_patches WHERE agent_id=? AND name=?",
                        (args.agent, args.name)).fetchone() is not None:
            kernel.die(f"Agent {args.agent} 已登记同名补丁 {args.name}；请换 --name 或先 acc patch remove。")
        target = Path(args.target).expanduser()
        expected = (args.patched_sha256 or "").strip().lower()
        if expected:
            if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
                kernel.die("--patched-sha256 需要 64 位十六进制 sha256。")
        else:
            if not target.is_file():
                kernel.die(f"目标文件不存在：{target}；无法计算 patched_sha256，请检查 --target 或显式传 --patched-sha256。")
            expected = sha256_file(target)
            if not expected:
                kernel.die(f"目标文件不可读：{target}")
        baseline_sha = (args.baseline_sha256 or "").strip().lower() or None
        if baseline_sha and (len(baseline_sha) != 64 or any(c not in "0123456789abcdef" for c in baseline_sha)):
            kernel.die("--baseline-sha256 需要 64 位十六进制 sha256。")
        pid = kernel.next_id(conn, "agent_patches", "P")
        ts = kernel.now()
        conn.execute(
            "INSERT INTO agent_patches(id,agent_id,name,target_path,baseline_version,version_marker,"
            "patched_sha256,baseline_sha256,patch_script,rollback_backup,idempotent_check,status,"
            "last_check_at,last_check_detail,note,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, args.agent, args.name, str(target), args.baseline_version, args.version_marker,
             expected, baseline_sha, args.patch_script, args.rollback_backup, args.idempotent_check,
             "active", None, None, args.note, ts, ts),
        )
        row = conn.execute("SELECT * FROM agent_patches WHERE id=?", (pid,)).fetchone()
        ev = evaluate_patch(row)
        conn.execute(
            "UPDATE agent_patches SET status=?, last_check_at=?, last_check_detail=?, updated_at=? WHERE id=?",
            (ev["status"], ts, ev["detail"], ts, pid),
        )
        kernel.log(conn, "patch.registered", "user", agent_id=args.agent, payload={
            "patch": pid, "name": args.name, "agent": args.agent, "target_path": str(target),
            "patched_sha256": expected, "baseline_version": args.baseline_version,
            "version_marker": args.version_marker, "status": ev["status"], "detail": ev["detail"],
            "patch_script": args.patch_script, "rollback_backup": args.rollback_backup,
        })
        conn.commit()
        out = {"id": pid, "agent_id": args.agent, "name": args.name, "status": ev["status"],
               "detail": ev["detail"], "target_path": str(target), "baseline_version": args.baseline_version,
               "version_marker": args.version_marker, "patched_sha256": expected,
               "baseline_sha256": baseline_sha, "patch_script": args.patch_script,
               "rollback_backup": args.rollback_backup, "idempotent_check": args.idempotent_check,
               "note": args.note}
        if args.format == "json":
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"已登记补丁 {pid}（agent={args.agent}，name={args.name}）→ {ev['status']}")
            print(f"  目标：{target}")
            print(f"  校验：{ev['detail']}")
            if ev["status"] != "verified":
                print("  注意：补丁当前未处于生效状态，请核对目标文件/版本后重新应用。")
    finally:
        conn.close()


def cmd_patch_list(args):
    conn = kernel.connect()
    try:
        sql = "SELECT * FROM agent_patches"
        params: list = []
        if args.agent:
            sql += " WHERE agent_id=?"
            params.append(args.agent)
        sql += " ORDER BY id"
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
        if args.format == "json":
            print(json.dumps({"patches": rows}, ensure_ascii=False, indent=2))
        else:
            if not rows:
                print("（没有登记的补丁）")
            for r in rows:
                print(f"{r['id']} [{r['status']}] {r['agent_id']} / {r['name']}  version={r['baseline_version'] or '-'}")
                print(f"  目标：{r['target_path']}")
                if r["patch_script"]:
                    print(f"  重打脚本：{r['patch_script']}")
                if r["rollback_backup"]:
                    print(f"  回滚备份：{r['rollback_backup']}")
                print(f"  最近校验：{r['last_check_at'] or '-'} {r['last_check_detail'] or ''}")
    finally:
        conn.close()


def cmd_patch_check(args):
    conn = kernel.connect()
    try:
        if args.id and conn.execute("SELECT id FROM agent_patches WHERE id=?", (args.id,)).fetchone() is None:
            kernel.die(f"补丁 {args.id} 不存在。")
        results = check_patches(conn, agent_id=args.agent, patch_id=args.id, actor="user")
        conn.commit()
        invalidated = [r for r in results if r["status"] in INVALID_STATUSES]
        if args.format == "json":
            print(json.dumps({"checked": len(results), "invalidated": invalidated, "patches": results},
                             ensure_ascii=False, indent=2))
        else:
            print(f"已校验 {len(results)} 条补丁；失效 {len(invalidated)} 条。")
            for r in results:
                flag = "→" if r["changed"] else " "
                print(f"  {flag} {r['id']} [{r['status']}] {r['agent_id']} / {r['name']}")
                if r["status"] != "verified":
                    print(f"      {r['detail']}")
    finally:
        conn.close()


def cmd_patch_remove(args):
    conn = kernel.connect()
    try:
        row = conn.execute("SELECT * FROM agent_patches WHERE id=?", (args.id,)).fetchone()
        if row is None:
            kernel.die(f"补丁 {args.id} 不存在。")
        conn.execute("DELETE FROM agent_patches WHERE id=?", (args.id,))
        kernel.log(conn, "patch.removed", "user", agent_id=row["agent_id"], payload={
            "patch": row["id"], "name": row["name"], "agent": row["agent_id"], "target_path": row["target_path"],
        })
        conn.commit()
        print(f"已移除补丁登记 {args.id}（{row['name']}）；外部文件未改动。")
    finally:
        conn.close()


def add_parser(sub):
    p = sub.add_parser("patch", help="本地环境补丁账本：登记 Agent 宿主补丁；升级/覆盖后自动校验失效并提示重打")
    sp = p.add_subparsers(dest="sub", required=True)

    x = sp.add_parser("add", help="登记一条本地补丁（目标文件 + 期望 sha256 + 版本基线 + 重打脚本/回滚备份）")
    x.add_argument("--agent", required=True, help="已登记的 Agent ID（如 qianwen）")
    x.add_argument("--name", required=True, help="补丁名称（同一 Agent 内唯一）")
    x.add_argument("--target", required=True, help="被补丁的目标文件路径")
    x.add_argument("--baseline-version", default=None, help="打补丁时的 Agent 版本（如 5.5.0.349）")
    x.add_argument("--version-marker", default=None, help="版本标记路径：目录取其 basename，文件取首行内容")
    x.add_argument("--patched-sha256", default=None, help="补丁后目标文件 sha256（省略则对当前 --target 计算）")
    x.add_argument("--baseline-sha256", default=None, help="补丁前原始文件 sha256（可选，用于核对回滚）")
    x.add_argument("--patch-script", default=None, help="可重复执行的补丁脚本路径（升级后重打用）")
    x.add_argument("--rollback-backup", default=None, help="回滚备份文件路径")
    x.add_argument("--idempotent-check", default=None, help="幂等自检方式说明/命令（可选）")
    x.add_argument("--note", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_patch_add)

    x = sp.add_parser("list", help="列出补丁登记")
    x.add_argument("--agent", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_patch_list)

    x = sp.add_parser("check", help="校验补丁是否仍生效（版本基线/sha256/目标文件/辅助件）")
    x.add_argument("--agent", default=None)
    x.add_argument("--id", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_patch_check)

    x = sp.add_parser("remove", help="移除补丁登记（不改外部文件）")
    x.add_argument("--id", required=True)
    x.set_defaults(func=cmd_patch_remove)
    return p