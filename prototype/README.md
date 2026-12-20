# ACC v0.1 原型——协调「豆包」与两个「WorkBuddy」

这是 ACC 的第一片纵向薄片，在 v0 基础上按评估报告与开源参考做了一轮**低开销优化**：**确定性、零 LLM、零 API Key、本地 SQLite、事件日志为真相源**。
第一个场景仍是：**豆包（验收/协调）+ WorkBuddy-1 + WorkBuddy-2 协作同一个工作项**，中途 WorkBuddy-1 免费额度耗尽，ACC 生成交接包，WorkBuddy-2 接手，豆包验收。

## 文件

| 文件 | 作用 |
|---|---|
| `acc.py` | 内核 + CLI（单文件，Python 3 标准库，无第三方依赖；自动迁移 v0 旧库） |
| `SKILL.md` | 给宿主 Agent（豆包 / WorkBuddy）读的技能说明：何时调用、调用哪条命令、铁律 |
| `demo.sh` | 一键演示（重建 `prototype/.demo/acc.db` 并跑完整场景） |
| `test_acc.py` | 端到端回归测试（标准库 unittest，10 个用例） |
| `examples/tool-schema-v0.5.json` | 演示里的“半成品产物”（WorkBuddy-1 留下的 6/8 个工具草稿） |
| `examples/tool-schema-draft.json` | 演示里的“最终产物”（WorkBuddy-2 补齐的 8 个工具草案） |
| `.demo/` | 演示数据库与生成的 `.acc/resume.md`（已 gitignore） |

## 快速开始

```bash
python3 prototype/test_acc.py                # 跑回归测试
bash prototype/demo.sh                       # 跑完整演示
export ACC_DB=prototype/.demo/acc.db         # 之后可以直接接着查
python3 prototype/acc.py status --work W-1
python3 prototype/acc.py resume --work W-1   # 接手方精简入口（约 1–2 KB）
python3 prototype/acc.py events --work W-1
```

## v0.1 相对 v0 的优化

对应评估报告指出的缺口与“降低协调成本”的讨论，优先做了**确定性、低运行期开销**的部分：

1. **补齐正常验收路径**：新增 `work accept` / `work reject`；`in_review → done/open`。验收人校验：必须是登记的 reviewer（或未指定时 role=reviewer/both），且不能自验。`handoff verify` 保留为等价路径，但现在强制要求接手 Attempt 已 `delivered`、工作项 `in_review`、验收人合格。
2. **产物登记 ≠ 已核验**：`artifacts` 增加 `verification`（registered / verified / rejected）、核验人与备注；新增 `artifact verify/list`；交接包与 `status` 明确标注「仅登记 / 已核验」。验收后会自动同步未验收交接包中的核验状态。
3. **Agent 能力默认未知**：`--capabilities` 默认 `unknown`；需在真实 Adapter 验证后用 `agent capabilities` 显式声明。`route` 会提示“能力未验证”。
4. **配额感知路由**：新增 `agent quota --state available|exhausted|wait_for_reset|disabled --reset-at`；`route` 过滤不可用执行者并说明重置时间；`handoff prepare` 与 `attempt start` 拒绝向不可用 Agent 派单。
5. **接手入口（渐进式上下文）**：新增 `acc resume --work W [--format json] [--write DIR]`，一条命令输出约 1–2 KB 的精简接手包；`--write` 写入 `<项目目录>/.acc/resume.md`，供只读仓库的 Agent（如 Cursor）直接读取；项目 `AGENTS.md` 可写一句指路。
6. **交接包三字段**：`handoff prepare` 支持 `--entry-commit / --next-action / --verify-cmd`，缺省自动取上一执行者最后的 `--next`；按“读一个文件 → 跑验收命令 → 开始改”设计。
7. **结构化小步进度**：`attempt progress` 支持 `--done / --next / --blocked`（`--note` 仍兼容），作为失效前的“写前日志”，不要求 Agent 知道自己的额度。
8. **被动工作区快照**：新增 `acc snapshot --work W --path DIR`，由协调层记录 git HEAD / dirty 文件 / diffstat 或目录文件统计并登记为 `snapshot` 产物——不要求执行方配合，也不消耗其额度。
9. **轻量迁移**：旧 v0 数据库自动补列，不报废已有试用库。

### 明确没做的（避免把协调成本变成执行成本）

- 不做完整事件溯源重放、不做全量 transcript 搬运——那是额度杀手。
- 不要求每个小步都调用 ACC；只保留与正常工程习惯重叠的里程碑记录，默认快照由协调层被动完成。
- 不引入 Temporal/Restate 等运行时、不引入重型多角色框架；只借语义（见 `docs/RESEARCH_OPEN_SOURCE.md`）。

## 演示场景（demo.sh）

1. 登记三个免费套餐 Agent（显式声明能力）。
2. 创建工作项 W-1（不拆解任务）。
3. WorkBuddy-1 开 External 会话 S-1、开始 A-1（fence=1），用 `--done/--next/--blocked` 记录小步进度，登记半成品产物；协调层运行 `snapshot` 被动快照。
4. 用户贴回额度提示 → `attempt fail --reason quota_exhausted` + `agent quota --state exhausted --reset-at ...`。
5. `acc route` 给出配额感知的 5 条路径并推荐换 Agent（workbuddy-2）。
6. `handoff prepare` 生成 H-1（含 `entry_commit / next_action / verify_cmd`，区分「已登记产物 / 自述 / 推断 / 未知 / 下一步 / 不要重复做」）；`acc resume --write` 生成 `.acc/resume.md`。
7. WorkBuddy-2 接手：S-2 → A-2（fence=2）→ deliver → inbox → ack。
8. WorkBuddy-2 推进、登记最终产物、`attempt complete`（自述完成，工作项 → in_review）。
9. 栅栏演示：旧执行者的迟到写入被拒绝两次（状态检查 + fence 校验）。
10. 豆包先用 `artifact verify` 核验最终产物，再 `work accept` 验收通过（交接包自动 verified）。
11. `status --work W-1` 看全景（产物带核验标签）；`events --work W-1` 看事件日志。

## 哪些是真实的，哪些是模拟的

- **真实**：`acc.py` 全部逻辑与命令、豆包侧的所有读写（本助手真实调用了 `acc status / artifact verify / work accept` 等）、示例产物文件。
- **模拟**：WorkBuddy-1 / WorkBuddy-2 的进度、产物、确认与失效信号，由演示脚本以“用户代为登记”的方式写入——这台 Linux 云主机没有安装 WorkBuddy / 豆包 CLI，也拿不到它们的程序化接口。
- 因此这不是“ACC 自动驱动了 WorkBuddy”，而是验证了：**精简接手包 + 栅栏 + 分类标注 + 配额路由 + 验收路径，能在三个 Agent 之间跑通，且不靠任何 LLM 调用**。

## 对应哪些决策

| 决策 | 在原型里的体现 |
|---|---|
| DEC-009 工作连续性中枢 | 只有工作项、尝试、交接、产物；没有任务拆解 |
| DEC-010 双重身份 | 协调面 = CLI/事件/交接；Agent 面 = `SKILL.md` + `doubao` 以 skill 身份接入 |
| DEC-011 Managed / External | `sessions.managed_by`；External 会话的 route 明确不可同会话换模型 |
| DEC-014 Attempt / Handoff / Artifact / Effect | `fence` 防迟到写入；Handoff 四态；Artifact 区分 registered/verified；Intent 幂等键，`unknown` 不重试 |
| DEC-016 免费套餐基线 | 三 Agent 均 `plan=free`；`quota_exhausted` 为一等公民；route 含配额过滤与 `wait_for_reset`；零 API Key |
| DEC-017 单内核双入口 | `acc.py` 即内核 CLI；`SKILL.md` 是 Skill 入口；MCP 壳留待下一步 |
| DEC-018 协调净收益约束 | `resume` 精简入口、被动 `snapshot`、里程碑级 `--done/--next/--blocked`、不搬运 transcript、不引入重型引擎 |
| DEC-019 知情的接手方 + 盲额度的失效方 | 接手方主动 `resume` 拉取；失效方不负责临终交接；交接包由协调方从登记产物/快照拼装 |

## 设计细节：为什么用 `--fence` 而不是“最后写入获胜”

每个 Attempt 的 `fence` 等于它在该工作项里的序号。执行者每次写状态都要带 `--fence`，不匹配就被拒绝；Attempt 一旦 failed/delivered 也不再接受写入。这样旧进程（哪怕还活着）无法覆盖新接手者的状态——这是 ACC 在“多 Agent 接力”里最核心的防错手段。

## 局限与下一步

- **还没有 MCP 壳**：下一步用同一组命令包一个 stdio MCP Server，接入豆包工作「自定义连接器」/ TRAE。
- **还没有自动失效信号**：免费套餐下 WorkBuddy 是 External，失效信号靠用户粘贴或宿主 Agent 按 `SKILL.md` 主动调用；Managed Adapter（Codex CLI）待接入。
- **快照不是备份**：`acc snapshot` 只记录 git HEAD / 脏文件清单 / 统计，不保存文件内容，也不自动执行；真正恢复仍依赖工作区本身或 git commit。
- **事件日志仍非完整事件溯源**：是“带事件日志的本地状态管理”，尚无全量重放重建投影。
- **工具 schema 草案**仍是演示产物（`examples/`），不是最终设计。
- 数据库暂为单文件 SQLite，未做并发/迁移版本表；`intents` 命令已提供但演示未用到。