# v0.9 lean-minread 复测报告（验收前置 + 最小读取集）

日期：2026-12-21  
范围：ACC `work create --acceptance-check` / `handoff prepare --acceptance-check --file-to-read` / `resume` 输出验收细则与最小读取集，以及同一 `logslice` 任务基线上的真实 WorkBuddy AI Agent B 复测。

## 1. 结论

方案 1+2 同时生效：机器可判定的验收条件前置写入工作项与交接包，`lean resume` 输出验收细则、最小读取集，并明确禁止列目录/递归搜索/读取包入口与 smoke 测试/额外演示命令。同一 `logslice` 基线、同一套 23 项独立验收脚本下，真实 WorkBuddy AI Agent B 一次跑完：

- **8 requests / 358,633 total tokens，0 follow-up，独立验收首轮 23/23**。原目标约 11–12 requests、45–50 万 tokens，实际低于目标区间。
- 较 v0.9 ACC 分支 B（25 requests / 1,265,184 tokens）**减少 17 次请求（-68.0%）、906,551 tokens（-71.65%）**；较人工对照分支 B2（12 / 612,439）减少 4 次请求（-33.33%）、253,806 tokens（-41.44%）。
- 较上一轮 lean 初跑（16 / 655,388）减少 8 次请求（-50.0%）、296,755 tokens（-45.28%）；较上一轮 lean 含 follow-up 总计（18 / 757,810）减少 10 次请求（-55.56%）、399,177 tokens（-52.68%）。
- **9 次工具调用**：Read 4（`.acc/resume.md` + 最小读取集 3 个文件）、Bash 2（改动前基线/改动后验收，均为 `verify_cmd`）、Edit 2（`tests/test_core.py`、`README.md`）、Write 1（`tests/test_cli.py`）；无 Glob、无 `__init__.py`/`__main__.py`/smoke 读取、无 TaskCreate/TaskUpdate、无额外演示命令。
- **27 tests OK、独立验收首轮 23/23**；`logslice/core.py`、`logslice/cli.py` 的 sha256 与接手前一致且 mtime 未变；B 只改 `tests/test_core.py`、`README.md`、新增 `tests/test_cli.py`。
- **首次有效修改 61.139s**（v0.9 B 49.875s，+22.6%；B2 77.394s，-21.0%；lean 初跑 30.881s，+98.0%）；**总时长 92.167s**（v0.9 B 135.3s，-31.9%；B2 107.9s，-14.6%；lean 初跑 68.885s，+33.8%）。首次修改变慢的原因是 B 按新约束先在修改前跑了一次基线测试（耗时约 35–40s），但总轮次和总 Token 大幅下降。

## 2. 本轮改动

### 2.1 代码改动（复测前完成）

- `prototype/acc.py`
  - `work_items` 增加 `acceptance_checks TEXT` 列（写入 `SCHEMA`，`ensure_columns` 增加旧库迁移）。
  - `work create` 支持可重复 `--acceptance-check`：归一化空白、去重，存 JSON 列表并写入 `work.created` 日志。
  - `handoff prepare` 支持可重复 `--acceptance-check`（缺省继承工作项 checks，去重合并）与可重复 `--file-to-read`（只接受仓库内相对路径，拒绝绝对路径/盘符/`..`）；payload 新增顶层 `acceptance_checks`、`files_to_read`，`handoff.prepared` 日志记录数量。
  - `handoff` 渲染新增“验收细则（必须逐条满足）”“最小读取集”两节。
  - `build_resume`：`work` 加入 `acceptance_checks`（优先 handoff，缺失回退工作项列），`handoff` 加入 `files_to_read`。
  - `_render_resume_md_lean`：接手执行约束新增“不列目录/递归搜索；只读相关文件；不读 `__init__.py`/`__main__.py`/smoke/无关测试；除 `verify_cmd` 外不跑演示或额外验证命令；验收命令修改前后各运行一次”，并输出验收细则与条件式最小读取集。`full` profile 同样展示两节并保留旧字段兼容。
- `prototype/test_acc.py`
  - `make_work(..., checks=None)` 支持 `--acceptance-check`。
  - `TestResumeAndSnapshot.test_resume_compact_json_and_write` 扩充：继承工作项 checks + handoff 追加 checks、`files_to_read`、lean/full/show/write 均包含新节、绝对路径 `--file-to-read` 被拒绝。
- 回归：`prototype/test_acc.py` 全量 **33 tests OK / 1 skip（180.978s；skip 为需系统 openssl 的 v0.6 用例）**，日志见 `evidence/regression_v09_minread.txt`。

本轮生成的 `.acc/resume.md`（lean）为 **2,073 字符（LF 归一化）/ 3,894 字节（Windows CRLF）**，上一轮 lean 为 1,881 字符 / 3,372 字节（约 +10.2% 文本量）；新增验收细则与最小读取集带来的少量文本增量，换取了少 8 次请求、少 29.7 万 Token。已核对新 resume 不含 `acc handoff/attempt/status/approval/resume/route` 命令、不含 `C:\Users` 绝对路径、不含 `snapshot:`。

### 2.2 本轮复测设置

- 真实对象：WorkBuddy AI 5.12.5（桌面 UI 自动化发送 prompt，读取本地 `workbuddy.db` 与会话 JSONL；不是原生 Session API）。
- 新仓库：`C:\Users\<user>\acc-trials\v09-lean-minread-2026-12-21\repo`，从上一轮仓库克隆并 checkout 到基线 `940c56f`，覆盖为相同 A 中断态三文件；基线 `python -m unittest discover -s tests -v` 为 18 tests / 1 failure，与 v0.9、lean 轮一致。
- 新试验库：`trials/v09-lean-minread-2026-12-21/acc.db`（W-1、S-1/A-1 failed、H-1；B 登记为 S-2/A-2，最终 W-1 done、H-1 verified、ART-1..12）。
- W-1 写入 3 条机器可判定 `acceptance_checks`：
  1. `python -m unittest discover -s tests -v` 退出码 0 且全部测试通过；
  2. README.md 必须包含精确二级标题 `## Usage examples`（字面量），全文不得出现 `not implemented`；外部独立验收脚本 23/23 通过；
  3. `logslice/core.py` 与 `logslice/cli.py` 保持原内容不变（sha256 与接手前一致，不要改写）。
- H-1 写入 `files_to_read`：`README.md`、`logslice/cli.py`、`tests/test_core.py`；`verify_cmd` 为 `python -m unittest discover -s tests -v`；`next_action` 明确修复失败断言、补 CLI 测试、README 标题精确为 `## Usage examples`。
- Agent B 会话：`redacted-session-03`（标题“继续完成 logslice 任务”）。
- 初始 prompt：169 字符（工作目录路径使用正斜杠 `C:/Users/...`，比上一轮反斜杠写法多 1 字符），只给工作目录并要求先读 `.acc/resume.md`。
- 独立验收：`acceptance_check.py` 与 v0.9、lean 轮完全相同（23 项），放在仓库外由操作方独立运行。

## 3. 指标对照

| 指标 | v0.9 ACC B | v0.9 人工 B2 | lean B 初跑 | lean B 含 follow-up | lean-minread B |
|---|---:|---:|---:|---:|---:|
| requests | 25 | 12 | 16 | 18 | **8** |
| total tokens | 1,265,184 | 612,439 | 655,388 | 757,810 | **358,633** |
| prompt tokens | 1,249,311 | 593,485 | 646,124 | 748,223 | 343,793 |
| completion tokens | 15,873 | 18,954 | 9,264 | 9,587 | 14,840 |
| reasoning tokens | 9,975 | 13,892 | 5,938 | 6,184 | 11,883 |
| cached tokens | 1,138,176 | 536,064 | 607,168 | 707,648 | 291,008 |
| 平均 tokens / request | 50,607 | 51,037 | 40,962 | 42,101 | 44,829 |
| 工具调用总数 | 39 | 18 | 15 | 16 | **9** |
| TaskCreate/TaskUpdate | 12 | 0 | 0 | 0 | **0** |
| 首次有效修改 | 49.875s | 77.394s | 30.881s | 30.881s | 61.139s |
| 任务 Active 时长 | 135.3s | 107.9s | 68.885s | 78.248s（含 follow-up 9.363s） | 92.167s |
| 单测 | 35 tests OK | 30 tests OK | 29 tests OK | 29 tests OK | **27 tests OK** |
| 独立验收 | 23/23 | 23/23 | 22/23 → 标题修正后 23/23 | 23/23 | **23/23（首轮，无 follow-up）** |

工具分布：lean-minread 为 Read 4 / Bash 2 / Edit 2 / Write 1；B 的 Read 只包含 `.acc/resume.md` 与最小读取集三个文件（README、cli.py、test_core.py），无 Glob、无 `__init__.py`、无 `__main__.py`、无 `test_smoke.py`。Bash 两次都是 `verify_cmd`（修改前基线、修改后验收），没有额外演示命令。

### 3.1 请求与工具调用轨迹

| 请求步 | 主要动作 | prompt / completion / total tokens |
|---:|---|---:|
| 1 | Read `.acc/resume.md` | 32,525 / 58 / 32,583 |
| 2 | Read `README.md`、`logslice/cli.py`、`tests/test_core.py`，Bash 跑修改前基线 | 33,768 / 1,300 / 35,068 |
| 3 | 判定失败原因是测试期望漏了边界记录，准备只改测试 | 35,696 / 151 / 35,847 |
| 4 | Edit `tests/test_core.py` 修正断言 | 39,986 / 7,885 / 47,871 |
| 5 | Write `tests/test_cli.py` | 47,826 / 2,396 / 50,222 |
| 6 | Edit `README.md` 增加 `## Usage examples` 并移除 `not implemented` | 50,232 / 979 / 51,211 |
| 7 | Bash 跑修改后验收命令 | 51,249 / 385 / 51,634 |
| 8 | 汇总改动与测试结果（end_turn） | 52,511 / 1,686 / 54,197 |

B 的实际改动只有：`tests/test_core.py` 修正 `test_naive_bounds_are_treated_as_utc` 断言、新增 `tests/test_cli.py`、更新 `README.md`；`logslice/core.py`（4,640 字节）与 `logslice/cli.py`（2,522 字节）sha256 与接手前一致且 mtime 未变（见 `agent_b_usage.json`）。B 自己运行单测 27 tests OK；独立核验方复跑相同。

### 3.2 首次修改与时长口径

- 起点取桌面 UI 点击发送时间 `1797806536619`；首次有效修改取 `tests/test_core.py` mtime `1797806597758` → **61.139s**；结束取会话 `updated_at=1797806628786` → **92.167s**。
- 首次修改比 lean 初跑慢，是因为 B 在修改前先运行了基线测试，且第 2–3 步读取三个最小文件后先说明原因再编辑；但总请求数从 16 降到 8，总时长仍低于 v0.9 B 与 B2。
- Token 全部取 WorkBuddy 会话 JSONL 中 `providerData.rawUsage` 逐请求累加（与 v0.9、lean 轮同口径）。

## 4. 真实 / 模拟 / 未验证

- **真实**：ACC `--acceptance-check` / `--file-to-read` 写入与 `lean resume` 输出；WorkBuddy AI 5.12.5 桌面会话的真实发送、文件读取/编辑/写入、单测与独立验收；用量来自真实会话 JSONL；试验库事件与验收记录真实写入。
- **操作方式**：通过桌面 UI 自动化输入 prompt/点击发送（通用桌面桥接，不是 WorkBuddy 原生 API）；会话数据以本地 SQLite/JSONL 只读核对。
- **未验证**：其他宿主（豆包等）在该 resume 下的真实 Token 复测；其他任务类型泛化；`full` profile 的端到端真实复测（仅单测覆盖）；长任务多轮交接成本。
- **局限**：单次真实样本，仍有宿主/模型波动；B 本轮仅 27 个单测，少于 v0.9 B 35 个、B2 30 个、lean 初跑 29 个（独立验收 23/23 一致通过，但测试数量不完全等同）；本轮 prompt 使用正斜杠路径、169 字符，与上一轮 168 字符反斜杠路径有 1 字符差异，对 Token 影响可忽略；提前在交接包写明精确验收标题可能对结果有直接贡献，无法与“最小读取集”约束完全拆开归因。

## 5. 证据索引

- `acc.db`：W-1 done、A-1 failed、A-2 delivered、H-1 verified、ART-1..12、事件 `work.accepted`。
- `evidence/resume_lean.md`：写入新仓库的 lean 交接入口副本（2,073 字符 LF 归一化 / 3,894 字节 CRLF）。
- `evidence/agent_b_usage.json`：请求、Token、工具、时间、逐请求用量与文件 sha256。
- `evidence/comparison_v09_minread.json`：与 v0.9 B / B2 / lean 初跑 / lean 总计的对照与百分比差值。
- `evidence/retest_start_baseline.json`、`evidence/retest_start_tests.txt`：A 中断态起点（18 tests / 1 failure）。
- `evidence/retest_final_tests.txt`、`evidence/retest_acceptance.json`：27 tests OK、23/23。
- `evidence/b_final_diff.patch`、`evidence/b_final_git_status.txt`：最终改动与仓库状态。
- `evidence/retest_postprocess.log`、`evidence/setup_commands.log`：试验库登记与复测设置日志。
- `evidence/regression_v09_minread.txt`：ACC 全量回归测试输出（33 tests OK / 1 skip，180.978s；见 DEC-032 记录）。