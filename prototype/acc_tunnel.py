#!/usr/bin/env python3
"""ChatGPT Secure MCP Tunnel 本机助手（ACC 本地 OAuth MCP 试点）。

用法：
  python prototype/acc_tunnel.py setup
  python prototype/acc_tunnel.py doctor
  python prototype/acc_tunnel.py run

凭据只从本机读取，不写入 profile 明文、不打印、不落 ACC 数据库：
  - 隧道 ID：--tunnel-id、环境变量 CONTROL_PLANE_TUNNEL_ID 或 ~/.acc/tunnel-client/tunnel-id.txt
  - Runtime API key：环境变量 CONTROL_PLANE_API_KEY 或 ~/.acc/tunnel-client/runtime.key
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_HOME = Path.home() / ".acc" / "tunnel-client"
DEFAULT_BIN_DIR = Path.home() / ".acc" / "tools" / "tunnel-client" / "v0.0.23"
TUNNEL_ID_RE = re.compile(r"^tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}$")
DEFAULT_MCP_URL = "http://127.0.0.1:8765/mcp"


def find_tunnel_client() -> Path:
    override = os.environ.get("ACC_TUNNEL_CLIENT")
    candidates = []
    if override:
        candidates.append(Path(override))
    candidates.append(DEFAULT_BIN_DIR / "tunnel-client.exe")
    candidates.append(DEFAULT_BIN_DIR / "tunnel-client")
    for path in candidates:
        if path.is_file():
            return path
    raise SystemExit(
        "找不到 tunnel-client。请设置 ACC_TUNNEL_CLIENT 或运行 "
        "docs/MCP_OAUTH.md 中的安装步骤。"
    )


def resolve_tunnel_id(home: Path, explicit: str | None) -> str:
    if explicit:
        value, source = explicit, "--tunnel-id"
    elif os.environ.get("CONTROL_PLANE_TUNNEL_ID"):
        value, source = os.environ["CONTROL_PLANE_TUNNEL_ID"], "CONTROL_PLANE_TUNNEL_ID"
    elif (home / "tunnel-id.txt").is_file():
        value, source = (home / "tunnel-id.txt").read_text(encoding="utf-8-sig").strip(), str(home / "tunnel-id.txt")
    else:
        raise SystemExit(
            "缺少 tunnel id。请设置 CONTROL_PLANE_TUNNEL_ID，或把 tunnel_... 写入 "
            f"{home / 'tunnel-id.txt'}（可在 OpenAI Platform Tunnels 页面创建/查看）。"
        )
    if not TUNNEL_ID_RE.match(value):
        raise SystemExit(f"{source} 不是合法的 tunnel id（应为 tunnel_<32位小写字母数字> 或带4位命名空间）。")
    return value


def resolve_api_key_ref(home: Path) -> tuple[str, str]:
    """返回 (profile 中的 api_key 引用, 说明)；不把 key 本身写进 profile。"""
    if os.environ.get("CONTROL_PLANE_API_KEY"):
        return "env:CONTROL_PLANE_API_KEY", "环境变量 CONTROL_PLANE_API_KEY"
    key_file = home / "runtime.key"
    if key_file.is_file() and key_file.stat().st_size > 0:
        return f"file:{key_file.resolve().as_posix()}", str(key_file)
    raise SystemExit(
        "缺少 runtime API key。请在本机设置 CONTROL_PLANE_API_KEY，或把 Restricted runtime key "
        f"写入 {key_file}（不要把 key 发到聊天里）。"
    )


def profile_text(tunnel_id: str, api_key_ref: str, mcp_url: str, health_addr: str) -> str:
    return f"""# ACC ChatGPT Secure MCP Tunnel profile（由 prototype/acc_tunnel.py 生成）
config_version: 1
control_plane:
  base_url: "https://api.openai.com"
  tunnel_id: "{tunnel_id}"
  api_key: "{api_key_ref}"
health:
  listen_addr: "{health_addr}"
log:
  level: info
  format: json
mcp:
  server_urls:
    - channel: main
      url: "{mcp_url}"
"""


def ensure_profile(home: Path, tunnel_id: str, api_key_ref: str, mcp_url: str, health_addr: str, force: bool = False) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    profile = home / "acc-local.yaml"
    text = profile_text(tunnel_id, api_key_ref, mcp_url, health_addr)
    if force or not profile.is_file() or profile.read_text(encoding="utf-8") != text:
        profile.write_text(text, encoding="utf-8")
    return profile


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ACC 本地 OAuth MCP 的 ChatGPT Secure MCP Tunnel 助手")
    parser.add_argument("command", choices=["setup", "doctor", "run", "show-profile"])
    parser.add_argument("--tunnel-id", help="tunnel_...（默认为空时读 CONTROL_PLANE_TUNNEL_ID 或 tunnel-id.txt）")
    parser.add_argument("--mcp-url", default=DEFAULT_MCP_URL, help=f"本机 ACC MCP 地址（默认 {DEFAULT_MCP_URL}）")
    parser.add_argument("--health-addr", default="127.0.0.1:8767", help="tunnel-client 本地健康检查地址")
    parser.add_argument("--home", type=Path, default=DEFAULT_HOME, help="profile/凭据目录")
    args = parser.parse_args(argv)

    binary = find_tunnel_client()
    tunnel_id = resolve_tunnel_id(args.home, args.tunnel_id)
    api_key_ref, _key_source = resolve_api_key_ref(args.home)
    profile = ensure_profile(args.home, tunnel_id, api_key_ref, args.mcp_url, args.health_addr, force=True)

    if args.command == "setup":
        print(f"tunnel-client: {binary}")
        print(f"profile: {profile}")
        print(f"MCP: {args.mcp_url}")
        print(f"健康检查: http://{args.health_addr}")
        print("下一步：先启动 acc oauth serve，再运行 `python prototype/acc_tunnel.py doctor`，通过后运行 `run`。")
        return 0
    if args.command == "show-profile":
        print(profile.read_text(encoding="utf-8"))
        return 0

    cmd = [str(binary), args.command if args.command == "doctor" else "run"]
    if args.command == "doctor":
        cmd += ["--profile-file", str(profile), "--explain"]
    else:
        cmd += ["--profile-file", str(profile)]
    try:
        result = subprocess.run(cmd)
    except KeyboardInterrupt:
        return 130
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())