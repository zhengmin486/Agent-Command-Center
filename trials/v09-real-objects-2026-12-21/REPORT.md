# ACC v0.9 真实对象验证与交接试验报告

- 日期：2026-12-21（Asia/Shanghai）
- 环境：SORA Windows 本机（WorkBuddy AI 5.12.5、豆包桌面版、Python 标准库运行环境）
- 项目：`Agent-Command-Center`（v0.9 真实对象验证版）
- 试验目录：`trials/v09-real-objects-2026-12-21/`
- 试验库：`trials/v09-real-objects-2026-12-21/acc.db`
- 原则：真实操作与受控模拟严格区分；`supported` 必须有真实证据；**不把桌面 UI 自动化桥接包装成稳定原生 API 或“任意商业 Agent 自动接续”**。

## 0. 结论摘要

1. **第一批真实对象选定并验证**：豆包（Windows 桌面版）与 WorkBuddy AI 5.12.5 的 `agent_integration` 七项能力（发现、会话列举、读取、发送、恢复、取消、结果读取）全部拿到真实证据并写入试验 DB；`session_control` 五项（启动、恢复、取消、读状态、发消息）也按实测声明 supported（豆包 `read_status` 仅通过 UI 停止按钮/文本稳定观察）。
2. **接口性质必须看清**：WorkBuddy AI 的会话元数据/内容可从本地 SQLite + JSONL 只读（含 Token 用量），但发送/取消/恢复走桌面 UI 自动化；豆包全部走桌面 UI/AX，UI/AX 不暴露 Token 用量。WorkBuddy AI 的 `codebuddy` CLI 独立运行返回 `Authentication required`（未绕过），本地端口 18489/39141/61538 探测不是会话控制 API。两者均**没有取得可直接控制既有会话的公开原生 API**。
3. **真实开发交接试验成功闭环**：真实任务 `logslice` 由 WorkBuddy AI 会话中的 Agent A 完成部分实现后，被 UI「停止」按钮中断；ACC 保存 A 的产物/快照与失败尝试，生成交接包 H-1 并渲染 `.acc/resume.md`；Agent B（WorkBuddy AI 新会话 `workbuddy-ai-b`）读取 resume 后继续完成，未重写 A 已完成模块；最终 35 tests OK、独立验收脚本 23/23。人工对照分支 B2 同样 23/23、30 tests OK。
4. **对照结论（有收益也有代价）**：ACC 分支人工状态内容搬运 **0 次**（仅 164 字符路径指令），对比人工分支 **1 次**（428 字符、3 段状态搬运）；首次有效修改 **49.875s vs 77.394s（快 27.519s，约 -35.6%）**；重复实现 A 已完成单元 **均为 0**。但 ACC 分支总时长 135.3s vs 107.9s、total token **1,265,184 vs 612,439（约 2.07 倍）**、requests 25 vs 12、tool calls 39 vs 18；主要额外开销来自 Agent B 建立/更新任务清单（12 次）、检查 ACC 项目/同级 `repo-manual` 目录，以及 `.acc/resume.md` 末尾出现 ACC 命令提示引发探索。
5. **v0.9 已同步**：代码版本信息/API 帮助/矩阵/度量/连续性报告/核心与 Node 版本均升至 0.9，回归测试 33 tests OK / 1 skip（123.5s，skip 为需系统 openssl 的 v0.6 用例）；文档（README、prototype/README、SKILL、ADAPTER_MATRIX、DECISIONS DEC-030、ROADMAP、deploy/README）已更新。本轮无新增 CLI 功能，主要是真实验证、证据归档、能力声明与版本/文档同步。

---

## 1. 做了什么 / 为什么

### 1.1 为什么做真实对象验证

v0.7/v0.8 的能力矩阵中，豆包与 WorkBuddy AI 的能力仍是 `unknown`，handoff 闭环只在受控脚本 `acc_worker.py` 上跑通。用户要求：
- 选豆包与 WorkBuddy AI 作为第一批真实对象，逐项验证 Session 发现、读取、发送消息、恢复、取消的实际接口能力；
- 选一个真实开发任务，让 Agent A 完成部分工作后中断，由 ACC 保存状态、Agent B 读取并继续；
- 独立验收并与人工交接对照，记录人工搬运次数、首次有效修改耗时、重复劳动和 Token 成本。

### 1.2 真实接口调研结论

| 对象 | 本地只读接口 | 会话操作接口 | 不可用/未绕过路径 |
| --- | --- | --- | --- |
| WorkBuddy AI 5.12.5 | SQLite `C:/Users/<user>/.workbuddy-ai/workbuddy.db` 的 `sessions` 表；JSONL `C:/Users/<user>/.workbuddy-ai/projects/<编码cwd>/<sessionId>.jsonl`（含 `message/reasoning/function_call/providerData.rawUsage`） | 桌面 UI 自动化（GCU：AX 树 + 必要坐标点击）：新建任务/发送、停止、点开既有会话继续 | `codebuddy` CLI 独立进程认证失败；本机 18489/39141/61538 端口不是会话 API；未实现会话方法的 `wbipc` 未使用 |
| 豆包 Windows 桌面版 | 无可用本地会话数据库/CLI | 桌面 UI/AX（Chromium accessibility tree）：`chrome://doubao-chat/chat/<conversationId>`，侧栏 `conversation_<id>` 链接枚举与切换；发送/停止靠 AX/坐标 | 未发现本地会话 API；AX 不提供 Token 用量；停止按钮 AX 无名称，使用归一化坐标点击 |

---

## 2. 真实对象能力验证结果

证据文件：`evidence/capabilities_workbuddy_ai.json`、`evidence/capabilities_doubao.json`、`evidence/matrix_v09.json`。逐项声明写入 `acc.db`（`adapter_capabilities` + `adapter.capability_declared` 事件），矩阵可用 `ACC_DB=trials/v09-real-objects-2026-12-21/acc.db python prototype/acc.py adapter matrix` 复核。

| 能力 | WorkBuddy AI 5.12.5 | 豆包 | 实测摘要 |
| --- | --- | --- | --- |
| Session 发现 `discover` | supported | supported | WorkBuddy：运行中 `WorkBuddyAI-app.exe` + 配置目录；豆包：`Doubao.ChatApp` 窗口与 AX 侧栏 |
| 会话列举 `session.list` | supported（SQLite `sessions`） | supported（AX 侧栏链接枚举） | WorkBuddy 列出 A/B/B2/验证会话及 `working/active` 状态；豆包列出主对话、测试会话等 |
| 读取 `session.read` | supported（JSONL） | supported（AX 文本） | WorkBuddy 解析 user/assistant/reasoning/function_call/rawUsage；豆包读取消息与回复 |
| 发送消息 `session.send` | supported（桌面 UI 新建任务） | supported（桌面 UI `Ctrl+Shift+K` 新建对话） | WorkBuddy 创建真实会话 `redacted-session-04`，回复 `OK`；豆包创建真实会话 `redacted-conversation-3`（标题 `ACC接口验证001`），回复 `OK` |
| 恢复 `session.resume` | supported（点开同一会话追加消息） | supported（点回同一会话追加消息） | WorkBuddy 在 `redacted-session-04-...` 发送 `ACC 接口验证 005`，回复 `RESUMED`，同一 session id/JSONL 增至 20,269 字节；豆包切走再切回 `conversation_redacted-conversation-3`，发送 002 回复 `RESUMED`，URL/ID 不变 |
| 取消 `session.cancel` | supported（UI「停止」） | supported（蓝色停止按钮） | WorkBuddy Agent A 运行中点停止（epoch_ms `1797803928410`），JSONL 末条 assistant 为 `Interrupted by user`；豆包 3000 字/20 段长文请求生成到第 5 段时点击停止（`1797804472200` 发送、`1797804492699` 停止），2 秒后及约 3 分钟后 AX 文本仍停留「标题 + 一至五」5 段，停止图标消失 |
| 结果读取 `result.read` | supported（最终回复 + `providerData.rawUsage`） | supported（最终/部分回复文本；**无 Token 用量**） | WorkBuddy 有逐请求 token 统计；豆包只能读文本 |

补充声明：
- `session_control`: WorkBuddy AI（`workbuddy-ai`、同产品辅助 profile `workbuddy-ai-b`）与豆包的 `start / resume / cancel / read_status / send_message` 均声明 supported；豆包 `read_status` 是通过停止按钮存在/消失与文本稳定判断，不是结构化状态字段。
- `handoff`: WorkBuddy AI `receive / continue` = supported（基于真实 `logslice` 试验）；`verify_handoff` = unknown（独立验收由 `acc-verifier` 脚本执行）；豆包 `receive / continue / verify_handoff` = unknown（未对豆包做真实 handoff 接续）。
- 共 40 条真实证据声明（`workbuddy-ai` 14 条、`workbuddy-ai-b` 14 条、`doubao` 12 条）。

---

## 3. 真实开发任务 `logslice` 交接试验

### 3.1 任务与骨架

- 仓库：`C:/Users/<user>/acc-trials/v09-handoff-2026-12-21/repo`，初始提交 `940c56f chore: initial logslice skeleton`；`logslice/core.py`、`cli.py` 抛 `NotImplementedError`，`tests/test_smoke.py` 1 个测试通过。
- 需求（README）：无第三方依赖的 NDJSON 日志过滤/汇总 CLI；严格校验 malformed/non-object/缺字段/非法 ts/level/非字符串 message，退出码 2 且 stderr 带 1-based 行号、stdout 为空；支持 `--level`（大小写不敏感）、`--since/--until`（闭区间、UTC 归一化、naive 按 UTC）、`--contains`（大小写敏感）；`--summary` 输出四键 JSON（`DEBUG/INFO/WARN/ERROR` 与 `total`）；非 summary 输出 compact canonical JSON；补单元测试并更新 README 用法示例。

### 3.2 Agent A 部分完成与中断

- 真实会话：WorkBuddy AI `redacted-session-05`（标题「实现 logslice 需求并补测试」）。
- A 读了 README/代码/测试，调用 TaskCreate/TaskUpdate/Write，实现 `logslice/core.py`（4,640 字节）、`cli.py`（2,522 字节）并写 `tests/test_core.py`（6,094 字节）。
- 运行 100.2s 时由 UI「停止」按钮中断（发送 epoch_ms `1797803828210`，停止 `1797803928410`）；JSONL 末条 assistant = `Interrupted by user`，session 回到 active。
- 中断时测试：`python -m unittest discover -s tests -v` 共 18 tests，1 failure：`tests/test_core.py::FilterTests::test_naive_bounds_are_treated_as_utc`。根因：测试期望写错（inclusive 上界下 `18:00+08:00` 与 `10:00Z` 同刻应包含，实际实现返回 3 条而测试期望 2 条）。

### 3.3 ACC 保存状态与交接

- 试验 DB 登记 Agent：`workbuddy-ai`、`workbuddy-ai-b`（WorkBuddy AI 新会话独立 profile，因为 ACC 拒绝 handoff 接手 Agent 与失效 Agent 相同）、`doubao`、`acc-verifier`。
- 工作项 `W-1`，会话 `S-1`（ref=A 会话），尝试 `A-1`（fence=1）；登记 A 的产物 ART-1..5（core/cli/test_core/diff/失败测试日志）与快照 ART-6。
- `attempt fail --reason other --detail "用户点击 WorkBuddy AI 停止按钮中断..."`，W-1 → blocked；`acc route --work W-1` 建议同 Agent 新会话或人工桥接。
- `acc handoff prepare` 生成 `H-1`（目标 `workbuddy-ai-b`、fence=2、entry_commit `940c56f`、next/do-not-redo/constraint/unknown/verify-cmd/snapshot）；`acc resume --work W-1 --write repo` 写入 `repo/.acc/resume.md`（3,861 字符）。
- `ACC continuity report --work W-1`: failure→handoff prepare 24.0s，failure→resume 52.0s，handoff delivery 28.0s，total failure→accept 238.0s（数据库 UTC 时间差，包含操作方交互/登记耗时）。

### 3.4 Agent B（ACC 分支）执行与独立验收

- 真实会话：WorkBuddy AI `redacted-session-06`（标题「继续完成 logslice 交接任务」）。固定短指令 **164 字符**：只给工作目录并让其读取 `.acc/resume.md` 继续，不粘贴状态内容；ACC 登记 `S-2`、`A-2`（fence=2），`handoff deliver`、`handoff ack`。
- B 的工作：
  - `tests/test_core.py` 6,094 → 6,199 字节（修正 inclusive 边界测试期望 + 注释）；
  - 新建 `tests/test_cli.py` 6,517 字节（17 个 CLI 用例）；
  - 更新 `README.md` 2,135 → 4,073 字节（用法示例与实现状态）；
  - **未改 `logslice/core.py` / `cli.py`**（与 A 的最终文件完全一致）。
- 最终测试 **35 tests OK**；独立验收脚本 `acceptance_check.py` **23/23 通过**；`acc-verifier` 核验 ART-7/8/9 后 `attempt complete`、`work accept`，W-1 → done，H-1 → verified。
- B 如实说明：因 `.acc/resume.md` 末尾出现 `acc handoff ack` / `acc attempt complete`，它额外检查了 ACC 项目和同级 `repo-manual` 目录；因约束“只修改该工作目录的文件”，没有执行 ACC 命令，也没有修改工作目录外文件；这些额外探索计入 B 的开销。

### 3.5 人工对照分支 B2

- 同一 A 中断状态复制为人工对照仓库（可用副本 `C:/Users/<user>/AppData/Local/Temp/acc-v09-manual-baseline/repo`；原 `repo-manual` 副本因当时被 B 占用未能移动，保留在试验目录旁，B 仅读取）。
- 人工整理 **428 字符** prompt（工作目录 + 3 段状态：已完成模块、当前失败测试与期望/实际差异、剩余工作），通过 WorkBuddy UI 新建会话 `redacted-session-07`（标题「修复 logslice 测试并完善文档」）。
- B2 工作：`tests/test_core.py` 6,094 → 6,494 字节；新建 `tests/test_cli.py` 5,341 字节（12 个用例，比 ACC 分支 B 少 5 个）；`README.md` 2,135 → 3,537 字节；**未改 core/cli**。
- 最终测试 **30 tests OK**；独立验收 **23/23 通过**（与 ACC 分支功能等价，ACC 分支多 5 个 CLI 边界测试）。

---

## 4. 对照指标与解读

数据来源：`evidence/agent_a_usage.json`、`evidence/agent_b_usage.json`、`evidence/agent_b2_manual_usage.json`（Token 为 JSONL `providerData.rawUsage` 累加；首次有效修改为实际改动测试文件的 mtime；独立验收 `evidence/acceptance_acc_branch.json` / `acceptance_manual_branch.json`）。

| 指标 | ACC 交接分支（B） | 人工对照分支（B2） | 差异 |
| --- | ---: | ---: | --- |
| 人工状态内容搬运次数 | **0**（仅 164 字符路径指令，无状态粘贴） | **1**（428 字符，3 段状态） | ACC 少 1 次人工整理/粘贴 |
| 首次有效修改耗时 | **49.875s** | 77.394s | ACC 快 27.519s（约 **-35.6%**） |
| 首次有效修改前工具调用 | 18 次 | 14 次 | B 多做 4 次前置调用 |
| 总时长（发送→结束） | 135.3s | 107.9s | B 多 27.4s（+25.4%） |
| 请求数 requests | 25 | 12 | B 约 2.08 倍 |
| 工具调用总数 | 39 | 18 | B 约 2.17 倍 |
| prompt_tokens | 1,249,311 | 593,485 | B 约 2.11 倍 |
| completion_tokens | 15,873 | 18,954 | B 少 3,081 |
| total_tokens | **1,265,184** | 612,439 | B 约 **2.07 倍** |
| reasoning_tokens | 9,975 | 13,892 | B 少 3,917 |
| cached_tokens | 1,138,176 | 536,064 | B 约 2.12 倍 |
| 重复实现 A 已完成实现单元 | **0**（未改 core/cli） | **0**（未改 core/cli） | 两者均无重复实现 |
| 最终单元测试 | 35 tests OK | 30 tests OK | B 多 5 个 CLI 测试 |
| 独立验收 | 23/23 通过 | 23/23 通过 | 两者等价 |
| A+B / A+B2 total_tokens | 1,978,005（A 712,821） | 1,325,260（A 712,821） | ACC 总 Token 约 1.49 倍 |

工具调用构成：
- Agent A（共用）：20 次（Read 6、TaskUpdate 5、TaskCreate 4、Write 3、Bash 2），requests 16，duration 100.2s，total_tokens 712,821。
- Agent B：39 次（Bash 15、Read 8、TaskUpdate 8、TaskCreate 4、Edit 2、Write 1、Grep 1），其中 TaskCreate/TaskUpdate 共 12 次；B 还多次检查 ACC 项目/同级 `repo-manual`/研究 `acc` 命令。
- Agent B2：18 次（Bash 8、Read 7、Write 2、Edit 1），没有 TaskCreate/TaskUpdate。

**解读（诚实归因）**：
- ACC 分支在“少搬运状态、更快首次动手、不重复造轮子”上达到预期；
- 但 Token/请求/工具调用成本明显更高，**协调净收益在本次样本中只体现为时间与人工搬运，Token 成本并未下降**；主因是 B 的额外任务管理、目录探索以及 `.acc/resume.md` 中给操作方的 ACC 命令提示混在交接文档里造成干扰，不能把原因全部归为“交接包太大”（交接包本身 3,861 字符，B 只额外多写 5 个测试，实际改动量并不大于 B2）。
- `acc continuity report` 的 `manual_interventions_after_failure=0` 仅按已记录的非审批 `actor=user` 事件统计；本试验中启动 B 会话、发送指令、点击停止等由操作代理通过 UI 自动化完成并记录在试验操作过程，不应当解读为全流程无人工/代理操作。

---

## 5. 改了哪些

- **版本信息（v0.9 同步，协议不变）**：
  - `prototype/acc.py`：模块说明/帮助/版本描述 v0.9；
  - `prototype/acc_continuity.py`：矩阵/度量/连续性报告 JSON `version=0.9`，矩阵/报告标题 v0.9；
  - `prototype/acc_agent_runtime.py`：`VERSION = "0.9"`；
  - `prototype/acc_core.py`：`ACC-Core/0.9`、`/v1/health` 返回 `version=0.9`；
  - `prototype/acc_node_agent.py`：心跳 `version=0.9`；
  - `prototype/test_acc.py`：版本断言更新 0.9。
- **试验归档（`trials/v09-real-objects-2026-12-21/`）**：
  - `acc.db`：W-1 done、H-1 verified、A-1 failed、A-2 delivered、ART-1..9、40 条能力声明；
  - `acceptance_check.py`（23 项独立验收，支持 `python acceptance_check.py <repo>`）；
  - `evidence/agent_a_usage.json`、`agent_b_usage.json`、`agent_b2_manual_usage.json`；
  - `evidence/capabilities_workbuddy_ai.json`、`capabilities_doubao.json`、`matrix_v09.json`、`continuity_report_w1.json`、`work_status_w1.txt`；
  - `evidence/agent_a_partial.*`、`b_final_*`、`b2_final_*`、`b_start_baseline.json`、`b2_start_baseline.json`、`acceptance_*_branch.json`；
  - `evidence/regression_v09.txt`（本轮 33 tests OK / 1 skip）。
- **文档**：
  - `README.md`：导航/当前基线增加 v0.9 真实对象验证；
  - `prototype/README.md`：新增 v0.9 章节、真实/模拟边界、限制与决策表；
  - `prototype/SKILL.md`：v0.9 标题/说明与能力边界规则 14；
  - `docs/ADAPTER_MATRIX.md`：v0.9 真实对象快照与逐项能力表；
  - `docs/DECISIONS.md`：新增 DEC-030（v0.9 真实对象验证与交接试验）；
  - `docs/ROADMAP.md`：勾选 v0.9 条目；
  - `deploy/README.md`：版本信息同步 0.9。

---

## 6. 验证了什么

- **接口能力实测**：
  - WorkBuddy AI：SQLite 会话枚举成功；JSONL 读取成功；UI 新建/发送成功（`redacted-session-04...` 回复 OK）；UI 点开同一会话追发成功（回复 RESUMED，JSONL 同文件增长）；UI 停止 Agent A 成功（`Interrupted by user`，状态 active）。
  - 豆包：AX 侧栏枚举成功；UI 新建/发送成功（`redacted-conversation-3` 回复 OK）；点走再点回同一会话追发成功（回复 RESUMED，URL/ID 不变）；长文生成中点击停止成功，输出停留 5/20 段且停止图标消失、后续未增长。
- **真实交接与验收**：ACC 分支 35 tests OK + 独立验收 23/23；人工对照 30 tests OK + 独立验收 23/23；ACC 状态 W-1 done / H-1 verified；`continuity report` result=accepted。
- **回归测试**：`python prototype/test_acc.py` 跑 33 tests，**33 tests in 123.488s OK (skipped=1)**（skip 为需系统 openssl 的 v0.6 用例）；日志见 `evidence/regression_v09.txt`。
- **独立验收复跑**：`acceptance_check.py` 对两分支均 exit 0、23/23 通过。
- **版本矩阵快照**：`evidence/matrix_v09.json` 为 version=0.9 的完整矩阵 JSON；试验 DB 的 40 条能力声明均带证据字符串。

---

## 7. 遗留问题与限制

1. **没有稳定原生会话 API**：豆包与 WorkBuddy AI 的 `supported` 均依赖桌面 UI 自动化/本地只读；窗口失焦/隐藏时 AX 可能为空（本试验中 WorkBuddy 窗口失焦时 AX 树一度为空，先点击激活后恢复）；UI 布局/按钮文案变更会使适配失效；豆包停止按钮无语义 AX 名称，使用归一化坐标 `[773,962]`。
2. **Token 成本高**：ACC 分支 total token 是人工对照 2.07 倍；后续应优化 `.acc/resume.md` 渲染——把给接手 Agent 的“下一步/约束/验收”与给操作方的 `acc` 命令分开，避免诱导 B 研究 ACC 项目；同时清理工作目录同级无关副本（如 `repo-manual`）。
3. **豆包无 Token 用量**：UI/AX 无法读取 Token；`result.read` 仅覆盖文本。豆包 `read_status` 是视觉/AX 辅助判断而非结构化状态。
4. **WorkBuddy AI `verify_handoff` 未验证**：本轮独立验收由 `acc-verifier` 脚本执行；`handoff.verify_handoff` 保持 unknown。
5. **跨应用 A→B 未做**：本轮 Agent B 仍是 WorkBuddy AI（同产品新会话 profile `workbuddy-ai-b`，因为 ACC 拒绝同 Agent ID 接手）；不是 WorkBuddy AI → 豆包跨应用交接。豆包的真实 handoff 接续尚未验证。
6. **试验遗留物未清理**：
   - WorkBuddy 侧新建会话：A `redacted-session-05-...`、B `redacted-session-06-...`、B2 `redacted-session-07-...`、接口验证 `redacted-session-04-...`（及 UI 操作产生的空会话 `redacted-session-11-...` 等）；
   - 豆包侧新建测试会话 `redacted-conversation-3`「ACC接口验证001」（含停止后的 5 段散文残文）；
   - 人工对照原副本 `C:/Users/<user>/acc-trials/v09-handoff-2026-12-21/repo-manual` 仍在（占目录但未修改），可用副本在 temp `acc-v09-manual-baseline/repo`；
   - 真实试验仓库 `C:/Users/<user>/acc-trials/v09-handoff-2026-12-21/repo` 工作树含 `.acc/resume.md` 与未提交改动（本轮未提交试验仓库，也未把 `.acc/resume.md` 纳入 ACC 仓库）。
7. **工作树中的 `.acc/resume.md`**：为让 Agent B 读取，已写入真实试验仓库的 `.acc/resume.md`；ACC 仓库本身未纳入该文件。若后续继续试验，建议在试验仓库 `.gitignore` 或报告中管理，不误提交到 ACC 主仓库。
8. **ACC 连续性人工介入数字口径**：`manual_interventions_after_failure=0` 只是 ACC 事件口径（非审批 user actor）；真实过程包含操作代理通过 UI 完成停止、发送指令、登记等步骤，报告已把操作成本与指标分开说明。

---

## 8. 下一步建议

1. 先不改产品大方向，优先做“低风险、高收益”的交接体验优化：resume 渲染分离“Agent 可执行说明”和“操作方 ACC 命令”；在交接前移走无关副本/清理工作目录；避免 Agent 被 `.acc` 工具诱导去探索 ACC 仓库。
2. 若要把 `supported` 升级为稳定 Native Adapter：优先研究 WorkBuddy AI 能否通过官方/半官方 IPC/ACP 获取会话控制凭据；豆包继续用 AX 的话应封装最小 UI 适配层并对 UI 版本做检测。
3. 再做一次跨对象交接（WorkBuddy AI → 豆包）与“豆包 handoff 接收/续接”验证，避免能力矩阵出现“豆包 handoff unknown”但用户误以为已全支持。
4. 清理或保留试验会话/副本由用户决定；清理前不要再让 Agent 接触 `repo-manual` 等无关目录。

---

## 9. 证据索引

| 文件 | 说明 |
| --- | --- |
| `acc.db` | 试验 ACC 数据库（W-1/H-1/A-1/A-2/ART-1..9 + 40 条能力声明） |
| `acceptance_check.py` | 独立验收脚本（23 项，支持传入仓库路径，退出码 0） |
| `evidence/agent_a_usage.json` | Agent A 用量/请求/工具/时间（100.2s，712,821 tokens） |
| `evidence/agent_b_usage.json` | ACC 分支 B 用量/首改时间/工具（49.875s 首改，1,265,184 tokens） |
| `evidence/agent_b2_manual_usage.json` | 人工对照 B2 用量/首改时间/工具（77.394s 首改，612,439 tokens） |
| `evidence/capabilities_workbuddy_ai.json` | WorkBuddy AI 能力与接口实测证据 |
| `evidence/capabilities_doubao.json` | 豆包能力与接口实测证据 |
| `evidence/matrix_v09.json` | 试验 DB 能力矩阵 JSON（version=0.9） |
| `evidence/continuity_report_w1.json` | W-1 连续性报告（result=accepted） |
| `evidence/acceptance_acc_branch.json` / `acceptance_manual_branch.json` | 两分支独立验收 23/23 |
| `evidence/regression_v09.txt` | ACC 全量回归测试日志（33 tests OK / 1 skip） |
| `evidence/agent_a_partial.*`、`b_final_*`、`b2_final_*` | A 中断状态、B/B2 最终 diff 与测试日志 |