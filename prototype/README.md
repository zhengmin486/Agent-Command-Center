# ACC v0.2 原型——协调「豆包」与两个「WorkBuddy」+ Node / 审批 / 唤醒薄片

这是 ACC 的纵向薄片：**确定性、零 LLM、零 API Key、本地 SQLite、事件日志为真相源**。
主线场景仍是：**豆包（验收/协调）+ WorkBuddy-1 + WorkBuddy-2 协作同一个工作项**，中途 WorkBuddy-1 免费额度耗尽，ACC 生成交接包，WorkBuddy-2 接手，豆包验收。
v0.2 在此基础上增加 **Node / Approval / Wake** 三个薄对象，先把“远程宿主 → ACC → 本机 Agent”这条链路上的状态与安全约束固定下来；**v0.2 还没有网络传输、手机配对或远程中继**，唤醒执行的是用户预先配置的本地命令。

## 文件

| 文件 | 作用 |
|---|---|
| `acc.py` | 内核 + CLI（单文件，Python 3 标准库，无第三方依赖；自动迁移 v0 / v0.1 旧库） |
| `SKILL.md` | 给宿主 Agent（豆包 / WorkBuddy）读的技能说明：何时调用、调用哪条命令、铁律 |
| `demo.sh` | 一键演示（重建 `prototype/.demo/acc.db` 并跑完整场景，含 v0.2 审批/唤醒） |
| `test_acc.py` | 端到端回归测试（标准库 unittest，13 个用例） |
| `examples/tool-schema-v0.5.json` | 演示里的“半成品产物”（WorkBuddy-1 留下的 6/8 个工具草稿） |
| `examples/tool-schema-draft.json` | 演示里的“最终产物”（WorkBuddy-2 补齐的 8 个工具草案） |
| `.demo/` | 演示数据库与生成的 `.acc/resume.md`（已 gitignore） |

## 快速开始

```bash
python3 prototype/test_acc.py                # 跑回归测试
bash prototype/demo.sh                       # 跑完整演示（含 v0.2 片段）
export ACC_DB=prototype/.demo/acc.db         # 之后可以直接接着查
python3 prototype/acc.py status --work W-1
python3 prototype/acc.py resume --work W-1   # 接手方精简入口（约 1–2 KB）
python3 prototype/acc.py status --work W-2   # v0.2 远程值守/审批/唤醒示例
python3 prototype/acc.py approval list --work W-2
python3 prototype/acc.py wake --list --work W-2
```

## v0.2 新增：Node / Approval / Wake

对应“多 Agent 协调 + 远程操控 + 云主机 Agent 控制”的三个问题，但只做本地可验证薄片。

### 1. Node：执行节点

- 表 `nodes`：`id / name / platform / endpoint / status / capabilities / last_seen_at / note`。
- 命令：`node register`、`node heartbeat`、`node bind --node <N> --agent <A>`、`node list`、`node show`。
- 语义：Node 代表 Sora / 云主机等执行宿主；`heartbeat` 只更新状态与 `last_seen_at`，**不自动超时判离线**；v0.2 不发起任何网络连接。
- `agents.node_id` 绑定宿主 Agent；`agent add --node` 或 `node bind` 都可设置。

### 2. Approval：审批中介

- 表 `approvals`：`id / work_id / attempt_id / agent_id / requested_by / action / scope / risk / fingerprint / status / expires_at / decided_by / decided_at / consumed_at / consumed_by`。
- 命令：
  - `approval request --work W --agent A [--requested-by B] --action "..." --scope "..." [--risk low|medium|high] [--expires-at ISO] [--attempt A-1 --fence 1]`
  - `approval list [--work W] [--status pending|approved|rejected|expired|all]`
  - `approval show --id AP-1`
  - `approval decide --id AP-1 --decision approve|reject --by user [--fingerprint <fp>] [--note "..."]`
- 约束：
  1. 默认指纹是对 `work_id / attempt_id / agent_id / action / scope / risk / expires_at` 的规范化 SHA-256 前 16 位；决定时传入 `--fingerprint` 可防止“批准被套到另一个动作”。
  2. 只有 `pending` 能决定；过期审批在 list/show/resume/status/decide 时自动落为 `expired`。
  3. `--by user` 为本人；Agent 审批人必须 role=`reviewer`/`both`，且不能是目标 Agent 或 `requested_by`；`risk=high` 只能由 `user` 决定。
  4. 批准**一次性消费**：`wake --execute` 启动时写入 `consumed_at/consumed_by`，重复使用会被拒绝。
  5. `resume` 会把待审批放在最前并给出 `approval decide` 入口；`status --work` 显示审批与唤醒记录。

### 3. Wake：唤醒适配器

- 表 `wakes`：`id / node_id / agent_id / work_id / approval_id / status / command / exit_code / output / started_at / ended_at`。
- 命令：
  - `agent wake-config --id A --command "codex exec ..."`（**只能由用户配置**，请求方不能内联传命令）
  - `wake --agent A [--work W] [--node N]`：默认只生成 `planned` 记录与提示，**不启动进程**；
  - `wake --agent A --work W --approval AP-1 --execute [--timeout 60]`：执行。
  - `wake --list [--work W] [--agent A]`
- `--execute` 必须同时满足：
  1. 有已批准、未过期、未消费、目标 Agent 与工作项匹配的 `--approval`；
  2. Agent 能力声明包含 `wake`（默认 unknown，不能猜）；
  3. Agent 已由用户配置 `wake_command`；
  4. Node（若绑定/指定）状态不是 `offline/disabled`；
  5. Agent `quota_state` 不是不可用状态。
- 执行结果（成功/失败/超时）写入 `wakes` 与事件日志；失败不自动重试。

## v0.1 相对 v0 的优化（保留）

1. **补齐正常验收路径**：`work accept` / `work reject`；验收人校验且不能自验；`handoff verify` 为等价路径并增加门槛。
2. **产物登记 ≠ 已核验**：`verification=registered/verified/rejected`；`artifact verify/list`；交接包与 status 标注核验状态。
3. **Agent 能力默认未知**：`capabilities=unknown`，验证后显式声明；`route` 提示未验证。
4. **配额感知路由**：`agent quota`；`route` 过滤不可用执行者；派单/唤醒拒绝不可用 Agent。
5. **接手入口**：`acc resume --work W [--format json] [--write DIR]`，约 1–2 KB；可写 `.acc/resume.md`。
6. **交接包三字段**：`entry_commit / next_action / verify_cmd`。
7. **结构化小步进度**：`attempt progress --done/--next/--blocked`。
8. **被动工作区快照**：`acc snapshot` 由协调层记录 git HEAD / dirty / diffstat。
9. **轻量迁移**：旧库自动补列/补表。

### 明确没做的（避免把协调成本变成执行成本）

- 不做完整事件溯源重放、不做全量 transcript 搬运。
- 不要求每个小步都调用 ACC；只保留与正常工程习惯重叠的里程碑记录。
- 不引入 Temporal/Restate 等运行时、不引入重型多角色框架；只借语义（见 `docs/RESEARCH_OPEN_SOURCE.md`）。
- v0.2 不做远程传输、设备配对、中继、E2E、MCP 壳；这些是 v0.3 的候选。

## 演示场景（demo.sh）

1. 登记三个免费套餐 Agent。
2. 创建工作项 W-1；WorkBuddy-1 开 External 会话 S-1、A-1（fence=1），小步进度 + 半成品产物 + `snapshot`。
3. 用户贴回额度提示 → `attempt fail --reason quota_exhausted` + `agent quota --state exhausted`。
4. `route` → `handoff prepare` → `resume --write`。
5. WorkBuddy-2 接手（A-2，fence=2）→ deliver → inbox → ack → 推进 → complete。
6. 栅栏演示：旧执行者迟到写入被拒绝。
7. 豆包 `artifact verify` + `work accept`；最终 `status` / `events`。
8. **v0.2**：登记 Sora Node、心跳、绑定 WorkBuddy-2、声明 `wake` 能力、配置本地唤醒命令。
9. 新建 W-2：先 `wake` 生成计划（不启动进程）→ `approval request` 由 doubao 代手机宿主请求唤醒 WorkBuddy-2 → `resume` 显示待审批。
10. 用户 `approval decide --by user` 批准（一次性）→ `wake --execute` 执行并输出结果；重复使用同一审批被拒绝（防重放）。
11. `status --work W-2`、`wake --list`、`events --work W-2` 查看审批/唤醒/事件。

## 哪些是真实的，哪些是模拟的

- **真实**：`acc.py` 全部逻辑与命令、豆包侧的所有读写、示例产物文件、v0.2 唤醒命令的本地子进程执行。
- **模拟**：WorkBuddy-1/2 的进度、产物、确认与失效信号由演示脚本以“用户代为登记”的方式写入；Node 心跳是手工命令，不是真实出站连接；演示里的“Sora”只是本地 SQLite 中的节点记录，唤醒命令在本机 Linux 执行。
- 因此 v0.2 证明的是：**状态机与安全约束可以按预期工作**；还不证明“已经能从手机远程控制 Sora”。

## 对应哪些决策

| 决策 | 在原型里的体现 |
|---|---|
| DEC-009 工作连续性中枢 | 只有工作项、尝试、交接、产物；没有任务拆解 |
| DEC-010 双重身份 | 协调面 = CLI/事件/交接/审批；Agent 面 = `SKILL.md` + `doubao` 以 skill 身份接入 |
| DEC-011 Managed / External | `sessions.managed_by`；External 会话的 route 明确不可同会话换模型 |
| DEC-014 Attempt / Handoff / Artifact / Effect | `fence` 防迟到写入；Handoff 四态；Artifact 区分 registered/verified；Intent 幂等键，`unknown` 不重试 |
| DEC-016 免费套餐基线 | 三 Agent 均 `plan=free`；`quota_exhausted` 为一等公民；route 含配额过滤与 `wait_for_reset`；零 API Key |
| DEC-017 单内核双入口 | `acc.py` 即内核 CLI；`SKILL.md` 是 Skill 入口；MCP 壳留待下一步 |
| DEC-018 协调净收益约束 | `resume` 精简入口、被动 `snapshot`、里程碑级 `--done/--next/--blocked`、不搬运 transcript、不引入重型引擎 |
| DEC-019 知情的接手方 + 盲额度的失效方 | 接手方主动 `resume` 拉取；失效方不负责临终交接；交接包由协调方从登记产物/快照拼装 |
| DEC-020 v0.2 Node / Approval / Wake | `nodes`、`approvals`、`wakes` 表与命令；动作指纹、角色/风险/过期约束、一次性审批、受控唤醒 |

## 设计细节：为什么用 `--fence` 而不是“最后写入获胜”

每个 Attempt 的 `fence` 等于它在该工作项里的序号。执行者每次写状态都要带 `--fence`，不匹配就被拒绝；Attempt 一旦 failed/delivered 也不再接受写入。这样旧进程（哪怕还活着）无法覆盖新接手者的状态——这是 ACC 在“多 Agent 接力”里最核心的防错手段。

## 局限与下一步

- **没有远程传输**：`node` 只是本地记录；v0.3 才接入 Sora Node 出站连接 / 中继 / 手机宿主入口（remote MCP/HTTPS）。
- **没有设备配对与 E2E**：当前依赖本机 SQLite 的访问权限；远程入口必须补 pairing token / 设备证书 / TLS，之后再考虑 E2E 与 HARP 式签名。
- **没有真实 Agent Adapter**：`wake_command` 是通用无头命令，尚未对接 Codex CLI / ACP / 豆包 CLI；`wake` 能力需要真实验证后才声明。
- **还没有 MCP 壳**：下一步用同一组命令包一个 stdio MCP Server，并评估远程 MCP 暴露（只暴露 `resume/status/approval/wake` 等少量工具）。
- **还没有自动失效信号**：免费套餐下 WorkBuddy 是 External，失效信号靠用户粘贴或宿主 Agent 按 `SKILL.md` 主动调用。
- **事件日志仍非完整事件溯源**：是“带事件日志的本地状态管理”，尚无全量重放重建投影。
- 数据库暂为单文件 SQLite，未做并发/迁移版本表。