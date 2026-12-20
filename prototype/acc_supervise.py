#!/usr/bin/env python3
"""ACC v0.6 通用进程守护薄壳（跨平台，Python 标准库）。

用途：在没有 systemd / Windows 服务权限的沙箱里，让 `acc core serve` 或
`acc node agent` 挂了自动拉起（指数退避，上限 30 秒），并把 stdout/stderr
追加到日志文件。生产环境（有 root/管理员权限）建议用 systemd unit、
Windows 任务计划程序或 NSSM 托管；本脚本也可直接作为 PID 1 的替代薄壳。

示例：
    python prototype/acc_supervise.py --name acc-core --log-dir ~/.acc/logs -- \
        python prototype/acc.py core serve --host 127.0.0.1 --port 8787 --tls-dir ~/.acc/core/tls
    python prototype/acc_supervise.py --name acc-node --log-dir ~/.acc/logs -- \
        python prototype/acc.py node agent --state-dir ~/.acc/node --workdir prototype/.acc-node-out

停止：Ctrl+C 或向 supervisor 进程发 SIGTERM；子进程会被一并终止。
退出码 2 视为致命错误（例如证书被 Core 撤销），不再拉起。
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None):
    p = argparse.ArgumentParser(description="ACC 通用进程守护薄壳（跨平台）")
    p.add_argument("--name", required=True, help="服务名（用于日志与 pid 文件名）")
    p.add_argument("--log-dir", default="~/.acc/logs")
    p.add_argument("--restart-delay", type=float, default=2.0)
    p.add_argument("--max-restart-delay", type=float, default=30.0)
    p.add_argument("--fatal-exit-code", type=int, default=2, help="子进程以此退出码结束时不再重启（默认 2）")
    p.add_argument("--cwd", default=None)
    p.add_argument("cmd", nargs=argparse.REMAINDER, help="-- 后接要守护的完整命令")
    args = p.parse_args(argv)
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        p.error("缺少要守护的命令（放在 -- 之后）")

    log_dir = Path(os.path.expanduser(args.log_dir)).resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{args.name}.log"
    sup_pid_file = log_dir / f"{args.name}-supervisor.pid"
    child_pid_file = log_dir / f"{args.name}.pid"

    stop = {"flag": False}

    def _on_signal(signum, frame):
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass

    def log(line: str):
        with log_file.open("a", encoding="utf-8") as f:
            f.write(f"{_ts()} [supervise:{args.name}] {line}\n")

    sup_pid_file.write_text(str(os.getpid()), encoding="utf-8")
    log(f"started supervisor pid={os.getpid()} cmd={' '.join(cmd)}")
    delay = float(args.restart_delay)
    child = None
    try:
        while not stop["flag"]:
            started = time.time()
            with log_file.open("a", encoding="utf-8") as lf:
                child = subprocess.Popen(cmd, cwd=args.cwd, stdout=lf, stderr=subprocess.STDOUT)
            child_pid_file.write_text(str(child.pid), encoding="utf-8")
            log(f"child started pid={child.pid}")
            rc = child.wait()
            ran = time.time() - started
            if stop["flag"]:
                log(f"stopping; child rc={rc}")
                break
            log(f"child exited rc={rc} after {ran:.1f}s")
            if rc == args.fatal_exit_code:
                log(f"fatal exit code {rc}; not restarting")
                break
            if ran > 30:
                delay = float(args.restart_delay)
            time.sleep(min(delay, args.max_restart_delay))
            delay = min(delay * 2, float(args.max_restart_delay))
    finally:
        if child is not None and child.poll() is None:
            try:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
            except Exception:
                pass
        try:
            if child_pid_file.exists() and child_pid_file.read_text(encoding="utf-8").strip() == str(child.pid if child else ""):
                child_pid_file.unlink()
        except Exception:
            pass
        try:
            if sup_pid_file.exists() and sup_pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                sup_pid_file.unlink()
        except Exception:
            pass
        log("supervisor stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())