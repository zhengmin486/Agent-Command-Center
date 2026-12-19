# Agent Command Center

面向异构 AI Agent 的工作连续性、资源调度与跨 Agent 接续协调系统。

## 项目定位

Agent Command Center（ACC）协调多个独立 Agent、模型与执行会话，重点处理单个 Agent 难以独立解决的跨执行者问题，例如执行恢复、模型资源切换、会话接续和上下文交接。

ACC 不重复实现外部 Agent 已经能够独立完成的专业执行能力。项目当前处于产品定义与架构设计阶段，尚未确定最终技术栈。

## 文档导航

- [代码复用与移植清单](docs/CODE_REUSE_PLAN.md)
- [讨论归档：ACC 的职责边界与核心价值](docs/DISCUSSION_LOG.md)
- [产品需求文档](docs/PRD.md)
- [架构设计草案](docs/ARCHITECTURE.md)
- [路线图](docs/ROADMAP.md)
- [技术与产品决策记录](docs/DECISIONS.md)

## 当前讨论基线

- 外部 Agent（第一阶段以 Cursor 和 Codex 为代表）承担可独立完成的专业任务。
- ACC 重点处理执行恢复、资源续接、跨 Agent / Session 交接和切换损耗。
- 工作目标不应绑定某一个 Agent 或某一个 Session。
- 未经讨论和验证，不把候选实现方案或外部产品能力写成既定事实。

详细讨论记录见 [docs/DISCUSSION_LOG.md](docs/DISCUSSION_LOG.md)。现有 PRD、架构和路线图仍是早期草案，后续需要依据讨论归档重新校准。
