#!/usr/bin/env python3
"""ACC v1.13 项目入口自动注入/自检（`acc integrate install|status|uninstall`）。

向项目入口文件写入极短受管块 `ACC:ENTRY`（只放触发指令，不放交接内容）：
- `AGENTS.md`：总是写入（不存在则创建）；
- `CLAUDE.md`、`.workbuddy/memory/MEMORY.md`、`.workbuddy-ai/memory/MEMORY.md`：仅当文件已存在时更新。

边界：本模块不修改任何宿主 Agent 二进制/全局 skill；桌面 UI 类 Agent 无法被可靠注入时，
依赖入口提示词与 daemon 旁路自动写，`integrate status` 只如实报告。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

import acc_handoff_collect as hc
import acc_runtime as rt

ACC_ENTRY_START = "<!-- ACC:ENTRY:START -->"
ACC_ENTRY_END = "<!-- ACC:ENTRY:END -->"
USAGE_HINTS = ("acc handoff", "acc runtime", "acc.py handoff", "acc.py runtime")


def _resolve_repo(repo) -> Path:
    p = Path(repo).expanduser()
    try:
        p = p.resolve()
    except Exception:
        pass
    if not p.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{p}")
    return p


def entry_block(repo: Path | None = None, since_hours: int = 72) -> str:
    return "\n".join([
        ACC_ENTRY_START,
        "## ACC 项目接入（受管块，由 `acc integrate install` 生成，请勿手工修改）",
        "",
        "- 接手开发前：`acc handoff resume --repo .`（读 `.acc/HANDOFF.md`，已包含改动/原因/下一步/校验）。",
        "- 日常运行默认不要每轮读 ACC；遇到异常、限流、规则不确定时：`acc runtime brief --repo . --topic <主题>`。",
        "- 踩坑/新规则/修复后：`acc runtime note --repo . --kind pitfall|rule|fixed|open --text \"<一句话>\"`。",
        "- 变更后刷新交接：`acc handoff auto --repo . --once`（或 daemon `--handoff-repo .` 自动刷新）。",
        ACC_ENTRY_END,
    ])


def entry_targets(repo: Path) -> list[tuple[Path, str, bool]]:
    """返回 (path, rel, always)。AGENTS.md 总是处理；其余入口仅在文件已存在时处理。"""
    out = [(repo / "AGENTS.md", "AGENTS.md", True)]
    for rel in ("CLAUDE.md", ".workbuddy/memory/MEMORY.md", ".workbuddy-ai/memory/MEMORY.md"):
        p = repo / rel
        out.append((p, rel, False))
    return out


def has_entry_block(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return ACC_ENTRY_START in text and ACC_ENTRY_END in text


def _upsert_block(content: str, block: str) -> tuple[str, str]:
    content = content or ""
    if ACC_ENTRY_START in content and ACC_ENTRY_END in content:
        s = content.index(ACC_ENTRY_START)
        e = content.index(ACC_ENTRY_END, s) + len(ACC_ENTRY_END)
        new = content[:s] + block + content[e:]
        status = "unchanged" if new == content else "updated"
        return new, status
    stripped = content.lstrip("\n")
    new = block + ("\n\n" + stripped if stripped else "\n")
    return new, "inserted"


def _remove_block(content: str) -> tuple[str, bool]:
    if ACC_ENTRY_START not in content or ACC_ENTRY_END not in content:
        return content, False
    s = content.index(ACC_ENTRY_START)
    e = content.index(ACC_ENTRY_END, s) + len(ACC_ENTRY_END)
    new = (content[:s] + content[e:]).lstrip("\n")
    if new and not new.endswith("\n"):
        new += "\n"
    return new, True


def install(repo: Path, refresh: bool = True, write: bool = True) -> dict:
    repo = _resolve_repo(repo)
    block = entry_block(repo)
    files = []
    for path, rel, always in entry_targets(repo):
        exists = path.is_file()
        if not always and not exists:
            files.append({"path": str(path), "rel": rel, "action": "skipped_missing"})
            continue
        content = path.read_text(encoding="utf-8", errors="ignore") if exists else ""
        new, status = _upsert_block(content, block)
        if write and status != "unchanged":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(new, encoding="utf-8")
        files.append({"path": str(path), "rel": rel, "action": status,
                      "created": not exists})
    res = {"ok": True, "repo": str(repo), "block": "ACC:ENTRY", "files": files}
    if refresh:
        try:
            res["handoff"] = hc.refresh_snapshot(repo, agents_md=False, force=False)
        except Exception as e:
            res["handoff"] = {"error": str(e)}
        try:
            res["runtime"] = rt.refresh_runtime(repo, force=False)
        except Exception as e:
            res["runtime"] = {"error": str(e)}
    res["note"] = "未修改宿主 Agent 二进制/全局 skill；桌面 UI 类宿主无法被可靠注入，依赖入口提示词与旁路自动写。"
    return res


def uninstall(repo: Path) -> dict:
    repo = _resolve_repo(repo)
    files = []
    for path, rel, _always in entry_targets(repo):
        if not path.is_file():
            files.append({"rel": rel, "action": "skipped_missing"})
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            files.append({"rel": rel, "action": "error"})
            continue
        new, changed = _remove_block(content)
        if changed:
            path.write_text(new, encoding="utf-8")
            files.append({"rel": rel, "action": "removed"})
        else:
            files.append({"rel": rel, "action": "absent"})
    return {"ok": True, "repo": str(repo), "files": files}


def _age_hours(iso_text: str | None) -> float | None:
    if not iso_text:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_text).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return round((datetime.now().astimezone() - dt).total_seconds() / 3600.0, 2)
    except Exception:
        return None


def _dir_usage_hits(dirs: list[Path], cutoff_ts: float, max_hits: int = 5) -> dict:
    hits = []
    total = 0
    scanned = 0
    for d in dirs:
        if not d.is_dir():
            continue
        try:
            files = [f for f in d.rglob("*") if f.is_file() and f.suffix in (".md", ".jsonl", ".log")]
        except Exception:
            continue
        files.sort(key=lambda f: _safe_mtime(f), reverse=True)
        for f in files[:200]:
            try:
                if f.stat().st_mtime < cutoff_ts:
                    continue
                if f.stat().st_size > 2 * 1024 * 1024:
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            scanned += 1
            for hint in USAGE_HINTS:
                c = text.count(hint)
                if c:
                    total += c
                    if len(hits) < max_hits:
                        hits.append({"file": f.name, "hint": hint, "count": c,
                                     "mtime": datetime.fromtimestamp(f.stat().st_mtime).astimezone().isoformat(timespec="seconds")})
                    break
    return {"hits": total, "files_scanned": scanned, "examples": hits}


def _safe_mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _usage_dirs(repo: Path) -> list[Path]:
    dirs = [mdir for _, mdir in hc._memory_dirs(repo) if mdir.is_dir()]
    for home in (
        Path(os.environ.get("ACC_WORKBUDDY_HOME") or (Path.home() / ".workbuddy")),
        Path(os.environ.get("ACC_WORKBUDDY_AI_HOME") or (Path.home() / ".workbuddy-ai")),
    ):
        try:
            for pdir in hc._workbuddy_project_dirs(home, repo):
                if pdir.is_dir():
                    dirs.append(pdir)
        except Exception:
            pass
    return dirs


def status(repo: Path, days: int = 7) -> dict:
    repo = _resolve_repo(repo)
    cutoff_ts = datetime.now().astimezone().timestamp() - days * 86400
    files = []
    entry_ok = False
    for path, rel, _always in entry_targets(repo):
        exists = path.is_file()
        managed = has_entry_block(path) if exists else False
        if rel == "AGENTS.md":
            entry_ok = managed
        files.append({"rel": rel, "exists": exists, "managed": managed,
                      "chars": path.stat().st_size if exists else 0})
    md_path, json_path, notes_path = rt.runtime_paths(repo)
    handoff_md = repo / ".acc" / "HANDOFF.md"
    handoff_json = repo / ".acc" / "HANDOFF.json"
    handoff = {"exists": handoff_md.is_file() and handoff_json.is_file()}
    if handoff["exists"]:
        try:
            hj = json.loads(handoff_json.read_text(encoding="utf-8"))
            handoff.update({
                "generated_at": hj.get("generated_at"),
                "age_hours": _age_hours(hj.get("generated_at")),
                "snapshot_version": hj.get("version"),
                "chars": len(handoff_md.read_text(encoding="utf-8", errors="ignore")),
                "verification_counts": (hj.get("verification") or {}).get("counts") or {},
            })
        except Exception as e:
            handoff["error"] = str(e)
    runtime = {"exists": md_path.is_file() and json_path.is_file(),
               "notes_jsonl": notes_path.is_file()}
    if runtime["exists"]:
        try:
            rj = json.loads(json_path.read_text(encoding="utf-8"))
            runtime.update({
                "generated_at": rj.get("generated_at"),
                "age_hours": _age_hours(rj.get("generated_at")),
                "counts": rj.get("counts") or {},
                "chars": len(md_path.read_text(encoding="utf-8", errors="ignore")),
            })
        except Exception as e:
            runtime["error"] = str(e)
    usage = _dir_usage_hits(_usage_dirs(repo), cutoff_ts)
    skill_candidates = [
        Path.home() / ".claude" / "skills" / "acc" / "SKILL.md",
        Path.home() / "Doubao" / "skills" / "acc" / "SKILL.md",
        Path.home() / "skills" / "acc" / "SKILL.md",
    ]
    host_skill = {
        "found": any(p.is_file() for p in skill_candidates),
        "paths": [str(p) for p in skill_candidates if p.is_file()],
    }
    checks = [
        {"name": "entry_block", "ok": entry_ok,
         "detail": "AGENTS.md 含 ACC:ENTRY 受管块" if entry_ok else "AGENTS.md 缺少 ACC:ENTRY，运行 acc integrate install --repo ."},
        {"name": "handoff", "ok": handoff["exists"],
         "detail": "交接包存在" if handoff["exists"] else "缺少 .acc/HANDOFF.md/.json，运行 acc handoff snapshot --repo ."},
        {"name": "runtime", "ok": runtime["exists"],
         "detail": "运行态轻记忆存在" if runtime["exists"] else "缺少 .acc/RUNTIME.md/.json，运行 acc runtime refresh --repo ."},
        {"name": "recent_usage", "ok": usage["hits"] > 0,
         "detail": f"最近 {days} 天会话/记忆出现 {usage['hits']} 次 ACC 调用提示"},
    ]
    core_ok = entry_ok and handoff["exists"] and runtime["exists"]
    return {
        "ok": core_ok,
        "repo": str(repo),
        "files": files,
        "entry_ok": entry_ok,
        "handoff": handoff,
        "runtime": runtime,
        "recent_usage": {"days": days, **usage},
        "host_skill": host_skill,
        "checks": checks,
        "boundary": "写可全自动；读只能入口触发+按需调用；桌面 UI 类宿主不能假装自动执行 ACC。",
    }


def render_status_text(res: dict) -> str:
    lines = [f"ACC 接入自检 · {res['repo']} · {'就绪' if res['ok'] else '未就绪'}"]
    for f in res.get("files") or []:
        mark = "✓" if f.get("managed") else ("·" if f.get("exists") else "×")
        lines.append(f"  {mark} {f['rel']}（存在={f.get('exists')} 受管={f.get('managed')}）")
    for c in res.get("checks") or []:
        lines.append(f"  [{'OK' if c['ok'] else '!!'}] {c['name']}: {c['detail']}")
    h = res.get("handoff") or {}
    if h.get("exists"):
        lines.append(f"  交接包：{h.get('generated_at')}（{h.get('chars', 0)} 字符，快照 v{h.get('snapshot_version')}）")
    r = res.get("runtime") or {}
    if r.get("exists"):
        c = r.get("counts") or {}
        lines.append(f"  运行记忆：{r.get('generated_at')}（{r.get('chars', 0)} 字符，"
                     f"open {c.get('open', 0)} / rule {c.get('rule', 0)} / pitfall {c.get('pitfall', 0)} / fixed {c.get('fixed', 0)}）")
    u = res.get("recent_usage") or {}
    lines.append(f"  最近 {u.get('days')} 天使用迹象：{u.get('hits', 0)} 次（扫描 {u.get('files_scanned', 0)} 个文件）")
    lines.append(f"  宿主全局 skill：{'已发现' if (res.get('host_skill') or {}).get('found') else '未发现'}")
    lines.append(f"  边界：{res.get('boundary')}")
    return "\n".join(lines) + "\n"


def cmd_integrate_install(args) -> int:
    repo = _resolve_repo(args.repo)
    res = install(repo, refresh=not getattr(args, "no_refresh", False), write=not getattr(args, "dry_run", False))
    if getattr(args, "format", "text") == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"ACC 入口接入{'（dry-run，未写文件）' if getattr(args, 'dry_run', False) else '完成'}：{repo}")
        for f in res.get("files") or []:
            print(f"  - {f['rel']}: {f.get('action')}")
        h = res.get("handoff") or {}
        r = res.get("runtime") or {}
        if h:
            print(f"  HANDOFF: {'已刷新' if h.get('changed') else h.get('reason', '未变化')}")
        if r:
            print(f"  RUNTIME: {'已刷新' if r.get('changed') else r.get('reason', '未变化')}")
        print(f"  注意：{res.get('note')}")
    return 0


def cmd_integrate_uninstall(args) -> int:
    repo = _resolve_repo(args.repo)
    res = uninstall(repo)
    if getattr(args, "format", "text") == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"ACC 入口接入已卸载：{repo}")
        for f in res.get("files") or []:
            print(f"  - {f['rel']}: {f.get('action')}")
    return 0


def cmd_integrate_status(args) -> int:
    repo = _resolve_repo(args.repo)
    res = status(repo, days=getattr(args, "days", 7) or 7)
    if getattr(args, "format", "text") == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render_status_text(res), end="")
    return 0