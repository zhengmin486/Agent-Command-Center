# ACC 三方并行开发验证：主 Agent（豆包）+ WorkBuddy AI + TRAE CN（2026-12-21）

试验库：`trials/v14-parallel-2026-12-21/acc.db`（本地运行时数据库，未提交）。

## 一、并行任务与结果

| 工作项 | 执行方 | 内容 | 结果 |
|---|---|---|---|
| W-1 | WorkBuddy AI（A-2） | v0.13 受控接管边界测试补充（只改 `test_acc_takeover.py`） | 新增 4 个边界测试并发现 `takeover apply` 复用 running Attempt 分支缺少 `attempt_id` 赋值的真实缺陷；主 Agent 修复后 9 tests OK，已验收 done |
| W-2 | 主 Agent（A-3） | v0.14 观察层自动发起接管审批 | 实现并提交 `74fabb4`，13+9+33 测试通过，已验收 done |
| W-3 | TRAE CN（A-5） | v0.14 自动审批边界测试补充 | 新增 `prototype/test_acc_v14_auto_approval_edges.py`（只新增该文件），3 个边界测试全部通过，已验收 done |

## 二、TRAE CN 接入方式（使用 ACC，不使用豆包授权请求工具）

1. 在并行 ACC 库登记 Node `sora`、Agent `trae`（TRAE CN，executor，节点 sora）、Session `S-4`，完成本机一次性 `executor enroll --node sora --confirm-pc`。
2. 主 Agent 在 W-3 创建 Attempt A-4 并以 `reason=other` 标记分派失败，准备交接包 `H-2`（目标 `trae`，fence 2，`entry_commit=74fabb4`），启动 TRAE 的 Attempt `A-5` 并投递 H-2。
3. 通过 ACC 创建任务级 `desktop.task` 审批 `AP-1`（scope `sora:desktop:trae`，允许 `desktop.screenshot/click/type_text/press_key`，上限 100 个动作，risk=high），用户在当前会话回复「批准」后由 `acc approval reply --id AP-1 --reply 批准` 记录为 `approved (by user, via chat)`。
4. 由 `acc executor serve --once` 执行 ACC 白名单动作（共 30 个动作 `EX-1..EX-30`，全程记录在 `executor_runs` 与 `events`）：Alt+Tab 切到 TRAE CN → 创建并信任本地项目 `Agent-Command-Center`（仓库路径）→ 向 TRAE Agent 会话发送 W-3 任务指令。
5. TRAE CN 在 ACC 仓库中执行 `resume/handoff ack`，新增 `prototype/test_acc_v14_auto_approval_edges.py`，登记产物 `ART-5` 并执行 `attempt complete --attempt A-5 --fence 2`；H-2 状态 `acknowledged`，A-5 `delivered`，W-3 进入 `in_review`。
6. 主 Agent 复核：`git diff --name-only` 为空（未修改既有文件），仅新增该测试文件；运行测试 3 tests OK。随后 `acc artifact verify --id ART-5 --by acc-verifier`、`acc work accept --work W-3 --agent acc-verifier`，W-3 `done`。
7. 任务完成后执行 `acc approval close --id AP-1 --reason ...`，关闭任务授权，无残留排队动作；`executor status` 显示生效中任务授权 0 条。

## 三、TRAE 新增测试覆盖

`prototype/test_acc_v14_auto_approval_edges.py`（`python prototype/test_acc_v14_auto_approval_edges.py`，3 tests OK）：

1. 已有 `approved` 审批时重复扫描复用该审批，不新建审批、不产生新事件、不自动推进交接包/工作项。
2. 遇到非 `draft`（如 `delivered`）交接包时，自动请求降级为 `approval.outcome=skipped, reason=error`，且不中断整轮扫描，后续会话仍可正常生成交接包与审批。
3. 无候选执行者（`unassigned`）时不创建审批，也不产生 `takeover.requested` 事件。

## 四、诚实边界

- TRAE 的接入是桌面 UI 驱动，不是稳定原生 API；本次会话中由用户批准一次 `desktop.task`，任务内动作由 ACC 本地执行器执行并审计。
- TRAE 与 WorkBuddy AI 当前都是本地桌面宿主型执行 Agent，能力边界已在 ACC 中分别登记；不宣称它们支持无人值守自动接续。
- `test_acc_v14_auto_approval_edges.py` 依赖 `test_acc_observe.py` 的 `ObserverTestCase` 夹具（只读导入，未改原文件）。