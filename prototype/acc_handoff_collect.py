#!/usr/bin/env python3
"""ACC 自动交接包采集器（无模型调用，零 LLM）。

从项目目录与本地只读数据源收集“接手需要知道什么”：
- git 状态 / 未提交改动 / 近期改动文件；
- WorkBuddy（国内版）与 WorkBuddy AI 的项目会话日志；
- 项目内 .workbuddy/memory 与 .workbuddy-ai/memory 日志；
- 必读文件清单。

输出 `.acc/HANDOFF.md` + `.acc/HANDOFF.json`，并在 AGENTS.md 顶部维护一个
受管引用块。所有内容均来自本地文件的确定性解析；不发起任何网络请求。

v1.12 新增：
- 记忆校验：把 memory 自述、会话产出与工作区事实（文件是否存在、git 是否干净/
  是否已提交、是否附测试证据）逐条对照，标出 需复核 / 文件缺失 / 未验证；
- 自动刷新：用输入指纹（git 状态与 diff、memory 与会话文件 mtime、非 git 源码）
  判断是否需要重写交接包，供 `acc handoff auto` 与 `acc daemon --handoff-repo`
  零 LLM 周期刷新。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import acc_decisions as ad

SNAPSHOT_VERSION = 3
FINGERPRINT_VERSION = 1
HANDOFF_REL = ".acc/HANDOFF.md"
HANDOFF_JSON_REL = ".acc/HANDOFF.json"
AGENTS_BLOCK_START = "<!-- ACC:HANDOFF:START -->"
AGENTS_BLOCK_END = "<!-- ACC:HANDOFF:END -->"

MAX_SESSION_FILE_BYTES = 12 * 1024 * 1024
MAX_SESSIONS_DEFAULT = 6
MAX_DECISIONS = 8
MAX_NEXT = 5
MAX_DO_NOT_REDO = 6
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
CLAIM_PATH_TOKEN_RE = re.compile(
    r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]+\.(?:py|java|kt|kts|ts|tsx|js|jsx|vue|go|rs|c|cc|cpp|h|cs|rb|php|swift|sql|md|json|ya?ml|toml))"
)
COMMIT_CLAIM_RE = re.compile(r"(已提交|提交了|已推送|推送了|已合并|commit|push|merge)", re.I)
TEST_CLAIM_RE = re.compile(r"(测试|回归|验收|自检|pytest|unittest|tests?\s+(?:ok|pass)|通过)", re.I)
CODE_DONE_RE = re.compile(r"(已修复|已实现|已落地|已改|改完|已处理|已完成|已删除|已迁移|重构|修复)")
VERIFY_STATUS_LABEL = {
    "ok": "通过", "needs_review": "需复核", "missing_file": "文件缺失", "unverified": "未验证",
}
GIT_EXCLUDE_PATHSPECS = [
    ".", ":(exclude).acc", ":(exclude).workbuddy", ":(exclude).workbuddy-ai", ":(exclude)AGENTS.md",
]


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
    code, shortstat, _ = _run_git(repo, ["diff", "--shortstat", "--", *GIT_EXCLUDE_PATHSPECS])
    diffstat = _parse_shortstat(shortstat if code == 0 else "")
    code, status_out, _ = _run_git(repo, ["status", "--porcelain=v1", "--", *GIT_EXCLUDE_PATHSPECS])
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
    code, diff_names, _ = _run_git(repo, ["diff", "--name-only", "--", *GIT_EXCLUDE_PATHSPECS])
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
    user_turns: list[dict] = []
    assistant_recent: list[str] = []
    last_role = ""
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
                    if q:
                        last_role = "user"
                        ts_ms = int(ts) if isinstance(ts, (int, float)) else 0
                        if ts_ms and ts_ms < 10_000_000_000:
                            ts_ms = int(ts_ms * 1000)
                        tlabel = datetime.fromtimestamp(ts_ms / 1000).astimezone().strftime("%m-%d %H:%M") if ts_ms else ""
                        user_turns.append({"ts_ms": ts_ms, "time": tlabel, "text": _clip(q, 320)})
                elif role == "assistant":
                    clean = _strip_ws(text)
                    if clean:
                        assistant_texts.append(clean)
                        assistant_recent.append(_clip(clean, 700))
                        last_role = "assistant"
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
            rel_files.append(_norm_rel_path(norm))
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
        "user_inputs": user_turns[:80],
        "assistant_recent": assistant_recent[-5:],
        "interrupted": last_role == "user",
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
                    if DONE_RE.search(body) and len(body) >= 8:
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
# 记忆校验：Agent 自述 vs 工作区事实（v1.12，零 LLM）
# ---------------------------------------------------------------------------

def _norm_rel_path(raw: str) -> str:
    p = str(raw or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _extract_claim_files(text: str) -> list[str]:
    """从自述文本中提取项目内相对文件路径（忽略绝对路径/命令/URL）。"""
    found: list[str] = []
    candidates = [m.group(1).strip() for m in re.finditer(r"`([^`\n]{1,200})`", str(text or ""))]
    candidates += CLAIM_PATH_TOKEN_RE.findall(str(text or ""))
    for raw in candidates:
        c = raw.strip().rstrip(".,;:()[]{}'\"")
        if not c or any(ch in c for ch in (" ", "\t", "\n")):
            continue
        if c.startswith(("http://", "https://", "/")) or re.match(r"^[A-Za-z]:[\\/]", c):
            continue
        c = _norm_rel_path(c)
        if ".." in c.split("/"):
            continue
        if Path(c).suffix.lower() not in SOURCE_EXTS:
            continue
        if c not in found:
            found.append(c)
    return found[:6]


def _evaluate_claim(repo: Path, git_list: list[dict], text: str,
                    hinted_files: list[str] | None = None) -> dict:
    files: list[str] = []
    for f in list(hinted_files or []) + _extract_claim_files(text):
        f = _norm_rel_path(f)
        if f and f not in files:
            files.append(f)
    files = files[:6]
    present: list[str] = []
    missing: list[str] = []
    for rel in files:
        try:
            exists = (repo / rel).exists()
        except OSError:
            exists = False
        if exists:
            present.append(rel)
        elif "/" in rel or rel in ("AGENTS.md", "README.md"):
            missing.append(rel)
        # 仅提到裸文件名时无法判断所在目录，不按缺失处理
    dirty_repos = [g.get("name") or g.get("path") for g in git_list if g.get("dirty")]
    if missing:
        return {
            "status": "missing_file",
            "evidence": f"引用的文件不存在：{', '.join(missing[:3])}",
            "files": files, "missing_files": missing,
        }
    if COMMIT_CLAIM_RE.search(text or ""):
        if not git_list:
            return {"status": "unverified", "evidence": "未发现 git 仓库，无法核对提交声明",
                    "files": files, "missing_files": []}
        if dirty_repos:
            return {"status": "needs_review",
                    "evidence": f"存在未提交改动（{', '.join(dirty_repos[:3])}），提交声明需核实",
                    "files": files, "missing_files": []}
        heads = ", ".join(f"{g.get('name')}@{g.get('head') or '?'}" for g in git_list[:3])
        return {"status": "ok", "evidence": f"git 工作区干净（{heads}）",
                "files": files, "missing_files": []}
    if TEST_CLAIM_RE.search(text or ""):
        return {"status": "unverified",
                "evidence": "交接包未附测试结果记录；接手后请重跑验收命令核实",
                "files": files, "missing_files": []}
    if files:
        if dirty_repos:
            return {"status": "needs_review",
                    "evidence": f"文件存在，但工作区有未提交改动（{', '.join(dirty_repos[:3])}）",
                    "files": files, "missing_files": []}
        return {"status": "ok", "evidence": f"引用文件存在：{', '.join(present[:3])}；工作区干净",
                "files": files, "missing_files": []}
    if CODE_DONE_RE.search(text or ""):
        if not git_list:
            return {"status": "unverified", "evidence": "非 git 项目且未指定文件，无法核对完成声明",
                    "files": files, "missing_files": []}
        if dirty_repos:
            return {"status": "needs_review",
                    "evidence": f"工作区有未提交改动（{', '.join(dirty_repos[:3])}），完成声明可能未落地/未提交",
                    "files": files, "missing_files": []}
        return {"status": "unverified", "evidence": "工作区干净但未指定文件，无法逐项核对完成声明",
                "files": files, "missing_files": []}
    return {"status": "unverified", "evidence": "无机器可核对证据（未指定文件/提交/测试）",
            "files": files, "missing_files": []}


SESSION_CLAIM_RE = re.compile(
    r"(已完成|已实现|已修复|已落地|已提交|已处理|已改|收尾|落地完|处理完|完了|通过|ALL OK|已投出|已完成)"
)


def _verify_claims(repo: Path, git_list: list[dict], timeline: list[dict],
                   memory: dict) -> dict:
    claims: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, source: str, text: str, hinted_files: list[str] | None = None):
        text = _strip_ws(text)
        if len(text) < 6:
            return
        key = (kind, text[:120])
        if key in seen:
            return
        seen.add(key)
        ev = _evaluate_claim(repo, git_list, text, hinted_files)
        claims.append({
            "kind": kind,
            "source": source,
            "text": _clip(text, 220),
            **ev,
        })

    for item in memory.get("done_markers") or []:
        add("done", f"memory:{item.get('source', '')}", item.get("text", ""))
    for item in memory.get("decisions") or []:
        text = item.get("text", "")
        if _extract_claim_files(text) or CODE_DONE_RE.search(text) or COMMIT_CLAIM_RE.search(text):
            add("decision", f"memory:{item.get('source', '')}", text)
    for s in timeline or []:
        src = f"session:{s.get('agent', '?')}:{s.get('session', '?')}"
        text = s.get("result") or ""
        if not (SESSION_CLAIM_RE.search(text) or COMMIT_CLAIM_RE.search(text)
                or TEST_CLAIM_RE.search(text)):
            continue
        add("session", src, text, s.get("files") or [])
    claims = claims[:16]
    summary = {"checked": len(claims), "ok": 0, "needs_review": 0,
               "missing_file": 0, "unverified": 0}
    for c in claims:
        st = c.get("status", "unverified")
        summary[st] = summary.get(st, 0) + 1
    flagged = summary["needs_review"] + summary["missing_file"] + summary["unverified"]
    return {"summary": summary, "flagged": flagged, "claims": claims}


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
                   workbuddy_ai_home: Path | None = None,
                   fingerprint: str | None = None) -> dict:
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
    verification = _verify_claims(repo, git_list, sessions, memory)

    # v1.15：用户决策 / 进行中 / 禁止回滚（只来自会话 user-input 原文 + 工作区事实）
    all_turns: list[dict] = []
    sessions_info: list[dict] = []
    for s in sessions:
        src = f"{s.get('agent', 'session')}:{s.get('session', '?')}"
        for u in s.get("user_inputs") or []:
            all_turns.append({**u, "source": src})
        recent_msgs = s.get("assistant_recent") or []
        next_step = ""
        for line in reversed("\n".join(recent_msgs[-3:]).splitlines()):
            line = _strip_ws(line)
            if line and ad.NEXT_RE.search(line):
                next_step = _clip(line, 180)
                break
        if not next_step and recent_msgs:
            next_step = _clip(recent_msgs[-1], 180)
        sessions_info.append({
            "id": s.get("session"), "interrupted": bool(s.get("interrupted")),
            "pending_tools": [], "next_step": next_step, "wrote_files": s.get("files") or [],
        })
    user_decisions, do_not_revert = ad.extract_from_turns(all_turns)
    dirty_all = []
    for g in git_list:
        dirty_all.extend(g.get("changed_files") or [])
        dirty_all.extend(g.get("untracked_source") or [])
    in_progress = ad.detect_in_progress(repo, git_list, sessions_info, do_not_revert, dirty_all)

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
    if verification["flagged"]:
        unknowns.append(
            f"记忆校验：{verification['flagged']}/{verification['summary']['checked']} 条自述需复核、"
            "文件缺失或缺少证据（见“记忆校验”章节），动手前先核实。"
        )

    fp = fingerprint or compute_fingerprint(
        repo, since_hours=since_hours, max_sessions=max_sessions,
        workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home,
    )
    mem_decisions = memory["decisions"]
    if user_decisions:
        # 给后续 render/verify 看：字段名与旧 memory decisions 分开
        pass
    snap = {
        "version": SNAPSHOT_VERSION,
        "fingerprint_version": FINGERPRINT_VERSION,
        "fingerprint": fp,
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
        "decisions": mem_decisions,
        "user_decisions": user_decisions,
        "do_not_revert": do_not_revert,
        "in_progress": in_progress,
        "next": memory["next"],
        "done_markers": memory["done_markers"],
        "verification": verification,
        "workspace": {
            "git": git_list,
            "recent_files": recent,
        },
        "unknowns": unknowns,
    }
    snap["completeness"] = ad.completeness_check(snap, repo=repo) if not (repo / ".acc" / "decisions.jsonl").exists() else {
        **ad.completeness_check(snap, repo=repo),
    }
    return snap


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

    lines.append("## 7. 记忆校验（自述 vs 工作区事实）")
    ver = snap.get("verification") or {}
    vs = ver.get("summary") or {}
    if vs.get("checked"):
        lines.append(
            f"- 核对 {vs.get('checked', 0)} 条自述：通过 {vs.get('ok', 0)}，需复核 {vs.get('needs_review', 0)}，"
            f"文件缺失 {vs.get('missing_file', 0)}，未验证 {vs.get('unverified', 0)}"
        )
        shown = [c for c in (ver.get("claims") or []) if c.get("status") != "ok"]
        shown.sort(key=lambda c: {"missing_file": 0, "needs_review": 1, "unverified": 2}.get(c.get("status"), 3))
        for c in shown[:8]:
            label = VERIFY_STATUS_LABEL.get(c.get("status"), c.get("status") or "?")
            lines.append(
                f"- [{label}] `{c.get('source')}`：{_clip(c.get('text', ''), 150)}"
                f" → {_clip(c.get('evidence', ''), 130)}"
            )
        if not shown:
            lines.append("- 未发现明显冲突；仍需结合当前代码与验证命令做最终确认。")
    else:
        lines.append("- 没有可核对的完成/决策自述；以工作区事实为准。")
    lines.append("")

    lines.append("## 8. 已决策（用户明确指令，原文引用）")
    user_decisions = snap.get("user_decisions") or []
    if user_decisions:
        for d in user_decisions[:20]:
            files = f"（涉及：`{'`, `'.join(d['files'][:4])}`）" if d.get("files") else ""
            lines.append(f"- [{d.get('time') or '时间未知'}] 用户要求：{_clip(d.get('quote') or d.get('text'), 220)}{files}")
    else:
        lines.append("- 会话 user-input 中未抽取到明确指令（删/移出/不要/禁止/改为/保留）；请以工作区事实为准。")
    lines.append("")

    lines.append("## 9. 进行中 / 未完成（规则判定，需核实）")
    in_progress = snap.get("in_progress") or []
    if in_progress:
        for item in in_progress[:12]:
            lines.append(f"- {_clip(item.get('text', ''), 200)}（依据：{_clip(item.get('evidence', ''), 160)}）")
    else:
        lines.append("- 未发现明确进行中/未完成信号（无中断、无未提交不一致、无章节缺号）。")
    lines.append("")

    lines.append("## 10. 禁止回滚（用户要求删除/移出/不要恢复，动手恢复前先对照）")
    do_not_revert = snap.get("do_not_revert") or []
    if do_not_revert:
        for d in do_not_revert[:20]:
            terms = f"｜关键词：{'、'.join(d.get('terms') or [])}" if d.get("terms") else ""
            lines.append(f"- [{d.get('time') or '时间未知'}] 禁止恢复：{_clip(d.get('quote') or d.get('text'), 220)}{terms}")
    else:
        lines.append("- 用户未明确提出“删除/移出/不要恢复”类要求。")
    lines.append("")

    lines.append("## 11. 未知与边界")
    for u in snap.get("unknowns") or []:
        lines.append(f"- {u}")
    comp = snap.get("completeness") or {}
    if comp:
        lines.append(f"- 完整性自检：{comp.get('status', '?')}；回滚冲突 {comp.get('rollback_conflict_count', 0)} 处"
                     f"（回滚冲突率 {comp.get('rollback_conflict_rate', 0.0)}）")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


SECTION_ALIASES = {
    "read-first": ("先看这些",), "reads": ("先看这些",), "read": ("先看这些",),
    "timeline": ("最近在做什么",), "what": ("最近在做什么",),
    "decisions": ("已决策",), "user-decisions": ("已决策",), "decision": ("已决策",),
    "why": ("为什么这样做",),
    "in-progress": ("进行中",), "progress": ("进行中",),
    "do-not-revert": ("禁止回滚",), "revert": ("禁止回滚",), "dnr": ("禁止回滚",),
    "workspace": ("工作区事实",), "git": ("工作区事实",),
    "next": ("下一步",), "open": ("下一步",),
    "do-not-redo": ("不要重复做",), "done": ("不要重复做",),
    "verification": ("记忆校验",), "verify": ("记忆校验",),
    "unknowns": ("未知与边界",), "boundary": ("未知与边界",),
}
FETCH_SECTIONS = ("read-first", "timeline", "decisions", "in-progress", "do-not-revert",
                  "workspace", "next", "do-not-redo", "verification", "unknowns")


def _join_fit(lines: list[str], limit: int) -> str:
    limit = max(120, int(limit))
    out: list[str] = []
    for line in lines:
        candidate = "\n".join(out + [line])
        if len(candidate) <= limit:
            out.append(line)
            continue
        remaining = limit - len("\n".join(out)) - 1
        if remaining >= 16:
            out.append(line[: max(0, remaining - 1)].rstrip() + "…")
        break
    return "\n".join(out).rstrip() + "\n"


def render_l0(snap: dict, max_chars: int = 1100) -> str:
    """L0 索引：几百 token 的落地入口（默认交接读取层）。"""
    lines = [f"# ACC L0 交接索引 · {snap.get('repo_name') or 'project'}",
             f"> 生成：{snap.get('generated_at_display')}｜零 LLM｜细节 `acc handoff fetch <section> --repo .`",
             ""]
    lines += [f"- {x}" for x in ad.preflight_lines(snap, max_items=1)]
    lines.append("## 最近在做什么")
    timeline = snap.get("timeline") or []
    if timeline:
        s = timeline[0]
        who = "WorkBuddy AI" if s.get("agent") == "workbuddy-ai" else (s.get("agent") or "会话")
        lines.append(f"- [{s.get('ended_at', '?')} · {who}] 请求：{_clip(s.get('request', ''), 90)}")
        if s.get("last_request") and s.get("last_request") != s.get("request"):
            lines.append(f"- 最后请求：{_clip(s['last_request'], 80)}")
        if s.get("result"):
            lines.append(f"- 最后产出：{_clip(s['result'], 130)}")
    else:
        lines.append("- 指定窗口内无 WorkBuddy / WorkBuddy AI 会话；先看 git 状态与 AGENTS.md。")
    git_list = (snap.get("workspace") or {}).get("git") or []
    if git_list:
        for g in git_list[:3]:
            ds = g.get("diffstat") or {}
            state = (f"未提交 {g.get('tracked_changed', 0)} 文件（+{ds.get('insertions', 0)}/-{ds.get('deletions', 0)}），"
                     f"未跟踪 {g.get('untracked_count', 0)}") if g.get("dirty") else "干净"
            lines.append(f"- git `{g.get('name')}`：`{g.get('branch') or '?'}` @ `{g.get('head') or '?'}`，{state}")
    else:
        lines.append("- 未发现 git 仓库。")
    if snap.get("next"):
        lines.append("## 下一步（需核实）")
        for item in snap["next"][:2]:
            lines.append(f"- {_clip(item.get('text', ''), 90)}")
    vs = ((snap.get("verification") or {}).get("summary") or {})
    if vs.get("checked"):
        lines.append(f"## 记忆校验：{vs.get('checked', 0)} 条中通过 {vs.get('ok', 0)} / 需复核 {vs.get('needs_review', 0)} / "
                     f"缺文件 {vs.get('missing_file', 0)} / 未验证 {vs.get('unverified', 0)}")
    if snap.get("read_first"):
        lines.append("## 最小读取集：" + "、".join(f"`{f.get('path')}`" for f in snap["read_first"][:3]))
    lines.append("## 按需拉取：`l1`/`l2` + " + "/".join(f"`{s}`" for s in FETCH_SECTIONS))
    return _join_fit(lines, max_chars)


def render_l1(snap: dict, max_chars: int = 3000) -> str:
    """L1 关键产物摘要：没有完整证据与逐条校验。"""
    lines = [f"# ACC L1 交接摘要 · {snap.get('repo_name') or 'project'}",
             f"> 生成：{snap.get('generated_at_display')}｜零 LLM｜完整证据按需 `acc handoff fetch <section> --repo .` / `l2`",
             ""]
    lines += [f"- {x}" for x in ad.preflight_lines(snap, max_items=2)]
    lines.append("## 最近会话")
    timeline = snap.get("timeline") or []
    if timeline:
        for s in timeline[:3]:
            lines.append(f"- [{s.get('ended_at', '?')}] 请求：{_clip(s.get('request', ''), 130)}")
            if s.get("result"):
                lines.append(f"  产出：{_clip(s['result'], 220)}")
            if s.get("files"):
                lines.append(f"  涉及：`{'`, `'.join(s['files'][:6])}`")
    else:
        lines.append("- 无会话记录。")
    if snap.get("decisions"):
        lines.append("## 关键决策")
        for d in snap["decisions"][:5]:
            lines.append(f"- [{d.get('time', '?')}] {_clip(d.get('text', ''), 150)}")
    if snap.get("next"):
        lines.append("## 下一步")
        for item in snap["next"][:5]:
            lines.append(f"- {_clip(item.get('text', ''), 150)}")
    git_list = (snap.get("workspace") or {}).get("git") or []
    if git_list:
        lines.append("## 工作区")
        for g in git_list[:3]:
            lines.append(f"- `{g.get('name')}`：`{g.get('branch') or '?'}` @ `{g.get('head') or '?'}`，"
                         f"dirty={g.get('dirty')}；改动 `{'`, `'.join((g.get('changed_files') or [])[:8])}`")
    vs = ((snap.get("verification") or {}).get("summary") or {})
    if vs.get("checked"):
        lines.append("## 记忆校验")
        lines.append(f"- 核对 {vs.get('checked', 0)} 条：通过 {vs.get('ok', 0)}，需复核 {vs.get('needs_review', 0)}，"
                     f"缺文件 {vs.get('missing_file', 0)}，未验证 {vs.get('unverified', 0)}")
    return _join_fit(lines, max_chars)


def render_resume(snap: dict, fmt: str = "prompt", max_chars: int | None = 6000,
                  profile: str = "full") -> str:
    md = render_markdown(snap)
    if fmt == "md":
        return md
    if fmt == "json":
        return json.dumps(snap, ensure_ascii=False, indent=2)
    prof = (profile or "full").lower()
    if prof in ("l0", "lean", "index"):
        body = render_l0(snap, max_chars=max_chars or 1400)
        header = (
            f"你正在接手项目 `{snap.get('repo')}`。这是 L0 交接索引（ACC 自动生成于 "
            f"{snap.get('generated_at_display')}，零 LLM 本地汇总）；只读本层，细节按需 "
            f"`acc handoff fetch <section> --repo .` 拉取；动手前先对照“已决策/进行中/禁止回滚”，不要每轮携带全量交接包。\n\n---\n\n"
        )
    elif prof == "l1":
        body = render_l1(snap, max_chars=max_chars or 3300)
        header = (
            f"你正在接手项目 `{snap.get('repo')}`。这是 L1 关键摘要（ACC 自动生成于 "
            f"{snap.get('generated_at_display')}，零 LLM 本地汇总）；完整证据按需 `acc handoff fetch l2`。\n\n---\n\n"
        )
    else:
        body = md
        header = (
            f"你正在接手项目 `{snap.get('repo')}`。先读 `.acc/HANDOFF.md`（ACC 自动生成于 "
            f"{snap.get('generated_at_display')}，零 LLM 本地汇总）。\n"
            "请先核对“已决策/进行中/禁止回滚”与“工作区事实”，不要重复已完成事项；缺少证据的地方明确说明。\n\n---\n\n"
        )
    max_chars = int(max_chars or (1400 if prof in ("l0", "lean", "index") else 3300 if prof == "l1" else 6000))
    limit = max(1000, max_chars - len(header))
    if len(body) > limit:
        body = body[: max(0, limit - 30)].rstrip() + "\n…（已截断，完整内容见 .acc/HANDOFF.md）\n"
    return header + body


def fetch_section(snap: dict, md: str, section: str, max_chars: int | None = None) -> str | None:
    """按章节拉取交接包：l0/l1/l2 + 章节别名；未知返回 None。"""
    s = (section or "").strip().lower()
    if s in ("l0", "index"):
        return render_l0(snap, max_chars=max_chars or 1200)
    if s in ("l1", "summary"):
        return render_l1(snap, max_chars=max_chars or 3000)
    if s in ("l2", "all", "full"):
        text = md
        if max_chars and len(text) > max_chars:
            text = text[: max(0, max_chars - 20)].rstrip() + "\n…（已截断）\n"
        return text
    aliases = SECTION_ALIASES.get(s) or ((s,) if s else ())
    parts = re.split(r"(?m)^## ", md)
    for part in parts[1:]:
        heading = part.split("\n", 1)[0]
        if any(a and a.casefold() in heading.casefold() for a in aliases):
            out = "## " + part.rstrip() + "\n"
            if max_chars and len(out) > max_chars:
                out = out[: max(0, max_chars - 20)].rstrip() + "\n…（已截断）\n"
            return out
    return None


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
    try:
        ad.merge_decisions_jsonl(repo, snap.get("user_decisions") or [], snap.get("do_not_revert") or [])
        ad.write_rollback_metric(repo)
    except Exception:
        pass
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


def compute_fingerprint(repo: Path, since_hours: int = 72,
                        max_sessions: int = MAX_SESSIONS_DEFAULT,
                        workbuddy_home: Path | None = None,
                        workbuddy_ai_home: Path | None = None) -> str:
    """计算交接包输入指纹（零 LLM；只读本地文件与 git）。"""
    import hashlib

    repo = Path(repo).expanduser().resolve()
    h = hashlib.sha256()
    h.update(f"v{FINGERPRINT_VERSION}|{repo}|{since_hours}|{max_sessions}".encode("utf-8", "ignore"))

    git_repos = _find_git_repos(repo)
    for g in git_repos:
        parts = [str(g)]
        for args in (["rev-parse", "HEAD"],
                     ["status", "--porcelain=v1", "--", *GIT_EXCLUDE_PATHSPECS],
                     ["diff", "HEAD", "--no-ext-diff", "--unified=0", "--", *GIT_EXCLUDE_PATHSPECS]):
            code, out, _ = _run_git(g, args)
            parts.append(out if code == 0 else f"<err:{code}>")
        code, others, _ = _run_git(g, ["ls-files", "--others", "--exclude-standard", "--", *GIT_EXCLUDE_PATHSPECS])
        extra = []
        if code == 0:
            for rel in (others or "").splitlines()[:200]:
                p = g / rel
                try:
                    st = p.stat()
                    extra.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    continue
        parts.append("\n".join(extra))
        h.update(("|git|" + "|".join(parts)).encode("utf-8", "ignore"))

    # AGENTS.md 的 ACC 受管引用块会随生成时间变化：剥离受管块后再入指纹，避免自触发
    agent_candidates = [repo / "AGENTS.md"] + [g / "AGENTS.md" for g in git_repos]
    seen_agents = set()
    for ap in agent_candidates:
        try:
            key = str(ap.resolve())
        except Exception:
            key = str(ap)
        if key in seen_agents or not ap.is_file():
            continue
        seen_agents.add(key)
        try:
            text = ap.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        text = re.sub(
            re.escape(AGENTS_BLOCK_START) + r"[\s\S]*?" + re.escape(AGENTS_BLOCK_END) + r"\n?",
            "", text, flags=re.M,
        ).strip()
        if text:
            h.update(("|agents|" + hashlib_sha256(text)).encode("utf-8", "ignore"))

    git_roots = set()
    for g in git_repos:
        try:
            git_roots.add(g.resolve())
        except Exception:
            pass
    root_resolved = repo.resolve()
    if root_resolved not in git_roots:
        count = 0
        max_mtime = 0
        for root, dirs, files in os.walk(repo):
            rootp = Path(root)
            kept = []
            for d in dirs:
                if d.lower() in SKIP_DIRS or d.startswith("."):
                    continue
                try:
                    if (rootp / d).resolve() in git_roots:
                        continue
                except Exception:
                    pass
                kept.append(d)
            dirs[:] = kept
            if len(rootp.parts) - len(repo.parts) >= 3:
                dirs[:] = []
            for fn in files:
                if fn == "AGENTS.md":
                    continue  # 受管引用块单独做归一化哈希，避免自触发
                if Path(fn).suffix.lower() not in SOURCE_EXTS:
                    continue
                try:
                    st = (rootp / fn).stat()
                except OSError:
                    continue
                count += 1
                max_mtime = max(max_mtime, st.st_mtime_ns)
        h.update(f"|tree|{count}|{max_mtime}".encode())

    for label, mdir in _memory_dirs(repo):
        entries = []
        if mdir.is_dir():
            try:
                for f in sorted(mdir.glob("*.md")):
                    try:
                        st = f.stat()
                        entries.append(f"{f.name}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        pass
            except Exception:
                pass
        h.update(f"|mem|{label}|{','.join(entries)}".encode("utf-8", "ignore"))

    homes = [
        ("wb", workbuddy_home or Path(os.environ.get("ACC_WORKBUDDY_HOME") or (Path.home() / ".workbuddy"))),
        ("wbai", workbuddy_ai_home or Path(os.environ.get("ACC_WORKBUDDY_AI_HOME") or (Path.home() / ".workbuddy-ai"))),
    ]
    for label, home in homes:
        entries = []
        for pdir in _workbuddy_project_dirs(home, repo):
            try:
                for f in sorted(pdir.glob("*.jsonl")):
                    try:
                        st = f.stat()
                        entries.append(f"{f.name}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        pass
            except Exception:
                pass
        h.update(f"|sess|{label}|{','.join(entries)}".encode("utf-8", "ignore"))
    return h.hexdigest()


def refresh_snapshot(repo: Path, since_hours: int = 72,
                     max_sessions: int = MAX_SESSIONS_DEFAULT,
                     agents_md: bool = True, force: bool = False,
                     workbuddy_home: Path | None = None,
                     workbuddy_ai_home: Path | None = None) -> dict:
    """输入指纹未变则跳过；否则重建并写入交接包（零 LLM，供 auto / daemon 周期调用）。"""
    repo = Path(repo).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{repo}")
    fp = compute_fingerprint(
        repo, since_hours=since_hours, max_sessions=max_sessions,
        workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home,
    )
    md_path = repo / ".acc" / "HANDOFF.md"
    json_path = repo / ".acc" / "HANDOFF.json"
    if not force and md_path.is_file() and json_path.is_file():
        try:
            prev = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
        if prev.get("fingerprint") == fp and prev.get("fingerprint_version") == FINGERPRINT_VERSION:
            md_text = md_path.read_text(encoding="utf-8", errors="ignore")
            ver = prev.get("verification") or {}
            return {
                "changed": False, "reason": "unchanged",
                "md_path": str(md_path), "json_path": str(json_path),
                "rel": HANDOFF_REL, "chars": len(md_text),
                "sha256": hashlib_sha256(md_text),
                "agents_md_updated": False,
                "generated_at": prev.get("generated_at"),
                "fingerprint": fp,
                "verification": ver,
                "verification_summary": ver.get("summary") or {},
                "sessions": len(prev.get("timeline") or []),
                "memory_files": len(prev.get("memory_files") or []),
                "git_repos": len((prev.get("workspace") or {}).get("git") or []),
            }
    snap = build_snapshot(
        repo, since_hours=since_hours, max_sessions=max_sessions,
        workbuddy_home=workbuddy_home, workbuddy_ai_home=workbuddy_ai_home,
        fingerprint=fp,
    )
    res = write_snapshot(repo, snap, agents_md=agents_md)
    ver = snap.get("verification") or {}
    res.update({
        "changed": True, "reason": "written", "fingerprint": fp,
        "verification": ver, "verification_summary": ver.get("summary") or {},
        "sessions": len(snap.get("timeline") or []),
        "memory_files": len(snap.get("memory_files") or []),
        "git_repos": len((snap.get("workspace") or {}).get("git") or []),
    })
    return res


def hashlib_sha256(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()