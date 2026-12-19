# 调研：ACC 的双面——协调系统与 Agent

> 日期：2026-12-20
> 方法：公开网页、官方文档与公开论文检索。未标注“已实测”的内容均来自文档而非本机验证。
> 关联：DEC-009～DEC-015、ARCHITECTURE v2、CODE_REUSE_PLAN §6。

## 0. 结论摘要

1. **协调系统面**的协议格局已经清晰：**ACP** 是“控制 Agent 会话”的事实标准（多家中立实现、官方 SDK 覆盖 TS/Rust/Python/Kotlin），**MCP** 是纵向工具协议，**A2A** 是横向对等协议（2026-01 v1.0，2026-08 加入 AAIF），**Agent Skills** 是跨平台分发格式。ACC 不需要自造协议：做 **ACP Client + MCP Client/Server** 即可覆盖大部分接入。
2. **不要指望持久化执行框架替 ACC 保证“副作用恰好一次”。** 公开论文实测多个主流 Agent 工作流框架在 resume 语义上互相矛盾，崩溃后至少一次、并发恢复可能重复触发副作用。因此 **Effect/Intent 账本 + fencing token + 幂等键**是 ACC 自己的核心资产，而不是可外包的细节。
3. **Agent 面不需要先造一个“大而全的 Agent”。** 最轻的形态是 **一份 SKILL.md + 一个 MCP Server**：宿主 Agent（豆包 CLI、TRAE、Codex、Claude Code 等）用宿主自己的模型理解请求，ACC 提供确定性的状态、交接与续接工具。ACC 自己几乎零 Token。
4. **Agent 面有两条团队形态路线**：轻的是嵌入宿主（Skill / MCP，豆包工作的“自定义连接器”与 TRAE 的 MCP / Subagent 都可直接用）；重的是成为“伙伴 / AI 同事”（豆包工作伙伴、飞书 AI 同事——需要企业租户、独立身份、权限与审批）。建议先轻后重。
5. **两面共用同一个内核**：一套领域模型、一份事件日志、一组适配器；协调能力是 Agent 的工具，Agent 是协调系统的界面与智能层。
6. **第二轮补充（免费套餐基线）**：按“所有 Agent 都是免费套餐”核对后，TRAE CLI / OpenAPI 属企业旗舰版，免费版拿不到程序化入口；Codex 在 ChatGPT Free 内可用（无 Cloud）；豆包工作免费版有签到额度；Cursor Free 额度极小。因此 Managed 首选改为 Codex CLI，TRAE 降为 External-only，并新增“额度感知 + wait_for_reset + 逆向推送”三项设计要求（见第 6 节）。

---

## 1. 协调系统面：协议与生态现状

### 1.1 ACP（Agent Client Protocol）——控制外部 Agent 会话

- **是什么**：编辑器 / 客户端与编码 Agent 之间的 JSON-RPC 协议（stdio 逐行，或经传输层）。客户端拉起 Agent 子进程并驱动会话。
- **生态**：Zed、JetBrains 等编辑器支持。Agent 侧（据 ACP Registry / 社区统计，2026-10 约 42 项）包括：Gemini CLI（原生，`gemini --acp`）、Claude Code（适配器 `claude-agent-acp`）、Codex（适配器 `codex-acp`）、Cursor（原生 `cursor-agent acp`）、OpenCode（`opencode acp`）、GitHub Copilot CLI（`--acp`）、Google Antigravity（原生）、Goose（`goose acp`）、Kimi CLI、Qwen Code 等。
- **官方 SDK**：TypeScript `@agentclientprotocol/sdk`（同时提供 `agent()` 与 `client()` 两侧的处理器）、Rust `agent-client-protocol`、Python、Kotlin。
- **TRAE CLI 的 ACP 实现**（已查阅官方文档，未实测）：`traecli acp serve`；`initialize` 返回 `agentCapabilities`（`loadSession`、`sessionCapabilities: { additionalDirectories, close, fork, list, resume, systemPrompt }`）、`_meta.steering`、`_meta.goal`；方法含 `session/new / list / load / resume / fork / close / prompt / cancel`、`session/set_mode`、`session/set_config_option`（mode / model / reasoning effort）；通知含 `agent_message_chunk`、`tool_call`、`plan`、`usage_update` 等；反向请求 `session/request_permission`、`elicitation/create`。约束：同一 session 同时仅一个未完成 prompt；部分调用要求传 cwd 与 MCP 列表；ID 为 opaque string；日志只能写 stderr。
- **对 ACC 的含义**：
  - ACC 作为 **ACP Client** 即可获得完整四级能力（observe / steer / resume / replace），且这些会话是 ACC 自己拉起的 **Managed Session**，进程退出就是可信的显式信号。
  - 局限：ACP 管的是“我用协议拉起来的会话”，**接管不了用户在 IDE 窗口里已开的对话**（除非该 Agent 的 `session/list` 能列出并允许 `load/resume` 这些历史；TRAE 的 `session/list` 声称列出 ACP、CLI、VS Code 等来源，IDE 窗口对话待实测）。
  - 战略含义：原计划以 Codex App Server 为第一接入；现在 ACP 让 **TRAE、Codex、Cursor、Copilot 等可以走同一套客户端代码**，ACC 的 Adapter 层应当以 ACP Client 为主干。

### 1.2 A2A（Agent2Agent）——对等 Agent 之间的横向协议

- **状态**：2025-04 Google 发布；2025-06 捐给 Linux 基金会；**2026-01 发布 v1.0**（Signed Agent Card、多协议支持、企业级多租户）；2026-04 官方称 150+ 组织支持，22k+ GitHub stars，5 种语言生产级 SDK；2026-08 加入 Agentic AI Foundation（AAIF，与 MCP、goose、AGENTS.md 同门）。
- **机制**：Agent 在 `/.well-known/agent.json`（或签名卡）发布 **Agent Card**（身份、能力、技能、接口、认证）；任务生命周期（提交 → 处理 → 产物）；支持 JSON-RPC + SSE 流式 + webhook 推送。定位是“横向编排层”，与 MCP 的“纵向工具接入”互补。
- **生态**：Azure AI Foundry、AWS Bedrock AgentCore Runtime、Google Cloud 原生集成；LangGraph、CrewAI、Pydantic AI、AG2、BeeAI 支持；Python 侧有官方 SDK 与 FastA2A 等。
- **对 ACC 的含义**：
  - 两种角色：**ACC as A2A Server**（被别的 Agent 发现并委派“请帮我接管/查询这个工作”），**ACC as A2A Client**（把任务委派给远端 A2A Agent）。Agent Card 也可以作为 ACC 对外能力声明的正式载体。
  - 本地单用户阶段价值有限（身边 Agent 都不讲 A2A），**定位为 Phase 2 预留**，但领域模型里的“能力声明”应按 Agent Card 的粒度设计，避免以后重映射。
  - 信任边界提醒：公开研究（cA2A，2026）指出 Signed Agent Card 只证明“卡是哪个域发的”，**不提供每跳的权限衰减与委托审计**。ACC 的审批策略与 Intent 账本同样要覆盖“来自其他 Agent 的委派”。

### 1.3 MCP（Model Context Protocol）——工具与数据接入

- 定位为纵向集成层；ACP 生态中的 Agent 普遍同时是 MCP 宿主（TRAE 支持 stdio / HTTP / Streamable HTTP；豆包工作“自定义连接器”支持 HTTP 与 STDIO，本质是把 MCP 包装成插件）。
- **对 ACC 的含义**：双向。**MCP Client**：调用外部工具 / 数据源。**MCP Server**：把 ACC 的协调能力开放给任意宿主 Agent（见 2.2）。

### 1.4 AG-UI（Agent–User Interaction Protocol）

- 面向“Agent ↔ 前端”的事件协议：`TEXT_MESSAGE_*`、`TOOL_CALL_*`、`STATE_SNAPSHOT` / `STATE_DELTA`（JSON Patch 共享状态）、human-in-the-loop 检查点；CopilotKit、AWS Bedrock AgentCore、Microsoft Agent Framework 等已集成。
- **对 ACC 的含义**：工作台若要做成通用前端，可直接采用 AG-UI 事件模型（共享状态、流式消息、审批）。**可选，不阻塞 V0.1**。

### 1.5 持久化执行（durable execution）：能力与边界

- 主流做法：Temporal（Python/TS 集成 GA，LangGraph 插件等）、LangGraph checkpointer、Azure Durable Task Scheduler。共同卖点是：崩溃/重启后从检查点恢复、挂起等待审批不占资源（“durable waits cost nothing”）。
- **反证**：arXiv 论文 *Resume Means Resume*（2026）对五个流行框架做机器可检查的一致性测试，结论包括：
  - 各框架对 resume 语义回答不一，没有统一契约；
  - LangGraph 1.2.9 在 SIGKILL 后重放已完成的工作（中断时 exactly-once，崩溃时 at-least-once）；
  - CrewAI 1.15.2 会重复执行已完成的副作用方法；
  - 并发恢复同一个挂起中断时，k 个进程可把受保护的副作用触发 k 次（40 个格子里 36 个饱和为 1.0），跨主机同样复现。
- **对 ACC 的含义**：
  - “恰好一次副作用”不能外包给框架或 Agent；ACC 的差异化正落在这里：**Intent/Effect 账本 + Attempt fencing + 幂等键**。
  - ACC 自身起步用**事件溯源 + 确定性状态机 + 幂等 step** 即可；Temporal 等可作为后期实现细节，不影响模型。

### 1.6 协调系统面小结

| 协议 | 解决的问题 | ACC 的角色 | 优先级 |
|---|---|---|---|
| ACP | 控制 Agent 会话（新建/续接/取消/换模型/用量） | Client（驱动 `traecli acp serve` 等） | **P0** |
| MCP | 工具与数据接入 | Client（调工具）+ Server（暴露协调工具） | **P0** |
| Agent Skills | 跨平台分发“如何使用 ACC” | Provider（发布一份 SKILL.md） | **P0**（Agent 面） |
| A2A | 对等 Agent 委派 | Server / Client（Agent Card） | P2（预留） |
| AG-UI | Agent ↔ 用户前端事件 | 可选工作台协议 | P2 |

---

## 2. Agent 面：ACC 作为 Agent 如何存在

### 2.1 Agent Skills（SKILL.md）——最轻的“成为 Agent”方式

- **状态**：Anthropic 2025-10 在 Claude 产品中推出，2025-12 作为开放标准发布（`agentskills.io` / `github.com/agentskills/agentskills`），**2026-10-22 捐给 Linux 基金会下的 AAIF**；官方称 70+ 平台集成（ChatGPT、Cursor、GitHub Copilot、VS Code 等），约百万 skills、近 2.8 亿次安装。
- **格式**：一个目录 + `SKILL.md`；YAML frontmatter 必填 `name`、`description`，可选 `license`、`compatibility`、`metadata`、`allowed-tools`；正文为 Markdown，可带 `scripts/`、`references/`、`assets/`。三级渐进披露：发现（仅 name/description）→ 激活（读全文）→ 执行（按需加载脚本与参考）。
- **兼容性证据**：技能分发平台 skills.sh 列出兼容 Claude Code、Cursor、GitHub Copilot、Goose、Codex CLI、Windsurf、Gemini CLI、Roo Code、**Trae** 等；**豆包 CLI 官方文档写明自动扫描** `~/Doubao/skills`、`~/.agents/skills`、`~/.codex/skills`、`~/.workbuddy/skills`、`~/.claude/skills`、`~/.trae/skills`、`~/.gemini/skills` 及工作区级同名目录；豆包 CLI 也读取 `AGENTS.md`。
- **对 ACC 的含义**：ACC 的“Agent 面”可以首先就是一份 **`acc` skill**：告诉宿主 Agent 何时调用 ACC（“用户问这活到哪了 / 这个会话挂了帮我接手 / 登记这个工作”）、如何调用（运行 `acc` CLI 或访问本地 MCP）、输出什么格式。理解意图与措辞由宿主模型完成，**ACC 自己不消耗额外 Token**。

### 2.2 MCP Server——把协调能力“工具化”

- 宿主支持情况：豆包工作（「插件·技能·伙伴」→ 新建自定义连接器，HTTP / STDIO，自定义 Header）、TRAE（MCP stdio / HTTP）、Codex、Claude 系列、Cursor 等均支持。
- 候选工具面（示意）：`acc_status`（查询工作项/会话/交接状态）、`acc_list_sessions`、`acc_handoff_prepare`（生成交接包）、`acc_handoff_deliver`、`acc_resume`（发起续接）、`acc_record_intent`（登记副作用意图）、`acc_register_workitem`。
- 设计要点：工具返回结构化 JSON + 可读摘要；所有动作写事件账本；高风险动作返回“待审批”而非直接执行。

### 2.3 对等身份：A2A Server 与 ACP Agent（预留）

- ACP SDK 同时提供 `agent()` 侧处理器：ACC 可以反向实现成一个 ACP Agent，出现在 Zed / JetBrains / TRAE 等 ACP 客户端的“外部智能体”列表里——用户可以在 IDE 里直接对 ACC 说“看看这个仓库里哪些活卡住了”。
- A2A Server 则让远程/其他框架的 Agent 通过 Agent Card 找到 ACC 并委派任务。
- 两者都是“外壳”，复用同一个内核；优先级低于 Skill + MCP。

### 2.4 宿主产品里的“智能体 / 同事”形态

- **豆包工作**：工作伙伴（系统内置 / 个人自定义 / 团队共享；可配人设、擅长领域、技能；可组成“工作小队”多伙伴协同；任务对话框里 `@` 调用；支持从本地导入伙伴安装包）。2026-12-03 起“AI 同事”面向企业客户开放：在飞书中有独立身份（姓名、部门、直属上级）、审批入组织、7×24 在线、记忆授权范围内群聊/会议/文档结论、可按约定主动跟进。
- **TRAE**：Subagent（Markdown + frontmatter：`name`、`description`、`model`、`tools`、`disallowedTools`、`mcpServers` + 系统提示词；SOLO Agent 按 description 自动委派）；自定义智能体；SOLO 多智能体编排；Skills；Rules；Hooks。
- **对 ACC 的含义**：
  - 轻路线：以 Skill / MCP / Subagent 定义的形式“寄居”在这些宿主里（推荐先做）。
  - 重路线：以“伙伴 / AI 同事”身份被拉进群组与组织（需企业租户、独立账号、权限与审批；对应 Phase 4）。
  - 无论哪条路线，ACC 的领域对象与权限模型不变：它始终是“有独立记忆与边界、能代表用户协调其他执行者”的那个 Agent。

### 2.5 Agent 面的“智能”从哪来

| 模式 | 智能来源 | 适用 | 额外 Token |
|---|---|---|---|
| Embedded | 宿主 Agent 的模型读 SKILL.md、调 MCP 工具 | 个人使用、V0.1 | 0 |
| Standalone | ACC 自有或用户配置的模型 | 无人值守的检测、交接、升级 | 少量（仅语义任务） |

原则不变：**确定性内核，智能外壳**。Standalone 模式也只在交接包生成/摘要、歧义分类、对话回复处调用 LLM，不做轮询。

> 2026-12-20 补充（DEC-017）：免费套餐基线确定后，Agent 面的落地形态定为“**单内核、双入口**”：Agent Skill 与 MCP Server 并行（P0），手动接 API 模型的 Standalone 模式不列入路线图；自主性需求优先通过“调度器 + 免费宿主 CLI 无头模式借脑”满足。下文第 2.5 节保留为调研时的模式对比。

---

## 3. 两面合一：参考架构图

```
        人（Workbench / CLI）        宿主 Agent（豆包 CLI / TRAE / Codex / …）        对等 Agent（A2A）
                  │                              │                                   │
                  ▼                              ▼                                   ▼
   ┌──────────────────────────── Agent 面（Surfaces）────────────────────────────────────┐
   │  Workbench/CLI      Agent Skill (SKILL.md)      MCP Server      A2A Server(预留)   │
   │                                                            ACP Agent(可选)          │
   └───────────────────────────────────┬─────────────────────────────────────────────────┘
                                       │ 请求 / 工具调用
                            ┌──────────▼───────────┐
                            │    Agent Runtime      │  Agent Loop · Memory · Toolbelt · Policy
                            └──────────┬───────────┘
                                       │（同一组工具）
   ┌─────────────────────── 协调系统面（Control Plane）────────────────────────────────────┐
   │  Session Registry · Signal & Liveness · Handoff Engine · Resource Router · Policy     │
   └──────────┬──────────────────────────┬────────────────────────────┬────────────────────┘
         ACP Client                  CLI Adapter                    人工桥接
              │                          │                             │
         TRAE CLI                  豆包 CLI                    External Sessions
   └──────────────── 共享底座：Event Log（真相源）· 领域投影 · Artifact Store ─────────────┘
```

两面交汇：协调闭环的每个判定点（是否接管、交给谁、交接包怎么写）由 Agent 面解释与请示；Agent 面的每个动作都以协调系统的领域对象留痕。

---

## 4. 本轮落盘的文档修正

| 文档 | 修改 |
|---|---|
| DECISIONS.md | DEC-001 标 Superseded；新增 DEC-009（定位收敛）、DEC-010（双重身份）、DEC-011（Managed/External Session）、DEC-012（首批接入对象与接入形态）；DEC-007/013/014/015 为 Proposed |
| ARCHITECTURE.md | 重写为 v2：双重身份、新增 Attempt / Handoff / Artifact / Effect 领域对象、协调系统面与 Agent 面模块、两套闭环、五套状态机、更新候选技术方向与待解问题 |
| PRD.md | §2 定位加入双重身份；§4.1/4.2 按 DEC-009 收窄为“目标承接与工作项登记”“资源选择与切换”；新增 §4.8 Agent 形态能力；§5 接入方式按优先级重排 |
| ROADMAP.md | Phase 0 补双面定位与协议调研；Phase 1 改为协调闭环纵向薄片 + Agent 面最小入口；Phase 2-4 相应调整；新增“两面每阶段都要有产出”原则 |
| CODE_REUSE_PLAN.md | 统一“豆包工作（豆包 CLI）”命名；§6 表格重写（加 TRAE、改豆包工作、Codex/Cursor 加 ACP 路径）；M0–M4 重排（TRAE ACP → 豆包 CLI → 统一接续 → Codex/Cursor）；待决事项更新 |
| README.md | 增加本文档导航与当前基线更新 |

---

## 5. 待验证清单（Spike）

| # | 问题 | 为什么重要 | 建议验证方式 |
|---|---|---|---|
| 1 | `traecli` 是否可用及账号权益（官方称 CLI 2.0 面向企业旗舰版） | 决定 TRAE ACP 路径能否落地 | 本机执行 `traecli --version` / `traecli acp serve` 看 `initialize` 返回的 `authMethods` |
| 2 | `traecli` 的 `session/list` 是否列出桌面 IDE 窗口会话、能否 `load/resume` | 决定 External Session 能否自动接续 | 在 IDE 开一个对话后 `session/list` 检查 |
| 3 | 豆包 CLI 非交互模式输出是否为逐行结构化事件、退出码语义 | 决定 observe 能力与失效检测 | 运行 `doubao -p ...` 重定向 stdout/stderr 观察 |
| 4 | 豆包 CLI 额度/积分耗尽时的输出形态；`--service-start` 能否被程序发现与派发 | 场景 B（额度耗尽续接）的触发信号 | 构造额度耗尽或查阅帮助/日志 |
| 5 | `doubao --resume <id> --model <m> -p` 是否在同一会话内切换模型 | 同会话换模型续接是否可行 | 实测并检查会话历史 |
| 6 | SKILL.md 在豆包 CLI、TRAE 中的实际加载与触发 | Agent 面最轻入口 | 放一个最小 SKILL.md 到 `~/.doubao/skills`、`~/.trae/skills` 观察是否出现在 `/skills` 或命令列表 |
| 7 | 豆包工作“自定义连接器”STDIO 模式对本地 MCP Server 的可用性与权限 | MCP Server 入口 | 配置一个本地 stdio MCP server 并调用 |
| 8 | ACP Client 用 TypeScript 还是 Python 实现 | DEC-007/015 | 各写一个最小 `initialize → session/new → prompt` 原型比较成本 |
| 9 | 是否以及何时启用 A2A | 对等身份 | 视是否有远程/跨组织 Agent 需求 |

---

## 6. 免费套餐基线核对（2026-12-20 第二轮调研）

> 假设：用户所有 Agent 账号均为免费套餐（DEC-016）。以下为公开定价页/帮助中心/报道所载事实；“程序化入口”一列是本调研的推断。

| Agent | 免费套餐事实 | 免费版可用的程序化入口 | 对 ACC 的结论 |
|---|---|---|---|
| **Codex** | ChatGPT Free 已包含 Codex（CLI / IDE 扩展 / 桌面端 / 网页）；**Codex Cloud 不含在 Free/Go**；限额较低，本地消息按滚动 5 小时窗口计；自动安全审查不计入限额 | 本地 Codex CLI 可用；`codex-acp` 适配器或 App Server 作为会话接口（待实测） | **免费基线下的首选 Managed 目标**（唯一同时具备“免费 + 本地 + 已有 ACP/App Server 接口”的） |
| **豆包工作（豆包 CLI）** | 免费版有签到额度：每日 200、周一翻倍，30 天累计 8800，赠送额度有效期 30 天；新用户 30 天体验套餐（不含生视频、Pro 模型）；低消耗任务有免费机制（DeepSeek V4.1 Flash、豆包 2.1 Lite 倍率 0.01，官方/媒体称 80%+ 日常任务可免费）。团队订阅、AI 同事、工作伙伴团队能力为企业/付费能力。**豆包 CLI 是否需要订阅未文档化** | `doubao` CLI（`--list / --resume / -p / --model / --permission-mode`）——是否免费可用待实测；豆包工作桌面端「自定义连接器」（MCP，HTTP / STDIO）——免费版是否可用待实测 | 若 CLI 免费可用 → 第二 Managed 目标；否则走 MCP 连接器（推送型）或人工桥接。免费额度按日/签到，天然适合 `wait_for_reset` |
| **TRAE** | 个人免费版（国内）：500 积分/月、所有功能可免费使用、2 个云端任务并发；国际站 Free：仅 Auto 模式、不含 SOLO 模式。**TRAE CLI 2.0 面向企业旗舰版**（259 元/席/月，3 席起）；OpenAPI / Admin API 仅旗舰版；团队版不含 TRAE CLI。个人开发者只能用桌面端自带终端——不等于 CLI 权益 | **无**（免费版没有 CLI、没有 OpenAPI、没有 Admin API） | 降为 **External-only**：人工桥接，或在 TRAE 内装 ACC Skill / MCP 让其主动推送（免费版是否支持 Skills/MCP 待实测）。ACP 路径保留为获得旗舰版权限后的预留 |
| **Cursor** | Free：有限 Agent / Chat 用量、不含第三方模型（Claude/GPT/Gemini）、不含云端 Agent 与 Bugbot；官方不公布具体额度。Cursor 员工在论坛说明：Free 自带少量额度，Auto 模式下一个 agent 会话“数分钟可用完”，CLI 与编辑器同计 | `cursor-agent` / `cursor-agent acp` 在 Free 下可运行但额度极小 | 只作**额度耗尽 → 交接**场景的验证对象；不可作为日常主力 |

### 由此产生的设计约束（已写入 DEC-016 与 ARCHITECTURE v2）

1. **配额是一等公民**：额度耗尽不是异常而是常态。需要 Quota Ledger（记录套餐、额度、重置窗口、耗尽事件）与 `wait_for_reset` 路由（豆包按日/签到重置；TRAE 按月；Codex 滚动 5 小时；Cursor 不公开）。
2. **Push over Pull（逆向通道）**：对拿不到 CLI/API 的 Agent（免费 TRAE、豆包工作桌面端），让它通过装载的 ACC Skill / MCP 工具在检查点主动把状态与交接包写回 ACC；这些记录标注为“Agent 自述”，不等于已验证事实。
3. **ACC 自身零 Token**：不申请模型 API Key、不自建 LLM 轮询；Agent 面只保留 Embedded 形态。所有语义理解发生在宿主 Agent 的免费额度里。
4. **交接包要为配额省着花**：体量预算、条目化、引用文件路径与 commit 而不是整段抄录对话；接手者优先复用 Artifact。
5. **降级链**：Managed（ACP/CLI）→ Embedded 推送（Skill/MCP）→ 人工桥接；任何自动化路径缺失时都能落到下一级。
6. **免费额度鼓励“短会话、勤交接”**：Cursor 官方建议每任务开新对话、避免长会话；这与 ACC 的“交接包 + 新 Attempt”天然一致——交接包就是给新会话的最小启动上下文。

---

## 7. 来源

- TRAE CLI ACP 文档：https://docs.trae.cn/cli_agent-client-protocol
- TRAE SOLO / Subagent：https://docs.trae.cn/ide/solo-coder ；https://docs.trae.ai/ide/subagents
- TRAE 产品概况（CLI 权益说明）：http://www.shturl.cc/04fcad1d5cd5b49f9ddd32b28bb9fff7
- 豆包 CLI 使用：https://www.doubao.com/work/docs/zh-cn/articles/870164132353-cli-terminal
- 豆包 CLI 命令参考：https://www.doubao.com/work/docs/zh-cn/articles/376493082444
- 豆包工作 插件 / 自定义连接器：https://www.doubao.com/work/docs/zh-cn/articles/705018132598-plugins
- 豆包工作 工作伙伴与小队：https://www.doubao.com/work/docs/zh-cn/articles/559204524686-workmates
- 豆包工作 AI 同事（中国电子报，2026-12-04）：https://epaper.cena.com.cn/pc/attachment/202612/04/2166266a-9009-49c9-a5df-1bbebe6b11fa.pdf
- ACP 官方 SDK（TypeScript）：https://agentclientprotocol.com/libraries/typescript
- ACP Agents / Clients（JetBrains）：https://www.jetbrains.com/de-de/acp/
- ACP 支持情况汇总（AgentRQ，2026-10）：https://www.agentrq.com/blog/which-coding-agents-support-acp-agent-client-protocol
- ACP 指南（2026-06）：https://www.danilchenko.dev/posts/agent-client-protocol/
- Zed External Agents：https://zed.dev/docs/ai/external-agents
- A2A 一周年（Linux Foundation，2026-04）：https://www.linuxfoundation.org/press/a2a-protocol-surpasses-150-organizations-lands-in-major-cloud-platforms-and-sees-enterprise-production-use-in-first-year
- A2A 加入 AAIF（2026-08）：https://a2a-protocol.org/latest/blog/2026/08/27/a-new-chapter-for-a2a-joining-the-agentic-ai-foundation/
- A2A / MCP / FIPA 对比（arXiv 2507.10644）：https://arxiv.org/html/2507.10644
- cA2A 信任分析（2026）：https://agentrust-io.com/research/ca2a/v3/paper.pdf
- FastA2A：https://pypi.org/project/fasta2a/
- AG-UI 状态管理：https://docs.ag-ui.com/concepts/state
- AG-UI 开发者指南（CopilotKit）：https://www.copilotkit.ai/blog/developers-guide-to-the-ag-ui-protocol
- Temporal × LangGraph 持久化执行：https://temporal.io/blog/temporal-langgraph-plugin-durable-execution
- LangGraph durable execution：https://docs.langchain.com/oss/python/langgraph/durable-execution
- Azure Durable Task for LangGraph：https://techcommunity.microsoft.com/blog/appsonazureblog/introducing-azure-durable-task-for-langgraph-agents/4574019
- Resume Means Resume（arXiv 2608.03836）：https://arxiv.org/html/2608.03836v3
- Agent Skills 概览：https://inference.sh/blog/skills/agent-skills-overview
- Agent Skills（AI Wiki）：https://aiwiki.ai/wiki/agent_skills ；https://www.claudemap.org/en/explore/agent-skills-standard
- SKILL.md 规范与跨 Agent 使用：https://codex.danielvaughan.com/2026/05/05/agent-skills-open-standard-portable-skills-codex-cli-cross-agent/
- ACP SDK（TypeScript，agent/client 两侧）：https://agentclientprotocol.com/libraries/typescript ；Rust：https://crates.io/crates/agent-client-protocol/0.8.0
- A2A 服务端托管（Microsoft Learn）：https://learn.microsoft.com/uk-ua/agent-framework/hosting/self-hosting/a2a/server
- Codex 定价（Free 含 Codex）：https://www.shturl.cc/99a9cb609df03e2f31110def03a938c8
- 在 ChatGPT 套餐中使用 Codex（OpenAI 帮助中心）：https://help.openai.com/zh-hans-cn/articles/11369540-using-codex-with-your-chatgpt-plan
- 豆包免费额度活动（新京报，2026-10-30）：https://m.bjnews.com.cn/detail/1793340919129850.html
- 豆包工作降倍率、80%+ 日常任务可免费（36氪，2026-11-24）：https://eu.36kr.com/en/p/4082307978744707
- 豆包团队/企业订阅额度使用说明：https://www.doubao.com/work/docs/zh-cn/articles/071094041699-quota-rules
- TRAE 产品概况（TRAE CLI 面向企业旗舰版）：http://www.shturl.cc/04fcad1d5cd5b49f9ddd32b28bb9fff7
- TRAE 个人方案与定价（免费版 500 积分/月）：https://www.trae.cn/pricing
- TRAE 企业版概述：https://docs.trae.cn/enterprise_trae-enterprise-edition-overview
- TRAE 企业版套餐类型（CLI/OpenAPI 仅旗舰版）：https://docs.trae.cn/enterprise_billing-overview-for-trae-enterprise ；https://docs.volcengine.com/docs/86677
- TRAE 国际站套餐（Free 不含 SOLO）：https://docs.trae.ai/ide/new-plans-and-billing
- Cursor 免费版指南（2026）：https://continuumcode.ai/guides/cursor-free-plan/
- Cursor 论坛：免费版 CLI 额度与耗尽（2026-10）：https://forum.cursor.com/t/cursor-limits-on-free-plan/176500
- Cursor 定价：https://cursor.com/pricing