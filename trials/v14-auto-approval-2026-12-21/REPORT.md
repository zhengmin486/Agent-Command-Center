# ACC v0.14 观察层自动发起接管审批与并行开发验证（2026-12-21）

## 环境与数据边界

- 仓库：`Agent-Command-Center`，基于 v0.13（`9f8d02b`）。
- 真实试验库：复制 `trials/v12-auto-handoff-2026-12-21/acc.db` 到 `trials/v14-auto-approval-2026-12-21/acc.db`；复用真实副本中已有的 `draft` 交接包 `H-2`（`W-2`，`from_attempt=A-3`，`to_agent=acc-main`）。
- 复用试验库：复制 `trials/v13-takeover-2026-12-21/acc.db` 到 `trials/v14-auto-approval-2026-12-21/reuse-acc.db`（其中已有 v0.13 手工创建的 pending `AP-1`）。
- WorkBuddy 真实数据源（`C:\Users\<user>\.workbuddy\workbuddy.db` 与 `projects/`）只读打开，未写入；ACC 只写复制后的试验库。

## 真实只读扫描副本验证

执行（新 observer cursor，观察窗 168h）：

```powershell
$env:ACC_DB='trials\v14-auto-approval-2026-12-21\acc.db'
python prototype\acc.py observe workbuddy --once --auto-handoff --request-approval `
  --observer-id workbuddy-local:local-pc-v14 --since-hours 168 --format json
```

结果：

- 扫描 44 个真实会话（只读 10.58 MB），`errors=0`；`redacted-session-01` 为 `needs_takeover`，已有 draft 交接包 `H-2` 被识别为 `existing`，自动创建 pending 审批 `AP-1`（`action=takeover.execute`、`work_id=W-2`、`agent_id=acc-main`、`requested_by=workbuddy-local:local-pc-v14`、`fingerprint=b8cd1cc38e36b8bb`、`expires_at=2026-12-21T10:38:21Z`）。
- 顶层统计：`takeover_approvals_created=1`、`reused=0`、`skipped=0`；事件表恰有 1 条 `approval.requested` 与 1 条 `takeover.requested`。
- 未自动批准：`AP-1` 为 `pending`，`H-2` 仍为 `draft`，`W-2` 仍为 `blocked`，未新增 Attempt。
- 复用验证（`reuse-acc.db`，新 observer cursor）：`redacted-session-01...` 的 `H-2` 返回 `existing`，`approval.outcome=reused`、复用同一个 `AP-1`；顶层 `takeover_approvals_created=0`、`reused=1`、`skipped=0`，审批表仍只有 v0.13 原有的 1 条 pending 记录，无新审批事件。

## 自动化测试

- `python prototype/test_acc_observe.py`：13 tests OK（新增 4 个：自动创建 pending 且重复扫描复用不新增审批/事件、拒绝后跳过不重试、过期后标记 expired 且不重试、单独 `--request-approval` 报错退出且不建库）。
- `python prototype/test_acc_takeover.py`：9 tests OK（含 WorkBuddy AI 并行补充的 4 个边界测试）。
- `python prototype/test_acc.py`：33 tests OK / 1 skipped（v0.6 用例依赖本机环境时跳过，沿用既有基线）。

## ACC 并行开发交接（WorkBuddy AI）

- 独立并行数据库：`trials/v14-parallel-2026-12-21/acc.db`。
- `W-1`（WorkBuddy AI）：ACC v0.13 受控接管边界测试补充。`A-1`（acc-main）失败并将任务分派给 WorkBuddy AI → `H-1` draft/deliver → `A-2`（workbuddy-ai，fence 2）接手，仅修改 `prototype/test_acc_takeover.py` 新增四类边界测试，登记产物 `ART-1` 并完成；WorkBuddy AI 在回报中指出实现缺陷：`cmd_takeover_apply` 复用同目标 running Attempt 分支未给 `attempt_id` 赋值，触发 `UnboundLocalError`。主 Agent 修复 `prototype/acc_takeover.py` 后 `test_acc_takeover.py` 9 tests OK；`acc-verifier` 已核验 `ART-1` 并验收 `W-1 → done`。
- `W-2`（acc-main/主 Agent）：ACC v0.14 观察层自动发起接管审批，本报告与代码即交付内容。

## 已知边界

- 自动流程只创建 pending 审批，不代替用户批准，不交付交接包、不创建接手 Attempt、不唤醒外部 Agent；用户必须明确回复「批准」后由 `acc approval reply` 与 `acc takeover apply` 执行。
- 同一交接包内容（scope + payload 哈希）只自动请求一次：已有 pending/approved 复用，rejected/expired 跳过不自动重试；若交接包后续修改导致哈希失配，需要重新发起审批。
- 真实扫描首轮因新 observer cursor 按 168h 窗口读取了 44 个会话（含历史会话首次观察事件）；后续增量游标只读新增字节，不重复读取。