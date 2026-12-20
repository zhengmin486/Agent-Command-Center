#!/usr/bin/env python3
"""ACC v0.7 受控测试执行器（Test Harness Worker）——不是原生商业 Agent，也不调用任何 LLM。

用途：为议题 #2 的端到端“A 部分完成 → Agent 失效 → ACC 保存状态/产物 → B 续接 → 独立验收”
提供可控、可重复的真实子进程。它通过 ACC CLI 记录进度/产物/心跳，读写真实工作区文件。
- role a：实现 text_tools.py 的 slugify，登记进度与产物，然后假装继续工作（阻塞等待被杀）。
- role b：读取 .acc/resume.md（交接入口）与 handoff，确认 slugify 已存在且正确（不重写），
  只补 word_count，登记产物并 complete。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ACC_PY = Path(__file__).resolve().with_name("acc.py")

SLUGIFY_CODE = '''"""ACC v0.7 continuity demo: tiny text tools (deterministic, stdlib only)."""


def slugify(text):
    """Lowercase ASCII-ish slug: non-alnum -> space, collapse to hyphen."""
    out = []
    for ch in str(text).lower():
        out.append(ch if ch.isalnum() else " ")
    return "-".join("".join(out).split())
'''

WORD_COUNT_CODE = '''

def word_count(text):
    """Count whitespace-separated words."""
    return len(str(text).split())
'''


def run_acc(db: str, *args: str, check=True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["ACC_DB"] = db
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, str(ACC_PY), *args]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(
            f"acc {' '.join(args)} failed rc={p.returncode}\nSTDOUT:\n{p.stdout}\nSTDERR:\n{p.stderr}"
        )
    return p


def append_log(workdir: Path, line: str) -> None:
    with (workdir / "worklog.txt").open("a", encoding="utf-8", newline="\n") as f:
        f.write(line.rstrip("\n") + "\n")


def role_a(args):
    workdir = Path(args.work_dir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / "text_tools.py"
    if target.exists() and "def slugify" in target.read_text(encoding="utf-8"):
        raise RuntimeError("role a expects a fresh workspace without slugify")
    target.write_text(SLUGIFY_CODE, encoding="utf-8", newline="\n")
    append_log(workdir, "A: implemented slugify in text_tools.py")
    run_acc(args.db,
            "attempt", "progress", "--attempt", args.attempt, "--fence", str(args.fence),
            "--done", "已实现 slugify 于 text_tools.py（基础用例人工核对）",
            "--next", "实现 word_count 并运行 verify_text_tools.py")
    run_acc(args.db,
            "attempt", "artifact", "--attempt", args.attempt, "--fence", str(args.fence),
            "--kind", "file", "--locator", str(target),
            "--desc", "A 部分成果：text_tools.py 仅含 slugify（待 B 补全 word_count）")
    ready = Path(args.ready_file).resolve() if args.ready_file else workdir / ".worker_a_ready"
    ready.write_text(json.dumps({"pid": os.getpid(), "attempt": args.attempt, "fence": args.fence}), encoding="utf-8")
    # 模拟 Agent 正在继续工作：进程保持存活，直到被测试 harness 终止（不依赖 ACC Core/Node 重启）。
    deadline = time.time() + float(args.hang_seconds)
    while time.time() < deadline:
        time.sleep(0.2)
    # 如果一直没有被杀，则自行失败（不应发生在演示中）
    sys.stderr.write("worker A hang window elapsed without termination\n")
    return 3


def role_b(args):
    workdir = Path(args.work_dir).resolve()
    target = workdir / "text_tools.py"
    resume_path = Path(args.resume).resolve()
    resume_text = resume_path.read_text(encoding="utf-8")
    for needle in ("word_count", "不要重写", "slugify"):
        if needle not in resume_text:
            raise RuntimeError(f"resume 中缺少接手所需信息：{needle}")
    run_acc(args.db,
            "handoff", "ack", "--id", args.handoff, "--attempt", args.attempt, "--fence", str(args.fence),
            "--note", "已读取 .acc/resume.md 与交接包：确认 slugify 已完成且不重做，将只补 word_count")
    run_acc(args.db,
            "attempt", "progress", "--attempt", args.attempt, "--fence", str(args.fence),
            "--note", "B 已读取交接入口（.acc/resume.md），按 do_not_redo 跳过 slugify 重写",
            "--done", "核对 slugify 已存在且实现有效（只读检查，未改写）",
            "--next", "在 text_tools.py 追加 word_count，登记最终产物")
    if not target.exists():
        raise RuntimeError("text_tools.py 不存在；拒绝在缺失 A 成果时从头重做（应报告未知并追问）")
    before = target.read_text(encoding="utf-8")
    if "def slugify" not in before:
        raise RuntimeError("text_tools.py 缺少已有 slugify；拒绝重做，交给人工/追问")
    # 只读核对已有 slugify 行为
    ns = {}
    exec(compile(before, str(target), "exec"), ns)
    if ns.get("slugify") is None or ns["slugify"]("Hello, ACC World!") != "hello-acc-world":
        raise RuntimeError("已有 slugify 不符合预期；不擅自重写，交给追问/人工")
    if "def word_count" not in before:
        after = before.rstrip("\n") + "\n" + WORD_COUNT_CODE.lstrip("\n")
        target.write_text(after, encoding="utf-8", newline="\n")
    append_log(workdir, "B: checked existing slugify (not rewritten)")
    append_log(workdir, "B: appended word_count in text_tools.py")
    run_acc(args.db,
            "attempt", "artifact", "--attempt", args.attempt, "--fence", str(args.fence),
            "--kind", "file", "--locator", str(target),
            "--desc", "B 最终成果：保留 A 的 slugify 并追加 word_count")
    # 轻量自检（独立验收仍由外部 reviewer 运行 verify_text_tools.py）
    ns2 = {}
    exec(compile(target.read_text(encoding="utf-8"), str(target), "exec"), ns2)
    if ns2["word_count"]("hello ACC world") != 3:
        raise RuntimeError("word_count self-check failed")
    run_acc(args.db,
            "attempt", "complete", "--attempt", args.attempt, "--fence", str(args.fence),
            "--summary", "已基于交接包保留 slugify 并补全 word_count，等待独立验收")
    print(json.dumps({"worker": "b", "attempt": args.attempt, "workdir": str(workdir),
                      "slugify_preserved": "def slugify" in before,
                      "word_count_added": "def word_count" not in before}, ensure_ascii=False))
    return 0


def main():
    p = argparse.ArgumentParser(description="ACC v0.7 controlled test harness worker")
    p.add_argument("--db", required=True)
    p.add_argument("--work-dir", required=True)
    p.add_argument("--attempt", required=True)
    p.add_argument("--fence", type=int, required=True)
    p.add_argument("--role", required=True, choices=["a", "b"])
    p.add_argument("--ready-file", default="")
    p.add_argument("--hang-seconds", type=float, default=300.0)
    p.add_argument("--handoff", default="")
    p.add_argument("--resume", default="")
    args = p.parse_args()
    if args.role == "a":
        sys.exit(role_a(args) or 0)
    if not args.handoff or not args.resume:
        p.error("role b requires --handoff and --resume")
    sys.exit(role_b(args) or 0)


if __name__ == "__main__":
    main()