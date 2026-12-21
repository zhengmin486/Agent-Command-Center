# ACC 1.0 发布说明（个人可用闭环）

- 发布日期：2026-12-21
- 版本标识：当前仓库 `acc --version` → `ACC 1.6`（唯一来源 `prototype/acc.py:ACC_VERSION`；v1.0 基线发布时输出 `ACC 1.0`，v1.1～v1.6 增量见 `docs/ROADMAP.md`）
- 适用对象：个人自托管、单机/小规模运行；默认零 LLM 调用、默认本机 SQLite。
- 结论：**个人 1.0 的代码与受控端到端测试已收口**；受控跨 Agent 故障接管闭环、可跨天值守且接管受审批约束、基础工作台三项已交付。固定公网 HTTPS 入口/真实宿主连接器装载、真实 24h+ 墙钟长跑与真实外部商业 Agent 无人值守执行**尚未验证**，属外部依赖或后续验证项，见文末“诚实边界”。

## 1. 1.0 新增交付

### 1.1 已批准接管的受控执行：`takeover sweep`
- 抽取 `acc_takeover.apply_takeover(conn, handoff_id, approval_id, session_id=None)` 作为唯一接管执行内核（`takeover apply` 与守护共用同一校验与事务逻辑）。
- 新增 `acc takeover sweep [--work W] [--handoff H] [--session S] [--format json|text]`：
  - 仅扫描 `action='takeover.execute' AND status='approved' AND consumed_at IS NULL` 的审批。
  - 先过期过期审批；逐条执行，单条失败只记 `skipped` 并继续其他条目，不中断清扫。
  - **绝不创建或修改审批决定**；不消费 rejected/expired/内容失配/过期审批；重复清扫幂等。
  - 成功执行沿用 `takeover apply` 语义：创建/复用接手 Agent 的 Attempt、handoff 标 delivered、一次性消费审批、写事件与审计。

### 1.2 跨天值守守护：`acc daemon run/status`
- 新增模块 `prototype/acc_daemon.py` 与 CLI：
  - `acc daemon run --home ... --db ... --projects-dir ... [--observer-id ...] [--agent workbuddy] ...`
  - `acc daemon status [--observer-id ...] [--format json|text]`
- 行为：
  - 每轮按 `--source` 集成各只读观察器（WorkBuddy / WorkBuddy AI / ZCode / 千问，`--source all` 全开）与 `acc_takeover.sweep_approved`；单个源读取失败只记入该源摘要，不阻塞其它源。
  - 默认开关：`--auto-handoff --request-approval --auto-apply` 全开；均可用 `--no-auto-handoff` / `--no-request-approval` / `--no-auto-apply` 关闭；`--request-approval` 必须与 auto-handoff 同开。
  - 单实例文件锁（默认 `<ACC_DB>.daemon-<safe_observer_id>.lock`）；锁年龄超过 `max(120s, 4 × interval)` 视为陈旧锁可回收；已有活跃锁时拒绝启动（退出码 1）。
  - 每轮把状态、心跳时间、累计轮数、最近一轮摘要写入 `settings` 表 key `daemon:<observer_id>`；`daemon status` 据此判断 `stale`。
  - 单轮异常：回滚事务、写 `daemon.cycle_error` 事件、按指数退避重试（上限 300s），不吞错、不脏写。
  - `--once` 等价 `--max-cycles 1`；`SIGINT/SIGTERM` 优雅停止并写 `daemon.stopped`；正常退出释放锁。
  - 安全约束：**守护绝不替用户批准**（只创建 pending 审批，用户仍通过 `acc approval ask/reply` 聊天原语明确回复「批准」）；不写 WorkBuddy 数据源；不执行 `wake_command`（唤醒仍需独立审批 `acc wake --execute`）。

### 1.3 基础工作台：`acc board`
- 新增模块 `prototype/acc_board.py` 与 CLI `acc board [--work W] [--limit N] [--output PATH] [--format json|html]`。
- 单文件 HTML/JSON 快照：总览卡片、工作项（目标/验收/acceptance_checks/Attempt/Handoff/Approval/Artifact/最近事件）、Agents、Sessions、观察层会话、守护状态、最近事件。
- 内联 CSS、无外部 JS/CDN、只读生成；所有动态字段 `html.escape`；`--work` 同时限定工作项范围与全局最近事件；`--output` 写文件并打印绝对路径；默认 HTML 输出到 stdout。
- 静态快照，不是实时 Web 服务；需要刷新时重新运行命令。

### 1.4 CLI 与版本
- `acc --version` 输出当前版本常量（v1.0 基线为 `ACC 1.0`，当前仓库为 `ACC 1.6`）；主 parser 描述、Core/Node/MCP/工作台/连续性报告均读取同一 `ACC_VERSION`。
- 既有 v0.x 命令与数据目录/数据库保持兼容，无破坏性迁移。

### 1.5 独立审查后的加固（ACC 1.5）
- **daemon 多源只读观察**：`acc daemon run` 新增 `--source {workbuddy,workbuddy-ai,zcode,qianwen,all}`（可重复，默认 `workbuddy`），并为 WorkBuddy AI/ZCode/千问提供 `--workbuddy-ai-home|--workbuddy-ai-db|--workbuddy-ai-projects-dir`、`--zcode-home|--zcode-db`、`--qianwen-home|--qianwen-events-dir`；多源时每个源使用独立 observer_id（`<base>:<source>`）、独立异常隔离与按源摘要，单个源读取失败不阻塞其它源。
- **并发 ID 与审批原子性**：`next_id()` 改用 `id_counters` 表在写事务内自增，不再用 `COUNT(*)+1`；审批决定改为 `WHERE id=? AND status='pending'` 条件更新；`takeover apply` 在创建/复用 Attempt 前先原子占位审批（`WHERE id=? AND status='approved' AND consumed_at IS NULL`），失败整体回滚。
- **产物核验权限**：`artifact verify --by <agent>` 必须符合工作项 reviewer 规则，且不能是产物所属 Attempt 的执行 Agent（禁止自验）；`--by user` 保留本人核验。
- **审批来源记录**：`approvals` 新增 `proof_type/proof_ref`，区分 `user_cli`、`mobile_link`、`chat_reported`、`agent_reviewer` 四种来源并写入事件；`approval show` 展示来源类型。按 DEC-044，会话文字回复即视为用户本人审批（`chat_reported` 不降低审批效力），当前不强制额外强证明。
- **宿主用量基础表（P1-5 第一步）**：新增 `host_usage` 表与 `acc usage record/list/summary`，记录宿主 Agent 的 token/额度/成本（`source/adapter/confidence/evidence/dedupe_key`）；未知字段存 NULL、无记录 Agent 标 `unknown`，汇总与 `metrics report` 均不把 unknown 当 0；具体宿主适配器后续复用 `record_usage()` 接入。
- **控制通道逐项验证（方案 C）**：新增 `acc control verify --agent <id> [--live]`：默认非 live 只做无模型调用探测（`--version`/`--help`、真实 CLI `--acp` 进程启动并取消、ZCode app-server `session/list` + `session/lifecycle/getState` 只读握手）；`--live` 额外做一次临时工作目录最小 headless 调用，只有真实成功才声明 `supported`，被登录/模型/额度门禁挡住时保持 `unknown` 并保存门禁证据；验证结果写入 `adapter_capabilities` 并记 `control.verified` 事件；`acc board` 新增“控制通道能力”表，显式展示 `unknown`/`unsupported` 降级说明。
- **ZCode 真实用量同步**：新增 `acc usage sync --agent zcode`，通过 ZCode app-server `session/list` + `session/usage` 只读采集累计 token，按 `dedupe_key=zcode:session_usage:<sessionId>` 幂等更新；本机临时库实测同步到 1 个真实会话 `totalTokens=2142335`（`confidence=reported`，金额 `cost=null` 保持 unknown）。
- **版本统一**：`ACC_VERSION` 成为唯一版本来源，Core health/Server、Node 心跳、MCP server、board footer、`adapter matrix`/`metrics`/`continuity report` 均同步输出当前版本。

### 1.6 接管续接派发（ACC 1.6，P0-2）

- **新增续接对象**：`continuations` 表（`CT-n`，绑定 handoff/work/to_agent/from_attempt/attempt_id/session_id/approval_id/mode/status/prompt/prompt_sha256/command/gate/failure_reason/receipt/output`）与模块 `prototype/acc_continue.py`；CLI `acc continue plan|request|list|show|sweep`。
- **独立动作级审批 `takeover.continue`**：payload 绑定 handoff/work/from_attempt/to_agent、交接包 payload SHA256 与提示词 SHA256；审批一次性消费（`consumed_by=continue:<CT>`），未批准或已过期不派发。提示词由交接包确定性生成，状态行固定为“以 ACC 记录为准”，不随 draft→delivered 漂移。
- **派发模式**：`control`（`session_control.send_message=supported` 且 Agent 在 `acc_control.CHANNEL_SPECS`、工具有效，续接已有会话并支持 `--resume`）、`wake_command`（Agent 具备 `wake` 能力且有用户配置的 `wake_command`，子进程注入 `ACC_*` 环境变量与临时 `ACC_PROMPT_FILE`）、`manual`（缺通道时登记并输出人工桥接提示，不建审批、不假装派发）。
- **接线**：`takeover request --with-continue [--continue-ttl-minutes]` 同时发起接管与续接审批；`takeover apply --continue-approval AP-x [--continue-timeout] [--continue-cwd]` 交付后立即派发；`takeover sweep`（默认开启续接清扫，`--no-continue` 可关）与 `daemon run` 自动清扫已批准的续接；工作台新增“接管续接派发”表与计数。
- **诚实回执与门禁**：控制通道返回 `auth_required` / `quota_exhausted` / `model_not_selected` / `config_missing` 时记 `blocked` 且 `action_required=manual_bridge`，保存 masked 调用参数、退出码、耗时、门禁详情与输出摘要；成功记 `succeeded` 与回执；失败记 `failed`。不代用户批准、不代登录、不修改外部应用配置/数据库。

## 2. 快速验收命令

```powershell
# 版本
python prototype\acc.py --version

# 跑守护一轮（单源 WorkBuddy；观察→自动提案/请求 pending 审批→执行已批准接管）
python prototype\acc.py daemon run --home <WORKBUDDY_HOME> --db <WORKBUDDY_DB> --projects-dir <WORKBUDDY_PROJECTS> --observer-id personal-daemon --agent workbuddy --since-hours 24 --stale-seconds 900 --active-seconds 120 --once --format json

# 跑守护一轮（多源：WorkBuddy + WorkBuddy AI + ZCode + 千问）
python prototype\acc.py daemon run --source all --home <WORKBUDDY_HOME> --workbuddy-ai-home <WORKBUDDY_AI_HOME> --zcode-home <ZCODE_HOME> --qianwen-home <QIANWEN_HOME> --observer-id personal-daemon --once --format json

# 查看守护状态/心跳（读取 ACC 数据库，数据库路径用环境变量 ACC_DB 指定）
python prototype\acc.py daemon status --observer-id personal-daemon --format json

# 只清扫已批准的接管审批（幂等）
python prototype\acc.py takeover sweep --format json

# 生成静态工作台
python prototype\acc.py board --output board.html
python prototype\acc.py board --format json
```

> 长时间跨天值守：前台运行 `daemon run`（不带 `--once`），进程退出由系统任务计划/服务管理器重启即可；`daemon run` 自身有单实例锁防止重复实例。注意：**不要与 `takeover apply` 并发消费同一审批**（审批一次性消费，失败方会按既有语义拒绝且不产生副作用）。

## 3. 测试证据（2026-12-21 实跑）

| 测试文件 | 覆盖 | 结果 |
| --- | --- | --- |
| `prototype/test_acc_v1.py` | takeover sweep（approved-only/幂等/过期跳过）、daemon 观察→draft 交接→pending 审批→用户文字批准→自动接管全链路（零 LLM）、单实例锁、状态心跳、board HTML/JSON/范围/XSS 转义 | 5 tests OK (19.826s) |
| `prototype/test_acc_observe.py` | 观察层分类/增量/自动提案/自动 pending 审批/身份隔离 | 13 tests OK (19.877s) |
| `prototype/test_acc_takeover.py` | 接管审批/apply 全部门禁与复用 | 9 tests OK (34.151s) |
| `prototype/test_acc_v14_auto_approval_edges.py` | 自动审批边界（复用 approved/已交付降级/无候选不请求） | 3 tests OK (7.043s) |
| `prototype/test_acc_v14_takeover_e2e.py` | 聊天批准/拒绝→apply 端到端与拒绝不重试 | 4 tests OK (12.273s) |
| `prototype/test_acc.py` | Core CLI/状态机/审批/桌面执行器/远程控制/移动桥/独立 Agent/多适配器等回归 | 33 tests OK, 1 skipped（`test_core_node_mtls_pair_dispatch_and_revoke` 需系统 openssl） |
| `prototype/test_acc_v15_hardening.py` | 并发 ID 分配与删除不复用、审批决定并发 CAS、takeover 审批原子消费、artifact verify 禁止自验/越权、审批来源 proof_type、host_usage 记录/幂等/unknown 汇总、daemon 多源聚合与每源异常隔离 | 14 tests OK |
| `prototype/test_acc_v15_control_verify.py` | 控制通道 verify（非 live 真实进程/协议探测、live 门禁保持 unknown、live 成功声明 supported）、ZCode app-server usage 同步幂等/更新、board 控制能力降级展示 | 8 tests OK |
| `prototype/test_acc_v16_continue.py` | 接管续接：manual 登记不建审批、wake_command 双审批→apply--continue-approval 端到端、未交付不消费/提示词篡改拒绝、过期跳过与 quota 拦截、control 成功与门禁 blocked+manual_bridge、board 续接表 | 6 tests OK |
| 合计 |  | **95 tests：94 通过，1 跳过（环境缺 openssl）** |

说明：本轮全量回归只覆盖现有 Python unittest 套件；真实 24h+ 墙钟长跑与真实外部商业 Agent 无人值守执行不在测试夹具内。

## 4. 个人 1.0 验收状态

- [x] 受控跨 Agent 故障接管闭环（观察→交接→审批→用户批准→接管→一次性消费/幂等）。
- [x] 可跨天自动巡检且接管受审批约束（`daemon run/status` + 单实例锁 + 心跳 + 异常退避 + `takeover sweep`）。
- [x] 基础工作台（`acc board` 静态 HTML/JSON 快照）。
- [ ] 固定公网 HTTPS 入口下的真实宿主装载（ChatGPT/豆包自定义连接器凭据与固定 tunnel/域名；本轮未接入）。
- [ ] 真实 24h+ 墙钟长跑与真实外部商业 Agent 无人值守执行（受控多轮/锁/心跳/退避已验证，真实长跑与外部执行待目标环境实测）。

## 5. 诚实边界与风险

1. **固定 HTTPS 入口未包含**：MCP OAuth 2.1/CIMD/一次性配对码等先期代码与本地 HTTP MCP 测试已存在；真实 ChatGPT/豆包自定义连接器宿主装载需要用户提供固定域名/tunnel 与连接器侧凭据后联调，本次未宣称完成。
2. **守护是前台循环**：未做系统服务自动安装；跨天运行依赖系统任务计划/服务管理器托管。已验证 `--once`/`--max-cycles`、单实例锁、心跳、异常退避与优雅停止，但未做真实 24h+ 墙钟连续运行测试。
3. **不自动唤醒**：`daemon` 只消费已批准 `takeover.execute`；`wake_command` 仍需独立审批 `acc wake --execute`，平台级自动拉起能力受既有 Adapter 边界限制。
4. **静态工作台**：`acc board` 是一次性只读快照，非实时 Web UI，不提供写操作。
5. **Windows 环境默认**：测试在 Windows + PowerShell 7 下执行；跨平台路径/服务化未在本轮验证。
6. **审批并发**：审批一次性消费，守护与手工作业并发执行同一审批时，只有一方成功，另一方应视为正常竞态（校验失败、无副作用）。

## 6. 相关文档

- `prototype/README.md`：完整命令、模块表、v1.0 说明与局限。
- `docs/ROADMAP.md`：个人 1.0 验收状态与后续路线。
- `docs/DECISIONS.md` DEC-039：本轮决策记录。
- `trials/v14-parallel-2026-12-21/REPORT.md`：4 Agent 并行开发试验记录（v0.14）。