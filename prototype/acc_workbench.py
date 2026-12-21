#!/usr/bin/env python3
"""ACC 一键工作台（v1.9）：单实例守护进程 + 本地只读工作台 + 自动打开浏览器 + 登录自启。

- `acc workbench`：守护进程启动 `acc board serve` 子进程，就绪后打开浏览器；子进程异常退出自动重启。
- `acc workbench status|stop`：查看/停止当前工作台实例。
- `acc workbench autostart enable|disable|status`：Windows 写 HKCU Run（值名 ACCWorkbench），
  POSIX 写 ~/.config/autostart/acc-workbench.desktop；登录时静默补齐后台工作台（不自动打开浏览器）。
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import acc as kernel

WB_REG_VALUE = "ACCWorkbench"
WB_REG_DEFAULT = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _acc_py() -> Path:
    return Path(kernel.__file__).resolve()


def _repo_root() -> Path:
    return _acc_py().parent.parent


def _base_dir() -> Path:
    raw = os.environ.get("ACC_WORKBENCH_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path(os.path.expanduser("~")) / ".acc" / "workbench"


def _state_path() -> Path:
    return _base_dir() / "state.json"


def _lock_path() -> Path:
    return _base_dir() / "workbench.lock"


def _log_path() -> Path:
    raw = os.environ.get("ACC_WORKBENCH_LOG")
    if raw:
        return Path(raw).expanduser()
    return Path(os.path.expanduser("~")) / ".acc" / "logs" / "workbench.log"


def _read_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            k32.GetExitCodeProcess.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _test_host(host: str) -> str:
    if host in ("0.0.0.0", ""):
        return "127.0.0.1"
    if host == "::":
        return "::1"
    if host.lower() == "localhost":
        return "127.0.0.1"
    return host


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def _url(host: str, port: int) -> str:
    h = _test_host(host)
    if ":" in h and not h.startswith("["):
        h = f"[{h}]"
    return f"http://{h}:{port}/"


def _health(host: str, port: int) -> bool:
    conn = http.client.HTTPConnection(_test_host(host), int(port), timeout=1.0)
    try:
        conn.request("GET", "/api/board")
        resp = conn.getresponse()
        resp.read(64)
        return resp.status == 200
    except Exception:
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _acquire_lock() -> bool:
    _base_dir().mkdir(parents=True, exist_ok=True)
    lp = _lock_path()
    for _ in range(2):
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                holder = int(lp.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                holder = 0
            if holder and _pid_alive(holder):
                return False
            try:
                lp.unlink()
            except OSError:
                pass
    return False


def _release_lock() -> None:
    lp = _lock_path()
    try:
        holder = int(lp.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        holder = 0
    if holder in (0, os.getpid()):
        try:
            lp.unlink()
        except OSError:
            pass


def _emit(args, *pieces) -> None:
    if getattr(args, "quiet", False):
        return
    out = sys.stdout
    if out is None:
        return
    print(*pieces, flush=True)


def _fail(args, msg: str, code: int = 1):
    if getattr(args, "quiet", False):
        try:
            lp = _log_path()
            lp.parent.mkdir(parents=True, exist_ok=True)
            with open(lp, "a", encoding="utf-8") as f:
                f.write(f"[{kernel.now()}] workbench error: {msg}\n")
        except OSError:
            pass
        if sys.stderr is not None:
            print(msg, file=sys.stderr)
        raise SystemExit(code)
    kernel.die(msg, code)


def _tail(path: Path, n: int = 20) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:])
    except OSError:
        return ""


def _python_for_spawn(pythonw: bool = False) -> str:
    """优先使用真实解释器而不是 Windows venv 的 redirector，确保 Popen PID 可直接 terminate/kill。"""
    base = getattr(sys, "_base_executable", None) or sys.executable
    candidates = []
    if pythonw and os.name == "nt":
        candidates.append(os.path.join(os.path.dirname(base), "pythonw.exe"))
        candidates.append(os.path.join(os.path.dirname(sys.executable), "pythonw.exe"))
    candidates.append(base)
    if not pythonw:
        candidates.append(sys.executable)
    for cand in candidates:
        if cand and os.path.exists(cand):
            return cand
    return sys.executable


def _spawn_child(args):
    log_path = _log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [_python_for_spawn(False), str(_acc_py()), "board", "serve",
           "--host", args.host, "--port", str(args.port), "--interval", str(args.interval)]
    if getattr(args, "work", None):
        cmd += ["--work", args.work]
    if getattr(args, "limit", 20) != 20:
        cmd += ["--limit", str(args.limit)]
    if getattr(args, "allow_remote", False):
        cmd += ["--allow-remote"]
    logf = open(log_path, "ab")
    kwargs = {"stdout": logf, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
              "cwd": str(_repo_root())}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(cmd, **kwargs)
    finally:
        logf.close()


def _wait_healthy(proc, host: str, port: int, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return _health(host, port)
        if _health(host, port):
            return True
        time.sleep(0.2)
    return _health(host, port)


def _terminate_child(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        pass
    for _ in range(25):
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except Exception:
        pass


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _already_running(args, state: dict):
    url = state.get("url") or _url(args.host, args.port)
    _emit(args, f"ACC 工作台已在运行：{url}（PID {state.get('pid')}）")
    if not getattr(args, "no_open", False):
        _open_browser(url)
    return True


def cmd_workbench(args):
    if not (1 <= int(args.port) <= 65535):
        _fail(args, "--port 需在 1..65535（workbench 单实例需要固定端口）")
    if int(args.interval) < 0:
        _fail(args, "--interval 不能小于 0")
    if not _is_loopback(args.host) and not args.allow_remote:
        _fail(args, f"绑定非回环地址需要显式 --allow-remote：{args.host}")
    # 首次使用也允许一键启动：先确保本地 ACC 库/表已初始化（只建库，不改业务数据）。
    try:
        init_conn = kernel.connect()
        init_conn.close()
    except Exception as e:
        _fail(args, f"初始化 ACC 数据库失败：{e}")
    # 已有存活实例：直接打开页面（或静默退出），不重复启动。
    st = _read_state()
    if st.get("pid") and _pid_alive(st.get("pid")):
        _already_running(args, st)
        return
    if not _acquire_lock():
        st = _read_state()
        if st.get("pid") and _pid_alive(st.get("pid")):
            _already_running(args, st)
            return
        _fail(args, "无法获取工作台单实例锁；请稍后重试")

    quiet = bool(getattr(args, "quiet", False))
    stop = {"flag": False}

    def _handle(_signum, _frame):
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass

    log_path = _log_path()
    url = _url(args.host, args.port)
    proc = None
    restarts = 0
    started_at = kernel.now()
    exit_code = 0
    try:
        proc = _spawn_child(args)
        if not _wait_healthy(proc, args.host, args.port):
            _terminate_child(proc)
            tail = _tail(log_path, 15)
            _release_lock()
            detail = f"ACC 工作台启动失败（端口 {args.port} 可能被占用）；日志：{log_path}"
            if tail:
                detail += f"\n{tail}"
            _fail(args, detail)

        state = {
            "pid": os.getpid(), "child_pid": proc.pid, "host": args.host, "port": int(args.port),
            "interval": int(args.interval), "url": url, "started_at": started_at,
            "status": "running", "restarts": restarts, "last_error": None,
            "log": str(log_path), "version": kernel.ACC_VERSION,
        }
        _write_state(state)
        _emit(args, f"ACC 工作台已启动：{url}")
        _emit(args, f"  守护 PID {os.getpid()} · 服务 PID {proc.pid} · 日志：{log_path}")
        _emit(args, "  Ctrl+C 停止；后台登录自启用：acc workbench autostart enable")
        if not getattr(args, "no_open", False):
            _open_browser(url)

        while not stop["flag"]:
            if proc.poll() is not None:
                rc = proc.returncode
                if getattr(args, "no_restart", False):
                    state["status"] = "stopped"
                    state["last_error"] = f"服务退出 code={rc}（--no-restart 未重启）"
                    _write_state(state)
                    exit_code = rc or 1
                    break
                restarts += 1
                state.update({"status": "restarting", "restarts": restarts,
                              "last_error": f"服务异常退出 code={rc}，准备第 {restarts} 次重启"})
                _write_state(state)
                _emit(args, f"[workbench] 服务异常退出（code={rc}），{restarts} 次重启中…")
                delay = min(30, 2 ** min(restarts - 1, 4))
                end = time.time() + delay
                while time.time() < end and not stop["flag"]:
                    time.sleep(0.2)
                if stop["flag"]:
                    break
                proc = _spawn_child(args)
                ok = _wait_healthy(proc, args.host, args.port)
                state["child_pid"] = proc.pid
                state["status"] = "running" if ok else "restarting"
                state["last_error"] = None if ok else f"重启后健康检查失败；日志：{log_path}"
                _write_state(state)
                if ok:
                    _emit(args, f"[workbench] 服务已重新就绪（新 PID {proc.pid}）")
                continue
            time.sleep(0.25)
    finally:
        _terminate_child(proc)
        cur = _read_state()
        if cur.get("pid") == os.getpid():
            try:
                _state_path().unlink()
            except OSError:
                pass
        _release_lock()
    if stop["flag"] and not quiet:
        _emit(args, "ACC 工作台已停止")
    if exit_code:
        raise SystemExit(exit_code)


def _workbench_status_payload() -> dict:
    st = _read_state()
    pid = st.get("pid")
    running = bool(pid and _pid_alive(pid))
    enabled, cmd, loc = _wb_autostart_read()
    payload = {
        "running": running,
        "status": (st.get("status") or "running") if running else "stopped",
        "pid": pid if running else None,
        "child_pid": st.get("child_pid") if running else None,
        "host": st.get("host"),
        "port": st.get("port"),
        "url": st.get("url"),
        "interval": st.get("interval"),
        "restarts": st.get("restarts", 0) if st else 0,
        "started_at": st.get("started_at"),
        "last_error": st.get("last_error"),
        "log": st.get("log") or str(_log_path()),
        "autostart": {"enabled": enabled, "location": loc, "command": cmd},
    }
    if not running:
        payload.update({"host": None, "port": None, "url": None, "interval": None,
                        "restarts": 0, "started_at": None})
    return payload


def cmd_workbench_status(args):
    data = _workbench_status_payload()
    if getattr(args, "format", "text") == "json":
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if data["running"]:
        print(f"工作台：运行中（PID {data['pid']}，服务 PID {data['child_pid']}，状态 {data['status']}）")
        print(f"  地址：{data['url']}")
        print(f"  自动刷新：每 {data['interval']} 秒" if data.get("interval") else "  自动刷新：关闭")
        print(f"  重启次数：{data['restarts']}；最近错误：{data['last_error'] or '—'}")
    else:
        print("工作台：未运行")
    print(f"  日志：{data['log']}")
    a = data["autostart"]
    if a["enabled"]:
        print(f"登录自启：已开启（{a['location']}）")
        print(f"  命令：{a['command']}")
    else:
        print(f"登录自启：未开启（{a['location']}）")
        print("  开启：acc workbench autostart enable")


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    for _ in range(25):
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def cmd_workbench_stop(args):
    st = _read_state()
    pid = st.get("pid")
    if not pid or not _pid_alive(pid):
        for p in (_state_path(), _lock_path()):
            try:
                p.unlink()
            except OSError:
                pass
        print("工作台未在运行。")
        return
    child_pid = st.get("child_pid")
    _kill_tree(int(pid))
    for _ in range(30):
        if not _pid_alive(pid):
            break
        time.sleep(0.1)
    # 极端情况下（Windows taskkill 未覆盖到）再清理子进程。
    if child_pid and _pid_alive(child_pid):
        _kill_tree(int(child_pid))
    for p in (_state_path(), _lock_path()):
        try:
            p.unlink()
        except OSError:
            pass
    print(f"已停止 ACC 工作台（PID {pid}）。")


def _wb_autostart_python() -> str:
    return _python_for_spawn(True)


def _wb_autostart_command() -> str:
    return f'"{_wb_autostart_python()}" "{_acc_py()}" workbench --no-open --quiet'


def _wb_autostart_location() -> str:
    if os.name == "nt":
        path = (os.environ.get("ACC_WORKBENCH_REG_PATH")
                or os.environ.get("ACC_AUTOSTART_REG_PATH") or WB_REG_DEFAULT)
        return f"HKCU\\{path}\\{WB_REG_VALUE}"
    raw = os.environ.get("ACC_WORKBENCH_AUTOSTART_FILE")
    if raw:
        return raw
    return os.path.join(os.path.expanduser("~"), ".config", "autostart", "acc-workbench.desktop")


def _wb_autostart_read():
    loc = _wb_autostart_location()
    if os.name == "nt":
        import winreg
        path = (os.environ.get("ACC_WORKBENCH_REG_PATH")
                or os.environ.get("ACC_AUTOSTART_REG_PATH") or WB_REG_DEFAULT)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as k:
                val, _t = winreg.QueryValueEx(k, WB_REG_VALUE)
                return True, str(val), loc
        except FileNotFoundError:
            return False, None, loc
    if os.path.exists(loc):
        cmd = None
        try:
            for line in open(loc, encoding="utf-8"):
                if line.startswith("Exec="):
                    cmd = line.strip()[5:]
        except OSError:
            pass
        return True, cmd, loc
    return False, None, loc


def _wb_autostart_write(command: str) -> str:
    loc = _wb_autostart_location()
    if os.name == "nt":
        import winreg
        path = (os.environ.get("ACC_WORKBENCH_REG_PATH")
                or os.environ.get("ACC_AUTOSTART_REG_PATH") or WB_REG_DEFAULT)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, WB_REG_VALUE, 0, winreg.REG_SZ, command)
        return loc
    p = Path(loc)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("[Desktop Entry]\nType=Application\nName=ACC Workbench\n"
                "Comment=ACC local workbench (read-only board service)\n"
                f"Exec={command}\nX-GNOME-Autostart-enabled=true\n")
    return loc


def _wb_autostart_delete() -> bool:
    loc = _wb_autostart_location()
    if os.name == "nt":
        import winreg
        path = (os.environ.get("ACC_WORKBENCH_REG_PATH")
                or os.environ.get("ACC_AUTOSTART_REG_PATH") or WB_REG_DEFAULT)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, WB_REG_VALUE)
            return True
        except FileNotFoundError:
            return False
    if os.path.exists(loc):
        os.remove(loc)
        return True
    return False


def cmd_workbench_autostart(args):
    act = args.action
    conn = kernel.connect()
    try:
        if act == "enable":
            cmd = _wb_autostart_command()
            loc = _wb_autostart_write(cmd)
            kernel.log(conn, "workbench.autostart", "user", payload={"enabled": True, "command": cmd, "location": loc})
            conn.commit()
            print(f"已开启工作台登录自启：{loc}")
            print(f"  登录时执行：{cmd}")
            print("  后台静默启动工作台（不自动打开浏览器）；现在启动：acc workbench")
            return
        if act == "disable":
            removed = _wb_autostart_delete()
            kernel.log(conn, "workbench.autostart", "user", payload={"enabled": False, "removed": removed})
            conn.commit()
            print("已关闭工作台登录自启。" if removed else "工作台登录自启原本就未开启。")
            return
        enabled, cmd, loc = _wb_autostart_read()
        if enabled:
            print(f"工作台登录自启：已开启（{loc}）")
            print(f"  命令：{cmd}")
            if cmd != _wb_autostart_command():
                print(f"  注意：与当前解释器/脚本路径不一致，当前应为：{_wb_autostart_command()}（可重新 enable 刷新）")
        else:
            print(f"工作台登录自启：未开启（{loc}）")
            print("  开启：acc workbench autostart enable")
    finally:
        conn.close()