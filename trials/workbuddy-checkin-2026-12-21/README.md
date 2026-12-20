# 试运行：ACC v0.3 远程 MCP 链路 + WorkBuddy 每日签到（2026-12-21）

> **更正（2026-12-21）**：用户实际检查后确认，**两个 WorkBuddy 均未签到成功**。此前把界面上的「今日已领取 / 已签到」文案当作领取成功，属于误判；这些文案不能作为到账凭证。本文已按真实结果更正。ACC v0.3 的远程 MCP 链路验证仍然有效。

## 目的

1. 验证 ACC v0.3 的 remote MCP 入口：本机 Supergateway（Streamable HTTP）+ 官方 MCP Client 替身 `acc_host.py` 能完成“创建工作项 → 发起审批 → 用户批准 → 查看状态”。
2. 用该链路承载一个真实桌面任务：查看并尝试领取 Sora 上 WorkBuddy 的每日签到额度。

## 环境与链路

- 时间：2026-12-21（UTC+8，凌晨）。
- 仓库：`Agent-Command-Center`（SORA Windows）。
- 网关：`npx -y supergateway`（v4.5.0，MIT）以 `--outputTransport streamableHttp` 监听 `127.0.0.1:8765`，`--apiKey` 鉴权，`--tools` 白名单为 10 个 `acc_*` 工具。
- MCP 壳：`prototype/acc_mcp.py`（官方 MCP Python SDK，stdio），通过子进程调用 `prototype/acc.py`。
- 数据库：`prototype/.demo-v03/trial.db`（已 gitignore，不提交）。
- 宿主替身：`prototype/acc_host.py`（官方 MCP Client，Streamable HTTP + Bearer token）。

## ACC 记录

- 预置：Agent `doubao`（reviewer）、`workbuddy`（executor，绑定 Sora Node），Node `sora`（Windows）。
- 经远程 MCP：
  - `acc_node_heartbeat`：`sora` → `online`。
  - `acc_work_create`：创建 `W-1 领取 WorkBuddy 每日签到额度`。
  - `acc_approval_request`：`workbuddy` 请求 `gui:workbuddy:checkin`（scope=`sora:WorkBuddy`，risk=medium，过期 `2026-12-22T00:00:00+08:00`），得到 `AP-1`，指纹 `1af23da7a33efa5d`。
  - `acc_approval_decide`：`by=user`、带指纹批准 `AP-1`（用户已在本轮明确要求尝试领取）。
- 鉴权负向验证：错误 token 被网关拒绝（`Unauthorized: a valid API key is required`，客户端退出码 1）。
- 事后更正：原先把 `ART-1` 误标为 `verified`，并把 `W-1` 验收为 `done`；在用户反馈实际未签到成功后，已将 `ART-1` 改为核验未通过，并另建更正工作项记录真实结果。试运行数据库不提交，仓库内的长期结论以本文为准。

## 桌面观察（仅为界面文案，不代表签到成功）

通过 SORA 主桌面上的 WorkBuddy 窗口查看：

1. **WorkBuddy 5.13.1**（`WorkBuddy-app.exe`，窗口标题 `WorkBuddy`）：
   - 左下角「Buddy加油站」卡片显示「每日可领 100 积分，有效期为领取之日起1个月」。
   - 按钮显示「今日已领取」。
2. **WorkBuddy AI 5.12.5**（`WorkBuddyAI-app.exe`，窗口标题 `WorkBuddy AI`）：
   - 已打开「签到领积分」弹窗：本月累计已签到 3 天、已领取 125 积分。
   - 今日显示「今日签到已领积分 75（基础积分 25 + 加赠积分 50）」。
   - 按钮显示「已签到，明天可领 25 积分」。

## 结果

- ACC v0.3 远程 MCP 链路：通过（工具列表、状态读取、心跳、创建工作项、审批请求、批准、按工作项查询状态）。
- WorkBuddy 签到：**未成功**。用户实际检查确认两个 WorkBuddy 均未签到成功；本次没有有效领取到签到额度，也没有实际消耗额度。界面文案与真实签到状态不一致。

## 复跑方式

在仓库根目录（PowerShell）启动网关（token 换成自己的），再用 `acc_host.py` 调用：

```powershell
$env:ACC_DB = "prototype/.demo-v03/trial.db"
$env:ACC_MCP_TOKEN = "<your-token>"
npx -y supergateway --stdio "prototype\.demo-v03\run_acc_mcp.cmd" `
  --outputTransport streamableHttp --host 127.0.0.1 --port 8765 `
  --apiKey $env:ACC_MCP_TOKEN `
  --tools acc_status --tools acc_resume --tools acc_agent_list `
  --tools acc_approval_list --tools acc_wake_list --tools acc_work_create `
  --tools acc_approval_request --tools acc_approval_decide `
  --tools acc_node_heartbeat --tools acc_wake
python prototype\acc_host.py tools
python prototype\acc_host.py status --work W-1
```