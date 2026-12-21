#!/usr/bin/env python3
"""ACC v1.0 跨天值守守护（跨平台、标准库、零 LLM 调用）。

职责：
- 周期调用 `acc_observe.scan_once` 读取 WorkBuddy 本地会话（只读外部数据源）；
- 默认开启 `--auto-handoff` + `--request-approval`：发现 needs_takeover 时生成
  draft 交接提案，并自动创建 pending 接管审批（不替用户批准）；
- 默认开启 `--auto-apply`：每轮扫描后调用 `acc_takeover.sweep_approved`，
  只执行用户已经通过聊天/CLI 明确批准的接管审批（幂等，一次性消费）；
- 每轮兜底保活桌面执行器（v1.4）：`kernel._executor_keepalive` —— 已授权 Node
  且 `executor serve` 进程不在时补拉（不自动 enroll、不改授权状态）；
- 单实例锁 + 每轮心跳写回 settings，供 `acc daemon status` 与工作台查看；
- 单轮异常回滚并退避重试，不因一次外部数据源/IO 故障退出；支持 SIGINT/SIGTERM
  与 `--max-cycles` 优雅停止。

安全边界：不批准审批、不修改审批决定、不执行唤醒命令、不写 WorkBuddy 数据源。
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
import acc_observe
import acc_takeover

STATE_PREFIX = "daemon:"
DEFAULT_INTERVAL = 15.0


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
    keys = ("sessions_scanned", "sessions_changed", "files_read", "bytes_read", "events_emitted",
            "errors", "llm_calls", "takeover_handoffs", "takeover_approvals_created",
            "takeover_approvals_reused", "takeover_approvals_skipped")
    out = {k: result.get(k, 0) for k in keys}
    out["sessions"] = sessions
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
    }


def _print_cycle(observer_id: str, cycle: int, scan: dict, sweep: dict | None, fmt: str) -> None:
    record = {"observer_id": observer_id, "cycle": cycle, "at": kernel.now(),
              "scan": _scan_summary(scan), "sweep": _sweep_summary(sweep)}
    if fmt == "json":
        print(json.dumps(record, ensure_ascii=False), flush=True)
        return
    s = record["scan"]
    line = (f"[daemon:{observer_id}] cycle={cycle} scanned={s['sessions_scanned']} changed={s['sessions_changed']} "
            f"events={s['events_emitted']} errors={s['errors']} "
            f"approvals(created/reused/skipped)="
            f"{s['takeover_approvals_created']}/{s['takeover_approvals_reused']}/{s['takeover_approvals_skipped']}")
    if sweep is not None:
        line += f" takeover_applied={sweep['applied']} takeover_skipped={sweep['skipped']}"
    print(line, flush=True)


def run_daemon(conn, args) -> int:
    """运行值守守护主循环；返回进程退出码（不调用 sys.exit）。"""
    observer_id = args.observer_id or acc_observe._default_observer_id()
    home = Path(args.home or os.path.expanduser("~/.workbuddy")).expanduser().resolve()
    db_path = Path(args.db).expanduser().resolve() if args.db else home / "workbuddy.db"
    projects_dir = (Path(args.projects_dir).expanduser().resolve() if args.projects_dir
                    else home / "projects")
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
        "observer_id": observer_id, "agent": args.agent, "pid": os.getpid(),
        "status": "starting", "started_at": started_at, "heartbeat_at": started_at,
        "stopped_at": None, "updated_at": started_at,
        "cycles_this_run": 0, "cycles_total": base_cycles,
        "consecutive_errors": 0, "last_error": None, "last_cycle": None,
        "lock_file": str(lock_file),
        "options": {
            "home": str(home), "db": str(db_path), "projects_dir": str(projects_dir),
            "interval": interval, "max_cycles": max_cycles,
            "auto_handoff": auto_handoff, "request_approval": request_approval,
            "auto_apply": auto_apply, "since_hours": args.since_hours,
            "stale_seconds": args.stale_seconds, "active_seconds": args.active_seconds,
        },
    }
    try:
        _save_state(conn, observer_id, state)
        kernel.log(conn, "daemon.started", "acc", agent_id=args.agent,
                   payload={"observer_id": observer_id, "pid": os.getpid(), "interval": interval,
                            "auto_handoff": auto_handoff, "request_approval": request_approval,
                            "auto_apply": auto_apply, "lock_file": str(lock_file)})
        conn.commit()
        cycle = 0
        while not stop["flag"]:
            if max_cycles and cycle >= max_cycles:
                break
            cycle += 1
            try:
                scan = acc_observe.scan_once(
                    conn, home=home, db_path=db_path, projects_dir=projects_dir,
                    observer_id=observer_id, agent_id=args.agent,
                    since_hours=args.since_hours, stale_seconds=args.stale_seconds,
                    active_seconds=args.active_seconds, max_sessions=args.max_sessions,
                    max_tail_bytes=args.max_tail_bytes,
                    auto_handoff=auto_handoff, request_approval=request_approval,
                )
                sweep = acc_takeover.sweep_approved(conn) if auto_apply else None
                # 兜底：已授权过的桌面执行器进程若不在（PC 重启/进程被杀），补拉；未授权则不动
                keepalive = kernel._executor_keepalive(conn, via="daemon-keepalive")
                now_ts = kernel.now()
                state.update({
                    "status": "running", "heartbeat_at": now_ts, "updated_at": now_ts,
                    "cycles_this_run": cycle, "cycles_total": base_cycles + cycle,
                    "consecutive_errors": 0, "last_error": None,
                    "last_cycle": {"at": now_ts, "scan": _scan_summary(scan),
                                   "sweep": _sweep_summary(sweep), "executor": keepalive},
                })
                _save_state(conn, observer_id, state)
                _touch_lock(lock_file)
                _print_cycle(observer_id, cycle, scan, sweep, fmt)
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
                    kernel.log(conn, "daemon.cycle_error", "acc", agent_id=args.agent,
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
            kernel.log(conn, "daemon.stopped", "acc", agent_id=args.agent,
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
                    [[e.get("observer_id", ""), e.get("status", ""), e.get("pid", ""),
                      e.get("cycles_total", 0), e.get("heartbeat_at") or "",
                      "STALE" if e.get("stale") else "", e.get("last_error") or ""] for e in entries],
                    ["observer", "status", "pid", "cycles", "heartbeat", "stale", "last_error"],
                )
    finally:
        conn.close()