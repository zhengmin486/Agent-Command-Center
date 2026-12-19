# 架构设计草案

> 状态：Draft v2（2026-12-20 修订）
> 本版依据 DEC-009 定位收敛、DEC-010 双重身份（协调系统 / Agent）重写；技术选型仍为候选，不代表已最终批准。调研依据见 [RESEARCH_DUAL_ASPECTS.md](RESEARCH_DUAL_ASPECTS.md)。

## 1. 架构目标与双重身份

ACC 同时是两样东西，缺一不可：

1. **协调系统（Control Plane）**：面向外部异构 Agent 的状态与生命周期管理层——登记、观察、判定、交接、切换、审计。它回答“外部的工作发生了什么、该不该接管、交给谁”。
2. **Agent**：一个自身可被调用、有记忆、有决策、有工具、有权限边界的智能体——以同伴身份参与协作，而不只是后台服务。它回答“用户或其他 Agent 找到 ACC 时，它如何理解请求、调用协调能力、给出结果”。

两者的关系是同一内核的两个面：

- 协调能力是 Agent 面的**工具**；Agent 面是协调系统的**交互界面与智能层**。
- 两面共用同一套领域模型、事件账本、产物存储与能力适配层。
- **确定性内核，智能外壳**：状态判定、存活检测、路由、幂等与恢复全部由确定性逻辑完成；LLM 只用于语义任务（交接包生成/摘要、歧义分类、自然语言交互），不承担轮询。

设计约束（沿用并强化）：**免费套餐基线（DEC-016）**——所有被协调 Agent 与 ACC 自身均按免费套餐权限设计：不假设付费/企业权益（TRAE CLI、OpenAPI、豆包 AI 同事等），ACC 不自备 LLM API Key，额度耗尽按常态处理。其余约束：不重复外部 Agent 的专业能力（规划、编码、测试、审查）；低消耗（不靠持续 LLM 轮询，ACC 自身零 Token）；可恢复（事件日志是真相源，进程可随时重启）；可降级（任何能力缺失都退到人工桥接）。

## 2. 核心领域模型

| 对象 | 含义 | 关键职责 |
|---|---|---|
| Project | 长期目标 | 保存目标、范围、约束与整体状态 |
| Task | 工作项（不做任务拆解） | 保存输入、验收标准、依赖、状态与交付；只用于表达“多个 Attempt 归属于同一工作目标” |
| Attempt | 一次执行尝试（新增） | 带 `attempt_no`、`generation` / fencing token；所有状态写入必须携带 fence，防迟到写入覆盖新接手者 |
| Session | 一次具体执行上下文 | 关联 Agent、Attempt、上下文与执行状态；带 `managed_by`（`acc` / `user`） |
| Handoff | 交接包（新增，一等对象） | 生命周期 `draft → delivered → acknowledged → verified`；同时产出结构化 JSON 与可粘贴的 Markdown |
| Artifact | 可验证产物（新增） | branch+commit、patch、PR、文件集、测试报告；带类型、位置、版本与来源 |
| Agent | 执行者或执行能力提供方 | 描述类型、能力（observe / steer / resume / replace 四级）、接口与可用性 |
| Workspace | 实际资源集合 | 表示仓库、目录、数据库或外部资源 |
| Effect / Intent | 副作用账本（新增） | 有副作用动作执行前登记 intent、执行后登记 outcome；outcome 未知不得自动重试 |
| Quota | 配额快照（新增，免费基线） | 每个 Agent 账号的套餐（默认 Free）、可用额度/积分、重置窗口、耗尽事件；供路由与 `wait_for_reset` 使用 |
| Event | 状态与操作事件 | 追加写、唯一真相源；带 actor、attempt、fence、causation_id |

### 关系约束
- 一个 Project 包含多个 Task（工作项）。
- 一个 WorkItem 的多次执行对应多个 Attempt；Attempt 绑定 Session。
- 一个 Task 可以关联多个 Session（接力、分叉、复核）；一个 Session 可连续承担多个 Task，但保留执行区间与交付边界。
- Agent 与 Session 分离：Agent 是执行能力/工具身份，Session 是具体执行上下文。
- Task/Attempt 对 Workspace 的访问或修改应有记录，以支持冲突检测。
- 交接包须区分“已验证事实”“Agent 自述”“ACC 推断”“未知”。

## 3. 两面模块划分

### 3.1 协调系统面（Control Plane）

| 模块 | 职责 |
|---|---|
| Session Registry | 登记外部会话与 Managed 会话；记录 `managed_by`、所属 Attempt、上下文摘要、最后活动时间、交付信息 |
| Adapter Layer | 屏蔽不同 Agent/协议差异。**拉取型**（Managed）：ACP Client（如 `codex-acp`/`cursor-agent acp`；TRAE CLI 为企业专属，免费基线不可用）、CLI 子进程（`codex`、`doubao --list / --resume / -p`）；**推送型**（External）：装在宿主 Agent 里的 ACC Skill / MCP 工具主动上报检查点；**人工桥接**：复制粘贴指令与结果。每个 Adapter 显式声明能力等级，未知不默认为支持 |
| Signal & Liveness | 只信显式信号：进程退出、stdout 关闭、协议报错、429/quota、session closed、宿主推送的 checkpoint。判据用 last observable progress，不用 last activity；V1 禁止纯时间阈值自动接管 |
| Quota Ledger | 新增：记录每个 Agent 的套餐类型（默认 Free）、额度/积分/窗口信息（如可得）、重置时间与耗尽事件；为路由提供依据 |
| Handoff Engine | 生成、投递、确认、验证交接包；保证交接包里有 Artifact 引用而不只是散文；为免费配额设置体量预算（条目化、引用文件而非整段抄录） |
| Resource Router | 基于能力等级、配额与重置窗口选择路径：同会话换模型 → 同 Agent 新会话 → 换 Agent → **wait_for_reset（等额度重置）** → 人工桥接 |
| Event Store | 追加写事件日志；状态与交接包都是它的投影 |
| Policy & Approval | 审批策略、风险分级、幂等键、Effect/Intent 账本 |

### 3.2 Agent 面（Agent Runtime）

Agent 面是“操作协调系统的那个智能体”，由四部分组成：

- **Agent Loop**：perceive（事件 / 信号 / 用户或他方 Agent 的请求）→ decide（确定性规则优先，LLM 兜底）→ act（调用 Toolbelt）→ remember（写记忆与事件）。
- **Memory**：项目级记忆、工作项上下文、交接摘要；区分事实 / 自述 / 推断 / 未知，带来源、时间与可信度。
- **Toolbelt**：把 3.1 的协调能力包装成工具（登记会话、查询状态、生成交接包、发起续接、读取额度、登记 intent 等），默认以 MCP tools 形式暴露。
- **Surfaces（对外入口，单内核、多入口）**：
  1. **Agent Skill（SKILL.md）**——最轻量；宿主 Agent（豆包 CLI、TRAE、Codex、Claude Code 等）加载同一份说明与脚本，用宿主模型驱动 ACC 的 CLI/MCP。此模式下 ACC 不需要自己的 LLM。
  2. **MCP Server**——把协调能力开放给任意 MCP 宿主（豆包工作“自定义连接器”支持 HTTP / STDIO，可直接接入）。
  3. **A2A Server（预留）**——以 Agent Card 声明能力，供远程/跨组织的对等 Agent 委派任务。
  4. **ACP Agent（可选）**——反向实现 ACP Agent 侧，使 ACC 能作为外部智能体出现在 IDE 中（优先级最低）。
  5. **Workbench / CLI**——人直接使用的入口。

Agent 面的运行模式：
- **Embedded（寄生式智能）**：作为 Skill / MCP 被宿主加载，理解与表达由宿主模型完成，零额外 Token。**免费套餐基线下的默认且唯一形态（DEC-016）**；同时承担“推送型通道”——Agent 在工作检查点把状态与交接包写回 ACC。
- **Standalone（独立进程 + 自有模型）**：需要自备模型或 API Key，免费基线下取消/后置，不进入 V0.1。

面向免费套餐的宿主机形态（待实测确认）：豆包工作「自定义连接器」（MCP，HTTP / STDIO）；TRAE（桌面端，免费版支持 Skills / MCP / 自定义智能体）。

### 3.3 共享底座

Event Store（append-only）+ 领域状态投影 + Artifact Store + SQLite（WAL）起步。Event log 为唯一真相源；重启后由事件重建状态。

## 4. 核心运行闭环

### 4.1 协调闭环（对外的“工作连续性”）

1. 用户或宿主 Agent 提交目标或求助；ACC 登记为 Task（工作项），**不拆解任务**。
2. 选择执行者并创建或连接 Session（Managed 优先），记录为 Attempt + fence。
3. 执行过程中由 Adapter 采集显式信号与进度，写入事件日志。
4. 检测到失效（进程退出、额度耗尽、会话回收、显式报错）→ 分类（可重试 / 可切换资源 / 可接管 / 等额度重置 / 需人工）。
5. 生成 Handoff（结构化 + Markdown，遵循配额体量预算）→ 按 Resource Router 选路径续接（同会话换模型 → 同 Agent 新会话 → 换 Agent → wait_for_reset → 人工桥接）。对 External Session，交接包可由用户粘贴，或由宿主 Agent 内的 ACC Skill 推送回执。
6. 新 Attempt 接手并回执“我理解要做什么”；记录是否发生重复劳动。
7. 结果验收后关闭 Attempt/Handoff；全过程可审计。

### 4.2 Agent 闭环（对内/对外的“同伴”）

1. 收到请求：来自人（对话/工作台）、宿主 Agent（Skill/MCP 工具调用）或对等 Agent（A2A）。
2. 理解意图：查询状态、请求接管、登记工作、查询进度、请求审批等。
3. 查询领域状态与记忆 → 用确定性规则给出结论或动作；语义性判断用 LLM，输出落到枚举值。
4. 调用 Toolbelt 执行动作（必要时触发 4.1 的协调闭环），受 Policy & Approval 约束。
5. 写入记忆与事件，以结构化 + 可读形式回复。

### 4.3 两面的交汇点

- 协调闭环的每个判定点（是否接管、交给谁、交接包怎么写）可由 Agent 面用自然语言解释、请示或由人确认。
- Agent 面所有动作都以协调系统的领域对象留痕，不存在“Agent 私下做的事”。

## 5. 状态建模原则

必须分别维护，不能互相推导：

- **Task lifecycle**：待处理、执行中、阻塞、待验收、完成。
- **Attempt lifecycle**：已创建、运行中、已交付、已失效、已取消；带 generation/fence。
- **Session lifecycle**：已创建、运行中、等待输入、已结束、失联（仅 Managed 会话可判“失联”）。
- **Agent availability**：可用、繁忙、不可用。
- **Handoff lifecycle**：draft → delivered → acknowledged → verified。

不能仅凭 Session 结束就推断 Task 已完成，也不能仅凭 Agent 在线就推断任务正在推进。

## 6. 安全与人工控制

- 对删除、覆盖、发布、部署等有明显副作用的操作设置审批策略。
- Adapter 声明权限范围与可执行操作（含权限模式：如豆包 CLI 的 `ask_always / ask_risky / always_allow`，TRAE 的 `default / plan / auto / bypass_permissions`）。
- 记录关键操作的发起者、参数摘要、审批人和结果。
- 对重复执行建立幂等键与 Effect/Intent 账本；**outcome 未知 ≠ 失败**，禁止自动重试。
- 对外部 Agent 的状态和结果保留来源标识，避免把未经验证的陈述当作事实。

## 7. 候选技术方向（未定）

- 运行时：TypeScript（Node ≥ 22）或 Python；ACP 官方 SDK 覆盖 TypeScript / Rust / Python / Kotlin，两种语言均可做 ACP Client。若复用 Concord（Node/TS）代码，TypeScript 成本更低。**ACC 核心不引入 LLM SDK / API Key 依赖**（DEC-016）。
- Coordinator：自建确定性状态机（首选），或复用 Temporal 等持久化执行引擎（后置）。
- 存储：SQLite（WAL）起步；PostgreSQL 视规模升级。起步不引入 Redis / Celery。
- 分发形态：SKILL.md（Agent Skills 开放标准）+ MCP Server——两者都不消耗额外 Token，符合免费基线。
- 界面/事件：WebSocket / SSE；如做通用工作台可评估 AG-UI 事件模型。
- 前端：React + TypeScript。

评估重点：免费套餐下是否可运行（一票否决项）、长期运行可靠性、可恢复性、状态一致性、调试能力、外部 Agent 接入难度、部署成本、与 Agent Skills / MCP / ACP 生态的契合度。

## 8. 待解决的架构问题

1. Agent 面 V0.1 先落地哪种入口（Skill / MCP Server）？宿主 Agent 对两类的实际支持度如何（豆包工作自定义连接器、TRAE 的 Skills/MCP 在免费版下是否可用）？
2. ACC 以“团队同事”身份存在（如豆包工作伙伴/AI 同事）需要企业租户与付费能力，免费基线下不纳入，是否作为后续可选增强？
3. Attempt 的 fencing 如何落到具体存储（单调递增 generation / 租约）。
4. Handoff 的“已确认、已验证”判定标准与重复劳动率的度量口径；交接包的体量预算定多少。
5. 豆包 CLI 在免费账号下是否可用；其事件流格式、退出码与额度耗尽表现；Codex CLI（Free）经 ACP 适配或 App Server 的可用性与限额表现。
6. 工作区冲突检测做到文件级、仓库级还是资源声明级？
7. 记忆如何区分事实、假设、决策和过期信息？
8. 哪些动作必须审批，哪些可按策略自动执行？
9. 跨越额度重置窗口的“等待”如何建模（wait_for_reset 的定时器、超时与用户提醒）。
10. 跨组织/远程 Agent 场景下是否启用 A2A，以及 Agent Card 如何与本地能力声明统一。