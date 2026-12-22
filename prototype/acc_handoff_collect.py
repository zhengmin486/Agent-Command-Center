#!/usr/bin/env python3
"""ACC 自动交接包采集器（无模型调用，零 LLM）。

从项目目录与本地只读数据源收集“接手需要知道什么”：
- git 状态 / 未提交改动 / 近期改动文件；
- WorkBuddy（国内版）与 WorkBuddy AI 的项目会话日志；
- 项目内 .workbuddy/memory 与 .workbuddy-ai/memory 日志；
- 必读文件清单。

输出 `.acc/HANDOFF.md` + `.acc/HANDOFF.json`，并在 AGENTS.md 顶部维护一个
受管引用块。所有内容均来自本地文件的确定性解析；不发起任何网络请求。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

SNAPSHOT_VERSION = 1
HANDOFF_REL = ".acc/HANDOFF.md"
HANDOFF_JSON_REL = ".acc/HANDOFF.json"
AGENTS_BLOCK_START = "<!-- ACC:HANDOFF:START -->"
AGENTS_BLOCK_END = "<!-- ACC:HANDOFF:END -->"

MAX_SESSION_FILE_BYTES = 12 * 1024 * 1024
MAX_SESSIONS_DEFAULT = 6
MAX_DECISIONS = 8
MAX_NEXT = 5
MAX_DO_NOT_REDO = 4
MAX_WORK_FILES = 12
MAX_RECENT_FILES = 8

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "target", "build", "dist", "out",
    "browser-data", "logs", "log", "__pycache__", ".gradle", ".venv", "venv",
    ".idea", ".vscode", "_archive", "resumes_custom", "resumes", "backups",
}
SOURCE_EXTS = {
    ".py", ".java", ".kt", ".kts", ".ts", ".tsx", ".js", ".jsx", ".vue",
    ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".cs", ".rb", ".php", ".swift",
    ".sql", ".gradle", ".md", ".json", ".yaml", ".yml", ".toml",
}
LOG_LIKE_RE = re.compile(r"(?i)(\.log$|\.err$|\.bak|\.backup|\.tmp$|\.png$|\.jpg$|\.pdf$|\.zip$|\.jar$)")
DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")
WHY_RE = re.compile(r"(根因|原因|因为|所以|为了|取舍|拍板|口径|边界|原则|结论|避免|防止|而不是|由于|决定|为什么|背景|教训|踩坑)")
NEXT_RE = re.compile(r"(下一步|待办|待确认|待定|遗留|下次注意|TODO|未完成|待决|后续跟进)")
DONE_RE = re.compile(r"(已完成|已落地|已修复|改完|已投出|已处理|收尾完毕|全部通过|回归通过|不再|无需)")
FILE_KEYS = ("file_path", "path", "notebook_path", "target_file", "filePath")


def _now_local() -> datetime:
    return datetime.now().astimezone()


def _iso_local(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _strip_ws(text: str) -> str:
    return " ".join(str(text or "").split())


def _run_git(repo: Path, args: list[str], timeout: int = 12) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except Exception as e:  # git 不存在/超时/权限
        return 1, "", str(e)


def _find_git_repos(repo: Path) -> list[Path]:
    """返回项目根或直接子目录里的 git 仓库（最多 6 个）。"""
    code, out, _ = _run_git(repo, ["rev-parse", "--show-toplevel"])
    if code == 0 and out.strip():
        top = Path(out.strip().splitlines()[0])
        try:
            top = top.resolve()
        except Exception:
            pass
        if top.exists():
            return [top]
    found: list[Path] = []
    try:
        children = sorted([p for p in repo.iterdir() if p.is_dir()], key=lambda p: p.name.lower())
    except Exception:
        children = []
    for child in children:
        if child.name.lower() in SKIP_DIRS:
            continue
        if (child / ".git").exists():
            found.append(child.resolve())
            if len(found) >= 6:
                break
    return found


def _parse_shortstat(text: str) -> dict:
    out = {"files": 0, "insertions": 0, "deletions": 0}
    m = re.search(r"(\d+) files? changed", text)
    if m:
        out["files"] = int(m.group(1))
    m = re.search(r"(\d+) insertions?\(\+\)", text)
    if m:
        out["insertions"] = int(m.group(1))
    m = re.search(r"(\d+) deletions?\(-\)", text)
    if m:
        out["deletions"] = int(m.group(1))
    return out


def _git_snapshot(repo: Path) -> dict:
    code, head, _ = _run_git(repo, ["rev-parse", "--short", "HEAD"])
    head = head.strip() if code == 0 else ""
    code, branch, _ = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch.strip() if code == 0 else ""
    code, last_commit, _ = _run_git(repo, ["log", "-1", "--date=short", "--format=%h %ad %s"])
    last_commit = last_commit.strip() if code == 0 else ""
    code, shortstat, _ = _run_git(repo, ["diff", "--shortstat"])
    diffstat = _parse_shortstat(shortstat if code == 0 else "")
    code, status_out, _ = _run_git(repo, ["status", "--porcelain=v1"])
    modified: list[str] = []
    untracked: list[str] = []
    for line in (status_out or "").splitlines():
        if len(line) < 4:
            continue
        code_part, path = line[:2], line[3:].strip()
        if path.startswith('"') and path.endswith('"'):
            path = path[1:-1]
        if code_part == "??":
            untracked.append(path)
        else:
            modified.append(path)
    staged_or_changed = len([p for p in modified])
    code, diff_names, _ = _run_git(repo, ["diff", "--name-only"])
    changed_names = [x.strip() for x in (diff_names or "").splitlines() if x.strip()]
    if not changed_names:
        changed_names = modified
    untracked_src = [p for p in untracked if Path(p).suffix.lower() in SOURCE_EXTS and not LOG_LIKE_RE.search(p)]
    dirty = bool(modified or untracked)
    return {
        "path": str(repo),
        "name": repo.name,
        "branch": branch,
        "head": head,
        "last_commit": last_commit,
        "dirty": dirty,
        "tracked_changed": staged_or_changed,
        "changed_files": modified[:MAX_WORK_FILES],
        "diffstat": diffstat,
        "untracked_count": len(untracked),
        "untracked_source": untracked_src[:12],
    }


def _recent_files(repo: Path, cutoff_ts: float, limit: int = MAX_RECENT_FILES) -> list[dict]:
    """项目内近期改动文件（非 git 根目录时用来补充现场；排除生成物/日志）。"""
    items: list[tuple[float, Path]] = []
    max_depth = 3
    base_parts = len(repo.parts)
    try:
        for root, dirs, files in os.walk(repo):
            root_path = Path(root)
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            if len(root_path.parts) - base_parts >= max_depth:
                dirs[:] = []
            for fn in files:
                p = root_path / fn
                if p.suffix.lower() not in SOURCE_EXTS or LOG_LIKE_RE.search(fn):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_mtime < cutoff_ts or st.st_size > 2 * 1024 * 1024:
                    continue
                items.append((st.st_mtime, p))
    except Exception:
        pass
    items.sort(key=lambda x: x[0], reverse=True)
    out = []
    for mtime, p in items[:limit]:
        try:
            rel = p.relative_to(repo).as_posix()
        except ValueError:
            rel = p.name
        out.append({
            "path": rel,
            "mtime": datetime.fromtimestamp(mtime).astimezone().strftime("%Y-%m-%d %H:%M"),
            "size_kb": round(p.stat().st_size / 1024, 1),
        })
    return out


# ---------------------------------------------------------------------------
# WorkBuddy / WorkBuddy AI 会话日志（只读）
# ---------------------------------------------------------------------------

def _encoded_project_names(repo: Path) -> list[str]:
    names = set()
    for s in {str(repo), str(repo).replace("\\", "/")}:
        s = s.rstrip("\\/")
        names.add(re.sub(r"[:\\/]+", "-", s))
        names.add(re.sub(r"[:\\/]+", "-", s).replace(" ", "-"))
    # 也支持只取最后一段（某些版本的项目目录按工作区名编码）
    names.add(repo.name)
    return sorted(n for n in names if n)


def _workbuddy_project_dirs(home: Path, repo: Path) -> list[Path]:
    projects = home / "projects"
    if not projects.is_dir():
        return []
    try:
        dirs = [p for p in projects.iterdir() if p.is_dir()]
    except Exception:
        return []
    wanted = {n.casefold() for n in _encoded_project_names(repo)}
    matched = [p for p in dirs if p.name.casefold() in wanted]
    return matched


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict):
            if item.get("type") in ("text", "input_text", "output_text"):
                parts.append(str(item.get("text") or ""))
    return "\n".join(parts)


def _clean_user_query(raw: str) -> str:
    text = str(raw or "")
    # 去掉系统注入块
    text = re.sub(r"<system-reminder[\s\S]*?</system-reminder>", "", text)
    text = re.sub(r"<system-reminder[\s\S]*$", "", text)
    # 优先取 <user_query> 包裹的真实请求
    queries = re.findall(r"<user_query>([\s\S]*?)</user_query>", text)
    if queries:
        text = "\n".join(queries)
    elif re.search(r"<(conversation_history_summary|cb_summary|task-notification)>", text):
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = _strip_ws(text)
    # 过滤系统生成的“继续上文”伪用户消息
    if re.match(r"(?i)^(please continue with the conversation|this session is being continued|summary:|conversation summary)", text):
        return ""
    return text


def _collect_paths(obj, out: set[str], depth: int = 0):
    if depth > 4:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FILE_KEYS and isinstance(v, str):
                p = v.strip()
                if p and len(p) <= 260 and not p.startswith(("http://", "https://")):
                    out.add(p.replace("\\", "/"))
            else:
                _collect_paths(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _collect_paths(v, out, depth + 1)


def _why_lines(text: str, limit: int = 4) -> list[str]:
    out: list[str] = []
    for raw in str(text or "").splitlines():
        line = re.sub(r"^\s*(?:[-*+>]|\d+[.)、])\s*", "", raw).strip()
        line = line.replace("**", "").strip()
        if len(line) < 12 or len(line) > 320:
            continue
        if WHY_RE.search(line) and line not in out:
            out.append(line)
        if len(out) >= limit:
            break
    return out


def _parse_session_file(path: Path, agent_label: str, repo: Path) -> dict | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size > MAX_SESSION_FILE_BYTES:
        return None
    users: list[str] = []
    assistant_texts: list[str] = []
    files: set[str] = set()
    first_ts = None
    last_ts = None
    session_id = path.stem
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"message"' not in line and '"function_call"' not in line and '"session-meta"' not in line and '"ai-title"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                ts = o.get("timestamp")
                if isinstance(ts, (int, float)):
                    first_ts = ts if first_ts is None else min(first_ts, ts)
                    last_ts = ts if last_ts is None else max(last_ts, ts)
                t = o.get("type")
                if t == "session-meta":
                    session_id = str(o.get("sessionId") or session_id)
                    continue
                if t == "function_call":
                    try:
                        args = json.loads(o.get("arguments") or "{}")
                        _collect_paths(args, files)
                    except Exception:
                        pass
                    continue
                if t != "message":
                    continue
                role = o.get("role")
                text = _content_text(o.get("content"))
                if role == "user":
                    q = _clean_user_query(text)
                    if q and q not in users:
                        users.append(q)
                elif role == "assistant":
                    clean = _strip_ws(text)
                    if clean:
                        assistant_texts.append(clean)
    except Exception:
        return None

    if not users and not assistant_texts:
        return None
    meaningful = [u for u in users if len(u) >= 8]
    request = meaningful[0] if meaningful else (users[0] if users else "")
    last_user = users[-1] if users else ""
    last_asst = assistant_texts[-1] if assistant_texts else ""
    if len(meaningful) > 1:
        last_meaningful = meaningful[-1]
    else:
        last_meaningful = request
    # 只保留项目内文件（相对路径），避免把其他客户端/用户目录路径带进交接包
    rel_files = []
    repo_str = str(repo).replace("\\", "/").rstrip("/")
    for p in sorted(files):
        norm = p.replace("\\", "/")
        if repo_str and norm.casefold().startswith(repo_str.casefold() + "/"):
            rel_files.append(norm[len(repo_str) + 1:])
        elif not re.match(r"^(?:[A-Za-z]:/|/)", norm) and not norm.startswith("../") \
                and not LOG_LIKE_RE.search(norm) and norm.endswith((".py", ".java", ".ts", ".tsx", ".md", ".json")):
            rel_files.append(norm.lstrip("./"))
    rel_files = list(dict.fromkeys(rel_files))[:6]
    start_dt = datetime.fromtimestamp((first_ts or st.st_mtime) / 1000).astimezone() if first_ts else datetime.fromtimestamp(st.st_mtime).astimezone()
    end_dt = datetime.fromtimestamp((last_ts or st.st_mtime * 1000) / 1000).astimezone() if last_ts else datetime.fromtimestamp(st.st_mtime).astimezone()
    return {
        "agent": agent_label,
        "session": session_id[:8],
        "started_at": start_dt.strftime("%Y-%m-%d %H:%M"),
        "ended_at": end_dt.strftime("%Y-%m-%d %H:%M"),
        "end_ts": end_dt.timestamp(),
        "request": _clip(request, 160),
        "last_user": _clip(last_user, 100) if last_user and last_user != request else "",
        "last_request": _clip(last_meaningful, 120) if last_meaningful and last_meaningful != request else "",
        "result": _clip(last_asst, 260),
        "why": _why_lines(last_asst, 2),
        "files": rel_files[:5],
        "user_turns": len(users),
        "assistant_turns": len(assistant_texts),
        "source_path": str(path),
    }


def _collect_sessions(repo: Path, cutoff_ts: float, max_sessions: int,
                      workbuddy_home: Path | None = None,
                      workbuddy_ai_home: Path | None = None) -> list[dict]:
    homes = [
        ("workbuddy", workbuddy_home or Path(os.environ.get("ACC_WORKBUDDY_HOME") or (Path.home() / ".workbuddy"))),
        ("workbuddy-ai", workbuddy_ai_home or Path(os.environ.get("ACC_WORKBUDDY_AI_HOME") or (Path.home() / ".workbuddy-ai"))),
    ]
    candidates: list[tuple[float, str, Path]] = []
    for label, home in homes:
        for pdir in _workbuddy_project_dirs(home, repo):
            try:
                for f in pdir.glob("*.jsonl"):
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    if st.st_mtime >= cutoff_ts and st.st_size <= MAX_SESSION_FILE_BYTES:
                        candidates.append((st.st_mtime, label, f))
            except Exception:
                continue
    candidates.sort(key=lambda x: x[0], reverse=True)
    sessions: list[dict] = []
    for mtime, label, f in candidates[: max_sessions * 3]:
        s = _parse_session_file(f, label, repo)
        if s:
            sessions.append(s)
        if len(sessions) >= max_sessions:
            break
    sessions.sort(key=lambda x: x["end_ts"], reverse=True)
    return sessions


# ---------------------------------------------------------------------------
# 项目记忆日志（.workbuddy/memory / .workbuddy-ai/memory）
# ---------------------------------------------------------------------------

def _memory_dirs(repo: Path) -> list[tuple[str, Path]]:
    return [
        ("workbuddy-memory", repo / ".workbuddy" / "memory"),
        ("workbuddy-ai-memory", repo / ".workbuddy-ai" / "memory"),
    ]


def _collect_memory(repo: Path, cutoff_ts: float, since_hours: int) -> dict:
    decisions: list[dict] = []
    next_items: list[dict] = []
    done_items: list[dict] = []
    files_used: list[str] = []
    seen = set()

    def add(bucket: list, source: str, text: str, limit: int, tag: str):
        text = _strip_ws(text)
        if not text or len(text) < 6:
            return
        key = (tag, text[:120])
        if key in seen:
            return
        seen.add(key)
        if len(bucket) < limit:
            bucket.append({"time": tag, "source": source, "text": _clip(text, 240)})

    for label, mdir in _memory_dirs(repo):
        if not mdir.is_dir():
            continue
        candidates = []
        try:
            for f in mdir.glob("*.md"):
                if f.name in ("MEMORY.md", "INDEX.md") or f.name.startswith("_"):
                    continue
                m = DATE_FILE_RE.match(f.name)
                if not m:
                    continue
                try:
                    st = f.stat()
                except OSError:
                    continue
                # 文件名日期在窗口内，或文件最近被修改过
                try:
                    fdate = datetime.strptime(m.group(1), "%Y-%m-%d").date()
                    cutoff_date = (datetime.now() - timedelta(hours=since_hours)).date()
                    if fdate < cutoff_date and st.st_mtime < cutoff_ts:
                        continue
                except Exception:
                    pass
                if st.st_size > 512 * 1024:
                    continue
                candidates.append((st.st_mtime, f, m.group(1)))
        except Exception:
            continue
        candidates.sort(key=lambda x: x[0], reverse=True)
        for _, f, date_str in candidates[:6]:
            files_used.append(f"{label}/{f.name}")
            try:
                lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
            except Exception:
                continue
            heading = ""
            per_file = 0
            for raw in lines:
                line = raw.strip()
                if not line:
                    continue
                if line.startswith("#"):
                    heading = line.lstrip("#").strip()
                    continue
                if line.startswith(("-", "*", "+")) or re.match(r"^\d+[.)、]\s+", line):
                    body = re.sub(r"^(?:[-*+]|\d+[.)、])\s+", "", line).strip()
                    src = f"memory:{f.name}" + (f" § {heading}" if heading else "")
                    # 决策/原因/背景
                    if WHY_RE.search(body) or WHY_RE.search(heading):
                        add(decisions, src, body, MAX_DECISIONS, date_str)
                        per_file += 1
                    if NEXT_RE.search(body):
                        add(next_items, src, body, MAX_NEXT, date_str)
                    if DONE_RE.search(body) and len(body) >= 12:
                        add(done_items, src, body, MAX_DO_NOT_REDO, date_str)
                if per_file >= 12:
                    break

    # 去重后按时间倒序
    for bucket in (decisions, next_items, done_items):
        bucket.sort(key=lambda x: x.get("time", ""), reverse=True)
    return {
        "decisions": decisions,
        "next": next_items,
        "done_markers": done_items,
        "files": files_used,
    }


# ---------------------------------------------------------------------------
# 必读文件
# ---------------------------------------------------------------------------

def _read_first(repo: Path) -> list[dict]:
    candidates = [
        "AGENTS.md",
        "README.md",
        ".workbuddy/memory/MEMORY.md",
        ".workbuddy/memory/INDEX.md",
        ".workbuddy-ai/memory/MEMORY.md",
    ]
    for rel_dir in (".workbuddy/memory", ".workbuddy-ai/memory"):
        p = repo / rel_dir
        if p.is_dir():
            try:
                rules = sorted(p.glob("RULES-*.md"))
                for r in rules[:4]:
                    candidates.append(f"{rel_dir}/{r.name}")
            except Exception:
                pass
    out: list[dict] = []
    seen = set()
    for rel in candidates:
        if rel in seen:
            continue
        seen.add(rel)
        p = repo / rel
        if p.is_file():
            try:
                out.append({"path": rel, "size_kb": round(p.stat().st_size / 1024, 1)})
            except OSError:
                pass
    return out[:8]


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def build_snapshot(repo: Path, since_hours: int = 72, max_sessions: int = MAX_SESSIONS_DEFAULT,
                   now: datetime | None = None,
                   workbuddy_home: Path | None = None,
                   workbuddy_ai_home: Path | None = None) -> dict:
    repo = Path(repo).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{repo}")
    now = now or _now_local()
    cutoff_ts = now.timestamp() - since_hours * 3600
    cutoff_dt = now - timedelta(hours=since_hours)

    git_repos = _find_git_repos(repo)
    git_list = [_git_snapshot(r) for r in git_repos]
    recent = _recent_files(repo, cutoff_ts)
    sessions = _collect_sessions(repo, cutoff_ts, max_sessions, workbuddy_home, workbuddy_ai_home)
    memory = _collect_memory(repo, cutoff_ts, since_hours)
    read_first = _read_first(repo)

    sources = ["git", "recent-files", "memory", "workbuddy-sessions"]
    if not git_list:
        sources.remove("git")
    if not sessions:
        sources.remove("workbuddy-sessions")

    unknowns: list[str] = []
    unknowns.append("未接入的 Agent（如豆包桌面会话）上下文可能未覆盖；本包只汇总本地可读证据。")
    if git_list and any(g["dirty"] for g in git_list):
        unknowns.append("存在未提交改动：需核对哪些属于本轮、哪些是历史遗留，不要直接覆盖或回滚。")
    if not sessions:
        unknowns.append(f"最近 {since_hours} 小时未找到匹配的 WorkBuddy / WorkBuddy AI 会话日志（可能在其他目录、其他客户端或已过期）。")
    if not memory["files"]:
        unknowns.append(f"最近 {since_hours} 小时未找到项目 memory 日志。")
    if not git_list:
        unknowns.append("项目根不是 git 仓库，也没有发现直接子目录 git 仓库；改动原因缺少 commit/diff 证据。")

    return {
        "version": SNAPSHOT_VERSION,
        "generated_at": _iso_local(now),
        "generated_at_display": now.strftime("%Y-%m-%d %H:%M"),
        "repo": str(repo),
        "repo_name": repo.name,
        "since_hours": since_hours,
        "sources": sources,
        "llm_calls": 0,
        "read_first": read_first,
        "timeline": sessions,
        "memory_files": memory["files"],
        "decisions": memory["decisions"],
        "next": memory["next"],
        "done_markers": memory["done_markers"],
        "workspace": {
            "git": git_list,
            "recent_files": recent,
        },
        "unknowns": unknowns,
    }


def render_markdown(snap: dict) -> str:
    lines: list[str] = []
    lines.append(f"# ACC 自动交接包 · {snap.get('repo_name') or 'project'}")
    lines.append("")
    lines.append(
        f"> 生成时间：{snap.get('generated_at_display')}｜范围：最近 {snap.get('since_hours', 72)} 小时"
        f"｜方式：本地确定性解析（llm_calls=0）"
    )
    lines.append(f"> 仓库：`{snap.get('repo')}`｜来源：{', '.join(snap.get('sources') or []) or '无'}")
    lines.append("> 本文件由 `acc handoff snapshot` 生成；接手后先按“工作区事实”核对当前状态。")
    lines.append("")

    lines.append("## 1. 先看这些（必读文件）")
    if snap.get("read_first"):
        for f in snap["read_first"]:
            lines.append(f"- `{f['path']}`（{f['size_kb']} KB）")
    else:
        lines.append("- 未发现常见入口文件；先看项目根目录与最近改动文件。")
    lines.append("")

    lines.append("## 2. 最近在做什么（按时间倒序）")
    timeline = snap.get("timeline") or []
    if timeline:
        for s in timeline:
            who = "WorkBuddy AI" if s["agent"] == "workbuddy-ai" else "WorkBuddy"
            lines.append(f"- **{s['ended_at']} · {who}**（会话 `{s['session']}`，{s['user_turns']} 轮用户消息）")
            lines.append(f"  - 请求：{_clip(s['request'], 160)}")
            if s.get("last_request"):
                lines.append(f"  - 最后请求：{_clip(s['last_request'], 120)}")
            if s.get("result"):
                lines.append(f"  - 最后产出：{_clip(s['result'], 260)}")
            for w in (s.get("why") or [])[:1]:
                lines.append(f"  - 原因/依据摘录：{_clip(w, 170)}")
            if s.get("files"):
                lines.append(f"  - 涉及文件：`{'`, `'.join(s['files'][:4])}`")
    else:
        lines.append("- 指定时间窗口内没有找到 WorkBuddy / WorkBuddy AI 会话日志。")
    lines.append("")

    lines.append("## 3. 为什么这样做 / 已做决策（来自日志，需核实）")
    decisions = snap.get("decisions") or []
    if decisions:
        for d in decisions[:MAX_DECISIONS]:
            lines.append(f"- [{d['time']}] `{d['source']}`：{_clip(d['text'], 190)}")
    else:
        lines.append("- 日志中未抽取到明确的“为什么/根因/决策”语句；请以工作区事实和会话原文为准。")
    lines.append("")

    lines.append("## 4. 工作区事实（git / 文件状态）")
    git_list = (snap.get("workspace") or {}).get("git") or []
    if git_list:
        for g in git_list:
            lines.append(f"### `{g['name']}`（git）")
            branch = g.get("branch") or "(detached)"
            lines.append(f"- 分支：`{branch}`；HEAD：`{g.get('head') or '?'}`；最后提交：{g.get('last_commit') or '无'}")
            ds = g.get("diffstat") or {}
            if g.get("dirty"):
                summary = (
                    f"- **未提交**：{g.get('tracked_changed', 0)} 个已跟踪文件改动"
                    f"（+{ds.get('insertions', 0)} / -{ds.get('deletions', 0)}），"
                    f"未跟踪 {g.get('untracked_count', 0)} 个"
                )
                lines.append(summary)
                if g.get("changed_files"):
                    lines.append(f"- 改动文件（前 {len(g['changed_files'])}）：`{'`, `'.join(g['changed_files'][:12])}`")
                if g.get("untracked_source"):
                    lines.append(f"- 未跟踪源码（部分）：`{'`, `'.join(g['untracked_source'][:8])}`")
            else:
                lines.append("- 工作区干净（无未提交改动）")
            lines.append("")
    else:
        lines.append("- 未发现 git 仓库。")
    recent = (snap.get("workspace") or {}).get("recent_files") or []
    if recent:
        lines.append("### 项目内近期改动文件（非日志）")
        for f in recent[:MAX_RECENT_FILES]:
            lines.append(f"- `{f['path']}`（{f['mtime']}，{f['size_kb']} KB）")
        lines.append("")

    lines.append("## 5. 下一步 / 未决（来自日志，需核实）")
    if snap.get("next"):
        for item in snap["next"][:MAX_NEXT]:
            lines.append(f"- [{item['time']}] {_clip(item['text'], 180)}（`{item['source']}`）")
    else:
        lines.append("- 日志中未抽取到明确下一步；请结合最近一次请求与未提交改动判断。")
    lines.append("")

    lines.append("## 6. 不要重复做（日志中标为完成，按工作区核实）")
    if snap.get("done_markers"):
        for item in snap["done_markers"][:MAX_DO_NOT_REDO]:
            lines.append(f"- [{item['time']}] {_clip(item['text'], 180)}（`{item['source']}`）")
    else:
        lines.append("- 无明确“已完成”标记；完成情况以代码/产物核对为准。")
    lines.append("")

    lines.append("## 7. 未知与边界")
    for u in snap.get("unknowns") or []:
        lines.append(f"- {u}")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_resume(snap: dict, fmt: str = "prompt", max_chars: int = 6000) -> str:
    md = render_markdown(snap)
    if fmt == "md":
        return md
    if fmt == "json":
        return json.dumps(snap, ensure_ascii=False, indent=2)
    header = (
        f"你正在接手项目 `{snap.get('repo')}`。先读 `.acc/HANDOFF.md`（ACC 自动生成于 "
        f"{snap.get('generated_at_display')}，零 LLM 本地汇总）。\n"
        "请先核对“工作区事实”，不要重复已完成事项；缺少证据的地方明确说明。\n\n---\n\n"
    )
    body = md
    limit = max(1000, max_chars - len(header))
    if len(body) > limit:
        body = body[: max(0, limit - 30)].rstrip() + "\n…（已截断，完整内容见 .acc/HANDOFF.md）\n"
    return header + body


def ensure_agents_block(repo: Path, snap: dict) -> bool:
    agents = repo / "AGENTS.md"
    block = (
        f"{AGENTS_BLOCK_START}\n"
        f"> **接手必读**：先读 [`.acc/HANDOFF.md`](.acc/HANDOFF.md)（ACC 自动生成于 {snap.get('generated_at_display')}，"
        f"包含最近改动、原因、下一步与未验证项）。\n"
        f"> 新会话可直接运行 `acc handoff resume --repo .` 获取启动摘要。\n"
        f"{AGENTS_BLOCK_END}\n"
    )
    try:
        if agents.exists():
            text = agents.read_text(encoding="utf-8", errors="ignore")
        else:
            text = ""
        pattern = re.compile(re.escape(AGENTS_BLOCK_START) + r"[\s\S]*?" + re.escape(AGENTS_BLOCK_END) + r"\n?", re.M)
        if pattern.search(text):
            new_text = pattern.sub(block, text, count=1)
        else:
            new_text = block + ("\n" + text if text else "")
        if new_text != text or not agents.exists():
            agents.write_text(new_text, encoding="utf-8")
            return True
    except Exception:
        return False
    return False


def write_snapshot(repo: Path, snap: dict, agents_md: bool = True) -> dict:
    repo = Path(repo).expanduser().resolve()
    md = render_markdown(snap)
    acc_dir = repo / ".acc"
    acc_dir.mkdir(parents=True, exist_ok=True)
    md_path = acc_dir / "HANDOFF.md"
    json_path = acc_dir / "HANDOFF.json"
    md_path.write_text(md, encoding="utf-8")
    json_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    agents_updated = ensure_agents_block(repo, snap) if agents_md else False
    digest = hashlib_sha256(md)
    return {
        "md_path": str(md_path),
        "json_path": str(json_path),
        "rel": HANDOFF_REL,
        "chars": len(md),
        "sha256": digest,
        "agents_md_updated": agents_updated,
        "generated_at": snap.get("generated_at"),
    }


def hashlib_sha256(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()