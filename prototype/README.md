# ACC v0 原型——协调「豆包」与两个「WorkBuddy」

这是 ACC 的第一片纵向薄片（V0.1 的最小可运行版）：**确定性、零 LLM、零 API Key、本地 SQLite、事件日志为真相源**。
它负责的第一个场景是：**豆包（验收/协调）+ WorkBuddy-1 + WorkBuddy-2 协作同一个工作项**，中途 WorkBuddy-1 免费额度耗尽，ACC 生成交接包交给 WorkBuddy-2 接手，最后豆包验收。

## 文件

| 文件 | 作用 |
|---|---|
| `acc.py` | 内核 + CLI（单文件，Python 3 标准库，无第三方依赖） |
| `SKILL.md` | 给宿主 Agent（豆包 / WorkBuddy）读的技能说明：何时调用、调用哪条命令、铁律 |
| `demo.sh` | 一键演示（重建 `prototype/.demo/acc.db` 并跑完整场景） |
| `examples/tool-schema-v0.5.json` | 演示里的“半成品产物”（WorkBuddy-1 留下的 6/8 个工具草稿） |
| `examples/tool-schema-draft.json` | 演示里的“最终产物”（WorkBuddy-2 补齐的 8 个工具草案） |
| `.demo/` | 演示数据库（已 gitignore） |

## 快速开始

```bash
bash prototype/demo.sh                       # 跑完整演示
export ACC_DB=prototype/.demo/acc.db         # 之后可以直接接着查
python3 prototype/acc.py status --work W-1
python3 prototype/acc.py events --work W-1
```

## 演示场景（demo.sh 的 12 步）

1. 登记三个 Agent：`doubao`（豆包，reviewer，skill 接入）、`workbuddy-1`、`workbuddy-2`（executor，免费套餐，External 会话 / 人工桥接）。
2. 创建工作项 `W-1 起草 ACC V0.1 工具 schema 草案`（不拆解任务）。
3. WorkBuddy-1 开桌面会话：`S-1` → `attempt start` 得 `A-1 / fence=1`；登记进度（自述）与半成品产物（事实）。
4. 用户把 WorkBuddy-1 的“今日免费额度已用完”提示贴回来 → `attempt fail --reason quota_exhausted`（显式信号）。
5. `acc route` 给出 5 条路径：同会话换模型 / 同 Agent 新会话 / 换 Agent（`workbuddy-2`）/ `wait_for_reset` / 人工桥接。
6. `acc handoff prepare --to-agent workbuddy-2` 生成 `H-1`：区分「已验证事实 / 自述 / ACC 推断 / 未知 / 下一步 / 不要重复做」。
7. WorkBuddy-2 开新会话 `S-2` → `attempt start` 得 `A-2 / fence=2`；`deliver` → `inbox` → `ack`（复述“我理解要做什么”）。
8. WorkBuddy-2 推进、登记最终产物、`attempt complete`（自述完成，工作项 → in_review）。
9. 栅栏演示：旧执行者（A-1 / 旧 fence）的迟到写入被拒绝两次（状态检查 + fence 校验）。
10. 豆包（本助手真实执行的命令）`acc handoff verify --agent doubao` → 工作项 `done`。
11. `acc status --work W-1` 看全景；`acc events --work W-1` 看 20 条事件日志。

## 哪些是真实的，哪些是模拟的

- **真实**：`acc.py` 全部逻辑与命令、豆包侧的所有读写（本助手在终端里真的调用了 `acc status / handoff verify` 等）、示例产物文件。
- **模拟**：WorkBuddy-1 / WorkBuddy-2 的进度、产物、确认与失效信号，均由演示脚本以“用户代为登记”的方式写入——因为这台 Linux 云主机没有安装 WorkBuddy / 豆包 CLI，也拿不到它们的程序化接口（免费套餐下它们本就是 External Session，设计上就走人工桥接或 Skill 推送）。
- 因此这不是“ACC 自动驱动了 WorkBuddy”，而是验证了：**交接包 + 栅栏 + 分类标注的流程，能在三个 Agent 之间跑通，且不靠任何 LLM 调用**。

## 对应哪些决策

| 决策 | 在原型里的体现 |
|---|---|
| DEC-009 工作连续性中枢 | 只有工作项、尝试、交接、产物；没有任务拆解 |
| DEC-010 双重身份 | 协调面 = CLI/事件/交接；Agent 面 = `SKILL.md` + `doubao` 以 skill 身份接入 |
| DEC-011 Managed / External | `sessions.managed_by`（本演示三个会话都是 user / External，所以走人工桥接） |
| DEC-014 Attempt / Handoff / Artifact / Effect | `attempts.fence` 防迟到写入；`handoffs` 四态；`artifacts`；`intents`（幂等键，`unknown` 不重试） |
| DEC-016 免费套餐基线 | 三个 Agent 均 `plan=free`；失效原因以 `quota_exhausted` 为一等公民；路由含 `wait_for_reset`；零 API Key |
| DEC-017 单内核双入口 | `acc.py` 即内核 CLI；`SKILL.md` 是 Skill 入口；MCP 壳（同一组命令包装为 MCP tools）留待下一步 |

## 设计上的一个细节：为什么用 `--fence` 而不是“最后写入获胜”

每个 Attempt 的 `fence` 等于它在该工作项里的序号。执行者每次写状态都要带 `--fence`，不匹配就被拒绝；Attempt 一旦 failed/delivered 也不再接受写入。这样旧进程（哪怕还活着）无法覆盖新接手者的状态——这是 ACC 在“多 Agent 接力”里最核心的防错手段。

## 局限与下一步

- **还没有 MCP 壳**：下一步可用同一组命令包一个 stdio MCP Server，接入豆包工作「自定义连接器」/ TRAE。
- **还没有自动信号**：免费套餐下 WorkBuddy 是 External，失效信号靠用户粘贴或宿主 Agent 按 `SKILL.md` 主动调用 `acc attempt fail` 推送。
- **没有真正驱动外部 CLI**：等验证 Codex CLI（Free）/ 豆包 CLI 的可用性后，再给 Managed Session 加 ACP / CLI Adapter。
- **工具 schema 草案**仍是演示产物（`examples/`），不是最终设计。
- 数据库暂为单文件 SQLite，未做并发/迁移；`intents` 命令已提供但演示未用到。