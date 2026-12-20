# 开源参考调研（2026-12-20）

目的：为 ACC 的“低开销协调”与“跨 Agent 接续”找可借鉴的开源模式。没有发现完整覆盖 ACC 定位（跨宿主 Agent + 免费额度约束 + 突发失效交接）的项目，以下是按用途拆分的参考。星数为 2026-12-20 查询结果，仅作热度参考。

## 1. 同题小项目（交接包 / 检查点）

| 项目 | 要点 | 可借鉴 | 注意 |
|---|---|---|---|
| [agent-checkpoint-mcp](https://github.com/DiegoWare/agent-checkpoint-mcp)（MIT） | SQLite + MCP；`save_checkpoint` 存 plan/步骤/已完成/剩余；SessionStart / PreCompact 钩子自动注入 | 极简 schema；钩子自动注入 | 依赖 Agent 主动调用；项目很新 |
| [agent-session-resume](https://github.com/hacktivist123/agent-session-resume)（MIT） | 从各编码 Agent 的会话记录重建进度并输出下一步 | 输出结构；各平台会话文件发现规则 | 从 transcript 重建上下文代价高，不作 ACC 主路径 |
| [cross_agent_session_resumer (casr)](https://github.com/Dicklesworthstone/cross_agent_session_resumer)（MIT） | 跨 17 家编码 Agent 的统一会话模型与格式互转；原子写入、回读校验 | 统一会话 IR；回读验证 | 搬运完整会话会加重接手方定位成本 |
| [session-handoff](https://github.com/kingju1c3/session-handoff)（Skill） | 交接契约：版本/摘要校验；声明 lossless verified / degraded / blocked | 对不确定性与降级状态诚实标注 | 文档偏长，只取概念 |

## 2. 长程 Agent 控制面 / 循环工程（架构最值得看）

- [LoopX](https://github.com/loopx-project/loopx)（Apache-2.0，约 6.9k★）：宿主无关的控制面，本地 SQLite 管理 Goal / Todo / claims leases / evidence / quota / recovery；`quota should-run`、`todo claim`、`refresh-state`；渐进式上下文投递把首读进入量压到 3%–5%。**ACC 最应参考的对象模型与“压缩上下文入口”思路**；体量大，不整体引入。
- [LongHorizon-Harness](https://github.com/AMAP-ML/LongHorizon-Harness)（MIT，约 1.9k★）：Manager / Executor / Auditor 三角色，fresh context 执行有界一步，只有经过独立核验的结果才进入可信进度；每次运行落盘状态、事件流、审计报告与轨迹。**可借鉴“仅可信状态算进度”与每轮重建状态**；三角色每轮验证成本高，且原生 Windows 不支持（需 WSL2），只用于高失败风险任务。
- [Gas Town](https://github.com/gastownhall/gastown)（MIT，约 19.2k★）：多 Agent 工作区管理器；git worktree Hook 持久化工作状态，Witness 巡检卡死并触发 handoff，`gt seance` 查前任会话，`scheduler.max_polecats` 限并发防限流。**可借鉴卡死检测 → handoff、并发上限、git worktree 持久化**；整体设施偏重，不直接搬。

## 3. 单 Agent 事件溯源与会话恢复

- [OpenHands](https://github.com/OpenHands/OpenHands)（MIT，约 95.9k★）：Agent 无状态，全部交互写入不可变追加事件日志；状态由事件累积；支持 stop/resume 与上下文压缩摘要事件。可借鉴 Action/Observation 事件划分、内部事件与模型可见事件分离；v0.1 不做全量重放。
- [Gemini CLI](https://github.com/google-gemini/gemini-cli)（Apache-2.0，约 110k★）：修改文件的工具调用前，在 `~/.gemini/history/<project_hash>` 的**影子 Git 仓库**打快照，并保存对话历史与待执行工具调用；`/restore` 恢复；`/resume` 会话浏览器与命名检查点。**对应“执行方不知情时也能被动留痕”**，启发了 `acc snapshot`。
- [Codex CLI](https://github.com/openai/codex)（Apache-2.0，约 139k★）：会话以 JSONL rollout + SQLite 元数据双存储；支持 `/resume`、`codex exec resume`、fork。可借鉴事件流文件 + 元数据索引；也是后续 Managed 接入目标。
- [Aider](https://github.com/Aider-AI/aider)（Apache-2.0，约 4 万+★）：Git 为唯一真相源，每次 AI 修改自动提交并生成 commit message。印证“里程碑提交即天然检查点”，避免额外状态维护税。

## 4. 免费额度、协议与接入惯例

- [OmniRoute](https://github.com/cheaper-inference/OmniRoute)（MIT，约 95k★）：聚合免费模型与提供商，配额感知 fallback 路由，OpenAI 兼容端点。可借鉴 quota-aware fallback；但它是 API Key 网关，管不到 Cursor / WorkBuddy 的宿主内建额度。
- [LiteLLM](https://github.com/BerriAI/litellm)（约 65k★）：AI 网关的成本跟踪、预算/限流、负载均衡与 fallback，可借鉴预算账本。
- [A2A](https://github.com/a2aproject/A2A)（Apache-2.0，Linux Foundation）：Agent Card、任务生命周期、Artifact、流式/webhook。ACC 暂不实现协议，但对象命名可向其对齐。
- [Agent Client Protocol (ACP)](https://github.com/agentclientprotocol/agent-client-protocol)（Apache-2.0，约 4.9k★）：IDE 与 Agent 的 stdio JSON-RPC，含 session 新建/恢复/分叉、权限桥接、上下文用量更新；对未来 Managed 适配层有参考价值。
- [AGENTS.md](https://github.com/agentsmd/agents.md)（约 26k★）：编码 Agent 通用的仓库级说明文件约定。可在目标项目 AGENTS.md 写一句“接手前先读 `.acc/resume.md`”，无需每家装 Skill。
- 持久化执行引擎：[Temporal](https://github.com/temporalio/temporal)（MIT，约 25k★）、[Restate](https://github.com/restatedev/restate)（约 4.9k★，BSL 1.1 四年后转 Apache）、[DBOS](https://github.com/dbos-inc/dbos-transact-py)（约 1.8k★，数据库作为编排后端）。只借“步骤日志、确定性重放、幂等键”语义，v0.1 不引入运行时；另可参考 Pydantic AI 对“Durable execution is not storage”和 `StepPersistence` 的区分。

## 5. 落到 ACC v0.1 的取舍

| 借鉴点 | 来源 | 在 v0.1 的落法 |
|---|---|---|
| 渐进式上下文入口 | LoopX、agent-session-resume | `acc resume --work W` 精简输出（约 1–2 KB）+ 可写 `.acc/resume.md` |
| 写前日志 / 结构化进度 | LoopX、LongHorizon | `attempt progress --done/--next/--blocked`，只要求里程碑级 |
| 被动留痕 | Gemini CLI 影子 Git、agent-checkpoint-mcp | `acc snapshot` 记录 HEAD/dirty/diffstat；不要求执行方配合 |
| 仅可信状态算进度 | LongHorizon-Harness | Artifact 区分 `registered / verified / rejected`；交接包明确标注 |
| Git 即检查点 | Aider、Gemini CLI | 建议小里程碑 git commit；ACC 直接读仓库事实，不另建状态税 |
| 配额感知路由 | OmniRoute、LiteLLM | `agent quota` + `route` 过滤不可用执行者 + 拒派不可用接手者 |
| 主动拉取与仓库指路 | AGENTS.md | 接手方 `acc resume` 拉取；目标项目 AGENTS.md 指向 `.acc/resume.md` |
| 协议对象对齐 | A2A、ACP | 保留 Work / Attempt / Artifact / Handoff 语义，协议实现后置 |
## 6. 增补（2026-12-21）：远程宿主 / 审批中介 / 唤醒

目的：为 v0.2 的 Node / Approval / Wake 薄片与后续远程拓扑找实现参考。查到的项目可分为三层；结论是“执行机常驻 connector + 主动出站连接 + 控制面/中继 + 工具级审批 + 设备配对”已经成为常见模式，ACC 不需要自创。

### 6.1 直接可参考的远控 / 宿主项目

| 项目 | 许可证 | 实现思路 | ACC 可借鉴 | 注意 |
|---|---|---|---|---|
| [Omnara](https://github.com/omnara-ai/omnara) | Apache-2.0 | API + Postgres 事件日志 + 无状态 workers；每台机器运行 `omnarad` daemon，**只主动出站连接**，不需要入站端口或 SSH key；工具权限 run/ask/block，ask 时暂停等批准；提供 MCP server 让其他 Agent 启停/管理 Agent。 | 与“ACC Core 常开 + Sora Node 出站”拓扑几乎同构；审批/配额入状态机；机器作为工具。 | 不照搬其完整 agent loop、模型调用与 Postgres+Redis+worker 重栈。 |
| [Happy](https://github.com/slopus/happy) | MIT | 手机/Web + CLI + relay + 常驻 daemon；QR 配对、密钥对认证、E2E relay；手机推送并从锁屏批准权限；daemon 支持无终端时从手机 spawn/manage 会话；支持 Codex/Gemini/ACP CLI，带 OS 沙箱与多档权限模式。 | 移动端远控 UX、配对/加密/daemon 模式；可研究 `happy-cli` / `happy-server`。 | 它是 coding agent 远控，不是多 Agent 协调器。 |
| [TaroBird](https://github.com/cloveric/tarobird) | AGPL-3.0-only | 自托管聊天式 ADE；官方 CLI 作为 Bots；桌面/手机/无头 host；连接支持 LAN、Tailscale、VPS relay、Cloudflare Tunnel；跨主机 Bot 消息按方向授权；Team work 工作流；QR + 8 位码配对；应用层无 E2E（仅 TLS）。 | 最接近“多 Agent + 多主机 + 手机”的完整产品；验证 VPS 也可当 host；跨主机按方向授权。 | AGPL，建议只看设计，不直接复制代码。 |
| [Termopus](https://github.com/Termopus/termopus) | AGPL-3.0 | Rust bridge + Cloudflare Durable Object relay + provisioning API + Flutter app；bridge 主动出站 WebSocket；AES-256-GCM E2E；mTLS 设备证书；QR 配对；手机硬件密钥/生物识别；Allow/Deny/Edit 审批。 | 最小远程链路、配对、设备证书、一次性审批与移动 UI 参考。 | 强绑定 Cloudflare；项目较小，AGPL 不复制代码。 |
| [AgentAPI](https://github.com/coder/agentapi)（已归档） / [OpenCode](https://github.com/anomalyco/opencode) | MIT / MIT | AgentAPI 用统一 HTTP API 包装 Claude Code、Codex、Goose、Aider、Gemini 等，并可作 MCP server 后端让一个 Agent 控制另一个；OpenCode 是单 headless server，`opencode serve` 暴露 OpenAPI 3.1，各端为 client，权限 reply 支持 once/always/reject。 | Sora Node 应做薄适配层；优先 ACP / OpenAPI / MCP / HTTP 包装。 | AgentAPI 已归档，不宜作为长期依赖；OpenCode 本身是 coding agent。 |
| [HumanLayer](https://github.com/humanlayer/humanlayer) / [Agent Control Plane](https://github.com/humanlayer/agentcontrolplane) | Apache-2.0 | HumanLayer 当前是桌面/Web + 每主机 daemon + API + 插件镜像会话；早期 HITL `require_approval()` 阻塞工具调用直到人批准，多渠道。Agent Control Plane 把 Task/ToolCall 持久化，支持人工审批、把人当工具、子 Agent 委派、MCP。 | 审批中介、任务—工具调用—人工审批对象模型。 | Control Plane 为 alpha 且 Kubernetes 化；只借语义。 |

### 6.2 协议与安全模式

- **ACP（Agent Client Protocol）**：`session/request_permission` 在工具调用前发权限请求（允许一次/总是/拒绝；工具类型 read/edit/execute/fetch/other）。可作为 coding agent 审批钩子的统一协议，避免每家自造。参考：<https://agentclientprotocol.com/protocol/overview>。
- **MCP elicitation**：`elicitation/create`（form / URL 模式，accept / decline / cancel）用于服务端向用户要输入或确认；是请求—应答协议，不是完整审批策略/审计系统。参考：<https://modelcontextprotocol.io/specification/2025-06-18/client/elicitation>。
- **HARP**：桌面端规范化 artifact 并哈希 → E2E 到手机 → 展示原文 → 用户用 Ed25519 签名批准（绑定 artifact hash、scope、expiry）→ 桌面端验签/哈希/过期/防重放，失败即 fail closed。v0.2 借鉴其“批准绑定具体动作 + 一次性 + 过期”，不实现完整密码学。参考：<https://harp-protocol.github.io/>。
- **网络层**：[Tailscale](https://github.com/tailscale/tailscale) / [Headscale](https://github.com/juanfont/headscale)（WireGuard mesh + ACL）、[frp](https://github.com/fatedier/frp) / [Cloudflare Tunnel](https://github.com/cloudflare/cloudflared)（反向隧道）、[Supergateway](https://github.com/supercorp-ai/supergateway) / [mcp-proxy](https://github.com/sparfenyuk/mcp-proxy)（stdio MCP ↔ Streamable HTTP/SSE/WebSocket）。v0.2 先不接；v0.3 优先复用。

### 6.3 落到 v0.2 的取舍（已实现）

| 借鉴点 | 来源 | v0.2 落法 |
|---|---|---|
| 执行机常驻 connector、主动出站 | Omnara、Termopus、Happy | 先建 `nodes` 表与 `node heartbeat / bind`；出站连接留给 v0.3 |
| 手机审批与工具级暂停 | Happy、Omnara、HumanLayer | `approval request/list/decide`，待审批进入 `resume` 与 `status` |
| 批准绑定具体动作、过期、一次性 | HARP、Termopus | 动作指纹（规范化 SHA-256）、`--fingerprint` 校验、`expires_at`、`consumed_at/consumed_by` 一次性消费 |
| 审批人分离 | HumanLayer、ACC 既有验收约束 | 请求方/目标 Agent 不得自批；Agent 审批人需 reviewer/both；高风险只能 `--by user` |
| Agent 薄适配与受控唤醒 | AgentAPI、OpenCode、Omnara | 用户 `wake-config` 预设命令；`wake` 默认计划，`--execute` 需已批准审批 + `wake` 能力 + 在线 Node + 可用配额 |
| 许可合规 | — | MIT/Apache-2.0/BSD-3 可学习复用；TaroBird/Termopus 为 AGPL，只看思路 |

**未在 v0.2 实现（v0.3 候选）**：Sora Node 真实出站连接与 relay、设备配对与 TLS/mTLS、端到端加密、remote MCP/HTTPS 入口、手机宿主（豆包移动版）实际装载验证、ACP `session/request_permission` 适配、云主机 Agent 值班 Host。

### 6.4 落到 v0.3 的取舍（已实现的部分）

| 借鉴点 | 来源（许可证） | v0.3 落法 |
|---|---|---|
| 不手写 MCP 协议 | 官方 MCP Python SDK（MIT） | `acc_mcp.py` 用 `MCPServer` 暴露 10 个窄工具、只跑 stdio；`acc_host.py` 与测试用官方 `Client` |
| stdio ↔ Streamable HTTP + 鉴权/白名单 | Supergateway（MIT） | `npx -y supergateway --stdio ... --outputTransport streamableHttp --apiKey ... --tools ...`；不自己写 JSON-RPC/SSE/会话/Bearer 校验 |
| 远程入口最小暴露面 | 官方 SDK + Supergateway | 只暴露 `status/resume/agent_list/approval_*/wake/wake_list/node_heartbeat/work_create` 10 个工具；不暴露完整 CLI、`events`、`wake-config` 或 shell |
| 传输与部署拓扑 | DEC-021 | 先跑通本机 `127.0.0.1:8765` 回环；Tailscale/Headscale、frp/cloudflared、Node 出站连接、设备配对与 E2E 仍后置 |

**未在 v0.3 实现**：真实跨网络验证、Sora Node 主动出站与 relay、设备配对/按角色 token/TLS/mTLS/E2E、手机宿主实际装载（豆包移动版或其他 App 切控制设备）、ACP 审批桥接、云主机 Agent 值班 Host。

## 7. 增补（2026-12-21）：移动审批与签名单次链接

### 7.1 可复用候选

| 项目 | 许可证 | 价值 | v0.4 是否采用 |
|---|---|---|---|
| [irisworks/relaykit](https://github.com/irisworks/relaykit) | Apache-2.0 | 审批请求、签名单次响应链接、Web inbox、Slack/Telegram/Email、detached webhook 唤醒 | 借鉴签名单次链接与 detached 语义；不引入 Node/TS sidecar |
| [loonshoot/agent_vault](https://github.com/loonshoot/agent_vault) | MIT | Express 手机审批页、ngrok 链接、单次 URL、TTL、ntfy、SQLite 审计 | 借鉴手机 H5 页面与单次 token 流程；不照搬其“审批端点无认证”的安全模型 |
| [tuzlu07x/foreman](https://github.com/tuzlu07x/foreman) | MIT | 策略→风险→审批→审计；HMAC 按钮、chat_id/user 白名单、超时拒绝、fail-closed | 借鉴 HMAC 防伪与审批边界 |
| [agentkitai/agentgate](https://github.com/agentkitai/agentgate) | MIT | 自动批准/拒绝/转人工策略、API key scope、MCP 工具、HMAC webhook、React 审批台 | 借鉴权限 scope 与审批模型；栈重，不引入 |
| [openleash/openleash](https://github.com/openleash/openleash) | Apache-2.0 | 单次/动作绑定/短时审批 token、action_hash、PASETO/Ed25519、审计、owner portal | 借鉴 action_hash 绑定与单次消费；v0.4 用标准库 HMAC 实现最小版 |
| [maarkN/remote-harness](https://github.com/maarkN/remote-harness) | MIT | 原生 App + daemon + relay、Noise E2E、QR 配对、Allow/Deny/always allow | 作为后续设备配对/E2E 参考，不搬 Expo 栈 |
| [slopus/happy](https://happy.engineering/mobile-app/) | MIT | 手机远控 + CLI + relay + 推送 + E2E + QR 配对 | 后续真实手机入口参考，不先做原生 App |
| [sriram-2601/cloudpilot-ai](https://github.com/sriram-2601/cloudpilot-ai) | 未声明 LICENSE | PWA 移动审批、Web Push、4 选项审批、QR 配对、Windows 出站 companion | 仅参考产品形态，不复制代码 |
| [YazDevUnit/RemoteAgentApprovalBridge](https://github.com/YazDevUnit/RemoteAgentApprovalBridge) | 未声明 LICENSE | MCP + ASP.NET Core + SignalR + .NET MAUI，Approval/Choice/Free-text/Notification | 仅参考请求类型与移动端交互，不复制代码 |

### 7.2 落到 v0.4 的取舍（已实现）

| 借鉴点 | 来源 | v0.4 落法 |
|---|---|---|
| 不先做原生 App | 参考组合结论 | Python 标准库 `ThreadingHTTPServer` 提供手机 H5 审批页 `acc bridge serve` |
| 签名、单次、短时、动作绑定 | RelayKit / OpenLeash / Foreman | `approval_tokens` 表 + HMAC-SHA256 链接载荷 `approval_id/token_id/nonce/fingerprint/expires_at` |
| GET 只展示、POST 才决定 | Agent Vault / RelayKit 防扫描器思路 | GET 页面不消费 token；POST 才校验并调用 `decide_approval()` |
| 发起方不能自批 | Foreman / AgentGate 权限边界 | `approval link` 仅本机 CLI，不加入 MCP 工具；链接只发给本人 |
| 复用同一审批内核 | ACC v0.2 约束 | 移动审批和 CLI 共用 `decide_approval()`；批准仍一次性消费，执行仍需 `wake --execute` |

**未在 v0.4 实现**：设备配对/二维码/设备 token、TLS/mTLS、E2E、公网 relay、自动推送（ntfy/Telegram/微信/飞书）、真实手机宿主装载验证；也不替代豆包宿主自己的设备授权弹窗。

## 8. 增补（2026-12-21）：攻克桌面授权——复用 Windows 桌面自动化库

### 8.1 问题与路线

豆包移动端请求桌面操控时的「前往电脑版操作 / 手机上不支持当前操作」是宿主 App 的设备权限弹窗，ACC 不模拟、不绕过。v0.5 的路线是：**不要求宿主把桌面权限授予 ACC，而是由用户在 PC 上一次性授权 ACC 本地执行器**；之后桌面授权按一次任务申请（`desktop.task`），用户会话文字批准一次，任务内白名单动作由 PC 本地执行器自动执行（策略绑定指纹、动作上限与有效期，任务可提前关闭）。

### 8.2 可复用候选

| 项目 | 许可证 | 价值 | v0.5 是否采用 |
|---|---|---|---|
| [CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP) | MIT | Windows MCP Server：Click / Type / Screenshot / Snapshot / App 等工具，带桌面控制协调与本地同意机制 | 作为架构与工具边界参考；它要求 Python 3.14+ 且自带本地同意弹窗/较重 MCP 壳，v0.5 不直接引入整套服务 |
| [pywinauto](https://github.com/pywinauto/pywinauto) | BSD-3-Clause | Windows UI Automation / 鼠标键盘 / 按键串，成熟稳定 | **采用**：本地执行器的鼠标点击与按键输入 |
| [Pillow](https://github.com/python-pillow/Pillow) | HPND | `ImageGrab` 桌面截图 | **采用**：`desktop.screenshot` |
| [pywin32](https://github.com/mhammond/pywin32) | PSF | Windows API / 剪贴板 | **采用**：`desktop.type_text` 的 Unicode 剪贴板粘贴 |
| [windows-gui-mcp](https://pypi.org/project/windows-gui-mcp/) | 未核实 | 基于 pywinauto 的语义 UI 自动化（find_element、可重放脚本） | 作为后续窗口/控件语义定位参考；v0.5 先做坐标级最小闭环 |

### 8.3 落到 v0.5 的取舍（已实现）

| 借鉴点 | 来源 | v0.5 落法 |
|---|---|---|
| 不重复写底层输入 | pywinauto / Pillow / pywin32 | `prototype/acc_executor.py` 仅做参数校验、白名单分发与结果记录 |
| 动作参数必须绑定审批 | v0.4 动作指纹 + OpenLeash action_hash 思路 | `approval request --payload` 的规范化 JSON 参与 `approval_fingerprint`；篡改 payload 即失配 |
| 执行器只做受控动作 | Windows-MCP 工具白名单/同意机制 | 仅 `desktop.screenshot/click/type_text/press_key`；不执行任意 shell；只接受 user 批准、指纹匹配且在任务策略与上限内的动作 |
| PC 一次授权、按任务会话批准 | v0.4 手机审批桥 + v0.5 会话审批 | `executor enroll --confirm-pc` 一次性授权；任务用 `desktop.task` 申请、用户文字批准一次；任务内动作由 `executor act` 排队、`executor serve` 执行，受 `actions` 白名单、`max_actions`、有效期与 `approval close` 约束 |

**未在 v0.5 实现**：直接复用 Windows-MCP 的语义 Snapshot/控件定位、窗口白名单与前台校验、多显示器/DPI 适配、设备配对证书、TLS/mTLS、独立 Windows 服务账号。详见 `docs/DECISIONS.md` DEC-023 与 `trials/acc-local-executor-2026-12-21/README.md`。
