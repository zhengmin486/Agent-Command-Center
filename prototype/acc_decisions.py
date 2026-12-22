#!/usr/bin/env python3
"""ACC v1.15 交接语义层：用户决策、进行中、禁止回滚、完整性自检与回滚冲突指标。

确定性规则、零 LLM、零网络：输入是会话里的用户原文 / 助手尾部消息 / git 与文档事实，
输出可直接写进 `.acc/decisions.jsonl`、`.acc/HANDOFF.md/.json` 并供 `handoff verify` 复核。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

DECISION_RE = re.compile(
    r"(删掉|删除|删了|移除|移出|去掉|不要|禁止|勿|别恢复|不要恢复|不能恢复|不得恢复|"
    r"别补回|不要补回|不得补回|回滚|撤销|改掉|改为|改成|统一|必须|保留|只保留|"
    r"不要再出现|不能再出现|禁止出现)"
)
DO_NOT_REVERT_RE = re.compile(
    r"(不要恢复|勿恢复|禁止恢复|不能恢复|不得恢复|别恢复|不要补回|别补回|不得补回|"
    r"删掉|删除|移出|去掉|移除|禁止出现|不能再出现|不要再出现)"
)
NEXT_RE = re.compile(
    r"(下一步|接下来|未完成|待办|待补|待清理|继续清理|继续|遗留|后续|TODO|还需|需要补|剩下)"
)
SCAN_EXTS = {".md", ".txt", ".py", ".json", ".jsonl", ".ts", ".tsx", ".js", ".jsx",
             ".html", ".css", ".yml", ".yaml", ".toml", ".ini", ".java", ".go", ".rs"}
SKIP_DIRS = {".git", ".acc", "node_modules", "dist", "build", ".venv", "venv",
             "__pycache__", ".next", ".idea", "target"}
SCAN_MAX_FILES = 500
SCAN_MAX_BYTES = 512 * 1024


def _clip(text, limit: int = 240) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(0, limit - 1)] + "…"


def _sha(text: str, n: int = 10) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:n]


def extract_terms(text: str) -> list[str]:
    """提取可扫描的禁止回滚关键词：§章节、反引号/引号内容、文档名、内参等。"""
    s = str(text or "")
    terms: list[str] = []

    def add(term: str):
        term = term.strip().strip("`'\"“”「」《》")
        if 2 <= len(term) <= 40 and term not in terms:
            terms.append(term)

    for m in re.finditer(r"§\s*\d+(?:\.\d+)*", s):
        add(re.sub(r"\s+", "", m.group(0)).replace("§", "§"))
    for m in re.finditer(r"`([^`]{2,40})`", s):
        add(m.group(1))
    for m in re.finditer(r"[“「《\"']([^”」》\"']{2,40})[”」》\"']", s):
        add(m.group(1))
    for m in re.finditer(r"([A-Za-z0-9_\-./]{3,40}\.(?:md|txt|json|py|ts|tsx|js|html|docx?))", s):
        add(m.group(1))
    for m in re.finditer(r"([A-Za-z0-9_\-./]{4,40})\s*(?:文档|文件|章节|模块|页面)", s):
        add(m.group(1))
    if "内参" in s:
        add("内参")
    for m in re.finditer(r"([\u4e00-\u9fff]{2,10}(?:预案|内参|指南))", s):
        add(m.group(1))
    # 去掉过于泛化的词，避免全仓库误报
    generic = {"文档", "文件", "章节", "内容", "仓库", "恢复", "删除", "移出"}
    return [t for t in terms if t not in generic][:12]


def extract_files(text: str, files: list[str] | None = None) -> list[str]:
    out: list[str] = []
    for f in files or []:
        f = str(f or "").replace("\\", "/").strip()
        if f and f not in out:
            out.append(f)
    for m in re.finditer(r"([A-Za-z0-9_\-./]+\.(?:md|txt|json|py|ts|tsx|js|html|css))", str(text or "")):
        p = m.group(1).replace("\\", "/")
        if p not in out:
            out.append(p)
    return out[:12]


def classify_turn(text: str, time_label: str = "", ts_ms: int = 0,
                  source: str = "", files: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """把一条用户原文分类成普通决策与禁止回滚项。"""
    raw = " ".join(str(text or "").split())
    if len(raw) < 4 or not DECISION_RE.search(raw):
        return [], []
    quote = _clip(raw, 320)
    base = {
        "time": time_label or "",
        "ts_ms": int(ts_ms or 0),
        "quote": quote,
        "files": extract_files(raw, files),
        "terms": extract_terms(raw),
        "status": "active",
        "source": source or "session",
    }
    decisions = [{**base, "kind": "decision", "text": quote}]
    dnr: list[dict] = []
    if DO_NOT_REVERT_RE.search(raw):
        dnr.append({**base, "kind": "do_not_revert", "text": quote})
    return decisions, dnr


def extract_from_turns(turns: list[dict], default_source: str = "session") -> tuple[list[dict], list[dict]]:
    """turns: [{text, time?, ts_ms?, source?, files?}] -> (user_decisions, do_not_revert)，按时间排序去重。"""
    decisions: list[dict] = []
    dnr: list[dict] = []
    seen = set()
    ordered = sorted(turns, key=lambda t: (t.get("ts_ms") or 0))
    for t in ordered:
        text = t.get("text") or ""
        source = t.get("source") or default_source
        ds, rs = classify_turn(text, t.get("time") or "", t.get("ts_ms") or 0, source, t.get("files"))
        for bucket, items in ((decisions, ds), (dnr, rs)):
            for item in items:
                key = (item["kind"], item.get("ts_ms"), item.get("time"), item["text"][:120])
                if key not in seen:
                    seen.add(key)
                    item["id"] = "dec-" + _sha(f"{key[0]}|{key[1]}|{key[3]}")
                    bucket.append(item)
    return decisions[-80:], dnr[-40:]


def _iter_repo_files(repo: Path, exts: set[str] | None = None):
    exts = exts or SCAN_EXTS
    count = 0
    for p in sorted(repo.rglob("*")):
        if count >= SCAN_MAX_FILES:
            break
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        try:
            if p.stat().st_size > SCAN_MAX_BYTES:
                continue
        except OSError:
            continue
        yield p
        count += 1


def scan_terms(repo: Path, terms: list[str], only_files: list[str] | None = None) -> list[dict]:
    """在仓库内扫描关键词（忽略 .acc/.git 等）；返回 [{term, path}]。"""
    repo = Path(repo)
    terms = [t for t in dict.fromkeys([str(x).strip() for x in terms or []]) if len(t) >= 2]
    if not terms:
        return []
    hits: list[dict] = []
    if only_files:
        files = []
        for rel in only_files:
            p = repo / rel
            if p.is_file() and not any(part in SKIP_DIRS for part in p.parts):
                files.append(p)
    else:
        files = list(_iter_repo_files(repo))
    for p in files:
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        low = text.casefold()
        rel = p.relative_to(repo).as_posix()
        for term in terms:
            if term.casefold() in low:
                hits.append({"term": term, "path": rel})
                if len(hits) >= 40:
                    return hits
    return hits


def _section_gaps(repo: Path, files: list[str] | None = None) -> list[dict]:
    gaps: list[dict] = []
    if files:
        candidates = [repo / f for f in files if str(f).endswith(".md")]
    else:
        candidates = [p for p in _iter_repo_files(repo, {".md"})]
    for p in candidates[:80]:
        if not p.is_file() or any(part in SKIP_DIRS for part in p.parts):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        nums = [int(m.group(1)) for m in re.finditer(r"(?m)^##\s+(\d+)(?:[.、)]|\s)", text)]
        if len(nums) < 2:
            continue
        missing = []
        if nums[0] > 1:
            missing.append(1)
        for a, b in zip(nums, nums[1:]):
            if b - a > 1:
                missing.extend(range(a + 1, b))
        if missing:
            gaps.append({"path": p.relative_to(repo).as_posix(), "missing": missing[:8],
                         "sections": nums[:20]})
    return gaps[:10]


def detect_in_progress(repo: Path, git_list: list[dict], sessions_info: list[dict],
                       do_not_revert: list[dict], changed_files: list[str] | None = None) -> list[dict]:
    """规则式判断“做到一半”：中断、未提交与写文件清单不一致、章节缺号、禁止内容残留。"""
    repo = Path(repo)
    items: list[dict] = []

    def add(text: str, evidence: str, source: str = "rule", kind: str = "in_progress"):
        text = _clip(text, 200)
        if text and not any(x["text"] == text and x["evidence"] == evidence for x in items):
            items.append({"kind": kind, "text": text, "evidence": _clip(evidence, 220), "source": source})

    for s in sessions_info or []:
        if s.get("interrupted"):
            hint = s.get("next_step") or "会话未正常结束：核对最后一条助手消息/未闭合工具调用后再继续"
            add(f"未完成：{hint}", f"会话 {s.get('id') or s.get('session') or '?'} 最后一个 turn 未收到 turn_completed 或工具未结束", "session")
        if s.get("pending_tools"):
            add(f"工具调用未闭合：{'、'.join(s['pending_tools'][:3])}",
                f"会话 {s.get('id') or s.get('session') or '?'} 有 tool-call 没有 finished/output", "session")

    dirty_files: list[str] = []
    for g in git_list or []:
        for rel in (g.get("changed_files") or []) + (g.get("untracked_source") or []):
            rel = str(rel).replace("\\", "/")
            if rel and rel not in dirty_files:
                dirty_files.append(rel)
    wrote: set[str] = set()
    for s in sessions_info or []:
        for f in (s.get("wrote_files") or []) + (s.get("files") or []):
            wrote.add(str(f).replace("\\", "/"))
    if dirty_files:
        untracked_by_session = [f for f in dirty_files if f not in wrote]
        if untracked_by_session:
            add(f"未提交改动与会话写文件清单不一致（{len(untracked_by_session)} 个文件未在会话记录中）",
                "未在会话中出现的改动：" + "、".join(untracked_by_session[:6]), "git")
    if changed_files and wrote:
        missing_on_disk = [f for f in wrote if f not in dirty_files and not (repo / f).exists()]
        if missing_on_disk:
            add(f"会话声称修改但工作区缺失 {len(missing_on_disk)} 个文件",
                "、".join(missing_on_disk[:6]), "session")

    gaps = _section_gaps(repo)
    for gap in gaps:
        add(f"文档章节编号跳跃：{gap['path']} 缺 §{','.join(str(x) for x in gap['missing'])}",
            "章节序列：" + ",".join(str(x) for x in gap["sections"]), "rule", "doc_gap")

    terms: list[str] = []
    for d in do_not_revert or []:
        for t in d.get("terms") or []:
            if t not in terms:
                terms.append(t)
    if terms:
        hits = scan_terms(repo, terms)
        for h in hits[:8]:
            add(f"禁止回滚内容仍存在：'{h['term']}' 出现在 {h['path']}",
                f"用户要求删除/移出（见“禁止回滚”）；命中：{h['term']} @ {h['path']}", "rule", "residual_forbidden")
    return items[:20]


def decisions_path(repo: Path) -> Path:
    return Path(repo) / ".acc" / "decisions.jsonl"


def read_decisions(repo: Path) -> list[dict]:
    p = decisions_path(repo)
    if not p.is_file():
        return []
    out: list[dict] = []
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def merge_decisions_jsonl(repo: Path, decisions: list[dict], do_not_revert: list[dict] | None = None) -> list[dict]:
    """把新决策/禁止回滚项合并进 `.acc/decisions.jsonl`（按 kind+时间+原文去重，保留首次记录）。"""
    repo = Path(repo)
    existing = read_decisions(repo)
    by_key = {}
    for obj in existing:
        key = (obj.get("kind"), obj.get("ts_ms"), obj.get("time"), _clip(obj.get("text"), 120))
        by_key[key] = obj
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    all_new = list(decisions or []) + list(do_not_revert or [])
    changed = False
    for item in all_new:
        key = (item.get("kind"), item.get("ts_ms"), item.get("time"), _clip(item.get("text"), 120))
        if key in by_key:
            continue
        entry = dict(item)
        entry.setdefault("id", "dec-" + _sha(f"{key[0]}|{key[1]}|{key[3]}"))
        entry.setdefault("status", "active")
        entry.setdefault("recorded_at", now_iso)
        # 首次记录时快照关键词是否已在仓库中，用于后续判断“接手后是否又恢复”
        terms = entry.get("terms") or extract_terms(entry.get("text") or entry.get("quote") or "")
        entry["terms"] = terms
        entry["baseline_present"] = scan_terms(repo, terms) if terms else []
        by_key[key] = entry
        changed = True
    entries = sorted(by_key.values(), key=lambda x: (x.get("ts_ms") or 0, x.get("time") or "", x.get("id") or ""))
    if changed or not decisions_path(repo).exists():
        p = decisions_path(repo)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in entries), encoding="utf-8")
    return entries


def rollback_conflicts(repo: Path, entries: list[dict] | None = None) -> list[dict]:
    """回滚冲突：禁止回滚关键词在首次记录时不存在、现在重新出现在仓库里。"""
    repo = Path(repo)
    entries = entries if entries is not None else read_decisions(repo)
    conflicts: list[dict] = []
    for e in entries:
        if e.get("kind") != "do_not_revert" or e.get("status") != "active":
            continue
        terms = e.get("terms") or []
        if not terms:
            continue
        baseline = {(b.get("term"), b.get("path")) for b in (e.get("baseline_present") or [])}
        baseline_terms = {b.get("term") for b in (e.get("baseline_present") or [])}
        for h in scan_terms(repo, terms):
            if h["term"] not in baseline_terms and h["term"] not in {b_ for b_ in baseline_terms}:
                conflicts.append({"term": h["term"], "path": h["path"], "decision_id": e.get("id"),
                                  "time": e.get("time"), "text": _clip(e.get("text"), 160)})
            elif (h["term"], h["path"]) not in baseline and h["term"] in baseline_terms:
                # 首次只命中别的文件，现在命中新文件也提示
                old_paths = {p for t, p in baseline if t == h["term"]}
                if h["path"] not in old_paths:
                    conflicts.append({"term": h["term"], "path": h["path"], "decision_id": e.get("id"),
                                      "time": e.get("time"), "text": _clip(e.get("text"), 160)})
    dedup = []
    seen = set()
    for c in conflicts:
        k = (c["decision_id"], c["term"], c["path"])
        if k not in seen:
            seen.add(k)
            dedup.append(c)
    return dedup[:40]


def completeness_check(snap: dict, repo: Path | None = None) -> dict:
    """交接包完整性自检：决策层 / 进行中 / 禁止回滚 / 异常产物 + 回滚冲突率。"""
    user_decisions = snap.get("user_decisions") or []
    in_progress = snap.get("in_progress") or []
    dnr = snap.get("do_not_revert") or []
    checks = [
        {"id": "decisions", "label": "已决策（用户明确指令）", "ok": bool(user_decisions),
         "detail": f"{len(user_decisions)} 条" if user_decisions else "缺少用户指令摘要"},
        {"id": "in_progress", "label": "进行中 / 未完成", "ok": bool(in_progress),
         "detail": f"{len(in_progress)} 条" if in_progress else "未标注进行中/未完成项"},
        {"id": "do_not_revert", "label": "禁止回滚", "ok": bool(dnr),
         "detail": f"{len(dnr)} 条" if dnr else "未记录禁止回滚项"},
    ]
    repo_path = Path(repo) if repo else (Path(snap["repo"]) if snap.get("repo") and Path(snap["repo"]).is_dir() else None)
    conflicts = rollback_conflicts(repo_path) if repo_path and repo_path.is_dir() else (snap.get("rollback_conflicts") or [])
    if repo_path and repo_path.is_dir() and not conflicts:
        # 如果调用方已有条目但未落盘，使用 snap 中 dnr 的 baseline 计算
        pass
    if conflicts:
        checks.append({"id": "rollback", "label": "无回滚冲突", "ok": False,
                       "detail": f"{len(conflicts)} 处禁止内容重新出现"})
    else:
        checks.append({"id": "rollback", "label": "无回滚冲突", "ok": True, "detail": "0 处"})
    abnormal = []
    if any(x.get("kind") == "doc_gap" for x in in_progress):
        abnormal.append("文档章节编号跳跃")
    if any(x.get("kind") == "residual_forbidden" for x in in_progress):
        abnormal.append("禁止内容残留")
    if any("会话未正常结束" in (x.get("evidence") or "") or "未收到 turn_completed" in (x.get("evidence") or "")
           for x in in_progress):
        abnormal.append("会话中断")
    if abnormal:
        checks.append({"id": "abnormal", "label": "产物异常标注", "ok": True,
                       "detail": "已标注：" + "、".join(dict.fromkeys(abnormal))})
    ok = all(c["ok"] for c in checks)
    conflict_decisions = {c.get("decision_id") for c in conflicts if c.get("decision_id")}
    rate = round(len(conflict_decisions) / max(1, len(dnr)), 4) if dnr else 0.0
    return {
        "status": "ok" if ok else "needs_review",
        "checks": checks,
        "failed": [c["id"] for c in checks if not c["ok"]],
        "rollback_conflicts": conflicts,
        "rollback_conflict_count": len(conflicts),
        "rollback_conflict_rate": rate,
    }


def preflight_lines(snap: dict, max_items: int = 2) -> list[str]:
    """接手前必读三行：已决策约束 / 进行中 / 禁止回滚。"""
    def brief(items, limit=110):
        vals = []
        for x in items or []:
            if isinstance(x, dict):
                text = x.get("text") or x.get("quote") or ""
            else:
                text = str(x)
            text = _clip(text, limit)
            if text and text not in vals:
                vals.append(text)
            if len(vals) >= max_items:
                break
        return "；".join(vals) if vals else "（未记录）"

    ud = snap.get("user_decisions") or snap.get("decisions_user") or []
    ip = snap.get("in_progress") or []
    dnr = snap.get("do_not_revert") or []
    return [
        f"接手前必读·已决策约束：{brief(ud)}",
        f"接手前必读·进行中：{brief(ip)}",
        f"接手前必读·禁止回滚：{brief(dnr)}",
    ]


def write_rollback_metric(repo: Path) -> dict:
    """把最新回滚冲突指标落到 `.acc/ROLLBACK.json`（供 handoff verify 与看板读取）。"""
    conflicts = rollback_conflicts(Path(repo))
    entries = read_decisions(Path(repo))
    dnr = [e for e in entries if e.get("kind") == "do_not_revert" and e.get("status") == "active"]
    conflict_decisions = {c.get("decision_id") for c in conflicts if c.get("decision_id")}
    out = {
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "rollback_conflicts": conflicts,
        "rollback_conflict_count": len(conflicts),
        "do_not_revert_total": len(dnr),
        "rollback_conflict_rate": round(len(conflict_decisions) / max(1, len(dnr)), 4) if dnr else 0.0,
    }
    p = Path(repo) / ".acc" / "ROLLBACK.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out