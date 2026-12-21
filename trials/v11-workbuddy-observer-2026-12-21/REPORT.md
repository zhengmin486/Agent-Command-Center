# v0.11 WorkBuddy 本地只读观察层试验报告

> 交接包：W-1 / H-1；基线 commit `3b0c0ef`；实现日期 2026-12-21。
> 本轮交付：观察层实现、CLI、端到端测试、文档与决策记录。真实 WorkBuddy 只读扫描由 `acc-verifier` 按下方命令执行，本轮不自行验收、不调用 ACC 命令修改工作状态。

## 实现范围

- `prototype/acc_observe.py`（新建）：`workbuddy-local-v1` 只读适配器。
  - SQLite 以 `mode=ro` 打开 `~/.workbuddy/workbuddy.db`；`sessions` 候选按 `--since-hours` 首轮窗口 / `observer_cursors` 水位（5 分钟重叠）增量，`deleted_at` 非空跳过；`session_turn_interruptions` 表缺失时容错。
  - JSONL 路径由 `cwd` 编码推导（`D:/projects/demo` → `D-projects-demo`），找不到再回退 `*/<sid>.jsonl`；首轮只读尾部 `--max-tail-bytes`（默认 262144），后续按 `observer_file_cursors.offset` 读增量；文件截断重置，不完整末行留待下次。
  - 只解析 `timestamp/type/stopReason/role/status/providerData.error`，只写元数据、尾部状态与证据摘要，不复制对话正文。
  - 分类优先级：JSONL 尾部 `acp-terminal-state`（与最后事件相差 ≤3000ms）优先于 DB `status`；`end_turn` + assistant completed/error=false → `completed_normal`（高），`cancelled`/incomplete/error=true → `needs_takeover`（高），限流/超时/协议错误映射到 `AGENT_FAILURE_REASONS`；无尾部终止信号时按 DB `status` 分类，`working` 超时只标 `stale`，`active` 有中断记录 → `needs_takeover`。
  - 身份四元组 `product=WorkBuddy` / `host=local-pc` / `adapter=workbuddy-local-v1` / `data_source=<db path>`；ACC Session 按 `(agent_id, external_ref)` 复用或新建；显式拒绝 `.workbuddy-ai` 数据目录。
  - 事件写 `events` 并用 `dedupe_key` + `INSERT OR IGNORE` 幂等；`observer_scans` 记录扫描/文件/字节/事件/错误计数，`llm_calls` 恒为 0。
  - Attempt 联动仅限该 ACC Session 上已存在的 `running` Attempt：`completed_normal` → `delivered` + Work `in_review`；`needs_takeover` → `failed` + Work `blocked` + watch `detected`；`running/stale/idle/closed/unknown` 不动。不自动创建 Work/Attempt，不执行接管。
- `prototype/acc.py`（增量）：新增 `observe workbuddy/list/status` 命令入口与参数（`--home/--db/--projects-dir/--observer-id/--agent/--since-hours/--stale-seconds/--active-seconds/--max-sessions/--max-tail-bytes/--loop/--interval/--format`）；接手时已有的 v0.11 schema、列迁移与部分唯一索引保持不变，未回退。
- `prototype/test_acc_observe.py`（新建）：6 个标准库 unittest 端到端用例，使用临时 WorkBuddy fixture DB + JSONL。
- 文档：`README.md`、`prototype/README.md`、`docs/DECISIONS.md`（DEC-035）、`docs/ROADMAP.md`、`docs/ADAPTER_MATRIX.md` 已更新。

## 测试结果

| 命令 | 结果 |
| --- | --- |
| `python prototype/test_acc_observe.py` | **6 tests OK**（身份隔离与拒绝 WorkBuddy AI 目录、终止信号/stale 分类、增量游标零字节零重复事件、三种 Attempt 联动、list/status 与 `llm_calls=0`） |
| `python prototype/test_acc.py` | **33 tests OK / 1 skip**（skip 为未安装 Pillow 的桌面截图用例；既有 skip，允许） |

测试全部使用临时目录与 fixture，不写真实 WorkBuddy 数据，不调用模型，不产生外部 API 请求。

## 真实数据只读验证（交由 acc-verifier）

独立试验库路径：`trials/v11-workbuddy-observer-2026-12-21/acc.db`（已存在且含 v0.11 表结构，`observed_sessions=0`、`observer_scans=0`，本轮未写入观察数据）。按操作方指令未自行验收、未调用 ACC 命令；验证方执行：

```bash
ACC_DB=trials/v11-workbuddy-observer-2026-12-21/acc.db \
  python prototype/acc.py observe workbuddy --once --observer-id workbuddy-local:local-pc --since-hours 6 --format json
ACC_DB=trials/v11-workbuddy-observer-2026-12-21/acc.db \
  python prototype/acc.py observe workbuddy --once --observer-id workbuddy-local:local-pc --since-hours 6 --format json
```

预期：

- `redacted-session-10…` 分类 `completed_normal`（JSONL `stopReason=end_turn`、assistant `completed/error=false`）。
- `redacted-session-01…` 分类 `needs_takeover`（DB `status=working`，但 JSONL 尾部 `stopReason=cancelled`、assistant `incomplete/error=true`），`failure_reason=other`，`failure_detail` 含 `stopReason=cancelled`。
- 第二轮扫描 `bytes_read=0`、`files_read=0`、`events_emitted=0`（文件无新增时）；不修改 WorkBuddy 会话或自动化，不自动创建/挂钩 Work/Attempt。
- `observe status --observer-id workbuddy-local:local-pc --format json` 的 `totals.llm_calls=0`。

## 诚实边界

- 旧事件可能不在 JSONL 尾部；如需更早证据应按终止状态/哈希补读，不做全量重读。
- `automation_runs.thread_id` 不是 session id，不作为主信号。
- 真实会话 `redacted-session-10…` / `redacted-session-01…` 当前未绑定 ACC Work/Attempt，真实验证只观察，不自动挂钩或接管。
- 本观察层只读，不提供发消息/恢复/取消能力，不改变 `docs/ADAPTER_MATRIX.md` 中四层能力的 supported 判定。
