#!/usr/bin/env python3
"""ACC v0.7 端到端失效接续演示（议题 #2 P0）。

严格区分：
- 受控测试执行器（acc_worker.py）：非原生商业 Agent，不调用 LLM；用于可控、可重复地验证 ACC 连续性内核。
- 本演示真实执行：A 子进程写文件/登记进度产物 → 被 harness 终止 → monitor 以 PID 探针识别 process_exit
  → ACC 生成含约束/决策/快照/不要重复做的交接包 → B 子进程读取 .acc/resume.md 续接 → 独立 reviewer 运行
  verify_text_tools.py 并核验产物 → work accept；记录人工介入、接续耗时、追问与重复劳动检查。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACC_PY = HERE / "acc.py"
WORKER_PY = HERE / "acc_worker.py"

VERIFY_SCRIPT = '''"""Independent acceptance script for ACC v0.7 continuity demo (stdlib only)."""
from text_tools import slugify, word_count

assert slugify("Hello, ACC World!") == "hello-acc-world"
assert slugify("  A  B ") == "a-b"
assert slugify("Python 3.13") == "python-3-13"
assert word_count("hello ACC world") == 3
assert word_count("  a   b ") == 2
assert word_count("") == 0
print("VERIFY_OK slugify=3/3 word_count=3/3")
'''


def run_acc(db: Path, *args: str, check=True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["ACC_DB"] = str(db)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run([sys.executable, str(ACC_PY), *args], env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=90)
    if check and p.returncode != 0:
        raise RuntimeError(f"acc {' '.join(args)} failed rc={p.returncode}\nSTDOUT:\n{p.stdout}\nSTDERR:\n{p.stderr}")
    return p


def wait_for_file(path: Path, proc, timeout=25.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return
        rc = proc.poll()
        if rc is not None:
            out, err = proc.communicate(timeout=5)
            raise RuntimeError(f"worker exited early rc={rc}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
        time.sleep(0.1)
    raise RuntimeError(f"等待文件超时：{path}")


def _query_one(db: Path, sql: str, args=()):
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, args).fetchone()
    finally:
        conn.close()


def run_demo(root: Path, report_path: Path | None = None) -> dict:
    root = root.resolve()
    if root.exists() and any(root.iterdir()):
        raise RuntimeError(f"演示目录必须为空或不存在：{root}")
    root.mkdir(parents=True, exist_ok=True)
    db = root / "acc.db"
    workdir = root / "workspace"
    workdir.mkdir()
    env = os.environ.copy()
    env["ACC_DB"] = str(db)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    (workdir / "verify_text_tools.py").write_text(VERIFY_SCRIPT, encoding="utf-8", newline="\n")
    run_acc(db, "init")
    run_acc(db, "node", "register", "--id", "demo-host", "--name", "受控演示主机",
            "--platform", sys.platform, "--capabilities", "none")
    run_acc(db, "node", "heartbeat", "--id", "demo-host", "--status", "online", "--actor", "acc")
    run_acc(db, "agent", "add", "--id", "doubao", "--name", "独立验收人（演示）", "--role", "reviewer",
            "--formats", "manual", "--note", "只做独立验收，不参与实现")
    run_acc(db, "agent", "add", "--id", "worker-a", "--name", "受控测试执行器 A",
            "--product", "ACC Test Harness (acc_worker.py, non-vendor)", "--role", "executor",
            "--formats", "manual", "--node", "demo-host", "--managed-by", "user",
            "--note", "非原生商业 Agent；不调用 LLM；用于可控失效接续验证")
    run_acc(db, "agent", "add", "--id", "worker-b", "--name", "受控测试执行器 B",
            "--product", "ACC Test Harness (acc_worker.py, non-vendor)", "--role", "executor",
            "--formats", "manual", "--node", "demo-host", "--managed-by", "user",
            "--note", "非原生商业 Agent；不调用 LLM；用于可控接续验证")

    p = run_acc(db, "work", "create",
                "--title", "文本工具 slugify 与 word_count（受控接续演示）",
                "--goal", "在 text_tools.py 实现 slugify 与 word_count，不安装第三方依赖",
                "--acceptance", "verify_text_tools.py 全部断言通过；text_tools.py 中 slugify 实现只保留一份且由 B 续接时未重写",
                "--reviewer", "doubao")
    m = re.search(r"已创建 (W-\d+)", p.stdout)
    if not m:
        raise RuntimeError(f"无法解析 work id: {p.stdout}")
    wid = m.group(1)

    run_acc(db, "session", "register", "--agent", "worker-a", "--title", "A 受控会话",
            "--managed-by", "user", "--ref", "harness-a")
    p = run_acc(db, "attempt", "start", "--work", wid, "--session", "S-1", "--note", "受控执行器 A 开始实现 slugify")
    m = re.search(r"已开始 (A-\d+)", p.stdout)
    if not m:
        raise RuntimeError(f"无法解析 attempt id: {p.stdout}")
    a1 = m.group(1)
    ready_file = root / "worker_a_ready.json"
    wlog = (root / "worker-a.log").open("w", encoding="utf-8")
    proc_a = subprocess.Popen(
        [sys.executable, str(WORKER_PY), "--db", str(db), "--work-dir", str(workdir),
         "--attempt", a1, "--fence", "1", "--role", "a", "--ready-file", str(ready_file),
         "--hang-seconds", "300"],
        cwd=str(workdir), env=env, stdout=wlog, stderr=subprocess.STDOUT,
    )
    try:
        wait_for_file(ready_file, proc_a)
        run_acc(db, "attempt", "watch", "--attempt", a1, "--fence", "1",
                "--pid", str(proc_a.pid), "--heartbeat-timeout", "30")
        run_acc(db, "adapter", "declare", "--agent", "worker-a", "--layer", "session_control",
                "--capability", "start", "--state", "supported",
                "--evidence", f"受控测试适配器 acc_worker.py：ACC 拉起子进程 pid={proc_a.pid} 并实际登记 attempt.progress/artifact（非商业原生 Agent）",
                "--verified-by", "demo_v07")
        # 人为制造 Agent 失效：终止的是 Agent 执行进程，不是 ACC Core/Node。
        proc_a.kill()
        proc_a.wait(timeout=15)
    finally:
        if proc_a.poll() is None:
            proc_a.kill()
        wlog.close()

    p = run_acc(db, "attempt", "monitor", "--work", wid, "--heartbeat-timeout", "30", "--format", "json")
    mon = json.loads(p.stdout)
    if not mon.get("detected") or mon["detected"][0]["reason"] != "process_exit":
        raise RuntimeError(f"monitor 未识别 Agent 进程退出：{p.stdout}")
    p = run_acc(db, "attempt", "diagnose", "--work", wid, "--format", "json")
    diag = json.loads(p.stdout)
    if diag["category"] != "agent_process" or not diag["is_agent_failure"]:
        raise RuntimeError(f"diagnose 分类错误：{diag}")
    run_acc(db, "route", "--work", wid)

    p = run_acc(db, "handoff", "prepare", "--work", wid, "--from-attempt", a1, "--to-agent", "worker-b",
                "--entry-commit", "workspace-no-git",
                "--next-action", "在保留已有 slugify 的前提下补全 word_count，然后运行 verify_text_tools.py",
                "--verify-cmd", "python verify_text_tools.py",
                "--do-not-redo", "不要重写或删除 text_tools.py 中已有的 slugify 实现",
                "--constraint", "只使用 Python 标准库；不安装第三方依赖",
                "--constraint", "只修改 text_tools.py，不改变验收脚本 verify_text_tools.py",
                "--decision", "slugify 采用小写化 + 非字母数字转空格 + 连字符连接",
                "--unknown", "verify_text_tools.py 尚未由独立验收人运行",
                "--next", "只读核对已有 slugify 有效（禁止重写）",
                "--next", "在 text_tools.py 追加 word_count",
                "--snapshot-path", str(workdir))
    m = re.search(r"已生成交接包 (H-\d+)", p.stdout)
    if not m:
        raise RuntimeError(f"无法解析 handoff id: {p.stdout}")
    hid = m.group(1)
    handoff_warning = "handoff.receive 能力为 unknown" in p.stdout
    run_acc(db, "resume", "--work", wid, "--write", str(workdir))
    resume_file = workdir / ".acc" / "resume.md"
    if not resume_file.exists():
        raise RuntimeError("resume.md 未生成")

    run_acc(db, "session", "register", "--agent", "worker-b", "--title", "B 受控接手会话",
            "--managed-by", "user", "--ref", "harness-b")
    p = run_acc(db, "attempt", "start", "--work", wid, "--session", "S-2", "--note", "受控执行器 B 基于交接包续接")
    m = re.search(r"已开始 (A-\d+)", p.stdout)
    if not m:
        raise RuntimeError(f"无法解析 attempt B id: {p.stdout}")
    a2 = m.group(1)
    run_acc(db, "handoff", "deliver", "--id", hid, "--to-attempt", a2)
    proc_b = subprocess.run(
        [sys.executable, str(WORKER_PY), "--db", str(db), "--work-dir", str(workdir),
         "--attempt", a2, "--fence", "2", "--role", "b", "--handoff", hid,
         "--resume", str(resume_file)],
        cwd=str(workdir), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
    )
    if proc_b.returncode != 0:
        raise RuntimeError(f"worker B failed rc={proc_b.returncode}\nSTDOUT:\n{proc_b.stdout}\nSTDERR:\n{proc_b.stderr}")
    worker_b_out = proc_b.stdout.strip()
    run_acc(db, "adapter", "declare", "--agent", "worker-b", "--layer", "session_control",
            "--capability", "start", "--state", "supported",
            "--evidence", "受控测试适配器 acc_worker.py：作为独立子进程运行并调用 ACC CLI 完成 handoff ack/progress/artifact/complete（非商业原生 Agent）",
            "--verified-by", "demo_v07")
    run_acc(db, "adapter", "declare", "--agent", "worker-b", "--layer", "handoff",
            "--capability", "receive", "--state", "supported",
            "--evidence", f"worker B 实际读取 .acc/resume.md（{resume_file.stat().st_size} 字节）与 H-1 并 ack；输出：{worker_b_out[:200]}",
            "--verified-by", "demo_v07")
    run_acc(db, "adapter", "declare", "--agent", "worker-b", "--layer", "handoff",
            "--capability", "continue", "--state", "supported",
            "--evidence", "worker B 只读核对已有 slugify 后仅追加 word_count，完成 Attempt A-2（worklog 可复核）",
            "--verified-by", "demo_v07")

    # 独立验收：reviewer 自己运行验收命令，不受 worker 自述影响
    vp = subprocess.run([sys.executable, "verify_text_tools.py"], cwd=str(workdir), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=30)
    verify_output = (vp.stdout or "") + (vp.stderr or "")
    if vp.returncode != 0:
        raise RuntimeError(f"verify_text_tools.py failed rc={vp.returncode}\n{verify_output}")
    (workdir / "verify_output.txt").write_text(verify_output, encoding="utf-8")
    p = run_acc(db, "snapshot", "--work", wid, "--path", str(workdir),
                "--note", f"独立验收：verify_text_tools.py rc=0；{verify_output.strip()}")
    art_final = _query_one(
        db, "SELECT id FROM artifacts WHERE work_id=? AND attempt_id=? AND kind='file' ORDER BY id DESC LIMIT 1",
        (wid, a2),
    )
    if not art_final:
        raise RuntimeError("找不到 worker B 登记的 file 产物")
    run_acc(db, "artifact", "verify", "--id", art_final["id"], "--by", "doubao", "--status", "verified",
            "--note", f"独立运行 verify_text_tools.py rc=0：{verify_output.strip()}")
    m = re.search(r"已记录工作区快照 (ART-\d+)", p.stdout)
    if m:
        run_acc(db, "artifact", "verify", "--id", m.group(1), "--by", "doubao", "--status", "verified",
                "--note", "最终工作区快照与 verify_text_tools.py 通过结果一致")
    run_acc(db, "work", "accept", "--work", wid, "--agent", "doubao",
            "--note", "独立验收通过：verify_text_tools.py rc=0；slugify 未被重写，word_count 由 B 补全")
    run_acc(db, "adapter", "declare", "--agent", "doubao", "--layer", "handoff",
            "--capability", "verify_handoff", "--state", "supported",
            "--evidence", "独立验收人运行 verify_text_tools.py rc=0、核验产物并成功 work accept（标记 handoff verified）",
            "--verified-by", "demo_v07")

    final_text = (workdir / "text_tools.py").read_text(encoding="utf-8")
    worklog = (workdir / "worklog.txt").read_text(encoding="utf-8").splitlines()
    duplicate_avoided = (
        final_text.count("def slugify") == 1
        and final_text.count("def word_count") == 1
        and any("A: implemented slugify" in x for x in worklog)
        and any("B: checked existing slugify (not rewritten)" in x for x in worklog)
        and any("B: appended word_count" in x for x in worklog)
    )
    if not duplicate_avoided:
        raise RuntimeError(f"重复劳动检查失败：worklog={worklog}")

    rep = json.loads(run_acc(db, "continuity", "report", "--work", wid, "--format", "json").stdout)
    matrix = json.loads(run_acc(db, "adapter", "matrix", "--format", "json").stdout)
    handoff = json.loads(run_acc(db, "handoff", "show", "--id", hid, "--format", "json").stdout)
    if rep["result"] != "accepted" or not rep["handoff_verified"]:
        raise RuntimeError(f"连续性报告未通过：{rep}")
    if rep["manual_interventions_after_failure"] != 0 or rep["handoff_questions"] != 0:
        raise RuntimeError(f"人工介入/追问指标异常：{rep}")

    summary = {
        "version": "0.7",
        "demo_root": str(root),
        "db": str(db),
        "workspace": str(workdir),
        "work_id": wid,
        "attempt_failed": a1,
        "attempt_takeover": a2,
        "handoff_id": hid,
        "handoff_warning_before_capability_declared": handoff_warning,
        "worker_a_pid": proc_a.pid,
        "worker_b_output": worker_b_out,
        "verify_output": verify_output.strip(),
        "duplicate_work_avoided": duplicate_avoided,
        "worklog": worklog,
        "continuity_report": rep,
        "handoff_payload_summary": {
            "constraints": handoff.get("constraints"),
            "decisions": handoff.get("decisions"),
            "do_not_redo": handoff.get("do_not_redo"),
            "facts": len(handoff.get("facts", [])),
            "next_action": handoff.get("next_action"),
        },
        "matrix": matrix,
        "final_files": {
            "text_tools.py": final_text,
            "worklog.txt": "\n".join(worklog),
            "verify_output.txt": verify_output.strip(),
        },
        "manual_baseline": "未采集真人对照样本；本演示只记录自动化流程的人工介入=0（不含运行本演示命令本身）",
    }
    if report_path:
        report_path = report_path.resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_report(report_path, summary)
        (report_path.with_suffix(".json")).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def write_report(path: Path, s: dict):
    rep = s["continuity_report"]
    timings = rep["timings_s"]
    lines = [
        "# ACC v0.7 端到端失效接续实测报告",
        "",
        "> 受控测试执行器（acc_worker.py，非原生商业 Agent、零 LLM）验证 ACC 连续性内核；不冒充 Claude Code/Codex/WorkBuddy 原生 Session 接入。",
        "",
        "## 结果",
        "",
        f"- 工作项：{s['work_id']}（最终状态：{rep['work_status']}；result={rep['result']}）",
        f"- 失效 Attempt：{s['attempt_failed']}（process_exit，由 acc attempt monitor 通过 Agent 子进程 PID 退出检测，不是重启 Core/Node）",
        f"- 接手 Attempt：{s['attempt_takeover']}；交接包：{s['handoff_id']}（verified={rep['handoff_verified']}）",
        f"- 独立验收：doubao 运行 `python verify_text_tools.py` → `{s['verify_output']}`，核验产物 {len(rep['artifacts_verified'])} 个，work accept 成功",
        f"- 重复劳动检查：通过（slugify/word_count 各一份；B 只读核对 slugify 后仅追加 word_count；duplicate_work_avoided={s['duplicate_work_avoided']}）",
        f"- 交接包在声明能力前提示目标 handoff.receive=unknown：{s['handoff_warning_before_capability_declared']}（不把脚本驱动包装成自动接续）",
        "",
        "## 验收指标记录",
        "",
        "| 指标 | 实测 |",
        "| --- | --- |",
        f"| 自动化步骤 | init/register/agent/attempt/watch/kill/monitor/diagnose/route/handoff prepare+deliver+ack/resume/worker B/verify/accept，共约 20 条 ACC CLI 步骤（见脚本 demo_v07.py） |",
        f"| 失败后人工介入次数 | {rep['manual_interventions_after_failure']}（全程由演示脚本与 Agent 记录驱动；未计入运行演示命令本身） |",
        f"| 交接追问次数 | {rep['handoff_questions']} |",
        f"| 失效识别来源/延迟 | {rep['failure']['failure_source']}；{rep['failure']['detect_delay_s']} s |",
        f"| 失效→交接包生成 | {timings['failure_to_handoff_prepare']} s |",
        f"| 失效→B 接手 Attempt 开始 | {timings['failure_to_resume']} s |",
        f"| 交接包生成→投递 | {timings['handoff_delivery']} s |",
        f"| 失效→最终验收 | {timings['total_failure_to_accept']} s |",
        f"| 重复劳动 | 0（工作日志见下；slugify 仅实现一次） |",
        f"| 最终结果 | {rep['result']}；已核验产物：{', '.join(a['id'] for a in rep['artifacts_verified'])} |",
        f"| 人工对照样本 | {s['manual_baseline']} |",
        "",
        "## 交接包关键字段（由 ACC 保存，不靠用户复制上下文）",
        "",
        f"- next_action：{s['handoff_payload_summary']['next_action']}",
        f"- constraints：{s['handoff_payload_summary']['constraints']}",
        f"- decisions：{s['handoff_payload_summary']['decisions']}",
        f"- do_not_redo：{s['handoff_payload_summary']['do_not_redo']}",
        f"- facts 数量：{s['handoff_payload_summary']['facts']}（含接管前工作区 snapshot 与 A 登记的 file 产物，均为 registered 而非自动宣称 verified）",
        "",
        "## 工作日志（去重证据）",
        "",
        "```text",
        *s["worklog"],
        "```",
        "",
        "## 最终 text_tools.py",
        "",
        "```python",
        s["final_files"]["text_tools.py"].rstrip(),
        "```",
        "",
        "## 诚实边界",
        "",
        "- 这不是原生商业 Agent Session 控制：Claude Code/Codex/WorkBuddy 等未在本次演示中被声明为 supported；真实 native probe 见 docs/ADAPTER_MATRIX.md。",
        "- 演示脚本直接 kill 了 worker A 子进程；没有测试“Agent 自报额度耗尽/Session 被回收”等真实商业客户端行为。",
        "- 人工交接对照样本尚未采集真人计时数据；不能据此声称比人工快多少倍。",
        "",
        "## 复现",
        "",
        "```bash",
        f"python prototype/demo_v07.py --root <新的空目录> --report <报告.md>",
        "```",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main():
    ap = argparse.ArgumentParser(description="ACC v0.7 controlled continuity demo")
    ap.add_argument("--root", default=None, help="演示工作目录（必须为空或不存在；缺省用临时目录）")
    ap.add_argument("--report", default=None, help="输出 Markdown 实测报告路径")
    args = ap.parse_args()
    root = Path(args.root) if args.root else Path(tempfile.mkdtemp(prefix="acc-v07-demo-"))
    try:
        summary = run_demo(root, Path(args.report) if args.report else None)
    except Exception as e:
        print(f"DEMO_FAILED: {e}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({
        "ok": True, "root": summary["demo_root"], "work_id": summary["work_id"],
        "handoff": summary["handoff_id"], "result": summary["continuity_report"]["result"],
        "timings_s": summary["continuity_report"]["timings_s"],
        "manual_interventions_after_failure": summary["continuity_report"]["manual_interventions_after_failure"],
        "handoff_questions": summary["continuity_report"]["handoff_questions"],
        "duplicate_work_avoided": summary["duplicate_work_avoided"],
        "verify": summary["verify_output"],
        "artifacts_verified": [a["id"] for a in summary["continuity_report"]["artifacts_verified"]],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()