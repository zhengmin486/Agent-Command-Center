---
name: agent-command-center
description: 协调多个 Agent（例如豆包与两个 WorkBuddy 实例）的工作连续性与交接。当用户说“那件事到哪了 / 谁在做 / 进度如何”“WorkBuddy 免费额度用完了，换谁做”“把这个活交接给另一个 Agent”“登记一下这个工作”“这个会话挂了，帮我接手”时使用本技能，通过本地 `acc` CLI 读写状态。不要凭空编造状态。
---

# Agent Command Center（ACC v0）

ACC 是一个**确定性的本地协调内核**：零 LLM、零 API Key、本地 SQLite，事件日志是唯一真相源。
你（宿主 Agent）负责理解用户意图、调用下面的命令、把结果用人话讲清楚。

## 位置与数据库

- CLI：`python3 prototype/acc.py`（下文简写为 `acc`）
- 数据库：默认 `~/.acc/acc.db`；可用环境变量 `ACC_DB` 覆盖（演示用 `prototype/.demo/acc.db`）

## 铁律

1. **先查再答**：任何关于进度、状态、谁在做什么的回答，必须先运行 `acc status` / `acc events` / `acc handoff show`，不得凭记忆或猜测。
2. **区分来源**：`attempt progress` 记录的是“Agent 自述”，`artifact` 是“已登记事实”，交接包里的“ACC 推断”只是推断。引用时保留标签。
3. **不越级接管**：只有 `acc route` 给出路径、用户确认后，才 `handoff prepare → deliver`。不要自行假设某会话可以恢复。
4. **副作用先登记**：push、部署、发消息、下单这类动作，执行前 `acc intent record --idem-key ...`，执行后 `acc intent settle --outcome succeeded|failed|unknown`；`unknown` 时**不要自动重试**，提醒用户人工核对。
5. **不改写历史**：只追加事件，不直接改数据库，不删除记录。

## 命令速查

| 场景 | 命令 |
|---|---|
| 总览 / 单个工作项 | `acc status` / `acc status --work W-1` |
| 登记 Agent | `acc agent add --id <id> --name <名> --plan free --formats skill --role executor\|reviewer\|both` |
| 登记工作项（不拆解） | `acc work create --title "..." --goal "..." --acceptance "..." --reviewer doubao` |
| 登记会话（用户自开的 External） | `acc session register --agent <id> --title "..." --managed-by user` |
| 开始一次尝试（拿到 Attempt 与 fence） | `acc attempt start --work W-1 --session S-1` |
| 记录进度（自述） | `acc attempt progress --attempt A-1 --fence 1 --note "..."` |
| 登记产物（事实） | `acc attempt artifact --attempt A-1 --fence 1 --kind file --locator <路径> --desc "..."` |
| 登记显式失效（如额度耗尽） | `acc attempt fail --attempt A-1 --fence 1 --reason quota_exhausted --detail "原文提示"` |
| 路由建议 | `acc route --work W-1` |
| 生成交接包 | `acc handoff prepare --work W-1 --from-attempt A-1 --to-agent <接手者> [--next ..] [--unknown ..] [--do-not-redo ..]` |
| 查看交接包 | `acc handoff show --id H-1 --format md`（或 `--format json`） |
| 接手者收件箱 | `acc inbox --agent workbuddy-2` |
| 投递 / 确认 / 验收 | `acc handoff deliver --id H-1 --to-attempt A-2` → `acc handoff ack --id H-1 --attempt A-2 --fence 2 --note "我理解：…"` → `acc handoff verify --id H-1 --agent doubao --note "…"` |
| 完成尝试（自述） | `acc attempt complete --attempt A-2 --fence 2 --summary "..."` |
| 事件日志 | `acc events --work W-1` |

### 失效原因（`--reason`）

`quota_exhausted`（免费额度用完，最常见）· `rate_limited`（被限流）· `process_exit`（进程退出）· `session_closed`（会话被回收）· `protocol_error`（协议报错）· `other`

## 三个典型流程

### A. 用户说“WorkBuddy-1 额度用完了 / 它那边提示今日额度已用完”

1. `acc status --work <W>` 确认当前 Attempt 与 fence。
2. `acc attempt fail --attempt <A> --fence <f> --reason quota_exhausted --detail "<用户贴回的原文>"`
3. `acc route --work <W>` 把路径选项讲给用户，让用户选（换 Agent / 等重置 / 人工桥接）。
4. 若选换 Agent：`acc handoff prepare ... --to-agent <接手者>`，用 `acc handoff show --id <H> --format md` 取出 Markdown 交给用户粘贴，或投递给接手者。

### B. 你是接手者（如 WorkBuddy-2）

1. `acc inbox --agent <你>` → `acc handoff show --id <H> --format md`
2. 开自己的会话：`acc session register --agent <你> ...`，`acc attempt start --work <W> --session <S>`
3. `acc handoff ack --id <H> --attempt <A> --fence <f> --note "我理解：<一句话复述>"`
4. 只做“建议下一步”里的事；不重复“不要重复做”里的内容；新产物用 `acc attempt artifact` 登记。
5. `acc attempt complete --attempt <A> --fence <f> --summary "..."`，等待验收人 `acc handoff verify`。

### C. 你是验收人（豆包，`doubao`）

核对产物与验收标准 → `acc handoff verify --id <H> --agent doubao --note "核对结论"`；若不通过，记录差额并让接手者补（不要直接 verify）。

## 免费套餐下的约定（DEC-016）

- 所有 Agent 默认 `plan=free`；**不要建议用户开通付费/企业套餐**来“解决问题”，优先走换 Agent、等额度重置（`wait_for_reset`，豆包工作签到额度按日重置）或人工桥接。
- 本技能不调用任何模型 API，不产生额外 Token；你只做理解与表达，状态一律来自 `acc` 命令。