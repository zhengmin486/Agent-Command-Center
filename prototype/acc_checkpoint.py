#!/usr/bin/env python3
"""ACC v1.19 脱敏 checkpoint 交接包。

借鉴 hcp：从现有 handoff snapshot + decisions.jsonl + 数据库用量里，
零 LLM 生成一个硬字符上限的 `.acc/CHECKPOINT.md` / `.acc/checkpoint.json`：
- 已决策 / 进行中 / 禁止回滚 / 下一步 / 阻塞；
- 压力信号：未提交文件、中断会话、近 24h tokens/花费；
- 输出前脱敏（API key / Bearer / token=xxx 等）。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import acc as kernel
import acc_decisions as ad
import acc_handoff_collect as hc

CHECKPOINT_VERSION = 1
CHECKPOINT_REL = ".acc/CHECKPOINT.md"
CHECKPOINT_JSON_REL = ".acc/checkpoint.json"
DEFAULT_MAX_CHARS = 800

_SECRET_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"), "sk-***"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{10,}\b"), "***"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password)\s*([:=])\s*[^\s,;\"']+"),
     r"\1\2***"),
]


def redact_text(text) -> tuple[str, int]:
    s = str(text or "")
    count = 0
    for pat, repl in _SECRET_PATTERNS:
        s, n = pat.subn(repl, s)
        count += n
    return s, count


def _sanitize(value, counter: list[int]):
    if isinstance(value, str):
        out, n = redact_text(value)
        counter[0] += n
        return out
    if isinstance(value, list):
        return [_sanitize(v, counter) for v in value]
    if isinstance(value, dict):
        return {str(k): _sanitize(v, counter) for k, v in value.items()}
    return value


def _clip(text, limit: int = 180) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(0, limit - 1)] + "…"


def _item_text(item) -> str:
    if isinstance(item, dict):
        return str(item.get("text") or item.get("quote") or item.get("body") or "").strip()
    return str(item or "").strip()


def _dedupe(items: list, limit: int = 8) -> list[str]:
    out: list[str] = []
    for item in items:
        t = _clip(_item_text(item), 180)
        if t and t not in out:
            out.append(t)
        if len(out) >= limit:
            break
    return out


def _usage_pressure() -> dict:
    """读取 ACC 库最近 24h host_usage；失败返回 unknown（不伪造 0）。"""
    out = {"tokens_24h": None, "cost_24h": None, "source": "unavailable"}
    try:
        conn = kernel.connect()
    except Exception:
        return out
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = conn.execute(
            "SELECT COALESCE(SUM(total_tokens), 0) AS tokens,"
            " COALESCE(SUM(cost_amount), 0) AS cost, COUNT(*) AS n"
            " FROM host_usage WHERE ts >= ?", (cutoff,)
        ).fetchone()
        if row and int(row["n"] or 0) > 0:
            out = {"tokens_24h": int(row["tokens"] or 0), "cost_24h": round(float(row["cost"] or 0.0), 4),
                   "samples": int(row["n"]), "source": "acc.host_usage"}
    except Exception:
        pass
    finally:
        conn.close()
    return out


def build_checkpoint(repo, since_hours: int = 72, max_sessions: int = 6,
                     max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    repo = Path(repo).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{repo}")
    snap = hc.build_snapshot(repo, since_hours=since_hours, max_sessions=max_sessions)
    stored = ad.read_decisions(repo)

    ud = list(snap.get("user_decisions") or [])
    dnr = list(snap.get("do_not_revert") or [])
    for e in stored:
        if e.get("status") != "active":
            continue
        if e.get("kind") == "do_not_revert":
            dnr.append(e)
        elif e.get("kind") == "decision":
            ud.append(e)

    in_progress = list(snap.get("in_progress") or [])
    nexts = list(snap.get("next") or [])
    # 会话尾部最后一条 assistant 建议也作为下一步候选
    for s in (snap.get("timeline") or [])[:max_sessions]:
        for line in reversed(s.get("assistant_recent") or []):
            text = _clip(line, 180)
            if text and any(k in text for k in ("下一步", "接下来", "继续", "未完成", "待办", "清理")):
                nexts.insert(0, {"text": text, "source": f"session:{s.get('session', '?')}"})
                break

    workspace = snap.get("workspace") or {}
    git_list = workspace.get("git") or []
    dirty_files = 0
    for g in git_list:
        dirty_files += len(g.get("changed_files") or []) + len(g.get("untracked_source") or [])
    interrupted = sum(1 for s in (snap.get("timeline") or []) if s.get("interrupted"))
    usage = _usage_pressure()
    pressure = {
        "dirty_files": dirty_files,
        "interrupted_sessions": interrupted,
        "in_progress": len(in_progress),
        "forbidden_residuals": sum(1 for x in in_progress if x.get("kind") == "residual_forbidden"),
        "doc_gaps": sum(1 for x in in_progress if x.get("kind") == "doc_gap"),
        "tokens_24h": usage.get("tokens_24h"),
        "cost_24h": usage.get("cost_24h"),
        "usage_source": usage.get("source"),
    }
    checkpoint = {
        "version": CHECKPOINT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": str(repo),
        "repo_name": repo.name,
        "fingerprint": snap.get("fingerprint") or "",
        "llm_calls": 0,
        "max_chars": int(max_chars),
        "next": _dedupe(nexts, 3),
        "decisions": _dedupe(ud, 4),
        "in_progress": _dedupe(in_progress, 5),
        "do_not_revert": _dedupe(dnr, 4),
        "blockers": _dedupe(snap.get("unknowns") or [], 3),
        "pressure": pressure,
    }
    counter = [0]
    clean = _sanitize(checkpoint, counter)
    clean["redactions"] = counter[0]
    text = render_checkpoint(clean, max_chars=max_chars)
    clean["text"] = text
    clean["chars"] = len(text)
    clean["sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return clean


def render_checkpoint(cp: dict, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    lines = [
        f"# ACC CHECKPOINT · {cp.get('repo_name') or 'project'} · {cp.get('generated_at', '')}",
        f"> 零 LLM · 硬上限 {max_chars} 字符 · 脱敏 {cp.get('redactions', 0)} 处 · 指纹 {str(cp.get('fingerprint') or '')[:12]}",
    ]

    def section(title: str, items: list[str], empty: str = "无"):
        lines.append(f"## {title}")
        if items:
            lines.extend(f"- {x}" for x in items)
        else:
            lines.append(f"- {empty}")

    section("下一步", cp.get("next") or [])
    section("已决策", cp.get("decisions") or [])
    section("进行中", cp.get("in_progress") or [])
    section("禁止回滚", cp.get("do_not_revert") or [])
    p = cp.get("pressure") or {}
    pressure_bits = [
        f"未提交文件 {p.get('dirty_files', 0)}",
        f"中断会话 {p.get('interrupted_sessions', 0)}",
        f"进行中 {p.get('in_progress', 0)}",
    ]
    if p.get("tokens_24h") is not None:
        pressure_bits.append(f"近24h tokens {p['tokens_24h']}")
    if p.get("cost_24h") is not None:
        pressure_bits.append(f"cost {p['cost_24h']}")
    lines.append("## 压力")
    lines.append("- " + " · ".join(pressure_bits))
    if cp.get("blockers"):
        lines.append("## 阻塞/未知")
        lines.extend(f"- {x}" for x in cp["blockers"])

    limit = max(200, int(max_chars))
    out: list[str] = []
    used = 0
    for line in lines:
        candidate = line if not out else "\n" + line
        if used + len(candidate) <= limit:
            out.append(line)
            used += len(candidate)
            continue
        remain = limit - used - (1 if out else 0)
        if remain >= 12:
            out.append(line[: max(1, remain - 1)] + "…")
        break
    text = "\n".join(out).rstrip() + "\n"
    return text[:limit]


def write_checkpoint(repo, since_hours: int = 72, max_sessions: int = 6,
                     max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    repo = Path(repo).expanduser().resolve()
    cp = build_checkpoint(repo, since_hours=since_hours, max_sessions=max_sessions, max_chars=max_chars)
    md_path = repo / CHECKPOINT_REL
    json_path = repo / CHECKPOINT_JSON_REL
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(cp["text"], encoding="utf-8")
    json_path.write_text(json.dumps(cp, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "md_path": str(md_path), "json_path": str(json_path),
            "chars": cp["chars"], "sha256": cp["sha256"], "redactions": cp["redactions"],
            "llm_calls": 0, "checkpoint": cp}


def load_checkpoint(repo) -> dict | None:
    p = Path(repo).expanduser().resolve() / CHECKPOINT_JSON_REL
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cmd_checkpoint_build(args) -> int:
    try:
        res = write_checkpoint(args.repo, since_hours=args.since_hours, max_sessions=args.max_sessions,
                               max_chars=args.max_chars)
    except FileNotFoundError as e:
        kernel.die(str(e))
    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(res["checkpoint"]["text"], end="")
        print(f"\n已写入：{res['md_path']}（{res['chars']} 字符，脱敏 {res['redactions']} 处，零 LLM）")
    return 0


def cmd_checkpoint_show(args) -> int:
    cp = load_checkpoint(args.repo)
    if cp is None:
        kernel.die(f"未找到 .acc/checkpoint.json；请先运行：acc checkpoint build --repo {args.repo}")
    if args.format == "json":
        print(json.dumps(cp, ensure_ascii=False, indent=2))
    else:
        print(cp.get("text") or render_checkpoint(cp, cp.get("max_chars") or DEFAULT_MAX_CHARS), end="")
    return 0


def add_parser(sub):
    p = sub.add_parser("checkpoint", help="v1.19 脱敏 checkpoint：硬字符上限 + 已决策/进行中/禁止回滚/压力信号（零 LLM）")
    sp = p.add_subparsers(dest="sub", required=True)

    x = sp.add_parser("build", help="从 handoff snapshot + decisions + 用量生成 .acc/CHECKPOINT.md/.json")
    x.add_argument("--repo", default=".")
    x.add_argument("--since-hours", type=int, default=72)
    x.add_argument("--max-sessions", type=int, default=6)
    x.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_checkpoint_build)

    x = sp.add_parser("show", help="查看已生成的 checkpoint")
    x.add_argument("--repo", default=".")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_checkpoint_show)
    return p