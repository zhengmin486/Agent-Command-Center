# ACC v0.9 常开部署指南（云主机 Core + Sora Node 主动出站）

> 对应路线图缺口 2：**常开部署架构**。本目录只讲部署与运维；内核语义见 `prototype/README.md` 与 `docs/DECISIONS.md` DEC-027/DEC-028/DEC-029/DEC-030。v0.9 在部署侧仅同步版本信息（Core `/v1/health` 返回 `version=0.9`、Node 心跳上报 `version=0.9`），协议与 v0.6 相同；v0.8 另有可选独立 API Agent 层（`acc agent run`，本机显式启用，不需要 Core/Node 常开也能在任一有本地 SQLite 与网络的环境运行；详见 `docs/AGENT_LAYERS.md`）；v0.9 真实对象验证与交接试验见 `trials/v09-real-objects-2026-12-21/REPORT.md`。v0.9 lean resume Token 复测（DEC-031：`acc resume` 默认 `lean`、`--profile full` 兼容）与验收前置/最小读取集复测（DEC-032：`work --acceptance-check`、`handoff --acceptance-check/--file-to-read`，真实 WorkBuddy AI B 8 req / 358,633 tokens、一次通过 23/23）均不改部署协议，见 `trials/v09-resume-lean-2026-12-21/REPORT.md` 与 `trials/v09-lean-minread-2026-12-21/REPORT.md`。v0.7 部署侧新增：Core 记录 Node 上报的 `poll_interval_s`，并按 UTC 小时桶累计 `traffic_counters`（请求数 / JSON payload in/out 字节，不含 HTTP/TLS 头）；`acc metrics sample/report` 可采样 Core/Node/supervisor 资源并导出成本报告（实测见 `trials/v07-continuity-2026-12-21/RESOURCE_COST.md`）。v0.9 回归测试为 33 个用例（Sora 实测 33 tests OK / 1 skip，123.5s，日志见 `trials/v09-real-objects-2026-12-21/evidence/regression_v09.txt`；DEC-032 后在 Sora 全量复跑 33 tests OK / 1 skip，181.3s，日志见 `trials/v09-lean-minread-2026-12-21/evidence/regression_v09_minread.txt`）。v0.8 时为 33 个用例（Sora 33 tests OK / 1 skip，170.7s；云主机 vm 33 tests OK / 1 skip，94.4s；skip 分别为需 openssl 的 v0.6 用例与仅 Windows 的桌面截图用例；日志见 `trials/v08-agent-layers-2026-12-21/`）。

## 拓扑

```
┌──────────────────────────── 云主机（常驻，有固定地址） ───────────────────────────┐
│  ACC Core（`acc core serve`，HTTPS + mTLS，127.0.0.1:8787）                        │
│    ├── SQLite 唯一真相源：events / approvals / executor_runs / node_credentials   │
│    ├── 配对：一次性短时配对码（只存 sha256）+ 私有 CA 签发客户端证书（可撤销）       │
│    └── 下发：只把已批准 desktop.task 内、白名单且未超上限的 queued 动作交给 Node      │
│                        ▲                                                        │
└────────────────────────┼────────────────────────────────────────────────────────┘
                         │ 固定 TCP 可达（任一，按优先级）：
                         │   1) Tailscale / Headscale MagicDNS（推荐）
                         │   2) frp / 自建 TCP 隧道（frps 必须 TCP 透传，不能终止 TLS）
                         │   3) 沙箱临时：Pinggy raw TCP（60 分钟租约，仅验证用）
                         │
┌────────────────────────┴───────────────────────────────────────────────────────┐
│  Sora Node（Windows PC，主动出站，不监听任何入站端口）                              │
│    `acc node agent`：HTTPS(≥1.2) + 客户端证书 mTLS                                  │
│      ├── 心跳 → Core 更新 nodes.status / last_seen_at                              │
│      ├── 轮询 → 领取 Core 已批准的白名单 desktop.* 动作                             │
│      ├── 执行 → 复用 `acc_executor.execute()`（pywinauto / Pillow / pywin32）       │
│      └── 回传 → 结果/错误写回 Core；失败不自动重试                                  │
└────────────────────────────────────────────────────────────────────────────────┘
```

信任边界：
- **Core 私有 CA**（`ca.key` 只留在云主机，权限 600）是唯一信任根；Node 只信任这个 CA 并校验收到的服务器证书主机名（SAN）。
- **设备配对**：`acc core pair-code` 在 Core 本机生成 8 位一次性配对码（TTL 30–3600 秒，只存 sha256）；Node 在 PC 本机用 `acc node pair ... --confirm-pc` 换取客户端证书；Core 记录证书 DER 的 sha256，所有 `/v1/node/*` 请求都强制校验 mTLS 客户端证书 + CN=node_id + 指纹匹配。
- **撤销**：`acc core revoke --node sora` 后该证书立即 401，并清掉该 Node 的 PC 执行器授权；已下发未完成的动作标记失败。
- **审批仍在 Core**：Node 不做审批决策；Core 只在 `desktop.task` 仍 approved、未关闭、未过期、指纹匹配、作用域属于该 Node、动作在任务允许列表且未超 `max_actions` 时才下发。Node 本地再次校验动作白名单与参数。
- **PC 本机确认**：`acc node pair` 必须显式 `--confirm-pc`；状态文件不含确认标记时 Node 拒绝执行桌面动作。手机审批/Agent 不能替代这一步。

## 1. 云主机：初始化与常驻 Core

前置：Linux、Python 3.10+、系统 `openssl`（3.0+；客户端 PC 也需要 Python 3.10+，但**不需要** openssl）。

```bash
cd /path/to/Agent-Command-Center
export ACC_DB="$HOME/.acc/acc.db"

python3 prototype/acc.py init
# 生成私有 CA + Core 服务器证书；默认 SAN 含 localhost/127.0.0.1/acc-core.local
# 及临时 TCP 隧道域名 *.run.pinggy-free.link / *.lhr.life / *.trycloudflare.com
python3 prototype/acc.py core init-tls --tls-dir "$HOME/.acc/core/tls"
# 生产/私有网络请追加真实固定域名或 IP（可重复 --san）：
#   --san DNS:acc.example.com --san IP:100.64.0.2
```

> 重新执行 `core init-tls --force` 会让旧 CA/客户端证书全部失效，需要重新配对。CA 证书已包含 `CA:TRUE,keyCertSign,cRLSign`（满足 OpenSSL 3.5+ 严格校验）。

### 选定固定 TCP 入口

Core 默认只监听 `127.0.0.1:8787`，**不要直接暴露 0.0.0.0 到公网**。按你的环境三选一：

1. **Tailscale / Headscale（推荐）**
   - 云主机与 Sora 加入同一 tailnet；Core 服务器证书 SAN 加 tailnet MagicDNS 名（如 `DNS:acc-core.tailnet.ts.net`）。
   - Core 可继续监听 `127.0.0.1:8787`，用 `tailscale serve` 或 frp/TCP 映射到 tailnet 地址；或让 Core 监听 tailnet IP（`--host 100.64.x.x`），用防火墙只允许 tailnet。
   - Node 的 `--core` 用 `https://acc-core.<tailnet>.ts.net`（端口按你的映射）。
2. **frp**
   - 公网 VPS 跑 `frps`（开放一个 TCP 端口；**不要**用会终止 TLS 的 HTTP 反向代理模式）；云主机跑 `frpc` 把本地 `127.0.0.1:8787` 映射为公网端口。
   - Core 服务器证书 SAN 加该公网域名（`--san DNS:frp.example.com`）；Node 连接 `https://frp.example.com:<port>`。
   - frp 只做 TCP 透传，mTLS 仍在 Node 与 Core 之间端到端完成。
3. **沙箱临时隧道（本次验证方式）**
   - 在云主机用 Pinggy raw TCP：`ssh -p 443 -o ServerAliveInterval=30 -R0:127.0.0.1:8787 tcp@a.pinggy.io`，得到 `tcp://<host>:<port>`；Node 的 `--core` 写成 `https://<host>:<port>`（`acc node pair` 会自动把 `tcp://` 当 `https://`）。
   - 免费隧道 **60 分钟租约**，到期/重连后 host/port 会变，需要重新 `core pair-code` + `node pair`（或仅更新 `node.json` 中的 `core_url` 并确认 SAN 仍匹配）。它用于沙箱演示，不是生产常开入口。

### 启动与进程守护

使用内置的跨平台守护薄壳 `prototype/acc_supervise.py`（子进程退出自动指数退避重启；日志与 pid 写在 `~/.acc/logs`）：

```bash
nohup setsid python3 prototype/acc_supervise.py --name acc-core --log-dir "$HOME/.acc/logs" -- \
  python3 prototype/acc.py core serve --host 127.0.0.1 --port 8787 --tls-dir "$HOME/.acc/core/tls" \
  >/dev/null 2>&1 < /dev/null &
```

生产环境用 systemd 时可直接用 `deploy/systemd/acc-core.service`（把 `User`、`WorkingDirectory` 改成实际值后）：

```bash
sudo cp deploy/systemd/acc-core.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now acc-core
sudo systemctl status acc-core
```

健康检查、配对码与状态：

```bash
curl --cacert "$HOME/.acc/core/tls/ca.crt" https://127.0.0.1:8787/v1/health
python3 prototype/acc.py core pair-code --node sora --name SORA --platform windows --ttl 900
python3 prototype/acc.py core status
```

把 `$HOME/.acc/core/tls/ca.crt` 复制给 Sora（它只是公钥证书，可以安全传输；**不要**复制 `ca.key` 或 `server.key`）。

## 2. Sora（Windows PC）：配对与常驻 Node Agent

在 Sora 的仓库目录（PowerShell）：

```powershell
# 0) 需要 Python 3.10+ 与桌面执行器依赖（pywinauto / Pillow / pywin32；见 requirements-desktop.txt）
python -m pip install -r prototype\requirements-desktop.txt

# 1) 用 Core 本机生成的一次性配对码完成 mTLS 配对（必须显式 --confirm-pc）
python prototype\acc.py node pair `
  --core https://<固定TCP入口或隧道host:port> `
  --ca-cert C:\Users\<你>\.acc\core-ca.crt `
  --node sora --name SORA --platform windows `
  --pair-code <Core上生成的8位码> `
  --state-dir C:\Users\<你>\.acc\node --confirm-pc

# 2) 验证连通与授权状态（mTLS 证书）
python prototype\acc.py node remote-status --state-dir C:\Users\<你>\.acc\node
```

配对成功后，`state-dir` 下保存 `node.json`、`ca.crt`、`client.crt`、`client.key`（私钥权限 600）。`node.json` 含 `core_url` 与 `confirm_pc: true`；**不要**把整个目录拷到别的机器。

常驻启动（隐藏窗口 + supervisor）：

```powershell
Start-Process -FilePath (python -c "import sys; print(sys.executable)") -ArgumentList @(
  'prototype\acc_supervise.py','--name','acc-node',
  '--log-dir',"$HOME\.acc\logs",'--',
  'python','prototype\acc.py','node','agent',
  '--state-dir',"$HOME\.acc\node",
  '--workdir',"$HOME\.acc\node-out",
  '--interval','2'
) -WorkingDirectory (Get-Location).Path -WindowStyle Hidden
Get-Content "$HOME\.acc\logs\acc-node.log" -Tail 10
```

需要开机/登录自启时用 `deploy/windows/start-acc-node.ps1 -RegisterTask`（注册当前用户登录触发的计划任务 `ACC-Node-Agent`；若用 `AtStartup` 需管理员权限）。也可以用 NSSM 把同样命令注册为 Windows 服务。

Node 侧常用排障：

```powershell
python prototype\acc.py node agent --state-dir "$HOME\.acc\node" --workdir "$HOME\.acc\node-out" --once
Get-Content "$HOME\.acc\logs\acc-node.log" -Tail 30
# Core 侧撤销该 Node（会立刻拒绝其证书）：
python prototype\acc.py core revoke --node sora
```

## 3. 远程动作怎么走（与 v0.5 审批规则一致）

在 Core（云主机）上按原流程申请任务级授权（默认会话审批；Agent 在聊天里问，用户文字回复批准/拒绝）：

```bash
python3 prototype/acc.py approval request --work W-1 --agent workbuddy --requested-by doubao \
  --action desktop.task --scope "sora:desktop" \
  --payload '{"task":"...","actions":["desktop.screenshot","desktop.click"],"max_actions":10}'
python3 prototype/acc.py approval ask --id AP-x
# 用户回复“批准”后：
python3 prototype/acc.py approval reply --id AP-x --reply "批准" --fingerprint <fp>
# 任务内动作排队（Core 不直接操作桌面）：
python3 prototype/acc.py executor act --approval AP-x --action desktop.screenshot --payload '{}'
```

Sora 的 Node Agent 在 `--interval` 秒内出站轮询领取 `queued` 动作 → 本地执行 → 回传 `succeeded/failed`；Core 写 `executor.dispatched` / `executor.executed` / `executor.failed`，并在达到 `max_actions` 且无排队动作时自动关闭任务授权。截图等产物保存在 Node 本机 `--workdir`，路径随结果回传写入 Core；如需把图片回传云端/手机展示，属于后续产物回传增强，不在 v0.6 范围。

## 4. 内核 HTTP API（仅 Node 侧 mTLS 可用）

| 方法与路径 | 认证 | 作用 |
|---|---|---|
| `GET /v1/health` | 无 | 服务存活探针（不含敏感信息） |
| `POST /v1/pair` | 一次性配对码（服务器 TLS 校验） | 校验配对码 → 签发客户端证书；`confirm_pc=true` 时同时写入 PC 执行器一次性授权 |
| `GET /v1/node/me` | mTLS 客户端证书 | 查询本 Node 登记/确认/执行器授权状态 |
| `POST /v1/node/heartbeat` | mTLS | 更新 `nodes.status/last_seen_at/capabilities`；心跳事件限频 60s |
| `POST /v1/node/poll` | mTLS | 领取最多 5 条已批准且校验通过的白名单动作（queued → running） |
| `POST /v1/node/jobs/<run_id>/result` | mTLS | 回传结果/错误；重复回传幂等；校验动作归属当前 Node |

`/v1/node/*` 即使握手时未带证书也会在 handler 内被拒绝（401），实测见 `prototype/test_acc.py::TestAlwaysOnDeployment`。

## 5. 进程守护与恢复验证

`acc_supervise.py` 行为：
- 启动子进程并把 stdout/stderr 追加到 `<log-dir>/<name>.log`；写 `<name>.pid` 与 `<name>-supervisor.pid`。
- 子进程退出后按 2s → 4s → … 上限 30s 退避重启；运行超过 30s 则重置退避。
- 子进程以退出码 2（例如 Node 证书被撤销后 `node agent` 主动退出）结束时不重启，避免无效循环。
- supervisor 收到 SIGINT/SIGTERM 时先终止子进程再退出（Windows 上可通过任务计划/NSSM 或 `Stop-Process` 管理）。

2026-12-21 实际部署验证（云主机 + Sora 通过 Pinggy raw TCP 隧道）：

| 验证项 | 结果 |
|---|---|
| Core TLS 私有 CA（含 CA:TRUE/keyCertSign）与服务器证书 SAN 校验（Python 3.13/OpenSSL 3.5 严格模式） | 通过 |
| 无客户端证书访问 `/v1/node/me` | 401 `需要 mTLS 客户端证书` |
| Sora `node pair --confirm-pc` 经隧道换取证书，配对码复用/缺 `--confirm-pc` | 成功；复用与缺确认均被拒绝 |
| Sora Node 心跳（Cloud Core `nodes.last_seen_at` 持续刷新，`core status` 显示 active 凭据） | 通过 |
| 远程白名单动作：Core 排队 `desktop.screenshot` → Sora Node 0–2s 内领取并执行 → 回传路径 `C:\Users\<user>\.acc\node-out\EX-1-screenshot.png`（1920×1080，196,845 字节） | 通过 |
| 任务级授权 `max_actions=1` 执行后自动关闭 | 通过 |
| 击杀 Core 子进程：`acc_supervise.py` 在 ~3s 内重启新 pid；Sora Node 自动重连心跳（连接重置后恢复） | 通过 |
| 击杀 Sora Node 子进程：supervisor 约 2s 后拉起新进程并自动重新 mTLS 连上 Core | 通过 |
| `acc core revoke --node sora` 后 `node remote-status` | 401 `Node sora 未配对或证书已撤销` |
| 回归测试 `python3 prototype/test_acc.py`（云主机实测 2026-12-21） | **19 个用例全部 OK，1 个仅 Windows 的桌面截图用例 skip**；v0.6 用例在无 `openssl` 环境自动 skip |

> 验证用的 `desktop.task` 审批是部署自检夹具（CLI 以 `--by user` 写入并标注 `deploy smoke test fixture`），不是真实用户会话授权；真实使用时必须按 v0.5 的会话审批由用户本人在聊天里回复「批准」。

## 6. 已知边界（v0.6 不做/未验证）

- **临时隧道非生产入口**：Pinggy 免费 TCP 隧道 60 分钟租约且重连换端口；生产请用 Tailscale/Headscale MagicDNS 或 frp 固定入口。本次未在真实 Tailscale/Headscale/frp 账号上跑通，只验证了相同 TLS/mTLS 协议栈在 TCP 隧道上的端到端行为。
- **单 PC 执行器授权**：`settings.executor_enrolled_node` 仍沿用 v0.5 的单值模型；多 Node 同时具备桌面执行器授权需要按 Node 拆分授权策略（后续 v0.7+）。
- **结果回传是 at-most-once**：Node 执行后若连续 3 次回传失败，Core 侧动作会停留在 `running`（不会被自动重跑）；截图等大产物仍在 Node 本机，未自动上传云端。
- **无移动端 UI / 真实 ACP adapter**：仍按原规划作为后续缺口（面板/手机 App/多 Agent 适配），v0.6 只补齐传输、配对、TLS/mTLS、守护与远程白名单执行闭环。