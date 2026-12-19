# 项目路线图

> 状态：初稿（2026-12-20 按 DEC-009～DEC-012 修订）。阶段以可验证能力为准，不预设日历日期。
> 修订要点：按“协调系统 + Agent”两个方面同时入手；Phase 1 改为一片纵向薄片（TRAE CLI ACP / 豆包 CLI → 交接包 → 续接），去掉“任务拆解”。

## Phase 0：产品定义与架构验证

目标：明确系统解决的问题、领域边界、关键运行机制与双面定位。

- [x] 定位收敛：工作连续性与失效转移中枢（DEC-009）。
- [x] 确认双重身份：协调系统 + Agent（DEC-010）。
- [x] 明确 Project / Task / Attempt / Session（managed_by）/ Handoff / Artifact / Effect / Workspace / Agent / Event 数据模型草案（ARCHITECTURE v2；字段待评审）。
- [x] 定义 Task、Attempt、Session、Handoff、Agent 五套独立状态草案。
- [x] 调研外部协议生态：ACP / MCP / Agent Skills / A2A / AG-UI（见 RESEARCH_DUAL_ASPECTS.md）。
- [ ] 完成 PRD 评审与范围确认。
- [ ] 验证首批接入对象：TRAE CLI ACP、豆包 CLI（含 CLI 权益核实与实测）。
- [ ] 完成关键技术选型评估（TS 或 Python；SQLite 是否足够；是否自建状态机）。
- [ ] 确定 Agent 面 V0.1 的首个入口形态（Skill / MCP Server / 独立进程）。

退出条件：核心模型、运行闭环、关键边界、双面定位和技术方案有明确决策记录。

## Phase 1：协调闭环纵向薄片 + Agent 面最小入口（V0.1）

目标：在一到两个真实场景里证明“交接包让接手者少干活”。不做任务拆解，不追求全自动控制所有外部 Agent。

**协调系统面**
- [ ] 工作项与目标登记（Project / Task）。
- [ ] Agent 注册与四级能力声明（observe / steer / resume / replace）。
- [ ] TRAE CLI ACP Adapter：新建 / 列出 / 续接 / 分叉 / 取消 / 换模型 / 用量事件。
- [ ] 豆包 CLI Adapter：列出 / 续接 / 新会话 / 指定模型。
- [ ] Session（Managed / External）登记与 Attempt 记录（含 fence）。
- [ ] Handoff 包 v0：结构化 JSON + 可粘贴 Markdown（裁剪 ACH 的 state-manifest），含 Artifact 引用。
- [ ] 显式信号驱动的失效检测与异常分类（进程退出、协议报错、额度耗尽）。
- [ ] 事件记录与状态追踪（事件日志为真相源）。
- [ ] 人工桥接执行（External Session 的默认路径）。
- [ ] Effect/Intent 账本 v0（有副作用动作先登记、outcome 未知不重试）。
- [ ] 基础工作台：项目、工作项、会话、交接、事件视图。

**Agent 面**
- [ ] Agent Skill（SKILL.md）：教宿主 Agent（豆包 CLI / TRAE / Codex / Claude Code 等）如何查询 ACC 状态、生成交接包、发起续接。
- [ ] MCP Server v0：把协调能力包装成工具（登记、查询、生成交接包、续接、登记 intent）。
- [ ] Standalone Agent 最小闭环：接收请求 → 查询状态 → 规则判定 → 调用工具 → 写记忆与事件 → 回复。
- [ ] 记忆 v0：目标、约束、决策、交接摘要；区分事实 / 自述 / 推断 / 未知。

**指标（V0.1 即埋点）**：重复劳动率、误接管率、交接包追问数。

退出条件：至少一个真实项目的工作项可从一次失效（如进程退出或额度耗尽）恢复，经交接包续接到另一会话或另一 Agent；Agent 面可通过 Skill 或 MCP 被至少一个宿主 Agent 调用并给出正确的状态与续接建议。

## Phase 2：自动化接入与动态切换

目标：减少人工搬运上下文与分配任务的工作量。

- [ ] Codex 接入（codex-acp 或 App Server）与 Cursor CLI（含 `cursor-agent acp`）。
- [ ] MCP Client 接入框架（ACC 调用外部工具/MCP Server）。
- [ ] 能力匹配与资源路由：同会话换模型 → 同 Agent 新会话 → 换 Agent → 人工桥接。
- [ ] 并发限制与资源冲突检测。
- [ ] 执行状态自动采集与进度判据（last observable progress）。
- [ ] 失败检测与受控重试（含幂等键）。
- [ ] Agent 面对等协议：A2A Server（Agent Card）评估与实现（预留）。

退出条件：多个异构执行者可以在系统调度下协作完成有依赖关系的工作，中途切换不需要人手动搬运上下文。

## Phase 3：长期运行与自主恢复

目标：让系统能持续观察目标推进情况，并在异常时采取合适行动。

- [ ] 持久化运行循环（状态机 + 定时器 + 幂等 step）。
- [ ] 停滞识别与异常分类（只信显式信号；V1 禁止纯时间阈值自动接管）。
- [ ] 切换 / 接管决策与审批策略、风险分级。
- [ ] 事件驱动恢复与状态重建。
- [ ] 长期运行稳定性测试。

退出条件：系统在跨天、会话失联、执行失败和资源冲突等场景下具备可验证的恢复能力。

## Phase 4：扩展与优化

- [ ] 更多 Agent / 工具生态适配。
- [ ] 更完善的记忆检索、压缩与过期管理。
- [ ] 执行质量评估与成本/效率分析。
- [ ] 多项目并行协调。
- [ ] 团队形态：作为“团队同事”（如豆包工作伙伴 / AI 同事）的身份、权限与记忆边界。
- [ ] 权限、团队协作与部署形态扩展。

## 版本原则

每个阶段都应有明确的可运行交付物和验收场景。协调系统面与 Agent 面在每个阶段都要有产出，不允许任一面长期缺位。路线图顺序可根据验证结果调整，不以功能数量作为进度标准。