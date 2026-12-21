# ACC 1.0 发布说明（个人可用闭环）

- 发布日期：2026-12-21
- 版本标识：`acc --version` → `ACC 1.0`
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
  - 每轮集成 `acc_observe.scan_once`（只读外部 WorkBuddy 数据源）与 `acc_takeover.sweep_approved`。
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
- `acc --version` 输出 `ACC 1.0`；主 parser 描述更新为 v1.0。
- 既有 v0.x 命令与数据目录/数据库保持兼容，无破坏性迁移。

## 2. 快速验收命令

```powershell
# 版本
python prototype\acc.py --version

# 跑守护一轮（观察→自动提案/请求 pending 审批→执行已批准接管；只读 WorkBuddy 外部库）
python prototype\acc.py daemon run --home <ACC_HOME> --db <ACC_DB> --projects-dir <WORKBUDDY_PROJECTS> --observer-id personal-daemon --agent workbuddy --since-hours 24 --stale-seconds 900 --active-seconds 120 --once --format json

# 查看守护状态/心跳
python prototype\acc.py daemon status --home <ACC_HOME> --db <ACC_DB> --observer-id personal-daemon --format json

# 只清扫已批准的接管审批（幂等）
python prototype\acc.py takeover sweep --home <ACC_HOME> --db <ACC_DB> --format json

# 生成静态工作台
python prototype\acc.py board --home <ACC_HOME> --db <ACC_DB> --output board.html
python prototype\acc.py board --home <ACC_HOME> --db <ACC_DB> --format json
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
| 合计 |  | **67 tests：66 通过，1 跳过（环境缺 openssl）** |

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