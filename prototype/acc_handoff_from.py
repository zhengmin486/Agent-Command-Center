#!/usr/bin/env python3
"""ACC v1.14 任务导向入口：`acc handoff from qianwen --repo <目录>`（本地零 LLM）。

把“用户意图 → 一条命令 → 可直接接手的摘要”压成一步：
- 只读取千问本地会话（qianwen-local-v1 同一数据源），按仓库路径/cwd/projectId/工具文件路径过滤，
  无关私人会话不进入输出；
- 合并本仓库 git 状态/未提交改动 + 千问会话里的用户诉求、写入文件、验证命令与收尾说明；
- 默认输出 ≤800 字符摘要，可直接贴给下一个人或 Agent；`--full` / `--format json` 输出完整结构。

边界：只读本地文件，零 LLM、零网络；不是原生 API，千问事件格式升级时由字段缺失自然降级并在边界中注明。
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import acc_handoff_collect as hc

SUMMARY_VERSION = 1
DEFAULT_BRIEF_CHARS = 800
MAX_SCAN_SESSIONS = 60
WRITE_TOOLS = {"edit", "write", "multiedit", "notebookedit", "apply_patch",
               "str_replace_editor", "create_file", "edit_file"}
VERIFY_RE = re.compile(
    r"(pytest|unittest|npm\s+(run\s+)?test|pnpm\s+test|yarn\s+test|go\s+test|cargo\s+test|"
    r"mvn\s+test|gradle\s+test|tsc|eslint|ruff|build|编译|测试|验收|verify)",
    re.I,
)
NEXT_RE = re.compile(r"(下一步|未完成|待办|待补|遗留|临时产物|后续|TODO|未提交|还需|需要补)")


def default_home() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Qianwen" / "User Data" / "qwen-agent"
    return Path.home() / ".qwen-agent"


def _text(value, limit: int = 240) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _path_key(raw) -> str | None:
    if not raw:
        return None
    s = str(raw).strip().strip('"').strip("'")
    if not s or "\n" in s:
        return None
    try:
        p = Path(s).expanduser()
        if not p.is_absolute():
            return None
        return os.path.normcase(os.path.normpath(str(p.resolve())))
    except (OSError, ValueError):
        return None


def _within(child, root) -> bool:
    ck, rk = _path_key(child), _path_key(root)
    if not ck or not rk:
        return False
    return ck == rk or ck.startswith(rk + os.sep)


def _rel_in_repo(raw, repo: Path) -> str | None:
    ck, rk = _path_key(raw), _path_key(repo)
    if not ck or not rk or not (ck == rk or ck.startswith(rk + os.sep)):
        return None
    try:
        return Path(ck).relative_to(Path(rk)).as_posix()
    except ValueError:
        return None


def _parse_ms(value) -> int:
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value) if value > 10_000_000_000 else int(value * 1000)
    s = str(value).strip()
    if not s:
        return 0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _ms_iso(ms: int) -> str:
    if not ms:
        return ""
    return datetime.fromtimestamp(ms / 1000.0).astimezone().strftime("%Y-%m-%d %H:%M")


def _extract_strings(value, depth: int = 0) -> list[str]:
    """从 input.content 等嵌套结构里抽取文本（兼容千问 schemaVersion:3）。"""
    if depth > 6 or value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        out = []
        for key in ("text", "content", "value", "query", "message"):
            if key in value:
                out.extend(_extract_strings(value[key], depth + 1))
        if not out:
            for v in value.values():
                if isinstance(v, (dict, list, str)):
                    out.extend(_extract_strings(v, depth + 1)[:3])
        return out
    if isinstance(value, list):
        out = []
        for item in value[:30]:
            out.extend(_extract_strings(item, depth + 1))
        return out
    return []


def _paths_from_value(value, repo: Path, out: list[str], depth: int = 0) -> None:
    if depth > 4 or value is None:
        return
    if isinstance(value, dict):
        for key in ("file_path", "path", "target_file", "notebook_path", "cwd", "directory", "dir"):
            if key in value:
                rel = _rel_in_repo(value[key], repo)
                if rel is not None and rel not in out:
                    out.append(rel)
        for v in value.values():
            if isinstance(v, (dict, list)):
                _paths_from_value(v, repo, out, depth + 1)
    elif isinstance(value, list):
        for v in value[:30]:
            _paths_from_value(v, repo, out, depth + 1)


def _command_mentions_repo(cmd: str, repo: Path) -> bool:
    if not cmd:
        return False
    low = cmd.casefold()
    rk = os.path.normcase(os.path.normpath(str(repo)))
    variants = {rk, rk.replace("\\", "/"), str(repo), str(repo).replace("\\", "/")}
    return any(v and v.casefold() in low for v in variants)


def parse_session_events(events_path: Path, repo: Path) -> dict:
    """流式解析千问 thread-events.jsonl，只取接手需要的结构化事实。"""
    out = {
        "user_queries": [], "assistant_messages": [], "turn_assistant": [],
        "write_files": [], "mentioned_files": [], "verification": [],
        "tool_counts": Counter(), "last_activity_ms": 0,
        "mentions_repo": False, "schema_unknown": True,
    }
    tool_calls: dict[str, dict] = {}
    seen_queries, seen_verify = set(), set()
    try:
        st = events_path.stat()
        out["last_activity_ms"] = int(st.st_mtime * 1000)
        fh = events_path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return out
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(ev, dict):
                continue
            ev_type = str(ev.get("type") or "")
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
            ts = _parse_ms(ev.get("timestamp"))
            if ts:
                out["last_activity_ms"] = max(out["last_activity_ms"], ts)
            if ev_type == "turn_completed":
                txt = _text(payload.get("assistantText"), 4000)
                if txt:
                    out["turn_assistant"].append(txt)
                continue
            if ev_type == "canonical_item":
                out["schema_unknown"] = False
            if ev_type != "canonical_item":
                continue
            item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
            kind = item.get("kind")
            if kind == "user-input":
                txt = _text(" ".join(_extract_strings(item.get("input"))), 500)
                if txt and txt not in seen_queries and len(out["user_queries"]) < 12:
                    seen_queries.add(txt)
                    out["user_queries"].append(txt)
            elif kind == "message" and str(item.get("role") or "").lower() == "assistant":
                txt = _text(item.get("text"), 4000)
                if txt and len(out["assistant_messages"]) < 20:
                    out["assistant_messages"].append(txt)
            elif kind == "tool-call":
                name = _text(item.get("toolName"), 60)
                if name:
                    out["tool_counts"][name] += 1
                payload_in = item.get("input") if isinstance(item.get("input"), dict) else {}
                call_id = str(item.get("callId") or "")
                if name.casefold() in WRITE_TOOLS:
                    _paths_from_value(payload_in, repo, out["write_files"])
                _paths_from_value(payload_in, repo, out["mentioned_files"])
                cmd = str(payload_in.get("command") or "") if name.casefold() in ("bash", "shell", "exec") else ""
                if cmd:
                    if _command_mentions_repo(cmd, repo):
                        out["mentions_repo"] = True
                    if VERIFY_RE.search(cmd):
                        entry = {"cmd": _text(cmd, 200), "status": "unknown", "tool": name}
                        key = entry["cmd"]
                        if key not in seen_verify:
                            seen_verify.add(key)
                            out["verification"].append(entry)
                            tool_calls[call_id] = {"verify": entry}
                if _paths_from_value(payload_in, repo, []):
                    out["mentions_repo"] = True
                if isinstance(payload_in, dict):
                    for key, val in payload_in.items():
                        if isinstance(val, str) and _within(val, repo):
                            out["mentions_repo"] = True
                for v in (item.get("input"),):
                    if isinstance(v, dict) and any(isinstance(x, str) and _within(x, repo) for x in v.values()):
                        out["mentions_repo"] = True
            elif kind == "tool-output":
                call_id = str(item.get("callId") or "")
                entry = (tool_calls.get(call_id) or {}).get("verify")
                if entry is not None:
                    if item.get("isError") is True:
                        entry["status"] = "failed"
                    elif item.get("isError") is False:
                        entry["status"] = "ok"
            elif ev_type == "tool_execution_finished":
                call_id = str(payload.get("callId") or "")
                entry = (tool_calls.get(call_id) or {}).get("verify")
                if entry is not None:
                    status = str(payload.get("status") or "").lower()
                    exit_code = payload.get("exitCode")
                    if status in ("failed", "error") or (isinstance(exit_code, int) and exit_code != 0):
                        entry["status"] = "failed"
                    elif status in ("completed", "success", "succeeded") or exit_code == 0:
                        entry["status"] = "ok"
    out["tool_counts"] = dict(out["tool_counts"])
    # 去重并限量
    out["write_files"] = out["write_files"][:40]
    out["mentioned_files"] = out["mentioned_files"][:60]
    return out


def _project_paths(home: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for pj in sorted(home.glob("*/projects.json")) if home.is_dir() else []:
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        for p in (data.get("projects") if isinstance(data, dict) else None) or []:
            if isinstance(p, dict) and p.get("id") and p.get("projectPath"):
                mapping[str(p["id"])] = str(p["projectPath"])
    return mapping


def _thread_metadata_matches(thread: dict, project_path: str | None, repo: Path) -> bool:
    if _within(thread.get("cwd"), repo):
        return True
    if project_path and _within(project_path, repo):
        return True
    return False


def list_qianwen_sessions(home: Path, repo: Path | None = None, since_hours: float = 72,
                          max_sessions: int = 10, session_hint: str | None = None) -> list[dict]:
    home = Path(home).expanduser()
    if not home.is_dir():
        raise FileNotFoundError(f"找不到千问本地数据目录：{home}")
    cutoff_ms = int((datetime.now().astimezone().timestamp() - since_hours * 3600) * 1000)
    proj_paths = _project_paths(home)
    raw = []
    for sessions_json in sorted(home.glob("*/projects/*/sessions/sessions.json")):
        try:
            data = json.loads(sessions_json.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        threads = data.get("threads") if isinstance(data, dict) else None
        if not isinstance(threads, list):
            continue
        project_id = sessions_json.parent.parent.name
        project_path = proj_paths.get(project_id)
        for thread in threads:
            if not isinstance(thread, dict) or not thread.get("id") or thread.get("archived"):
                continue
            last_ms = _parse_ms(thread.get("lastActiveAt"))
            if last_ms and last_ms < cutoff_ms:
                continue
            hint = (session_hint or "").strip().casefold()
            if hint and hint not in str(thread.get("id", "")).casefold() \
                    and hint not in str(thread.get("title", "")).casefold():
                continue
            events_path = sessions_json.parent / str(thread["id"]) / "thread-events.jsonl"
            raw.append({
                "thread": thread, "events_path": events_path, "last_ms": last_ms,
                "project_id": project_id, "project_path": project_path,
            })
    raw.sort(key=lambda x: x["last_ms"], reverse=True)
    if repo is None:
        return raw[:max_sessions]
    selected = []
    scanned_events = 0
    for cand in raw[:max(MAX_SCAN_SESSIONS, max_sessions)]:
        thread = cand["thread"]
        matched = _thread_metadata_matches(thread, cand["project_path"], repo)
        if not matched and cand["events_path"].is_file() and scanned_events < 20:
            scanned_events += 1
            parsed = parse_session_events(cand["events_path"], repo)
            matched = bool(parsed.get("mentions_repo"))
            cand["parsed"] = parsed
        if matched:
            selected.append(cand)
            if len(selected) >= max_sessions:
                break
    return selected


def build_summary(repo: Path, home: Path | None = None, since_hours: float = 72,
                  max_sessions: int = 10, session_hint: str | None = None) -> dict:
    repo = Path(repo).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{repo}")
    home = Path(home).expanduser() if home else default_home()
    git_repos = hc._find_git_repos(repo)
    git_list = [hc._git_snapshot(r) for r in git_repos]
    sessions = []
    changed: dict[str, set[str]] = {}
    verification = []
    for g in git_list:
        for rel in g.get("changed_files") or []:
            changed.setdefault(rel, set()).add("git")
        for rel in g.get("untracked_source") or []:
            changed.setdefault(rel, set()).add("git")
    matched = list_qianwen_sessions(home, repo=repo, since_hours=since_hours,
                                    max_sessions=max_sessions, session_hint=session_hint)
    for cand in matched:
        thread = cand["thread"]
        parsed = cand.get("parsed") or parse_session_events(cand["events_path"], repo)
        for rel in parsed.get("write_files") or []:
            changed.setdefault(rel, set()).add("qianwen")
        for item in parsed.get("verification") or []:
            verification.append({"session": str(thread.get("id")), **item})
        queries = parsed.get("user_queries") or []
        messages = parsed.get("assistant_messages") or []
        turns = parsed.get("turn_assistant") or []
        closing = (messages[-1] if messages else "") or (turns[-1] if turns else "")
        sessions.append({
            "id": str(thread.get("id")),
            "title": _text(thread.get("title") or thread.get("id"), 120),
            "last_active": _ms_iso(cand["last_ms"]),
            "cwd": thread.get("cwd") or "",
            "project_id": cand["project_id"],
            "project_path": cand["project_path"] or "",
            "message_count": thread.get("messageCount"),
            "first_request": queries[0] if queries else "",
            "last_request": queries[-1] if queries else "",
            "closing_summary": _text(closing, 1500),
            "wrote_files": parsed.get("write_files") or [],
            "mentioned_files": parsed.get("mentioned_files") or [],
            "verification": parsed.get("verification") or [],
            "tool_counts": parsed.get("tool_counts") or {},
            "events_path": str(cand["events_path"]),
            "schema_unknown": bool(parsed.get("schema_unknown")),
        })
    latest = sessions[0] if sessions else None
    next_items = []
    closing = ""
    for s in sessions:
        if s.get("closing_summary"):
            closing = s["closing_summary"]
            break
    for line in re.split(r"[\n。；;]+", closing):
        line = _text(line, 180)
        if line and NEXT_RE.search(line) and line not in next_items:
            next_items.append(line)
    changed_files = [{"path": p, "sources": sorted(v)} for p, v in sorted(changed.items())]
    unknowns = []
    if not sessions:
        unknowns.append(f"最近 {since_hours} 小时未找到与仓库匹配的千问会话（按 cwd/projectPath/工具路径过滤）；可用 --session 指定会话 id 或标题片段。")
    if not git_list:
        unknowns.append("项目根不是 git 仓库，改动清单只能来自会话中的写文件工具，缺少 git diff 证据。")
    if latest and latest.get("schema_unknown"):
        unknowns.append("千问事件文件缺少 canonical_item 结构（可能 schema 升级），仅能依据元数据/原始文件降级。")
    unknowns.append("只读本地千问会话与仓库事实，零 LLM；收尾说明来自执行者自述，动手前以 git/代码为准。")
    return {
        "version": SUMMARY_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "generated_at_display": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
        "repo": str(repo),
        "repo_name": repo.name,
        "source": "qianwen",
        "adapter": "qianwen-local-v1",
        "since_hours": since_hours,
        "llm_calls": 0,
        "git": git_list,
        "sessions": sessions,
        "changed_files": changed_files,
        "verification": verification,
        "next": next_items[:5],
        "unknowns": unknowns,
    }


def _fit_text(lines: list[str], limit: int) -> str:
    limit = max(200, int(limit or DEFAULT_BRIEF_CHARS))
    out: list[str] = []
    for line in lines:
        candidate = "\n".join(out + [line])
        if len(candidate) <= limit:
            out.append(line)
            continue
        remaining = limit - len("\n".join(out)) - 1
        if remaining >= 24:
            out.append(line[: max(0, remaining - 1)].rstrip() + "…")
        break
    return "\n".join(out) + "\n"


def render_brief(summary: dict, max_chars: int = DEFAULT_BRIEF_CHARS) -> str:
    repo_name = summary.get("repo_name") or "project"
    latest = (summary.get("sessions") or [{}])[0]
    git_dirty = [g for g in (summary.get("git") or []) if g.get("dirty")]
    changed = [x["path"] for x in (summary.get("changed_files") or [])]
    verification = summary.get("verification") or []
    lines = [f"【ACC 接手摘要 · {repo_name} · 千问】{summary.get('generated_at_display')}"]
    if latest and (latest.get("last_request") or latest.get("first_request")):
        req = latest.get("last_request") or latest.get("first_request")
        lines.append(f"诉求：{_text(req, 150)}")
    else:
        lines.append("诉求：未找到匹配的千问会话（仅仓库 git 事实）")
    if changed:
        lines.append(f"改了：{_text('、'.join(changed[:6]), 220)}" + (f" 等 {len(changed)} 个" if len(changed) > 6 else ""))
    else:
        lines.append("改了：未发现未提交改动或会话写文件记录")
    if verification:
        parts = []
        for v in verification[:3]:
            status = {"ok": "通过", "failed": "失败"}.get(v.get("status"), "状态未知")
            parts.append(f"{_text(v.get('cmd'), 80)}（{status}）")
        lines.append(f"验证：{'；'.join(parts)}")
    else:
        lines.append("验证：未发现明确测试/验收命令记录")
    if git_dirty:
        lines.append(f"未提交：{len(git_dirty)} 个 git 仓库有改动（{_text(git_dirty[0].get('head') or '?', 12)}）")
    elif summary.get("git"):
        lines.append("未提交：工作区干净")
    if summary.get("next"):
        lines.append(f"下一步：{_text(summary['next'][0], 150)}")
    elif latest and latest.get("closing_summary"):
        lines.append(f"收尾：{_text(latest['closing_summary'], 150)}")
    else:
        lines.append("下一步：先核对工作区 git 状态与未提交改动")
    lines.append(f"来源：千问会话 {len(summary.get('sessions') or [])} 条 + 本仓库 git；零 LLM；已按仓库过滤")
    text = _fit_text(lines, max_chars)
    return text


def render_detail(summary: dict) -> str:
    lines = [f"# ACC 接手摘要（千问） · {summary.get('repo_name')}",
             f"> 生成：{summary.get('generated_at_display')}｜零 LLM｜会话 {len(summary.get('sessions') or [])} 条", ""]
    for s in summary.get("sessions") or []:
        lines.append(f"## 会话 {s['id']} · {s['title']}")
        lines.append(f"- 时间：{s.get('last_active')}｜cwd：`{s.get('cwd')}`")
        if s.get("first_request"):
            lines.append(f"- 首次诉求：{_text(s['first_request'], 400)}")
        if s.get("last_request") and s.get("last_request") != s.get("first_request"):
            lines.append(f"- 最后诉求：{_text(s['last_request'], 400)}")
        if s.get("wrote_files"):
            lines.append(f"- 会话写文件：`{'`, `'.join(s['wrote_files'][:12])}`")
        if s.get("verification"):
            lines.append("- 验证命令：" + "；".join(
                f"{_text(v.get('cmd'), 120)}（{v.get('status')}）" for v in s["verification"][:6]))
        if s.get("closing_summary"):
            lines.append("- 收尾说明：")
            lines.append(s["closing_summary"])
        lines.append("")
    lines.append("## 工作区事实")
    if summary.get("git"):
        for g in summary["git"]:
            lines.append(f"- `{g['name']}`：branch={g.get('branch')} head={g.get('head')} dirty={g.get('dirty')} "
                         f"changed={len(g.get('changed_files') or [])} untracked={g.get('untracked_count', 0)}")
    else:
        lines.append("- 未发现 git 仓库")
    if summary.get("changed_files"):
        lines.append("- 改动文件：" + "、".join(
            f"{x['path']}({'/'.join(x['sources'])})" for x in summary["changed_files"][:20]))
    if summary.get("unknowns"):
        lines.append("")
        lines.append("## 未知与边界")
        for u in summary["unknowns"]:
            lines.append(f"- {u}")
    return "\n".join(lines).rstrip() + "\n"


def render_observe_brief(result: dict, repo: Path | None = None,
                         max_chars: int = DEFAULT_BRIEF_CHARS) -> str:
    """observe 默认输出：把原始扫描结果压成 ≤800 字符的状态快照（原始事件用 --full）。"""
    sessions = [s for s in (result.get("sessions") or []) if isinstance(s, dict) and "error" not in s]
    lines = [f"【ACC 观察简报 · 千问】扫描 {result.get('sessions_scanned', 0)} 个会话，"
             f"变更 {result.get('sessions_changed', 0)}，错误 {result.get('errors', 0)}，LLM 0"]
    if repo:
        lines.append(f"仓库过滤：{repo.name}（无关会话不输出）")
    if not sessions:
        lines.append("最近没有匹配的千问会话。")
    for s in sessions[:4]:
        title = _text(s.get("title") or s.get("external_session_id") or "?", 60)
        cls = s.get("classification") or "unknown"
        stop = s.get("failure_reason") or s.get("stop_reason") or s.get("external_status") or ""
        detail = _text(s.get("failure_detail") or "", 90)
        tail = f"：{detail}" if detail and cls in ("needs_takeover", "stale") else ""
        lines.append(f"- {title} [{cls}] {stop}{tail}")
    stuck = [s for s in sessions if s.get("classification") in ("needs_takeover", "stale")]
    if stuck:
        lines.append(f"卡住：{len(stuck)} 个会话需要关注；可运行 acc handoff from qianwen --repo <目录> 生成接手摘要。")
    else:
        lines.append("状态：未见卡住会话；无需接管时不必读交接包。")
    lines.append("边界：只读本地会话，零 LLM；完整事件加 --full 或 --format json。")
    return _fit_text(lines, max_chars)


def _resolve_repo(value: str) -> Path:
    repo = Path(value).expanduser()
    try:
        repo = repo.resolve()
    except Exception:
        pass
    if not repo.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{repo}")
    return repo


def cmd_handoff_from(args) -> int:
    source = str(getattr(args, "agent", "qianwen") or "qianwen").lower()
    if source not in ("qianwen", "all"):
        print(f"错误：暂只支持 qianwen（收到 {source}）")
        return 2
    try:
        repo = _resolve_repo(args.repo)
    except FileNotFoundError as e:
        print(f"错误：{e}")
        return 2
    home = Path(args.home).expanduser() if getattr(args, "home", None) else None
    try:
        summary = build_summary(repo, home=home, since_hours=float(args.since_hours or 72),
                                max_sessions=int(getattr(args, "max_sessions", 10) or 10),
                                session_hint=getattr(args, "session", None))
    except FileNotFoundError as e:
        print(f"错误：{e}")
        return 2
    if getattr(args, "format", "text") == "json":
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    elif getattr(args, "full", False):
        print(render_detail(summary), end="")
    else:
        print(render_brief(summary, max_chars=int(getattr(args, "max_chars", DEFAULT_BRIEF_CHARS)
                                                   or DEFAULT_BRIEF_CHARS)), end="")
    return 0