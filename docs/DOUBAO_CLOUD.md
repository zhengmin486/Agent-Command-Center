# 豆包云端接入 ACC（云主机部署说明）

日期：2026-12-21（UTC+8）
部署副本：`~/acc-cloud`（基于本地 `3b0c0ef` / v0.10 归档）

> 状态口径统一：公网/宿主接入的完整状态矩阵见 `docs/MCP_OAUTH.md` 第 0 节。本文件记录的是**云主机副本 + Pinggy 临时隧道**的试点实测；相关代码改动（多 coordinator、`issue_connector_token`、`_transport_security`）已合并进本地主仓库，但固定 HTTPS 入口、限流与真实 ChatGPT/豆包长期装载仍未验证。主仓库默认仍只监听 `127.0.0.1`。

## 1. 当前状态

云主机副本已完成并实测通过：

- 公网 HTTPS MCP 入口（Pinggy 临时隧道）→ 云主机 `127.0.0.1:8765` 的 ACC OAuth 2.1 + Streamable HTTP MCP。
- `doubao-cloud` 独立 coordinator Agent（显示名「豆包（云端）」，product `Doubao`），不占用本地 reviewer `doubao` 身份。
- 签发可撤销的静态 Bearer connector token（client `connector:doubao-cloud`，Grant `G-1`），绑定：
  - MCP resource：`<当前公网地址>/mcp`
  - scopes：6 个只读 scope（`core:read`、`agent:read`、`session:read`、`work:read`、`handoff:read`、`artifact:read`）
  - Work allowlist：`W-1`（云端豆包接入自检）
  - 有效期：30 天（至 2027-01-20）
- 通过公网 HTTPS MCP 实际调用了 12 个工具 / `acc_status` / `acc_work_list` / `acc_work_show` / `acc_agent_list`；未认证请求返回 401。
- `remote_audit` 与 `events` 可追溯（含 `oauth.connector_token_issued`、工具调用），数据库与日志不保存明文 token。

当前运行数据都在 `cloud-run/`（不在文档里保存 token）：

- 数据库：`cloud-run/acc.db`
- 当前公网地址：`cloud-run/public_url`
- 凭证文件：`cloud-run/connector.json`（chmod 600，包含一次性展示的明文 token）
- 日志：`cloud-run/logs/acc-mcp.log`、`cloud-run/logs/pinggy.log`

## 2. 豆包工作配置

豆包工作桌面端「新建自定义连接器」当前只提供 HTTP 与自定义 Headers，不支持 OAuth 授权 UI，因此使用 connector token：

| 字段 | 值 |
| --- | --- |
| 服务器名称 | `ACC（云主机）` |
| 传输类型 | HTTP / Streamable HTTP |
| 服务器 URL | `<cloud-run/public_url 中的地址>/mcp` |
| 自定义 Header | `Authorization: Bearer <cloud-run/connector.json 中的 token>` |

配置后先在豆包对话里让它调用 `acc_work_list` 或 `acc_work_show W-1` 验证；确认能读到且只读到 `W-1`。

> connector token 等同访问凭证，不要提交到 Git 或发到公共聊天；需要撤销时随时执行第 4 节命令。

## 3. 启动与恢复（云主机）

```bash
cd ~/acc-cloud

# 启动/复用 Pinggy 隧道 + ACC MCP（首次会自动初始化数据库）
deploy/cloud/doubao_mcp.sh start

# 查看状态（不会打印 token 明文）
deploy/cloud/doubao_mcp.sh status

# 重新签发 token（轮换；旧 token 立即失效）
deploy/cloud/doubao_mcp.sh issue-token --work W-1 --ttl-days 30

# 停止
deploy/cloud/doubao_mcp.sh stop
```

**注意当前入口是临时隧道**：Cloudflare quick tunnel 在该云主机返回 503，改用 Pinggy 免费隧道（60 分钟租约，重连后 URL 会变化）。公网地址一变，旧 token 的 resource 绑定就失效，必须重新 `issue-token` 并把新 token 填回豆包连接器。云主机沙箱重启也可能丢失进程；需要长期稳定接入时，应改用固定域名 + Cloudflare named tunnel / frp / Tailscale 等不受 60 分钟租约影响的入口，再固定签发 token。

## 4. 撤销与轮换

```bash
# 查看授权
ACC_DB=cloud-run/acc.db python3 prototype/acc.py oauth grants

# 立即撤销（token 立即 401）
ACC_DB=cloud-run/acc.db python3 prototype/acc.py oauth revoke --grant G-1 --reason "停止豆包接入"

# 重新签发（同一 Agent 只保留最新 connector token）
ACC_DB=cloud-run/acc.db python3 prototype/acc.py oauth connector-token \
  --agent doubao-cloud --work W-1 --ttl-days 30 \
  --public-url "$(cat cloud-run/public_url)" --format json > cloud-run/connector.json
chmod 600 cloud-run/connector.json
```

## 5. 本次云端副本的代码改动

以下改动最初在云主机 `acc-cloud` 副本上完成，后续已合并回本地主仓库（本地 `prototype/acc_oauth.py`、`acc_mcp_http.py`、`acc.py` 已包含多 coordinator、`issue_connector_token`、`_transport_security` 与 `oauth connector-token`）：

- `prototype/acc_oauth.py`
  - 支持多协调 Agent：`COORDINATOR_PROFILES` 增加 `doubao` / `doubao-cloud`；`record_chat_reply(..., agent_id=...)`；OAuth provider 校验客户端绑定的 agent，`load_access_token` 校验 coordinator role。
  - 新增 `issue_connector_token()`：为仅支持自定义 Authorization 头的宿主签发可撤销、带 scope / Work allowlist / 有效期 / 审计的静态 Bearer token；仅保存 sha256；重签自动撤销旧 grant/token。
  - 移除硬编码 ChatGPT 文案。
- `prototype/acc_mcp_http.py`
  - `_call_tool` 改为校验数据库中的 coordinator role，不再只允许 `chatgpt`。
  - 新增 `_transport_security()`：DNS rebinding Host allowlist 同时包含本机与 `public_url` 的公网 hostname（含 `:*` 端口变体），公网域名访问不再 421，非法 Host 仍拒绝。
- `prototype/acc.py`
  - `oauth reply` 新增 `--agent`（默认 `chatgpt`，豆包可用 `doubao-cloud`）。
  - 新增 `oauth connector-token` CLI。
- `prototype/test_acc_oauth.py`
  - 新增 3 个测试：connector token 的 scope / Work allowlist / 重签轮换 / 撤销 / 审计；OAuth 流程映射到自定义 coordinator 且不覆盖本地 reviewer；公网 Host 放行与非法 Host 421。
  - 全量 7 个 OAuth 测试通过（`python3 prototype/test_acc_oauth.py`）。

另外：云主机 Python 环境原先安装 `mcp 1.30.0`，不满足 `prototype/requirements.txt` 的 `mcp>=2.4,<3`；已用 `python3 -m pip install --user -U "mcp>=2.4,<3"` 安装 `mcp 2.4.0`（同时升级 pydantic 等依赖，云主机可正常导入和运行）。

## 6. OAuth 2.1 路径（供支持 OAuth 的豆包开放平台插件/后续宿主）

ACC 侧已同时保留标准 OAuth 2.1 端点与元数据：

- `/.well-known/oauth-protected-resource/mcp`
- `/.well-known/oauth-authorization-server`
- `/authorize`、`/token`、`/register`（CIMD 优先、DCR 兜底）
- 配对码 + 当前聊天批准：`acc oauth pending --code <配对码>` → `acc oauth reply --code <配对码> --reply "批准" --work W-1 --agent doubao-cloud`

当前豆包工作「自定义连接器」表单没有 OAuth 授权入口，因此现阶段以 connector token 接入；如果后续采用支持 OAuth 2.1 的豆包插件/宿主，可直接走上述标准流程，不需要再改 ACC。