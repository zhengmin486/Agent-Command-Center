#!/usr/bin/env python3
"""ACC v0.9 连续性与能力边界模块（v0.7 议题 #2；v0.8 接入两层能力状态与 model_calls 度量；v0.9 用真实对象证据声明能力）。

包含：
- 四层能力边界矩阵与声明/探测（PC Node 远程执行 / 原生 Agent 接入 / Session 控制 / 跨 Agent 交接）。
- Agent 执行看护：attempt 心跳、PID 观察、进程退出/心跳超时/会话关闭检测（不是只监控 ACC Core/Node 进程）。
- 故障分类与 incident：区分 Agent 进程/额度/Session 失效与网络中断、ACC 服务故障。
- 度量为准：资源采样（CPU/RSS）、Core 轮询流量计数、连续性报告（自动化步骤/人工介入/接续耗时/交接追问/验收证据）。
- 交接增强与验收证据门由 acc.py 调用本模块的辅助函数。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import acc as kernel

LAYER_LABELS = {
    "node_remote": "层1 PC Node 远程执行（不等于 Agent Session 接入）",
    "agent_integration": "层2 原生 Agent 接入",
    "session_control": "层3 Session 控制",
    "handoff": "层4 跨 Agent 交接",
}

CAPABILITY_CATALOG = {
    "agent_integration": {
        "discover": "发现本机 Agent 应用/可执行文件/配置目录（只读）",
        "session.list": "列出该 Agent 的原生会话",
        "session.read": "读取指定原生会话的状态/消息/结果",
        "session.send": "向已有原生会话发送消息/指令",
        "session.resume": "按会话 ID 恢复原生会话",
        "session.cancel": "中断/取消运行中的原生会话",
        "result.read": "读取任务结果/最终回复/模型用量",
    },
    "session_control": {
        "start": "启动一个新的受控 Agent 会话/进程",
        "resume": "从已保存会话或交接包继续执行",
        "cancel": "取消/终止运行中的会话",
        "read_status": "读取运行状态/退出码/心跳",
        "send_message": "向运行中的会话发送消息",
    },
    "handoff": {
        "receive": "能读取 ACC 交接包/接手入口",
        "continue": "能基于交接包继续未完成工作",
        "verify_handoff": "能独立验证交接后的产物",
    },
}

CAPABILITY_STATES = ("supported", "unsupported", "unknown")
INCIDENT_KINDS = ("network_unreachable", "acc_service_fault", "other")
AGENT_FAILURE_REASONS = ("quota_exhausted", "rate_limited", "process_exit", "session_closed", "protocol_error", "agent_unresponsive", "other")
INFRA_REASONS = ("network_unreachable", "acc_service_fault")

REASON_CLASSIFICATION = {
    "quota_exhausted": ("agent_quota", "Agent 额度耗尽", True, "Agent 侧额度不足；换有额度 Agent 或等待恢复"),
    "rate_limited": ("agent_quota", "Agent 被限流", True, "Agent 侧限流；退避/换 Agent"),
    "process_exit": ("agent_process", "Agent 执行进程退出", True, "Agent 进程异常结束；依据交接包接续"),
    "agent_unresponsive": ("agent_unresponsive", "Agent 心跳超时/无响应", True, "Agent 心跳超时；终止旧执行并接续"),
    "session_closed": ("session_failure", "Agent Session 被关闭", True, "Session 不可继续；创建新 Session 接续"),
    "protocol_error": ("agent_protocol", "Agent 协议/接口错误", True, "检查 Adapter 协议或换 Adapter"),
    "network_unreachable": ("network", "网络中断（不是 Agent 失效）", False, "检查网络/隧道/Node 连通性；不要标记 Agent 失效"),
    "acc_service_fault": ("acc_service", "ACC 自身服务故障（不是 Agent 失效）", False, "检查 Core/Node supervisor 与日志"),
    "other": ("unknown", "未分类 Agent 失败", True, "人工诊断"),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _agent_row(conn, agent_id):
    a = kernel.get_row(conn, "agents", agent_id, "Agent")
    return a


def _valid_cap(layer: str, cap: str):
    if layer not in CAPABILITY_CATALOG:
        raise ValueError(f"layer 必须是 {', '.join(CAPABILITY_CATALOG)} 之一。")
    if cap not in CAPABILITY_CATALOG[layer]:
        raise ValueError(f"capability {cap!r} 不属于 {layer}；可选：{', '.join(CAPABILITY_CATALOG[layer])}")


def get_capability(conn, agent_id: str, layer: str, cap: str) -> dict:
    row = conn.execute(
        "SELECT * FROM adapter_capabilities WHERE agent_id=? AND layer=? AND capability=?",
        (agent_id, layer, cap),
    ).fetchone()
    if not row:
        return {"state": "unknown", "evidence": "", "verified_by": "", "verified_at": ""}
    return {
        "state": row["state"],
        "evidence": row["evidence"] or "",
        "verified_by": row["verified_by"] or "",
        "verified_at": row["verified_at"] or "",
        "note": row["note"] or "",
    }


def set_capability(conn, agent_id, layer, cap, state, evidence, verified_by="", note=""):
    _valid_cap(layer, cap)
    if state not in CAPABILITY_STATES:
        raise ValueError(f"state 必须是 {'/'.join(CAPABILITY_STATES)}。")
    evidence = str(evidence or "").strip()
    if state == "supported" and not evidence:
        raise ValueError("声明 supported 必须提供 --evidence（真实接口/探测证据），不能凭感觉声明。")
    ts = now_iso()
    conn.execute(
        "INSERT INTO adapter_capabilities(agent_id, layer, capability, state, evidence, verified_by, verified_at, note)"
        " VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(agent_id, layer, capability) DO UPDATE SET"
        " state=excluded.state, evidence=excluded.evidence, verified_by=excluded.verified_by,"
        " verified_at=excluded.verified_at, note=excluded.note",
        (agent_id, layer, cap, state, evidence[:4000], verified_by or "", ts, (note or "")[:1000]),
    )
    kernel.log(conn, "adapter.capability_declared", "user", agent_id=agent_id, payload={
        "layer": layer, "capability": cap, "state": state, "verified_by": verified_by or "",
    })
    return ts


def cmd_adapter_declare(args):
    conn = kernel.connect()
    try:
        _agent_row(conn, args.agent)
        try:
            _valid_cap(args.layer, args.capability)
            ts = set_capability(conn, args.agent, args.layer, args.capability, args.state,
                                args.evidence, args.verified_by or "", args.note or "")
        except ValueError as e:
            kernel.die(str(e))
        conn.commit()
        print(f"已声明 {args.agent} / {args.layer} / {args.capability} = {args.state}（{ts}）")
    finally:
        conn.close()


def _matrix_agents(conn, only_agent=None):
    if only_agent:
        rows = [kernel.get_row(conn, "agents", only_agent, "Agent")]
    else:
        rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
    out = {}
    for a in rows:
        out[a["id"]] = {
            "name": a["name"] or a["id"],
            "legacy_capabilities": a["capabilities"] or "",
            "layers": {
                layer: {
                    cap: get_capability(conn, a["id"], layer, cap)
                    for cap in caps
                }
                for layer, caps in CAPABILITY_CATALOG.items()
            },
        }
    return out


def build_matrix(conn, only_agent=None):
    nodes = []
    for n in conn.execute("SELECT * FROM nodes ORDER BY id").fetchall():
        cred = conn.execute("SELECT status, paired_at, last_seen_at FROM node_credentials WHERE node_id=?", (n["id"],)).fetchone()
        nodes.append({
            "id": n["id"], "name": n["name"], "platform": n["platform"], "status": n["status"],
            "endpoint": n["endpoint"], "last_seen_at": n["last_seen_at"],
            "capabilities": [x for x in (n["capabilities"] or "").split(",") if x],
            "credential_status": cred["status"] if cred else "",
            "note": "PC Node 远程白名单执行（desktop.*）；不是 Agent 原生 Session 接入",
        })
    try:
        runtime = kernel._import_v06("acc_agent_runtime")
        agent_layers = runtime.build_layers(conn)
    except Exception as exc:  # 能力矩阵不因可选层加载失败而不可用
        agent_layers = {"error": str(exc)}
    return {
        "version": kernel.ACC_VERSION,
        "warning": "ACC 确定性内核支持交接机制；未声明能力默认 unknown，不宣称任意商业 Agent 已自动接续。",
        "agent_layers": agent_layers,
        "layers": {k: {"label": v, "capabilities": CAPABILITY_CATALOG.get(k, {})} for k, v in LAYER_LABELS.items()},
        "node_remote": {
            "executor_enrolled_node": kernel._setting_get(conn, "executor_enrolled_node") or "",
            "nodes": nodes,
        },
        "acc_kernel_handoff": {
            "prepare": "supported（确定性内核，测试覆盖）",
            "deliver": "supported（确定性内核，测试覆盖）",
            "ack": "supported（确定性内核，测试覆盖）",
            "verify": "supported（确定性内核；有交接包时需已核验产物）",
            "resume_render": "supported（确定性内核）",
            "note": "机制支持不代表目标 Agent 能自主读取/接续；目标 Agent 需声明 handoff.receive/continue。",
        },
        "agents": _matrix_agents(conn, only_agent),
    }


def cmd_adapter_matrix(args):
    conn = kernel.connect()
    try:
        try:
            m = build_matrix(conn, args.agent)
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(m, ensure_ascii=False, indent=2))
            return
        print("ACC v0.9 能力边界矩阵（四层严格分开；未声明=unknown）")
        print("!" * 62)
        print("Agent 运行两层（详见 acc agent layers）")
        al = m.get("agent_layers", {})
        if isinstance(al.get("layers"), dict):
            h = al["layers"].get("hosted", {})
            s = al["layers"].get("standalone_api", {})
            print(f"  - 宿主驱动层（默认）: {h.get('status', '-')}（零模型调用；模型成本归宿主）")
            print(f"  - 独立 API 层: {s.get('status', '-')}（显式 acc agent run；base={s.get('base_url') or '-'} "
                  f"model={s.get('model') or '-'} key_present={s.get('api_key_present')}）")
        else:
            print(f"  - （两层配置读取失败：{al.get('error', 'unknown')}）")
        print("层1 PC Node 远程执行（不等于 Agent Session 接入）")
        print(f"  executor_enrolled_node: {m['node_remote']['executor_enrolled_node'] or '（无）'}")
        if not m["node_remote"]["nodes"]:
            print("  （尚无 Node）")
        for n in m["node_remote"]["nodes"]:
            caps = ",".join(n["capabilities"]) or "（未上报）"
            print(f"  - {n['id']} [{n['status']}] {n['platform'] or '-'} 凭据={n['credential_status'] or '-'} 能力={caps}")
        print("层4 ACC 交接内核（确定性机制，不等于 Agent 能自动接续）")
        for k, v in m["acc_kernel_handoff"].items():
            if k != "note":
                print(f"  - {k}: {v}")
        for aid, a in m["agents"].items():
            print(f"Agent {aid}（{a['name']}） legacy_capabilities={a['legacy_capabilities'] or '-'}")
            for layer in ("agent_integration", "session_control", "handoff"):
                cells = []
                for cap, c in a["layers"][layer].items():
                    if c["state"] == "unknown" and not c["evidence"]:
                        continue
                    extra = f" <- {c['evidence'][:80]}" if c["evidence"] else ""
                    cells.append(f"{cap}={c['state']}{extra}")
                if not cells:
                    cells = ["（全部 unknown：尚未经真实接口验证）"]
                print(f"  [{layer}] " + "; ".join(cells))
        print("说明：" + m["warning"])
    finally:
        conn.close()


def _find_cli_for_agent(agent_id: str, explicit_cli: str = ""):
    if explicit_cli:
        p = Path(explicit_cli).expanduser()
        if p.exists():
            return str(p.resolve()), f"explicit --cli={p}"
        return "", f"explicit --cli not found: {p}"
    try:
        snapshot = kernel._collect_local_agent_snapshot()
        items = kernel.discover_local_agents(snapshot)
    except Exception as exc:
        return "", f"local discovery failed: {exc}"
    for item in items:
        if item.get("id") == agent_id or (item.get("name") or "").lower() == agent_id.lower():
            cli = item.get("cli") or item.get("executable") or ""
            return cli, f"discovered via agent discover: {kernel._discovery_note(item)}"
    return "", "not found in local discovery snapshot"


def _run_json_tail(stdout: str):
    stdout = (stdout or "").strip()
    if not stdout:
        return {}
    try:
        return json.loads(stdout)
    except Exception:
        pass
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    return {}


def cmd_adapter_probe(args):
    conn = kernel.connect()
    try:
        ag = _agent_row(conn, args.agent)
        cli, how = _find_cli_for_agent(args.agent, args.cli or "")
        result = {"agent": args.agent, "cli": cli, "how": how, "version": "", "live": False, "evidence": [], "usage": {}}
        if not cli:
            set_capability(conn, args.agent, "agent_integration", "discover", "unknown", how, "acc-probe")
            conn.commit()
            print(f"探测 {args.agent}: 未找到可执行文件（{how}）")
            if args.format == "json":
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        ver = ""
        cli_cmd = [sys.executable, cli] if str(cli).lower().endswith(".py") else [cli]
        result["cli_cmd"] = cli_cmd
        try:
            p = subprocess.run(cli_cmd + ["--version"], capture_output=True, text=True, timeout=10)
            ver = (p.stdout or p.stderr or "").strip().splitlines()[0][:160]
        except Exception as e:
            ver = f"version probe failed: {type(e).__name__}: {e}"
        result["version"] = ver
        ev_discover = f"executable={cli}; version={ver}; {how}"[:1500]
        set_capability(conn, args.agent, "agent_integration", "discover", "supported", ev_discover, "acc-probe")
        result["evidence"].append(ev_discover)
        if args.live:
            result["live"] = True
            with tempfile.TemporaryDirectory(prefix="acc-adapter-probe-") as td:
                sid = str(uuid.uuid4())
                cmd = cli_cmd + [
                    "-p", "Reply with exactly ACC_NATIVE_OK and nothing else. Do not use tools.",
                    "--output-format", "json", "--model", args.model or "haiku",
                    "--max-turns", "1", "--session-id", sid,
                ]
                t0 = time.time()
                try:
                    p = subprocess.run(cmd, cwd=td, capture_output=True, text=True, timeout=args.timeout)
                    raw = (p.stdout or "").strip()
                    obj = _run_json_tail(raw)
                    elapsed = round(time.time() - t0, 3)
                    usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
                    result["usage"] = usage
                    result["session_id"] = obj.get("session_id") or sid
                    result["returncode"] = p.returncode
                    result["elapsed_s"] = elapsed
                    api_error = obj.get("api_error") or ""
                    res_text = str(obj.get("result") or "")
                    is_error = bool(obj.get("is_error")) or p.returncode != 0
                    out_summary = f"model={args.model or 'haiku'}; session={sid}; returncode={p.returncode}; elapsed={elapsed}s; usage={json.dumps(usage, ensure_ascii=False)}"
                    if not is_error and obj.get("session_id"):
                        ev = f"live print probe ok; {out_summary}; result_len={len(res_text)}"
                        set_capability(conn, args.agent, "session_control", "start", "supported", ev, "acc-probe")
                        set_capability(conn, args.agent, "agent_integration", "result.read", "supported",
                                       f"print --output-format json 返回 result/session_id/usage; {out_summary}", "acc-probe")
                        result["evidence"].append(ev)
                    else:
                        reason = api_error or (res_text[:200] if res_text else (p.stderr or "")[:200])
                        ev = f"live print probe blocked/failed: {reason}; {out_summary}"
                        set_capability(conn, args.agent, "session_control", "start", "unknown", ev, "acc-probe",
                                       note="探测未成功，不能声明 supported")
                        result["evidence"].append(ev)
                except subprocess.TimeoutExpired:
                    ev = f"live print probe timeout after {args.timeout}s; session={sid}"
                    set_capability(conn, args.agent, "session_control", "start", "unknown", ev, "acc-probe")
                    result["evidence"].append(ev)
                except Exception as e:
                    ev = f"live print probe error: {type(e).__name__}: {e}; session={sid}"
                    set_capability(conn, args.agent, "session_control", "start", "unknown", ev, "acc-probe")
                    result["evidence"].append(ev)
        kernel.log(conn, "adapter.probed", "agent", agent_id=args.agent, payload={
            "cli": cli, "version": ver, "live": bool(args.live), "usage": result.get("usage") or {},
        })
        conn.commit()
        if args.format == "json":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"探测 {args.agent}（{ag['name'] or args.agent}）：cli={cli or '-'} version={ver or '-'}")
            for ev in result["evidence"]:
                print("  - " + ev)
            print("  结论：未成功验证的能力保持 unknown；不会把“CLI 存在”当作“Session 可控”。")
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Agent 看护 / 故障分类
# --------------------------------------------------------------------------- #

def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes.wintypes as wt
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = wt.DWORD()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok and code.value == 259)  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        rest = stat.rsplit(")", 1)[1].strip().split()
        if rest and rest[0] == "Z":
            return False
    except Exception:
        pass
    return True


def cmd_attempt_watch(args):
    conn = kernel.connect()
    try:
        a = kernel.check_fence(conn, args.attempt, args.fence)
        if args.pid <= 0:
            kernel.die("--pid 必须是正整数。")
        if args.heartbeat_timeout <= 0:
            kernel.die("--heartbeat-timeout 必须大于 0 秒。")
        ts = now_iso()
        last_hb = a["last_heartbeat_at"] if "last_heartbeat_at" in a.keys() and a["last_heartbeat_at"] else ts
        conn.execute(
            "INSERT INTO attempt_watches(attempt_id, work_id, pid, heartbeat_timeout, recorded_at, last_check_at, last_heartbeat_at, status)"
            " VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(attempt_id) DO UPDATE SET pid=excluded.pid, heartbeat_timeout=excluded.heartbeat_timeout,"
            " recorded_at=excluded.recorded_at, last_check_at=excluded.last_check_at,"
            " last_heartbeat_at=excluded.last_heartbeat_at, status='watching'",
            (a["id"], a["work_id"], int(args.pid), float(args.heartbeat_timeout), ts, ts, last_hb, "watching"),
        )
        kernel.log(conn, "attempt.watch_started", "agent", work_id=a["work_id"], attempt_id=a["id"],
                   agent_id=a["agent_id"], payload={"pid": int(args.pid), "heartbeat_timeout": float(args.heartbeat_timeout)})
        conn.commit()
        print(f"已看护 {a['id']}（{a['work_id']}，agent={a['agent_id']}）：pid={args.pid}，心跳超时={args.heartbeat_timeout}s")
    finally:
        conn.close()


def cmd_attempt_heartbeat(args):
    conn = kernel.connect()
    try:
        a = kernel.check_fence(conn, args.attempt, args.fence)
        ts = now_iso()
        conn.execute("UPDATE attempts SET last_heartbeat_at=? WHERE id=?", (ts, a["id"]))
        conn.execute("UPDATE attempt_watches SET last_heartbeat_at=?, last_check_at=? WHERE attempt_id=?", (ts, ts, a["id"]))
        last = conn.execute(
            "SELECT ts FROM events WHERE type='attempt.heartbeat' AND attempt_id=? ORDER BY seq DESC LIMIT 1",
            (a["id"],),
        ).fetchone()
        should_log = True
        if last:
            try:
                should_log = (datetime.now(timezone.utc) - kernel.parse_iso_dt(last["ts"])).total_seconds() >= 30
            except Exception:
                should_log = True
        if should_log:
            kernel.log(conn, "attempt.heartbeat", "agent", work_id=a["work_id"], attempt_id=a["id"],
                       agent_id=a["agent_id"], payload={"note": (args.note or "")[:300], "pid": os.getpid()})
        conn.commit()
        print(f"{a['id']} 心跳已记录：{ts}（fence={a['fence']}）")
    finally:
        conn.close()


def _mark_attempt_failed(conn, a, reason, detail, source, actor="agent"):
    ts = now_iso()
    conn.execute(
        "UPDATE attempts SET status='failed', ended_at=?, failure_reason=?, failure_detail=?,"
        " summary=COALESCE(summary, ?) WHERE id=? AND status='running'",
        (ts, reason, detail or f"failure_reason={reason}", detail[:500] if detail else None, a["id"]),
    )
    conn.execute("UPDATE work_items SET status='blocked', version=COALESCE(version,1)+1, updated_at=? WHERE id=? AND status NOT IN ('done','cancelled')", (ts, a["work_id"]))
    conn.execute("UPDATE attempt_watches SET status='detected', last_check_at=? WHERE attempt_id=?", (ts, a["id"]))
    kernel.log(conn, "attempt.failed", actor, work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
               payload={"reason": reason, "detail": detail, "fence": a["fence"], "source": source})
    kernel.log(conn, "failure.detected", "acc", work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
               payload={"reason": reason, "detail": detail, "source": source, "detected_at": ts})
    return ts


def _age_seconds(ts: str) -> float:
    try:
        return (datetime.now(timezone.utc) - kernel.parse_iso_dt(ts)).total_seconds()
    except Exception:
        return 0.0


def monitor_attempts(conn, work_id=None, heartbeat_timeout=90.0):
    """一次看护扫描：检测 Agent 进程退出、会话关闭与心跳超时（不是 Core/Node 服务进程）。"""
    detected = []
    if work_id:
        attempts = conn.execute("SELECT * FROM attempts WHERE status='running' AND work_id=? ORDER BY rowid", (work_id,)).fetchall()
    else:
        attempts = conn.execute("SELECT * FROM attempts WHERE status='running' ORDER BY rowid").fetchall()
    for a in attempts:
        w = conn.execute("SELECT * FROM attempt_watches WHERE attempt_id=?", (a["id"],)).fetchone()
        sess = conn.execute("SELECT * FROM sessions WHERE id=?", (a["session_id"],)).fetchone() if a["session_id"] else None
        reason = None
        detail = ""
        source = ""
        if w and w["pid"] and not _pid_alive(int(w["pid"])):
            reason = "process_exit"
            detail = f"Agent 执行进程 pid={w['pid']} 已退出（watch=process_probe；仅检测 Agent 进程，不混淆 Core/Node）"
            source = "process_probe"
        elif sess and sess["status"] == "closed":
            reason = "session_closed"
            detail = f"Session {sess['id']} 已关闭但 Attempt {a['id']} 仍为 running（watch=session_state）"
            source = "session_state"
        elif w:
            timeout = float(heartbeat_timeout)
            if w["heartbeat_timeout"] is not None:
                try:
                    timeout = min(timeout, float(w["heartbeat_timeout"]))
                except Exception:
                    pass
            hb = w["last_heartbeat_at"] or a["last_heartbeat_at"] or a["started_at"]
            age = _age_seconds(hb)
            if timeout > 0 and age > timeout:
                reason = "agent_unresponsive"
                detail = f"Agent 心跳已 {age:.1f}s 未更新（阈值 {timeout:.1f}s，watch=heartbeat_timeout）"
                source = "heartbeat_timeout"
        if reason:
            ts = _mark_attempt_failed(conn, a, reason, detail, source, actor="acc")
            detected.append({"attempt_id": a["id"], "work_id": a["work_id"], "reason": reason,
                             "detail": detail, "source": source, "detected_at": ts})
        elif w:
            conn.execute("UPDATE attempt_watches SET last_check_at=? WHERE attempt_id=?", (now_iso(), a["id"]))
    conn.commit()
    return detected


def cmd_attempt_monitor(args):
    conn = kernel.connect()
    try:
        detected = monitor_attempts(conn, args.work, float(args.heartbeat_timeout))
        if args.format == "json":
            print(json.dumps({"detected": detected, "count": len(detected)}, ensure_ascii=False, indent=2))
        elif not detected:
            print("未发现需要处理的 Agent 失效（仅检查 running 的 Attempt 看护信息；不重启 ACC Core/Node）。")
        else:
            for d in detected:
                print(f"检测到 Agent 失效：{d['attempt_id']}（{d['work_id']}）reason={d['reason']} source={d['source']}")
                print(f"  {d['detail']}")
                print("  下一步：acc route --work ... 后 acc handoff prepare 接续；不要把网络/ACC 服务故障当 Agent 失效。")
    finally:
        conn.close()


def diagnose_work(conn, work_id):
    w = kernel.get_row(conn, "work_items", work_id, "Work")
    attempts = conn.execute("SELECT * FROM attempts WHERE work_id=? ORDER BY rowid DESC", (work_id,)).fetchall()
    result = {"work": work_id, "status": w["status"], "category": "unknown", "label": "未知",
              "is_agent_failure": False, "evidence": [], "next": "", "attempt_id": "", "reason": ""}
    open_incidents = conn.execute("SELECT * FROM incidents WHERE work_id=? AND status='open' ORDER BY rowid DESC", (work_id,)).fetchall()
    if not attempts:
        result.update(category="not_started", label="尚未开始 Attempt", next="先准备会话并开始 Attempt")
        return result
    a = attempts[0]
    result["attempt_id"] = a["id"]
    # 1) 已有明确失败分类
    if a["status"] == "failed":
        reason = a["failure_reason"] or "other"
        cat, label, is_agent, nxt = REASON_CLASSIFICATION.get(reason, REASON_CLASSIFICATION["other"])
        result.update(category=cat, label=label, is_agent_failure=is_agent, reason=reason, next=nxt)
        result["evidence"].append(f"attempt={a['id']} failed reason={reason} detail={a['failure_detail'] or ''}")
        return result
    # 2) 运行中的看护检查
    if a["status"] == "running":
        wrow = conn.execute("SELECT * FROM attempt_watches WHERE attempt_id=?", (a["id"],)).fetchone()
        sess = conn.execute("SELECT * FROM sessions WHERE id=?", (a["session_id"],)).fetchone() if a["session_id"] else None
        if wrow and wrow["pid"] and not _pid_alive(int(wrow["pid"])):
            result.update(category="agent_process", label="Agent 执行进程已退出（尚未被 monitor 落库）",
                          is_agent_failure=True, reason="process_exit", next="运行 acc attempt monitor 落库后接续")
            result["evidence"].append(f"watch pid={wrow['pid']} not alive")
            return result
        if sess and sess["status"] == "closed":
            result.update(category="session_failure", label="Session 已关闭但 Attempt 仍 running",
                          is_agent_failure=True, reason="session_closed", next="运行 acc attempt monitor 落库后新建 Session 接续")
            result["evidence"].append(f"session={sess['id']} closed")
            return result
        if wrow:
            hb = wrow["last_heartbeat_at"] or a["last_heartbeat_at"] or a["started_at"]
            age = _age_seconds(hb)
            timeout = wrow["heartbeat_timeout"] or 90
            if age > float(timeout):
                result.update(category="agent_unresponsive", label="Agent 心跳超时（尚未被 monitor 落库）",
                              is_agent_failure=True, reason="agent_unresponsive", next="运行 acc attempt monitor 落库后接续")
                result["evidence"].append(f"heartbeat age={age:.1f}s > {timeout}s")
                return result
        ag = conn.execute("SELECT * FROM agents WHERE id=?", (a["agent_id"],)).fetchone() if a["agent_id"] else None
        if ag and ag["node_id"]:
            node = conn.execute("SELECT * FROM nodes WHERE id=?", (ag["node_id"],)).fetchone()
            if node:
                if node["status"] not in ("online",):
                    result.update(category="network", label="绑定 Node 离线/不可达（不是 Agent 失效）",
                                  is_agent_failure=False, reason="network_unreachable", next="先恢复链路，不要标记 Agent 失效")
                    result["evidence"].append(f"node={node['id']} status={node['status']}")
                    return result
                if node["last_seen_at"] and _age_seconds(node["last_seen_at"]) > 120:
                    result.update(category="network", label="绑定 Node 心跳超时（不是 Agent 失效）",
                                  is_agent_failure=False, reason="network_unreachable", next="检查网络/Core/Node，不要标记 Agent 失效")
                    result["evidence"].append(f"node={node['id']} last_seen={node['last_seen_at']}")
                    return result
        if ag and ag["quota_state"] in ("unavailable", "exhausted"):
            result.update(category="agent_quota", label="Agent 自报额度不足/受限（运行中）",
                          is_agent_failure=True, reason="quota_exhausted", next="记录失败原因并换 Agent 接续")
            result["evidence"].append(f"agent={ag['id']} quota_state={ag['quota_state']}")
            return result
        if open_incidents:
            inc = open_incidents[0]
            cat, label, is_agent, nxt = REASON_CLASSIFICATION.get(inc["kind"], REASON_CLASSIFICATION["other"])
            result.update(category=cat, label=label, is_agent_failure=False, reason=inc["kind"], next=nxt)
            result["evidence"].append(f"open incident {inc['id']} {inc['kind']}: {inc['detail']}")
            return result
        result.update(category="healthy", label="运行中，未发现 Agent 失效", is_agent_failure=False, next="继续等待/检查心跳")
        result["evidence"].append(f"attempt={a['id']} running")
        return result
    if a["status"] == "completed":
        result.update(category="completed", label="最新 Attempt 已完成，等待验收", is_agent_failure=False, next="核对验收证据")
    else:
        result.update(category=a["status"], label=f"Attempt 状态 {a['status']}", is_agent_failure=False, next="按流程继续")
    if open_incidents:
        inc = open_incidents[0]
        result["evidence"].append(f"open incident {inc['id']} {inc['kind']}: {inc['detail']}")
        if a["status"] == "failed" and result.get("reason") in ("network_unreachable", "acc_service_fault"):
            pass
        elif not result["is_agent_failure"]:
            cat, label, is_agent, nxt = REASON_CLASSIFICATION.get(inc["kind"], REASON_CLASSIFICATION["other"])
            result.update(category=cat, label=label, is_agent_failure=False, reason=inc["kind"], next=nxt)
    return result


def cmd_attempt_diagnose(args):
    conn = kernel.connect()
    try:
        d = diagnose_work(conn, args.work)
        if args.format == "json":
            print(json.dumps(d, ensure_ascii=False, indent=2))
        else:
            print(f"诊断 {d['work']}：{d['label']}（category={d['category']}, is_agent_failure={d['is_agent_failure']}）")
            if d["attempt_id"]:
                print(f"  attempt={d['attempt_id']} reason={d['reason'] or '-'}")
            for ev in d["evidence"]:
                print("  证据：" + ev)
            print("  建议：" + d["next"])
    finally:
        conn.close()


def cmd_incident_record(args):
    conn = kernel.connect()
    try:
        if args.work:
            kernel.get_row(conn, "work_items", args.work, "Work")
        if args.kind not in INCIDENT_KINDS:
            kernel.die(f"--kind 必须是 {'/'.join(INCIDENT_KINDS)}。")
        iid = kernel.next_id(conn, "incidents", "INC")
        ts = now_iso()
        conn.execute(
            "INSERT INTO incidents(id, work_id, attempt_id, node_id, kind, detail, status, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (iid, args.work or "", args.attempt or "", args.node or "", args.kind,
             (args.detail or "")[:2000], "open", ts),
        )
        kernel.log(conn, "incident.recorded", "user", work_id=args.work, attempt_id=args.attempt,
                   payload={"incident": iid, "kind": args.kind, "detail": args.detail or "", "node": args.node or ""})
        conn.commit()
        print(f"已记录环境/ACC incident {iid}：{args.kind}（不会把 Attempt 标记为 Agent 失效）")
        print("  说明：网络中断/ACC 自身服务故障用 incident 记录，不用 acc attempt fail 归咎 Agent。")
    finally:
        conn.close()


def cmd_incident_list(args):
    conn = kernel.connect()
    try:
        if args.work:
            rows = conn.execute("SELECT * FROM incidents WHERE work_id=? ORDER BY rowid DESC", (args.work,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM incidents ORDER BY rowid DESC").fetchall()
        if args.format == "json":
            print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
            return
        if not rows:
            print("（暂无 incident）")
            return
        for r in rows:
            print(f"{r['id']} [{r['status']}] {r['kind']} work={r['work_id'] or '-'} attempt={r['attempt_id'] or '-'} node={r['node_id'] or '-'}")
            if r["detail"]:
                print(f"  {r['detail']}")
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 资源 / 流量 / 连续性度量
# --------------------------------------------------------------------------- #

def _sample_windows(pid: int):
    import ctypes.wintypes as wt
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        raise RuntimeError(f"无法打开进程 pid={pid}")
    try:
        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        def ft(v):
            return (v.dwHighDateTime << 32) | v.dwLowDateTime

        creation, exit_t, kernel_t, user_t = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not ctypes.windll.kernel32.GetProcessTimes(h, ctypes.byref(creation), ctypes.byref(exit_t),
                                                       ctypes.byref(kernel_t), ctypes.byref(user_t)):
            raise RuntimeError("GetProcessTimes failed")
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            raise RuntimeError("GetProcessMemoryInfo failed")
        now_ft = int(time.time() * 10_000_000) + 11644473600 * 10_000_000
        elapsed = max(1e-6, (now_ft - ft(creation)) / 10_000_000.0)
        cpu_s = (ft(kernel_t) + ft(user_t)) / 10_000_000.0
        return {
            "rss_kb": round(pmc.WorkingSetSize / 1024.0, 1),
            "cpu_percent": round(cpu_s / elapsed * 100.0, 2),
            "elapsed_s": round(elapsed, 1),
            "cpu_seconds": round(cpu_s, 3),
        }
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def _sample_linux(pid: int):
    stat = Path(f"/proc/{pid}/stat").read_text()
    rest = stat.rsplit(")", 1)[1].strip().split()
    utime = int(rest[11])
    stime = int(rest[12])
    starttime = int(rest[19])
    clk = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    rss_pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    elapsed = max(1e-6, uptime - starttime / float(clk))
    cpu_s = (utime + stime) / float(clk)
    return {
        "rss_kb": round(rss_pages * page / 1024.0, 1),
        "cpu_percent": round(cpu_s / elapsed * 100.0, 2),
        "elapsed_s": round(elapsed, 1),
        "cpu_seconds": round(cpu_s, 3),
    }


def sample_process(pid: int) -> dict:
    if os.name == "nt":
        return _sample_windows(pid)
    return _sample_linux(pid)


def cmd_metrics_sample(args):
    conn = kernel.connect()
    try:
        try:
            s = sample_process(int(args.pid))
        except Exception as e:
            kernel.die(f"采样失败（pid={args.pid}）：{e}")
        ts = now_iso()
        conn.execute(
            "INSERT INTO resource_samples(ts, component, pid, rss_kb, cpu_percent, interval_sec, note)"
            " VALUES (?,?,?,?,?,?,?)",
            (ts, args.component, int(args.pid), s["rss_kb"], s["cpu_percent"], args.interval, args.note or ""),
        )
        conn.commit()
        out = {"ts": ts, "component": args.component, "pid": int(args.pid), **s, "interval_sec": args.interval}
        if args.format == "json":
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"{ts} {args.component} pid={args.pid}: RSS={s['rss_kb']} KB，平均CPU={s['cpu_percent']}%（自进程启动），运行={s['elapsed_s']}s")
    finally:
        conn.close()


def record_traffic(conn, node_id: str, req_bytes: int, resp_obj) -> None:
    """Core 在每个心跳/轮询响应前调用：按小时桶累计请求数与近似 payload 字节（不含 HTTP 头）。"""
    bucket = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    resp_bytes = 0
    try:
        resp_bytes = len(json.dumps(resp_obj, ensure_ascii=False).encode("utf-8"))
    except Exception:
        pass
    conn.execute(
        "INSERT INTO traffic_counters(bucket, node_id, requests, bytes_in, bytes_out) VALUES (?,?,?,?,?)"
        " ON CONFLICT(bucket, node_id) DO UPDATE SET"
        " requests=requests+1, bytes_in=bytes_in+excluded.bytes_in, bytes_out=bytes_out+excluded.bytes_out",
        (bucket, node_id or "", 1, int(req_bytes), int(resp_bytes)),
    )


def cmd_metrics_report(args):
    conn = kernel.connect()
    try:
        samples = {}
        for r in conn.execute("SELECT * FROM resource_samples ORDER BY id DESC").fetchall():
            if r["component"] not in samples:
                samples[r["component"]] = dict(r)
        total_samples = conn.execute("SELECT COUNT(*) FROM resource_samples").fetchone()[0]
        events = {}
        for r in conn.execute("SELECT type, COUNT(*) AS n FROM events GROUP BY type ORDER BY n DESC").fetchall():
            events[r["type"]] = r["n"]
        traffic = []
        for r in conn.execute(
            "SELECT node_id, SUM(requests) AS requests, SUM(bytes_in) AS bytes_in, SUM(bytes_out) AS bytes_out"
            " FROM traffic_counters GROUP BY node_id ORDER BY node_id"
        ).fetchall():
            traffic.append(dict(r))
        nodes = [dict(r) for r in conn.execute("SELECT id, status, poll_interval_s, last_seen_at FROM nodes ORDER BY id").fetchall()]
        model_calls_total = conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0]
        token_usage_total = conn.execute("SELECT COALESCE(SUM(total_tokens), 0) FROM model_calls").fetchone()[0]
        standalone_runs = [dict(r) for r in conn.execute(
            "SELECT status, COUNT(*) AS n, COALESCE(SUM(steps),0) AS steps, COALESCE(SUM(tool_calls),0) AS tool_calls,"
            " COALESCE(SUM(total_tokens),0) AS tokens FROM agent_runs GROUP BY status ORDER BY status"
        ).fetchall()]
        try:
            host_usage = kernel._import_v06("acc_host_usage").summarize(conn)
        except Exception as exc:  # 宿主用量模块异常不拖垮既有 metrics 报告
            host_usage = {"error": str(exc), "agents": [], "unknown_agents": [], "totals": {}}
        out = {
            "version": kernel.ACC_VERSION,
            "model_calls_total": model_calls_total,
            "token_usage_total": token_usage_total,
            "model_policy_note": ("ACC 宿主驱动层默认不调用任何模型 API；仅显式运行独立 API 层"
                                  "（acc agent run）时调用用户配置的 OpenAI 兼容 API，调用/token 记入 model_calls，"
                                  "不保存 API Key；未调用时计数为 0。宿主 Agent 自身用量另见 host_usage（未知不按 0 计）。"),
            "host_usage": host_usage,
            "standalone_runs": standalone_runs,
            "resource_samples": samples,
            "resource_samples_count": total_samples,
            "traffic": traffic,
            "nodes": nodes,
            "event_counts": events,
            "heartbeat_event_interval_s": 60,
        }
        if args.format == "json":
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return
        print("ACC v" + kernel.ACC_VERSION + " 成本/流量报告")
        print(f"  模型调用：{out['model_calls_total']}  tokens={out['token_usage_total']}（{out['model_policy_note']}）")
        if host_usage.get("error"):
            print(f"  宿主用量：读取失败（{host_usage['error']}）")
        else:
            hu_agents = host_usage.get("agents", [])
            hu_unknown = host_usage.get("unknown_agents", [])
            if hu_agents:
                for a in hu_agents:
                    tok = "unknown" if a["tokens"] is None else a["tokens"]
                    cost = "unknown" if a["cost"] is None else a["cost"]
                    print(f"  宿主用量 {a['agent_id']}: status={a['status']} tokens={tok} cost={cost} "
                          f"confidence={','.join(a['confidence'])} sources={','.join(a['sources'])}")
            if hu_unknown:
                print("  宿主用量 unknown（无记录，不按 0 计）：" + "、".join(u["agent_id"] for u in hu_unknown))
            if not hu_agents and not hu_unknown:
                print("  宿主用量：尚无 Agent 记录")
        if standalone_runs:
            for r in standalone_runs:
                print(f"  独立 API 运行 [{r['status']}]: 次数={r['n']} steps={r['steps']} "
                      f"tool_calls={r['tool_calls']} tokens={r['tokens']}")
        if not samples:
            print("  进程资源：尚无采样（acc metrics sample --component core|node --pid <pid>）")
        for c, s in samples.items():
            print(f"  {c}: pid={s['pid']} RSS={s['rss_kb']} KB 平均CPU={s['cpu_percent']}% 采样={s['ts']}")
        if not traffic:
            print("  网络流量：尚无 Core 流量计数（v0.7 Core 会自动记录心跳/轮询）")
        for t in traffic:
            print(f"  流量 {t['node_id'] or '-'}: 请求={t['requests']} in={t['bytes_in']}B out={t['bytes_out']}B")
        for n in nodes:
            print(f"  Node {n['id']}: status={n['status']} poll_interval_s={n['poll_interval_s']} last_seen={n['last_seen_at']}")
        interesting = ["node.heartbeat", "node.connected", "attempt.failed", "failure.detected", "handoff.prepared",
                       "handoff.delivered", "handoff.acknowledged", "handoff.verified", "work.accepted",
                       "agent.run.completed", "agent.run.failed", "agent.tool_called", "agent.tool_denied"]
        for k in interesting:
            if k in events:
                print(f"  事件 {k}: {events[k]}")
    finally:
        conn.close()


def _first_event(conn, types, work_id, after_ts=None):
    q = "SELECT * FROM events WHERE work_id=? AND type IN (%s)" % ",".join("?" * len(types))
    args = [work_id, *types]
    rows = conn.execute(q + " ORDER BY seq", args).fetchall()
    for r in rows:
        if after_ts:
            try:
                if kernel.parse_iso_dt(r["ts"]) < kernel.parse_iso_dt(after_ts):
                    continue
            except Exception:
                pass
        return r
    return None


def build_continuity_report(conn, work_id):
    w = kernel.get_row(conn, "work_items", work_id, "Work")
    diag = diagnose_work(conn, work_id)
    attempts = conn.execute("SELECT * FROM attempts WHERE work_id=? ORDER BY rowid", (work_id,)).fetchall()
    failed = [a for a in attempts if a["status"] == "failed"]
    fail_at = failed[-1]["ended_at"] if failed else None
    fail_det = None
    for a in reversed(failed):
        ev = conn.execute(
            "SELECT * FROM events WHERE work_id=? AND type='failure.detected' AND attempt_id=? ORDER BY seq LIMIT 1",
            (work_id, a["id"]),
        ).fetchone()
        if ev:
            fail_det = ev
            break
    handoff = conn.execute("SELECT * FROM handoffs WHERE work_id=? ORDER BY rowid DESC LIMIT 1", (work_id,)).fetchone()
    h_events = {}
    if handoff:
        for r in conn.execute(
            "SELECT type, MIN(ts) AS ts FROM events WHERE work_id=? AND payload LIKE ? GROUP BY type",
            (work_id, f'%"{handoff["id"]}"%'),
        ).fetchall():
            h_events[r["type"]] = r["ts"]
    takeover = None
    if handoff:
        from_a = conn.execute("SELECT attempt_no FROM attempts WHERE id=?", (handoff["from_attempt"],)).fetchone()
        from_no = from_a["attempt_no"] if from_a else 0
        takeover = conn.execute(
            "SELECT * FROM attempts WHERE work_id=? AND attempt_no>? ORDER BY attempt_no LIMIT 1",
            (work_id, from_no),
        ).fetchone()
    accept_ev = _first_event(conn, ["work.accepted"], work_id)
    verify_ev = _first_event(conn, ["handoff.verified"], work_id)
    # 人工介入：失败发生之后、验收之前 actor=user 的事件（排除审批，审批属于另一条流程）
    manual = 0
    if fail_at and accept_ev:
        manual = conn.execute(
            "SELECT COUNT(*) FROM events WHERE work_id=? AND actor='user' AND ts>=? AND ts<=? AND type NOT LIKE 'approval.%'",
            (work_id, fail_at, accept_ev["ts"]),
        ).fetchone()[0]
    elif fail_at:
        manual = conn.execute(
            "SELECT COUNT(*) FROM events WHERE work_id=? AND actor='user' AND ts>=? AND type NOT LIKE 'approval.%'",
            (work_id, fail_at),
        ).fetchone()[0]
    questions = 0
    if handoff:
        questions = conn.execute(
            "SELECT COUNT(*) FROM events WHERE work_id=? AND type='handoff.question' AND payload LIKE ?",
            (work_id, f'%"{handoff["id"]}"%'),
        ).fetchone()[0]
    verified_artifacts = [dict(r) for r in conn.execute(
        "SELECT id, kind, locator, verification, verified_by, verified_at FROM artifacts WHERE work_id=? AND verification='verified'",
        (work_id,),
    ).fetchall()]

    def secs(a, b):
        if not a or not b:
            return None
        try:
            return round((kernel.parse_iso_dt(b) - kernel.parse_iso_dt(a)).total_seconds(), 3)
        except Exception:
            return None

    resumed_at = takeover["started_at"] if takeover else None
    report = {
        "version": kernel.ACC_VERSION,
        "work": work_id,
        "work_status": w["status"],
        "goal": w["goal"],
        "acceptance": w["acceptance"],
        "diagnosis": diag,
        "failure": {
            "attempt_id": failed[-1]["id"] if failed else "",
            "reason": failed[-1]["failure_reason"] if failed else "",
            "failed_at": fail_at or "",
            "detected_at": fail_det["ts"] if fail_det else "",
            "failure_source": (json.loads(fail_det["payload"]).get("source") if fail_det else ""),
            "detect_delay_s": secs(fail_at, fail_det["ts"]) if fail_det else None,
        },
        "handoff": {
            "id": handoff["id"] if handoff else "",
            "from_attempt": handoff["from_attempt"] if handoff else "",
            "to_agent": handoff["to_agent"] if handoff else "",
            "status": handoff["status"] if handoff else "",
            "prepared_at": (h_events.get("handoff.prepared") if handoff else ""),
            "delivered_at": (h_events.get("handoff.delivered") if handoff else ""),
            "acknowledged_at": (h_events.get("handoff.acknowledged") if handoff else ""),
            "verified_at": (h_events.get("handoff.verified") if handoff else ""),
        },
        "timings_s": {
            "failure_to_handoff_prepare": secs(fail_at, h_events.get("handoff.prepared")) if handoff else None,
            "failure_to_resume": secs(fail_at, resumed_at),
            "handoff_delivery": secs(h_events.get("handoff.prepared"), h_events.get("handoff.delivered")) if handoff else None,
            "total_failure_to_accept": secs(fail_at, accept_ev["ts"]) if accept_ev else None,
        },
        "manual_interventions_after_failure": manual,
        "handoff_questions": questions,
        "repeated_work": {
            "do_not_redo_count": len(json.loads(handoff["payload"] or "{}").get("do_not_redo", [])) if handoff else 0,
            "note": "重复劳动由执行日志/演示断言核对；内核不臆造字段。",
        },
        "artifacts_verified": verified_artifacts,
        "handoff_verified": bool(verify_ev),
        "accepted_at": accept_ev["ts"] if accept_ev else "",
        "result": "accepted" if w["status"] == "done" and verified_artifacts else ("in_progress" if w["status"] not in ("done",) else "done_without_evidence"),
    }
    return report


def cmd_continuity_report(args):
    conn = kernel.connect()
    try:
        rep = build_continuity_report(conn, args.work)
        if args.format == "json":
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(f"连续性报告 {rep['work']}：status={rep['work_status']} result={rep['result']}")
            print(f"  故障：{rep['diagnosis']['label']}（attempt={rep['failure']['attempt_id'] or '-'} reason={rep['failure']['reason'] or '-'} source={rep['failure']['failure_source'] or '-'}）")
            if rep["handoff"]["id"]:
                print(f"  交接：{rep['handoff']['id']} {rep['handoff']['from_attempt']} → {rep['handoff']['to_agent']} [{rep['handoff']['status']}]")
            print(f"  耗时(s)：{json.dumps(rep['timings_s'], ensure_ascii=False)}")
            print(f"  失败后人工介入：{rep['manual_interventions_after_failure']}；交接追问：{rep['handoff_questions']}；已核验产物：{len(rep['artifacts_verified'])}")
            print(f"  最终结果：{rep['result']}")
    finally:
        conn.close()


def cmd_handoff_question(args):
    conn = kernel.connect()
    try:
        h = kernel.get_row(conn, "handoffs", args.id, "交接包")
        kernel.log(conn, "handoff.question", args.by or "agent", work_id=h["work_id"], agent_id=h["to_agent"],
                   payload={"handoff": h["id"], "note": (args.note or "")[:500]})
        conn.commit()
        print(f"已记录交接追问：{h['id']}（{args.note or ''}）")
    finally:
        conn.close()