# ACC v0.13 受控接管执行验证（2026-12-21）

## 环境与数据边界

- 仓库：`Agent-Command-Center`，基于 v0.12（`91d6e8b`）。
- 验证库：复制自 `trials/v12-auto-handoff-2026-12-21/acc.db` 到 `trials/v13-takeover-2026-12-21/acc.db`，不污染原试验库。
- 复用 v0.12 真实验证留下的 `draft` 交接包 `H-2`（`W-2`，`from_attempt=A-3`，`to_agent=acc-main`），`W-2` 当前 `blocked`。

## 真实数据副本验证（未代替用户批准）

执行：

```powershell
$env:ACC_DB='trials\v13-takeover-2026-12-21\acc.db'
python prototype\acc.py takeover request --handoff H-2 --risk medium --ttl-minutes 30 --note 'v0.12 观察层自动提案后的受控接管验证'
python prototype\acc.py takeover request --handoff H-2
python prototype\acc.py takeover apply --handoff H-2 --approval AP-1
python prototype\acc.py approval ask --id AP-1
```

结果：

- 第一次 `takeover request` 创建 `AP-1`：`action=takeover.execute`、`status=pending`、`agent_id=acc-main`、`work_id=W-2`、`risk=medium`、`fingerprint=9b2ae9415826221f`、`expires_at=2026-12-21T10:24:47Z`。
- payload 绑定：`handoff=H-2`、`from_attempt=A-3`、`to_agent=acc-main`、`handoff_payload_sha256=bb447898...59aa`。
- 第二次 `takeover request` 复用同一个 `AP-1`，审批表仍只有 1 条 pending。
- 未批准时 `takeover apply` 被拒绝（exit=1：「审批 AP-1 状态为 pending，需要 approved 才能执行接管」）；`H-2` 仍为 `draft`、`W-2` 仍为 `blocked`、未新增 Attempt。
- `approval ask` 输出给用户的【ACC 授权请求】（动作/作用域/参数哈希/风险/指纹/有效期）；当前等待用户明确回复「批准」或「拒绝」，未代替用户批准。

## 自动化端到端验证（含批准后执行）

- `python prototype/test_acc_takeover.py`：5 tests OK。覆盖：
  1. 未批准 apply 被拒；`approval ask` + 用户文字「批准」后 `takeover apply` 新建 `A-2`（workai，session S-2，fence 2），`W-1 → in_progress`、`H-1 → delivered`、审批一次性消费、`handoff ack` 成功；重复 apply 被拒。
  2. 拒绝审批不能 apply。
  3. 审批后修改交接包内容导致哈希失配，不能 apply。
  4. 目标 Agent 无 active Session 时拒绝且不消费审批。
  5. 目标 Agent quota=exhausted 时拒绝发起 request。
- `python prototype/test_acc_observe.py`：9 tests OK。
- `python prototype/test_acc.py`：33 tests OK / 1 skipped。

## 已知边界

- `takeover apply` 不执行 `wake_command`，不调用外部 Agent；唤醒仍需独立审批与 `acc wake --execute`。
- 自动从观察层生成 pending 接管审批尚未实现；当前流程是 `observe --auto-handoff` 产出 draft → `takeover request` 生成 pending 审批 → 用户批准 → `takeover apply`。
- 审批绑定交接包原始 JSON 文本哈希；若 artifact verify 等操作更新交接包内容，需要重新发起审批。