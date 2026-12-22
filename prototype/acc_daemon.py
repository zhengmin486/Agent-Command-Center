#!/usr/bin/env python3
"""ACC 跨天值守守护（跨平台、标准库、零 LLM 调用）。

职责：
- 按 `--source` 周期调用各只读观察器读取本地会话：WorkBuddy（默认）、
  WorkBuddy AI、ZCode、千问，`--source all` 一次启用四个可读源；每个源使用
  独立 observer_id（多源时为 `<base>:<source>`）与独立异常隔离；
- 默认开启 `--auto-handoff` + `--request-approval`：发现 needs_takeover 时生成
  draft 交接提案，并自动创建 pending 接管审批（不替用户批准）；
- 默认开启 `--auto-apply`：每轮扫描后调用 `acc_takeover.sweep_approved`，只执行用户
  已经通过聊天/CLI 明确批准的接管审批（幂等，一次性消费）；交付后仅当目标 Agent 有
  已验证的 send_message 控制通道或用户配置的 wake_command 时，才派发已批准的
  `takeover.continue` 接续（v1.6）；门禁阻塞/无通道时只写回 blocked/manual 回执；
- 每轮兜底保活桌面执行器（v1.4）：`kernel._executor_keepalive` —— 已授权 Node
  且 `executor serve` 进程不在时补拉（不自动 enroll、不改授权状态）；
- 单实例锁 + 每轮心跳写回 settings，供 `acc daemon status` 与工作台查看；
- 单轮异常回滚并退避重试，不因一次外部数据源/IO 故障退出；支持 SIGINT/SIGTERM
  与 `--max-cycles` 优雅停止。

安全边界：不批准审批、不修改审批决定、不写 WorkBuddy 数据源；wake_command 仅在用户已
配置且对应 takeover.continue 审批已批准时才作为接续桥执行一次。
"""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import sqlite3
import time
from pathlib import Path

import acc as kernel
import acc_handoff_collect
import acc_runtime
import acc_observe
import acc_observe_qianwen
import acc_observe_zcode
import acc_takeover

STATE_PREFIX = "daemon:"
DEFAULT_INTERVAL = 15.0
READABLE_SOURCES = ("workbuddy", "workbuddy-ai", "zcode", "qianwen")
SOURCE_DEFAULT_AGENT = {
    "workbuddy": "workbuddy",
    "workbuddy-ai": "workbuddy-ai",
    "zcode": "zcode",
    "qianwen": "qianwen",
}
SOURCE_ADAPTER = {
    "workbuddy": "workbuddy-local-v1",
    "workbuddy-ai": "workbuddy-ai-local-v1",
    "zcode": "zcode-local-v1",
    "qianwen": "qianwen-local-v1",
}
SOURCE_PRODUCT = {
    "workbuddy": "WorkBuddy",
    "workbuddy-ai": "WorkBuddy AI",
    "zcode": "ZCode",
    "qianwen": "千问",
}
SOURCE_LABEL = {
    "workbuddy": "workbuddy-local",
    "workbuddy-ai": "workbuddy-ai-local",
    "zcode": "zcode-local",
    "qianwen": "qianwen-local",
}
SCAN_KEYS = ("sessions_scanned", "sessions_changed", "files_read", "bytes_read", "events_emitted",
             "errors", "llm_calls", "takeover_handoffs", "takeover_approvals_created",
             "takeover_approvals_reused", "takeover_approvals_skipped")


def _expand_sources(raw_sources) -> list[str]:
    raw = list(raw_sources or ["workbuddy"])
    expanded: list[str] = []
    for source in raw:
        if source == "all":
            for item in READABLE_SOURCES:
                if item not in expanded:
                    expanded.append(item)
        elif source in READABLE_SOURCES:
            if source not in expanded:
                expanded.append(source)
        else:
            raise ValueError(f"未知观察源：{source}；可选：{', '.join(READABLE_SOURCES)} 或 all")
    return expanded or ["workbuddy"]


def _source_configs(args, base_observer_id: str) -> list[dict]:
    """把 daemon 参数解析成每个观察源的独立配置。"""
    sources = _expand_sources(getattr(args, "source", None))
    single = len(sources) == 1
    explicit_agent = getattr(args, "agent", None)
    configs: list[dict] = []
    for source in sources:
        observer_id = base_observer_id if single else f"{base_observer_id}:{source}"
        if source in ("workbuddy", "workbuddy-ai"):
            is_ai = source == "workbuddy-ai"
            if is_ai:
                home = Path(getattr(args, "workbuddy_ai_home", None) or "~/.workbuddy-ai").expanduser().resolve()
                db_raw = getattr(args, "workbuddy_ai_db", None)
                projects_raw = getattr(args, "workbuddy_ai_projects_dir", None)
            else:
                home = Path(getattr(args, "home", None) or "~/.workbuddy").expanduser().resolve()
                db_raw = getattr(args, "db", None)
                projects_raw = getattr(args, "projects_dir", None)
            db_path = Path(db_raw).expanduser().resolve() if db_raw else home / "workbuddy.db"
            projects_dir = Path(projects_raw).expanduser().resolve() if projects_raw else home / "projects"
            if is_ai and single and explicit_agent == "workbuddy":
                raise ValueError("workbuddy-ai 观察源不能使用 --agent workbuddy；请省略 --agent 或使用独立 ID。")
            agent = explicit_agent if (source == "workbuddy" and explicit_agent) or (single and explicit_agent) else SOURCE_DEFAULT_AGENT[source]
            configs.append({
                "source": source, "observer_id": observer_id, "agent": agent,
                "adapter": SOURCE_ADAPTER[source], "source_product": SOURCE_PRODUCT[source],
                "display_name": SOURCE_PRODUCT[source], "data_source_label": SOURCE_LABEL[source],
                "home": home, "db_path": db_path, "projects_dir": projects_dir,
                "data_source": str(db_path),
            })
        elif source == "zcode":
            home = Path(getattr(args, "zcode_home", None) or "~/.zcode").expanduser().resolve()
            db_raw = getattr(args, "zcode_db", None)
            db_path = Path(db_raw).expanduser().resolve() if db_raw else home / "cli" / "db" / "db.sqlite"
            agent = explicit_agent if single and explicit_agent else SOURCE_DEFAULT_AGENT[source]
            configs.append({
                "source": source, "observer_id": observer_id, "agent": agent,
                "adapter": SOURCE_ADAPTER[source], "data_source": str(db_path),
                "home": home, "db_path": db_path,
            })
        elif source == "qianwen":
            home_raw = getattr(args, "qianwen_home", None)
            home = (Path(home_raw).expanduser().resolve() if home_raw
                    else acc_observe_qianwen._default_home().expanduser().resolve())
            events_raw = getattr(args, "qianwen_events_dir", None)
            project_filter = Path(events_raw).expanduser().resolve() if events_raw else None
            agent = explicit_agent if single and explicit_agent else SOURCE_DEFAULT_AGENT[source]
            configs.append({
                "source": source, "observer_id": observer_id, "agent": agent,
                "adapter": SOURCE_ADAPTER[source], "data_source": str(home),
                "home": home, "project_filter": project_filter,
            })
    return configs


def _scan_source(conn, cfg: dict, args, *, auto_handoff: bool, request_approval: bool) -> dict:
    common = {
        "observer_id": cfg["observer_id"], "agent_id": cfg["agent"],
        "since_hours": args.since_hours, "stale_seconds": args.stale_seconds,
        "active_seconds": args.active_seconds, "max_sessions": args.max_sessions,
        "auto_handoff": auto_handoff, "request_approval": request_approval,
    }
    source = cfg["source"]
    if source in ("workbuddy", "workbuddy-ai"):
        result = acc_observe.scan_once(
            conn, home=cfg["home"], db_path=cfg["db_path"], projects_dir=cfg["projects_dir"],
            max_tail_bytes=args.max_tail_bytes, adapter_id=cfg["adapter"],
            source_product=cfg["source_product"], display_name=cfg["display_name"],
            data_source_label=cfg["data_source_label"], **common,
        )
    elif source == "zcode":
        result = acc_observe_zcode.scan_once(conn, db_path=cfg["db_path"], **common)
    elif source == "qianwen":
        result = acc_observe_qianwen.scan_once(
            conn, home=cfg["home"], project_filter=cfg.get("project_filter"), **common,
        )
    else:
        raise ValueError(f"不支持的观察源：{source}")
    result["source"] = source
    return result


def _state_key(observer_id: str) -> str:
    return f"{STATE_PREFIX}{observer_id}"


def _safe_name(observer_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", observer_id)


def _load_state(conn, observer_id: str) -> dict | None:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (_state_key(observer_id),)).fetchone()
    if not row or not row["value"]:
        return None
    try:
        value = json.loads(row["value"])
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


def _save_state(conn, observer_id: str, state: dict) -> None:
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (_state_key(observer_id), json.dumps(state, ensure_ascii=False, sort_keys=True)),
    )
    conn.commit()


def _acquire_lock(lock_file: Path, stale_seconds: float) -> tuple[bool, str]:
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    payload = f"pid={os.getpid()} acquired_at={time.time():.3f}\n"
    for attempt in range(2):
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock_file.stat().st_mtime
                content = lock_file.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                age, content = 0.0, ""
            if attempt == 0 and age > stale_seconds:
                try:
                    lock_file.unlink()
                    continue
                except OSError:
                    pass
            return False, f"已有守护进程持有锁（{lock_file}：{content[:160] or 'unknown'}）"
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        return True, ""
    return False, f"无法获取守护进程锁：{lock_file}"


def _touch_lock(lock_file: Path) -> None:
    try:
        os.utime(lock_file, None)
    except OSError:
        pass


def _release_lock(lock_file: Path) -> None:
    try:
        content = lock_file.read_text(encoding="utf-8", errors="replace")
        if f"pid={os.getpid()} " in content:
            lock_file.unlink()
    except OSError:
        pass


def _scan_summary(result: dict) -> dict:
    sessions = []
    for s in result.get("sessions", []):
        if "error" in s:
            sessions.append({"external_session_id": s.get("external_session_id"), "error": s["error"]})
            continue
        proposals = []
        for p in s.get("takeover_proposals", []):
            approval = p.get("approval") or {}
            proposals.append({
                "handoff": p.get("handoff"), "status": p.get("status"),
                "approval_outcome": approval.get("outcome"),
                "approval_id": approval.get("approval_id"),
                "approval_status": approval.get("approval_status"),
            })
        sessions.append({
            "external_session_id": s.get("external_session_id"),
            "acc_session": s.get("acc_session"),
            "classification": s.get("classification"),
            "confidence": s.get("confidence"),
            "failure_reason": s.get("failure_reason"),
            "takeover_proposals": proposals,
        })
    keys = SCAN_KEYS
    out = {k: result.get(k, 0) for k in keys}
    if result.get("source"):
        out["source"] = result["source"]
    if result.get("note"):
        out["note"] = result["note"]
    out["sessions"] = sessions
    return out


def _aggregate_scan(source_records: list[dict]) -> dict:
    out = {k: 0 for k in SCAN_KEYS}
    sessions: list[dict] = []
    sources: list[dict] = []
    notes: list[str] = []
    for rec in source_records:
        summary = rec.get("scan") or {}
        for key in SCAN_KEYS:
            out[key] += int(summary.get(key, 0) or 0)
        for item in summary.get("sessions", []):
            row = dict(item)
            row["source"] = rec.get("source")
            sessions.append(row)
        if summary.get("note"):
            notes.append(f"{rec.get('source')}: {summary['note']}")
        sources.append({
            "source": rec.get("source"), "observer_id": rec.get("observer_id"),
            "agent": rec.get("agent"), "adapter": rec.get("adapter"),
            "data_source": rec.get("data_source"), "error": rec.get("error"),
            "note": summary.get("note"),
            "sessions_scanned": summary.get("sessions_scanned", 0),
            "sessions_changed": summary.get("sessions_changed", 0),
            "events_emitted": summary.get("events_emitted", 0),
            "errors": summary.get("errors", 0),
            "llm_calls": summary.get("llm_calls", 0),
        })
    out["sessions"] = sessions
    out["sources"] = sources
    if notes:
        out["note"] = "；".join(notes)
    return out


def _sweep_summary(result: dict | None) -> dict | None:
    if result is None:
        return None
    return {
        "considered": result.get("considered", 0),
        "applied": result.get("applied", 0),
        "skipped": result.get("skipped", 0),
        "expired_pending": result.get("expired_pending", 0),
        "details": result.get("details", []),
        "continuations": result.get("continuations"),
    }


def _refresh_handoff_repos(conn, args) -> list[dict]:
    """v1.12：守护每轮按输入指纹刷新 --handoff-repo 指定的项目交接包（零 LLM）。"""
    repos = list(getattr(args, "handoff_repo", None) or [])
    results: list[dict] = []
    since_hours = int(getattr(args, "handoff_since_hours", 72) or 72)
    for raw in repos:
        repo = Path(raw).expanduser()
        try:
            repo = repo.resolve()
        except Exception:
            pass
        try:
            res = acc_handoff_collect.refresh_snapshot(
                repo, since_hours=since_hours, max_sessions=6, agents_md=True,
            )
            if res.get("changed"):
                kernel.log(conn, "handoff.snapshot", "acc", payload={
                    "repo": str(repo), "rel": res.get("rel"), "sha256": res.get("sha256"),
                    "fingerprint": res.get("fingerprint"),
                    "sessions": res.get("sessions", 0),
                    "memory_files": res.get("memory_files", 0),
                    "git_repos": res.get("git_repos", 0),
                    "agents_md_updated": res.get("agents_md_updated", False),
                    "trigger": "daemon",
                    "verification": (res.get("verification_summary") or {}),
                    "llm_calls": 0,
                })
                conn.commit()
            runtime_res = None
            try:
                runtime_res = acc_runtime.refresh_runtime(repo, since_hours=since_hours, max_sessions=6)
                if runtime_res.get("changed"):
                    kernel.log(conn, "runtime.refresh", "acc", payload={
                        "repo": str(repo), "rel": runtime_res.get("rel"),
                        "sha256": runtime_res.get("sha256"),
                        "fingerprint": runtime_res.get("fingerprint"),
                        "counts": runtime_res.get("counts") or {},
                        "items": runtime_res.get("items", 0),
                        "trigger": "daemon", "llm_calls": 0,
                    })
                    conn.commit()
            except Exception as exc:
                conn.rollback()
                runtime_res = {"changed": False, "error": f"{type(exc).__name__}: {exc}"}
            results.append({
                "repo": str(repo), "changed": bool(res.get("changed")),
                "rel": res.get("rel"), "sha256": res.get("sha256"),
                "fingerprint": res.get("fingerprint"),
                "verification": res.get("verification_summary") or {},
                "runtime": {
                    "changed": bool((runtime_res or {}).get("changed")),
                    "rel": (runtime_res or {}).get("rel"),
                    "counts": (runtime_res or {}).get("counts") or {},
                    **({"error": runtime_res["error"]} if (runtime_res or {}).get("error") else {}),
                },
            })
        except Exception as exc:
            conn.rollback()
            results.append({"repo": str(repo), "error": f"{type(exc).__name__}: {exc}"})
    return results


def _print_cycle(observer_id: str, cycle: int, scan_summary: dict, sweep: dict | None, fmt: str,
                 handoff: list[dict] | None = None) -> None:
    record = {"observer_id": observer_id, "cycle": cycle, "at": kernel.now(),
              "scan": scan_summary, "sweep": _sweep_summary(sweep)}
    if handoff:
        record["handoff"] = handoff
    if fmt == "json":
        print(json.dumps(record, ensure_ascii=False), flush=True)
        return
    s = scan_summary
    line = (f"[daemon:{observer_id}] cycle={cycle} scanned={s['sessions_scanned']} changed={s['sessions_changed']} "
            f"events={s['events_emitted']} errors={s['errors']} "
            f"approvals(created/reused/skipped)="
            f"{s['takeover_approvals_created']}/{s['takeover_approvals_reused']}/{s['takeover_approvals_skipped']}")
    if sweep is not None:
        line += f" takeover_applied={sweep['applied']} takeover_skipped={sweep['skipped']}"
        c = sweep.get("continuations") or {}
        if c.get("considered"):
            line += (f" continue_dispatched={c.get('dispatched', 0)}"
                     f"(ok={c.get('succeeded', 0)},blocked={c.get('blocked', 0)},failed={c.get('failed', 0)})"
                     f" continue_skipped={c.get('skipped', 0)}")
    print(line, flush=True)
    for h in (handoff or []):
        if h.get("error"):
            print(f"[daemon:{observer_id}] handoff={h.get('repo')} 错误：{h['error']}", flush=True)
        elif h.get("changed"):
            print(f"[daemon:{observer_id}] handoff={h.get('repo')} 已刷新（{h.get('rel')}，sha256={(h.get('sha256') or '')[:12]}）",
                  flush=True)
        rt = h.get("runtime") or {}
        if rt.get("error"):
            print(f"[daemon:{observer_id}] runtime={h.get('repo')} 错误：{rt['error']}", flush=True)
        elif rt.get("changed"):
            print(f"[daemon:{observer_id}] runtime={h.get('repo')} 已刷新（{rt.get('rel')}）", flush=True)
    for src in s.get("sources", []):
        if src.get("error"):
            print(f"[daemon:{observer_id}] source={src['source']} 错误：{src['error']}", flush=True)
        elif src.get("note"):
            print(f"[daemon:{observer_id}] source={src['source']} 警告：{src['note']}", flush=True)


def run_daemon(conn, args) -> int:
    """运行值守守护主循环；返回进程退出码（不调用 sys.exit）。"""
    raw_sources = _expand_sources(getattr(args, "source", None))
    if args.observer_id:
        observer_id = args.observer_id
    elif raw_sources == ["workbuddy"]:
        observer_id = acc_observe._default_observer_id()
    else:
        observer_id = f"acc-daemon:{socket.gethostname()}"
    configs = _source_configs(args, observer_id)
    auto_handoff = bool(getattr(args, "auto_handoff", True))
    request_approval = bool(getattr(args, "request_approval", True))
    auto_apply = bool(getattr(args, "auto_apply", True))
    if request_approval and not auto_handoff:
        raise ValueError("--request-approval 需要与 --auto-handoff 同时启用。")
    interval = max(0.1, float(getattr(args, "interval", DEFAULT_INTERVAL)))
    max_cycles = int(getattr(args, "max_cycles", 0) or 0)
    fmt = getattr(args, "format", "text")
    lock_file = Path(args.lock_file).expanduser().resolve() if getattr(args, "lock_file", None) else (
        Path(kernel.db_path() + f".daemon-{_safe_name(observer_id)}.lock"))
    stale_seconds = max(120.0, interval * 4.0)
    ok, err = _acquire_lock(lock_file, stale_seconds)
    if not ok:
        raise RuntimeError(err)

    stop = {"flag": False}

    def _on_signal(signum, frame):
        stop["flag"] = True

    old_handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            old_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _on_signal)
        except (ValueError, OSError, AttributeError):
            pass

    prev = _load_state(conn, observer_id) or {}
    base_cycles = int(prev.get("cycles_total", prev.get("cycles", 0)) or 0)
    started_at = kernel.now()
    state = {
        "observer_id": observer_id,
        "agent": getattr(args, "agent", None) or ("workbuddy" if raw_sources == ["workbuddy"] else "multi"),
        "pid": os.getpid(),
        "status": "starting", "started_at": started_at, "heartbeat_at": started_at,
        "stopped_at": None, "updated_at": started_at,
        "cycles_this_run": 0, "cycles_total": base_cycles,
        "consecutive_errors": 0, "last_error": None, "last_cycle": None,
        "lock_file": str(lock_file),
        "sources": [c["source"] for c in configs],
        "options": {
            "sources": [c["source"] for c in configs],
            "interval": interval, "max_cycles": max_cycles,
            "auto_handoff": auto_handoff, "request_approval": request_approval,
            "auto_apply": auto_apply, "since_hours": args.since_hours,
            "stale_seconds": args.stale_seconds, "active_seconds": args.active_seconds,
            "handoff_repos": [str(Path(r).expanduser()) for r in (getattr(args, "handoff_repo", None) or [])],
        },
    }
    try:
        _save_state(conn, observer_id, state)
        kernel.log(conn, "daemon.started", "acc", agent_id=state["agent"],
                   payload={"observer_id": observer_id, "pid": os.getpid(), "interval": interval,
                            "sources": [c["source"] for c in configs],
                            "auto_handoff": auto_handoff, "request_approval": request_approval,
                            "auto_apply": auto_apply, "lock_file": str(lock_file)})
        conn.commit()
        cycle = 0
        while not stop["flag"]:
            if max_cycles and cycle >= max_cycles:
                break
            cycle += 1
            try:
                source_records = []
                for cfg in configs:
                    try:
                        scan = _scan_source(conn, cfg, args, auto_handoff=auto_handoff,
                                            request_approval=request_approval)
                        source_records.append({
                            "source": cfg["source"], "observer_id": cfg["observer_id"],
                            "agent": cfg["agent"], "adapter": cfg["adapter"],
                            "data_source": cfg["data_source"], "scan": _scan_summary(scan),
                        })
                    except Exception as exc:
                        conn.rollback()
                        err_text = f"{type(exc).__name__}: {exc}"
                        empty = {k: 0 for k in SCAN_KEYS}
                        empty.update({"errors": 1, "sessions": [], "note": err_text})
                        source_records.append({
                            "source": cfg["source"], "observer_id": cfg["observer_id"],
                            "agent": cfg["agent"], "adapter": cfg["adapter"],
                            "data_source": cfg["data_source"], "error": err_text, "scan": empty,
                        })
                scan_summary = _aggregate_scan(source_records)
                sweep = acc_takeover.sweep_approved(
                    conn, continue_timeout=float(getattr(args, "continue_timeout", 300.0) or 300.0),
                    continue_cwd=getattr(args, "continue_cwd", None),
                ) if auto_apply else None
                handoff = _refresh_handoff_repos(conn, args)
                # 兜底：已授权过的桌面执行器进程若不在（PC 重启/进程被杀），补拉；未授权则不动
                keepalive = kernel._executor_keepalive(conn, via="daemon-keepalive")
                now_ts = kernel.now()
                last_error = next((r["error"] for r in source_records if r.get("error")), None)
                state.update({
                    "status": "running", "heartbeat_at": now_ts, "updated_at": now_ts,
                    "cycles_this_run": cycle, "cycles_total": base_cycles + cycle,
                    "consecutive_errors": 0, "last_error": last_error,
                    "last_cycle": {"at": now_ts, "scan": scan_summary,
                                   "sweep": _sweep_summary(sweep), "executor": keepalive,
                                   "handoff": handoff},
                })
                _save_state(conn, observer_id, state)
                _touch_lock(lock_file)
                _print_cycle(observer_id, cycle, scan_summary, sweep, fmt, handoff)
                if keepalive.get("spawned") and fmt != "json":
                    print(f"[daemon:{observer_id}] 桌面执行器进程不在，已补拉 pid={keepalive['spawned']}（node={keepalive['node']}）",
                          flush=True)
            except Exception as exc:  # 单轮异常不退出：回滚、记录、退避
                conn.rollback()
                err_text = f"{type(exc).__name__}: {exc}"
                now_ts = kernel.now()
                state.update({
                    "status": "running", "heartbeat_at": now_ts, "updated_at": now_ts,
                    "cycles_this_run": cycle, "cycles_total": base_cycles + cycle,
                    "consecutive_errors": int(state.get("consecutive_errors", 0) or 0) + 1,
                    "last_error": err_text,
                    "last_cycle": {"at": now_ts, "error": err_text},
                })
                try:
                    _save_state(conn, observer_id, state)
                    kernel.log(conn, "daemon.cycle_error", "acc", agent_id=state["agent"],
                               payload={"observer_id": observer_id, "cycle": cycle, "error": err_text})
                    conn.commit()
                except Exception:
                    conn.rollback()
                _touch_lock(lock_file)
                if fmt == "json":
                    print(json.dumps({"observer_id": observer_id, "cycle": cycle, "error": err_text},
                                     ensure_ascii=False), flush=True)
                else:
                    print(f"[daemon:{observer_id}] cycle={cycle} 错误：{err_text}", flush=True)
                if max_cycles and cycle >= max_cycles:
                    break
                backoff = min(interval * (2 ** min(state["consecutive_errors"] - 1, 6)), 300.0)
                _sleep_with_stop(backoff, stop)
                continue
            if max_cycles and cycle >= max_cycles:
                break
            _sleep_with_stop(interval, stop)
        return 0
    finally:
        stopped_ts = kernel.now()
        state.update({"status": "stopped", "stopped_at": stopped_ts, "heartbeat_at": stopped_ts,
                      "updated_at": stopped_ts})
        try:
            _save_state(conn, observer_id, state)
            kernel.log(conn, "daemon.stopped", "acc", agent_id=state["agent"],
                       payload={"observer_id": observer_id, "cycles_this_run": state.get("cycles_this_run", 0),
                                "consecutive_errors": state.get("consecutive_errors", 0)})
            conn.commit()
        except Exception:
            conn.rollback()
        _release_lock(lock_file)
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass


def _sleep_with_stop(seconds: float, stop: dict) -> None:
    deadline = time.time() + max(0.0, seconds)
    while not stop["flag"]:
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(0.2, remaining))


def cmd_daemon_run(args):
    if getattr(args, "once", False):
        args.max_cycles = 1
    conn = kernel.connect()
    try:
        try:
            rc = run_daemon(conn, args)
        except ValueError as e:
            kernel.die(str(e))
        except RuntimeError as e:
            kernel.die(str(e))
    finally:
        conn.close()
    if rc:
        raise SystemExit(rc)


def cmd_daemon_status(args):
    conn = kernel.connect()
    try:
        if args.observer_id:
            state = _load_state(conn, args.observer_id)
            entries = [state] if state else []
        else:
            rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE ? ORDER BY key",
                                (STATE_PREFIX + "%",)).fetchall()
            entries = []
            for r in rows:
                try:
                    v = json.loads(r["value"])
                    if isinstance(v, dict):
                        entries.append(v)
                except (TypeError, ValueError):
                    continue
        now = time.time()
        for e in entries:
            interval = float((e.get("options") or {}).get("interval", DEFAULT_INTERVAL) or DEFAULT_INTERVAL)
            age = None
            if e.get("heartbeat_at"):
                try:
                    age = round(now - kernel.parse_iso_dt(e["heartbeat_at"]).timestamp(), 1)
                except Exception:
                    age = None
            e["heartbeat_age_s"] = age
            e["stale"] = bool(e.get("status") == "running" and age is not None and age > max(120.0, interval * 4.0))
        if args.format == "json":
            print(json.dumps(entries if not args.observer_id else (entries[0] if entries else None),
                             ensure_ascii=False, indent=2))
        else:
            if not entries:
                print("没有守护进程状态记录。")
            else:
                kernel.print_table(
                    [[e.get("observer_id", ""), e.get("status", ""), ",".join(e.get("sources") or []),
                      e.get("pid", ""), e.get("cycles_total", 0), e.get("heartbeat_at") or "",
                      "STALE" if e.get("stale") else "", e.get("last_error") or ""] for e in entries],
                    ["observer", "status", "sources", "pid", "cycles", "heartbeat", "stale", "last_error"],
                )
    finally:
        conn.close()