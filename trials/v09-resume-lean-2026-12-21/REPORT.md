# v0.9 lean resume 复测报告（Token 成本优化）

日期：2026-12-21  
范围：ACC `resume` 默认 `lean` / 兼容 `full`，以及同一 `logslice` 任务上的真实 WorkBuddy AI Agent B 复测。

## 1. 结论

方案 2 生效：`acc resume` 默认输出精简交接入口 `lean`，`full` 保留原有完整字段。同一 `logslice` 基线、同一套独立验收脚本下，真实 WorkBuddy AI Agent B 初跑：

- **16 requests / 655,388 total tokens**，较 v0.9 ACC 分支 B 的 25 / 1,265,184 **减少 9 次请求（-36.0%）、609,796 tokens（-48.2%）**；仅比人工对照分支 B2（612,439）高 **7.0%**。
- **15 次工具调用，0 次 TaskCreate/TaskUpdate**（v0.9 B 为 39 次工具、其中 12 次任务清单调用）；未读工作目录外文件，未重写 `logslice/core.py`、`logslice/cli.py`。
- **首次有效修改 30.881s**（v0.9 B 49.875s，-38.1%；B2 77.394s，-60.1%）。
- 初跑单测 29 tests OK，但独立验收 22/23：唯一失败是试验验收脚本要求 README 标题精确为 `## Usage examples`，B 写了 `## Usage`（内容已有完整用法示例与实现状态）。这是试验验收措辞过严，不是 `lean` 交接丢信息；发一次很短的 follow-up 改标题后 **23/23**。
- 计入这次 follow-up：**18 requests / 757,810 total tokens**，仍比 v0.9 B 少 7 次请求（-28.0%）、507,374 tokens（-40.1%）。注意：本宿主一次极短 follow-up 也会重放约 10 万 token 的上下文（+102,422 tokens），所以把精确验收条件前置写入交接包/工作项仍然值得。

方案目标（requests ≤17、total_tokens ≤850k）在初跑与含 follow-up 两种口径下均达成。

## 2. 根因回顾

v0.9 对照定位：B 的 total_tokens 1,265,184 是人工 B2（612,439）的约 2.07 倍；每请求平均 prompt 大小几乎相同（49,972 vs 49,457），差异来自多出的 13 轮请求。B 多出的 21 次工具调用中 12 次是 TaskCreate/TaskUpdate，其余主要被 `.acc/resume.md` 中的操作方命令（`acc handoff ack` / `acc attempt complete` / `acc status`）和仓库外绝对路径诱导，去探索 ACC 项目与同级 `repo-manual`。

## 3. 实现改动

- `prototype/acc.py`
  - 新增 `_is_repo_relative_locator()`：只保留仓库内相对 locator，过滤 `/`、`~`、`:`、`..` 等仓库外/绝对路径。
  - 新增 `_lean_pending()`：生成不含操作方 `acc ...` 命令的接手提示。
  - `build_resume(conn, w, profile="lean")`：返回 `profile`；`lean` 仅保留仓库内相对路径产物，记录 `artifacts_omitted`，去掉 `handoff.self_reports`；`full` 保持旧字段与全部产物。
  - 新增 `_render_resume_md_lean()`：写入“接手执行约束”（直接修改工作目录内文件、不创建/更新任务清单、不读工作目录外、不查找/调用交接命令行工具、不重做已有模块、只运行验收命令），以及任务与当前状态、工作目录内产物、不要重复做/约束/已做决策/未知/建议下一步、开工与完成；不输出操作方命令与仓库外绝对路径。
  - `render_resume_md(d, profile="full")` 支持选择 `lean`/`full`；`cmd_resume` 使用 `args.profile`；`resume --profile {lean,full}` 默认 `lean`。
- `prototype/test_acc.py`
  - `TestResumeAndSnapshot.test_resume_compact_json_and_write` 默认改为检查 `lean`，并新增 `full` 兼容性断言。
- 回归：`prototype/test_acc.py` 全量 **33 tests OK / 1 skip（119.439s；skip 为需系统 openssl 的 v0.6 用例）**，日志见 `evidence/regression_v09_lean.txt`；随后整理 `render_resume_md` 的 `profile=None` 默认解析后，复跑 `TestResumeAndSnapshot` 2 tests OK（6.224s）。

本次 `logslice` 复测生成的 `.acc/resume.md`（lean）为 **1,881 字符 / 3,372 字节**（v0.9 完整 resume 约 3,861 字符）；不含任何 `acc handoff/attempt/status/approval/resume/route` 命令、不含 Windows 绝对路径、不含 `snapshot:` 提示。

## 4. 复测设置

- 真实对象：WorkBuddy AI 5.12.5（桌面 UI 自动化发送 prompt，读取其本地 `workbuddy.db` 与会话 JSONL；不是原生 Session API）。
- 新试验仓库：`C:\Users\<user>\acc-trials\v09-resume-lean-2026-12-21\repo`，从 `940c56f` 克隆并放入与 v0.9 相同的 A 中断态文件（`agent_a_partial_core.py`、`agent_a_partial_cli.py`、`agent_a_partial_test_core.py`）；基线 18 tests / 1 failure。
- 新试验库：`acc.db`（W-1、S-1/A-1 failed、H-1；B 登记为 S-2/A-2，最终 W-1 done、H-1 verified）。
- Agent B 会话：`redacted-session-09`（标题“继续完成 logslice 任务”）。
- 初始 prompt：168 字符，只给工作目录并要求先读 `.acc/resume.md`。
- 独立验收：`acceptance_check.py`（与 v0.9 相同 23 项），由操作方/核验方在仓库外独立运行，未把验收脚本放入 B 的工作目录。

## 5. 指标对照

| 指标 | v0.9 ACC B | v0.9 人工 B2 | lean B 初跑 | lean B 含 follow-up |
|---|---:|---:|---:|---:|
| requests | 25 | 12 | 16 | 18 |
| total tokens | 1,265,184 | 612,439 | 655,388 | 757,810 |
| prompt tokens | 1,249,311 | 593,485 | 646,124 | 748,223 |
| completion tokens | 15,873 | 18,954 | 9,264 | 9,587 |
| reasoning tokens | 9,975 | 13,892 | 5,938 | 6,184 |
| cached tokens | 1,138,176 | 536,064 | 607,168 | 707,648 |
| 工具调用总数 | 39 | 18 | 15 | 16 |
| TaskCreate/TaskUpdate | 12 | 0 | 0 | 0 |
| 首次有效修改 | 49.875s | 77.394s | 30.881s | 30.881s |
| 任务 Active 时长 | 135.3s | 107.9s | 68.885s | 78.248s（含 follow-up 9.363s；中间验收间隔不计） |
| 人工状态内容搬运 | 0 | 1 次 / 428 字符 | 0（168 字符路径指令） | 0（另有一次验收反馈 60 字符） |
| 重复实现 A 已完成单元 | 0 | 0 | 0（core/cli sha 与基线一致） | 0 |
| 单测 | 35 tests OK | 30 tests OK | 29 tests OK | 29 tests OK |
| 独立验收 | 23/23 | 23/23 | 22/23 → 标题修正后 23/23 | 23/23 |

工具分布：lean 初跑为 Read 8 / Bash 3 / Edit 2 / Glob 1 / Write 1；follow-up 增加 1 次 Edit。v0.9 B 为 Bash 15 / Read 8 / TaskUpdate 8 / TaskCreate 4 / Edit 2 / Write 1 / Grep 1。

B 的改动只有 `tests/test_core.py`（修 `test_naive_bounds_are_treated_as_utc` 期望）、新增 `tests/test_cli.py`、更新 `README.md`；`logslice/core.py`（4,640 字节）与 `logslice/cli.py`（2,522 字节）的 sha256 与复测起点一致。B 自己运行单测 29 tests OK；独立核验方复跑相同。

### 首次修改与时长口径

- 起点取桌面 UI 点击发送时间（与 v0.9 口径一致）；首次有效修改取 `tests/test_core.py` mtime。
- 初跑起点 `1797805595382`，首次修改 mtime `1797805626.263` → **30.881s**；初跑结束取当时会话 `updated_at=1797805664267` → **68.885s**。
- follow-up 起点 `1797805726106`，会话 `updated_at=1797805735469` → **9.363s**。两段之间的独立验收与人工判断时间未计入 Active 时长。
- Token 全部取 WorkBuddy 会话 JSONL 中 `providerData.rawUsage` 逐请求累加（与 v0.9 同口径）。

## 6. 独立验收与 follow-up 记录

1. 初跑单测 `python -m unittest discover -s tests -v`：**29 tests OK**。
2. 首次独立验收：**22/23**，唯一失败 `readme_has_usage_examples`，原因是验收脚本硬性检查字符串 `"## Usage examples" in readme`，而 B 写的是 `## Usage`，正文已包含完整过滤/时间窗口/summary/错误示例，且 `Implementation status` 已写实现完成；旧句子 `once implemented` 仍保留在规格清单中但语义为历史步骤说明。
3. 操作方向同一会话发送一次 60 字符 follow-up：“把 README.md 的二级标题 `## Usage` 改为 `## Usage examples`，其余内容不要改动，改完只回复 OK。”
4. 复跑独立验收：**23/23，exit 0**；复跑单测仍 29 tests OK。follow-up 成本：+2 requests、+102,422 tokens、+9.363s。

这暴露的是**试验验收规则与交接文本未完全对齐**：`## Usage examples` 是验收脚本的精确字面要求，不是 ACC `lean` 交接丢掉了某条必要信息（lean 仍保留“更新 README 用法示例”）。后续实际使用时，操作方应把机器可判定的精确验收条件写入 `work acceptance` / `next_action`，或在验收脚本中按语义判断（接受 `## Usage` 等合理标题）；若要求精确标题，应在交接包里明示。

## 7. 真实 / 模拟 / 未验证

- **真实**：ACC `acc.py` 的 lean/full resume 与 CLI 参数；WorkBuddy AI 5.12.5 桌面会话的真实发送、文件读写、单测与独立验收脚本执行；用量来自真实会话 JSONL；试验库事件与验收记录真实写入。
- **操作方式**：通过桌面 UI 自动化输入 prompt/点击发送（Bench 之外的通用桌面桥接），不是 WorkBuddy AI 原生 API；WorkBuddy AI 会话数据以本地 SQLite/JSONL 只读核对。
- **未验证**：其他宿主（豆包等）在 lean resume 下的真实 Token 复测；其他任务类型（非 `logslice`）的泛化；`full` profile 的真实端到端复测（仅单测覆盖兼容性）；原生 API 适配与长任务多轮交接成本。
- **局限**：单次真实样本，仍有宿主/模型波动；lean B 单测 29 个少于 v0.9 B 35 个与 B2 30 个（独立验收 23/23 通过，但测试覆盖数量不完全等同）；一次 follow-up 已计入上表，未隐藏其成本。

## 8. 证据索引

- `acc.db`：W-1 done、A-1 failed、A-2 delivered、H-1 verified、ART-1..13、事件 #37 `work.accepted`。
- `evidence/resume_lean.md`：写入新仓库的 lean 交接入口副本（1,881 字符）。
- `evidence/agent_b_usage.json`：B 初跑/follow-up 的请求、Token、工具、时间与文件 sha256。
- `evidence/comparison_v09_lean.json`：与 v0.9 B / B2 的对照与百分比差值。
- `evidence/retest_start_baseline.json`：A 中断态起点。
- `evidence/retest_final_tests.txt`、`evidence/retest_acceptance.json`：29 tests OK、23/23。
- `evidence/b_final_diff.patch`、`evidence/b_final_git_status.txt`：最终改动与状态。
- `evidence/retest_postprocess.log`、`evidence/setup_commands.log`：试验库登记与复测设置日志。
- `evidence/regression_v09_lean.txt`：ACC 全量回归测试输出（见根目录 DEC-031 记录）。