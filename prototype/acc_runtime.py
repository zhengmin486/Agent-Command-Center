#!/usr/bin/env python3
"""ACC v1.13 运行态轻记忆（Runtime Notes）：本地确定性、零 LLM。

与开发交接包 `.acc/HANDOFF.md` 分开：
- HANDOFF：给接手开发 Agent 的完整上下文（改动、原因、下一步、校验）；
- RUNTIME：给日常运行 Agent 的“小本子”（运行规则/口径、踩坑、修复、开放问题），
  日常运行默认不读；只在异常/规则不确定时 `acc runtime brief --topic` 按需查；
- `acc runtime note` 手工追加高价值条目；memory/会话中的运行经验由 refresh_runtime
  旁路自动抽取（零 LLM、零网络）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import acc_handoff_collect as hc

RUNTIME_VERSION = 1
RUNTIME_REL = ".acc/RUNTIME.md"
RUNTIME_JSON_REL = ".acc/RUNTIME.json"
NOTES_REL = ".acc/runtime-notes.jsonl"
RUNTIME_KINDS = ("pitfall", "rule", "fixed", "open")
KIND_LABEL = {
    "pitfall": "踩坑/绕过",
    "rule": "运行规则/口径",
    "fixed": "近期修复",
    "open": "开放/待修",
}
MAX_RUNTIME_ITEMS = 30
MAX_RUNTIME_MANUAL = 100
MAX_BRIEF_ITEMS = 10
DEFAULT_BRIEF_CHARS = 800

PITFALL_RE = re.compile(r"(踩坑|坑|绕过|注意|避免|防止|限流|超时|失败|报错|异常|不要)")
RULE_RE = re.compile(r"(规则|口径|约束|原则|边界|必须|禁止|统一|默认|固定|只允许|不能)")
FIX_RE = re.compile(r"(修复|已修|改完|解决|补回|合并删除|收尾完毕)")


def _now() -> datetime:
    return datetime.now().astimezone()


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _resolve_repo(repo) -> Path:
    p = Path(repo).expanduser()
    try:
        p = p.resolve()
    except Exception:
        pass
    if not p.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{p}")
    return p


def runtime_paths(repo: Path) -> tuple[Path, Path, Path]:
    repo = _resolve_repo(repo)
    acc = repo / ".acc"
    return acc / "RUNTIME.md", acc / "RUNTIME.json", acc / "runtime-notes.jsonl"


def load_manual_notes(repo: Path) -> list[dict]:
    _, _, notes_path = runtime_paths(repo)
    if not notes_path.is_file():
        return []
    out: list[dict] = []
    seen = set()
    try:
        for line in notes_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            kind = str(o.get("kind") or "").lower()
            text = " ".join(str(o.get("text") or "").split())
            if kind not in RUNTIME_KINDS or len(text) < 2:
                continue
            key = (kind, text[:100])
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "kind": kind, "text": _clip(text, 400),
                "source": "manual", "origin": "manual",
                "time": str(o.get("ts") or ""),
            })
    except OSError:
        return []
    return out[-MAX_RUNTIME_MANUAL:]


def add_note(repo: Path, kind: str, text: str) -> dict:
    repo = _resolve_repo(repo)
    kind = str(kind or "").strip().lower()
    if kind not in RUNTIME_KINDS:
        raise ValueError(f"未知 kind：{kind}；可选：{', '.join(RUNTIME_KINDS)}")
    text = " ".join(str(text or "").split())
    if len(text) < 2:
        raise ValueError("text 不能为空")
    _, _, notes_path = runtime_paths(repo)
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    note = {"ts": _iso(), "kind": kind, "text": text[:1000]}
    with open(notes_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(note, ensure_ascii=False) + "\n")
    return note


def _auto_infer_kind(text: str, default: str) -> str:
    if FIX_RE.search(text or ""):
        return "fixed"
    if RULE_RE.search(text or ""):
        return "rule"
    if PITFALL_RE.search(text or ""):
        return "pitfall"
    return default


def _collect_auto_items(repo: Path, since_hours: int = 72, max_sessions: int = 6,
                        workbuddy_home: Path | None = None,
                        workbuddy_ai_home: Path | None = None) -> list[dict]:
    now = _now()
    cutoff_ts = now.timestamp() - since_hours * 3600
    memory = hc._collect_memory(repo, cutoff_ts, since_hours)
    sessions = hc._collect_sessions(repo, cutoff_ts, max_sessions, workbuddy_home, workbuddy_ai_home)
    out: list[dict] = []
    seen = set()

    def add(kind: str, text: str, source: str, time_text: str):
        text = " ".join(str(text or "").split())
        if len(text) < 8:
            return
        key = (kind, text[:80])
        if key in seen:
            return
        seen.add(key)
        out.append({
            "kind": kind, "text": _clip(text, 300), "source": source,
            "origin": "auto", "time": time_text,
        })

    for item in memory.get("decisions") or []:
        text = item.get("text", "")
        if RULE_RE.search(text) or PITFALL_RE.search(text):
            add(_auto_infer_kind(text, "rule"), text, f"memory:{item.get('source', '')}", item.get("time", ""))
    for item in memory.get("next") or []:
        add("open", item.get("text", ""), f"memory:{item.get('source', '')}", item.get("time", ""))
    for item in memory.get("done_markers") or []:
        text = item.get("text", "")
        if PITFALL_RE.search(text) or FIX_RE.search(text):
            add(_auto_infer_kind(text, "fixed"), text, f"memory:{item.get('source', '')}", item.get("time", ""))
    for s in sessions or []:
        src = f"session:{s.get('agent', '?')}:{s.get('session', '?')}"
        time_text = s.get("ended_at", "")
        for line in (s.get("why") or []):
            if PITFALL_RE.search(line) or RULE_RE.search(line):
                add(_auto_infer_kind(line, "pitfall"), line, src, time_text)
    out.sort(key=lambda x: x.get("time", ""), reverse=True)
    return out[:MAX_RUNTIME_ITEMS]


def compute_runtime_fingerprint(repo: Path, since_hours: int = 72,
                                workbuddy_home: Path | None = None,
                                workbuddy_ai_home: Path | None = None) -> str:
    repo = _resolve_repo(repo)
    h = hashlib.sha256()
    h.update(f"rv{RUNTIME_VERSION}|{repo}|{since_hours}".encode("utf-8", "ignore"))
    _, _, notes_path = runtime_paths(repo)
    entries = []
    for _, mdir in hc._memory_dirs(repo):
        if mdir.is_dir():
            try:
                for f in sorted(mdir.glob("*.md")):
                    try:
                        st = f.stat()
                        entries.append(f"{f}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        pass
            except Exception:
                pass
    if notes_path.is_file():
        try:
            st = notes_path.stat()
            entries.append(f"notes:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
    h.update("|".join(entries).encode("utf-8", "ignore"))
    homes = [
        ("wb", workbuddy_home or Path(os.environ.get("ACC_WORKBUDDY_HOME") or (Path.home() / ".workbuddy"))),
        ("wbai", workbuddy_ai_home or Path(os.environ.get("ACC_WORKBUDDY_AI_HOME") or (Path.home() / ".workbuddy-ai"))),
    ]
    for label, home in homes:
        sentries = []
        for pdir in hc._workbuddy_project_dirs(home, repo):
            try:
                for f in sorted(pdir.glob("*.jsonl")):
                    try:
                        st = f.stat()
                        sentries.append(f"{f.name}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        pass
            except Exception:
                pass
        h.update(f"|{label}:{','.join(sentries)}".encode("utf-8", "ignore"))
    return h.hexdigest()


def build_runtime(repo: Path, since_hours: int = 72, max_sessions: int = 6,
                  workbuddy_home: Path | None = None,
                  workbuddy_ai_home: Path | None = None,
                  fingerprint: str | None = None) -> dict:
    repo = _resolve_repo(repo)
    now = _now()
    manual = load_manual_notes(repo)
    auto = _collect_auto_items(repo, since_hours=since_hours, max_sessions=max_sessions,
                               workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home)
    existing = {(x["kind"], x["text"][:80]) for x in manual}
    items = list(manual)
    for x in auto:
        key = (x["kind"], x["text"][:80])
        if key in existing:
            continue
        existing.add(key)
        items.append(x)
    # 保留手工条目 + 最近自动条目，控制体积
    manual_items = [x for x in items if x.get("origin") == "manual"]
    auto_items = [x for x in items if x.get("origin") != "manual"]
    items = (manual_items + auto_items)[-MAX_RUNTIME_ITEMS:]
    counts = {k: sum(1 for x in items if x["kind"] == k) for k in RUNTIME_KINDS}
    fp = fingerprint or compute_runtime_fingerprint(
        repo, since_hours=since_hours,
        workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home,
    )
    return {
        "version": RUNTIME_VERSION,
        "fingerprint": fp,
        "generated_at": _iso(now),
        "generated_at_display": now.strftime("%Y-%m-%d %H:%M"),
        "repo": str(repo),
        "repo_name": repo.name,
        "since_hours": since_hours,
        "llm_calls": 0,
        "counts": counts,
        "items": items,
    }


def render_runtime_markdown(rt: dict) -> str:
    lines = [
        f"# ACC 运行态轻记忆 · {rt.get('repo_name') or 'project'}",
        "",
        f"> 生成时间：{rt.get('generated_at_display')}｜范围：最近 {rt.get('since_hours', 72)} 小时"
        f"｜方式：本地确定性解析（llm_calls=0）",
        "> 日常运行**默认不需要读本文件**；只在异常/限流/规则不确定时运行 `acc runtime brief --repo . --topic <主题>`。",
        "> 高价值经验可手工追加：`acc runtime note --repo . --kind pitfall|rule|fixed|open --text \"...\"`。",
        "",
    ]
    for kind in ("open", "rule", "pitfall", "fixed"):
        lines.append(f"## {KIND_LABEL[kind]}（{kind}）")
        subset = [x for x in (rt.get("items") or []) if x.get("kind") == kind][:10]
        if subset:
            for x in subset:
                src = x.get("source") or ""
                time_text = x.get("time") or ""
                meta = f"{time_text} · `{src}`" if time_text and src else (src or time_text)
                lines.append(f"- {_clip(x.get('text', ''), 220)}（{meta}）" if meta else f"- {_clip(x.get('text', ''), 220)}")
        else:
            lines.append("- （暂无）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_runtime(repo: Path, rt: dict) -> dict:
    repo = _resolve_repo(repo)
    md_path = repo / RUNTIME_REL
    json_path = repo / RUNTIME_JSON_REL
    md = render_runtime_markdown(rt)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(md, encoding="utf-8")
    json_path.write_text(json.dumps(rt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "md_path": str(md_path), "json_path": str(json_path),
        "rel": RUNTIME_REL, "chars": len(md),
        "sha256": hashlib.sha256(md.encode("utf-8")).hexdigest(),
        "counts": rt.get("counts") or {},
        "items": len(rt.get("items") or []),
        "fingerprint": rt.get("fingerprint"),
        "generated_at": rt.get("generated_at"),
    }


def refresh_runtime(repo: Path, since_hours: int = 72, max_sessions: int = 6,
                    force: bool = False, workbuddy_home: Path | None = None,
                    workbuddy_ai_home: Path | None = None) -> dict:
    repo = _resolve_repo(repo)
    fp = compute_runtime_fingerprint(
        repo, since_hours=since_hours,
        workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home,
    )
    md_path, json_path, _ = runtime_paths(repo)
    if not force and md_path.is_file() and json_path.is_file():
        try:
            prev = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
        if prev.get("fingerprint") == fp:
            return {
                "changed": False, "reason": "unchanged",
                "md_path": str(md_path), "json_path": str(json_path),
                "rel": RUNTIME_REL, "counts": prev.get("counts") or {},
                "items": len(prev.get("items") or []),
                "fingerprint": fp, "generated_at": prev.get("generated_at"),
                "chars": len(md_path.read_text(encoding="utf-8", errors="ignore")),
            }
    rt = build_runtime(repo, since_hours=since_hours, max_sessions=max_sessions,
                       workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home,
                       fingerprint=fp)
    res = write_runtime(repo, rt)
    res.update({"changed": True, "reason": "written"})
    return res


def load_runtime(repo: Path) -> dict | None:
    _, json_path, _ = runtime_paths(repo)
    if not json_path.is_file():
        return None
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def render_brief(rt: dict, topic: str | None = None, max_chars: int = DEFAULT_BRIEF_CHARS,
                 fmt: str = "text") -> str:
    items = list(rt.get("items") or [])
    keywords = [k for k in re.split(r"[\s,，;；/]+", str(topic or "")) if k]
    matched = items
    note = ""
    if keywords:
        def score(x):
            text = (x.get("text") or "") + " " + (x.get("source") or "") + " " + (x.get("kind") or "")
            return sum(1 for k in keywords if k.casefold() in text.casefold())
        scored = [(score(x), x) for x in items]
        matched = [x for s, x in scored if s > 0]
        matched.sort(key=score, reverse=True)
        if not matched:
            matched = [x for x in items if x.get("kind") == "open"][:3] or items[:3]
            note = "未命中主题，以下为当前开放问题/最近经验。"
    else:
        ordered = []
        for kind, limit in (("open", 3), ("rule", 3), ("pitfall", 4), ("fixed", 2)):
            ordered.extend([x for x in items if x.get("kind") == kind][:limit])
        matched = ordered
    matched = matched[:MAX_BRIEF_ITEMS]
    if fmt == "json":
        return json.dumps({
            "repo": rt.get("repo"), "generated_at": rt.get("generated_at"),
            "topic": topic or "", "note": note, "items": matched,
            "llm_calls": 0,
        }, ensure_ascii=False, indent=2)
    header = f"【ACC 运行简报 · {rt.get('repo_name') or 'project'}】{rt.get('generated_at_display') or ''}"
    footer = "（按需读取，不必每轮调用；完整见 .acc/RUNTIME.md）"
    if not matched:
        return header + "\n暂无运行经验记录。\n" + footer + "\n"
    limit = max(200, int(max_chars or DEFAULT_BRIEF_CHARS))
    lines = [header]
    if note:
        lines.append(note)
    truncated = False
    for x in matched:
        kind = x.get("kind")
        label = KIND_LABEL.get(kind, kind)
        item_line = f"- [{label}] {_clip(x.get('text', ''), 240)}"
        candidate = "\n".join(lines + [item_line, footer]) + "\n"
        if len(candidate) > limit and len(lines) > (2 if note else 1):
            truncated = True
            break
        if len(candidate) > limit:
            # 单条就超限：按剩余预算截断本条正文
            budget = limit - len("\n".join(lines + [footer])) - len(f"- [{label}] ") - 4
            if budget >= 20:
                lines.append(f"- [{label}] {_clip(x.get('text', ''), budget)}")
            else:
                truncated = True
            break
        lines.append(item_line)
    if truncated:
        lines.append("…（已截断）")
    lines.append(footer)
    return "\n".join(lines) + "\n"


def cmd_runtime_refresh(args) -> int:
    repo = _resolve_repo(args.repo)
    res = refresh_runtime(repo, since_hours=getattr(args, "since_hours", 72) or 72,
                          max_sessions=getattr(args, "max_sessions", 6) or 6,
                          force=bool(getattr(args, "force", False)))
    if getattr(args, "format", "text") == "json":
        print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
    else:
        status = "已刷新" if res.get("changed") else "无变化（跳过）"
        print(f"{status}：{res['md_path']}（{res.get('chars', 0)} 字符，条目 {res.get('items', 0)}，零 LLM）")
        c = res.get("counts") or {}
        if c:
            print("分类：" + "，".join(f"{KIND_LABEL[k]} {c.get(k, 0)}" for k in RUNTIME_KINDS))
    return 0


def cmd_runtime_note(args) -> int:
    repo = _resolve_repo(args.repo)
    try:
        note = add_note(repo, args.kind, args.text)
    except ValueError as e:
        print(f"错误：{e}")
        return 2
    res = refresh_runtime(repo, since_hours=72, force=True)
    if getattr(args, "format", "text") == "json":
        print(json.dumps({"ok": True, "note": note, "runtime": res}, ensure_ascii=False, indent=2))
    else:
        print(f"已记录运行经验 [{note['kind']}]：{_clip(note['text'], 120)}")
        print(f"已更新：{res['md_path']}（条目 {res.get('items', 0)}，零 LLM）")
    return 0


def cmd_runtime_brief(args) -> int:
    repo = _resolve_repo(args.repo)
    rt = load_runtime(repo)
    if rt is None:
        res = refresh_runtime(repo, since_hours=getattr(args, "since_hours", 72) or 72,
                              force=True)
        rt = load_runtime(repo) or {"repo_name": repo.name, "items": [], "counts": {}}
    print(render_brief(rt, topic=getattr(args, "topic", None),
                       max_chars=getattr(args, "max_chars", DEFAULT_BRIEF_CHARS) or DEFAULT_BRIEF_CHARS,
                       fmt=getattr(args, "format", "text") or "text"), end="")
    return 0