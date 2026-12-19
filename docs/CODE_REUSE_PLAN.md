# 代码复用与移植清单

> 状态：候选清单 / 尚未批准开始代码移植  
> 日期：2026-12-19（2026-12-20 修订：统一“豆包工作（豆包 CLI）”命名，新增 TRAE 接入，按 DEC-012 调整接入形态）  
> 目的：在保留原生 Agent、原生账号与订阅额度的前提下，识别 ACC 可以直接复用、适配或仅参考的现有实现。  
> 本文是源码审查清单，不是把候选项目整套引入 ACC 的决定。

> **命名约定**：本文中的“豆包工作（豆包 CLI）”指字节跳动的豆包工作产品及其终端入口；**不再使用 “WorkBuddy” 指代**，以免与腾讯的同名办公 Agent「WorkBuddy AI」混淆。

## 1. 当前已确认的约束

1. **原生 Agent 优先**：Cursor、Codex、豆包工作、TRAE 等继续运行在各自原生产品、账号、订阅与工作环境中。ACC 不得要求它们迁移到 ACC 自己托管的 Harness。
2. **ACC 低消耗**：基础状态跟踪、事件记录、超时检测、重试与路由优先使用本地确定性逻辑；不得依赖持续 LLM 轮询。
3. **协调与接续，不做项目经理**：不重新实现项目规划、通用任务拆解、代码执行、测试、审查等 Agent 自身已有能力。
4. **能力按接入对象声明**：不能因为一个 Agent 支持创建任务，就推断它支持列出、恢复、暂停、继续或接管任意既有 Session。
5. **先验证再复制**：源码可读、许可证允许，不代表代码与 ACC 的运行模式兼容。每个候选文件必须先检查依赖、调用方、测试和运行前提。

## 2. 源码版本与许可证基线

本清单按以下仓库当前 main 分支提交审查。正式移植时应固定到具体 commit，不得直接从浮动的 main 分支复制。

| 来源 | 审查提交 | 许可证 | 主要用途 |
|---|---|---|---|
| [Concord MCP](https://github.com/Get-Concord-AI/concord-mcp) | `272de58a3b30f0e49ca06468c1079a0296ee0d29` | MIT | Relay、Agent 消息交付、Codex App Server 接入 |
| [Agent Continuity Harness](https://github.com/bagbag16/agent-continuity-harness) | `af8777948126cdfa79b208ee11a069ebcb1f066b` | MIT | 恢复状态清单与交接文档结构 |
| [Open Managed Agents](https://github.com/openma-ai/open-managed-agents) | `5ee37385c068582e8c25b53ae28ddc61663ebec9` | Apache-2.0 | Session 状态机、执行租约、运行时恢复的设计参考 |

### 许可证处理要求

- MIT：复制实质性代码时保留原版权声明和 MIT License 文本。
- Apache-2.0：复制或修改实质性代码时保留许可证、适用的 NOTICE 文件及相关声明；修改文件应有适当说明。
- 即使只吸收结构或思想，也应在移植记录中注明来源。
- 本清单不是法律意见；正式分发前仍需对实际复制文件、依赖及其许可证做一次完整审查。

## 3. 第一优先级：Concord MCP

Concord 是当前最适合做代码级复用评估的来源。它已经实现了跨 Harness 消息投递、Endpoint 能力声明、本地 Relay 和 Codex App Server 适配。

### 3.1 候选文件清单

| 源文件 | 处理建议 | ACC 用途 | 移植前必须核查 |
|---|---|---|---|
| [src/relay/protocol.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/protocol.ts) | 优先评估直接复用 | Relay 消息帧、请求/响应协议和校验 | 是否绑定 Concord 专属字段；协议版本策略 |
| [src/relay/frame-reader.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/frame-reader.ts) | 优先评估直接复用 | 流式消息帧读取 | 最大帧大小、截断、粘包和异常输入测试 |
| [src/relay/address.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/address.ts) | 选择性复用 | 本地 IPC 地址、Socket/Named Pipe 处理 | Windows 与 Unix 行为、目录权限和路径冲突 |
| [src/relay/server.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/server.ts) | 拆分后复用核心 | 本地 Relay、认证、投递缓存、重复请求防护 | 对 Concord Repositories、消息渲染和身份模型的耦合；不可整文件照搬 |
| [src/relay/socket-dispatcher.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/socket-dispatcher.ts) | 评估复用 | IPC 请求分发 | 与 server、数据库及进程生命周期的依赖 |
| [src/relay/adapters.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/adapters.ts) | 复用接口思想，Codex 实现可优先评估 | 统一 Agent Session Adapter；区分忙碌时 steer 与空闲时 inject | 接口当前假设支持 steer/inject；ACC 必须允许能力缺失并显式声明 |
| [src/relay/codex-client.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/codex-client.ts) | Codex 接入首选候选 | Codex App Server 进程/连接、JSON-RPC 请求、通知接收 | 启动参数、代理模式、超时、重连、进程退出、Codex 版本兼容；确认不绕过原生登录 |
| [src/relay/codex-notifications.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/codex-notifications.ts) | 优先评估直接复用 | 将 Codex 通知解析为类型化事件 | App Server 通知版本变化与未知事件处理 |
| [src/relay/codex-read-tracker.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/relay/codex-read-tracker.ts) | 选择性复用 | 跟踪投递消息是否被 Session 读取 | 是否依赖 Concord 消息标记格式；读取不等于执行成功 |

### 3.2 领域逻辑候选

| 源文件 | 处理建议 | 可吸收的机制 | 不应一并引入的内容 |
|---|---|---|---|
| [src/domain/delivery.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/domain/delivery.ts) | 抽取并改造 | Endpoint 是否有效、忙/闲状态下的可达性、交付预期 | Concord 的 Harness 类型枚举和产品特定文案 |
| [src/domain/harness-config.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/domain/harness-config.ts) | 参考后重写 | 按 Agent 声明 transport、operation、reach 能力 | 直接照搬已知 Harness 列表；ACC 应以运行时适配器声明为准 |
| [src/domain/receipts.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/domain/receipts.ts) | 评估复用 | 消息回执、交付状态追踪 | 与 Concord 的消息/任务语义耦合 |
| [src/domain/pull-inbox.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/domain/pull-inbox.ts) | 仅在需要 Pull 模式时评估 | 不支持主动推送的 Agent 通过拉取获取消息 | 不默认要求所有 Agent 安装 Concord 插件或运行 Hook |

### 3.3 数据库候选

| 源文件 | 处理建议 | 说明 |
|---|---|---|
| [src/db/connection.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/db/connection.ts) | 参考，不直接照搬 | SQLite 初始化、迁移和连接策略可借鉴 |
| [src/db/schema.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/db/schema.ts) | 只抽取必要字段思想 | 当前包含 tasks、handoffs、reviews、agents 等项目管理模型，不符合 ACC 收窄后的最小职责 |
| [src/db/message-rows.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/db/message-rows.ts) | 评估复用 | 消息持久化和幂等记录 |
| [src/db/rows.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/db/rows.ts) | 不整体搬运 | 结构覆盖大量任务、项目、工作区和审查数据 |
| [src/db/index.ts](https://github.com/Get-Concord-AI/concord-mcp/blob/272de58a3b30f0e49ca06468c1079a0296ee0d29/src/db/index.ts) | 不整体搬运 | Repository 聚合与 ACC 的最小数据模型未必匹配 |

**重要边界：** 不搬 Concord 的 Planner、task decomposition、claim-work、review、workspace overlap 和完整 workflow 工具链。ACC 不负责重复项目经理或开发 Agent 的工作。

## 4. 第二优先级：Agent Continuity Harness（ACH）

ACH 更适合复用状态包格式和校验思路，不适合把它的完整 Harness/Skill 工作流放入 ACC。

### 4.1 候选文件

| 源文件 | 处理建议 | ACC 用途 |
|---|---|---|
| [schemas/state-manifest.schema.json](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/schemas/state-manifest.schema.json) | 参考后裁剪 | 定义交接包版本、状态根目录、完整性状态和附属文件 |
| [schemas/bindings.schema.json](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/schemas/bindings.schema.json) | 评估复用 | 将任务/状态包与实际路径、资源绑定 |
| [assets/state-templates/current-goal.template.md](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/assets/state-templates/current-goal.template.md) | 作为可选字段参考 | 保存原始目标，不让 ACC 重新规划 |
| [assets/state-templates/confirmed-constraints.template.md](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/assets/state-templates/confirmed-constraints.template.md) | 作为可选字段参考 | 保留接手者必须遵守的约束 |
| [assets/state-templates/decisions.template.md](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/assets/state-templates/decisions.template.md) | 作为可选字段参考 | 保留已确认决定及来源 |
| [assets/state-templates/pending-items.template.md](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/assets/state-templates/pending-items.template.md) | 作为可选字段参考 | 保留未完成事项 |
| [assets/state-templates/active-context.template.md](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/assets/state-templates/active-context.template.md) | 仅在复杂交接时使用 | 补充当前活动路线、产物、阻塞和下一步读取信息 |
| [assets/state-templates/artifact-provenance-index.template.md](https://github.com/bagbag16/agent-continuity-harness/blob/af8777948126cdfa79b208ee11a069ebcb1f066b/assets/state-templates/artifact-provenance-index.template.md) | 选择性使用 | 追踪交接产物的来源 |

### 4.2 ACC 应采用的最小交接包

以下是 ACC 的候选数据契约，不是要求 Agent 必须生成 ACH 的全部文件：

- 原始任务目标与验收要求。
- 已完成事项及其证据。
- 当前执行状态与中断原因。
- 已产生的产物及路径/版本标识。
- 当前工作区、分支或 Session 引用（若可获取）。
- 下一步建议（由原 Agent 提供；ACC 不重新规划）。
- 已确认约束和决策。
- 未解决问题。
- 信息来源、生成时间和完整性状态。

交接包必须区分“已验证事实”“Agent 自述”“ACC 推断”和“未知”。不能把 Agent 声称完成的工作直接标记为已验证完成。

## 5. 第三优先级：Open Managed Agents（OpenMA）

OpenMA 的运行时源码与其自有 Session、EventLog、Sandbox、Execution Store 和运行环境存在较强耦合。ACC 保留原生桌面 Agent，不应直接移植其托管执行环境。

### 5.1 只做设计参考的文件

| 源文件 | 参考点 | 不直接复制的原因 |
|---|---|---|
| [packages/session-runtime/src/recovery.ts](https://github.com/openma-ai/open-managed-agents/blob/5ee37385c068582e8c25b53ae28ddc61663ebec9/packages/session-runtime/src/recovery.ts) | 进程冷启动后扫描不完整事件、区分可自动修复与必须人工确认的状态 | 依赖 OpenMA 的 EventLog、StreamRepo 和 SessionEvent |
| [packages/session-runtime/src/execution-lease.ts](https://github.com/openma-ai/open-managed-agents/blob/5ee37385c068582e8c25b53ae28ddc61663ebec9/packages/session-runtime/src/execution-lease.ts) | 执行租约、attempt/generation fencing，防止旧执行者继续写入 | 依赖 OpenMA 的 SessionExecution 与执行记录模型 |
| [packages/session-runtime/src/machine-state.ts](https://github.com/openma-ai/open-managed-agents/blob/5ee37385c068582e8c25b53ae28ddc61663ebec9/packages/session-runtime/src/machine-state.ts) | 状态转换约束 | 与 OpenMA Session 生命周期绑定 |
| [packages/session-runtime/src/ports.ts](https://github.com/openma-ai/open-managed-agents/blob/5ee37385c068582e8c25b53ae28ddc61663ebec9/packages/session-runtime/src/ports.ts) | 通过接口隔离存储和运行时依赖 | 仅借鉴端口/适配器边界，不复制整套端口定义 |

**可吸收的原则：** 任何自动恢复都必须有明确的执行所有权与版本栅栏；旧执行者失效后，不能让迟到的旧进程覆盖新接手者的状态。ACC 需要按自己的 Session Binding 与 Event 模型重新实现这一点。

## 6. Agent 接入计划：以原生接口为准

这部分不是代码搬运，而是 ACC 自己实现的适配器。不得把云端托管接口误认为本地原生 Session 接口。

| 接入对象 | 接入形态 | ACC 角色 | 可复用来源 | 当前明确边界 / 待验证项 |
|---|---|---|---|---|
| **TRAE（首批）** | **TRAE CLI + ACP**：`traecli acp serve`（stdin/stdout 逐行 JSON-RPC，ACP v1） | **ACP Client**，拉起并拥有子进程（Managed Session） | ACP 官方 SDK（TypeScript `@agentclientprotocol/sdk`、Rust `agent-client-protocol`、Python、Kotlin）；Trae 扩展 `_meta` 仅按需读取，未知字段必须忽略 | 已文档化：`session/new / list / load / resume / fork / close / prompt`、`session/cancel`、steering、`set_mode`（default/plan/auto/bypass_permissions）、`set_config_option`（mode/model/reasoning effort）、`usage_update`、`request_permission`、`elicitation`。限制：一个 session 同时只允许一个未完成 prompt（busy 需处理）；`session/load|resume` 需提供 cwd 与 MCP 列表；session id 等均为 opaque；能力以 `initialize` 实际返回为准。**待验证**：TRAE CLI 权益（官方说明为面向企业旗舰版，个人桌面端终端 ≠ CLI 权益）；桌面 IDE 会话是否可被 ACP 接续（`session/list` 含 ACP/CLI/VS Code 等来源，但 IDE 窗口对话未见说明） |
| **豆包工作（首批）** | **豆包 CLI + 子进程**：`doubao --list`、`doubao --resume <session-id> -p "<prompt>"`、`doubao -p`、`-C <dir>`、`--model`、`--effort`、`--permission-mode` | 子进程调用方（Managed Session） | 无现成适配代码；新写轻量 CLI Adapter；ACP 不适用（文档未提供 ACP） | 已文档化：列出历史会话 ID/标题、继续指定会话、指定模型与工作目录、权限模式 `ask_always / ask_risky / always_allow`。**待验证**：非交互模式事件流是否为逐行结构化事件、退出码语义、额度/积分耗尽时的表现、`--service-start` 后台服务能否被程序发现与派发。**边界**：只能管 CLI 会话；桌面端会话与云端任务不可控。原提到的 “Local Assistant Open API” 在公开帮助中心未找到对应文档，降级为待核实项 |
| Codex | 原生 App Server，使用用户现有 Codex 登录态；亦可经 ACP 适配（`codex-acp`） | ACP Client 或 App Server Client | Concord Codex Client、Notifications、Adapter | 先验证读取已有 Thread、resume、turn/start/steer、额度读取及断线重连；不额外使用 API Key |
| Cursor CLI | 原生 CLI；ACP：`cursor-agent acp` | ACP Client | Concord 中 PushPromptSession 仅可参考 | 已有 CLI Session 与持久化任务能力；外部向运行中 Session 注入、统一状态和额度接口需实测 |
| Cursor Desktop | 暂不承诺自动接管 | 无 | 无 | 不假设 CLI 可以恢复 IDE 对话；无稳定公开桥接证据时只能人工桥接或提示用户 |

> 以上 TRAE 与豆包 CLI 的“已文档化”来自 2026-12-20 查阅的官方公开文档（见 RESEARCH_DUAL_ASPECTS.md 第 7 节来源），尚未在本机实测。

### 接入能力必须逐项声明（四级：observe / steer / resume / replace）

每个 Adapter 至少应声明以下能力是否支持，未知不能默认为支持：

- discover/list sessions
- read session state
- resume existing session
- send message to active session
- start a turn in idle session
- receive push events
- poll status/messages
- read quota/rate limits
- switch model in the same native account/session
- expose artifacts / workspace / process identity

没有能力的接口必须返回明确的“不支持”，而不是用新建任务伪装恢复旧任务。任何决策只能在当前已声明等级内选择，越级则强制降级为人工桥接。

## 7. 技术栈影响

Concord 当前 package.json 声明 Node.js `>=22.12`，使用 pnpm、TypeScript、MCP SDK、better-sqlite3、WebSocket 和 Zod。若决定直接复用其 Relay/Codex 代码，Node.js / TypeScript 会显著降低移植成本。

但这**不等于已经决定 ACC 全项目使用 TypeScript**。需要先做一个小型 Spike 比较：

- TypeScript：直接复用 Concord 的 Relay、Codex Client 和类型定义；ACP 官方 SDK 也有 TypeScript 版（`@agentclientprotocol/sdk`）。
- Python：若继续采用 FastAPI，Concord 的核心 Relay/Codex 实现需要重写，只能复用协议与测试案例；ACP 官方 SDK 有 Python 版，做 ACP Client 不受影响。
- 混合架构：可能保留代码复用，但会增加两个运行时、进程管理、打包和调试成本。

评估标准按总运行复杂度和维护成本，而不是只比较代码行数。ACC 低消耗要求首先针对持续 LLM 消耗；本地进程、数据库和轮询也必须控制资源开销。

## 8. 建议移植顺序与验收（2026-12-20 按 DEC-012 重排）

> 顺序调整：先做 TRAE（ACP 能力最全，ACC 只需实现 ACP Client）与豆包 CLI（子进程调用，成本最低），Codex/Cursor 后置。

### M0：验证运行前提（不复制业务代码）

- [ ] 固定上述三个上游 commit。
- [ ] 记录 Concord 的完整依赖树、Node 版本和构建命令。
- [ ] 跑通 Concord 自带的单元测试，确认基线可复现。
- [ ] 检查 Codex App Server 当前版本和登录态要求。
- [ ] 明确 ACC 进程如何安全发现本机原生 Agent，不读取或导出凭据。
- [ ] 对每个候选文件记录直接依赖、内部调用方、测试文件和许可证声明。
- [ ] 核实 `traecli` 是否可用及账号权益（官方说明 TRAE CLI 2.0 面向企业旗舰版），记录 `initialize` 实际返回的 `agentCapabilities`、`authMethods`。
- [ ] 核实 `doubao` CLI 是否可用、登录态是否有效，记录 `doubao --help` 实际参数。

**退出条件：** 能确定最小可复用文件集合、两个首批目标的可运行前提，且不需要把 Concord 的项目管理/任务规划模型带入 ACC。

### M1：TRAE ACP Adapter Spike（ACC 作为 ACP Client）

- [ ] 以子进程启动 `traecli acp serve`，stdin/stdout 逐行 JSON-RPC；日志走 stderr。
- [ ] 完成 `initialize`，以返回的 protocolVersion、capabilities、authMethods 为准，不硬编码模型/认证方式。
- [ ] 验证 `session/new`、`session/list`、`session/prompt`，持续消费 `session/update`（而非只等最终响应）。
- [ ] 验证 `session/load` 与 `session/resume` 的回放差异；验证 `session/fork`、`session/close`。
- [ ] 验证 `session/request_permission` 与 `elicitation/create` 的审批回传。
- [ ] 验证 `session/set_config_option` 切换 model / mode / reasoning effort（对应“同会话换模型续接”）。
- [ ] 验证 `usage_update`、`session/cancel`、steering 与 busy 错误处理；验证子进程异常退出时的显式信号。
- [ ] 明确边界：ACP 管的是 ACC 拉起的会话；桌面 IDE 窗口对话能否接续需实测记录。

**退出条件：** ACC 能可靠地创建、列出、续接、分叉、取消一个 TRAE CLI 会话，并区分“已送达 / 已开始执行 / 已完成 / 已取消 / 进程退出”。

### M2：豆包 CLI Adapter Spike（子进程调用）

- [ ] 用 `doubao --list` 列出历史会话（ID、标题），验证输出格式可解析。
- [ ] 用 `doubao --resume <session-id> -p "<prompt>"` 续接会话；用 `-C` 指定工作目录。
- [ ] 验证 `--model`、`--effort`、`--permission-mode`（`ask_always / ask_risky / always_allow`）的实际效果。
- [ ] 确认非交互模式输出是否为逐行结构化事件、退出码语义、错误输出位置（stdout / stderr）。
- [ ] 确认额度/积分耗尽时的输出形态，以及 `--service-start` 后台服务能否被程序发现与派发。
- [ ] 记录边界：仅覆盖 CLI 会话；桌面端会话与云端任务不在范围内。

**退出条件：** 明确豆包 CLI 的事件模型与可控粒度；如只能做到“发一次 prompt 并等文本输出”，则如实标注为“一次性任务通道”，不宣称支持回合级介入。

### M3：统一接续记录与最小持久化

- [ ] 建立 Agent、Endpoint、Session（含 `managed_by`）、Attempt（含 fence）、Handoff、Artifact、Effect/Intent、Event 的最小数据模型。
- [ ] 建立幂等键与消息回执。
- [ ] 引入最小交接包 Schema（结构化 JSON + 可粘贴 Markdown），并保留来源和完整性状态。
- [ ] 实现显式信号驱动的失效检测，默认事件驱动、低频兜底检查；V1 禁止纯时间阈值自动接管。
- [ ] 实现交接后的确认与旧执行者迟到事件隔离（generation / fencing）。
- [ ] 实现 Agent 面最小入口：SKILL.md + MCP Server（把协调能力包装为工具）。

**退出条件：** 一个工作项可以在 TRAE CLI 与豆包 CLI 之间接续（在接口允许范围内），交接记录可追溯，不会因重试造成重复执行。

### M4：Codex、Cursor 与其他 Agent

- [ ] 验证 Codex ACP 适配（`codex-acp`）或原生 App Server 两条路径，复用 Concord 的 Codex Client / Notifications。
- [ ] 先验证 Cursor CLI（含 `cursor-agent acp`）的真实控制能力。
- [ ] 只有在官方接口允许时才实现运行中 Session 消息注入。
- [ ] Cursor Desktop 与 CLI Session 分开建模。
- [ ] 不支持自动恢复的场景提供明确降级与人工桥接。

## 9. 移植时禁止做的事

- 不把 Concord 的 task decomposition、Planner、项目看板、review workflow 一并搬入。
- 不把 OpenMA 的 Sandbox、托管 Session 和模型执行网关引入 ACC 基础路径。
- 不使用 Cursor SDK/API Key 路径替代用户现有订阅，除非用户另行明确接受额外计费。
- 不因云端任务 API 存在，就默认豆包工作桌面端/本地 Session 也支持相同能力。
- 不让 ACC 为每个 Agent 定期调用 LLM 检查状态。
- 不把消息发送成功等同于 Agent 已接收、已执行或任务已恢复。
- 不把 Agent 自述的完成状态当作已验证事实。
- 不在未完成许可证、依赖和测试审查前直接复制整目录。

## 10. 当前待决事项

1. ACC 是否采用 Node.js / TypeScript 作为核心运行时，还是仅用它承载 ACP/CLI Adapter？（ACP 官方 SDK 同时提供 TS、Python、Rust、Kotlin，两种语言都可行）
2. 最小持久化使用 SQLite 是否足够？
3. 豆包 CLI 非交互模式的事件模型、退出码与额度耗尽表现如何？
4. TRAE CLI 的可用权益，以及桌面 IDE 会话是否可被 ACP 接续？
5. Codex App Server 的版本兼容与稳定性如何管理？
6. Cursor 桌面端在没有公开 Session 桥接时，ACC 的实际降级体验是什么？
7. Agent 面 V0.1 先做 Skill、MCP Server 还是独立进程？ACC 自己的模型由谁提供？

以上事项在完成 Spike 前均不视为已决定。
