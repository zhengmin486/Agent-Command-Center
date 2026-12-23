#!/usr/bin/env python3
"""ACC ACP 客户端：用 stdio JSON-RPC 驱动支持 Agent Client Protocol 的编码 Agent。

为什么需要这一层：
- WorkBuddy / WorkBuddy AI 自带的 `-p` 只是单轮对话，不带工具循环，改不了文件也跑不了命令；
  真正能干活的是它们内置的 `acp` 模式（Agent 侧实现 read/write/bash 工具，客户端负责授权与终端）。
- ACC 是协调层，不应该自己写代码；但它必须能给外部 Agent 一个**可执行的**通道。
  本模块把 ACP 的客户端责任（权限应答、终端执行、文件读写、事件流）实现出来，
  让 ACC 能用一条命令把"做什么"交给外部 Agent，并拿到可验收的痕迹。

协议要点（与 workbuddy-cli 的 acp-server 实测对齐）：
- 消息是换行分隔的 JSON，每条都带 jsonrpc: "2.0"；
- 客户端 → Agent：initialize / session/new / session/prompt / session/cancel / session/close；
- Agent → 客户端（请求，需应答）：session/request_permission、terminal/create、
  terminal/output、terminal/wait_for_exit、terminal/kill、terminal/release、
  fs/read_text_file、fs/write_text_file；
- Agent → 客户端（通知，不应答）：session/update（agent_message_chunk、agent_thought_chunk、
  tool_call、tool_call_update、plan、available_commands_update 等）。

安全边界：未在 allow 名单里的工具类别一律拒绝，并把每次授权决定记进结果里，供 ACC 审计。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

PROTOCOL_VERSION = 1

# 工具类别（ACP toolCall.kind）→ 是否默认放行
DEFAULT_ALLOW = ("read", "search", "think", "fetch")
ALLOWABLE = ("read", "search", "think", "fetch", "edit", "execute", "other")

TERMINAL_OUTPUT_LIMIT = 30000


class AcpError(RuntimeError):
    """ACP 协议层错误（进程退出、超时、Agent 返回 error）。"""


def _now_ms() -> int:
    return int(time.time() * 1000)


class _Terminal:
    """一个由客户端托管的终端：Agent 让客户端跑的命令都落在这里。"""

    def __init__(self, terminal_id: str, command: str, args: list[str], cwd: str | None,
                 env: dict | None, limit: int = TERMINAL_OUTPUT_LIMIT):
        self.id = terminal_id
        self.limit = limit
        self.output = ""
        self.truncated = False
        self.exit_code: int | None = None
        self._lock = threading.Lock()
        self._proc = subprocess.Popen(
            [command, *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        stream = self._proc.stdout
        if stream is None:
            return
        while True:
            chunk = stream.readline()
            if not chunk:
                break
            text = chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else chunk
            with self._lock:
                self.output += text
                if len(self.output) > self.limit:
                    self.output = self.output[-self.limit:]
                    self.truncated = True
        self._proc.wait()
        with self._lock:
            self.exit_code = self._proc.returncode

    def snapshot(self) -> dict:
        with self._lock:
            out = {
                "output": self.output,
                "truncated": self.truncated,
            }
            if self.exit_code is not None:
                out["exitStatus"] = {"exitCode": self.exit_code}
            return out

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
        self._reader.join(timeout=2)
        return self._proc.returncode

    def kill(self) -> None:
        if self._proc.poll() is None:
            try:
                self._proc.kill()
            except OSError:
                pass

    def close(self) -> None:
        self.kill()
        try:
            if self._proc.stdout is not None:
                self._proc.stdout.close()
        except OSError:
            pass


def default_shell(command: str) -> tuple[str, list[str]]:
    """把一条命令落到本机真实存在的 shell 上。"""
    override = (os.environ.get("ACC_ACP_SHELL") or "").strip()
    if override:
        return override, ["-lc", command]
    if sys.platform == "win32":
        powershell = os.environ.get("ACC_ACP_POWERSHELL") or shutil.which("pwsh") or "powershell.exe"
        return powershell, ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
    return "bash", ["-lc", command]


class AcpClient:
    """一条 ACP 会话的客户端：spawn Agent 子进程，收发 JSON-RPC，托管工具副作用。"""

    def __init__(self, argv: list[str], *, cwd: str | None = None, env: dict | None = None,
                 on_event=None, allow: tuple[str, ...] = DEFAULT_ALLOW, debug: bool = False):
        self.argv = [str(a) for a in argv]
        self.cwd = cwd or os.getcwd()
        self.env = dict(env or {})
        self.on_event = on_event
        self.allow = tuple(a for a in allow if a)
        self.debug = debug
        self.events: list[dict] = []
        self.permissions: list[dict] = []
        self.terminals: dict[str, _Terminal] = {}
        self._pending: dict[str, dict] = {}
        self._pending_lock = threading.Lock()
        self._seq = 0
        self._proc: subprocess.Popen | None = None
        self._requests: queue.Queue = queue.Queue()
        self._reader: threading.Thread | None = None
        self._worker: threading.Thread | None = None
        self._closed = threading.Event()
        self.stderr_tail: list[str] = []
        self.agent_info: dict = {}
        self.client_capabilities = {
            "fs": {"readTextFile": True, "writeTextFile": True},
            "terminal": True,
        }

    # ---------------------------------------------------------------- 生命周期
    def start(self, *, startup_timeout: float = 60.0) -> dict:
        full_env = os.environ.copy()
        full_env.update(self.env)
        self._proc = subprocess.Popen(
            self.argv,
            cwd=self.cwd,
            env=full_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=1,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._worker = threading.Thread(target=self._serve_loop, daemon=True)
        self._worker.start()
        init = self.call("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": self.client_capabilities,
            "clientInfo": {"name": "acc", "title": "Agent Command Center", "version": "1.0"},
        }, timeout=startup_timeout)
        self.agent_info = (init or {}).get("agentInfo") or {}
        return init or {}

    def close(self, *, kill: bool = True) -> None:
        self._closed.set()
        for terminal in list(self.terminals.values()):
            terminal.close()
        self.terminals.clear()
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        if kill and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
        for stream_name in ("stdout", "stderr"):
            stream = getattr(proc, stream_name, None)
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass

    def __enter__(self) -> "AcpClient":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------------------------------------------------------------- 收发
    def _send(self, obj: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise AcpError("ACP 子进程未启动")
        line = json.dumps(obj, ensure_ascii=False)
        if self.debug:
            print(f"[acc-acp →] {line[:400]}", file=sys.stderr)
        proc.stdin.write(line + "\n")
        proc.stdin.flush()

    def call(self, method: str, params: dict | None, *, timeout: float = 120.0) -> dict:
        self._seq += 1
        req_id = f"acc-{self._seq}"
        holder: dict = {"event": threading.Event(), "result": None, "error": None}
        with self._pending_lock:
            self._pending[req_id] = holder
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        if not holder["event"].wait(timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise AcpError(f"ACP 调用超时: {method}")
        if holder["error"] is not None:
            raise AcpError(f"ACP 调用失败: {method}: {holder['error']}")
        return holder["result"] or {}

    def notify(self, method: str, params: dict | None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _reply(self, req_id, result: dict) -> None:
        try:
            self._send({"jsonrpc": "2.0", "id": req_id, "result": result})
        except (AcpError, OSError, ValueError):
            pass

    def _fail(self, req_id, code: int, message: str) -> None:
        try:
            self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})
        except (AcpError, OSError, ValueError):
            pass

    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            if self.debug:
                print(f"[acc-acp ←] {line[:400]}", file=sys.stderr)
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:
                self._requests.put(msg)
                continue
            if "method" in msg and "id" not in msg:
                self._handle_notification(msg)
                continue
            req_id = msg.get("id")
            with self._pending_lock:
                holder = self._pending.pop(str(req_id), None)
            if holder is None:
                continue
            if "error" in msg:
                holder["error"] = msg.get("error")
            else:
                holder["result"] = msg.get("result")
            holder["event"].set()
        self._closed.set()
        with self._pending_lock:
            for holder in self._pending.values():
                holder["error"] = holder["error"] or {"code": -32000, "message": "ACP 子进程已退出"}
                holder["event"].set()
            self._pending.clear()
        stderr = getattr(proc, "stderr", None)
        if stderr is not None:
            try:
                for raw in stderr:
                    text = raw.strip()
                    if text:
                        self.stderr_tail.append(text)
                        del self.stderr_tail[:-40]
            except (OSError, ValueError):
                pass

    def _handle_notification(self, msg: dict) -> None:
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "session/update":
            update = params.get("update") or {}
            record = {
                "session_id": params.get("sessionId"),
                "kind": update.get("sessionUpdate"),
                "title": update.get("title"),
                "status": update.get("status"),
                "text": ((update.get("content") or {}).get("text")
                         if isinstance(update.get("content"), dict) else None),
                "tool_call_id": update.get("toolCallId"),
                "ts": _now_ms(),
            }
            if record["kind"] == "agent_message_chunk":
                record["text"] = record["text"] or ""
            self.events.append(record)
            if self.on_event is not None:
                try:
                    self.on_event(record)
                except Exception:
                    pass
        elif method == "session/request_permission":
            self._requests.put(msg)
        else:
            self.events.append({"kind": method, "ts": _now_ms()})

    # ---------------------------------------------------------------- 服务端请求
    def _serve_loop(self) -> None:
        while not self._closed.is_set():
            try:
                msg = self._requests.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._handle_request(msg)
            except Exception as exc:  # 兜底：任何工具侧异常都不能让会话挂死
                self._fail(msg.get("id"), -32603, f"{type(exc).__name__}: {exc}")

    def _handle_request(self, msg: dict) -> None:
        method = msg.get("method")
        params = msg.get("params") or {}
        req_id = msg.get("id")
        if method == "session/request_permission":
            self._reply(req_id, {"outcome": self._permission_outcome(params)})
            return
        if method == "terminal/create":
            self._reply(req_id, self._terminal_create(params))
            return
        if method == "terminal/output":
            terminal = self.terminals.get(str(params.get("terminalId")))
            if terminal is None:
                self._fail(req_id, -32602, f"未知终端: {params.get('terminalId')}")
                return
            self._reply(req_id, terminal.snapshot())
            return
        if method == "terminal/wait_for_exit":
            terminal = self.terminals.get(str(params.get("terminalId")))
            if terminal is None:
                self._fail(req_id, -32602, f"未知终端: {params.get('terminalId')}")
                return
            code = terminal.wait(timeout=float(os.environ.get("ACC_ACP_TERMINAL_TIMEOUT", "1800")))
            self._reply(req_id, {"exitCode": code if code is not None else -1})
            return
        if method == "terminal/kill":
            terminal = self.terminals.get(str(params.get("terminalId")))
            if terminal is not None:
                terminal.kill()
            self._reply(req_id, {})
            return
        if method == "terminal/release":
            terminal = self.terminals.pop(str(params.get("terminalId")), None)
            if terminal is not None:
                terminal.close()
            self._reply(req_id, {})
            return
        if method == "fs/read_text_file":
            self._reply(req_id, {"content": self._read_text(params)})
            return
        if method == "fs/write_text_file":
            self._write_text(params)
            self._reply(req_id, {})
            return
        self._fail(req_id, -32601, f"ACC 未实现该客户端方法: {method}")

    def _permission_outcome(self, params: dict) -> dict:
        tool_call = params.get("toolCall") or {}
        kind = str(tool_call.get("kind") or "other").lower()
        options = params.get("options") or []
        allowed = kind in self.allow
        want = "allow" if allowed else "reject"
        chosen = None
        for option in options:
            option_kind = str(option.get("kind") or "").lower()
            if option_kind.startswith(want):
                chosen = option
                break
        if chosen is None and options:
            chosen = options[0] if allowed else options[-1]
        decision = {
            "tool_call_id": tool_call.get("toolCallId"),
            "title": tool_call.get("title"),
            "kind": kind,
            "allowed": allowed,
            "option_id": (chosen or {}).get("optionId"),
            "ts": _now_ms(),
        }
        self.permissions.append(decision)
        self.events.append({"kind": "permission", **decision})
        if chosen is None:
            return {"outcome": "cancelled"}
        return {"outcome": "selected", "optionId": chosen.get("optionId")}

    def _terminal_create(self, params: dict) -> dict:
        command = str(params.get("command") or "").strip()
        args = [str(a) for a in (params.get("args") or [])]
        if not command:
            raise AcpError("terminal/create 缺少 command")
        if "execute" not in self.allow and "other" not in self.allow:
            # 双保险：即使 Agent 跳过了权限询问，也不在未授权类别下执行命令
            raise AcpError("本次运行未授权执行命令类别（allow 里没有 execute）")
        cwd = params.get("cwd") or self.cwd
        env = os.environ.copy()
        env.update(self.env)
        terminal_id = f"acc-t{len(self.terminals) + 1}-{uuid.uuid4().hex[:6]}"
        terminal = _Terminal(terminal_id, command, args, cwd, env)
        self.terminals[terminal_id] = terminal
        self.events.append({"kind": "terminal_create", "title": " ".join([command, *args])[:200],
                            "ts": _now_ms()})
        return {"terminalId": terminal_id}

    def _inside_workspace(self, raw_path: str) -> Path:
        target = Path(raw_path)
        if not target.is_absolute():
            target = Path(self.cwd) / target
        return target.resolve()

    def _read_text(self, params: dict) -> str:
        path = self._inside_workspace(str(params.get("path") or ""))
        text = path.read_text(encoding="utf-8", errors="replace")
        line = params.get("line")
        limit = params.get("limit")
        if isinstance(line, int) and line > 0:
            lines = text.splitlines(keepends=True)
            start = line - 1
            end = start + limit if isinstance(limit, int) and limit > 0 else len(lines)
            text = "".join(lines[start:end])
        return text

    def _write_text(self, params: dict) -> None:
        path = self._inside_workspace(str(params.get("path") or ""))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(params.get("content") or ""), encoding="utf-8")

    # ---------------------------------------------------------------- 会话
    def new_session(self, *, cwd: str | None = None, model: str | None = None,
                    additional_directories: list[str] | None = None) -> dict:
        params: dict = {"cwd": cwd or self.cwd, "mcpServers": []}
        if model:
            params["model"] = model
        if additional_directories:
            params["additionalDirectories"] = additional_directories
        payload = self.call("session/new", params, timeout=120)
        if not payload.get("sessionId"):
            raise AcpError("session/new 没有返回 sessionId")
        return payload

    def load_session(self, session_id: str, *, cwd: str | None = None) -> dict:
        return self.call("session/load", {"sessionId": session_id, "cwd": cwd or self.cwd}, timeout=120)

    def prompt(self, session_id: str, text: str, *, timeout: float = 600.0) -> dict:
        return self.call("session/prompt", {
            "sessionId": session_id,
            "prompt": [{"type": "text", "text": text}],
        }, timeout=timeout)

    def cancel(self, session_id: str) -> None:
        try:
            self.notify("session/cancel", {"sessionId": session_id})
        except (AcpError, OSError):
            pass

    def close_session(self, session_id: str) -> None:
        try:
            self.call("session/close", {"sessionId": session_id}, timeout=10)
        except AcpError:
            pass


def acp_available(argv: list[str], *, timeout: float = 60.0) -> dict:
    """只做协议握手，验证这条入口真的能说 ACP（不调用模型）。"""
    client = AcpClient(argv, allow=DEFAULT_ALLOW)
    try:
        init = client.start(startup_timeout=timeout)
        return {"ok": True, "protocolVersion": init.get("protocolVersion"),
                "agentInfo": init.get("agentInfo") or {},
                "capabilities": init.get("agentCapabilities") or {}}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "stderr": "\n".join(client.stderr_tail[-10:])[:1000]}
    finally:
        client.close()


def run_turn(argv: list[str], prompt: str, *, cwd: str | None = None, model: str | None = None,
             timeout: float = 600.0, allow: tuple[str, ...] = DEFAULT_ALLOW,
             env: dict | None = None, session_id: str | None = None,
             resume: bool = False, additional_directories: list[str] | None = None,
             on_event=None, debug: bool = False) -> dict:
    """跑一轮 ACP：新建（或恢复）会话 → 发指令 → 收文本/工具痕迹 → 关进程。

    allow 决定 edit（改文件）/ execute（跑命令）是否放行；默认只读。
    """
    started = time.time()
    result = {
        "ok": False, "text": "", "thought": "", "tools": [], "permissions": [],
        "events": [], "stop_reason": None, "session_id": session_id, "agent_info": {},
        "argv": [str(a) for a in argv], "cwd": cwd, "model": model, "allow": list(allow),
        "duration_ms": 0, "failure_reason": None, "detail": None,
    }
    client = AcpClient(argv, cwd=cwd, env=env, on_event=on_event, allow=allow, debug=debug)
    try:
        init = client.start()
        result["agent_info"] = (init or {}).get("agentInfo") or {}
        if resume and session_id:
            client.load_session(session_id, cwd=cwd)
        else:
            session = client.new_session(cwd=cwd, model=model,
                                         additional_directories=additional_directories)
            result["session_id"] = session.get("sessionId")
        payload = client.prompt(result["session_id"], prompt, timeout=timeout)
        result["stop_reason"] = (payload or {}).get("stopReason")
        result["text"] = "".join(e.get("text") or "" for e in client.events
                                 if e.get("kind") == "agent_message_chunk").strip()
        result["thought"] = "".join(e.get("text") or "" for e in client.events
                                    if e.get("kind") == "agent_thought_chunk").strip()
        tools: list[dict] = []
        for event in client.events:
            if event.get("kind") == "tool_call":
                tools.append({"id": event.get("tool_call_id"), "title": event.get("title"),
                              "status": event.get("status")})
            elif event.get("kind") == "tool_call_update" and event.get("tool_call_id"):
                for tool in tools:
                    if tool["id"] == event.get("tool_call_id"):
                        tool["status"] = event.get("status") or tool["status"]
        result["tools"] = tools
        result["permissions"] = client.permissions
        result["events"] = client.events
        result["ok"] = result["stop_reason"] == "end_turn"
        if not result["ok"]:
            result["failure_reason"] = "acp_incomplete"
            result["detail"] = f"stopReason={result['stop_reason']}"
    except Exception as exc:
        result["failure_reason"] = "acp_error"
        result["detail"] = f"{type(exc).__name__}: {exc}"
        if client.stderr_tail:
            result["detail"] += " | " + " ".join(client.stderr_tail[-5:])[:400]
    finally:
        result["duration_ms"] = int((time.time() - started) * 1000)
        client.close()
    return result
