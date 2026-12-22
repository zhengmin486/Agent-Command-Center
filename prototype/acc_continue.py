#!/usr/bin/env python3
"""ACC v1.6 接管后的受控接续派发（P0-2）。

`takeover apply/sweep` 只负责交付交接包；本模块负责把已交付的交接包真正送到目标
Agent，并把回执写回 ACC，而不是停在“下一步请手工 acc resume”。

派发模式（只按真实能力证据选择，不猜）：
- control      目标 Agent 的 session_control.send_message 已是 supported（带真实证据），
               走 ACC 非 UI 控制通道续会话；
- wake_command 用户通过 `acc agent wake-config` 配过命令且 Agent 声明了 wake 能力，
               命令通过环境变量 ACC_PROMPT_FILE / ACC_PROMPT 等拿到接续提示词；
- manual       没有任何可用通道：记录 manual 并给出人工桥接步骤，不假装已派发。

审批边界：
- 派发前必须有用户已批准、未过期、未消费的 `takeover.continue` 审批；本模块不批准审批；
- 审批 payload 绑定交接包内容哈希与接续提示词哈希，变化即失配；
- 审批在调用外部通道前原子消费；成功/被门禁阻塞/失败都回写 continuations 与事件流。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone

import acc as kernel
import acc_continuity

ACTION = "takeover.continue"
MODES = ("control", "wake_command", "manual")
RISK_LEVELS = ("low", "medium", "high")
DEFAULT_TTL_MINUTES = 30
DEFAULT_TIMEOUT = 300.0
BLOCKING_GATES = ("auth_required", "quota_exhausted", "model_not_selected", "config_missing")


# ---------------------------------------------------------------- 审批载荷
def _handoff_payload_sha(h) -> str:
    return hashlib.sha256((h["payload"] or "").encode("utf-8")).hexdigest()


def _approval_payload(h, prompt_sha: str) -> dict:
    return {
        "handoff": h["id"],
        "work": h["work_id"],
        "from_attempt": h["from_attempt"] or "",
        "to_agent": h["to_agent"],
        "handoff_payload_sha256": _handoff_payload_sha(h),
        "prompt_sha256": prompt_sha,
    }


def _scope(h) -> str:
    return f"continue:{h['id']}:{h['work_id']}->{h['to_agent']}"


def _expires_at(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(conn, table: str, key: str, what: str):
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError(f"{what} 不存在：{key}")
    return row


# ---------------------------------------------------------------- 提示词与模式
def build_prompt(h, w, ag) -> str:
    """从交接包确定性生成接续提示词（不含时间/随机数，便于审批绑定哈希）。"""
    header = (
        f"[ACC 接管接续] 交接包 {h['id']} → 接手 Agent {h['to_agent']}（工作项 {w['id']}「{w['title']}」）\n"
        f"你是本工作项的接手执行者 {ag['name'] or ag['id']}。请先按交接包末尾说明运行 "
        f"`acc resume --work {w['id']}` 获取精简入口，并用 `acc handoff ack` 确认接手"
        f"（Attempt/fence 以 `acc resume` 输出为准），然后按交接包继续推进。\n"
        "边界：只做交接包范围内的事；遇到阻塞、缺权限或需要用户确认时停下并写明原因，"
        "不要猜测推进；完成后按 ACC 流程回写 attempt progress / artifact / complete。\n"
        f"（以下为交接包 {h['id']} 全文）\n\n"
    )
    # render_handoff_md 含 draft/delivered 状态行；提示词必须与交接进度无关，
    # 否则接管交付后重算哈希会漂移，审批绑定与幂等判断都会失效。
    md = kernel.render_handoff_md(h).replace(
        f"- 交接包状态：{h['status']}",
        "- 交接包状态：以 ACC 记录为准（draft→delivered 由受控接管推进）",
    )
    return header + md


def _prompt_sha(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def plan_mode(conn, h, ag) -> tuple[str, str]:
    """判定该目标 Agent 当前可用的接续通道；返回 (mode, reason)。"""
    import acc_control

    agent_id = h["to_agent"]
    cap = acc_continuity.get_capability(conn, agent_id, "session_control", "send_message")
    sp = acc_control.CHANNEL_SPECS.get(agent_id)
    channel = None
    if sp:
        try:
            channel = acc_control.resolve_channel(agent_id, conn=conn, probe=False)
        except ValueError:
            channel = None
    if cap.get("state") == "supported" and channel \
            and channel.get("transport") != "none" \
            and (channel.get("executable") or channel.get("node")):
        return "control", ""
    wake_cmd = (ag["wake_command"] or "").strip()
    if wake_cmd and "wake" in kernel._caps_set(ag):
        return "wake_command", ""
    missing = [f"session_control.send_message={cap.get('state', 'unknown')}"]
    if not wake_cmd:
        missing.append("未配置 wake_command")
    elif "wake" not in kernel._caps_set(ag):
        missing.append("未声明 wake 能力")
    return "manual", "无可用自动接续通道（" + "；".join(missing) + "）"


def _resolve_targets(conn, h, *, session_id: str | None = None):
    """定位交付后的 Attempt / Session；尚未交付时返回 (None, 指定或最近 active Session)。"""
    attempt_id = h["to_attempt"]
    attempt = None
    if attempt_id:
        attempt = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if attempt is None:
            raise ValueError(f"交接包 {h['id']} 的 to_attempt={attempt_id} 不存在。")
    sid = session_id or (attempt["session_id"] if attempt is not None else None)
    if not sid:
        s = conn.execute(
            "SELECT * FROM sessions WHERE agent_id=? AND status='active'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1", (h["to_agent"],)
        ).fetchone()
        sid = s["id"] if s is not None else None
    sess = None
    if sid:
        sess = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if sess is None:
            raise ValueError(f"Session 不存在：{sid}")
    return attempt_id, sid, sess


def _ct_result(ct, outcome: str, extra: dict | None = None) -> dict:
    out = {
        "outcome": outcome,
        "continuation_id": ct["id"],
        "handoff": ct["handoff_id"],
        "work": ct["work_id"],
        "to_agent": ct["to_agent"],
        "mode": ct["mode"],
        "status": ct["status"],
        "approval_id": ct["approval_id"],
        "gate": ct["gate"] or "",
        "prompt_sha256": ct["prompt_sha256"] or "",
    }
    if extra:
        out.update(extra)
    return out


def _ct_by_approval(conn, approval_id: str):
    return conn.execute(
        "SELECT * FROM continuations WHERE approval_id=? ORDER BY id DESC LIMIT 1", (approval_id,)
    ).fetchone()


# ---------------------------------------------------------------- 创建计划/审批
def create_continuation(conn, handoff_id: str, *, risk: str = "medium",
                        ttl_minutes: int = DEFAULT_TTL_MINUTES, note: str = "",
                        requested_by: str = "acc", actor: str = "acc", source: str = "cli",
                        auto: bool = False, session_id: str | None = None) -> dict:
    """为交接包创建接续派发计划；可自动派发时同时创建 pending `takeover.continue` 审批。"""
    h = _row(conn, "handoffs", handoff_id, "Handoff")
    if h["status"] not in ("draft", "delivered"):
        raise ValueError(f"Handoff {h['id']} 状态为 {h['status']}，不能创建接续计划。")
    w = _row(conn, "work_items", h["work_id"], "工作项")
    ag = _row(conn, "agents", h["to_agent"], "目标 Agent")
    if ag["quota_state"] in kernel.UNAVAILABLE_QUOTA:
        raise ValueError(f"目标 Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不能接续；"
                         "请先更新配额状态或等待重置。")
    if ttl_minutes <= 0:
        raise ValueError("--ttl-minutes 必须大于 0。")
    if risk not in RISK_LEVELS:
        raise ValueError(f"未知风险级别 {risk}；可选：{', '.join(RISK_LEVELS)}")

    prompt = build_prompt(h, w, ag)
    prompt_sha = _prompt_sha(prompt)
    mode, mode_reason = plan_mode(conn, h, ag)
    attempt_id, sid, _sess = _resolve_targets(conn, h, session_id=session_id)

    if mode == "manual":
        latest = conn.execute(
            "SELECT * FROM continuations WHERE handoff_id=? AND mode='manual' AND prompt_sha256=?"
            " AND status='manual' ORDER BY id DESC LIMIT 1", (h["id"], prompt_sha)
        ).fetchone()
        if latest is not None:
            return _ct_result(latest, "reused", {"reason": mode_reason})
        cid = kernel.next_id(conn, "continuations", "CT")
        ts = kernel.now()
        conn.execute(
            "INSERT INTO continuations(id, handoff_id, work_id, to_agent, from_attempt, attempt_id,"
            " session_id, approval_id, mode, status, prompt, prompt_sha256, gate, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, h["id"], w["id"], h["to_agent"], h["from_attempt"], attempt_id, sid, None,
             "manual", "manual", prompt, prompt_sha, mode_reason, ts),
        )
        kernel.log(conn, "continuation.manual_required", actor, work_id=w["id"], attempt_id=attempt_id,
                   agent_id=h["to_agent"], payload={"continuation": cid, "handoff": h["id"],
                                                    "mode": "manual", "reason": mode_reason,
                                                    "prompt_sha256": prompt_sha, "source": source})
        conn.commit()
        return {"outcome": "manual_required", "continuation_id": cid, "handoff": h["id"],
                "work": w["id"], "to_agent": h["to_agent"], "mode": "manual", "status": "manual",
                "approval_id": None, "gate": mode_reason, "prompt_sha256": prompt_sha}

    payload = _approval_payload(h, prompt_sha)
    payload_text = kernel.canonical_payload(payload)
    scope = _scope(h)
    # 已成功或正在派发的同一交接包不再重复建计划/审批；失败/阻塞后可重新申请。
    done = conn.execute(
        "SELECT * FROM continuations WHERE handoff_id=? AND mode=? AND prompt_sha256=?"
        " AND status IN ('running', 'succeeded') ORDER BY id DESC LIMIT 1",
        (h["id"], mode, prompt_sha),
    ).fetchone()
    if done is not None:
        return _ct_result(done, "reused", {"reason": f"already_{done['status']}"})
    if auto:
        latest = conn.execute(
            "SELECT * FROM approvals WHERE action=? AND scope=? AND payload=? ORDER BY id DESC LIMIT 1",
            (ACTION, scope, payload_text),
        ).fetchone()
        if latest is not None:
            if latest["status"] in ("pending", "approved"):
                ct = _ct_by_approval(conn, latest["id"])
                if ct is not None:
                    return _ct_result(ct, "reused", {"approval_status": latest["status"],
                                                     "fingerprint": latest["fingerprint"],
                                                     "expires_at": latest["expires_at"]})
            return {"outcome": "skipped", "reason": f"prior_{latest['status']}", "approval_id": latest["id"],
                    "handoff": h["id"], "work": w["id"], "to_agent": h["to_agent"]}
    existing = conn.execute(
        "SELECT * FROM approvals WHERE work_id=? AND agent_id=? AND action=? AND scope=?"
        " AND payload=? AND status='pending' ORDER BY id",
        (w["id"], h["to_agent"], ACTION, scope, payload_text),
    ).fetchone()
    if existing is not None:
        ct = _ct_by_approval(conn, existing["id"])
        if ct is not None:
            return _ct_result(ct, "reused", {"approval_status": existing["status"],
                                             "fingerprint": existing["fingerprint"],
                                             "expires_at": existing["expires_at"]})

    expires_at = _expires_at(ttl_minutes)
    fp = kernel.approval_fingerprint(w["id"], None, h["to_agent"], ACTION, scope, risk,
                                     expires_at, payload_text)
    apid = kernel.next_id(conn, "approvals", "AP")
    ts = kernel.now()
    conn.execute(
        "INSERT INTO approvals(id, work_id, attempt_id, agent_id, action, scope, payload, risk,"
        " fingerprint, status, expires_at, note, requested_by, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (apid, w["id"], None, h["to_agent"], ACTION, scope, payload_text, risk,
         fp, "pending", expires_at, note, requested_by, ts),
    )
    cid = kernel.next_id(conn, "continuations", "CT")
    conn.execute(
        "INSERT INTO continuations(id, handoff_id, work_id, to_agent, from_attempt, attempt_id,"
        " session_id, approval_id, mode, status, prompt, prompt_sha256, gate, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, h["id"], w["id"], h["to_agent"], h["from_attempt"], attempt_id, sid, apid,
         mode, "planned", prompt, prompt_sha, None, ts),
    )
    kernel.log(conn, "approval.requested", actor, work_id=w["id"], agent_id=h["to_agent"],
               payload={"approval": apid, "action": ACTION, "scope": scope, "risk": risk,
                        "fingerprint": fp, "expires_at": expires_at, "note": note,
                        "payload": payload, "source": source, "requested_by": requested_by})
    kernel.log(conn, "continuation.requested", actor, work_id=w["id"], attempt_id=attempt_id,
               agent_id=h["to_agent"],
               payload={"continuation": cid, "handoff": h["id"], "approval": apid, "mode": mode,
                        "session": sid, "prompt_sha256": prompt_sha, "source": source})
    conn.commit()
    return {"outcome": "created", "continuation_id": cid, "handoff": h["id"], "work": w["id"],
            "to_agent": h["to_agent"], "mode": mode, "status": "planned", "approval_id": apid,
            "approval_status": "pending", "fingerprint": fp, "expires_at": expires_at,
            "gate": "", "prompt_sha256": prompt_sha, "events_emitted": 2}


# ---------------------------------------------------------------- 派发执行
def _run_control(channel: dict, *, prompt: str, timeout: float, cwd: str | None,
                 resume: str | None) -> dict:
    import acc_control
    return acc_control.run_headless(channel, prompt=prompt, timeout=timeout, cwd=cwd,
                                    resume=resume or None)


def _run_wake_command(command: str, *, env: dict, timeout: float, cwd: str | None) -> dict:
    started = time.time()
    try:
        proc = subprocess.run(command, shell=True, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, env=env, cwd=cwd)
        return {"ok": proc.returncode == 0, "exit_code": proc.returncode,
                "duration_ms": int((time.time() - started) * 1000),
                "stdout": proc.stdout or "", "stderr": proc.stderr or "",
                "failure_reason": None if proc.returncode == 0 else "agent_error",
                "detail": " ".join(((proc.stdout or "") + "\n" + (proc.stderr or "")).split())[:300]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": None, "duration_ms": int((time.time() - started) * 1000),
                "stdout": "", "stderr": "", "failure_reason": "timeout",
                "detail": f"超过 {int(timeout)}s 未结束"}
    except OSError as exc:
        return {"ok": False, "exit_code": None, "duration_ms": int((time.time() - started) * 1000),
                "stdout": "", "stderr": "", "failure_reason": "launch_error",
                "detail": str(exc)[:300]}


def _mask_argv(argv: list, prompt: str, prompt_sha: str) -> list:
    placeholder = f"<prompt:{prompt_sha[:12]}>"
    out = []
    for item in argv:
        text = str(item)
        if prompt and prompt in text:
            text = text.replace(prompt, placeholder)
        out.append(text if len(text) <= 300 else text[:299] + "…")
    return out


def dispatch_continuation(conn, continuation_id: str, *, timeout: float = DEFAULT_TIMEOUT,
                          session_id: str | None = None, cwd: str | None = None) -> dict:
    """凭已批准的 takeover.continue 审批派发一次接续，并回写回执。

    校验失败在消费审批前抛 ValueError；一旦开始调用外部通道，审批先原子消费，
    之后无论成功/门禁阻塞/失败都写回 continuations 与事件。
    """
    import acc_control

    ct = _row(conn, "continuations", continuation_id, "续接计划")
    if ct["status"] != "planned":
        raise ValueError(f"续接 {ct['id']} 状态为 {ct['status']}，只有 planned 才能派发。")
    mode = ct["mode"]
    if mode not in ("control", "wake_command"):
        raise ValueError(f"续接 {ct['id']} 为 {mode} 模式，没有自动派发通道，请按人工桥接步骤处理。")
    apid = ct["approval_id"]
    if not apid:
        raise ValueError(f"续接 {ct['id']} 未关联审批，无法派发。")
    ap = _row(conn, "approvals", apid, "Approval")
    if ap["action"] != ACTION:
        raise ValueError(f"审批 {ap['id']} 的 action 是 {ap['action']}，不是 {ACTION}。")
    if ap["status"] != "approved":
        raise ValueError(f"审批 {ap['id']} 状态为 {ap['status']}，需要 approved 才能派发接续。")
    if kernel._approval_expired(ap):
        raise ValueError(f"审批 {ap['id']} 已过期，不能用于接续派发。")
    if ap["consumed_at"]:
        raise ValueError(f"审批 {ap['id']} 已在 {ap['consumed_at']} 被 {ap['consumed_by'] or '其他操作'} 使用；"
                         "批准是一次性的，请重新申请。")
    h = _row(conn, "handoffs", ct["handoff_id"], "Handoff")
    w = _row(conn, "work_items", ct["work_id"], "工作项")
    ag = _row(conn, "agents", ct["to_agent"], "目标 Agent")
    if ap["work_id"] != h["work_id"] or ap["agent_id"] != h["to_agent"]:
        raise ValueError(f"审批 {ap['id']} 与交接包 {h['id']} 的工作项/目标 Agent 不一致。")
    if ap["scope"] != _scope(h):
        raise ValueError(f"审批 {ap['id']} 的 scope 与交接包 {h['id']} 不匹配。")
    expected_payload = _approval_payload(h, ct["prompt_sha256"] or "")
    if kernel.canonical_payload(ap["payload"] or {}) != kernel.canonical_payload(expected_payload):
        raise ValueError(f"交接包 {h['id']} 或接续提示词在审批后发生变化，审批 {ap['id']} 已失配；请重新发起。")
    recomputed = kernel.approval_fingerprint(
        ap["work_id"], ap["attempt_id"], ap["agent_id"], ap["action"], ap["scope"],
        ap["risk"], ap["expires_at"], ap["payload"],
    )
    if recomputed != ap["fingerprint"]:
        raise ValueError(f"审批 {ap['id']} 指纹校验失败（fields={recomputed}，stored={ap['fingerprint']}）。")
    if h["status"] != "delivered":
        raise ValueError(f"Handoff {h['id']} 状态为 {h['status']}，尚未交付；请先执行 takeover apply。")
    attempt_id, sid, sess = _resolve_targets(conn, h, session_id=session_id or ct["session_id"])
    if not attempt_id:
        raise ValueError(f"Handoff {h['id']} 缺少接手 Attempt，无法派发接续。")
    attempt = _row(conn, "attempts", attempt_id, "接手 Attempt")
    if attempt["agent_id"] != h["to_agent"]:
        raise ValueError(f"Attempt {attempt_id} 属于 {attempt['agent_id']}，不是接续目标 {h['to_agent']}。")
    if attempt["status"] != "running":
        raise ValueError(f"接手 Attempt {attempt_id} 状态为 {attempt['status']}，已不在运行中，不能派发接续。")
    if ag["quota_state"] in kernel.UNAVAILABLE_QUOTA:
        raise ValueError(f"目标 Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不能派发接续。")
    prompt = ct["prompt"] or ""
    prompt_sha = ct["prompt_sha256"] or ""
    if _prompt_sha(prompt) != prompt_sha:
        raise ValueError(f"续接 {ct['id']} 的提示词与哈希不一致，拒绝派发。")

    resume = ""
    channel = None
    if mode == "control":
        cap = acc_continuity.get_capability(conn, h["to_agent"], "session_control", "send_message")
        if cap.get("state") != "supported":
            raise ValueError(f"目标 Agent {h['to_agent']} 的 send_message 能力当前为 {cap.get('state')}，"
                             "未验证 supported，不能走控制通道；请先 acc control verify --live 或改用 wake_command。")
        try:
            channel = acc_control.resolve_channel(h["to_agent"], conn=conn)
        except ValueError as exc:
            raise ValueError(f"控制通道不可用：{exc}")
        if channel.get("transport") == "none" or not (channel.get("node") or channel.get("executable")):
            raise ValueError(f"目标 Agent {h['to_agent']} 没有可用的非 UI 控制通道：{channel.get('reason')}")
        if sess is not None:
            resume = (sess["external_ref"] or "").strip()
    elif mode == "wake_command":
        if not (ag["wake_command"] or "").strip():
            raise ValueError(f"目标 Agent {ag['id']} 未配置 wake_command。")
        if "wake" not in kernel._caps_set(ag):
            raise ValueError(f"目标 Agent {ag['id']} 未声明 wake 能力。")
        if ag["node_id"]:
            node = conn.execute("SELECT * FROM nodes WHERE id=?", (ag["node_id"],)).fetchone()
            if node is None:
                raise ValueError(f"Node 不存在：{ag['node_id']}")
            if node["status"] != "online":
                raise ValueError(f"Node {ag['node_id']} 状态为 {node['status']}，需要 online 才能派发接续。")

    # 原子消费审批，再把续接置为 running；之后的外部调用无论结果如何都可审计。
    claim_ts = kernel.now()
    claim_by = f"continue:{ct['id']}"
    claimed = conn.execute(
        "UPDATE approvals SET consumed_at=?, consumed_by=? WHERE id=? AND status='approved' AND consumed_at IS NULL",
        (claim_ts, claim_by, ap["id"]),
    )
    if claimed.rowcount != 1:
        raise ValueError(f"审批 {ap['id']} 已被并发消费，不能重复派发接续。")
    if mode == "control":
        argv = acc_control.plan_command(channel, prompt=prompt, resume=resume or None, cwd=cwd)
        cmd_summary = " ".join(_mask_argv(argv, prompt, prompt_sha))
    else:
        cmd_summary = ag["wake_command"]
    conn.execute(
        "UPDATE continuations SET status='running', attempt_id=?, session_id=?, command=?,"
        " started_at=?, failure_reason=NULL, gate=NULL WHERE id=?",
        (attempt_id, sid, cmd_summary[:1000], claim_ts, ct["id"]),
    )
    kernel.log(conn, "continuation.started", "acc", work_id=w["id"], attempt_id=attempt_id,
               agent_id=h["to_agent"],
               payload={"continuation": ct["id"], "handoff": h["id"], "approval": ap["id"],
                        "mode": mode, "session": sid, "resume": resume or None,
                        "command": cmd_summary[:500], "prompt_sha256": prompt_sha})
    conn.commit()

    prompt_file = None
    if mode == "control":
        result = _run_control(channel, prompt=prompt, timeout=timeout, cwd=cwd, resume=resume)
        structured = result.get("result_json")
        stdout = result.get("stdout") or ""
        stderr = result.get("stderr") or ""
        result_session = None
        if structured or stdout or stderr:
            try:
                result_session = acc_control._find_session_id(structured, stdout + "\n" + stderr)
            except Exception:
                result_session = None
        if not result.get("ok") and not result.get("failure_reason"):
            text = stdout + "\n" + stderr
            result["failure_reason"] = acc_control._classify_failure(text) or "agent_error"
        receipt = {
            "kind": "control", "ok": bool(result.get("ok")), "exit_code": result.get("exit_code"),
            "duration_ms": result.get("duration_ms"), "failure_reason": result.get("failure_reason"),
            "detail": (result.get("detail") or "")[:300],
            "resumed": bool(resume), "resume": resume or None, "result_session": result_session,
            "argv": _mask_argv(result.get("argv") or [], prompt, prompt_sha),
            "result_json": kernel._short(json.dumps(structured, ensure_ascii=False), 600) if structured else None,
            "pid": result.get("pid"),
        }
        raw_output = " ".join((stdout + "\n" + stderr).split())
    else:
        env = os.environ.copy()
        fd, prompt_file = tempfile.mkstemp(prefix="acc_continue_", suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(prompt)
        env.update({
            "ACC_CONTINUATION_ID": ct["id"], "ACC_APPROVAL_ID": ap["id"],
            "ACC_HANDOFF_ID": h["id"], "ACC_WORK_ID": w["id"], "ACC_ATTEMPT_ID": attempt_id,
            "ACC_TO_AGENT": h["to_agent"], "ACC_SESSION_ID": sid or "",
            "ACC_SESSION_REF": resume, "ACC_PROMPT_SHA256": prompt_sha,
            "ACC_PROMPT_FILE": prompt_file,
            "ACC_PROMPT": prompt if len(prompt) <= 8000 else "",
        })
        try:
            result = _run_wake_command(ag["wake_command"], env=env, timeout=timeout, cwd=cwd)
        finally:
            if prompt_file:
                try:
                    os.unlink(prompt_file)
                except OSError:
                    pass
        stdout = result.get("stdout") or ""
        stderr = result.get("stderr") or ""
        text = stdout + "\n" + stderr
        if not result.get("ok") and result.get("failure_reason") == "agent_error":
            gate_kind = acc_control._classify_failure(text)
            if gate_kind:
                result["failure_reason"] = gate_kind
        receipt = {
            "kind": "wake_command", "ok": bool(result.get("ok")), "exit_code": result.get("exit_code"),
            "duration_ms": result.get("duration_ms"), "failure_reason": result.get("failure_reason"),
            "detail": (result.get("detail") or "")[:300], "command": ag["wake_command"][:500],
            "prompt_file_delivered": True,
        }
        raw_output = " ".join(text.split())

    ok = bool(result.get("ok"))
    failure_reason = None if ok else (result.get("failure_reason") or "agent_error")
    blocked = bool(failure_reason in BLOCKING_GATES)
    status = "succeeded" if ok else ("blocked" if blocked else "failed")
    output_short = raw_output[:500]
    ended = kernel.now()
    conn.execute(
        "UPDATE continuations SET status=?, gate=?, failure_reason=?, receipt=?, output=?, ended_at=? WHERE id=?",
        (status, failure_reason if blocked else None, failure_reason,
         json.dumps(receipt, ensure_ascii=False), output_short, ended, ct["id"]),
    )
    event_type = "continuation.succeeded" if ok else ("continuation.blocked" if blocked else "continuation.failed")
    kernel.log(conn, event_type, "acc", work_id=w["id"], attempt_id=attempt_id, agent_id=h["to_agent"],
               payload={"continuation": ct["id"], "handoff": h["id"], "approval": ap["id"],
                        "mode": mode, "status": status, "gate": failure_reason if blocked else None,
                        "failure_reason": failure_reason, "receipt": receipt,
                        "output": output_short,
                        "action_required": "manual_bridge" if blocked else None})
    conn.commit()
    return {"outcome": "dispatched", "continuation_id": ct["id"], "handoff": h["id"], "work": w["id"],
            "to_agent": h["to_agent"], "attempt": attempt_id, "session": sid, "approval_id": ap["id"],
            "mode": mode, "status": status, "ok": ok,
            "gate": failure_reason if blocked else None, "failure_reason": failure_reason,
            "action_required": "manual_bridge" if blocked else None,
            "receipt": receipt, "output": output_short}


# ---------------------------------------------------------------- 批量清扫
def sweep_continuations(conn, *, work_id: str | None = None, handoff_id: str | None = None,
                        session_id: str | None = None, timeout: float = DEFAULT_TIMEOUT,
                        cwd: str | None = None) -> dict:
    """批量派发已由用户批准的 takeover.continue 审批（一次清扫，幂等）。"""
    expired = kernel.expire_approvals(conn)
    conn.commit()
    rows = conn.execute(
        "SELECT * FROM approvals WHERE action=? AND status='approved' AND consumed_at IS NULL ORDER BY id",
        (ACTION,),
    ).fetchall()
    result = {"outcome": "swept", "expired_pending": int(expired or 0), "considered": 0,
              "dispatched": 0, "succeeded": 0, "blocked": 0, "failed": 0, "skipped": 0, "details": []}
    for ap in rows:
        try:
            payload = json.loads(ap["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        hid = payload.get("handoff", "")
        if work_id and ap["work_id"] != work_id:
            continue
        if handoff_id and hid != handoff_id:
            continue
        ct = _ct_by_approval(conn, ap["id"])
        result["considered"] += 1
        if ct is None:
            result["skipped"] += 1
            result["details"].append({"outcome": "skipped", "approval_id": ap["id"], "handoff": hid,
                                      "work": ap["work_id"], "to_agent": ap["agent_id"],
                                      "reason": f"审批 {ap['id']} 没有对应的续接计划（请重新 acc continue request）"})
            continue
        try:
            r = dispatch_continuation(conn, ct["id"], timeout=timeout, session_id=session_id, cwd=cwd)
            result["dispatched"] += 1
            result[r["status"]] += 1
            result["details"].append(r)
        except (ValueError, json.JSONDecodeError) as exc:
            conn.rollback()
            result["skipped"] += 1
            result["details"].append({"outcome": "skipped", "continuation": ct["id"],
                                      "approval_id": ap["id"], "handoff": hid,
                                      "work": ap["work_id"], "to_agent": ap["agent_id"],
                                      "reason": str(exc)})
        except Exception as exc:  # 单条数据库/状态异常不拖垮值守循环
            conn.rollback()
            result["skipped"] += 1
            result["details"].append({"outcome": "skipped", "continuation": ct["id"],
                                      "approval_id": ap["id"], "handoff": hid,
                                      "work": ap["work_id"], "to_agent": ap["agent_id"],
                                      "reason": f"{type(exc).__name__}: {exc}"})
    return result


# ---------------------------------------------------------------- CLI
def _print_manual_hint(handoff: str, work: str, agent: str):
    print(f"  人工桥接：acc resume --work {work}；由 {agent} 接手后执行 "
          f"acc handoff ack --id {handoff} --note \"已接手\"")
    print(f"  启用自动接续：为该 Agent 配置 wake 桥（acc agent wake-config --id {agent} --command \"...\"，"
          f"并声明 wake 能力），或对它完成 acc control verify --agent {agent} --live 使 send_message=supported，"
          f"然后重新运行 acc continue request --handoff {handoff}。")


def cmd_continue_plan(args) -> None:
    conn = kernel.connect()
    try:
        h = _row(conn, "handoffs", args.handoff, "Handoff")
        w = _row(conn, "work_items", h["work_id"], "工作项")
        ag = _row(conn, "agents", h["to_agent"], "目标 Agent")
        mode, reason = plan_mode(conn, h, ag)
        prompt = build_prompt(h, w, ag)
        payload = {"handoff": h["id"], "work": w["id"], "to_agent": h["to_agent"],
                   "handoff_status": h["status"], "mode": mode, "gate": reason,
                   "prompt_sha256": _prompt_sha(prompt)}
        if args.format == "json":
            payload["prompt"] = prompt
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        print(f"接续计划预览：handoff={h['id']} work={w['id']} agent={h['to_agent']} "
              f"handoff_status={h['status']} mode={mode}")
        if reason:
            print(f"  阻塞/原因：{reason}")
        print(f"  提示词哈希：{payload['prompt_sha256']}")
        print("  （仅预览，未写库、未创建审批）")
    finally:
        conn.close()


def cmd_continue_request(args) -> None:
    conn = kernel.connect()
    try:
        requested_by = getattr(args, "requested_by", None) or "acc"
        try:
            r = create_continuation(conn, args.handoff, risk=args.risk, ttl_minutes=args.ttl_minutes,
                                    note=args.note, requested_by=requested_by, actor=requested_by,
                                    source="cli", auto=False, session_id=args.session)
        except ValueError as e:
            kernel.die(str(e))
    finally:
        conn.close()
    if args.format == "json":
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    if r["outcome"] == "manual_required":
        print(f"已登记续接计划 {r['continuation_id']}（handoff={r['handoff']}，目标={r['to_agent']}），"
              f"但没有自动派发通道：{r['gate']}。")
        _print_manual_hint(r["handoff"], r["work"], r["to_agent"])
    elif r["outcome"] == "created":
        print(f"已创建续接派发计划 {r['continuation_id']} 与审批 {r['approval_id']}（[pending] {ACTION}，"
              f"mode={r['mode']}）")
        print(f"  work={r['work']}；handoff={r['handoff']}；目标 Agent={r['to_agent']}；"
              f"fingerprint={r['fingerprint']}；过期时间={r['expires_at']}")
        print(f"  用户回复：acc approval ask --id {r['approval_id']} 后由用户明确回复「批准」或「拒绝」，"
              f"再运行 acc approval reply --id {r['approval_id']} --reply <原话> "
              f"--fingerprint {r['fingerprint']}")
        print(f"  批准后派发：acc continue sweep --handoff {r['handoff']}（或 takeover apply --help 查看 "
              f"--continue-approval；已交付且已批准时运行 acc continue sweep）")
    else:
        print(f"续接计划已存在：{r.get('continuation_id', '-')}（handoff={r['handoff']}，"
              f"状态={r.get('status', r.get('reason', ''))}，审批={r.get('approval_id', '-')}）")
        if r.get("reason"):
            print(f"  原因：{r['reason']}")


def cmd_continue_list(args) -> None:
    conn = kernel.connect()
    sql = ("SELECT id, handoff_id, work_id, to_agent, attempt_id, session_id, approval_id,"
           " mode, status, gate, failure_reason, command, created_at, started_at, ended_at"
           " FROM continuations WHERE 1=1")
    params: list = []
    if args.work:
        sql += " AND work_id=?"; params.append(args.work)
    if args.handoff:
        sql += " AND handoff_id=?"; params.append(args.handoff)
    if args.agent:
        sql += " AND to_agent=?"; params.append(args.agent)
    sql += " ORDER BY id"
    try:
        rows = conn.execute(sql, params).fetchall()
        if args.format == "json":
            print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
            return
        if not rows:
            print("没有续接派发记录。")
            return
        kernel.print_table(
            [[r["id"], r["handoff_id"], r["work_id"], r["to_agent"], r["mode"], r["status"],
              r["approval_id"] or "-", r["gate"] or r["failure_reason"] or "-",
              r["attempt_id"] or "-", r["created_at"] or ""] for r in rows],
            ["id", "handoff", "work", "agent", "mode", "status", "approval", "gate/failure",
             "attempt", "created_at"],
        )
    finally:
        conn.close()


def cmd_continue_show(args) -> None:
    conn = kernel.connect()
    try:
        try:
            ct = _row(conn, "continuations", args.id, "续接计划")
        except ValueError as e:
            kernel.die(str(e))
        if args.format == "json":
            print(json.dumps(dict(ct), ensure_ascii=False, indent=2))
            return
        print(f"续接计划 {ct['id']}：handoff={ct['handoff_id']} work={ct['work_id']} "
              f"agent={ct['to_agent']} mode={ct['mode']} status={ct['status']}")
        print(f"  approval={ct['approval_id'] or '-'} attempt={ct['attempt_id'] or '-'} "
              f"session={ct['session_id'] or '-'}")
        if ct["gate"]:
            print(f"  gate: {ct['gate']}")
        if ct["failure_reason"]:
            print(f"  failure_reason: {ct['failure_reason']}")
        if ct["command"]:
            print(f"  command: {ct['command']}")
        if ct["output"]:
            print(f"  output: {ct['output']}")
        if ct["receipt"]:
            print(f"  receipt: {ct['receipt']}")
        if ct["status"] in ("manual", "blocked"):
            _print_manual_hint(ct["handoff_id"], ct["work_id"], ct["to_agent"])
        if args.prompt:
            print("--- prompt ---")
            print(ct["prompt"] or "")
    finally:
        conn.close()


def cmd_continue_sweep(args) -> None:
    conn = kernel.connect()
    try:
        r = sweep_continuations(conn, work_id=args.work, handoff_id=args.handoff,
                                session_id=args.session, timeout=args.timeout, cwd=args.cwd)
        if args.format == "json":
            print(json.dumps(r, ensure_ascii=False, indent=2))
            return
        print(f"续接派发清扫完成：检查已批准审批 {r['considered']} 个，派发 {r['dispatched']} 个"
              f"（成功 {r['succeeded']}，门禁阻塞 {r['blocked']}，失败 {r['failed']}），"
              f"跳过 {r['skipped']} 个；顺带过期 pending 审批 {r['expired_pending']} 个。")
        for d in r["details"]:
            if d["outcome"] == "dispatched":
                extra = f"gate={d['gate']}" if d.get("gate") else f"failure={d.get('failure_reason') or '-'}"
                print(f"  [{d['status']}] {d['continuation_id']} → {d['to_agent']} / {d['attempt']}"
                      f"（{d['mode']}，{extra}）")
                if d.get("action_required") == "manual_bridge":
                    print(f"    需要人工桥接：{d.get('output') or d.get('failure_reason')}")
            else:
                print(f"  [skipped] {d.get('continuation') or '-'} / {d.get('approval_id')}："
                      f"{d.get('reason')}")
    finally:
        conn.close()


def add_parser(sub) -> None:
    pc = sub.add_parser(
        "continue",
        help="接管后的接续派发（v1.6）：已批准的交接包续发到目标 Agent 并回写回执",
    ).add_subparsers(dest="sub", required=True)

    x = pc.add_parser("plan", help="预览交接包的接续模式与提示词哈希（不写库、不建审批）")
    x.add_argument("--handoff", required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_continue_plan)

    x = pc.add_parser("request", help="创建接续派发计划；可自动派发时同时创建 pending 审批")
    x.add_argument("--handoff", required=True)
    x.add_argument("--risk", default="medium", choices=list(RISK_LEVELS))
    x.add_argument("--ttl-minutes", type=int, default=DEFAULT_TTL_MINUTES)
    x.add_argument("--note", default="")
    x.add_argument("--session", default=None, help="指定接手 Session（默认取交付后的 Attempt Session）")
    x.add_argument("--requested-by", default="acc", help="审批申请方（默认 acc；独立 API Agent 传入自身 agent_id）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_continue_request)

    x = pc.add_parser("list", help="列出接续派发计划与状态")
    x.add_argument("--work", default=None); x.add_argument("--handoff", default=None)
    x.add_argument("--agent", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_continue_list)

    x = pc.add_parser("show", help="查看单条续接计划详情（含提示词与回执）")
    x.add_argument("--id", required=True)
    x.add_argument("--prompt", action="store_true", help="同时打印完整接续提示词")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_continue_show)

    x = pc.add_parser("sweep", help="批量派发已由用户批准的 takeover.continue（幂等；不替用户批准）")
    x.add_argument("--work", default=None); x.add_argument("--handoff", default=None)
    x.add_argument("--session", default=None)
    x.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    x.add_argument("--cwd", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_continue_sweep)