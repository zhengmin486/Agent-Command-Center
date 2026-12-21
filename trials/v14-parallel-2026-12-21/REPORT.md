# ACC 四方并行开发验证：主 Agent（豆包）+ WorkBuddy AI + TRAE CN + 千问（2026-12-21）

试验库：`trials/v14-parallel-2026-12-21/acc.db`（本地运行时数据库，未提交）。

## 一、并行任务与结果

| 工作项 | 执行方 | 内容 | 结果 |
|---|---|---|---|
| W-1 | WorkBuddy AI（A-2） | v0.13 受控接管边界测试补充（只改 `test_acc_takeover.py`） | 新增 4 个边界测试并发现 `takeover apply` 复用 running Attempt 分支缺少 `attempt_id` 赋值的真实缺陷；主 Agent 修复后 9 tests OK，已验收 done |
| W-2 | 主 Agent（A-3） | v0.14 观察层自动发起接管审批 | 实现并提交 `74fabb4`，13+9+33 测试通过，已验收 done |
| W-3 | TRAE CN（A-5） | v0.14 自动审批边界测试补充 | 新增 `prototype/test_acc_v14_auto_approval_edges.py`（只新增该文件），3 个边界测试全部通过，已验收 done |
| W-4 | 千问（A-7） | v0.14 自动审批→接管端到端测试 | 新增 `prototype/test_acc_v14_takeover_e2e.py`（只新增该文件），4 个端到端测试全部通过，已验收 done |

## 二、TRAE CN 接入方式（使用 ACC，不使用豆包授权请求工具）

1. 在并行 ACC 库登记 Node `sora`、Agent `trae`（TRAE CN，executor，节点 sora）、Session `S-4`，完成本机一次性 `executor enroll --node sora --confirm-pc`。
2. 主 Agent 在 W-3 创建 Attempt A-4 并以 `reason=other` 标记分派失败，准备交接包 `H-2`（目标 `trae`，fence 2，`entry_commit=74fabb4`），启动 TRAE 的 Attempt `A-5` 并投递 H-2。
3. 通过 ACC 创建任务级 `desktop.task` 审批 `AP-1`（scope `sora:desktop:trae`，允许 `desktop.screenshot/click/type_text/press_key`，上限 100 个动作，risk=high），用户在当前会话回复「批准」后由 `acc approval reply --id AP-1 --reply 批准` 记录为 `approved (by user, via chat)`。
4. 由 `acc executor serve --once` 执行 ACC 白名单动作（共 30 个动作 `EX-1..EX-30`，全程记录在 `executor_runs` 与 `events`）：Alt+Tab 切到 TRAE CN → 创建并信任本地项目 `Agent-Command-Center`（仓库路径）→ 向 TRAE Agent 会话发送 W-3 任务指令。
5. TRAE CN 在 ACC 仓库中执行 `resume/handoff ack`，新增 `prototype/test_acc_v14_auto_approval_edges.py`，登记产物 `ART-5` 并执行 `attempt complete --attempt A-5 --fence 2`；H-2 状态 `acknowledged`，A-5 `delivered`，W-3 进入 `in_review`。
6. 主 Agent 复核：`git diff --name-only` 为空（未修改既有文件），仅新增该测试文件；运行测试 3 tests OK。随后 `acc artifact verify --id ART-5 --by acc-verifier`、`acc work accept --work W-3 --agent acc-verifier`，W-3 `done`。
7. 任务完成后执行 `acc approval close --id AP-1 --reason ...`，关闭任务授权，无残留排队动作；`executor status` 显示生效中任务授权 0 条。

## 三、千问接入方式（第 4 个 Agent，使用 ACC 授权）

1. 在并行 ACC 库登记 Agent `qwen`（千问，executor，节点 sora）、Session `S-5`；创建 W-4，主 Agent 建 A-6 分派失败 → 交接包 `H-3`（目标 `qwen`，fence 2，`entry_commit=8257ff0`）→ 启动千问 Attempt `A-7` 并投递 H-3。
2. 创建任务级 `desktop.task` 审批 `AP-2`（scope `sora:desktop:qwen`，动作白名单 `desktop.screenshot/click/type_text/press_key`，max_actions=100，risk=high，指纹 `0b4208148f57b104`）。用户回复「批准」后以 `acc approval reply --id AP-2 --reply 批准` 记为 `approved (by user, via chat)`。
3. 由 ACC 本地执行器执行 `EX-31..EX-88` 共 58 个白名单动作：启动并选择本地项目 `Agent-Command-Center`、向千问会话发送 W-4 指令、根据失败反馈继续对话。未使用豆包授权弹窗或宿主桌面工具。
4. 千问桌面的本地 Write/Bash 工具存在集成缺陷：Write 传 `memory_target=""` 触发 enum 校验错误，传 `auto` 返回 `unsafe memory filename`，省略该参数会卡住；Bash 调用也卡住。因此改由千问在会话中生成完整测试代码、主 Agent 将其生成内容落盘并运行测试，再把失败结果反馈给千问。首版 4 个用例通过 2 个（2 个批准场景因硬编码 `S-2` 失败）；千问据此改为动态查询 workai session id 后，4 个用例全部通过。
5. 主 Agent 登记 `ART-6` 并由 `acc-verifier` 核验通过；`A-7` 标记 delivered，`handoff ack`，`W-4` 验收 `done`；执行 `acc approval close --id AP-2` 关闭任务授权，无残留排队动作。

## 四、TRAE 新增测试覆盖

`prototype/test_acc_v14_auto_approval_edges.py`（`python prototype/test_acc_v14_auto_approval_edges.py`，3 tests OK）：

1. 已有 `approved` 审批时重复扫描复用该审批，不新建审批、不产生新事件、不自动推进交接包/工作项。
2. 遇到非 `draft`（如 `delivered`）交接包时，自动请求降级为 `approval.outcome=skipped, reason=error`，且不中断整轮扫描，后续会话仍可正常生成交接包与审批。
3. 无候选执行者（`unassigned`）时不创建审批，也不产生 `takeover.requested` 事件。

## 五、千问新增测试覆盖

`prototype/test_acc_v14_takeover_e2e.py`（`python prototype/test_acc_v14_takeover_e2e.py`，4 tests OK）：

1. 观察层自动生成 draft 交接包与 pending `takeover.execute` 审批 → 用户文字批准 → `acc takeover apply` 成功：验证 Work 转 `in_progress`、Handoff `delivered`、接手 Attempt 新建、审批一次性消费，重复 apply 被拒。
2. 目标 Agent 在同一工作项已有 running Attempt 时，apply 复用该 Attempt 而不新建。
3. 自动创建审批被用户文字拒绝后，apply 被拒且 Work/交接包/Attempt 状态不变、审批不被消费。
4. 拒绝后再次扫描不自动重试审批，apply 仍被拒。

## 六、诚实边界

- TRAE 与千问的接入均为桌面 UI 驱动，不是稳定原生 API；每次桌面任务都由用户单独批准一次 `desktop.task`，动作由 ACC 本地执行器执行并审计，任务结束即关闭授权。
- 千问桌面工具的 Write/Bash 调用异常，本次测试代码由千问生成、主 Agent 负责落盘和代跑测试；未修改任何既有实现或测试文件，不宣称千问已具备无人值守本地写盘能力。
- TRAE、千问与 WorkBuddy AI 当前都是本地桌面宿主型执行 Agent，能力边界已在 ACC 中分别登记；不宣称它们支持无人值守自动接续。
- `test_acc_v14_auto_approval_edges.py` 与 `test_acc_v14_takeover_e2e.py` 均依赖 `test_acc_observe.py` 的 `ObserverTestCase` 夹具（只读导入，未改原文件）。