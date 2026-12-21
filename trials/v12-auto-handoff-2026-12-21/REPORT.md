# ACC v0.12 观察层自动接管提案真实验证（2026-12-21）

## 环境与数据边界

- 仓库：`Agent-Command-Center`，基于 v0.11 + `0cb55a8`。
- 真实 WorkBuddy 数据源：`C:\Users\<user>\.workbuddy\workbuddy.db` 与 `projects/`，只读扫描，未写入。
- 验证库：复制自 `trials/v11-workbuddy-observer-2026-12-21/acc.db` 到 `trials/v12-auto-handoff-2026-12-21/acc.db`，不污染原试验库。
- 在验证库中创建 `W-2`（ACC v0.12 观察层自动接管提案真实验证），并为真实会话 `redacted-session-01`（ACC `S-3`）启动 `A-3`（agent=`workbuddy`，fence=1）。
- 可用执行者候选：`acc-main`、`workbuddy-ai`（`workbuddy` 为失败 Agent 被排除）。

## 执行命令

```powershell
$env:ACC_DB='trials\v12-auto-handoff-2026-12-21\acc.db'
python prototype\acc.py work create --title 'ACC v0.12 观察层自动接管提案真实验证' --reviewer acc-verifier
python prototype\acc.py attempt start --work W-2 --session S-3
python prototype\acc.py observe workbuddy --once --observer-id workbuddy-local:local-pc --since-hours 6 --auto-handoff --format json > trials\v12-auto-handoff-2026-12-21\scan1.json
python prototype\acc.py observe workbuddy --once --observer-id workbuddy-local:local-pc --since-hours 6 --auto-handoff --format json > trials\v12-auto-handoff-2026-12-21\scan2.json
```

## 结果

第一轮扫描：

- 扫描 4 个会话、读取 3 个文件 / 786432 字节、错误 0、LLM 调用 0、生成 `takeover_handoffs=1`。
- 真实会话 `redacted-session-01` 分类为 `needs_takeover`（高置信度），联动 `A-3`：Attempt `failed`、Work `W-2` `blocked`。
- 自动选择候选 `acc-main`，写入 `H-2`（`work_id=W-2`、`from_attempt=A-3`、`to_agent=acc-main`、`status=draft`）。
- 写入事件 `takeover.handoff_prepared`（actor=`adapter_observation`，work=`W-2`，attempt=`A-3`）。
- `H-2` payload 的 `source`：`observer_id=workbuddy-local:local-pc`、`adapter=workbuddy-local-v1`、`external_session_id=redacted-session-01`、`confidence=high`、`failure_reason=other`、`failure_detail=workbuddy stopReason=cancelled; assistant_status=incomplete; error=true`。

第二轮扫描：

- 读取 0 文件 / 0 字节、事件 0、`takeover_handoffs=0`；仍只有 1 个 `takeover.handoff_prepared` 事件和 1 个 `H-2` 交接包，未重复创建。
- 未自动交付、未自动唤醒、未自动执行接管；Work `W-2` 保持 `blocked`。

## 自动化测试

- `python prototype\test_acc_observe.py`：9 tests OK（新增 3 个自动接管提案用例）。
- `python prototype\test_acc.py`：33 tests OK / 1 skipped（v0.2–v0.9 主回归）。
- `python -m py_compile prototype\acc.py prototype\acc_observe.py prototype\test_acc_observe.py`：通过。

## 已知边界

- 自动提案仅生成 `draft` 交接包；交付/唤醒/执行接管仍需显式操作或审批。
- 候选选择按 Agent id 确定性取第一个可用执行者，尚未接入实时能力矩阵打分。
- 真实扫描中首轮因新增真实会话读取了 3 个 JSONL 尾部（共 768KB）；第二轮为 0 字节、0 事件。