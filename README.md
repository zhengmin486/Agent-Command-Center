# Agent Command Center

面向异构 AI Agent 的工作连续性、资源调度与跨 Agent 接续协调系统。

## 项目定位

Agent Command Center（ACC）协调多个独立 Agent、模型与执行会话，重点处理单个 Agent 难以独立解决的跨执行者问题，例如执行恢复、模型资源切换、会话接续和上下文交接。

ACC 不重复实现外部 Agent 已经能够独立完成的专业执行能力。项目当前处于产品定义与架构设计阶段，尚未确定最终技术栈。

ACC 具有**双重身份**（DEC-010）：

- **协调系统**：面向外部 Agent 与会话的控制平面（登记、观察、存活判定、交接、资源切换、审计）。
- **Agent**：自身可被调用、有记忆、有决策、有工具、有权限边界的智能体，以同伴身份参与协作（Skill / MCP / 对等协议 / 团队同事等形态）。

## 文档导航

- [调研：ACC 的双面——协调系统与 Agent](docs/RESEARCH_DUAL_ASPECTS.md)
- [代码复用与移植清单](docs/CODE_REUSE_PLAN.md)
- [讨论归档：ACC 的职责边界与核心价值](docs/DISCUSSION_LOG.md)
- [产品需求文档](docs/PRD.md)
- [架构设计草案](docs/ARCHITECTURE.md)
- [路线图](docs/ROADMAP.md)
- [技术与产品决策记录](docs/DECISIONS.md)

## 当前讨论基线

- 外部 Agent（首批为豆包工作（豆包 CLI）与 TRAE（TRAE CLI，ACP）；Codex、Cursor 排后）承担可独立完成的专业任务。
- ACC 的核心资产是工作状态的持久化与失效转移，不重复外部 Agent 的规划与执行能力（DEC-009）。
- ACC 同时按“协调系统 + Agent”两个方面建设（DEC-010）。
- Session 分 Managed（ACC 拉起，可控）与 External（用户自开，仅登记/人工桥接）两类（DEC-011）。
- 工作目标不应绑定某一个 Agent 或某一个 Session。
- 未经讨论和验证，不把候选实现方案或外部产品能力写成既定事实。

详细讨论记录见 [docs/DISCUSSION_LOG.md](docs/DISCUSSION_LOG.md)。现有 PRD、架构和路线图已按 2026-12-20 的定位收敛与双重身份修订，仍属草案。