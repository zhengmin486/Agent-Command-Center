# 决策记录

本文记录已经确认的产品/架构方向，以及仍待讨论的问题。只有明确标记为“Accepted”的条目才视为已决定。

> 修订：2026-12-20 依据定位收敛结论（见 DISCUSSION_LOG）与“协调系统 + Agent 双重身份”的确认，对 Accepted 区做了校准，并新增 DEC-009 起各条。

## Accepted

### DEC-001：产品定位为异构 Agent 协调中枢
- 状态：**Superseded by DEC-009**（原 Accepted）
- 原决定：系统面向多个独立 Agent、并行会话与执行工具，负责自主规划、调度、状态跟踪、上下文交接、异常处理和结果汇总。
- 废弃原因：其中“自主规划、任务拆解”属于可下放给外部 Agent 的通用能力，与 DISCUSSION_LOG §2.1、§4.1 冲突。保留部分（状态跟踪、上下文交接、异常处理、结果汇总）见 DEC-009。

### DEC-002：Coordinator 不替代专业执行者
- 状态：Accepted
- 决定：由协调中枢管理工作网络，具体执行仍由外部 Agent、模型或工具完成。
- 原因：保留现有工具的专业能力，避免重复建设。

### DEC-003：不绑定单一 Agent 产品或模型
- 状态：Accepted
- 决定：系统采用可扩展接入层，允许 MCP、API 和人工桥接等接入方式。
- 原因：外部 Agent 能力与开放程度不同，系统不能依赖单一供应商。

### DEC-004：任务状态与执行会话分离
- 状态：Accepted
- 决定：Task 与 Session 是不同领域对象，分别维护生命周期。
- 原因：一个任务可能跨多个会话执行；会话结束不等于任务完成。

### DEC-005：关键操作支持人工审批
- 状态：Accepted
- 决定：对有副作用或高风险操作保留人工审批机制。
- 原因：自主协调需要可控性和可审计性。

### DEC-006：先实现真实可用的协调闭环
- 状态：Accepted
- 决定：先验证规划、分配、会话交接、状态跟踪和恢复，再逐步提高自主化程度。
- 原因：避免为了“多 Agent”堆砌角色或过早追求全自动化。
- 备注：其中“规划、分配”按 DEC-009 收窄为“工作项登记与资源选择/切换”。

### DEC-009：定位收敛为“工作连续性与失效转移中枢”
- 状态：Accepted（2026-12-20）
- 决定：ACC 的核心资产是**工作状态的持久化与失效转移**（可类比 checkpoint + failover 控制器），不是任务图或调度优化器。规划、拆解、编码、测试、审查一律下放给外部 Agent。任务图若保留，只用于表达“多个 Attempt 归属于同一工作目标”，不作为调度优化对象。
- 原因：单个 Agent 已能独立完成的工作不需要 ACC；ACC 的不可替代性来自跨执行者、跨会话、跨模型、跨环境的连续性。

### DEC-010：ACC 的双重身份——协调系统（Control Plane）+ Agent
- 状态：Accepted（2026-12-20）
- 决定：项目同时按两个方面建设，二者缺一不可：
  1. **协调系统面**：对外部异构 Agent 做登记、观察、存活判定、交接、资源切换、审计的“控制平面”。回答“外部的工作发生了什么、该不该接管、交给谁”。
  2. **Agent 面**：ACC 自身是一个可被调用、有记忆、有决策、有工具、有权限边界的 Agent，以同伴身份参与协作。回答“用户或其他 Agent 找到 ACC 时，它如何理解请求、调用协调能力、给出结果”。
- 关系：协调能力是 Agent 面的工具；Agent 面是协调系统的交互界面与智能层。两面共用同一套领域模型、事件账本和适配层。
- 约束：确定性内核 + 智能外壳。状态判定、存活检测、路由、幂等与恢复由确定性逻辑完成；LLM 仅用于语义任务（交接包生成/摘要、歧义分类、自然语言交互），且不依赖持续 LLM 轮询。

### DEC-011：Session 分两类——Managed 与 External
- 状态：Accepted（2026-12-20）
- 决定：领域对象 Session 增加 `managed_by`：
  - **Managed**：由 ACC 拉起的执行会话（如 `traecli acp serve`、`doubao -p/--resume` 子进程）。进程退出、stdout 关闭、协议报错均为可信的显式信号，生命周期可控。
  - **External**：用户自己在 IDE/桌面端打开的会话（如 TRAE IDE 窗口对话、豆包工作桌面端会话）。ACC 只能登记、观察（若有接口）与人工桥接，不能仅凭时间阈值判定其失效。
- 原因：两类会话的可得信号与可控程度根本不同；不区分会导致“把不可控会话当可控”或“把进程退出误判为任务失败”。

### DEC-012：首批被协调对象与接入形态
- 状态：Accepted（2026-12-20）；接入优先级已由 **DEC-016** 按免费套餐基线修订
- 决定：Phase 1 首批接入 **豆包工作（豆包 CLI）** 与 **TRAE（TRAE CLI，ACP）**；Codex、Cursor 排后。接入形态优先级：
  1. ACP（`traecli acp serve`，ACC 作为 ACP Client；也适用于 Codex/Cursor 等已提供 ACP 的 Agent）
  2. CLI 子进程（`doubao --list` / `doubao --resume <session-id> -p` / `doubao -p`）
  3. 人工桥接（External Session 的默认降级路径）
- 命名约定：文档中的“豆包工作”统一写作“豆包工作（豆包 CLI）”，**不再使用“WorkBuddy”指代**，避免与腾讯 WorkBuddy AI 混淆。
- 原因：公开文档显示这两者已提供程序化入口；TRAE CLI 的 ACP 能力覆盖新建/列出/续接/分叉/取消/换模型/用量上报，是当前最完整的目标。
- 修订说明：TRAE CLI 属企业旗舰版权益，免费套餐下不可得；按 DEC-016，首批顺序改为 Codex CLI 优先，TRAE 降为 External-only。

### DEC-016：免费套餐优先（Free-tier baseline）
- 状态：Accepted（2026-12-20）——**本约束覆盖所有与接入对象相关的设计**
- 背景：假设用户所有 Agent 账号均为免费套餐。免费套餐的能力、配额与恢复窗口与付费/企业版差异很大，且“额度耗尽是常态，不是异常”。
- 决定：
  1. **不假设任何付费或企业专属能力**。TRAE CLI / OpenAPI / Admin API 属 TRAE 企业旗舰版，免费版没有；免费版 TRAE 只有桌面端 / 网页 / 移动端，ACC 拿不到程序化会话接口。豆包工作的 AI 同事、团队工作伙伴等企业能力同理不作假设。Codex Cloud 不在 Free/Go 套餐内。
  2. **ACC 自身不使用付费 API Key、不自建 LLM 轮询**。只用确定性逻辑；Agent 面在免费基线下的默认且唯一形态是 **Embedded**（借宿主 Agent 的模型，通过 SKILL.md / MCP 调用 ACC）。Standalone 自有模型模式取消或后置。
  3. **配额是一等约束**。Resource Router 增加 `wait_for_reset` 路径与额度感知：优先低倍率/免费模型（如豆包工作对低消耗任务有免费机制），记录各 Agent 的额度重置窗口（豆包：签到额度、按日重置；TRAE：500 积分/月；Codex：滚动 5 小时窗口；Cursor：有限且不公开数字），额度耗尽时触发交接而不是重试。
  4. **逆向通道（Push over Pull）**：对拿不到 CLI/API 的 Agent（免费版 TRAE、豆包工作桌面端），由装在其中的 ACC Skill / MCP 工具在检查点主动向 ACC 写入状态与交接包（标注为“Agent 自述”，不等于已验证事实）；拿不到 Skill 装载能力时退到人工桥接。
  5. **接入优先级修订 DEC-012**：Codex CLI（ChatGPT Free 已包含，本地可用，有 ACP 适配与 App Server）成为首选 Managed 目标；豆包 CLI 在免费账号下是否可用待实测，可用则第二；TRAE 降为 External-only（人工桥接 / Skill 推送）；Cursor CLI 免费额度极小，只作额度耗尽场景的验证对象。
  6. 一切自动化路径必须有免费套餐下的降级链：Managed（ACP/CLI）→ Embedded 推送（Skill/MCP）→ 人工桥接。
- 原因：用户当前不使用付费套餐；任何依赖付费或企业权益的设计在真实使用中不可运行。

### DEC-017：Agent 面采用“单内核、双入口”——Skill + MCP 并行，API 模型后置
- 状态：Accepted（2026-12-20；第 3/4 条经 DEC-029 修订——独立 API 层改为显式可选，默认宿主层仍零模型调用、零 API Key）
- 背景：ACC 本体的形态有三个候选方向：① 手动接 API 模型（自建 LLM 循环的独立 Agent）；② 通过宿主 Agent 的 MCP 连接；③ 单纯的 Skill。
- 决定：三者不是三选一，而是同一内核的不同外壳。
  1. **一个内核**：`acc` CLI + 本地存储（SQLite / 事件日志）+ 协调能力实现。工具的输入输出用**同一份 JSON schema**定义，由它生成 CLI 子命令与 MCP tools 两套壳，避免两条代码路径分叉。
  2. **两个 P0 入口并行**：**Agent Skill（SKILL.md + 脚本）**与 **MCP Server（stdio / HTTP）**。Skill 负责“何时想到 ACC、怎么调用、以什么格式汇报”；MCP 负责“结构化、类型化的工具调用”。按宿主能力选择：能装 Skill 且能跑命令的宿主（豆包 CLI、TRAE、Codex 等）优先 Skill（渐进披露、更省配额）；只能配连接器或需要类型化调用的宿主（豆包工作「自定义连接器」）走 MCP。
  3. **方向 ①（手动接 API 模型）不列入路线图**：它会自付 API Key（违反 DEC-016），且把 ACC 做成“又一个通用 Agent”（违反 DEC-009）。ACC 需要语义判断的两处（交接包措辞、歧义分类）由已“在场”的宿主模型顺手完成，或用确定性模板生成。
  4. **自主性 ≠ 自建 API 模型**：若 Phase 3 需要无人值守巡检，优先评估“调度器 + 免费宿主 CLI 无头模式（如 `doubao -p`、`codex exec`）借脑”，仍不默认接付费 API；只有确认借脑不可行且用户明确接受付费时，才重新评估自带模型。
  5. **v0.8 修订（DEC-029）**：用户明确要求把 Agent 能力分成两层——第一层仍是默认的宿主驱动层（Skill/MCP/CLI，零模型调用、不需要 API Key）；第二层是显式启用的独立 API Agent 层（`acc agent run`，OpenAI 兼容 API + 窄工具白名单 + 同内核审计/审批/fence）。第 3 条“不列入路线图”据此改为“不默认启用、不自动索要 API Key；仅显式 opt-in 时可作为独立 Agent 运行”。
- 影响：DEC-013 中“Agent 面入口”的落地形态以此为准；ARCHITECTURE §3.2 已同步改写。
- 原因：在免费套餐基线（DEC-016）下，Skill 与 MCP 都能做到零额外 Token、零 API Key，且覆盖不同宿主能力；API 模型是成本最高、与定位冲突最大、当前又非必需的方向。

### DEC-018：协调净收益约束（低开销优先）
- 状态：Accepted（2026-12-20）
- 背景：ACC 的存在意义是降低协调成本；如果为了“证明可靠”而增加大量重复验证、手续或每个小步的记账，协调成本被转嫁成项目执行成本，净收益为负。典型反例：Cursor 接手项目时从 GitHub 读仓库，还没改文件额度就耗尽。
- 决定：
  1. **总成本最小**，不是“记录越多越好”。协调层开销必须低于它避免的返工、重复劳动与人工搬运。单次任务若 `n·o ≥ p·L`（n 小步、每步开销 o、中途失效概率 p、无检查点损失 L），则不启用执行侧留痕协议。
  2. **默认由协调层无侵入付费**：被动工作区快照（`acc snapshot`）、仓库事实读取、交接包拼装由 ACC/协调方承担，不消耗执行 Agent 的额度；执行方只在“长任务、跨会话、失效概率高”时，按与正常工程习惯重叠的**小里程碑**（如一次逻辑改动 + 测试/提交）留一行结构化进度（done/next/blocked），不做每步 ACC 调用、不搬运完整 transcript。
  3. **只在接续边界做较重的工作**：正常执行路径不加额外验证；`acc resume` 输出限制在约 1–2 KB（只给定位与开工所需的最小充分信息），不返回全量事件或完整会话；接手方从“跑验收命令 → 首次有效修改”入手。
  4. **不引入**：完整事件溯源重放、全量 transcript 迁移、重型多角色集群与每轮独立审计（在 v0.1 阶段）；持久化执行引擎只借语义不搬运行时。
  5. **指标**：新增“首次有效修改成本”（从接手到第一次有效文件修改消耗的额度/时间）作为交接质量主指标；ACC 净开销 = ACC 全流程耗时/额度 − 节省的人工交接成本。
- 参考：LoopX 的渐进式上下文投递（首读 3%–5%）、LongHorizon-Harness 的“仅可信状态算进度”、Gemini CLI 的影子 Git 自动检查点、agent-checkpoint-mcp 的极简 SQLite/MCP 检查点、Aider 的 git 自动提交、OmniRoute/LiteLLM 的配额感知路由；详见 `docs/RESEARCH_OPEN_SOURCE.md`。

### DEC-019：交接语义——失效方知情但额度不可知，接手方知情并主动拉取
- 状态：Accepted（2026-12-20）
- 决定：
  1. 被接替的 Agent 知道 ACC 存在，也知道“停止/额度耗尽会被接手”，但**通常不知道自己的剩余额度**；因此不要求它判断额度、不要求它临终前生成交接包或做额度触发的检查点。它只按 ACC Skill 约定在小里程碑留痕，任何停止点都尽量是可接续点。
  2. 接手方知道 ACC 存在，可以**主动拉取**：一条 `acc resume --work <W>`（或仓库内 `.acc/resume.md`）即可获得精简接手入口；用户只需一句“接手 ACC 里的 W-x”。
  3. 交接包由协调方**事后拼装**：从可核验产物、工作区快照、已有结构化进度与外部失效信号生成；失败方最后的自述只当线索，不当事实；未知照实标注。
  4. 失效检测靠外部信号：Managed 适配器看退出码/限流报错；External 靠用户反馈或日志停滞；ACC 不预测额度，只在发现“停了”时封存最后持久状态。
  5. 正常验收路径补齐为 `work accept / work reject`，验收人必须合格且不得自验；`handoff verify` 是等价路径但同样受约束。
- 原因：额度耗尽可能毫无预兆，优雅退出不可依赖；把成本压给最便宜的协调层，并让知情的接手方一次拉取到位，才符合 DEC-018 的净收益约束。

### DEC-020：v0.2 远程薄片——Node / Approval / Wake 的边界与安全约束
- 状态：Accepted（2026-12-21）
- 背景：用户出门期间需要手机宿主（豆包移动版或其他可切到 Sora 的 Agent）通过 ACC 远程操控 Sora 上的 Agent；云主机 Agent 也应能作为控制方。开源参考（Omnara / Happy / TaroBird / Termopus）收敛出的共同模式是：执行机常驻 daemon 主动出站连接控制面、设备配对、工具级审批、一次性授权。ACC 不应等传输层完备才定义这些对象，也不应在未验证真实宿主前引入重型基础设施。
- 决定：
  1. **v0.2 只做本地可验证薄片**：`node`（register / heartbeat / bind / list / show）、`approval`（request / list / show / decide）、`wake`（配置命令、计划、执行、记录）。不实现网络传输、设备配对、中继、E2E、MCP 壳；这些留给 v0.3。
  2. **Node 是执行节点**（Sora / 云主机等），`heartbeat` 只更新状态与 `last_seen_at`，不凭时间阈值自动判离线；Agent 通过 `agents.node_id` 绑定宿主，`wake` 前校验 Node 不是 `offline/disabled`。
  3. **Approval 是独立一等对象**：默认指纹为 `work/attempt/agent/action/scope/risk/expires_at` 的规范化 SHA-256 前 16 位；支持 `--fingerprint` 校验，防止批准被套到另一个动作；过期自动落 `expired`。`--by user` 为本人；Agent 审批人须 role=reviewer/both，且不能是目标 Agent 或 `requested_by`；`risk=high` 只能由 `user` 决定；批准一次性消费，`wake --execute` 时写入 `consumed_at/consumed_by`，重复使用被拒绝。`resume`/`status` 展示待审批。
  4. **Wake 受控**：`wake` 默认只生成 `planned` 计划，不启动进程；`--execute` 必须同时满足已批准且未过期的 `--approval`（目标 Agent/work 匹配）、Agent 能力声明包含 `wake`、用户通过 `agent wake-config` 预先配置 `wake_command`、Node 在线、配额可用。请求方不能内联传入命令。失败/超时不自动重试，写入 `wakes` 与事件日志。
  5. **部署方向不变**：ACC Core 常开（优先云主机/常开主机）+ Sora Node 主动出站连接 + 多 Host（手机宿主 / 云主机 Agent 作为控制方）；云 Agent 只是另一个 Host，不能自批高风险审批、不能自验；具体传输与托管拓扑见 DEC-021。
- 原因：先把最危险的三件事——远程入口、授权、执行——以确定性对象和可回归测试的约束固定下来，后续替换传输层即可；不引入 Omnara 的完整 agent loop/Postgres+worker 栈、不照搬 TaroBird/Termopus 的 AGPL 代码，符合 DEC-018 的净收益约束与 DEC-019 的低配合前提。

### DEC-021：远程传输与部署拓扑
- 状态：Accepted（v0.3 部分落地，2026-12-21）
- 候选：
  - **Node 出站连接**：Sora Node 主动 WebSocket/mTLS 连接 ACC Core 或自建 relay，无入站端口、无 SSH key；Core 常开（云主机或常开设备），Sora 休眠/关机时无法唤醒。
  - **Host 入口**：手机宿主优先通过 remote MCP/HTTPS 调用少量 ACC 工具（`resume / status / approval / wake`）；能切到 Sora 宿主的 App 可复用 Sora 上已装的 Skill/CLI。
  - **网络与配对**：个人自用可先走 Tailscale/Headscale；备选自建 frp/Cloudflare Tunnel；应用层再做 QR + 短码配对、设备 token、TLS，E2E 与 HARP 式动作签名后置。
  - **Agent 审批桥接**：优先接 ACP `session/request_permission`（Codex/其他 ACP CLI）或 OpenCode permission reply；MCP elicitation 仅用于结构化询问，不当作完整审批系统。
- v0.3 已决定并落地（复用上游，不自写协议）：
  1. **MCP 壳**：`prototype/acc_mcp.py` 用官方 MCP Python SDK（MIT）的 `MCPServer` 只读 stdio，暴露 10 个窄工具（`acc_status / acc_resume / acc_agent_list / acc_approval_list / acc_wake_list / acc_work_create / acc_approval_request / acc_approval_decide / acc_node_heartbeat / acc_wake`）；内部通过子进程调 `acc.py`，保持单一内核，不暴露完整 CLI、`events`、`agent wake-config` 或任意 shell。
  2. **远程传输**：复用 Supergateway（MIT，`npx -y supergateway`）把 stdio 转成 Streamable HTTP，使用其 `--apiKey` 与 `--tools` 白名单；首个验证拓扑只监听 `127.0.0.1:8765`，Bearer token 鉴权。
  3. **宿主替身**：`prototype/acc_host.py` 用官方 MCP `Client` + Streamable HTTP 调用上述工具，验证“远程宿主 → ACC → 审批/唤醒”的闭环。
  4. **验证边界**：已通过 stdio MCP 回归测试与本机回环 + Supergateway 的 `tools/status` 验证；未安装 Tailscale/Headscale/frp/cloudflared，未用真实手机宿主或第二台电脑验证。
- 仍待后续决定/验证：first relay 落在 Sora 本机还是云主机；Sora Node 主动出站连接与 relay 的协议/部署；豆包移动版能否作为宿主装载 ACC Skill/MCP 或切到 Sora 控制设备；设备配对、按角色 token、TLS/mTLS 与 E2E 的具体方案；ACP 审批桥接的真实适配。
- 参考：`docs/RESEARCH_OPEN_SOURCE.md` §6。

### DEC-022：v0.4 移动审批桥——本人手机侧的签名单次审批
- 状态：Accepted（2026-12-21）
- 背景：用户手机侧无法在豆包宿主内完成某些桌面授权；ACC 不能绕过宿主设备权限，但可以把“待授权的具体动作”纳入 ACC Approval，由本人在手机网页上确认，再由 Sora/PC 侧执行器消费审批。开源参考收敛出的最小组合是：RelayKit 的签名单次链接 + detached webhook 思路、Agent Vault 的手机 H5 审批页、Foreman 的 HMAC 防伪/白名单/超时拒绝、OpenLeash 的 action_hash 单次审批 token。
- 决定：
  1. **不先做原生 ACC App**：v0.4 用本机 Python 标准库 HTTP 服务提供移动 H5 审批页（`acc bridge serve`），手机浏览器即可打开；后续需要时再接现有手机宿主或 PWA。
  2. **链接即能力，但必须受限**：`acc approval link` 为 `pending` 审批签发 `approval_id + token_id + nonce + fingerprint + expires_at` 的 HMAC-SHA256 签名链接，写入 `approval_tokens`；链接单次使用、短时过期、绑定动作指纹；GET 只展示，POST 才决定，避免浏览器/邮件扫描器误批准。
  3. **发起方不能拿到审批能力**：`approval link` 只在本地 CLI 暴露，不加入 MCP 工具列表；链接只发给本人，不返回给请求方 Agent，避免同机 Agent 自批。
  4. **复用同一决定内核**：移动审批 POST 调用与 CLI `approval decide` 相同的 `decide_approval()`（`decided_by=user`、`via=mobile`、记录 `token_id`），仍受风险/角色/指纹/过期/一次性约束；只有 `approved` 且未消费的审批才能用于 `wake --execute`。
  5. **网络与身份边界**：默认只监听 `127.0.0.1`；局域网需显式 `--host 0.0.0.0`，仅用于可信 Wi-Fi/私有网络，不得直接暴露公网；本版没有设备配对、TLS/mTLS、E2E、公网 relay 与自动推送。HMAC 密钥优先 `ACC_BRIDGE_SECRET`，否则保存在本地数据库 `settings` 表。
- 原因：以最小协调成本补齐“手机能审批 Sora/PC 具体动作”的闭环；复用已验证的审批状态机，不引入 Node/React/数据库等重型依赖，也不把审批入口做成发起 Agent 可自批的工具。桌面宿主自己的权限弹窗仍由宿主控制，ACC 不模拟、不绕过。
- 参考：`docs/RESEARCH_OPEN_SOURCE.md` §6、`prototype/README.md` v0.4 节。

### DEC-023：v0.5 PC 本地桌面执行器——不绕过宿主，改为 ACC 自己的执行通道
- 状态：Accepted（2026-12-21）
- 背景：豆包移动端的「前往电脑版操作 / 手机上不支持当前操作」是宿主 App 的设备权限边界；v0.4 移动审批桥只能审批动作，无法让宿主放行桌面控制。要真正让“PC 授权一次、之后手机逐次批准”成立，需要一个由用户本机授权、可直接操作桌面的本地执行器，而不是继续要求宿主授权。
- 决定：
  1. **PC 一次授权 + 手机逐次审批**：用户在 PC 本机显式运行 `acc executor enroll --node <N> --confirm-pc`；之后所有 `desktop.*` 动作仍必须由本人在手机审批页逐次批准，执行器不提供“永久放行”。
  2. **窄白名单，不执行任意 shell**：仅允许 `desktop.screenshot / desktop.click / desktop.type_text / desktop.press_key`；复用 pywinauto（BSD-3-Clause，Windows UI 自动化/输入）、Pillow（HPND，截图）、pywin32（PSF，剪贴板），不自写底层输入。
  3. **参数绑定指纹**：`approval request --payload` 的规范化 JSON 参与 `approval_fingerprint`；`desktop.*` 必须提供 payload；修改 payload 会导致指纹失配，不能把批准套到另一组坐标/文本上。
  4. **执行器只认 user 的一次性批准**：`executor serve` 只执行 `approved`、未过期、未消费、`decided_by=user`、指纹与当前字段一致且在白名单内的审批；执行前原子消费并写 `consumed_by=EX-n` 与 `executor_runs` / 事件；失败不自动重试。
  5. **边界声明**：ACC 本地执行器不改变、不模拟、不绕过豆包宿主权限弹窗；它是 ACC 自己的 PC 执行通道。PC 授权记录目前在本机 SQLite，同一 Windows 用户下不是强隔离；独立服务账号、设备配对证书、TLS/mTLS、窗口白名单/前台校验后置。
6. **移动审批页极简**：待批准页面只保留两个大按钮——左红「拒绝」、右绿「批准」，不展示元数据、说明或备注框；动作/参数/指纹仍存库并通过 CLI 审计。手机外链优先使用短链承载签名 token，便于在聊天中点击。
- 原因：把“授权难题”从请求宿主开放权限，转化为用户对自己 PC 上一次授权 + 按动作逐次批准的最小委托；执行面窄、可审计、可撤销，且复用成熟开源库，不引入重型运行时。
- 试运行：`trials/acc-local-executor-2026-12-21/README.md`（SORA 本机：截图/点击/中文输入/操作后截图均经移动审批桥批准后由 `executor serve` 执行）。

### DEC-024：默认授权改为会话审批（Agent 在聊天里问，用户文字回复批准/拒绝）
- 状态：Accepted（2026-12-21）
- 背景：移动端浏览器链接受短链域名被墙、隧道域名/临时端口不稳定、链接过长等因素影响，用户实际打不开；同时用户希望授权动作全部在会话内完成，由 Agent 全程操控，不切换网页。
- 决定：
  1. **默认流程**：`acc approval ask --id AP-x` 生成标准【ACC 授权请求】（审批号、动作、作用域、payload、风险、指纹、有效期）；Agent 原样发到聊天，用户下一条消息直接回复「批准」或「拒绝」；Agent 随后调用 `acc approval reply --id AP-x --reply "<用户原话>" --fingerprint <fp>` 记账。
  2. **严格解析**：`reply` 只接受明确的肯定/否定词（批准/同意/通过/approve/approved/yes；拒绝/不同意/驳回/reject/rejected/no，忽略首尾空白与句末标点）；含糊回复直接报错，审批保持 pending，Agent 必须继续追问。
  3. **审计字段**：会话审批固定写 `decided_by=user`、事件 `via=chat`，把用户回复原文（最多 400 字符）写入 `decision_note`；`approval.asked` 事件记录发起询问。
  4. **信任边界**：这是 Agent 中介的审批，ACC 不能密码学证明聊天中“批准”来自用户；依赖宿主 Agent 忠实引用用户最新、明确回复，禁止编造/推断/代批。需要更强身份保证时保留 v0.4 签名链接为备选。
  5. **执行衔接**：本地执行器与 `wake` 的门禁不变——仍要求 `approved`、未过期、未消费、`decided_by=user`、指纹匹配；会话批准同样一次性消费。
- 原因：把授权从“依赖公网可达的网页”改为“已有聊天通道内的明确文字回合”，避免把协调成本转成隧道运维成本，同时保持审批留痕与一次性约束。

### DEC-025：桌面授权范围改为一次任务（`desktop.task`），而非单个动作
- 状态：Accepted（2026-12-21）
- 背景：按动作逐次请求授权（一次点击一次批准）在实际签到/额度任务中需要连续多次打断用户，协调成本高于任务本身；用户要求「授权范围应当是一次任务，而不是一个动作」。
- 决定：
  1. **任务级审批对象**：桌面授权改为 `approval request --action desktop.task --scope <node>:desktop --payload '{"task":"...","actions":[...],"max_actions":N}'`；旧的单动作 `desktop.screenshot/click/type_text/press_key` 审批请求被明确拒绝并提示改用 `desktop.task`。策略只允许 `task / actions / max_actions` 三个字段，`actions` 必须是执行器白名单非空子集，`max_actions` 取 1–100（默认 20），规范化后的完整策略参与动作指纹。
  2. **一次批准、任务内自动执行**：`approval ask/reply` 仍以会话文字批准（`decided_by=user`、`via=chat`）；批准后任务内动作由 Agent 调用 `acc executor act --approval AP-x --action desktop.* --payload '{...}'` 排队，`executor serve` 校验任务授权仍有效、user 批准、未关闭、未过期、指纹匹配、作用域属于当前 Node、动作在白名单且在本任务 `actions` 内、payload 合法、未超过 `max_actions` 后自动执行；任务授权不因单个动作被消费。
  3. **任务边界与结束**：`desktop.task` 未指定 `--expires-at` 时默认 30 分钟过期；任务结束可 `acc approval close --id AP-x --reason ...` 提前关闭并取消排队动作；达到 `max_actions` 且无排队动作时自动关闭；过期任务自动落为 `expired` 并取消排队动作。关闭/过期后的任务不能再排队。
  4. **审计**：任务策略、每个 `EX-n` 动作的 queued/running/succeeded/failed/cancelled 状态、`approval.task_closed` 与 `approval.task_expired` 事件全部落库；`approval show` / `executor status` 展示任务进度与上限。
- 原因：把用户的审批粒度对齐“任务”这一自然单位，保留最小委托、白名单、上限、有效期与可提前关闭边界，同时避免把一次任务授权变成永久放行。
- 影响：DEC-023/DEC-024 中“逐动作审批、一次性消费”的执行方式由本决定取代；`wake` 等其他审批类型的一次性语义不变。

### DEC-026：本机 Agent 应用盘点——显式目录 + 只读探测 + 幂等登记（v0.5.1）
- 状态：Accepted（2026-12-21）
- 背景：Sora 本机已安装多个编码/桌面 Agent 应用（豆包、WorkBuddy/WorkBuddy AI、TRAE CN、Cursor、Qoder/Qoder CN、ZCode、千问、DeepSeek Harness、HireMe AI、Claude Code、Codex、Microsoft Copilot），但 ACC 的 `agents` 表此前只有 `doubao` 与 `workbuddy` 两条手工登记记录，无法看到本机 Agent 生态全貌。用户要求先参考开源项目，把所有本地 Agent 应用加入 ACC。
- 参考（只复用数据结构与探测思路，不复制代码）：
  - **CC Switch**（MIT，Rust/Tauri）：`workbuddy_config.rs` / `zcode_config.rs` / `dsh_config.rs` 体现按注册表、进程名、用户配置目录区分国内版/国际版与多入口的做法；
  - **OpenAgents registry**（Apache-2.0）：`registry/*.json` 用声明式元数据描述各 agent 的二进制、安装/校验与 adapter 边界；
  - **ACP Registry**（agentclientprotocol/registry）：稳定的 agent ID（如 `codex-acp`）与启动命令约定，为后续接 ACP adapter 保留命名对齐。
- 决定：
  1. **显式目录先行**：在 `prototype/acc.py` 内置 `LOCAL_AGENT_CATALOG`（14 个常见本机 Agent 应用），每条描述 id、名称、产品、类别、默认 role/formats、注册表 DisplayName 正则、可执行文件名/安装路径、CLI 名、配置目录与是否需要探测 CLI 版本。目录是代码内静态白名单，不从网络拉取、不扫描任意路径。
  2. **只读发现 `acc agent discover`**：Windows 下读取卸载注册表（HKLM/HKCU + 32/64 位）的 DisplayName/DisplayVersion/DisplayIcon/InstallLocation、当前进程路径、PATH 上的 CLI、少量已知安装路径与用户配置目录；据目录聚合证据并选择版本（运行中 `versions/x.y.z` > 注册表版本 > CLI `--version` 探测）。支持 `--json` 与 `--snapshot`（离线快照，供测试/复核）；非 Windows 只做 PATH/已知路径探测，不伪造注册表结果。
  3. **幂等登记 `--register --node sora`**：只登记有可执行文件/CLI/注册表证据的应用；仅有配置目录的标 `config-only` 并跳过。新 Agent 以 `role=executor`、`formats=manual`、`capabilities=unknown`、`wake_command=NULL`、`managed_by=user` 写入；已存在 Agent 仅补全空的 `product`/`node_id` 与「【本地发现】」备注，不覆盖 `role/capabilities/formats/plan/wake_command`。重复执行不新增记录、不追加 `agent.registered` 事件。新增落 `agent.registered`，更新落 `agent.discovered`，均由本机用户显式命令触发。
  4. **不夸大接入程度**：发现仅代表“本机存在该应用”；能力保持 `unknown`，不自动配置 `wake_command`，不声称已接 ACP/MCP/无头唤醒或已完成登录/配额验证；后续各应用需用真实 Adapter 逐项验证后再 `acc agent capabilities` 声明。
  5. **本机试运行**：在 Sora 的 `prototype/.demo-v05/trial.db` 登记后 `node sora` 关联 14 个 Agent（新增 12，更新 `doubao` 与 `workbuddy` 2）；`WorkBuddy` 与 `WorkBuddy AI` 分开登记（`~/.workbuddy` vs `~/.workbuddy-ai`）；仅发现 `.codebuddy` 残留配置目录、无程序，不登记。
- 原因：先把“有哪些本地 Agent、装在哪、能否识别”变成可审计的数据底座，避免一开始为每个厂商写定制适配；目录 + 证据 + 幂等 upsert 成本低，失败可重复跑，也不破坏已有手工登记的能力声明。
- 影响：`agents` 表与既有审批/唤醒/路由语义不变；新登记 Agent 在未验证前不能因为“已登记”被误认为具备 `wake`/`observe` 能力。后续 ACP/CLI adapter 可按同一 id 接入（如 `codex`、`claude-code`、`deepseek-harness`、`cursor`）。

### DEC-027：v0.6 常开部署架构——云主机 Core + Sora Node 主动出站 + mTLS 配对 + 进程守护
- 状态：Accepted（2026-12-21）
- 背景：路线图缺口 2 要求把 ACC 从“本机回环 + 手工命令”推进到真实常开部署：云主机常驻控制方、PC 主动出站、无入站端口、设备配对与 TLS/mTLS、进程守护，并能经跨网络链路完成受控桌面动作。
- 决定：
  1. **单真相源 Core**：新增 `prototype/acc_core.py`，云主机 `acc core serve` 提供 HTTPS + mTLS 中继，SQLite（默认 `~/.acc/acc.db`）仍是唯一真相源；Node 不接触审批/事件数据库，只通过受限 `/v1/node/*` API 心跳、轮询与回传结果。
  2. **TLS/mTLS 与设备配对**：`acc core init-tls` 用系统 `openssl` 生成私有 CA（强制 `CA:TRUE` 与 `keyCertSign/cRLSign`，满足 OpenSSL 3.5+ 严格校验）和带 SAN 的服务器证书；`acc core pair-code` 生成一次性 8 位配对码（TTL 30–3600 秒，只存 sha256）；`acc node pair --confirm-pc` 在 PC 本机换取客户端证书并保存；Core 存客户端证书 DER sha256，所有 `/v1/node/*` 请求强制校验证书指纹与 CN=node_id；`acc core revoke --node` 立即撤销（401）并清掉 PC 执行器授权。
  3. **Node 主动出站**：新增 `prototype/acc_node_agent.py`；`acc node agent --interval 2` 主动轮询 Core（不监听入站端口），领取 Core 已按 `desktop.task` 策略/白名单/上限校验过的 queued 动作，在 Node 本地再次校验动作白名单、参数、允许列表与本机 `confirm_pc` 后复用 `acc_executor.execute()` 执行并回传；结果回传最多重试 3 次；收到 401/403（证书撤销）以退出码 2 退出。
  4. **进程守护**：新增 `prototype/acc_supervise.py` 跨平台薄壳，子进程退出指数退避重启（2s→30s 上限）、日志/pid 落 `~/.acc/logs`、退出码 2 不重启；收到 SIGTERM/SIGINT 时先终止子进程再退出；提供 systemd unit 与 Windows 计划任务脚本示例（`deploy/`）。
  5. **网络可达性策略**：生产推荐 Tailscale/Headscale MagicDNS 或 frp TCP 透传固定入口；沙箱用 Pinggy raw TCP（60 分钟租约）完成端到端验证；Core 默认只绑定 `127.0.0.1:8787`。部署与运维说明见 `deploy/README.md`。
- 验证：2026-12-21 在云主机部署 Core + Pinggy TCP 隧道、在 Sora 部署 Node，实测 mTLS 配对、一次性配对码、心跳、远程白名单截图（`desktop.screenshot` → 1920×1080 截图回传路径）、任务授权达到上限自动关闭、Core/Node 进程被杀后 supervisor 自动重启并自动重连、`core revoke` 后 401；回归测试 `TestAlwaysOnDeployment` 覆盖无证书 401、配对、心跳、poll/result、幂等与撤销。
- 边界：Pinggy 免费隧道不是生产入口（60 分钟、端口会变）；未在真实 Tailscale/Headscale/frp 账号上部署；桌面执行器授权仍是单 Node 模型（`executor_enrolled_node`）；结果回传为 at-most-once；移动端 UI 与真实 ACP adapter 仍属后续缺口。

### DEC-028：v0.7 能力边界矩阵、失效接续闭环、旧 Attempt 防迟到写入与成本度量（议题 #2）
- 状态：Accepted（2026-12-21）
- 背景：v0.6 审查（GitHub issue #2）指出远程执行基础设施已成形，但“原生商业 Agent Session 能力”“Agent 失效接续闭环”“旧 Attempt 迟到写入与降级/故障边界”“资源/轮询/模型调用成本度量”仍缺证据或验证。用户要求按 2 号议题迭代 v0.7。
- 决定：
  1. **P0 四层能力边界矩阵**：新增 `adapter_capabilities` 表与 `acc adapter matrix|declare|probe`，把 `node_remote`（Node 桌面白名单执行）、`agent_integration`（发现/会话列举/读取/发消息/恢复/取消/结果读取）、`session_control`（启动/恢复/取消/读状态/发消息）、`handoff`（接收/续接/验收）四层分开；所有能力默认 `unknown`。`adapter declare --state supported` 必须附非空 `--evidence` 并记事件；`adapter probe` 只有在真实调用成功并拿到 session_id 时才声明 supported，凭据不足只保持 unknown 并记录失败证据。`adapter matrix` 单独展示 Node 远程执行与 ACC 交接内核（不得与原生商业 Agent 能力混写）。
  2. **Agent 失效检测与接续**：新增 `attempt_watches` 表与 `acc attempt watch|heartbeat|monitor`；`watch` 绑定执行进程 PID 与心跳阈值（默认 30s，可配），`heartbeat`/`attempt progress` 更新 `last_heartbeat_at`；`monitor` 扫描 `process_exit`（跨平台 PID 存活探测）、`session_closed`、`agent_unresponsive`，自动把 Attempt 落为 failed/blocked 并写 `failure.detected` 事件（source=`process_probe|session_state|heartbeat_timeout`）。`attempt diagnose` 给出失效分类与证据：Agent 类失效（quota/rate-limit/process/heartbeat/session/protocol/other）映射为 `agent_*`/`session_failure`/`unknown` 并 `is_agent_failure=true`；`network_unreachable`、`acc_service_fault` 映射为 `network`/`acc_service` 且明确 **不标记 Agent failed**。新增 `incidents` 表与 `acc incident record|list` 记录网络/ACC 故障；`attempt fail` 拒绝用基础设施原因给 Agent 记失败。
  3. **交接与验收证据门**：`handoff prepare` 增加 `--constraint`、`--decision`、`--snapshot-path`（由协调层调用 `acc snapshot` 并登记快照产物）；交接 JSON/Markdown/resume 渲染约束、已做决策与未知；若目标 Agent `handoff.receive != supported`，输出明确降级警告，不宣称其能自动接续。`handoff question` 记录接手方追问；`work accept` 与 `handoff verify` 若存在交接包则要求至少一个 `verification=verified` 的产物，错误提示“交接确认 ≠ 完成”；`continuity report` 输出从失效到验收各阶段时间差、失败后人工介入数（工作项级 `actor=user` 且非审批事件）、追问数、重复劳动核验与最终结果。
  4. **成本/流量度量与旧尝试栅栏**：新增 `resource_samples` 表与 `acc metrics sample|report`（跨平台读取进程累计 CPU/RSS/运行时长；`model_calls_total=0`、`token_usage_total=0` 如实反映 ACC 内核不调用模型）；Core 增加 `traffic_counters` 按 UTC 小时桶累计请求数与 JSON payload 字节（不含 HTTP/TLS 头），并保存 Node 上报的 `poll_interval_s`。继续沿用 Attempt `fence` 拒绝旧执行者迟到写入，并新增回归覆盖。
  5. **端到端演示与诚实边界**：新增 `prototype/acc_worker.py` 受控测试执行器（纯本地脚本，零 LLM）与 `prototype/demo_v07.py`，真实跑通“worker-a 写 slugify → 被终止 → monitor 检出 process_exit → route → handoff prepare（含约束/决策/快照）→ worker-b 读 `.acc/resume.md`/`.acc/resume.json` ack 后只补 word_count → 独立验证脚本 `VERIFY_OK slugify=3/3 word_count=3/3` → 产物核验 → work accept → continuity report”。演示报告必须标注“受控测试执行器，不是原生商业 Agent”；Sora 本机 Claude Code `--live` 探测因未登录返回 `no_credential`、token=0，相关能力保持 unknown，不得宣称已接入原生商业 Agent Session。
- 验证：`prototype/test_acc.py` 新增 `TestContinuity` 6 个用例；全量 25 用例在 Sora 实跑 **25 OK / 1 skip（131.6s，skip 为需系统 openssl 的 v0.6 用例）**，在云主机实跑 **25 OK / 1 skip（96.5s，skip 为仅 Windows 的桌面截图用例）**；真实端到端见 `trials/v07-continuity-2026-12-21/REPORT.md`（受控执行器，result=accepted，duplicate_work_avoided=true，manual_interventions_after_failure=0，handoff_questions=0）；能力矩阵与实测见 `docs/ADAPTER_MATRIX.md`；资源/流量见 `trials/v07-continuity-2026-12-21/RESOURCE_COST.md`。
- 边界：原生商业 Agent Session 控制、session.list/read/send/resume/cancel、真实 ACP adapter 仍未知/未实现；人工交接对照样本未采集；固定入口 Tailscale/Headscale/frp 未真实部署，仍是 Pinggy 临时隧道；多 Node 执行器授权与 at-most-once 回传边界未变。

### DEC-029：Agent 能力分成两层——宿主驱动层（默认）+ 可选独立 API Agent 层（v0.8）
- 状态：Accepted（2026-12-21）
- 背景：用户提出“把 Agent 能力分成两层：一层像现在这样由豆包作为宿主通过 Skill/MCP/CLI 驱动 ACC；另一层在必要时也可以接入 API，让 ACC 单独作为一个 Agent 使用，不需要其他宿主”。这是对 DEC-017“手动接 API 模型的独立 Agent 方向不列入路线图”的修订：默认宿主层仍然零 LLM、零 API Key，独立 API 层只作为显式 opt-in 的可选能力。
- 决定：
  1. **第一层 `hosted`（宿主驱动层，默认、常开可用）**：豆包等宿主 Agent 通过 `prototype/SKILL.md`、`acc_mcp.py` 或 CLI 驱动 ACC；ACC 充当确定性协调内核（登记、审批、fence、交接、验收、审计），自身不调用模型 API；模型成本归宿主。该层不要求 API Key。
  2. **第二层 `standalone_api`（独立 API Agent 层，显式启用）**：新增 `prototype/acc_agent_runtime.py` 与 `acc agent run --prompt ...`；ACC 在自身进程内运行最小 Agent loop，直接调用用户配置的 OpenAI 兼容 Chat Completions API（`/chat/completions`），不需要豆包或其他宿主。只有显式执行 `acc agent run` 才发起模型调用；默认安装/启动/宿主层操作行为不变、不会触发任何模型调用。
  3. **配置与密钥卫生**：配置来自环境变量 `ACC_API_BASE_URL`（默认 `https://api.openai.com/v1`）、`ACC_API_KEY`、`ACC_API_MODEL`；CLI 支持 `--api-key-env`（指定密钥所在环境变量名）、`--model`、`--base-url` 覆盖，不提供明文 `--api-key` 参数以免进入 shell 历史。API Key 只从环境变量读取，不写入 SQLite、不打印、不进入事件 payload；错误信息与审计日志中的 key 与 `sk-*` 模式会被脱敏。Base URL 必须 HTTPS；仅本机回环（`127.0.0.1`/`localhost`/`::1`）允许 HTTP 供本地测试/网关；拒绝内嵌凭据、查询参数与片段。
  4. **独立层仍受同一内核约束**：`acc agent run` 默认为 `acc-standalone` 自动登记（`managed_by=acc`、`formats=api`、`role=executor`、`capabilities=unknown`；不冒充原生商业 Agent）；Agent loop 不直接写数据库，而是通过子进程调用 `acc.py` CLI 窄工具白名单：`acc_status`、`acc_resume`、`acc_work_list`、`acc_agent_list`、`acc_approval_list`、`acc_handoff_show`、`acc_work_create`、`acc_approval_request`、`acc_attempt_progress`、`acc_attempt_artifact`。**不提供**审批决定、工作项验收/退回、产物核验、桌面执行、唤醒/唤醒命令、任意 shell、事件全量或 MCP 工具管理；只能发起 pending 审批请求，等待用户/宿主决定。`acc_attempt_progress`/`acc_attempt_artifact` 还要求目标 Attempt 归属当前独立 Agent，再叠加内核 `fence` 校验；越权请求记 `agent.tool_denied`。
  5. **审计与计量**：新增 `agent_runs`（RUN-n：layer/provider/model/脱敏 base_url/api_key_env/status=completed|failed|max_steps/steps/tool_calls/prompt,completion,total_tokens/final_text/error/起止时间）与 `model_calls`（每次 HTTP 调用的模型、脱敏 base_url、purpose、status=ok|http_error|network_error|invalid_response、http_status、tokens、latency_ms、脱敏 error）。事件：`agent.registered`、`agent.run.started`、`agent.tool_called`、`agent.tool_denied`、`agent.run.completed`/`agent.run.failed`。`acc metrics report` 改为从 `model_calls` 动态统计 `model_calls_total`/`token_usage_total`（无调用时仍为 0）并列出 `standalone_runs`。
  6. **工具与状态入口**：`acc agent layers [--format json]` 只读展示两层状态（含 `api_key_present` 布尔值、模型、脱敏 base_url、环境变量名，不显示 key）；`acc adapter matrix` 增加 `agent_layers` 摘要（版本 0.8）。`acc agent add --managed-by` 扩展允许 `acc`。`--max-steps` 默认 6（范围 1–20），单次 HTTP 超时默认 60s（范围 1–600），工具输出截断 12000 字符。
- 原因：宿主层保持“默认零成本、确定性、不绕过宿主权限”；独立层用同内核、同审批/fence/审计，把“ACC 自身作为 Agent”做成可审计、可限额、可降级的可选模式，而不是重写第二套协调系统。选择 OpenAI 兼容协议是覆盖面最广的最小实现；不引入第三方依赖（urllib + 标准库）。
- 验证：`prototype/test_acc.py` 新增 `TestAgentLayers` 8 个用例，用标准库 `ThreadingHTTPServer` 起本机假 OpenAI 兼容服务，覆盖两层状态/密钥不打印、tool-call 循环与 token/audit、metrics 动态计数、白名单拒绝高权限工具、仅创建 pending 审批、Attempt 归属拒绝、缺配置零模型调用、HTTP 401 脱敏失败、`max_steps`。Sora 全量 **33 tests OK / 1 skip（170.7s，skip 为需系统 openssl 的 v0.6 用例）**；云主机 vm 解压本次提交归档后全量 **33 tests OK / 1 skip（94.4s，skip 为仅 Windows 的桌面截图用例）**；实测记录见 `trials/v08-agent-layers-2026-12-21/REPORT.md`。
- 边界：仅在本机假 OpenAI 兼容服务上完成端到端验证，未使用真实外部 API 凭据联调，未验证各家厂商兼容差异（工具调用格式、流式、计费口径）；独立层不自动拆分/调度工作项，不代替宿主规划，不自动批准；API Key 轮换、配额/预算上限与多模型路由仍属后续。

### DEC-030：v0.9 以真实对象验证能力矩阵与跨会话交接（豆包 + WorkBuddy AI）
- 状态：Accepted（2026-12-21）
- 背景：v0.7/v0.8 的四层能力矩阵中，豆包和 WorkBuddy AI 仍为 unknown，既有 handoff 闭环仅由受控测试执行器证明；用户要求选豆包和 WorkBuddy AI 作为第一批真实对象，验证 Session 发现/读取/发送/恢复/取消，并用真实开发任务验证 A 中断 → ACC 保存 → B 接续 → 独立验收，与人工交接对照。
- 决定：
  1. **按真实可用路径逐项声明，不虚构原生 API**：WorkBuddy AI 5.12.5 的会话元数据/内容只读走本地 SQLite `workbuddy.db.sessions` 与 `projects/**/<sessionId>.jsonl`（含 `providerData.rawUsage`）；发送/取消/恢复通过桌面 UI 自动化实测。豆包没有发现可用本地会话 CLI/数据库，全部通过桌面 UI/AX 实测。`agent_integration` 七项与 `session_control` 五项只有经实测才标 supported，并在证据里写明“桌面 UI 自动化桥接/本地只读”边界；未验证的 handoff 能力（豆包全部、WorkBuddy AI `verify_handoff`）保持 unknown。
  2. **WorkBuddy AI CLI 不绕过认证**：`codebuddy` CLI 独立进程返回 `Authentication required`，本机 18489/39141/61538 端口探测不是会话 API，因此没有将其包装成可编程接口。
  3. **真实交接试验固定为 `logslice`**：真实 Agent A（WorkBuddy AI 桌面会话）完成部分实现后被用户点击停止中断；ACC 保存 A 的产物/快照/失败尝试，生成 H-1 与 `.acc/resume.md`；真实 Agent B（WorkBuddy AI 新会话独立 profile `workbuddy-ai-b`，因为 ACC 拒绝 same-agent handoff）只读 resume 并继续，最终 35 tests OK、独立验收 23/23；人工对照分支 B2 由人工整理 428 字符交接 prompt，最终 30 tests OK、独立验收 23/23。
  4. **指标与对照口径**：记录人工搬运次数/字符数、首次有效修改耗时、是否重复实现 A 已完成单元、请求数/工具调用数/Token；Token 用 JSONL `providerData.rawUsage` 累加，首次有效修改用目标测试文件 mtime。结果：ACC 分支人工状态内容搬运 0 次（仅 164 字符路径指令），人工分支 1 次（428 字符、3 个状态片段）；首次有效修改 49.875s vs 77.394s（快 27.519s，约 -35.6%）；重复实现均为 0；但 ACC 分支总时长 135.3s vs 107.9s、total token 1,265,184 vs 612,439（约 2.07 倍）、requests 25 vs 12、tool calls 39 vs 18，主因是 Agent B 额外建立任务清单/检查 ACC 项目与同级 `repo-manual`，且 `.acc/resume.md` 末尾出现 ACC 命令引起探索。
  5. **版本与证据归档**：版本信息同步 v0.9（CLI/matrix/metrics/continuity/Core/Node）；试验 DB 与证据归档到 `trials/v09-real-objects-2026-12-21/`，报告见同目录 `REPORT.md`，能力矩阵快照见 `docs/ADAPTER_MATRIX.md`。
- 原因：先证明“真实对象上哪些路径确实可用”，再决定是否值得做稳定 Native Adapter；把 UI 自动化桥接和本地只读接口按事实分层记录，避免把 supported 误读为官方 API 支持；真实交接试验同时暴露 ACC 还存在的 Token/注意力开销。
- 验证：`prototype/test_acc.py` 全量 33 tests OK / 1 skip（123.5s，skip 为需 openssl 的 v0.6 用例）；独立验收脚本 `trials/v09-real-objects-2026-12-21/acceptance_check.py` 对两分支均 23/23、exit 0；WorkBuddy AI/豆包能力证据 JSON 与 `matrix_v09.json` 已归档。
- 边界：UI 自动化依赖桌面窗口可见和 AX/布局稳定，不等于稳定原生 API；豆包 UI/AX 不暴露 Token 用量；豆包未做真实 handoff 接续，`verify_handoff` 未由 WorkBuddy AI 自身声明；试验留下的应用会话（豆包 `ACC接口验证001`、WorkBuddy 验证会话及 A/B/B2 会话）与 `repo-manual` 副本未删除，需用户决定保留/清理；ACC `continuity report` 的 `manual_interventions_after_failure=0` 只按已记录的非审批 user 事件统计，不代表操作过程没有人工步骤（启动 B、发送指令等在本试验中由操作代理执行并记录为操作方动作）。

### DEC-031：v0.9 lean resume 默认入口与 Token 成本复测（方案 2）
- 状态：Accepted（2026-12-21）
- 背景：DEC-030 真实交接对照暴露 ACC 分支 total token 1,265,184 vs 人工 B2 612,439（约 2.07 倍），requests 25 vs 12，B 多出的 13 轮请求中有 12 次 TaskCreate/TaskUpdate，其余主要被 `.acc/resume.md` 中的操作方 `acc ...` 命令与仓库外绝对路径诱导去探索 ACC 项目和同级副本。用户确认采用方案 2：默认 `lean`，保留 `full` 兼容。
- 决定：
  1. `acc resume` 默认 `profile=lean`；`--profile full` 保留旧版完整字段/全部产物/自述块，`lean` 返回结构里带 `profile` 与 `artifacts_omitted`。
  2. `lean` 只保留仓库内相对路径 locator（拒绝 `/`、`~`、`:`、`..` 等仓库外/绝对路径），删除 `handoff.self_reports`，不输出操作方 `acc handoff/attempt/status/approval/resume/route` 命令、仓库外绝对路径与 `snapshot:` 提示；接手提示只保留目录内开工步骤。
  3. `render_resume_md` 增加 `_render_resume_md_lean()`：显式写入接手执行约束（只修改工作目录内文件、不创建/更新任务清单、不读工作目录外、不查找/调用交接命令行工具、不重做已有模块、只运行验收命令），保留任务与当前状态、目录内产物、不要重复做/约束/已做决策/未知/建议下一步、开工与完成。
  4. 回归测试覆盖默认 `lean` 与 `full` 兼容；`--write` 同样使用所选 profile。
- 验证：`prototype/test_acc.py` 全量通过（见 `trials/v09-resume-lean-2026-12-21/evidence/regression_v09_lean.txt`，33 tests OK / 1 skip，skip 为需 openssl 的 v0.6 用例）。真实 WorkBuddy AI 5.12.5 Agent B 在同一 `logslice` 基线上复测：初跑 **16 requests / 655,388 tokens**（较 v0.9 B **-36.0% / -48.2%**；较人工 B2 **+7.0%**），工具 15 次且 **0 次 TaskCreate/TaskUpdate**，首次有效修改 **30.881s**（v0.9 B 49.875s，-38.1%），0 重复实现（core/cli sha 与起点一致）；初跑单测 29 tests OK，独立验收首轮 22/23（验收脚本精确要求 README 标题 `## Usage examples`，B 写 `## Usage`），一次 60 字符 follow-up 改标题后 **23/23**；计入 follow-up 共 **18 requests / 757,810 tokens**（较 v0.9 B **-28.0% / -40.1%**，follow-up 本身 +2 req / +102,422 tokens）。证据：`trials/v09-resume-lean-2026-12-21/REPORT.md`、`evidence/agent_b_usage.json`、`evidence/comparison_v09_lean.json`。
- 边界：单次真实样本；聚焦 WorkBuddy AI，豆包等其他宿主与更长任务未复测；B 单测 29 个少于 v0.9 B 35 个/人工 30 个但独立验收 23/23；验收脚本与交接文本的精确措辞未对齐导致一次 follow-up（后续应把机器可判定的精确验收条件前置写入工作项/交接包，或让验收脚本按语义接受合理标题）；操作仍经桌面 UI 自动化发送，不是原生会话 API。

### DEC-032：v0.9 机器可判定验收条件前置与最小读取集（方案 1+2）
- 状态：Accepted（2026-12-21）
- 背景：DEC-031 的 lean 初跑虽把 Token 降到 16 requests / 655,388 tokens，但仍有 8 次 Read（含 `__init__.py`、`__main__.py`、`test_smoke.py`）、1 次 Glob、3 次 Bash（含额外演示命令），且验收脚本的精确 README 标题要求未写入交接包，导致一次 follow-up 再花 102,422 tokens。用户确认执行“方案 1+2”：机器可判定验收条件前置 + lean resume 输出最小读取集并收紧探索/演示命令约束，然后同一 `logslice` 基线真实复测。
- 决定：
  1. `work_items` 增加 `acceptance_checks TEXT` 列（新库写入 `SCHEMA`，旧库由 `ensure_columns` 自动迁移）；`acc work create` 支持可重复 `--acceptance-check`，归一化空白、去重、存 JSON 列表并写入 `work.created` 日志。
  2. `acc handoff prepare` 支持可重复 `--acceptance-check`（缺省继承工作项 checks，去重合并）与可重复 `--file-to-read`（只接受仓库内相对路径，拒绝绝对路径/盘符/`..`）；payload 新增顶层 `acceptance_checks`、`files_to_read`，`handoff.prepared` 日志记录数量；Markdown 与 JSON 交接包展示“验收细则（必须逐条满足）”“最小读取集”。
  3. `build_resume` 在 `work` 中加入 `acceptance_checks`（优先 handoff payload，缺失回退工作项列），`handoff` 中加入 `files_to_read`；`_render_resume_md_lean` 输出两节，并把接手执行约束收紧为：不列目录/递归搜索、只读相关文件、不读 `__init__.py`/`__main__.py`/smoke/无关测试（除非它就是修改目标）、除 `verify_cmd` 外不跑演示或额外验证命令、验收命令修改前后各跑一次。`full` profile 兼容展示新节。
  4. 回归测试覆盖工作项 checks 继承、handoff 追加 checks、`files_to_read`、lean/full/show/write 新节，以及绝对路径 `--file-to-read` 被拒绝。
- 验证：`prototype/test_acc.py` 全量 **33 tests OK / 1 skip（180.978s；skip 为需系统 openssl 的 v0.6 用例）**，日志见 `trials/v09-lean-minread-2026-12-21/evidence/regression_v09_minread.txt`。真实 WorkBuddy AI 5.12.5 Agent B 在同一 `logslice` 基线上一次跑完：**8 requests / 358,633 tokens**（prompt 343,793 / completion 14,840 / reasoning 11,883 / cached 291,008），**0 follow-up**，独立验收首轮 **23/23**、**27 tests OK**；较 v0.9 B（25 / 1,265,184）**-68.0% 请求 / -71.65% Token**，较人工对照 B2（12 / 612,439）**-33.33% / -41.44%**，较 DEC-031 lean 初跑（16 / 655,388）**-50.0% / -45.28%**（较含 follow-up 总计 18 / 757,810 为 **-55.56% / -52.68%**）。9 次工具调用（Read 4 = resume + 最小读取集 3 文件；Bash 2 = 验收命令修改前后；Edit 2；Write 1），**0 次 TaskCreate/TaskUpdate**，无 Glob/包入口/smoke 读取；`logslice/core.py` 与 `logslice/cli.py` sha256 与接手前一致且 mtime 未变；B 仅改 `tests/test_core.py`、`README.md`、新增 `tests/test_cli.py`。首次有效修改 61.139s（因先跑基线测试，比 v0.9 B 49.875s 慢、比 B2 77.394s 快），总时长 92.167s（低于 v0.9 B 135.3s 与 B2 107.9s）。证据：`trials/v09-lean-minread-2026-12-21/REPORT.md`、`evidence/agent_b_usage.json`、`evidence/comparison_v09_minread.json`、`evidence/retest_acceptance.json`、`evidence/b_final_diff.patch`。
- 边界：单次真实样本，仍有宿主/模型波动；聚焦 WorkBuddy AI，豆包等其他宿主与更长任务未复测；B 本轮 27 个单测少于 v0.9 B 35 个 / 人工 30 个 / lean 初跑 29 个，但同一独立验收脚本 23/23；`full` profile 新字段仅单测覆盖，未做真实端到端复测；初始 prompt 路径改用正斜杠（169 字符，比上一轮多 1 字符），影响可忽略；精确验收标题与最小读取集两项改动同时生效，单次样本无法拆分各自贡献；操作仍经桌面 UI 自动化发送，不是原生会话 API。

### DEC-033：外部协调型宿主 Agent 接入——ACC 内置 OAuth 2.1 + 本地 Streamable HTTP MCP（v0.10 Phase 1）
- 状态：Accepted（2026-12-21；本地实现完成，未接公网隧道/未联调真实 ChatGPT）
- 背景：外部云端 Agent（以 ChatGPT 为代表）希望作为 ACC 的 External Coordinator / Hosted Agent 只读参与协调，但不能使用 ACC 管理员身份或固定 Bearer Token。OpenAI 托管远程 MCP 预期 OAuth 2.1；用户确认：AS 采用 ACC 内置（方案 A）、授权用一次性配对码 + 当前豆包聊天文字批准、CIMD 优先且 DCR 兜底、先只做 Sora 本地、ACC 当前为个人工具。
- 决定：
  1. 新增 `prototype/acc_oauth.py`、`prototype/acc_mcp_http.py`、`prototype/acc_coordinator.py`：复用官方 MCP Python SDK（`mcp>=2.4,<3`）的 `MCPServer`、`AuthSettings`、`OAuthAuthorizationServerProvider`、`ProviderTokenVerifier` 与 Starlette Streamable HTTP，实现内置 OAuth 2.1 AS + RS；不手写授权码/PKCE 协议。
  2. `acc.py` 增加 `oauth_clients`、`agent_grants`、`oauth_auth_requests`、`oauth_codes`、`oauth_tokens`、`oauth_consents`、`remote_audit` 表与 `coordinator` Agent 角色；新增 CLI：`oauth pending/reply/grants/revoke/serve`。
  3. 客户端身份：CIMD 优先（HTTPS `client_id` 元数据文档，校验 `client_id`/`redirect_uris`/PKCE `none`/`grant_types`，防 SSRF/重定向/超时/大小上限，元数据变化自动撤销旧授权）；DCR 兜底（`/register` 客户端初始 `pending`，不自动授权）。两者都必须经用户批准后才映射到固定 `chatgpt` Agent（`role=coordinator`、`formats=mcp`）。
  4. 授权交互：`/authorize` 经 SDK 校验后进入 `/oauth/consent/<request_id>`；页面只展示请求摘要与一次性配对码，不提供页面批准按钮。用户在当前聊天明确回复「批准/拒绝」后由本机 `acc oauth reply --code ... --reply ... [--work W-1]` 记账（`decided_by=user`、`via=chat`）；批准后创建 grant、授权码（5 分钟）与短时 `redirect_url`；未指定 `--work` 时 `allowed_work_ids` 为空。拒绝跳回 `error=access_denied`。
  5. 令牌与撤销：不透明 access/refresh token 仅存 sha256；access 默认 15 分钟、refresh 30 天并轮换，旧 refresh 重放会撤销整个 grant 家族；CLI `oauth revoke` 与 `/revoke` 立即失效；每次 `load_access_token` 从 grant 读取最新 `allowed_work_ids`。
  6. `/mcp` 仅暴露 12 个只读工具（`acc_status`、`acc_agent_list`、`acc_adapter_matrix`、`acc_session_list`、`acc_work_list/show`、`acc_attempt_list/show`、`acc_artifact_list/show`、`acc_handoff_list/show`），按 `TOOL_SCOPES` 做 `core:read/agent:read/session:read/work:read/handoff:read/artifact:read` 校验；不暴露审批决定、唤醒、Node/桌面执行、验收、产物核验、发消息等写能力；工具调用与授权/撤销写 `remote_audit`，不记录明文 token/授权码。
  7. 本地边界：`acc oauth serve` 仅允许绑定 loopback（默认 `127.0.0.1:8765`），本地 issuer 仅 `http://127.0.0.1` 或 HTTPS；DCR 客户端 secret 明文存本地 SQLite 作为已知信任边界；未实现限流；CIMD 对端 IP 检查为尽力防护。
- 验证：`python prototype/test_acc_oauth.py -v` 4 个端到端测试通过（metadata/401、CIMD 全流程 + scope + Work allowlist + 12 工具、refresh 轮换/重放撤销/grant 撤销/审计、拒绝与配对码一次性、DCR pending→批准映射、CIMD SSRF/非法元数据）。测试使用临时 SQLite 与本地 CIMD/ACC fixture，无持久数据。
- 边界：真实 ChatGPT 连接器尚未接入（需要后续公网 HTTPS 入口）；Phase 1 只读；协调写接口与 `session.message` 属 Phase 2；公网化前需补 TLS/隧道、域名与 Host 校验调整、限流、以及针对公网部署的安全复核。

### DEC-034：ChatGPT 接入采用 OpenAI Secure MCP Tunnel 作为本机传输层，保留 ACC 本地 OAuth（试点）
- 状态：Accepted（2026-12-21）；已完成 tunnel-client 安装与本地兼容性预检，真实 ChatGPT 连接器待用户提供 Sora 本机 tunnel ID + runtime key 并完成联调
- 背景：盘点 GitHub 成熟项目后确认：`cloudflare/workers-oauth-provider` 成熟但绑定 Cloudflare Workers/TS；`PrefectHQ/fastmcp` 的 Full OAuth Server 仍需自建存储与同意流程；`sigbit/mcp-auth-proxy` 需要公网入口且不支持配对码 + 聊天批准；`openai/tunnel-client` 是 OpenAI 官方、可直接作为本机守护进程把 localhost MCP 暴露给 ChatGPT 的传输层，不要求公网入站端口。用户选择“保留本地 OAuth，先试 tunnel-client 接 ChatGPT”。
- 决定：
  1. 架构为 `ChatGPT Connector (Tunnel) → OpenAI Secure MCP Tunnel → Sora 本机 tunnel-client → http://127.0.0.1:8765/mcp`；ACC 不改为固定 Bearer，不扩大 ChatGPT 的管理员权限，OAuth 2.1、配对码 + 聊天批准、Work allowlist 与只读 12 工具全部保留。
  2. 新增 `prototype/acc_tunnel.py` 作为本机助手：定位 `tunnel-client`，从 `--tunnel-id`/`CONTROL_PLANE_TUNNEL_ID`/`~/.acc/tunnel-client/tunnel-id.txt` 与 `CONTROL_PLANE_API_KEY`/`~/.acc/tunnel-client/runtime.key` 读取凭据并生成 `acc-local.yaml`；runtime key 用 `file:` 或 `env:` 引用，不写入 profile 明文、不打印；提供 `setup`/`doctor`/`run`/`show-profile` 子命令。
  3. 官方 `tunnel-client v0.0.23` Windows amd64 包已下载并校验 SHA256，存于 `%USERPROFILE%\.acc\tools\tunnel-client\v0.0.23\`（不进仓库）。
- 已完成的验证：`tunnel-client doctor --explain` 对本地 ACC 的关键检查全部 PASS（`mcp_server_reachable` 401、`oauth_metadata` 200）；`tunnel-client dev proxy` 本地控制面探测显示 ACC 的 `POST /mcp 401`、PRM `200`、AS metadata `200`；`acc_tunnel.py setup/doctor` 用临时 dummy 凭据通过。未验证真实 OpenAI 控制面与 ChatGPT Connector。
- 安全边界与后续：授权服务器不被隧道自动代理，当前仅支持在 Sora 本机桌面浏览器完成 `/authorize` 的 OAuth 授权页；手机 ChatGPT 需要 Phase 2 公网 HTTPS 授权入口。runtime key 权限应为 Tunnels Read + Use，Admin key 不交给守护进程。待用户在 Sora 本机提供 tunnel ID 与非聊天暴露的 runtime key 后，继续执行真实 `doctor`、`run`、ChatGPT Connector 创建与端到端验收。

### DEC-035：v0.11 WorkBuddy 本地只读观察层（规则分类 + 增量游标 + 幂等联动）
- 状态：Accepted（2026-12-21；实现与 fixture 测试完成，真实数据只读验证由 acc-verifier 执行）
- 背景：ACC 此前只能靠 Agent 自述或显式上报感知外部会话结束/失效，无法自动发现真实 WorkBuddy 会话；真实线索显示 DB `sessions.status=working` 可能仍与 JSONL 尾部 `acp-terminal-state stopReason=cancelled` / assistant `incomplete,error=true` 并存，单看 DB 会误判运行中。
- 决定：
  1. 新增 `prototype/acc_observe.py`，经 `acc.py` 的 `_import_v06` 接入 `acc observe workbuddy/list/status`，遵守单内核多入口；只用 Python 标准库，不接 LLM/外部 API。
  2. 身份四元组：`product=WorkBuddy`、`host=local-pc`、`adapter=workbuddy-local-v1`、`data_source=<db path>`；ACC Session 逻辑唯一键 `(agent_id, external_ref)`。`workbuddy` 与 `workbuddy-ai` 不混用，拒绝把 `.workbuddy-ai` 当观察对象。
  3. 只读边界：SQLite 以 `mode=ro` 打开，JSONL 首轮只读尾部 `--max-tail-bytes`（默认 256KB），后续按 `observer_file_cursors.offset` 读增量字节；截断重置、不完整末行留待下次；只存元数据/尾部状态/证据摘要，不复制对话正文。
  4. 分类优先级：JSONL 尾部终止事件（与最后事件相差 ≤3000ms）优先于 DB `status`；`end_turn` + assistant completed/error=false → `completed_normal`（高置信度），`cancelled` / incomplete / error=true → `needs_takeover`（高置信度），限流/超时/协议错误映射到 `AGENT_FAILURE_REASONS`。无尾部终止信号时按 DB `status` 分类；`working` 超时只标 `stale`（中置信度），**纯时间阈值不自动失败或接管**。
  5. 事件与游标：`events.dedupe_key` + 唯一部分索引 + `INSERT OR IGNORE` 保证重复扫描幂等；`observer_cursors` 水位带 5 分钟重叠，`observer_scans` 记录扫描/读取/事件/错误计数，`llm_calls` 恒为 0。
  6. Attempt 联动仅针对该 ACC Session 上已存在的 `running` Attempt：`completed_normal` → `delivered` + Work `in_review`；`needs_takeover` → `failed` + Work `blocked` + watch `detected`，并记 `attempt.completed`/`attempt.failed`/`failure.detected`（source=`adapter_observation`）。不自动创建 Work/Attempt，不执行接管动作。
- 验证：`python prototype/test_acc_observe.py` 6 个用例通过（身份隔离、终止信号/ stale 分类、增量游标零字节零重复事件、三种 Attempt 联动、list/status 与 `llm_calls=0`）；`python prototype/test_acc.py` 33 tests OK / 1 skip。真实数据只读验证命令见 `trials/v11-workbuddy-observer-2026-12-21/REPORT.md`。
- 边界：不写 WorkBuddy 数据源、不调用模型、不误接当前投递任务；旧事件可能不在尾部，后续如需更早证据按终止状态/哈希补读，不全量重读；`automation_runs.thread_id` 不是 session id，不作为主信号。

### DEC-036：v0.12 观察层自动接管提案（只生成 draft 交接包，不自动接管）
- 状态：Accepted（2026-12-21；实现与 fixture 测试完成）
- 背景：v0.11 观察层已能把 `needs_takeover` 映射为 Attempt `failed` + Work `blocked`，但后续交接仍需人工执行 `acc handoff prepare`；1.0 需要从“只观察”向“能接管”推进，同时不能绕过审批和 fence。
- 决定：
  1. `acc observe workbuddy` 增加可选 `--auto-handoff`（默认关闭，保持 v0.11 行为）；在 `needs_takeover` 联动 failed Attempt 后调用 `_propose_takeover`。
  2. 候选执行者来自 `agents` 中 `role IN ('executor','both')` 且 `id != 失败 Agent`、`quota_state` 不在 `UNAVAILABLE_QUOTA` 的 Agent，按 id 确定性排序取第一个；不引入 LLM 评分。
  3. 有候选时为该 Work 写入 `handoffs(status='draft', to_agent=候选)`，payload 复用 `handoff prepare` 结构（facts 来自已登记产物、self_reports 来自该 Attempt 的 `attempt.progress`、source 记录 observer_id/external_session_id/置信度/失败证据），并写 `takeover.handoff_prepared` 事件；同一个 `(work_id, from_attempt, to_agent)` 已存在交接包时复用不重复创建。
  4. 无可用候选时不创建交接包，只写 `takeover.unassigned` 事件（含 excluded 原因），Work 保持 blocked，等待人工/后续策略处理。
  5. 边界：观察层不自动创建 Work/Attempt、不自动 delivery/ack/resume/wake、不自动修改 WorkBuddy 数据源；开关后开启时也会为仍处于 blocked 且已有 failed Attempt 的 Work 补生成提案，重复扫描由既有 handoff 检查和事件 `dedupe_key` 保证幂等。
- 验证：`python prototype/test_acc_observe.py` 9 个用例通过（新增 3 个：有候选生成 draft 且重复扫描零新事件/零新交接包、无候选降级为 `takeover.unassigned`、排除 quota 不可用候选）；`llm_calls` 仍恒为 0。
- 边界：自动提案只是受控接管的第一步，交付与唤醒仍需显式操作/审批；候选选择尚未结合能力矩阵实时探测（payload 记录 handoff receive 能力状态，失败时仍按 unknown 处理）。

### DEC-037：v0.13 受控接管执行（审批门 + 接手 Attempt + 交接包交付）
- 状态：Accepted（2026-12-21；实现与 fixture 测试完成）
- 背景：v0.12 能在观察到 `needs_takeover` 时生成 draft 交接包，但从 draft 到实际接手仍依赖人工拼装 `session register` / `attempt start` / `handoff deliver`，既容易漏步骤也绕开了统一审批门。1.0 需要“观察 → 提案 → 用户审批 → 执行接管”的可审计闭环。
- 决定：
  1. 新增 `prototype/acc_takeover.py` 与 CLI `acc takeover request/apply`，遵守单内核多入口；不改动外部数据源、不调用模型。
  2. `takeover request --handoff H-x [--risk low|medium|high] [--ttl-minutes N] [--note ...]`：要求交接包为 `draft`、Work 为 `blocked`、目标 Agent quota 可用；创建 pending 审批 `action=takeover.execute`，`scope=takeover:<H>:<work>-><to_agent>`，payload 含 handoff/work/from_attempt/to_agent 与交接包原始 payload 的 SHA256；相同 scope+payload 的 pending 审批复用不重复创建。
  3. `takeover apply --handoff H-x --approval AP-x [--session S-x]`：要求审批 `approved`、未过期、未消费、action/work/agent/scope 匹配、指纹重算一致且当前交接包 payload 哈希与审批绑定值一致；在单个事务内创建（或复用同目标 Agent 的）running Attempt（若需新建，默认取目标 Agent 最近 active Session，找不到则拒绝并提示显式 `--session` 或先 `session register`）、把 Work 置为 `in_progress`、把交接包置为 `delivered` 并一次性消费审批（`consumed_by=takeover:<H>:<attempt>`），写 `attempt.started`/`handoff.delivered`/`takeover.applied` 事件。
  4. 拒绝/过期/已消费审批、交接包内容在审批后变化、Work 非 blocked、目标 Agent quota 不可用、目标无 active Session、已有其他 Agent 的 running Attempt 等情况均拒绝执行且不产生部分状态变更。
  5. 边界：`takeover apply` 不运行 `wake_command`、不自动调用外部 Agent；唤醒仍需独立审批与 `acc wake --execute`。接手方随后用 `acc resume` 与 `acc handoff ack` 继续。
- 验证：`python prototype/test_acc_takeover.py` 5 个端到端用例通过（pending 门禁与聊天批准后 apply+ack、重复 request 复用、一次性审批防重放、拒绝审批、交接包内容变化失配、无 active Session、quota 排除）；`python prototype/test_acc.py` 33 tests OK / 1 skipped；`python prototype/test_acc_observe.py` 9 tests OK。
- 边界：审批内容哈希绑定的是交接包原始 JSON 文本；artifact verify 更新交接包后需重新发起接管审批。当前仅支持同一 Work 单个 running Attempt 的严格模型；自动从观察层创建 pending 审批留待后续迭代。

### DEC-038：v0.14 观察层自动发起接管审批
- 状态：Accepted（2026-12-21；实现与 fixture 测试完成）
- 背景：v0.12 观察层能自动生成 draft 交接提案，v0.13 已有受控接管审批门，但两者之间仍需人工运行 `takeover request`。个人 1.0 需要观察层在发现 `needs_takeover` 后直接把接管审批单准备好，同时保持“用户不批准就不执行”和“不重复打扰用户”的边界。
- 决定：
  1. `observe workbuddy` 增加可选 `--request-approval`（默认关闭，必须与 `--auto-handoff` 联用；`--loop` 透传）。
  2. `acc_takeover.request_takeover(conn, handoff_id, ..., auto=True)` 供观察层复用：校验 draft 交接包、blocked Work、目标 Agent quota、TTL 与风险级别；以 `action=takeover.execute` + `scope` + `payload`（含交接包原始 payload SHA256）查找最新审批。已有 `pending`/`approved` 复用且不写新事件；已有 `rejected`/`expired` 返回 `skipped` 并带 `prior_<status>`，不自动重试；没有历史审批时创建 pending 审批并写 `approval.requested`/`takeover.requested`。
  3. 观察层每轮在 `--request-approval` 模式下先执行 `expire_approvals` 清理过期审批并计入事件数；对带 handoff 的 proposal（`prepared` 或 `existing`）调用 `request_takeover(auto=True, requested_by=observer_id, actor/source=adapter_observation)`，结果写入 proposal 的 `approval` 字段；单个提案校验/数据库异常记为 `approval.outcome=skipped`，不中断整轮扫描。顶层统计新增 `takeover_approvals_created/reused/skipped`，创建审批的 2 个事件计入 `events_emitted`。
  4. 安全边界：自动流程只创建 pending 审批，不替用户批准、不交付交接包、不创建接手 Attempt、不唤醒外部 Agent、不写 WorkBuddy 数据源；执行仍必须用户明确批准后由 `acc takeover apply` 完成。
- 验证：`python prototype/test_acc_observe.py` 13 个用例通过（新增 4 个：自动创建 pending 且重复扫描复用不新增审批/事件、拒绝后跳过不重试、过期后标记 expired 且不重试、单独 `--request-approval` 报错且不建库）；`python prototype/test_acc_takeover.py` 9 个用例通过（含 ACC 并行分派给 WorkBuddy AI 补充的 4 个边界测试，其中发现并修复了 `takeover apply` 复用 running Attempt 分支缺少 `attempt_id` 赋值的实现缺陷）；`python prototype/test_acc.py` 33 tests OK / 1 skipped；TRAE CN 经 ACC 本地桌面执行器并行补充 `prototype/test_acc_v14_auto_approval_edges.py` 3 个边界测试通过（approved 复用、非 draft 交接包降级且不中断扫描、unassigned 不创建审批）；千问（第 4 个 Agent）经 ACC 本地桌面执行器并行生成 `prototype/test_acc_v14_takeover_e2e.py` 4 个端到端测试通过（自动审批→聊天批准→takeover apply 新建/复用/一次性消费；拒绝→apply 被拒且状态不变/不自动重试；千问桌面 Write/Bash 工具异常，代码由千问生成、主 Agent 落盘复测），并行试验见 `trials/v14-parallel-2026-12-21/REPORT.md`。真实只读扫描副本验证见 `trials/v14-auto-approval-2026-12-21/REPORT.md`。
- 边界：自动请求复用同一份交接包内容哈希；若交接包后续被修改（如 artifact verify 更新），按 v0.13 语义旧审批失配，需要重新发起审批。自动创建审批的 `requested_by` 为 observer_id、actor/source 为 `adapter_observation`；用户批准/拒绝仍走会话审批原语。

### DEC-039：v0.15/v1.0 个人可用闭环（已批准接管自动执行 + 跨天值守守护 + 基础工作台）
- 状态：Accepted（2026-12-21；实现与受控端到端测试完成，个人 1.0 代码面收口）
- 背景：v0.14 观察层已能把 `needs_takeover` 推进到 pending 接管审批，但用户批准后仍需人工逐条运行 `takeover apply`；`observe --loop` 是简单 `while True`，缺少单实例锁、心跳状态、异常退避与验收工作台；个人 1.0 需要日常可开着跑的闭环，同时保持“用户不批准绝不执行”和零 LLM 开销。
- 决定：
  1. `acc_takeover.apply_takeover(conn, handoff_id, approval_id, session_id=None)` 抽取为可复用内核函数（校验与事务语义与 CLI 一致）；`takeover sweep [--work W] [--handoff H] [--session S] [--format json]` 扫描 `action=takeover.execute AND status=approved AND consumed_at IS NULL` 的审批并逐条执行，单条失败只记 `skipped`、不拖垮其他条目；绝不创建/修改审批决定，不消费过期/失配审批，重复清扫幂等。
  2. 新增 `prototype/acc_daemon.py` 与 CLI `acc daemon run/status`：守护默认开启 `--auto-handoff --request-approval --auto-apply`（均支持 `--no-*`）；每轮调用 `acc_observe.scan_once` 后调用 `acc_takeover.sweep_approved`。文件锁保证单实例（超过 `max(120s, 4×interval)` 的陈旧锁可回收）；每轮把状态/心跳/累计轮数/最近一轮摘要写入 `settings` 的 `daemon:<observer_id>`；单轮异常回滚、写 `daemon.cycle_error` 事件并指数退避重试；`SIGINT/SIGTERM` 与 `--max-cycles/--once` 优雅停止并释放锁。`daemon status [--observer-id]` 返回状态、心跳年龄、stale 判断与最近错误。
  3. 新增 `prototype/acc_board.py` 与 CLI `acc board [--work W] [--limit N] [--output board.html] [--format json]`：单文件 HTML/JSON 快照，覆盖工作项（目标/验收/Attempt/Handoff/Approval/Artifact/最近事件）、Agent、Session、观察层、守护状态与最近事件；内联 CSS、无 CDN/JS、全部字段 `html.escape`、只读生成；`--work` 同时过滤工作项与全局最近事件。
  4. `acc --version` 输出 `ACC 1.0`。安全边界：守护只创建 pending 审批；用户仍按会话审批原语明确回复「批准」；`auto-apply` 只消费已批准的接管审批；不执行 `wake_command`（唤醒仍走独立审批 `acc wake --execute`）。
- 验证：`python prototype/test_acc_v1.py` 5 tests OK（sweep 仅执行 approved、pending/rejected/expired 跳过、幂等与一次性消费；daemon `--once` 观察→draft 交接→pending 审批→用户文字批准→自动接管全链路、零 LLM、单实例锁拒绝重复实例、状态/心跳落库；board HTML 转义/工作项范围/JSON）。全量相关回归：`test_acc.py` 33 tests OK/1 skipped（缺 openssl）、`test_acc_observe.py` 13 OK、`test_acc_takeover.py` 9 OK、`test_acc_v14_auto_approval_edges.py` 3 OK、`test_acc_v14_takeover_e2e.py` 4 OK、`test_acc_v1.py` 5 OK，合计 67 tests：66 通过、1 跳过；明细见 `docs/V1_RELEASE.md`。
- 边界：守护是前台进程（可配 `--max-cycles`/`--once` 或交给 `acc_supervise.py` 托管），v1.0 未做真实 24h+ 墙钟长跑；静态工作台不是实时 Web UI；固定公网 HTTPS 入口与真实 ChatGPT/豆包自定义连接器宿主装载仍依赖用户提供固定 tunnel/域名凭据，未包含在本次代码收口内。

### DEC-040：首批 6 个 Agent 本地只读观察适配器（v1.1）
- 状态：Accepted（2026-12-21；只读观察与探测完成，控制能力不在本决策内）
- 背景：用户收敛首批接入范围为 6 个 Agent（WorkBuddy 国内版、WorkBuddy AI、豆包桌面、TRAE CN 免费版、千问桌面、ZCode），并要求先从不依赖桌面 UI 的本地只读观察开始推进。
- 决定：
  1. 将 `acc_observe.py` 内核参数化，支持 WorkBuddy 双版隔离：`observe workbuddy` 保持 `workbuddy-local-v1`（product=WorkBuddy、agent=workbuddy），新增 `observe workbuddy-ai`（`workbuddy-ai-local-v1`、product=WorkBuddy AI、agent=workbuddy-ai），拒绝跨产品串库；两者共用 SQLite `mode=ro` + JSONL 尾部/增量扫描与既有分类/联动逻辑。
  2. 新增 `acc_observe_common.py` 共享只读投影（observed_sessions、幂等事件、已存在 running Attempt 联动、draft 交接/待批审批），新增 `acc_observe_zcode.py`（`zcode-local-v1`，只读 `~/.zcode/cli/db/db.sqlite` 的 session/turn_usage/model_usage 与 session_runtime_presence 进程存活）和 `acc_observe_qianwen.py`（`qianwen-local-v1`，只读 `qianwen-agent/*/projects/*/sessions/sessions.json` + `thread-events.jsonl`）。
  3. 新增 `acc_observe_probe.py` 与 `acc observe first-batch`：只读探测 6 个数据源的明文可读性与会话数量，不写外部数据；豆包与 TRAE CN 本地消息/会话库探测到非明文 SQLite 时明确标 `encrypted`，不逆向、不绕过，继续保留桌面 UI/AX 路径。
- 验证：`prototype/test_acc_first_batch.py` 8 个合成 fixture 用例通过；原 `test_acc_observe.py` 13 个用例通过。2026-12-21 本机只读验证：6 源探测 4 ready（WorkBuddy 双版、千问、ZCode）/2 encrypted（豆包、TRAE）；真实扫描 WorkBuddy 5、WorkBuddy AI 11、千问 2、ZCode 1 个会话，ZCode 余额不足错误分类为 `needs_takeover/quota_exhausted`，千问未闭合轮次分类为 `stale`，全部 `llm_calls=0`。
- 边界：以上全部是只读观察，不声明 `session.send/resume/cancel` 等控制能力；不修改外部应用文件/数据库；`--auto-handoff`/`--request-approval` 仍只生成 draft 与 pending 审批，不自动批准/执行接管；千问未自动纳入 Qwen Code CLI。

### DEC-041：控制通道按“真实入口 + 门禁”声明，不用 UI 自动化冒充会话控制（v1.2）
- 状态：Accepted（2026-12-21；通道发现与受控调用骨架完成，端到端 send 仍被各 Agent 自身门禁挡住）
- 背景：只读观察完成后，用户要求寻找不依赖桌面 UI 的控制通道（send / resume / cancel / read_status）。此前一度把桌面 AX 自动化视作兜底，但那既脆弱又无法交代失败原因。
- 决定：
  1. 新增 `acc_control.py` 与 `acc control matrix|plan|send|cancel`：按 Agent 登记 `transport`（`cli-headless` / `cli+app-server` / `none`）、入口脚本、解释器、必需环境变量、已知门禁；安装根发现顺序为 `--install-dir` → settings 缓存 → `ACC_<AGENT>_INSTALL` → Windows 卸载注册表项，禁止把个人绝对路径写进代码。
  2. 能力只按证据声明：`cancel`/`read_status` 因为 ACC 自己 spawn 并持有 PID 与退出码，可 `supported`；`start`/`resume`/`send_message` 在真实 send 成功前一律 `unknown`，并把具体门禁（`auth_required` / `model_not_selected` / `quota_exhausted` / `config_missing`）写进 `adapter_capabilities.note`。没有非 UI 入口的 Agent（千问、豆包、TRAE CN）显式记 `unsupported` 并附结论依据。
  3. 不代用户登录、不写外部应用配置/数据库、不逆向加密库；桌面授权继续走 ACC approval + executor。
- 验证：`prototype/test_acc_control.py` 17 个合成 fixture 用例通过（发现/argv 组装/JSON 解析/门禁分类/超时/取消进程/矩阵落库）；原 `test_acc_first_batch` 8、`test_acc_observe` 13、`test_acc_v1` 5 全部通过。2026-12-21 本机实测：WorkBuddy 双版 CLI 2.185.0/2.181.0 可启动但 `-p` 报 `Authentication required`；ZCode 0.18.4 `-p` 报 `Select a model before sending a message`，`app-server --stdio` 可起且已探明信封与 `session/*` 方法面；千问/豆包/TRAE 无非 UI 入口。
- 边界：`control send` 目前只在已登录/已选模型的 Agent 上能真正产生模型调用；ZCode app-server 还需实现反向请求 `session/requestRuntimePreferences` 应答才能建会话；WorkBuddy 后台会话面（`ps/attach/kill`）只覆盖 CLI 自己拉起的会话，不覆盖桌面 UI 会话。

### DEC-042：用户移动端确认即视为 PC 侧一次性授权，ACC 代替用户在 PC 完成执行器就绪（v1.3）
- 状态：Accepted（2026-12-21）
- 背景：2026-12-21 豆包另一会话真实使用中，用户从移动端通过 ACC 会话审批批准了 AP-2（`desktop.task`，scope=`sora:desktop`），但桌面操控仍然做不到：实时库 `~/.acc/acc.db` 里 `nodes` 为空、`executor_enrolled_node` 未设置、没有 `executor serve` 进程、Python 环境缺 pywinauto/Pillow/pywin32，`executor act` 只回一句“尚未完成 PC 一次性授权”。根因是 v0.5 的“PC 一次授权（`executor enroll --confirm-pc` 必须人到 PC 敲）”与产品目标冲突：ACC 存在的意义就是代替用户本人在 PC 上确认，让用户只在移动端确认。
- 决定：
  1. 用户本人对 `desktop.task` 的批准（`approval reply` 会话文字、`approval decide --by user`、移动审批页 POST）即视为 PC 侧一次性授权：ACC 在 PC 自动完成三件事——按审批 scope 前缀登记 Node（`sora:desktop` → `sora`，status=online）、写入 `executor_enrolled_node/at/via`、后台拉起 `executor serve`（脱离进程，日志 `~/.acc/logs/executor-serve.log`，pid 记入 settings）；`executor.enrolled` / `executor.serve_started` 事件 actor 为 `acc`，payload 带 `auto=true, approval=AP-x, via=chat-reply|approval-decide|mobile-link`。
  2. 只认 user 本人的决定：Agent/请求者批准、user 拒绝都不触发；已授权给别的 Node 时不擅自切换（只输出提示）；settings 里的 `executor_serve_pid` 仍存活时不重复拉起；`ACC_EXECUTOR_AUTO_PROVISION=0` / `ACC_EXECUTOR_AUTOSPAWN=0` 可关闭。
  3. 历史遗留（已批准但未就绪）用 `acc executor up [--approval AP-x] [--no-spawn]` 幂等补齐；`executor act`/`serve` 的报错补上 `executor up` 指引；`approval request --action desktop.task` 输出执行器就绪提示；`executor status` 显示执行器进程与桌面依赖状态；`executor enroll --confirm-pc` 保留为显式运维入口。
  4. 桌面依赖解释器：`_executor_python()` 依次选“当前解释器 → `~/.acc/executor-venv` → 缺依赖告警”，自动拉起的 serve 使用有依赖的那个解释器。
- 验证：`prototype/test_acc_executor_autoprovision.py` 7 例通过（就绪提示、会话批准自动登记+授权+事件、拒绝/非 user 不触发、开关关闭保留手工门、`executor up` 幂等与校验、已授权其他 Node 不切换、进程存活显示已就绪）；`test_acc.py` 33 例中除 `TestMobileApprovalBridge` teardown 的 Windows 临时库占用（HEAD 同样复现，属既有环境问题）外全部通过；`test_acc_control` 17 例等未受影响。2026-12-21 SORA 实测：在 `~/.acc/executor-venv` 安装 pywinauto 0.6.9 / Pillow 13 / pywin32 后，登记 Node sora、enroll、`executor serve` 后台运行，AP-2 下 `executor act --action desktop.screenshot` 产出 EX-1 截图（即梦网页真实桌面，已核验），随后另一端 `approval close AP-2`；`executor up` 重启 serve 为 pid 13996，`executor status` 显示“执行器进程：运行中 / 桌面依赖：就绪”。
- 边界：自动拉起只在用户批准 `desktop.task` 或执行 `executor up` 时发生；PC 重启后执行器不会自启（可把 `acc executor up` 放进登录自启或 `acc daemon`，未包含在本增量）；新机器的桌面依赖仍需先 `pip install -r prototype/requirements-desktop.txt`（缺依赖时 status 明示）。

### DEC-043：桌面执行器登录自启 + 值守守护每轮兜底保活（v1.4）
- 状态：Accepted（2026-12-21）
- 背景：DEC-042 让用户移动端确认即可完成执行器就绪，但 PC 重启或 `executor serve` 进程被杀后执行器不会自己恢复——用户要么再次触发审批，要么到 PC 手工 `executor up`，与“移动端确认、PC 零手工”的目标不一致。用户确认（“可以”）后把自启与兜底纳入 v1.4。
- 决定：
  1. 新增 `acc executor autostart enable|disable|status`：Windows 写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\ACCExecutor`，值数据为 `"<pythonw.exe>" "<acc.py>" executor up --quiet`（走 venv 的 `pythonw.exe`，登录时不弹控制台；`ACC_AUTOSTART_REG_PATH` 可覆盖注册表 path 供测试隔离）；POSIX 写 `~/.config/autostart/acc-executor.desktop`。`executor status` 增“登录自启”一行；开关操作写事件 `executor.autostart`。
  2. 新增 `acc executor up --quiet`：不向 stdout/stderr 输出；失败不退出非零，而是把一行 `<ts> executor up 未执行：<msg>` 追加到 `~/.acc/logs/executor-autostart.log`。语义仍是幂等补齐：只对已授权 Node 拉起 serve，未授权静默跳过，绝不自动批准任何审批。
  3. `acc_daemon.run_daemon` 每轮在 sweep 之后调用 `_executor_keepalive`：已 enroll、serve 不存活、Node 非 offline/disabled、未设 `ACC_EXECUTOR_AUTOSPAWN=0` 时补拉 serve，写事件 `executor.serve_started`（via=daemon-keepalive），并把 `{"node","spawned","reason"}` 写入心跳 `last_cycle.executor`；非 json 模式打印 `[daemon:<observer>] 桌面执行器进程不在，已补拉 pid=…（node=…）`。未 enroll 只返回 `reason=not_enrolled`，不自动 enroll。
  4. 自启与兜底都只恢复宿主进程，不改变授权状态；撤销授权仍走 `acc executor revoke`。
- 验证：`prototype/test_acc_executor_autoprovision.py` 10 例通过（新增 autostart 隔离注册表 enable/status/disable、`up --quiet` 失败也静默、`_executor_keepalive` 各 reason 与非拉起路径）；`test_acc_v1.py` 5 例通过。2026-12-21 SORA 实测：`executor autostart enable` 写入注册表并回读；停掉运行中的 serve（settings 残留已死 pid）后，以注册表原文命令（pythonw `acc.py executor up --quiet`）执行，1 秒内探活到新 pid，`executor status` 显示“运行中 / 桌面依赖：就绪 / 登录自启：已开启”，无失败日志。
- 边界：自启项绑定当前仓库路径与 `~/.acc/executor-venv`，移动或删除仓库/venv 后需重新 `executor autostart enable`；真实重启登录依赖 Windows 对 `Run` 键的标准行为，本轮以“杀进程后执行注册表命令”模拟验证；daemon 兜底仅在 `acc daemon run` 运行期间生效。

### DEC-044：会话文字回复即用户本人审批（不强制额外强证明）
- 状态：Accepted（2026-12-22，用户确认：“会话回复批准就行，本质就是我在审批”）
- 背景：独立审查报告 P1-1 指出 `approval reply` 由宿主 Agent 转述用户文字回复，缺少可验证来源证明；若强制要求移动审批链接/HMAC/设备签名，会改变现有“会话里直接回复批准”的主流程。
- 决定：
  1. 保持现有会话审批流程：用户在会话中明确回复「批准/拒绝」后，由宿主 Agent 调用 `acc approval reply` 记账，视为用户本人决定；不额外强制移动审批链接或强证明。
  2. `approvals.proof_type/proof_ref` 仅作为审计元数据区分来源：`user_cli`（本机 CLI）、`mobile_link`（移动审批链接）、`chat_reported`（会话文字回复）、`agent_reviewer`（reviewer Agent）；不因 `chat_reported` 改变审批效力。
  3. `approval reply` 仍只接受明确的批准/拒绝词；含糊回复报错、不替用户推断；`risk=high` 仍禁止 Agent 自行批准，必须由 user 决定。
- 边界：该决定基于“宿主 Agent 如实转述用户原话”的信任假设；若后续面向多用户/不可信宿主环境，再评估强证明策略。
- 验证：`prototype/test_acc_v15_hardening.py::ApprovalProofTypeTest` 验证三类决定的 `proof_type` 记录；`test_acc.TestChatApproval`、`TestMobileApprovalBridge` 回归通过。

### DEC-045：接管自动接续先做控制能力验证（方案 C）；先建 host_usage 表
- 状态：Accepted（2026-12-22，用户确认：“方案 C先建 host_usage 表”）
- 背景：独立审查 P0-2 指出接管后不能保证目标 Agent 真正接续执行；P1-5 指出缺少宿主 Agent 真实 token/额度成本采集。用户选择先走方案 C（先把各 Agent 控制通道能力验证清楚，再决定哪些允许自动接续），并要求先落 `host_usage` 表。
- 决定：
  1. 接管后自动接续默认不启用：`takeover apply/sweep` 默认只交付交接包；先按方案 C 逐 Agent 验证 `start/resume/send_message/cancel/read_status` 的真实端到端能力并更新能力矩阵，再决定自动接续策略与审批边界。（2026-12-22 由 DEC-046 落地：仅在另有已批准 `takeover.continue` 审批且能力受支持时派发；未验证通道登记 manual/blocked 并走人工桥接。）
  2. 新增 `host_usage` 表与 `prototype/acc_host_usage.py`：记录宿主 Agent 的 token、额度/成本、来源、适配器、置信度、证据与 `dedupe_key`；未知字段存 NULL、无记录 Agent 标 `unknown`，不按 0 计。
  3. 新增 `acc usage record/list/summary/sync`，并在 `acc metrics report` 中输出 `host_usage` 汇总；具体宿主适配器（如 ZCode `session/usage`）后续复用 `record_usage()` 接入。
  4. 已实现 `acc control verify --agent <id> [--live]`：默认非 live 做真实进程/协议探测（`--acp` 启动+取消、ZCode app-server `session/list`+`getState`），`--live` 才做临时目录最小调用且失败/门禁保持 `unknown`；结果写入 `adapter_capabilities` 并记 `control.verified`，`acc board` 增加控制通道能力表。
  5. 已实现 `acc usage sync --agent zcode`：通过 app-server `session/usage` 只读同步真实累计 token，`dedupe_key` 幂等且累计值变化更新同一行；本机实测 1 个会话 `totalTokens=2142335`、`confidence=reported`、`cost=null`。
- 验证：`prototype/test_acc_v15_hardening.py::HostUsageTest` 3 例通过；`prototype/test_acc_v15_control_verify.py` 8 例通过；`test_acc_control` 17 例通过；`test_acc.TestContinuity.test_metrics_sample_and_report_zero_model_calls` 通过。2026-12-22 本机临时库非 live 验证：WorkBuddy 双版 `cancel=supported`，ZCode `cancel/read_status=supported`，其余 `start/resume/send_message=unknown`、千问/豆包/TRAE `unsupported`。

### DEC-046：接管续接由独立审批 `takeover.continue` 与能力门禁驱动（v1.6，解决 P0-2）
- 状态：Accepted（2026-12-22，用户要求“尝试解决 P0-2”并确认落地；沿用“不代用户批准”边界）
- 背景：WorkAI 独立审查 P0-2 指出 `takeover apply/sweep` 只交付交接包，不触发目标 Agent 接续；且 `acc control verify --live` 实测 WorkBuddy 双版被登录门禁挡住（`auth_required`）、ZCode 被模型/余额门禁挡住（`model_not_selected` / `quota_exhausted`），现阶段没有可直接声明 `send_message=supported` 的 Agent。
- 决定：
  1. 新增 `continuations` 表与 `prototype/acc_continue.py`，提供 `continue plan|request|list|show|sweep`；每条续接记录绑定 handoff/work/to_agent/from_attempt/attempt_id/session_id/approval_id/mode/status/prompt/prompt_sha256/command/gate/failure_reason/receipt/output。
  2. 自动派发**必须另有独立的动作级审批 `takeover.continue`**（除已批准的 `takeover.execute` 外）：payload 绑定交接包 payload SHA256 与提示词 SHA256，一次性消费（`consumed_by=continue:<CT>`），冒烟测试与真实滥用都不能绕过；未代用户批准。
  3. 派发模式按能力选择：`control`（`session_control.send_message=supported` 且 Agent 在 `CHANNEL_SPECS` 且入口可解析）→ `wake_command`（`wake` 能力 + 用户配置的 `wake_command`）→ 否则 `manual`（仅登记并打印人工桥接提示，不建审批、不假装派发）。`wake_command` 子进程经环境变量注入 `ACC_CONTINUATION_ID/APPROVAL_ID/HANDOFF_ID/WORK_ID/ATTEMPT_ID/TO_AGENT/SESSION_ID/PROMPT_FILE/PROMPT`，提示词临时文件在调用后删除。
  4. 门禁诚实：控制通道返回 `auth_required/quota_exhausted/model_not_selected/config_missing` 时状态记 `blocked`、事件带 `action_required=manual_bridge` 并保存 masked 回执；成功记 `succeeded`；失败记 `failed`。不伪造成功、不代登录、不改外部应用配置/数据库。
  5. 接线：`takeover request --with-continue` 同时发起两个审批；`takeover apply --continue-approval` 交付后立即派发；`takeover sweep`/`daemon run` 自动清扫已批准的续接；`board` 新增“接管续接派发”表与计数。
- 边界：当前首批 6 个 Agent 未有 `send_message=supported` 的真实证据，真实环境默认落在 manual/blocked；要启用自动接续仍需用户明确授权完成一次 `--live` 验证（含一次性登录/模型选择）。本轮验证均为单元/端到端夹具（6 例通过）与既有 68 + 9 例回归通过；真实 Agent 端到端仍未执行。
- 验证：`prototype/test_acc_v16_continue.py` 6 例通过；`test_acc_takeover`/`test_acc_v14_takeover_e2e`/`test_acc_v14_auto_approval_edges`/`test_acc_control`/`test_acc_v15_control_verify`/`test_acc_v15_hardening`/`test_acc_observe` 68 例通过；`test_acc_v1` 9 例通过。

### DEC-047：以任务导向入口和按需分层降低协调成本（v1.14）
- 状态：Accepted（2026-12-23，用户给出 ACC 审查后要求“执行”其中入口与成本项）
- 背景：真实“看千问对某仓库的修改”流程中，ACC 因前置获取成本高、CLI 是原语而非任务入口、observe 输出不是可直接接手的摘要、未按仓库过滤而输给 `git diff` + 千问收尾说明；同时实测交接包单次请求上下文仍偏重（时间省 35.6%，token 翻 2.07 倍）。
- 决定：
  1. 仓库根提供零安装入口 `acc.cmd`/`acc.ps1`/`acc`，自动选择本地 Python 并转调 `prototype/acc.py`。
  2. 新增 `acc handoff from qianwen --repo <目录>`：只读解析千问会话并按仓库过滤，合并收尾说明（优先）→ git 状态 → 事件写文件/验证命令，默认 ≤800 字符可直接接手摘要，`llm_calls=0`。
  3. `acc observe qianwen` 默认输出 ≤800 字符状态 brief，支持 `--repo` 过滤，`--full` 保留原明细。
  4. `acc handoff resume` 默认只读 L0 索引（≤1300 字符），`--profile l1|l2|full` 展开；新增 `acc handoff fetch <section>` 按需拉取单节。
- 边界：`continue --estimate`、per-work ROI 自动降级、审批/观察层其他 P1/P2 项不在本版；千问事件解析仍是本机 schemaVersion 3 适配，宿主升级需更新适配。
- 验证：`prototype/test_acc_v14_from.py` 4 例通过；`test_acc_handoff_snapshot.py` 7 例、`test_acc_first_batch.py` 12 例、`test_acc_runtime_integrate.py` 5 例通过；真实 `E:\job-delivery` 上 L0 输出 1120 字符且 fetch next/未知章节行为正确，千问真实会话按仓库过滤输出 2 个会话、`llm_calls=0`。

### DEC-048：交接包补「已决策 / 进行中 / 禁止回滚」，接手前先确认再放行写操作（v1.15）
- 状态：Accepted（2026-12-23，基于“§8 内参被误恢复”的失败证据，用户要求按六处修改落地）
- 背景：交接包只拼产物、不记录用户明确说过什么、做到哪、什么不能动，接手方在第一个写操作就把用户要求移出的内容恢复回仓库；且旧流程依赖执行者临终交接与人工翻会话日志。
- 决定：
  1. 交接包新增三节：`已决策`（按时间抽取 user-input 明确指令，带时间戳与原文引用）、`进行中 / 未完成`（会话中断、工具未闭合、未提交改动不在会话写文件清单、章节缺号、禁止词残留）、`禁止回滚`（否定型指令涉及的内容，恢复/补回前必须先对照）。
  2. observer 纯规则提取（零 LLM）：所有 `user-input` 作为决策唯一来源，最后 3–5 条 assistant message 取 `next_step`，自动判定中断信号并生成进行中清单，不要求执行者配合。
  3. `acc resume` 顶部输出“接手前必读”三行；新增 `--ack` 写 `resume_acks`（绑定 handoff payload SHA256），未确认前 `attempt artifact/complete` 等写操作一律挂起。
  4. 结果落盘到工作仓库 `.acc/HANDOFF.md/.json`、`.acc/decisions.jsonl` 与 `.acc/ROLLBACK.json`；提供 `handoff build --repo <目录> --source qianwen` 一条命令生成 ≤800 字符摘要，并支持仓库根 `python -m acc ...` 零安装入口；`observe qianwen --repo` 自动增量同步决策。
  5. `handoff verify --repo <目录>` 做交接包完整性自检（决策/进行中/禁止回滚缺项标 `needs_review`）与回滚冲突率（禁止词基线后重新出现即冲突，返回码 1）；工作项模式同样计算 completeness，`--require-complete` 时缺项失败。
  6. 决策跟着工作项走：`.acc/decisions.jsonl` 记录时间、原文、涉及文件/关键词、状态与首次基线，会话清理或切换后仍留在工作区。
- 边界：决策与中断提取仍是规则式（否定词和 `§N`/引号/反引号等关键词），不理解隐含语义；`rollback_conflict_count` 按命中词计，`rollback_conflict_rate` 按发生冲突的决策占比；仅对文本文件扫描，不含二进制产物。
- 验证：`prototype/test_acc_v15_handoff_semantics.py` 3 例通过（qianwen 提取 + build 落盘 + verify 无冲突/恢复 §8 冲突率 1.0 且返回 1；observe 自动同步 decisions；work resume 门禁与 `--ack` 放行）；`test_acc_v14_from.py` 4 例、`test_acc_handoff_snapshot.py` 7 例、`test_acc_v1.py` 5 例、`test_acc.py` 36 例（skipped=2）、`test_acc_takeover.py` 9 例回归通过。

### DEC-049：独立 API Agent 运行时从 minimal-agent-runtime 选择性移植三块代码（v1.16）
- 状态：Accepted（2026-12-23，用户明确“如果能搬代码就最好”）
- 背景：`E:\-minimal-agent-runtime` 是作者独立单 Agent 项目，其审批指纹/工作区边界/URL 脱敏本就从 ACC 借鉴；整仓搬回会重复实现并引入 FastAPI/httpx，但它有三块 ACC 独立层缺失的成熟实现：上下文预算与压缩、LLM 瞬态错误重试与 reasoning 解析、工具参数 JSON Schema 递归校验。
- 决定：
  1. 移植 `app/agent/context.py` 为 `prototype/acc_agent_context.py`（纯标准库）：按 user 分轮、消息/token 预算（`ACC_AGENT_MAX_CONTEXT_MESSAGES` 默认 20、`ACC_AGENT_MAX_CONTEXT_TOKENS` 默认 3000）、旧轮规则摘要（零 LLM）、超长 tool 结果截断（默认 1200 字符）、发给模型前剥离 `reasoning/reasoning_content`；只构造模型上下文副本，完整 transcript 继续持久化在 `agent_runs` 中用于审计/恢复。
  2. 在 `acc_agent_runtime.py::_chat_completion` 加入 408/409/429/5xx 与传输错误指数退避重试（`ACC_LLM_MAX_RETRIES` 默认 2、`ACC_LLM_RETRY_BACKOFF` 默认 0.5s，401 等非瞬态不重试）；解析 `reasoning_content`/`reasoning` 写入 transcript 但不回传模型。
  3. 移植 `app/tools/registry.py` 的校验子集为 `prototype/acc_agent_schema.py`：type（含类型列表）、enum、minimum/maximum、minLength/maxLength、required、properties、additionalProperties、items/minItems/maxItems；在 `_execute_tool` 里先校验再分发，失败返回 `ERROR: 工具参数校验失败：...` 让模型自行修正。
  4. 不搬：FastAPI/HTTP API/Web UI、独立 sessions/approvals/memories/trace 表（ACC 内核已有且是超集）、按用户记忆检索（ACC 用项目级 RUNTIME/HANDOFF）、工具线程超时（SQLite 连接有线程归属，`shell_run`、`_run_acc_cli` 已有子进程超时）。
- 边界：上下文预算默认值偏保守（3000 tokens）；预算/摘要主要在当前单 prompt 运行内体现为 tool 结果截断，多轮 user 对话压缩要等后续多轮会话接入后才会发挥完整作用；重试只覆盖瞬态 HTTP/网络错误，不重试 JSON 解析失败。
- 验证：新增 `prototype/test_acc_v16_agent_runtime.py` 10 例通过（context 预算/摘要/截断/reasoning 剥离、schema 校验、429 重试成功、reasoning 不回传、tool 结果截断且 transcript 全量、非法参数交回模型继续）；`test_acc.py` 36 例（skipped=2）、`test_acc_v14_from.py` 4 例、`test_acc_v15_handoff_semantics.py` 3 例通过。

### DEC-050：独立 API Agent 增加 `acc_continue_request` 窄工具（v1.17）
- 状态：Accepted（2026-12-23，用户明确“加”）
- 背景：ACC 内核已有 `continue plan/request/sweep` 接管续接派发（control→wake_command→manual，需 `takeover.continue` 审批），但独立 API Agent 的 14 个白名单工具里没有入口，无法主动把交接包接力给其他 Agent。
- 决定：
  1. 新增第 15 个工具 `acc_continue_request`（`handoff` 必填，可选 `preview`/`note`/`ttl_minutes`）：`preview=true` 走 `continue plan` 只读预览模式/阻塞原因/提示词哈希；默认走 `continue request --requested-by <agent_id>`，可自动派发时只创建 pending `takeover.continue` 审批与 `planned` continuation，manual 目标只登记 manual 记录并返回 `manual_required`。
  2. 工具边界：不能批准、不能消费审批、不能调用 `continue sweep`/`takeover apply`；批准与派发仍由用户和宿主完成。`_execute_tool` 通用审批悬挂逻辑不拦截（该工具只建 pending 审批，不直接产生副作用派发）。
  3. `acc continue request` 新增 `--requested-by`（默认 `acc`），用于把审批 `requested_by` 与事件 actor 记为独立 Agent 身份。
- 边界：`acc_continue_request` 依赖既有 handoff 处于 draft/delivered 且目标 Agent 配额可用；`preview` 不返回完整提示词（仅哈希），完整提示词仍通过 `continue show --id` 查看；实际派发结果需由宿主查询 `continue show/list` 或事件。
- 验证：新增 `prototype/test_acc_v17_agent_dispatch.py` 3 例通过（wake_command 目标仅生成 pending 审批、不派发不批准；preview 不写库；manual 目标仅登记 manual）；`test_acc_v16_continue.py` 6 例、`test_acc_v16_agent_runtime.py` 10 例、`TestAgentLayers` 11 例、`test_acc_v14_from.py` 4 例通过。

### DEC-051：控制通道优先接官方独立 CLI，桌面内置脚本仅作回退（v1.18）
- 状态：Accepted（2026-12-23，用户“可以动手吧”）
- 背景：v1.2/v1.5 只探测桌面安装目录里的内置 CLI/协议脚本，得出“千问/豆包/TRAE 无非 UI 入口”的结论；但官方后来均提供独立 CLI（Qwen Code `qwen`、豆包 `doubao`、TRAE 2.0 `traecli`、ZCode 独立 `zcode`），是比桌面内置脚本更稳定、可脚本化、可跨机器使用的控制面。同时用户此前把《动画制作委员会》交给桌面 TRAE 失败的根因正是依赖 GUI/内置桥接，而不是任务本身。
- 决定：
  1. `acc_control.CHANNEL_SPECS` 为 qianwen/doubao/trae 增加 `external_cli` 规格（zcode 也增加独立 CLI 规格并优先于内置 `zcode.cjs`）；发现顺序固定为 `--cli` 显式路径 → `ACC_<AGENT>_CLI` 环境变量 → `PATH` → npm/用户级 bin 常见位置（Windows 匹配 `.cmd/.exe/.bat`）。
  2. 未找到独立 CLI 时保持旧回退：qianwen/doubao/trae 继续 `transport=none` / 全 `unsupported`；zcode/workbuddy 回退桌面内置脚本。不因“官方有 CLI”就假设本机已安装或已登录。
  3. `plan_command` 支持 `executable` 入口、`prefix_args`、可选 `prompt_flag`、`resume_equals`（TRAE `--resume=<id>`）与通用 `--permission-mode`；`verify_channel` 接受 `cli_path` 并用 `_entry_argv` 做 help 探测。非 live 阶段仅对具备 `acp_probe` 的内置入口做真实进程取消探测；独立 CLI 的 `cancel` 保持 `unknown`，避免把旧 ACP 证据错误迁移到新入口。
  4. 门禁分类新增 `entitlement_required`（TRAE 套餐权益）与更多登录提示；TRAE 个人版/企业版权限存在官方资料冲突，文档与代码均要求 live 实测后再声明 `supported`。
  5. `acc continue` 的 control 模式改为通过 `resolve_channel` 判断入口，兼容 `entry_kind=executable`；`--cli` 下发到 matrix/verify/plan/send。
- 边界：ACC 不代用户安装/登录 CLI；CLI 凭据可能与桌面端不共享；豆包 `-p` 无官方 JSON 事件流，ACC 只按退出码与 stdout 解析，不伪造结构化状态；本次仅做合成 fixture 验证（本机未装 `qwen`/`doubao`/`traecli`，未做真实 live 调用）。
- 验证：新增 `prototype/test_acc_v18_external_cli.py` 14 例通过；`test_acc_control.py`、`test_acc_v15_control_verify.py`、`test_acc_v16_continue.py`、`test_acc_v17_agent_dispatch.py` 合计 48 例通过；Sora 临时库真实 `control matrix --format json` 返回 workbuddy/workbuddy-ai/zcode 内置脚本可发现，qianwen/doubao/trae 为 none/unsupported。

### DEC-052：控制面可靠性三件套——作用域授权、持久任务回执、脱敏 checkpoint（v1.19）
- 状态：Accepted（2026-12-23，用户“开搬开抄来批大的进化，个人工具先不用管什么授权”）
- 背景：调研到的同层开源项目（coding-fleet、AgenticHub、hcp、Concord、acpx/harnessmux、OpenRig）都把可靠性放在三处：可复用且受限的 consent grant、带幂等与 lease 的任务回执、从会话尾部自动生成且脱敏的 handoff checkpoint。ACC 已有一次性审批与 durable event，但缺少这三层；本次按机制借鉴、独立实现，不整仓照搬。
- 决定：
  1. **作用域授权**：新增 `consent_grants` 表与 `acc grant add/list/show/check/revoke`。授权维度为 `agent_id`（含 `*`）、`action`（fnmatch，如 `control.*`）、`workspace`、`allowed_paths`/`denied_paths`、`max_runs`、`max_spend_usd`、`expires_at`；过期惰性置为 expired，`check --consume` 在单条 UPDATE 的 WHERE 中同时校验 status/次数/花费，避免并发超扣。`approval request --auto-grant` 命中时直接写入 approved（`decided_by=grant:<id>`、`proof_type=scoped_grant`、`proof_ref=<grant id>`）并扣减一次；未命中保持 pending。`control send --auto-grant` 执行前强制校验。
  2. **持久任务队列**：新增 `jobs` 表与 `acc job submit/list/show/claim/ack/heartbeat/retry/cancel/run`。`idempotency_key` 唯一索引保证重复提交返回同一 job（`deduplicated=true`）；`claim` 用 `BEGIN IMMEDIATE` 原子领取 queued 或 lease 过期的 claimed，attempts 达到 max_attempts 时标记 failed(`lease_expired`)；`ack` 只能结束 claimed 且校验 lease_owner。`control send --enqueue --idempotency-key` 把一次 headless 调用写成 `control.send` job；`job run [ID]` 直接领取并执行，成功 processed、失败 failed（结果/错误落库）。
  3. **脱敏 checkpoint**：新增 `acc checkpoint build/show`，从 handoff snapshot + `.acc/decisions.jsonl` + 最近 24h `host_usage` 生成硬字符上限（默认 800）的 `.acc/CHECKPOINT.md` / `.acc/checkpoint.json`，固定包含下一步/已决策/进行中/禁止回滚/压力/阻塞；输出前对 Bearer、`sk-*`、GitHub token、`token=/api_key=` 等脱敏；压力指标含未提交文件、中断会话、文档缺号/禁止内容残留、近 24h tokens/花费；未知用量保持 null，不用 0 冒充。
- 边界：本次不引入外部依赖、不搬 AGPL/私有代码；grant 是本地个人工具的约束层，不替代 ACC 原有高风险审批的 user 身份规则；`control.send` job 的 `permission_mode` 等参数只透传，不代用户登录/改宿主配置；`job run` 目前只内置执行 `control.send`，其他 kind 明确标 failed 交由外部 worker 处理。
- 验证：新增 `prototype/test_acc_v19_control_plane.py` 8 例通过（grant 路径/花费/过期/撤销、approval auto-grant、job 幂等/lease 重领/attempts/ack、control enqueue + job run、checkpoint 脱敏/上限/压力、脱敏正则）；`test_acc_control`、`test_acc_v15_control_verify`、`test_acc_v16_continue`、`test_acc_v17_agent_dispatch`、`test_acc_v18_external_cli`、`test_acc_v15_handoff_semantics`、`test_acc_handoff_snapshot` 合计 66 例通过。

### DEC-053：工作项认领与乐观锁——claim / lease / expected_version（v1.20）
- 状态：Accepted（2026-12-23，用户“继续”）
- 背景：v1.19 已补授权、队列与 checkpoint，但多个 Agent 并发接手同一 work 时仍缺少“谁在负责”的显式占位；旧页/旧会话按过期快照写状态也可能覆盖新接手者。Concord 用 claim + expected_version + ownership history 解决同类问题。
- 决定：
  1. **work_claims 表（C-n）**：`work claim` 认领带租约（默认 60 分钟），同一工作项通过部分唯一索引只允许一个 active claim；同 Agent 重复认领即续租；`work release` 释放；租约过期由 `expire_claims` 惰性标记 expired，之后可被其他 Agent 认领。
  2. **work_items.version 乐观锁**：所有工作项状态/认领变更统一 `version = COALESCE(version,1)+1`；`work accept/reject`、`attempt start` 支持 `--expected-version`，不匹配直接拒绝并提示重新读取。`work claim` 同样支持 `--expected-version`。
  3. **可观测入口**：`work show [--format json]` 返回 version、活跃 claim 与最近 Attempt；`work claims` 列认领历史；`work list`/`status --work` 显示版本。
- 边界：本版 claim 是协调占位而非权限门禁；`attempt start` 暂不强制要求先 claim，避免破坏既有调用；未搬入 Concord 的 transfer_work/ownership history 表，仅通过 `work_claims` 历史行保留释放/过期记录。
- 验证：新增 `prototype/test_acc_v20_claims.py` 9 例通过；`test_acc_v19_control_plane`、`test_acc_control`、`test_acc_v15_control_verify`、`test_acc_v16_continue`、`test_acc_v17_agent_dispatch`、`test_acc_v18_external_cli`、`test_acc_v15_handoff_semantics`、`test_acc_handoff_snapshot` 合计 75 例通过。

### DEC-054：ACP 客户端通道——ACC 用协议驱动外部 Agent，而不是自己产出（v1.21）
- 状态：Accepted（2026-12-24，用户“接下来接入前端，尝试用其他办法，这些本质上是为了提升 ACC 做的实战”）
- 背景：v1.2/v1.18 的 control 层只能执行一次 `-p` 调用。WorkBuddy 两版内置 `codebuddy` CLI 需要企业权益，WorkBuddy AI 桌面端走 WBIPC 又被渠道校验挡住（`HTTP 400 / code 11128 request illegal`，官方对话头由 `VlmProxy` 注入，broker 不接受额外头）。结果是 ACC 手里没有一条“能改文件、能跑命令”的外部 Agent 通道，实战里只能退回豆包桌面操作，违反“ACC 只协调、不产出”的定位。
- 决定：
  1. **自己实现 ACP 客户端而不是自造协议**：新增 `prototype/acc_acp.py`，按 ACP（stdio JSON-RPC，换行分隔）实现 initialize / session/new / session/prompt / session/cancel / session/load，并实现客户端侧责任：`session/request_permission` 应答、`terminal/*`（create/wait_for_exit/output/kill/release）托管执行、`fs/read_text_file`、`fs/write_text_file`。DEC-007/DEC-013 里的“ACP SDK”由此落地在本仓，不引入 Node 侧依赖。
  2. **`acc control acp` 成为一等入口**：`--allow` 按工具类别（read/search/think/fetch/edit/execute/other）开关，默认只读；未授权类别在权限应答里拒绝，`terminal/create` 再做一次双保险。每次运行把事件流、工具调用、授权决定写入 `events` 表（`control.acp_turn_completed|failed`），`--event-log` 可另存 JSONL。
  3. **WorkBuddy AI 国际版改走外部 CLI 规格**：`CHANNEL_SPECS["workbuddy-ai"]` 增加 `external_cli`（`commands: workbuddy`、`--site workbuddy-ai` 前缀、`acp` 子命令、独立 flags），并撤掉外部路径上无意义的 `CODEBUDDY_AUTH_FILE_PATH` / `CODEBUDDY_DISABLE_SENSITIVE_PROTECTION` / `CODEBUDDY_FORCE_LITE_WB_BUNDLE`；`plan_command` 改为优先读 `channel["flags"]`，使同一 Agent 的内置脚本与外部 CLI 可以有不同的 argv 形状。
  4. **能力声明以实测为准**：ACP 首轮成功后由 `_record_acp_caps` 写 start/send_message/read_status = supported，证据含 sessionId、stopReason、事件条数与工具调用次数；resume 仍留 unknown，等 `session/load` 端到端验证后再改。
- 边界：ACP 客户端目前只支持文本 prompt（图片/音频按协议声明 `false`）；终端输出截断到 30k 字符；权限策略是类别白名单，未接 `consent_grants` 的作用域校验，也未做“同一 toolCall 多次询问”的缓存；`jobs` 队列尚未内置 `control.acp` kind。
- 验证：`prototype/test_acc_v21_acp.py` 8 例通过（合成 ACP Agent，覆盖握手、拒绝、放行+终端执行、resume、缺二进制、规格 argv、allow 解析）；与 `test_acc_v18_external_cli`、`test_acc_v15_control_verify` 合计 30 例通过。真实调用：`acc control acp --agent workbuddy-ai --prompt 读取 hello.txt --allow read,search` 返回 `workbuddy-ai-direct-ok`（2.1s，1 次 read_file）；`--allow read,search,edit,execute` 在 `E:\tmp\acc-acp-demo` 写出 `fizzbuzz.py` 并执行 `python fizzbuzz.py`，回贴 1–15 输出（2.8s，write_file + bash 各一次，拒绝 0 次）。

### DEC-055：ACP 执行接入 consent_grants 授权，control.acp 进入持久任务队列（v1.22）
- 状态：Accepted（2026-12-25，用户“可以”批准 v1.21 收尾时提出的两项后续）
- 背景：v1.21 的 `acc control acp` 只有 `--allow` 类别白名单，任何人只要能在同一台机器上调 CLI 就能让外部 Agent 改文件/跑命令，ACC 的 `consent_grants` 作用域授权体系没管到这条执行通道；同时 `jobs` 只内置 `control.send`，长耗时的 ACP 调用无法排队/重试。
- 决定：
  1. **默认必须命中 `control.acp` 授权**：`run_acp` 在 spawn Agent 之前先调 `acc_grants.check_grant(agent, "control.acp", workspace=abspath(cwd), enforce_paths=False)`；未命中返回 `failure_reason=grant_denied` 并给出 `acc grant add` 提示，**不启动 Agent 进程**。命中后扣减一次（`max_runs`），`--dry-run` 只预览不扣减；`--no-grant` 可显式绕过并记 `grant_bypassed=true`（仅调试）。
  2. **授权路径边界下沉到逐工具调用**：`check_grant` 增加 `enforce_paths=True` 开关（默认行为不变）；ACP 门禁以“工作区级”匹配（不因 allowed_paths 收窄到子目录而无法启动），匹配到的 `allowed_paths` / `denied_paths` 作为 `scope` 传给 `acc_acp`：`session/request_permission` 按 `toolCall.rawInput.path` 判定，`fs/read_text_file`/`fs/write_text_file`/`terminal/create` 在客户端侧再校验一次（未授权类别直接报错，不落盘/不执行）；`fs.write` 还要求 `edit` 在 allow 里、`fs.read` 要求 `read`、终端要求 `execute`。路径受限时拿不到路径的 `edit` 记 `path_required` 拒绝；`execute` 的 rawInput 只有 command，按 `terminal/create` 的 cwd 兜底（命令自身可触达范围超出 cwd 是已知边界，见 ADAPTER_MATRIX）。
  3. **`control.acp` 成为 jobs 内置 kind**：`acc control acp --enqueue [--idempotency-key]` 把一轮 ACP 调用落成 job；`acc job run [ID]` 执行 `control.acp`（`_run_control_acp_job`），执行前按 `timeout+120s` 续租避免长任务被误判过期，结束后 `processed/failed` + `result` 写回，失败可 `acc job retry` 重试。授权门禁与事件记录（`control.acp_turn_*`）与 CLI 路径共用 `run_acp` / `_record_acp_turn`。
  4. **事件与输出可审计**：events payload 增加 `grant_id`、`grant_bypassed`、`scope`、`scope_denials`；文本输出显示命中的授权、剩余次数、路径边界与“路径边界拒绝 N 次”。
- 边界：`max_spend_usd` 不适用（ACP 轮次无已知成本，cost 记 0）；`execute` 命令内部对 deny/allow 路径的读写无法静态拦截，需要更强隔离时应不给 `execute` 或走沙箱；两次授权检查（consume=False 预检 → consume=True 扣减）在同一进程内完成，极端并发下第二次失败会返回 grant_denied 而不是部分执行。
- 验证：新增 `prototype/test_acc_v22_acp_grant_jobs.py` 18 例（无授权拒绝且不 spawn、工作区不匹配、扣减与耗尽、allowed/denied 路径读写拒绝与放行、无路径 edit 拒绝、execute 的 cwd 越界拒绝/界内放行、绕过标记、dry-run 不扣减、control.* 通配、enforce_paths 默认语义不变、job 提交→processed、缺授权失败→retry→成功、CLI `--enqueue` + `job run`、未知 kind）；`test_acc_control`、`test_acc_v15_control_verify`、`test_acc_v18_external_cli`、`test_acc_v19_control_plane`、`test_acc_v20_claims`、`test_acc_v21_acp` 合计 82 例通过。真实调用（workbuddy-ai，GR-1：workspace `E:\tmp\acc-acp-demo`，allow `allowed`，deny `secret`，max_runs 4）：无授权时 `grant_denied` 0ms；授权内写 `allowed/hello.txt` 成功并读回（3.1s，剩余 3 次）；写 `blocked/bad.txt` 被拒（授权决定 1 次拒绝 1 次，路径边界拒绝 1 次，文件未生成）；`control acp --enqueue` → `JOB-1` → `job run` → processed，写出 `allowed/job.txt`，剩余 1 次。

## Proposed / Open

### DEC-007：候选技术栈
- 状态：Proposed
- 候选：Python + FastAPI、自建确定性 Coordinator（状态机 + 定时器 + 幂等 step）、SQLite（WAL）起步、PostgreSQL 视规模升级、WebSocket / SSE、React + TypeScript、MCP 与 ACP SDK。
- 新增依据：ACP 官方 SDK 覆盖 TypeScript、Rust、Python、Kotlin；若直接复用 Concord（Node/TypeScript）的 Relay/Codex 代码，TypeScript 成本更低。
- 尚未决定：运行模式、语言与部署形态需通过 Spike 验证。

### DEC-008：GitHub 项目管理方式
- 状态：Proposed
- 候选：GitHub Projects 管理看板与路线图；Issues 跟踪需求、缺陷和技术任务；仓库 Markdown 保存长期文档；PR 管理代码交付。
- 尚未决定：看板字段、状态流和版本里程碑需在实际配置时确认。

### DEC-013：协议分工——ACP / MCP / Agent Skills / A2A / AG-UI
- 状态：Proposed（待 Spike 后确认）
- 倾向：
  - **ACP**：控制外部 Agent 会话的默认协议（南北向控制面）。
  - **MCP**：工具接入与暴露（ACC 既做 MCP Client 调工具，也做 MCP Server 把协调能力开放给宿主 Agent）。
  - **Agent Skills（SKILL.md）**：ACC 作为 Agent 的轻量分发形态，让豆包 CLI、TRAE、Codex、Claude Code 等宿主加载同一份“使用说明 + 调用脚本”。
  - **A2A**：作为 ACC 的对等身份对外暴露（Agent Card、任务生命周期、流式/推送）；本地单用户阶段优先级低，跨组织/远程 Agent 时再启用。
  - **AG-UI**：工作台与 Agent 面交互的可选事件协议（共享状态、流式消息、工具调用事件）。
- 尚未决定：哪些入口在 V0.1 真正落地（见 ROADMAP）。

### DEC-014：领域模型补齐 Attempt / Handoff / Artifact / Effect
- 状态：Proposed
- 候选：在 Project / Task / Session / Agent / Workspace / Event 基础上增加：
  - **Attempt**：ACC 视角的一次执行尝试，带 attempt_no、generation/fencing token，防止迟到写入覆盖新接手者。
  - **Handoff**：一等对象，生命周期 draft → delivered → acknowledged → verified；产物同时提供结构化 JSON 与可粘贴的 Markdown。
  - **Artifact**：可验证产物（branch+commit、patch、PR、文件集、测试报告），带来源与版本。
  - **Effect / Intent 账本**：有副作用动作执行前登记 intent、执行后登记 outcome，outcome 未知不得自动重试。
- 尚未决定：字段细节与是否全部进入 V0.1。

### DEC-015：运行模式——事件溯源 + 确定性状态机
- 状态：Proposed
- 候选：Event log 为唯一真相源（append-only，带 actor、attempt、fence、causation_id）；current state 为可重建投影；Coordinator 为持久化状态机 + 定时器 + 幂等 step；交接包也是投影。起步不引入 Redis/Celery。
- 尚未决定：是否在后期引入 Temporal 等持久化执行引擎。

## 待讨论问题

- Agent 面入口形态已定（DEC-017：Skill + MCP 双入口，API 模型后置）；待解的是：豆包工作自定义连接器、TRAE 免费版 Skills/MCP 的实际可用性，以及工具清单的最终取舍。
- ACC 以“团队同事”（如豆包工作伙伴/AI 同事）身份存在时的权限、记忆与审批边界。
- Coordinator 的持久化运行与恢复机制。
- Task / Session / Attempt 关系及执行轮次模型。
- Agent 能力声明与调度评分方式。
- 资源冲突检测与隔离粒度。
- 记忆数据结构、来源追踪和过期策略。
- 自动执行与人工审批的风险边界。
- 豆包 CLI 的事件流格式、退出码与额度耗尽表现；TRAE CLI 权益与桌面 IDE 会话的可接续范围。

