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