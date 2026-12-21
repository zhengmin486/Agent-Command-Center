# ACC 远程 MCP 的 OAuth 2.1 接入（v0.10 本地 Phase 1）

状态：**本地版已实现并跑通自动化测试；主仓库默认仍只监听 `127.0.0.1`。公网入口只在云主机副本上用 Pinggy 临时隧道做过试点（见 `docs/DOUBAO_CLOUD.md`）；固定 HTTPS 入口、限流与真实 ChatGPT 连接器装载尚未完成/未验证。**

## 0. 公网与宿主接入状态矩阵（2026-12-22 统一口径）

| 能力 | 状态 | 证据 / 说明 |
| --- | --- | --- |
| 本地 OAuth 2.1 + Streamable HTTP MCP（`127.0.0.1`） | 已验证 | `prototype/test_acc_oauth.py` 本地客户端流程（当前环境缺 `httpx2` 时该套件需先补依赖） |
| 静态 Bearer connector token（sha256 存储、可撤销、scope/Work allowlist/过期） | 已实现并合并到主仓库 | `acc oauth connector-token`、`acc_oauth.issue_connector_token()`；云主机副本实测调用 12 个只读工具 |
| 多 coordinator 映射（`chatgpt` / `doubao-cloud`）与 Host allowlist（含 `public_url`） | 已实现并合并到主仓库 | `acc_oauth.COORDINATOR_PROFILES`、`acc_mcp_http._transport_security()` |
| Pinggy 临时公网 HTTPS 隧道 + 豆包自定义连接器 | 临时试点已验证 | 云主机副本 `cloud-run/`；URL 临时、不固定 |
| 固定 HTTPS 入口 / 固定域名 | 未验证 | 需固定 tunnel/域名与连接器侧配置后联调 |
| 真实 ChatGPT 连接器装载 | 未验证 | 需公网 HTTPS 入口与 ChatGPT 侧连接器配置 |
| 限流 / 公网防暴力枚举 | 未实现 | 公网长期运行前必须补齐 |
| 多用户登录 / 租户隔离 | 未实现（当前定位个人自托管） | 不在本阶段范围 |

## 1. 范围与边界

本阶段只做本地闭环：

- ACC 同时作为 **OAuth 2.1 Authorization Server** 与 **Resource Server**；协议端点复用官方 MCP Python SDK（`mcp>=2.4,<3`）的 OAuth 实现，不手写授权码/PKCE 协议。
- 主仓库默认只监听 `127.0.0.1`；`serve` 自身不创建隧道。公网访问依赖外部隧道（云主机副本用 Pinggy 临时隧道试点）或固定 HTTPS 反向代理，并需显式传入 `--public-url` 以启用对应 Host allowlist。
- `/mcp` 只暴露 **12 个只读协调工具**；不暴露 `approval:decide`、`wake`、`node:*`、`executor:*`、`work:accept`、`artifact:verify`、`session.message`。
- ChatGPT 固定映射到预置的 `chatgpt` Agent（`role=coordinator`、`formats=mcp`）；客户端注册不等于授权。
- 不透明 access/refresh token 只保存 sha256 哈希；不保存明文 token。
- CIMD 优先，DCR 作为兼容兜底；两者都必须经过一次性配对码 + 当前聊天里用户明确回复「批准/拒绝」后才产生 grant。
- 工作项读取默认最小权限：批准时未用 `--work` 指定 Work 时，该 grant 的 `allowed_work_ids` 为空，不返回任何 Work 数据。

未包含（后续阶段）：协调写入（创建/更新 Work、dispatch request、result submit）、`session.message`、固定公网 HTTPS/TLS 入口与长期隧道、限流/多用户登录等。临时公网隧道试点与 connector token 实测见 `docs/DOUBAO_CLOUD.md` 与上方状态矩阵。

## 2. 本地启动

```powershell
# 1) 初始化 ACC 数据库（已有库可跳过）
python prototype\acc.py init

# 2) 启动本地 OAuth 2.1 + Streamable HTTP MCP（默认 127.0.0.1:8765）
python prototype\acc.py oauth serve --host 127.0.0.1 --port 8765
```

启动后：

| 地址 | 用途 |
|---|---|
| `http://127.0.0.1:8765/mcp` | 受保护的 Streamable HTTP MCP（`/mcp` 路径；JSON 响应，无状态） |
| `/.well-known/oauth-protected-resource` 与 `/.well-known/oauth-protected-resource/mcp` | RFC 9728 Protected Resource Metadata |
| `/.well-known/oauth-authorization-server` | RFC 8414 Authorization Server Metadata |
| `/authorize` | OAuth 授权入口（SDK 路由），校验后跳转到 `/oauth/consent/<request_id>` |
| `/oauth/consent/<request_id>` | 只展示请求与一次性配对码的页面；不提供直接批准按钮 |
| `/oauth/consent/<request_id>/status` | 浏览器轮询状态；批准/拒绝后返回跳回客户端的 URL |
| `/token` | 授权码换 token / refresh token 轮换（校验 PKCE S256） |
| `/revoke` | RFC 7009 撤销 |
| `/register` | DCR 兜底（可用 `--disable-dcr` 关闭） |
| `/healthz` | 本地存活检查 |

本地 issuer 是 `http://127.0.0.1:<port>`（仅 loopback HTTP 被 SDK 接受）；未来公网入口需要 HTTPS 与固定域名。

## 3. 完整授权流程（本地/未来公网一致）

1. MCP 客户端访问 `/mcp`，无 token 时得到 `401` 与 `WWW-Authenticate: Bearer resource_metadata="<base>/.well-known/oauth-protected-resource/mcp"`。
2. 客户端读取 Protected Resource Metadata 与 Authorization Server Metadata。
3. **CIMD 优先**：`client_id` 是 HTTPS URL，ACC 拉取该 URL 的客户端元数据文档并校验：
   - `client_id` 与 URL 完全一致；
   - `redirect_uris` 精确匹配、不含 fragment；
   - `token_endpoint_auth_method=none`（公共客户端 + PKCE S256）；
   - `grant_types` 包含 `authorization_code`（可选 `refresh_token`）。
   - 默认拒绝 localhost/私网/链路本地/云元数据等地址；禁止重定向；限制超时 5s、响应体 64KB；缓存元数据（默认 1h）；`redirect_uris` 变化时撤销旧 token/grant 并要求重新批准。
   - 本地测试可用 `ACC_OAUTH_ALLOW_LOOPBACK_CIMD=1` 临时放开 loopback HTTP；**不要在生产/公网环境设置**。
4. **DCR 兜底**：`POST /register` 注册的客户端初始状态为 `pending`，`agent_id` 为空；不能仅凭注册换 token。
5. 客户端跳转 `/authorize`（含 PKCE S256、`redirect_uri`、`scope`、`resource`）；SDK 校验客户端、redirect URI、scope、resource 后创建待批准请求并跳转 `/oauth/consent/<request_id>`。
6. 授权页展示客户端、回调地址、申请 scope、资源、有效期和一次性配对码；刷新页面会轮换配对码并让旧码失效。
7. 用户在**当前豆包聊天**中把配对码交给 ACC；Agent 先查看摘要，再在用户明确回复后记账：

```powershell
python prototype\acc.py oauth pending --code ABCD-EFGH
# 用户明确回复「批准」或「拒绝」后：
python prototype\acc.py oauth reply --code ABCD-EFGH --reply "批准" --work W-1
```

`--work` 可重复；未提供则不允许任何工作项。`--reply` 只接受明确的批准/拒绝词（复用 `approval reply` 的严格解析），不接受“批准，顺便 …”这种混合句。

8. 批准后：
   - 必要时创建 `chatgpt` Agent（若同名 Agent 已存在但 role 不是 `coordinator`，拒绝覆盖）；
   - 客户端状态变为 `approved` 并绑定 `chatgpt`；
   - 创建 grant（scope + `allowed_work_ids`）、一次性授权码（默认 5 分钟）和短时 `redirect_url`；
   - 浏览器状态轮询拿到 `redirect_url` 后跳回客户端。
9. 客户端用 `authorization_code` + `code_verifier` 调 `/token`；SDK 校验 PKCE S256、redirect URI 精确匹配、授权码一次性；ACC 签发不透明 access token（默认 15 分钟）与 refresh token（默认 30 天）。
10. 后续 `/mcp` 请求携带 `Authorization: Bearer <access_token>`；每次请求校验 token 未过期/未撤销、audience/resource 匹配、grant 与 client 状态有效，再从 grant 读取最新 `allowed_work_ids`。

### 撤销

```powershell
python prototype\acc.py oauth grants
python prototype\acc.py oauth revoke --grant G-1 --reason "停止 ChatGPT 授权"
```

撤销 grant 立即把其全部 access/refresh token 标记撤销；下一次 `/mcp` 请求返回 401。客户端 `/revoke` 端点也可按 RFC 7009 撤销。

## 4. 只读工具与 Scope

| 工具 | 必需 scope | 说明 |
|---|---|---|
| `acc_status` | `core:read` | 授权范围内 Work、待审批、Node 总览 |
| `acc_agent_list` | `agent:read` | Agent 角色/能力/配额（不返回唤醒命令） |
| `acc_adapter_matrix` | `core:read` | 四层能力矩阵，可按 agent 过滤 |
| `acc_session_list` | `session:read` | Session 列表，可按 agent 过滤 |
| `acc_work_list` | `work:read` | 仅返回 `allowed_work_ids` 内的 Work |
| `acc_work_show` | `work:read` | Work + Attempt/Handoff/审批摘要 |
| `acc_attempt_list` | `work:read` | 指定授权 Work 的 Attempt |
| `acc_attempt_show` | `work:read` | 授权范围内 Attempt + 最近事件 |
| `acc_artifact_list` | `artifact:read` | 授权范围内产物，可按 work 过滤 |
| `acc_artifact_show` | `artifact:read` | 产物登记/核验状态 |
| `acc_handoff_list` | `handoff:read` | 授权范围内交接包摘要 |
| `acc_handoff_show` | `handoff:read` | 交接包完整 payload |

越权行为：

- 缺少工具所需 scope：工具调用返回 `insufficient_scope` 错误（不泄露数据）。
- 请求的 Work 不在 `allowed_work_ids`：返回 `work_not_allowed` 错误。
- 每次工具调用成功/失败都写入 `remote_audit`（actor、client_id、grant_id、tool、scope、work_id、allowed、ok、detail）；不记录 token 或授权码。

## 5. 数据表（由 `acc.py` SCHEMA 自动创建）

| 表 | 作用 |
|---|---|
| `oauth_clients` | CIMD/DCR 客户端元数据快照、redirect_uris、状态（pending/approved/revoked）、映射的 agent_id |
| `agent_grants` | 用户批准的 grant：scopes、allowed_work_ids、状态、撤销原因 |
| `oauth_auth_requests` | 待批准/已决定的授权请求、配对码哈希、PKCE challenge、state、resource、issuer、短时 redirect_url |
| `oauth_codes` | 授权码哈希、PKCE、redirect_uri、resource、过期/使用时间、对应 request_id |
| `oauth_tokens` | access/refresh token 哈希、grant、scope、resource、过期/撤销、refresh 轮换链 |
| `oauth_consents` | 用户在聊天中批准/拒绝的摘要、decided_by=user、via=chat、原话 |
| `remote_audit` | OAuth 与 MCP 调用审计 |

## 6. 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `ACC_DB` | `~/.acc/acc.db` | ACC 数据库路径 |
| `ACC_OAUTH_ACCESS_TTL_SECONDS` | `900` | access token 有效期 |
| `ACC_OAUTH_REFRESH_TTL_SECONDS` | `2592000` | refresh token 有效期（30 天） |
| `ACC_OAUTH_PAIR_TTL_SECONDS` | `600` | 配对码/待批准请求有效期 |
| `ACC_OAUTH_CODE_TTL_SECONDS` | `300` | 授权码有效期 |
| `ACC_OAUTH_CIMD_TTL_SECONDS` | `3600` | CIMD 元数据缓存时间 |
| `ACC_OAUTH_ALLOW_LOOPBACK_CIMD` | 未设置 | 仅测试：允许 loopback HTTP 的 CIMD URL；不要用于公网 |

## 7. 安全边界与已知限制

- **本地个人工具边界**：服务默认只监听 `127.0.0.1`，`serve` 拒绝绑定非 loopback 地址；DCR 端点和客户端记录依赖本机数据库安全。
- **DCR 机密客户端**：SDK 的 DCR 可能为 `client_secret_post/basic` 客户端生成 `client_secret`，当前保存在本地 `oauth_clients.client_secret` 以支持 SDK 客户端认证；公共客户端（CIMD 默认、DCR 指定 `none`）不使用 secret。
- **CIMD SSRF**：校验 URL scheme、DNS 解析结果与连接对端地址，禁止重定向、限制响应大小/超时；DNS rebinding 属于尽力防护，公网部署时建议再加域名 allowlist 与网络层出口限制。
- **没有限流**：本地版未实现 `/authorize`、`/token`、`/register` 的速率限制与二维码暴力枚举防护；公网化前必须补上。
- **真实 ChatGPT 未联调**：当前只由本地 MCP 客户端（官方 MCP Python SDK `Client` + OAuth HTTP 流程）验证；ChatGPT 网页/Android 连接器需要公网 HTTPS 入口后另行接入。
- **授权页页面刷新**：刷新授权页会轮换配对码；用户应复制最新页面上的码。
- **授权码/redirect_url**：批准后 `redirect_url` 仅在短时内保存，授权码兑换成功或超过授权码 TTL 后清理。

## 8. 测试

```powershell
python prototype\test_acc_oauth.py -v
```

覆盖：metadata、CIMD 安全校验与完整授权码 + PKCE 流程、DCR 初始 pending 与批准后映射 `chatgpt`、配对码一次性与拒绝流程、refresh 轮换与重用检测、CLI grant 撤销与 `/revoke`、scope 限制、Work allowlist 越权、12 个 MCP 工具、审计不含明文 token。

## 9. ChatGPT 接入试点：OpenAI Secure MCP Tunnel（2026-12-21）

选定路线：保留 ACC 本地 OAuth 2.1 授权层，把 **OpenAI 官方 `openai/tunnel-client`** 作为传输层；不把 ACC 改为固定 Bearer，也不把 ChatGPT 变成管理员。

```text
ChatGPT Connector（Connection: Tunnel）
  → OpenAI Secure MCP Tunnel 控制面（仅出站长连接）
  → Sora 本机 tunnel-client
  → http://127.0.0.1:8765/mcp（ACC OAuth 2.1 保护的只读 MCP）
```

### 已完成的本地验证

- 已下载并校验官方 `tunnel-client v0.0.23`（Windows amd64，SHA256 与 GitHub release 一致 `9a6916c...5e36`），安装在 `C:\Users\<user>\.acc\tools\tunnel-client\v0.0.23\tunnel-client.exe`（含同目录 `cloudflared.exe`）。二进制不在 ACC 仓库内。
- `tunnel-client doctor --explain` 针对 ACC 本地服务全部通过关键项：
  - `mcp_server_reachable`：`HTTP 401 from http://127.0.0.1:8765/mcp`
  - `oauth_metadata`：`HTTP 200 from http://127.0.0.1:8765/.well-known/oauth-protected-resource/mcp`
- `tunnel-client dev proxy`（本地内存控制面，不连接 OpenAI）启动时对 ACC 的探测日志显示：`POST /mcp 401`、`GET /.well-known/oauth-protected-resource/mcp 200`、`GET /.well-known/oauth-authorization-server 200`。
- 尚未完成：真实 OpenAI 控制面连接、ChatGPT Connector 创建、ChatGPT 浏览器授权与工具调用联调——需要 Sora 本机存在 `CONTROL_PLANE_TUNNEL_ID` 与 runtime API key，且 OpenAI Platform 组织具备 Tunnels 权限。

### 需要用户在本机准备（不要把 key 发到聊天）

1. 在 OpenAI Platform 组织页面确认/创建 Tunnel，并获取 `tunnel_...` ID（需要 Tunnels Read + Manage 才能创建；运行需要 Read + Use）：
   - `https://platform.openai.com/settings/organization/tunnels`
   - `https://platform.openai.com/settings/organization/api-keys`（创建 Restricted **runtime** API key，权限 Tunnels Read + Use；不需要 Admin key）
2. 把非敏感的 tunnel ID 写入 Sora 本机文件：

```powershell
New-Item -ItemType Directory -Force "$HOME\.acc\tunnel-client" | Out-Null
Set-Content -Encoding ascii "$HOME\.acc\tunnel-client\tunnel-id.txt" "tunnel_<32位或带4位命名空间的ID>"
```

3. 把 runtime key 写入 Sora 本机文件（或设置环境变量 `CONTROL_PLANE_API_KEY`；推荐文件引用，不进入 profile 明文）：

```powershell
# 从安全位置复制到本机文件，自行确保文件权限；本助手不会打印 key
Set-Content -NoNewline "$HOME\.acc\tunnel-client\runtime.key" "<runtime key>"
```

### 启动顺序

```powershell
# 终端 1：ACC 本地 OAuth + 只读 MCP（保持运行）
python prototype\acc.py oauth serve --host 127.0.0.1 --port 8765

# 终端 2：生成 profile 并本地预检（不改状态，不连控制面业务）
python prototype\acc_tunnel.py setup
python prototype\acc_tunnel.py doctor

# 预检通过后启动常驻隧道守护进程（保持运行）
python prototype\acc_tunnel.py run
```

`acc_tunnel.py` 生成的 profile 位于 `%USERPROFILE%\.acc\tunnel-client\acc-local.yaml`，其中 `api_key` 使用 `file:` 引用（若用环境变量则是 `env:CONTROL_PLANE_API_KEY`），`mcp.server_urls` 指向 `http://127.0.0.1:8765/mcp`，健康检查监听 `127.0.0.1:8767`；可用 `python prototype\acc_tunnel.py show-profile` 查看（无明文凭据）。

### ChatGPT 侧

- 先保持 `oauth serve` 与 `acc_tunnel.py run` 同时运行，再在 ChatGPT 桌面网页版打开 `https://chatgpt.com/#settings/Connectors`，创建/配置连接器，连接方式选择 **Tunnel** 并选中上述 tunnel（具体菜单以当前 ChatGPT 页面为准）。
- 浏览器被引导到 ACC 授权页 `http://127.0.0.1:8765/oauth/consent/<request_id>` 时，复制页面上的**一次性配对码**到当前豆包聊天；由用户在聊天里明确回复「批准」或「拒绝」后，Agent 运行：

```powershell
python prototype\acc.py oauth pending --code <配对码>
python prototype\acc.py oauth reply --code <配对码> --reply "批准" --work W-1
```

- 批准后浏览器跳回 ChatGPT；之后 ChatGPT 以 `chatgpt`（`coordinator`）身份、只读 scope 和 `--work` 白名单访问 ACC。没有 `--work` 的授权不能读任何 Work。

### 安全与已知限制

- 需要 OpenAI Platform 组织的 Tunnels 能力（权限模型为组织级；runtime key 只需 Tunnels Read + Use，Admin key 不要交给守护进程）。`tunnel-client` 提供的是出站长连接到 OpenAI 控制面，不需要在 ACC 上开放公网入站端口。
- **授权服务器本身不会被隧道自动代理**：ACC 的 `/authorize` 在 `http://127.0.0.1:8765`，因此当前只适用于“在运行 ACC 的同一台 Sora 机器上用桌面浏览器完成 ChatGPT 授权”；ChatGPT 手机端发起授权会访问手机自己的 `127.0.0.1`，无法完成。要支持手机端，需要后续给授权服务器一个公网 HTTPS 地址（Phase 2，另行设计），不要用固定 Bearer 绕过。
- `tunnel-client` 仍是 0.0.x 官方早期版本；升级时重新校验 SHA256 并在 `acc_tunnel.py` 中更新默认路径/版本。
- 不要将 `runtime.key`、`CONTROL_PLANE_API_KEY`、OAuth token 或授权码发到聊天、写进仓库或日志；撤销授权仍用 `python prototype\acc.py oauth revoke --grant G-n`。