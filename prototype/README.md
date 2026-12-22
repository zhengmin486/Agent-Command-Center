# ACC v0.9 原型——真实对象验证：豆包 + WorkBuddy AI Session 实测与真实 logslice 交接（叠加 v0.10 本地 OAuth MCP、v0.8 Agent 两层能力、v0.7 能力边界矩阵/失效接续/成本度量）

这是 ACC 的纵向薄片：**默认确定性、宿主驱动层零 LLM、零 API Key、本地 SQLite、事件日志为真相源**；v0.8 起另有一个**显式启用**的独立 API Agent 层（`acc agent run`，使用用户配置的 OpenAI 兼容 API，不需要其他宿主）。
主线场景仍是：**豆包（验收/协调）+ WorkBuddy-1 + WorkBuddy-2 协作同一个工作项**，中途 WorkBuddy-1 免费额度耗尽，ACC 生成交接包，WorkBuddy-2 接手，豆包验收。
v0.2 增加 **Node / Approval / Wake** 三个薄对象；v0.3 增加 **MCP 壳 + 远程宿主客户端**：用官方 MCP SDK 和 Supergateway 复用协议/传输/鉴权，不手写 JSON-RPC；v0.4 增加 **移动审批桥**：本机 HTTP 服务提供手机 H5 审批页，用 **HMAC 签名、单次、短时、绑定动作指纹** 的审批链接，让本人（user）可以在手机侧批准/拒绝具体动作，再由 Sora/PC 侧 `wake --execute` 执行；v0.5 增加 **PC 本地桌面执行器**：PC 上一次性 `executor enroll --confirm-pc` 授权后，桌面授权按**一次任务**申请（`desktop.task`：任务描述 / 允许动作 / 动作上限 / 有效期，策略绑定指纹），由本机 `executor serve` 直接操作 Windows 键鼠，不再依赖豆包宿主的设备授权弹窗。默认授权流程改为**会话审批**：Agent 在聊天里发出授权请求，用户直接文字回复「批准」或「拒绝」，不再依赖手机点链接。批准一次任务后，任务内白名单动作由 `executor act` 排队并自动执行，任务授权不因单个动作被消费。v0.6 增加 **常开部署架构**：云主机常驻 `acc core serve`（HTTPS + mTLS 中继、私有 CA、一次性配对码、客户端证书指纹与撤销），Sora Node 通过 `acc node agent` 主动出站心跳/轮询/回传（不监听入站端口），复用任务级审批与白名单执行，并由 `acc_supervise.py` 守护进程；通过 Pinggy raw TCP 隧道完成跨网络端到端实测（详见 `deploy/README.md`）。v0.7 按议题 #2 增加 **能力边界矩阵（四层分开、默认 unknown、supported 需证据）**、**Agent 失效检测与接续闭环**（`attempt watch/heartbeat/monitor/diagnose`、`incident`、约束/决策/快照交接、verify 证据门、`continuity report`）与 **资源/流量/模型调用成本度量**（`metrics sample/report`、Core `traffic_counters`/`poll_interval_s`）；新增受控测试执行器 `acc_worker.py` 与 `demo_v07.py` 真实跑通闭环，并明确其不是原生商业 Agent；Sora 本机 Claude Code `--live` 探测未登录（no_credential），原生 Session 控制仍 unknown。v0.8 把 Agent 能力分成两层：**宿主驱动层（默认）**由豆包等宿主经 Skill/MCP/CLI 驱动归一内核（零模型调用、不需要 API Key）；**独立 API Agent 层（显式启用）**由 `acc agent run --prompt ...` 用用户配置的 OpenAI 兼容 API 直接运行最小 Agent loop，默认 `acc-standalone`，只能调用 10 个窄工具白名单（只读查询、工作项登记、发起 pending 审批、归属自己的 Attempt 进度/产物登记），禁止审批决定/验收/产物核验/桌面执行/唤醒/任意 shell（v1.10 扩展为 14 个工具，新增受限工作区 `fs_list`/`fs_read`/`fs_write`/`shell_run`，详见 v1.10 章节）；`agent_runs`/`model_calls` 审计、`metrics report` 动态统计 token，API Key 只从环境变量读取、不落库不打印；详见 `docs/AGENT_LAYERS.md` 与 `trials/v08-agent-layers-2026-12-21/REPORT.md`（端到端用本机假 OpenAI 兼容服务，未用真实外部 API 凭据联调）。v0.9 做真实对象验证：豆包与 WorkBuddy AI 5.12.5 逐项实测 Session 发现/读取/发送/恢复/取消并写入能力矩阵；真实 `logslice` 任务由 Agent A 中断 → ACC 保存产物/交接包 → Agent B 读取 `.acc/resume.md` 续接 → 独立验收，与人工交接对照。详见 `docs/ADAPTER_MATRIX.md` 与 `trials/v09-real-objects-2026-12-21/REPORT.md`（诚实边界：操作接口为桌面 UI 自动化桥接，不是稳定原生 API）。v0.10 本地 Phase 1 增加 **OAuth 2.1 + 受保护 Streamable HTTP MCP**：`acc oauth serve` 在 `127.0.0.1` 同时做 Authorization Server 与 Resource Server；CIMD 优先 + DCR 兜底，注册客户端初始 pending；授权页只展示一次性配对码，由用户在当前聊天明确回复「批准/拒绝」后经 `acc oauth reply --code ... --reply ... --work W-1` 记账并绑定固定 `chatgpt`（`coordinator`）Agent；`/mcp` 只暴露 12 个只读工具，按 OAuth scope 与 `allowed_work_ids` 鉴权。详见 `docs/MCP_OAUTH.md`，当前未接公网隧道、未联调真实 ChatGPT。v0.11 增加 **WorkBuddy 本地只读观察层**：`acc observe workbuddy` 用 `workbuddy-local-v1` 只读扫描真实 WorkBuddy SQLite/JSONL，自动发现会话、按尾部终止信号优先的规则分类、增量游标与 `dedupe_key` 幂等，只联动已存在的 running Attempt；`acc observe list/status` 查看，`llm_calls` 恒为 0，不写 WorkBuddy/WorkBuddy AI 数据源。详见 `trials/v11-workbuddy-observer-2026-12-21/REPORT.md`。v0.13 增加 **受控接管执行（DEC-037）**：`acc takeover request/apply` 把 draft 交接包转成绑定内容哈希的 pending 审批，用户批准后创建接手 Attempt、交付交接包并一次性消费审批；不执行唤醒。v0.12 增加 **观察层自动接管提案（DEC-036）**：`observe workbuddy --auto-handoff` 在 `needs_takeover` 联动失败 Attempt 后，为 blocked Work 生成 `draft` 交接包并写 `takeover.handoff_prepared`；无可用执行者时写 `takeover.unassigned`。默认关闭，不自动交付/唤醒/执行接管。v0.14 增加 **观察层自动发起接管审批（DEC-038）**：`observe workbuddy --auto-handoff --request-approval` 为生成的/已有的 draft 交接提案自动创建 pending `takeover.execute` 审批；同一交接包内容只自动请求一次，已有 pending/approved 复用，已拒绝/过期跳过不重试；仍必须用户明确批准后由 `acc takeover apply` 执行，观察层不自动执行接管。v1.0 增加 **个人可用闭环（DEC-039）**：`takeover sweep` 只批量执行用户已批准的接管审批（幂等、一次性消费）；`daemon run/status` 提供跨天值守守护（单实例锁、心跳状态、单轮异常回滚退避，默认观察 → 自动提案/自动请求 pending 审批 → 自动执行已批准接管，绝不替用户批准）；`board` 生成单文件 HTML/JSON 基础工作台；详见 `docs/V1_RELEASE.md`。v1.18 将控制通道扩展到官方独立 CLI：`qianwen`→`qwen`、`doubao`→`doubao`、`trae`→`traecli`、`zcode` 优先独立 `zcode` 并保留桌面内置 `zcode.cjs` 回退；支持 `--cli` / `ACC_<AGENT>_CLI` 显式入口，新增 `entitlement_required` 门禁与 JSONL 会话 ID 解析，未安装 CLI 时保持旧 `none/unsupported` 行为（详见 `docs/ADAPTER_MATRIX.md` v1.18）。v1.19 增加 `grant`（作用域授权）、`job`（持久任务队列/回执）、`checkpoint`（脱敏硬上限交接包），并接入 `approval request --auto-grant` 与 `control send --enqueue/--auto-grant`。

> v0.3 的 MCP 远程入口只在本机回环 `127.0.0.1` + 官方 MCP Client 替身上验证过；v0.4 的移动审批桥在本机 HTTP + 浏览器/脚本客户端上验证；v0.6 的 Core↔Node 已通过 **Pinggy raw TCP 临时隧道**（60 分钟租约）完成云主机↔Sora 的 mTLS 配对、心跳、远程白名单截图、撤销与自动重连实测。尚未在真实 Tailscale/Headscale/frp 账号上验证固定入口，也没有移动端 UI/真实宿主 App；Pinggy 免费隧道地址会变，不能当作生产入口。

## 文件

| 文件 | 作用 |
|---|---|
| `acc.py` | 内核 + CLI（单文件，Python 3 标准库，无第三方依赖；自动迁移 v0 / v0.1 旧库；v0.8 新表 `agent_runs`/`model_calls` 与 `agent layers/run`） |
| `acc_agent_runtime.py` | v0.8 两层能力运行时：`agent layers` 配置/状态、OpenAI 兼容 Chat Completions 最小 Agent loop、15 工具白名单、Attempt 归属校验、API Key 脱敏与 `agent_runs`/`model_calls` 审计；v1.16 起加瞬态错误重试与 reasoning 解析（存 transcript、不回传）；v1.17 加 `acc_continue_request`（仅预览或创建 pending 续接审批，不批准不派发） |
| `acc_agent_context.py` | v1.16 独立 API Agent 上下文预算（从 minimal-agent-runtime 移植，纯标准库）：按 user 分轮保 tool_calls 与结果同进同出、消息/token 预算、旧轮规则摘要、超长工具结果截断、发给模型前剥离 reasoning；不修改持久化 transcript |
| `acc_agent_schema.py` | v1.16 工具参数 JSON Schema 递归校验（从 minimal-agent-runtime 移植，纯标准库）：type/enum/数值与长度范围/required/properties/additionalProperties/items |
| `acc_core.py` | v0.6 Core 中继：HTTPS + mTLS、私有 CA/服务器证书初始化、一次性配对码、客户端证书签发/撤销、Node API（health/pair/node me/heartbeat/poll/result） |
| `acc_node_agent.py` | v0.6 Node 主动出站：`node pair`（`--confirm-pc`）、`node agent`（心跳/轮询/本地白名单复检/执行/回传）、`node remote-status` |
| `acc_supervise.py` | v0.6 跨平台进程守护薄壳：指数退避重启、日志/pid、退出码 2 不重启、SIGTERM 清理子进程 |
| `acc_continuity.py` | v0.7 能力矩阵/声明/探测、Attempt 看护与失效检测、诊断分类、incident、资源/流量度量、continuity 报告（由 `acc.py` 包装调用） |
| `acc_host_usage.py` | v1.5 宿主 Agent 真实 token/额度/成本采集：`host_usage` 表、`usage record/list/summary/sync`、`metrics report` 集成；未知字段存 NULL、无记录 Agent 标 unknown，不按 0 计；`dedupe_key` 幂等（累计值变化更新同一行）；ZCode app-server `session/usage` 只读同步 |
| `acc_continue.py` | v1.6 接管续接派发（DEC-046）：`continuations` 表与 `continue plan/request/list/show/sweep`；独立 `takeover.continue` 审批（绑定交接包 payload SHA256 与提示词 SHA256、一次性消费）；按能力选择 `control`/`wake_command`/`manual`；控制通道门禁记 `blocked+manual_bridge` 与 masked 回执；`wake_command` 注入 `ACC_*` 环境变量与临时提示词文件 |
| `acc_patch.py` | v1.7 本地环境补丁账本（`agent_patches` 表，`P-n`）：`patch add/list/check/remove`；登记目标文件/版本基线/版本标记/期望 sha256/重打脚本/回滚备份/幂等自检；校验失效为 `stale`/`version_changed`/`missing` 并写 `patch.invalidated`（恢复写 `patch.verified`）；仅存本地 ACC DB，不改宿主文件 |
| `acc_grants.py` | v1.19 作用域授权（`consent_grants` 表，`GR-n`）：`grant add/list/show/check/revoke`；按 agent/action/workspace/allow-path/deny-path/max-runs/max-spend/expires 约束，`check --consume` 原子扣减；供 `approval request --auto-grant` 与 `control send --auto-grant` 复用 |
| `acc_jobs.py` | v1.19 持久任务队列（`jobs` 表，`JOB-n`）：`job submit/list/show/claim/ack/heartbeat/retry/cancel/run`；幂等 key、lease 过期重领、attempts 上限与回执状态机；`control send --enqueue` 入队，`job run` 执行 `control.send` |
| `acc_checkpoint.py` | v1.19 脱敏 checkpoint：`checkpoint build/show` 从 handoff snapshot + decisions.jsonl + host_usage 生成 ≤N 字符的 `.acc/CHECKPOINT.md/.json`，含已决策/进行中/禁止回滚/压力信号并脱敏 |
| `acc_claims.py` | v1.20 工作项认领与乐观锁（`work_claims` 表，`C-n`；`work_items.version`）：`work claim/release/claims/show`；租约认领、同工作项单 active claim、过期自动回收、`--expected-version` CAS 校验；工作项状态流转与认领变更统一递增 version |
| `test_acc_v20_claims.py` | v1.20 认领/乐观锁测试（9 例：claim/续租/重叠拒绝、release 后接管、租约过期回收、expected_version 拦截旧 claim/attempt、完整 start→complete→reject→start→complete→accept 版本链、fail 递增、show/status/list 输出版本、旧库迁移、未知 Agent/非法 TTL 拒绝） |
| `test_acc_v19_control_plane.py` | v1.19 控制面可靠性测试（8 例：grant 路径/花费/过期/撤销、approval auto-grant、job 幂等/lease/attempts/ack、control enqueue+job run、checkpoint 脱敏/上限/压力、脱敏正则） |
| `acc_observe.py` | v0.11/v0.12/v0.14 本地只读观察内核：WorkBuddy（国内版）`workbuddy-local-v1` 与 WorkBuddy AI `workbuddy-ai-local-v1`；SQLite `mode=ro` + JSONL 尾部/增量读取、规则分类、幂等事件、Attempt 联动、`--auto-handoff`/`--request-approval`、`observe workbuddy/workbuddy-ai/list/status` |
| `acc_observe_common.py` | v1.1 本地只读观察共享投影：observed_sessions 写入、幂等事件、Attempt 联动、draft 交接/待批审批（零 LLM） |
| `acc_observe_zcode.py` | v1.1 ZCode 本地只读观察（`zcode-local-v1`）：只读 `~/.zcode/cli/db/db.sqlite` 的 session/turn_usage/model_usage 与运行进程存活检查，分类 completed/error/cancelled/running/stale/idle |
| `acc_observe_qianwen.py` | v1.1 千问桌面本地只读观察（`qianwen-local-v1`）：只读 `qwen-agent/*/projects/*/sessions/sessions.json` 与 `thread-events.jsonl`，结合 `qwen-agent.log` 的 `[boot] start()` 代次、工具 `timeout_ms` 与 `qianwen.exe` 进程活性区分钟中断/崩溃重启/长工具执行 |
| `acc_observe_probe.py` | v1.1 首批 6 个 Agent 本地数据源探测（`observe first-batch`）：WorkBuddy 双版/ZCode/千问 ready，豆包/TRAE 本地库 encrypted，不改外部数据 |
| `acc_control.py` | v1.2/v1.5 控制通道：按 Agent 发现非桌面 UI 入口（CLI/协议服务）、组装 argv、受控调用与进程树取消；能力按证据写 `adapter_capabilities`；v1.5 新增 `control verify`（非 live 真实进程/协议探测 + `--live` 最小调用）、ZCode app-server newline-JSON 客户端与 `usage sync --agent zcode`；v1.18 优先发现官方独立 CLI（`qwen`/`doubao`/`traecli`/`zcode`），支持 `--cli`、`ACC_<AGENT>_CLI`、PATH 与 npm bin，保留桌面内置脚本回退；v1.19 `control send` 新增 `--enqueue`/`--idempotency-key`（写 `jobs`）与 `--auto-grant`（作用域授权校验） |
| `test_acc_control.py` | v1.2 控制通道测试（17 例：发现/argv/JSON 解析/门禁分类/超时/取消/矩阵落库） |
| `test_acc_v18_external_cli.py` | v1.18 官方独立 CLI 适配测试（14 例：发现/回退、各 Agent argv、JSONL 会话 ID、登录/权益门禁、live 与非 live verify、`control matrix --cli`） |
| `test_acc_executor_autoprovision.py` | v1.3/v1.4 桌面执行器自动就绪 + 登录自启 + 守护兜底测试（10 例：移动端确认即自动登记 Node/授权/事件、拒绝与 Agent 决定不触发、`executor up` 幂等、就绪提示、`autostart` 隔离注册表 enable/status/disable、`up --quiet` 失败也静默、`_executor_keepalive` 各 reason） |
| `acc_takeover.py` | v0.13/v0.14/v0.15/v1.6 受控接管执行：`takeover request`（pending 审批绑定 draft 交接包内容哈希；可复用 `request_takeover` 供观察层自动请求；`--with-continue` 同时发起 `takeover.continue` 续接审批）、`takeover apply`（校验审批/指纹/有效期/一次性消费，创建接手 Attempt 并交付交接包；`--continue-approval` 交付后立即派发续接）、`takeover sweep`（只批量执行用户已批准的 `takeover.execute` 审批，并清扫已批准的续接审批，幂等） |
| `acc_daemon.py` | v1.0/v1.6 跨天值守守护：`daemon run/status`，单实例锁、心跳状态写回、单轮异常回滚并退避重试，集成 `observe scan_once` 与 `takeover sweep_approved`；默认自动提案/请求 pending 审批/执行已批准接管与已批准续接（`--continue-timeout/--continue-cwd`），不替用户批准、不触发未批准的唤醒；v1.4 起每轮 `_executor_keepalive` 兜底补拉已授权的 `executor serve`（不自动 enroll、不改授权）；v1.12 起 `--handoff-repo`（可重复）每轮按输入指纹自动刷新项目交接包（零 LLM）；v1.13 同步刷新 `.acc/RUNTIME.md/.json` 并记 `runtime.refresh` |
| `acc_board.py` | v1.0/v1.8 工作台：`board` 生成单文件 HTML/JSON 快照（待处理事项、工作项/Attempt/Handoff/Approval/Artifact、Agents/控制通道、会话与观察层、补丁账本、守护状态、接管续接、最近事件）；`board serve` 启动本地只读 HTTP 服务（默认 `127.0.0.1:8767`，页面自动刷新、可搜索/按工作项筛选、服务每次请求重新读库）；零外部依赖、无 CDN、HTML 转义、只读生成 |
| `acc_workbench.py` | v1.9 一键工作台：`workbench` 启动单实例守护（`~/.acc/workbench/` 状态/锁 + `~/.acc/logs/workbench.log` 子进程日志），自动打开浏览器，子进程异常退出指数退避自动拉起；`workbench status/stop`；`workbench autostart enable\|disable\|status`（Windows `HKCU\...\Run\ACCWorkbench`、Linux `~/.config/autostart`） |
| `acc_handoff_collect.py` | v1.11/v1.12/v1.14 项目级自动交接包：本地确定性采集 git 状态/未提交改动、近期改动文件、`.workbuddy/memory` / `.workbuddy-ai/memory` 日志、WorkBuddy 双版项目会话日志；生成 `.acc/HANDOFF.md` + `.acc/HANDOFF.json` 并维护 `AGENTS.md` 受管引用块；v1.12 增加记忆校验与输入指纹刷新；v1.14 增加 L0/L1/L2 分层渲染（`handoff resume` 默认 L0）与 `handoff fetch <section>` 按需拉取（零 LLM、零网络） |
| `acc_handoff_from.py` | v1.14 任务导向入口：只读解析千问本地会话（`projects.json`/`sessions.json`/`thread-events.jsonl`），按 `--repo` 过滤无关私人会话，合并 git 状态与千问收尾说明/写文件/验证命令，一条命令生成可直接接手的交接摘要（默认 ≤800 字符，`--full` 给明细；`llm_calls=0`）；并供 `observe qianwen --brief` 复用 |
| `acc_runtime.py` | v1.13 运行态轻记忆：`runtime note/brief/refresh`，生成 `.acc/RUNTIME.md` + `.acc/RUNTIME.json`（手工条目 `.acc/runtime-notes.jsonl`），旁路从 memory/会话自动抽取规则/踩坑/修复/开放问题，输入指纹未变跳过，brief 默认 ≤800 字符；零 LLM、零网络 |
| `acc_integrate.py` | v1.13 项目入口自动接入：`integrate install/status/uninstall`，向 `AGENTS.md`（总是）与已存在的 `CLAUDE.md`/`.workbuddy*/memory/MEMORY.md` 幂等写入/移除 `ACC:ENTRY` 受管触发块，并自检入口/交接包/运行记忆/最近使用迹象 |
| `acc_worker.py` | v0.7 受控测试执行器（role a/b，纯本地脚本、零 LLM；用于端到端演示，不是原生商业 Agent） |
| `demo_v07.py` | v0.7 真实端到端演示与报告生成（worker-a 被终止 → monitor → route → handoff → worker-b 续接 → 独立验证 → accept → continuity report） |
| `acc_executor.py` | v0.5 PC 本地桌面执行器（可选依赖 pywinauto/Pillow/pywin32；仅白名单 `desktop.*`） |
| `acc_mcp.py` | v0.3 MCP 壳（stdio，官方 MCP Python SDK）；把 10 个窄工具转成 `acc.py` 子命令 |
| `acc_mcp_http.py` | v0.10 本地 HTTP MCP：官方 SDK `MCPServer` + OAuth 2.1 AS/RS，`/mcp` 暴露 12 个只读协调工具，按 scope 与 Work allowlist 鉴权；`serve` 仅绑定 loopback |
| `acc_oauth.py` | v0.10 OAuth 2.1 provider：CIMD（优先）/DCR（兜底）、一次性配对码与聊天批准、授权码 + PKCE、不透明 token 哈希存储与 refresh 轮换/重放撤销、审计、consent HTML/状态接口 |
| `acc_coordinator.py` | v0.10 只读协调查询层：Work/Session/Attempt/Artifact/Handoff/能力矩阵摘要，所有按 Work 取数校验 `allowed_work_ids` |
| `test_acc_oauth.py` | v0.10 OAuth/HTTP MCP 端到端测试（4 个用例，临时 SQLite + 本地 fixture） |
| `acc_tunnel.py` | ChatGPT Secure MCP Tunnel 本机助手：`setup`/`doctor`/`run`/`show-profile`，从本机文件或环境变量读取 tunnel ID 与 runtime key（`file:`/`env:` 引用，不打印凭据） |
| `acc_host.py` | v0.3 远程宿主客户端（官方 MCP Client，Streamable HTTP + Bearer token） |
| `requirements.txt` | v0.3 可选外壳依赖（核心 `acc.py` 仍零第三方依赖） |
| `requirements-desktop.txt` | v0.5 可选桌面执行器依赖（核心 `acc.py` 仍零第三方依赖） |
| `SKILL.md` | 给宿主 Agent（豆包 / WorkBuddy）读的技能说明：何时调用、调用哪条命令、铁律 |
| `demo.sh` | 一键演示（重建 `prototype/.demo/acc.db` 并跑完整场景，含 v0.2 审批/唤醒） |
| `test_acc_takeover.py` | v0.13 受控接管端到端测试（9 个用例：pending 门禁/聊天批准/apply+ack/防重放、拒绝、内容变化失配、无 active Session、quota 排除；WorkBuddy AI 经 ACC 并行补充 4 个边界：审批过期拒绝且不消费、同目标 running Attempt 复用、其他 Agent running 拒绝且状态不变、显式 `--session` 成功/拒绝分支） |
| `test_acc_observe.py` | v0.11/v0.12/v0.14 只读观察层端到端测试（13 个用例：身份隔离、终止信号/ stale 分类、增量游标幂等、Attempt 联动、自动接管 draft 提案幂等、无候选降级、quota 排除、自动创建 pending 审批与重复扫描复用、拒绝/过期后不重试、参数门禁、list/status 零 LLM 调用） |
| `test_acc_first_batch.py` | v1.1 首批 6 个 Agent 本地只读适配器测试（12 个用例：WorkBuddy AI 独立 adapter/产品隔离、ZCode 分类/幂等/自动交接、千问事件分类/幂等/增量读取/重启中断/长工具 timeout/进程退出、6 源探测 ready/encrypted） |
| `test_acc_patch.py` | v1.7 本地环境补丁账本测试（4 个用例：登记→目标 sha256 变化 stale→恢复 verified 的事件状态机、版本标记变化 `version_changed` 与目标缺失 `missing`、千问观察器自动校验并带出 `patches_invalidated`、重复登记/缺目标拒绝与 remove） |
| `test_acc_v14_auto_approval_edges.py` | v0.14 自动审批边界测试（TRAE CN 经 ACC 并行补充，3 个用例：已有 approved 审批复用不新建/不发事件、非 draft 交接包降级 skipped/error 且不中断扫描、unassigned 不创建审批） |
| `test_acc_v14_takeover_e2e.py` | v0.14 自动审批到受控接管端到端测试（千问经 ACC 并行生成，4 个用例：自动审批→聊天批准→takeover apply 新建/复用/一次性消费；自动审批被拒→apply 被拒且状态不变/不自动重试） |
| `test_acc_v1.py` | v1.0 个人可用闭环端到端测试（5 个用例：`takeover sweep` 只执行已批准审批且幂等、拒绝/过期跳过不消费；`daemon --once` 观察→draft 交接→pending 审批→用户文字批准→自动接管全链路、零 LLM、单实例锁；`board` HTML 转义/范围/JSON） |
| `test_acc_board.py` | v1.8 工作台测试（3 个用例：待处理聚合/补丁失效可见与 HTML 转义、`board serve` 首页/`/api/board`/`/partial` 与新增数据即时反映、非回环绑定需显式 `--allow-remote`） |
| `test_acc_workbench.py` | v1.9 一键工作台测试（3 个用例：启动/幂等重复启动/杀子进程后自动重启/停止、登录自启 enable/status/disable 与事件、非回环需显式 `--allow-remote`） |
| `test_acc_handoff_snapshot.py` | v1.11/v1.12 项目级自动交接包测试（7 个用例：git+memory+WorkBuddy 双版会话采集、AGENTS.md 受管块幂等与 resume 摘要、dry-run 不落盘与非 git 项目、记忆校验缺失/未提交/未验证与提交后通过、输入指纹跳过未变与检测改动、`handoff auto --once` 事件只在变化时记录、daemon `--handoff-repo` 集成；断言 `llm_calls=0`、外部路径不入包） |
| `test_acc_runtime_integrate.py` | v1.13 运行态轻记忆与入口接入测试（5 个用例：runtime note/brief 字符上限与 refresh 幂等、memory 自动抽取与指纹跳过、integrate install 幂等/status/uninstall 保留原文、空项目自检、handoff auto 顺带刷新 runtime） |
| `test_acc_v14_from.py` | v1.14 任务导向入口测试（4 个用例：千问仓库过滤与脱敏/摘要 brief ≤800、observe qianwen repo filter + brief/full、L0/L1/fetch 分层与未知章节报错、根目录零安装 shim） |
| `test_acc.py` | v0.2–v1.10 端到端回归测试（标准库 unittest，`TestAgentLayers` 11 个：两层状态/密钥不打印、tool-call 循环与 token/审计/脱敏、高权限工具拒绝、仅 pending 审批与进度/产物、Attempt 归属拒绝、缺配置零调用、HTTP 401 脱敏、max_steps、v1.10 受限工作区只读通用工具与越界拒绝、`fs_write` 审批→批准→resume→一次性消费→新审批、`shell_run` 白名单/审批/敏感环境变量剔除；v0.6 用例需要 `openssl`，否则跳过；真实桌面截图用例仅 Windows 执行） |
| `test_acc_mcp.py` | v0.3 MCP stdio 回归测试（官方 MCP Client，验证 10 工具与审批/唤醒闭环） |
| `examples/tool-schema-v0.5.json` | 演示里的“半成品产物”（WorkBuddy-1 留下的 6/8 个工具草稿） |
| `examples/tool-schema-draft.json` | 演示里的“最终产物”（WorkBuddy-2 补齐的 8 个工具草案） |
| `.demo/`、`.demo-v03/`、`.demo-v04/` | 演示/试运行数据库与生成文件（已 gitignore） |

## 快速开始

```bash
python3 prototype/test_acc.py                # 跑 v0.2–v0.9 回归测试（默认层零第三方依赖）
python3 prototype/test_acc.py TestAgentLayers -v  # 只跑 v0.8 两层能力测试（本机假 OpenAI 兼容服务）
python3 prototype/acc.py agent layers        # 查看宿主驱动层 / 独立 API Agent 层状态（不显示 key 值）
# 独立 API 层（显式启用）：export ACC_API_KEY=... ACC_API_MODEL=... [ACC_API_BASE_URL=...]；未配置时直接报错且零模型调用
python3 prototype/acc.py agent run --prompt "查看 W-1 当前状态" --work W-1 --format json
python3 prototype/acc.py agent run --prompt "读取 README 并总结" --workspace <工作区目录> --format json
python3 prototype/acc.py agent run --resume RUN-1                     # 通用工具审批通过后继续等待审批的运行
python3 prototype/demo_v07.py --root <空目录> --report <报告.md>  # 跑 v0.7 端到端接续演示并生成报告
python3 -m pip install -r prototype/requirements.txt  # 仅 v0.3 MCP 壳需要
python3 prototype/test_acc_mcp.py            # 跑 v0.3 MCP stdio 测试
bash prototype/demo.sh                       # 跑完整演示（含 v0.2 片段）
export ACC_DB=prototype/.demo/acc.db         # 之后可以直接接着查
python3 prototype/acc.py status --work W-1
python3 prototype/acc.py resume --work W-1   # 接手方精简入口（约 1–2 KB）
python3 prototype/acc.py status --work W-2   # v0.2 远程值守/审批/唤醒示例
python3 prototype/acc.py approval list --work W-2
python3 prototype/acc.py approval ask --id AP-6      # 默认：生成会话授权请求，用户文字回复批准/拒绝
python3 prototype/acc.py approval reply --id AP-6 --reply "批准" --fingerprint <fp>
python3 prototype/acc.py approval link --id AP-1 --base-url http://<电脑LAN-IP>:8766  # 备选：手机链接
python3 prototype/acc.py bridge serve --host 0.0.0.0 --port 8766
python3 prototype/acc.py agent discover                     # 只读盘点本机 Agent 应用
python3 prototype/acc.py agent discover --register --node sora   # 幂等登记（不覆盖已有能力/角色/wake）
python3 prototype/test_acc_oauth.py -v       # v0.10 本地 OAuth 2.1 + HTTP MCP 端到端测试（4 个用例）
python3 prototype/acc.py oauth serve --host 127.0.0.1 --port 8765  # 本地 OAuth AS + 受保护 /mcp（仅 loopback）
python3 prototype/acc.py oauth pending --code <配对码>              # 查看授权请求摘要
python3 prototype/acc.py oauth reply --code <配对码> --reply "批准" --work W-1  # 用户明确回复后记账
python3 prototype/acc.py oauth grants                              # 查看 grant
python3 prototype/acc.py oauth revoke --grant G-1                  # 撤销 grant（token 立即失效）
python3 prototype/acc_tunnel.py setup && python3 prototype/acc_tunnel.py doctor  # ChatGPT Secure MCP Tunnel 本地预检
python3 prototype/acc_tunnel.py run                               # 预检通过后启动隧道守护进程（需本机 tunnel ID + runtime key）
python3 prototype/test_acc_observe.py                             # v0.11/v0.12/v0.14 只读观察层 13 个端到端测试
python3 prototype/test_acc_takeover.py                            # v0.13 受控接管 9 个端到端测试
python3 prototype/test_acc_v14_auto_approval_edges.py             # v0.14 自动审批边界测试 3 个（TRAE CN 并行补充）
python3 prototype/test_acc_v14_takeover_e2e.py                    # v0.14 自动审批到接管端到端测试 4 个（千问并行生成）
python3 prototype/test_acc_v1.py                                  # v1.0 个人可用闭环 5 个端到端测试
python3 prototype/test_acc_board.py                               # v1.8 工作台 3 个测试（静态快照 + 只读 HTTP 服务）
python3 prototype/test_acc_workbench.py                           # v1.9 一键工作台 3 个测试（启动/自动重启/自启）
python3 prototype/acc.py daemon run --home ~/.workbuddy --observer-id workbuddy-local:local-pc --interval 15  # 跨天值守守护（默认自动提案/请求审批/执行已批准接管）
python3 prototype/acc.py daemon status --observer-id workbuddy-local:local-pc --format json  # 查看守护心跳与最近循环
python3 prototype/acc.py takeover sweep --format json             # 一次性执行已批准接管审批（也可由 daemon 每轮自动执行）
python3 prototype/acc.py board --output board.html                # 生成单文件静态工作台
python3 prototype/acc.py board serve                              # 启动本地只读工作台 http://127.0.0.1:8767/（自动刷新）
python3 prototype/acc.py workbench                                # v1.9 一键启动工作台（单实例守护 + 自动打开浏览器 + 崩溃自动拉起）
python3 prototype/acc.py workbench status --format json           # 工作台状态（含子进程 PID/重启次数/自启）
python3 prototype/acc.py workbench stop                           # 停止工作台（含子进程）
python3 prototype/acc.py workbench autostart enable               # 登录自启（disable / status）
python3 prototype/acc.py handoff snapshot --repo <项目目录>       # v1.11 生成项目级自动交接包（零 LLM）并更新 AGENTS.md 引用块
python3 prototype/acc.py handoff auto --repo <项目目录> --once     # v1.12 按输入指纹自动刷新（未变跳过；变化才重写）
python3 prototype/acc.py handoff resume --repo <项目目录>         # v1.14 新会话默认读 L0 索引（≤1300 字符）；--profile l1|l2|full 取更多
python3 prototype/acc.py handoff fetch next --repo <项目目录>     # v1.14 按需拉取单节（l0/l1/l2 或 next/workspace/decisions 等）
python3 prototype/acc.py handoff from qianwen --repo <项目目录>   # v1.14 一条命令把千问改动+收尾说明+git 合成接手摘要（≤800 字符）
python3 prototype/acc.py observe qianwen --repo <项目目录> --brief # v1.14 千问按仓库过滤并输出 ≤800 字符状态简报（--full 保留明细）
.\acc.cmd <命令>                                                  # v1.14 仓库根零安装入口（Windows；POSIX 用 ./acc）
python3 prototype/test_acc_v14_from.py                            # v1.14 任务导向入口 4 个测试
python3 prototype/acc.py runtime note --repo <项目目录> --kind pitfall --text "限流时先退避重试"  # v1.13 记录运行经验
python3 prototype/acc.py runtime brief --repo <项目目录> --topic 限流   # v1.13 异常时按需查运行简报（默认 ≤800 字符）
python3 prototype/acc.py runtime refresh --repo <项目目录>         # v1.13 刷新 .acc/RUNTIME.md/.json（指纹未变跳过）
python3 prototype/acc.py integrate install --repo <项目目录>       # v1.13 写入 ACC:ENTRY 受管入口块并刷新 HANDOFF/RUNTIME
python3 prototype/acc.py integrate status --repo <项目目录>        # v1.13 自检接入状态
python3 prototype/acc.py integrate uninstall --repo <项目目录>     # v1.13 移除 ACC:ENTRY 受管块（保留原文）
python3 prototype/test_acc_runtime_integrate.py                   # v1.13 runtime/integrate 5 个测试
python3 prototype/test_acc_handoff_snapshot.py                    # v1.11/v1.12 交接包 7 个测试
python3 prototype/acc.py daemon run --handoff-repo <项目目录>      # 值守守护每轮顺带刷新项目交接包（可重复 --handoff-repo）
python3 prototype/acc.py --version                                # ACC 1.14
python3 prototype/acc.py takeover request --handoff H-1           # 为 draft 交接包发起 pending 接管审批
python3 prototype/acc.py approval ask --id AP-1                   # 生成会话审批请求；用户回复批准后 reply
python3 prototype/acc.py takeover apply --handoff H-1 --approval AP-1  # 审批通过后创建接手 Attempt 并交付交接包
python3 prototype/acc.py observe first-batch --format json      # v1.1 首批 6 个 Agent 本地数据源探测
python3 prototype/acc.py observe workbuddy-ai --once --format json  # WorkBuddy AI 只读观察（workbuddy-ai-local-v1）
python3 prototype/acc.py observe zcode --once --format json          # ZCode 只读观察（zcode-local-v1）
python3 prototype/acc.py observe qianwen --once --format json        # 千问桌面只读观察（qianwen-local-v1）
python3 prototype/acc.py patch list --format json                    # 查看本地环境补丁账本
python3 prototype/acc.py patch check --agent qianwen --format text   # 校验补丁是否仍有效（升级/覆盖后提示重打）
python3 prototype/test_acc_first_batch.py                            # v1.1 首批 6 个 Agent 观察测试 12 个
python3 prototype/acc.py observe workbuddy --once --observer-id workbuddy-local:local-pc --since-hours 6
python3 prototype/acc.py observe workbuddy --loop --interval 15 --format json  # 常驻；Ctrl+C 安全停止
python3 prototype/acc.py observe workbuddy --once --auto-handoff            # needs_takeover 时生成 draft 交接提案（默认关闭）
python3 prototype/acc.py observe workbuddy --once --auto-handoff --request-approval  # 同时为 draft 交接提案自动创建 pending 接管审批（需用户批准）
python3 prototype/acc.py observe list --agent workbuddy --format json
python3 prototype/acc.py observe status --observer-id workbuddy-local:local-pc --format json
```

## v1.14 新增：任务导向入口 + 交接包分层按需拉取（让 ACC 有一条命令就值得用的入口）

- **零安装仓库根入口**：Windows 用 `.\acc.cmd <命令>` / `.\acc.ps1 <命令>`，POSIX 用 `./acc <命令>`；自动优先仓库 `.venv` 的 Python，否则回退系统 `py -3`/`python3`/`python`，直接转调 `prototype/acc.py`，不需要全局安装。
  ```powershell
  .\acc.cmd observe qianwen --repo . --brief
  .\acc.cmd handoff from qianwen --repo .
  .\acc.cmd handoff resume --repo .
  ```
- **千问 → 接手摘要一条命令**：`acc handoff from qianwen --repo <目录> [--home ...] [--session <id|标题片段>] [--since-hours 72] [--max-sessions 10] [--max-chars 800] [--full] [--format text|json]`。
  - 只读解析千问 `projects.json`、`projects/*/sessions/sessions.json` 与 `thread-events.jsonl`（兼容 schemaVersion 3 的 `canonical_item`/`turn_completed`），不写宿主数据。
  - **按仓库过滤**：优先会话 `cwd`/项目 `projectPath` 在目标仓库内，其次解析事件中写入文件/工具路径或 Bash 命令包含目标仓库路径；读不出结构的会话不输出，避免把无关私人会话带进交接包。
  - 摘要优先级：千问收尾说明（`turn_completed.assistantText`/最后 assistant message）→ git 状态/未提交 → 事件里的写文件与验证命令（pytest/npm test/tsc/build 等）；`changed_files` 标注来源 `git`/`qianwen`。
  - 默认文本 ≤800 字符（诉求/改了/验证/未提交/下一步/来源），`--full` 给明细；JSON 含 sessions、verification、next、unknowns，`llm_calls=0`。
- **`observe qianwen` brief 化 + 仓库过滤**：`acc observe qianwen [--repo <目录>] [--since-hours N] [--observer-id ...] [--brief|--full] [--format text|json]`。默认 text 输出 ≤800 字符状态简报（扫描数、会话标题与状态、最近有效动作、是否需接管）；`--full` 保留原明细；`--format json` 仍给完整结构。
- **交接包 L0/L1/L2 分层 + 按需拉取**：
  - `acc handoff resume --repo <目录> [--profile l0|l1|l2|full]` 默认 **L0**（≤1300 字符）：最新会话请求/产出、git 状态、top 下一步、记忆校验摘要、最小读取集、可拉取章节列表；不再每轮塞进 6000 字符全量包。`l1` 为关键摘要（≤3300 字符），`l2/full` 为完整交接包（≤6000 字符，超长截断提示）。
  - `acc handoff fetch <section> --repo <目录> [--max-chars N]`：按需取 `l0/l1/l2` 或章节别名 `read-first`/`timeline`/`decisions`/`workspace`/`next`/`do-not-redo`/`verification`/`unknowns`；未知章节返回非零与可用列表。
- **测试**：新增 `prototype/test_acc_v14_from.py` 4 例（千问过滤/脱敏/摘要、observe brief/full、L0/L1/fetch、根 shim）；既有交接快照测试改为验证默认 L0、`--profile l2` 保留完整内容。

## v1.13 新增：运行态轻记忆 + 项目入口自动注入（让 Agent 自动接入 ACC）

- **运行态轻记忆（`.acc/RUNTIME.md` / `.acc/RUNTIME.json`）**：与开发交接包分开，只存“日常运行用得上”的小而精经验，分四类：`rule`（运行规则/口径）、`pitfall`（踩坑/绕过）、`fixed`（近期修复）、`open`（开放/待修）。
  - 手工追加：`acc runtime note --repo <目录> --kind pitfall|rule|fixed|open --text "一句话"`（追加到 `.acc/runtime-notes.jsonl` 并立即刷新）。
  - 旁路自动抽取：`acc runtime refresh` 从项目 `.workbuddy/memory` / `.workbuddy-ai/memory` 的决策/下一步/完成声明与近期会话中按关键词抽取，去重限量；输入指纹（memory 文件、runtime-notes、会话文件）未变则跳过。全程零 LLM、零网络。
  - 按需简报：`acc runtime brief --repo <目录> [--topic 限流] [--max-chars 800] [--format json]`，日常运行**默认不要每轮调用**；只在异常/限流/规则不确定时查，输出默认 ≤800 字符。
  - `acc handoff auto --repo <目录> --once` 与 `acc daemon run --handoff-repo <目录>` 同步刷新 RUNTIME，变化时记 `runtime.refresh` 事件（`trigger=auto|daemon|note`）。
- **项目入口自动接入（`ACC:ENTRY` 受管块）**：
  - `acc integrate install --repo <目录>` 幂等写入极短的触发规则块：接手前 `acc handoff resume --repo .`；日常运行不要每轮读；异常/限流/规则不确定时 `acc runtime brief --repo . --topic <主题>`；踩坑/改规则/修复后 `acc runtime note ...`；变更后 `acc handoff auto --repo . --once`。
  - 写入目标：`AGENTS.md` 总是处理（不存在则创建）；`CLAUDE.md`、`.workbuddy/memory/MEMORY.md`、`.workbuddy-ai/memory/MEMORY.md` 仅当已存在时处理；块只放触发指令、不放交接内容；`--dry-run` 只报告不落盘；`--no-refresh` 跳过刷新。
  - `acc integrate status --repo <目录> [--days 7] [--format json]` 自检：入口块是否存在、HANDOFF/RUNTIME 是否生成、最近 N 天会话/记忆是否出现 `acc handoff/runtime` 调用提示、宿主全局 skill 是否发现；`uninstall` 仅移除受管块并保留原文。
  - 边界：写可全自动（daemon/auto），读只能入口触发 + 按需调用；不修改宿主 Agent 二进制或全局 skill；桌面 UI 类宿主无法被可靠注入，不假装能自动执行 ACC。

## v1.12 新增：记忆校验 + 自动刷新（让交接包持续可信且保持最新）

- **记忆校验（自述 vs 工作区事实）**：`handoff snapshot/auto` 的交接包新增第 7 节与 JSON `verification`，把 memory 的“已完成/已修复/已提交”条目、相关决策、最近会话产出逐条核对：
  - `missing_file`：引用的项目内路径不存在（如 `src/ghost.py`）；仅提到裸文件名（如 `deploy.md`）不误判缺失；
  - `needs_review`：提交声明遇到未提交改动，或引用的文件存在但工作区有未提交改动；
  - `unverified`：测试/验收通过声明无本地结果记录，或没有可机器核对的证据；
  - `ok`：引用文件存在且工作区干净，或提交声明对应干净 git 工作区（附 HEAD）。
  - 汇总写入 `verification.summary` 与“未知与边界”，resume 摘要自然带上；不调用任何模型。
- **输入指纹自动刷新**：
  - `acc handoff auto --repo <目录> [--interval 30] [--once] [--no-agents-md] [--format text|json]`：周期计算输入指纹（git HEAD/status/diff、未跟踪源码 stat、memory 与会话文件 mtime/size、非 git 源码树、剥离受管块后的 AGENTS.md），未变直接跳过，变化才重建并写 `handoff.snapshot` 事件（`trigger=auto`）。
  - `acc daemon run --handoff-repo <目录>`（可重复）+ `--handoff-since-hours`：值守守护每轮顺带刷新，事件 `trigger=daemon`，状态 `last_cycle.handoff` 可见；无 `--handoff-repo` 时行为不变。
  - `.acc`、`.workbuddy`、`.workbuddy-ai` 与 `AGENTS.md` 受管块从 git 指纹中排除，写入本身不会自触发；手工 `handoff snapshot` 事件 `trigger=manual`。
- **诚实边界**：记忆校验只做本地可验证的事实对照（文件存在性、git 干净/提交、是否有测试记录），不能证明业务逻辑正确；`unverified` 需接手方重跑验收命令；真实项目实测（getjob）中 10 条自述 0 通过 / 7 需复核 / 1 文件缺失 / 2 未验证，原因是 `get_jobs` 大量未提交改动，正符合“先核对再动手”的预期。

## v1.11 新增：项目级自动交接包（切换 Agent 不必人工复述）

背景：用户手动在多个客户端（豆包、WorkBuddy 双版）之间切换继续同一个项目时，旧的 `handoff prepare` 需要上一个 Agent 主动标记失败并逐条填参数，现实中不会发生；上下文散落在各客户端自己的会话日志和项目 memory 里，新 Agent 只能靠人复述。

- **一条命令生成**：
  ```bash
  python3 prototype/acc.py handoff snapshot --repo <项目目录> [--since-hours 72] [--max-sessions 6] [--dry-run] [--no-agents-md] [--format md|json]
  python3 prototype/acc.py handoff resume --repo <项目目录> [--format prompt|md|json] [--max-chars 6000]
  ```
- **采集来源（全部本地只读、零 LLM、无网络请求）**：
  - 项目根或直接子目录 git：分支/HEAD/最后提交、已跟踪改动 diffstat、改动文件、未跟踪源码；
  - 非 git 根目录的近期改动源码文件（排除生成物/日志/备份）；
  - `.workbuddy/memory/YYYY-MM-DD.md` 与 `.workbuddy-ai/memory/YYYY-MM-DD.md`：抽取“为什么/根因/用户拍板/边界/下一步/已完成”条目；
  - `~/.workbuddy/projects/<编码目录>/*.jsonl` 与 `~/.workbuddy-ai/projects/<编码目录>/*.jsonl`（可用 `ACC_WORKBUDDY_HOME` / `ACC_WORKBUDDY_AI_HOME` 覆盖）：每个会话抽取用户请求、最后产出、原因摘录、项目内涉及文件；
  - 常见入口文件（`AGENTS.md`、memory 索引、`RULES-*.md`）。
- **产物**：
  - `<项目>/.acc/HANDOFF.md`（人读，约 6–10KB，上限控制）与 `HANDOFF.json`（机读）；
  - `AGENTS.md` 顶部受管引用块（只 2 行指针，重复运行幂等；没有 AGENTS.md 时创建；`--no-agents-md` 跳过）；
  - 记录一条 `handoff.snapshot` 事件到 ACC DB（`llm_calls=0`；DB 失败不影响文件写入）。
- **接手方式**：任意新 Agent 进入项目后读 `AGENTS.md` 顶部或 `.acc/HANDOFF.md`，或运行 `acc handoff resume --repo .` 获取启动索引（v1.14 默认 L0 ≤1300 字符；细节用 `acc handoff fetch <section> --repo .`，完整包用 `--profile l2`）。
- **诚实边界**：不替代 `handoff prepare/ack/verify` 工作项交接流程；豆包桌面会话本地库为加密 SQLite，本版未接入，列入“未知与边界”；会话结论是 Agent 自述，工作区事实以 git/文件为准；不自动删除/回滚任何未提交改动。

## v1.10 新增：独立 Agent 通用工具（受限工作区 + 审批）

- 独立 API Agent 层新增 4 个通用工具（白名单从 10 个增至 14 个）：
  - `fs_list` / `fs_read`：只读列出目录、按行读取文本文件（最多 512KB / 1000 行，拒绝二进制）。
  - `fs_write`：创建/覆盖工作区内文本文件；属于副作用操作，先创建 pending 审批（`agent.fs.write`，risk=medium，24h 过期），内容 SHA256/字节数/预览绑定审批 payload 与指纹。
  - `shell_run`：在工作区 cwd 内以 `shell=False` 执行白名单命令（默认 `python/python3/py/pytest/node/npm/pnpm/npx/git`，可用 `ACC_AGENT_ALLOWED_COMMANDS` 覆盖）；先创建 pending 审批（`agent.shell.run`，risk=high，仅用户可批）；子进程环境剔除 API Key/Token/Secret/Password 等敏感变量。
- 工作区边界：`acc agent run --workspace <dir>`（或环境变量 `ACC_AGENT_WORKSPACE`，默认当前目录）；`..`、绝对路径、symlink 解析后越界都会被拒绝；`fs_write` / `shell_run` 审批与工作区绑定。
- 审批与恢复：遇到 `fs_write` / `shell_run` 时运行以 `status=waiting_approval` 暂停并输出审批号/指纹/摘要与 `resume` 命令，消息记录写入 `agent_runs.transcript`；用户经既有 `acc approval ask` → 回复「批准」→ `acc approval reply`（或 `acc approval decide`）批准后，执行 `acc agent run --resume RUN-id` 继续；审批一次性消费，已消费或已拒绝不会复用，已拒绝的相同动作不再重复创建审批。
- 审计：新增 `agent.run.resumed`、`agent.run.waiting_approval` 事件与 `approval.consumed`（`consumed_by=RUN-id`）；`agent_runs` 新增 `workspace` / `transcript` 列（旧库自动迁移）；`acc agent layers` 展示工作区与命令白名单配置。
- 诚实边界：`shell_run` 是用户逐次批准的白名单命令、以当前 OS 用户权限运行，不是 OS 级沙箱；`python`/`git` 等仍可能访问工作区外文件，批准前核对 argv；仍未用真实外部 API Key 联调。

## v1.9 新增：一键工作台（轻量桌面化第 1 步）

- `acc workbench [--host 127.0.0.1 --port 8767 --interval 5 --work W --limit 20 --no-open --no-restart --quiet --allow-remote]`：一条命令启动单实例守护 `acc board serve` 并自动打开浏览器；已在运行时幂等返回现有地址（不重复起进程）。状态/锁放 `~/.acc/workbench/`（可用 `ACC_WORKBENCH_DIR` 覆盖），子进程日志追加到 `~/.acc/logs/workbench.log`（可用 `ACC_WORKBENCH_LOG` 覆盖）。首次启动会先初始化数据库（空环境也不会因 DB 不存在失败）；启动前对 `/api/board` 做健康检查，最多等 8 秒。
- 守护与自动拉起：守护每 0.25 秒检查服务子进程；异常退出时写 `status=restarting` / `last_error`、`restarts+1`，按 1/2/4/8/16/30 秒上限指数退避重新拉起（`--no-restart` 可关闭）。Windows 使用 venv 背后的真实 base 解释器启动服务子进程，避免重定向器造成 PID 错位或杀不干净；退出时清理子进程、状态与锁文件。
- `acc workbench status [--format text|json]` 输出 running/status/pid/child_pid/host/port/url/interval/restarts/started_at/last_error/log/autostart；`acc workbench stop` 停止守护及服务子进程并清理状态（Windows 用 `taskkill /T /F` 杀进程树）。
- `acc workbench autostart enable|disable|status`：Windows 写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\ACCWorkbench`（测试可用 `ACC_WORKBENCH_REG_PATH` 隔离），Linux 写 `~/.config/autostart/acc-workbench.desktop`；登录命令为 `<pythonw> <acc.py> workbench --no-open --quiet`，enable/disable 会写入 `workbench.autostart` 事件。`status` 会提示登记命令与当前环境不一致。
- 边界：仍是本地只读页面、无鉴权（非回环需显式 `--allow-remote`）；守护本身被强杀需重新 `acc workbench` 或等下次登录自启；本步不含托盘图标与安装包。

## v1.8 新增：实时工作台

- `acc board`：在原有单文件 HTML/JSON 快照上重构前端——顶部工具栏（搜索/按工作项筛选/刷新/暂停自动刷新）、分区页签（总览 / 工作项 / Agents 与控制通道 / 续接 / 会话与观察层 / 补丁账本 / 值守 / 最近事件）、待处理事项聚合（待审批、失效补丁、需接管会话、blocked/failed 续接），每个工作项卡片含统计标签与可折叠明细。
- `acc board serve [--host 127.0.0.1 --port 8767 --work W --limit 20 --interval 5]`：标准库 `ThreadingHTTPServer` 本地只读服务，`GET /` 页面、`GET /api/board` JSON、`GET /partial` 片段（前端每 `interval` 秒拉取并原位更新，不丢失页签/搜索/筛选状态）；每次请求重新打开只读连接（`PRAGMA query_only=ON`），无需重启即可看到新数据。默认只允许回环地址，绑定非回环需显式 `--allow-remote`（无鉴权，仅本地使用）。
- 补丁账本进工作台：展示 `agent_patches` 的补丁编号/状态/基线版本/目标文件/最近校验/重打脚本；失效补丁会同时出现在“需要你处理”与“失效补丁”统计卡中。
- 保持零外部依赖、无 CDN、全字段 HTML 转义；静态模式（`--output`/stdout）不发起网络请求，仅保留页签/搜索/筛选交互。

## v1.7 新增：本地环境补丁账本

背景：此前对宿主应用做本地补丁（如千问 5.5.0.349 的 asar 等长原位修复）只存在于临时脚本和口头记录里，应用一升级/覆盖就会静默失效。v1.7 把补丁登记进 ACC，升级或覆盖后由校验自动判定失效并指向重打脚本。

- 数据表 `agent_patches`（`P-n`）：`agent_id`、`name`（同 Agent 内唯一）、`target_path`、`baseline_version`、`version_marker`、`patched_sha256`、`baseline_sha256`、`patch_script`、`rollback_backup`、`idempotent_check`、`status`、`last_check_at`、`last_check_detail`、`note`。
- `acc patch add --agent --name --target [--baseline-version --version-marker --patched-sha256 --baseline-sha256 --patch-script --rollback-backup --idempotent-check --note --format]`：登记后立即校验；省略 `--patched-sha256` 时按当前目标文件计算。
- `acc patch list [--agent]` / `acc patch check [--agent --id]` / `acc patch remove --id`：`check` 为幂等校验，状态为 `verified` / `stale`（目标文件 sha256 不匹配）/ `version_changed`（版本标记缺失或与基线不一致）/ `missing`（目标不存在或不可读）；状态变化才发事件（`patch.verified` / `patch.invalidated`），失效详情附带“请重新执行补丁脚本：…”提示。
- `acc observe qianwen` 每轮扫描自动调用补丁校验，结果返回 `patches_checked` 与 `patches_invalidated`，文本输出以 `[patch:<status>] <id> <name>：<detail>` 提示；`patch.registered` / `patch.removed` 记录登记与移除审计。
- 边界：账本只写本地 ACC SQLite，不读写宿主二进制；校验只比对版本标记与文件 sha256，不自动重打、不自动回滚。

## v1.4 新增：桌面执行器登录自启与值守兜底（DEC-043）

背景：v1.3 解决了“移动端确认即完成 PC 授权与拉起”，但 PC 重启或 `executor serve` 进程被杀后执行器不会自己回来。v1.4 让 PC 在登录时和 `acc daemon run` 每一轮自动把它补齐。

```bash
python acc.py executor autostart enable   # 开启登录自启（Windows: HKCU\...\Run\ACCExecutor；POSIX: ~/.config/autostart/acc-executor.desktop）
python acc.py executor autostart status   # 查看是否开启及登录时实际执行的命令
python acc.py executor autostart disable  # 关闭并删除自启项
python acc.py executor up --quiet         # 自启/脚本用：不输出，失败只写 ~/.acc/logs/executor-autostart.log
```

- 自启命令：`"<venv pythonw.exe>" "<repo>/prototype/acc.py" executor up --quiet`（用 `pythonw.exe` 登录时不弹控制台；注册表 path 可用 `ACC_AUTOSTART_REG_PATH` 覆盖，测试隔离用）。
- `--quiet` 仍走幂等补齐逻辑：已授权才会拉起 serve；未授权静默跳过；失败不抛非零也不弹窗，只追加一行 `<ts> executor up 未执行：<msg>` 到 `~/.acc/logs/executor-autostart.log`。
- 守护兜底：`acc daemon run` 每轮在 sweep 之后调用 `_executor_keepalive`（`reason`：`not_enrolled` / `spawn_disabled` / `alive` / `node_offline` / `node_disabled` / `spawned`），写入心跳 `last_cycle.executor`，非 json 模式打印 `[daemon:<observer>] 桌面执行器进程不在，已补拉 pid=…（node=…）`。
- 自启与兜底只恢复宿主进程，不自动 enroll、不改授权状态；`executor status` 增“登录自启”一行。


## v1.3 新增：桌面执行器自动就绪（DEC-042）

背景：豆包另一会话里用户从移动端批准了 `desktop.task`（AP-2），但 `acc executor act` 仍报“尚未完成 PC 一次性授权”——实时库里没有 Node、没有 enroll、没有 `executor serve`、Python 也缺 pywinauto/Pillow/pywin32。按产品目标，确认应由用户本人在移动端做，PC 侧一次授权应由 ACC 代办。

```bash
python acc.py executor status          # 授权 / 执行器进程（pid 是否存活）/ 桌面依赖是否就绪
python acc.py executor up              # 幂等补齐：登记 Node → 一次性授权 → 后台拉起 serve（--no-spawn 只授权不拉起）
python acc.py executor up --approval AP-x
python acc.py executor revoke          # 撤销 PC 授权
```

- 触发点：`approval reply --reply 批准`（会话文字）、`approval decide --by user`、`approval approve/<token>`（移动审批页 POST）三处；仅当审批为 `desktop.task`、`status=approved`、`decided_by=user` 时触发。Agent 批准、user 拒绝都不触发。
- 自动完成的三件事：① 按审批 scope 前缀登记 Node（`sora:desktop` → `sora`，`status=online`）；② 写 `settings.executor_enrolled_node/at/via`；③ 若 `settings.executor_serve_pid` 不存活，脱离当前进程后台拉起 `executor serve --workdir ~/.acc/executor-out --interval 1`，日志 `~/.acc/logs/executor-serve.log`。事件 `executor.enrolled` / `executor.serve_started` 的 actor 为 `acc`，payload 带 `auto=true, approval=AP-x, via=...`。
- 已授权给别的 Node 时不擅自切换（只打印提示）；开关 `ACC_EXECUTOR_AUTO_PROVISION=0` / `ACC_EXECUTOR_AUTOSPAWN=0` 可关闭（测试库隔离用）。
- 依赖解释器选择：当前解释器 → `~/.acc/executor-venv` → 都缺时告警但继续（`executor status` 会明示“桌面依赖：缺失”）。新机器先 `pip install -r prototype/requirements-desktop.txt`。

## v1.2 新增：控制通道（DEC-041）

```bash
python acc.py control matrix                       # 6 个 Agent 的入口/版本/门禁/能力矩阵
python acc.py control matrix --agent zcode --format json
python acc.py control verify --agent zcode --format json       # v1.5 逐项验证（默认不调用模型）
python acc.py control verify --agent workbuddy --live --format json  # 显式 live 最小调用（受登录/额度门禁限制）

# v1.6 接管续接派发（P0-2）
python acc.py continue plan --handoff H-1 --format json         # 查看将采用的通道（control/wake_command/manual）与原因
python acc.py continue request --handoff H-1                    # 创建续接计划；非 manual 时生成 pending takeover.continue 审批
python acc.py takeover request --handoff H-1 --with-continue    # 同时发起 takeover.execute 与 takeover.continue 两个审批
python acc.py takeover apply --handoff H-1 --approval AP-1 --continue-approval AP-2  # 交付后立即派发已批准续接
python acc.py takeover sweep --format json                      # 批量执行已批准接管，并清扫已批准续接
python acc.py continue list|show --id CT-1 [--prompt]           # 查看续接状态/门禁/回执/提示词
python acc.py continue sweep --format json                      # 只清扫已批准的续接审批（不替用户批准）
python acc.py control plan --agent workbuddy --prompt "继续未完成的三件事" --resume sess_xxx
python acc.py control send --agent workbuddy --prompt "ping" --timeout 60 --format json
python acc.py control cancel --pid 12345
```

- `matrix` 会解析安装根（`--install-dir` → settings → `ACC_<AGENT>_INSTALL` → Windows 卸载注册表），跑一次 `--version` 确认入口可执行，并把 `session_control` 五项能力按证据落库；`--no-probe` 复用上次版本号。
- `verify`（v1.5，方案 C）：默认非 live 只做无模型调用探测——`--version`/`--help` 参数检查、WorkBuddy 双版真实 `--acp` 进程启动并取消、ZCode 真实 `app-server --stdio` 的 `session/list` + `session/lifecycle/getState` 只读握手并取消；`--live` 额外在临时工作目录执行一次最小 headless 调用，只有真实成功才声明 `start/send_message/resume/read_status` 为 `supported`，被登录/模型/额度门禁挡住时保持 `unknown` 并写入门禁证据；结果写入 `adapter_capabilities` 并记 `control.verified` 事件。`acc board` 新增“控制通道能力”表，`unknown`/`unsupported` 显式降级展示。
- 本机非 live 实测（2026-12-22，临时库）：WorkBuddy 双版 `cancel=supported`（真实 `--acp` 进程启动后由 `cancel_pid` 终止），`start/resume/read_status/send_message=unknown`（未做 live 调用，`-p` 已知被登录门挡住）；ZCode `cancel/read_status=supported`（真实 app-server `session/list` 返回 1 个会话、`getState=unloaded` 并成功取消进程），`start/resume/send_message=unknown`（`-p` 缺模型选择）；千问/豆包/TRAE CN 全部 `unsupported`（无公开非 UI 控制入口）。
- `plan` 只打印 argv/环境不执行，用来核对不同 CLI 的参数形态：WorkBuddy `-p` 是布尔开关（提示词在末尾），ZCode `-p <text>` 自带参数（提示词紧跟其后）。
- `send` 真正 spawn 子进程，解析 `--output-format json`，并按 `auth_required`/`model_not_selected`/`quota_exhausted`/`config_missing`/`timeout`/`agent_error` 分类失败原因；这一步不代替各 Agent 自己的登录/选模型门禁。
- 2026-12-21 实测矩阵：WorkBuddy 双版有 CLI（2.185.0 / 2.181.0）但 `-p` 报 `Authentication required`；ZCode 0.18.4 `-p` 报 `Select a model before sending a message`，`app-server --stdio` 可起；千问/豆包/TRAE CN 无非 UI 入口，记 `unsupported`。
## v1.1 新增：首批 6 个 Agent 本地只读观察（DEC-040）

- 首批范围锁定：WorkBuddy（国内版）、WorkBuddy AI（国际版）、豆包桌面、TRAE CN 免费版、千问桌面、ZCode。不把 Codex/Claude Code/OpenCode/Goose/Qwen Code CLI 混入首批。
- `observe first-batch [--format json]`：一次性探测 6 个对象的本地只读数据源，输出 `ready/encrypted/missing/...`、适配器与可用命令；不调用模型、不写外部数据。
- `observe workbuddy-ai`：与国内版共用经过验证的 SQLite+JSONL 观察内核，但使用独立 `agent_id=workbuddy-ai`、`product=WorkBuddy AI`、`adapter=workbuddy-ai-local-v1`，拒绝串库。
- `observe zcode`：只读 `~/.zcode/cli/db/db.sqlite` 的 `session`/`turn_usage`/`model_usage`，结合 `session_runtime_presence` 进程存活检查分类；真实错误轮次（如余额不足）映射为 `needs_takeover/quota_exhausted`。
- `observe qianwen`：只读 `%LOCALAPPDATA%/Qianwen/User Data/qwen-agent/*/projects/*/sessions/sessions.json`、`thread-events.jsonl` 与 `state/logs/qwen-agent.log` 的 `[boot] start() called` 行；`turn_completed(status=error)` 映射为 `needs_takeover`。停止判定综合多维信号：未闭合 turn 的最后事件早于最新 boot（host 重启中断）→ `needs_takeover`/`process_exit`（evidence `interruption_kind=host_restart` + `boot_generation`/`last_boot_at`）；`qianwen.exe` 进程不存在且超过 active 阈值无事件 → `needs_takeover`/`process_exit`（`interruption_kind=process_exit`，可用 `ACC_QIANWEN_PROCESS_ALIVE=0/1` 覆盖探测）；活跃工具声明了 `timeout_ms` 时冻结阈值取 `max(stale_seconds, timeout_ms+30s)`，长工具执行期间保持 `running` 不误判 stale。evidence 同步记录 `prompt_seq`/`terminal_prompt_seq`/`last_tool_name`/`last_tool_status`/`last_tool_timeout_ms`/`active_tools`/`process_alive`/`effective_stale_seconds`。事件文件按 `(size, mtime_ns)` 缓存并用字节偏移增量读取（未写完的半行留到下一轮），daemon/`--loop` 每轮不再全量重读数 MB 事件文件；文件被截断/替换时自动从头重读。
- 豆包与 TRAE CN 的本地会话库探测到非明文 SQLite，未实现本地读取、不做逆向绕过；控制路径仍按既有桌面 UI/AX 边界处理。以上新增均为**只读观察**，不代表会话控制能力已 supported。

## v1.0 新增：个人可用闭环（DEC-039）

- `acc takeover sweep [--work W] [--handoff H] [--session S] [--format json]`：扫描并执行**已由用户批准**且未过期未消费的 `takeover.execute` 审批；每轮先清理过期 pending 审批；单条失败只记 skipped、不影响其他接管；已消费审批不会重放，重复清扫幂等。不创建/修改审批决定。
- `acc daemon run [--source workbuddy|workbuddy-ai|zcode|qianwen|all] [--home ...] [--observer-id ...] [--interval 15] [--once|--max-cycles N]`：跨天值守守护。`--source` 可重复，默认 `workbuddy`；`all` 一次启用四个只读源（WorkBuddy、WorkBuddy AI、ZCode、千问），并可用 `--workbuddy-ai-home/--workbuddy-ai-db/--workbuddy-ai-projects-dir`、`--zcode-home/--zcode-db`、`--qianwen-home/--qianwen-events-dir` 指定各自数据源；多源时每个源使用独立 observer_id（`<base>:<source>`）、独立异常隔离与按源摘要，单个源读取失败不阻塞其它源。默认开启 `--auto-handoff`、`--request-approval`、`--auto-apply`（可用 `--no-*` 关闭）；每轮执行观察扫描（含自动 draft 交接与 pending 审批）+ 执行已批准接管。单实例锁避免重复守护；每轮把心跳/计数/最近一轮结果写入 settings；单轮异常回滚并按指数退避重试，`SIGINT/SIGTERM` 优雅停止并写 `daemon.stopped` 事件。
- `acc daemon status [--observer-id ...] [--format json]`：查看守护状态、PID、累计轮数、最近心跳（超过 `max(120s, 4×interval)` 标 stale）、最近错误。
- `acc board [--work W] [--limit N] [--output board.html] [--format json]`：单文件静态工作台，展示工作项/Attempt/Handoff/Approval/Artifact、Agent、Session、观察层、守护状态与最近事件；CSS 内联、无 CDN/JS、全部字段 HTML 转义、只读生成。
- 安全边界不变：守护只把审批单准备为 `pending`；用户仍必须在会话中明确回复「批准」后执行 `acc approval reply`。`auto-apply` 只消费已经批准的接管审批；v1.6 起还会在**另有已批准 `takeover.continue` 审批**时派发续接（`control` 需 `send_message=supported`；`wake_command` 需 Agent `wake` 能力 + 用户配置的 `wake_command`），未批准不派发、不代登录，门禁失败如实记 `blocked + manual_bridge`。
- 发布说明与验收边界见 `docs/V1_RELEASE.md`。

## v0.14 新增：观察层自动发起接管审批（DEC-038）

- `observe workbuddy --auto-handoff --request-approval`（也支持 `--loop`）：观察到 `needs_takeover` 并生成/复用 draft 交接提案后，自动调用 `acc_takeover.request_takeover(..., auto=True)` 创建 pending `takeover.execute` 审批；每轮先清理已过期审批，单个提案失败不会中断整轮扫描。
- 同一交接包内容（scope + payload 哈希）只自动请求一次：已有 pending/approved 复用；已有 rejected/expired 跳过且不自动重试；不重复堆叠审批单。JSON 输出新增顶层 `takeover_approvals_created/reused/skipped`，每个提案的 `approval` 字段记录 outcome/approval_id/status。
- 仍然只创建 pending 审批，必须在会话中由用户明确回复「批准」后运行 `acc approval reply` 与 `acc takeover apply`；观察层不自动批准、不交付交接包、不创建接手 Attempt、不唤醒外部 Agent。
- `--request-approval` 必须与 `--auto-handoff` 同时使用，单独使用会报错退出。

## v0.13 新增：受控接管执行（DEC-037）

- `takeover request --handoff H-x`：为 `draft` 交接包创建 pending `takeover.execute` 审批，绑定 work/from_attempt/to_agent 与交接包原始 payload SHA256；重复请求复用同一个 pending 审批。
- `takeover apply --handoff H-x --approval AP-x [--session S-x]`：审批已批准、未过期、未消费且指纹/内容哈希匹配时，创建（或复用同目标 Agent 的）running Attempt、把 Work 置为 `in_progress`、交接包置为 `delivered`，并一次性消费审批。目标 Agent 无 active Session 时拒绝并提示先 `acc session register` 或显式 `--session`。
- 不执行唤醒命令、不调用外部 Agent；唤醒仍走独立审批 + `acc wake --execute`。接手方用 `acc resume` 与 `acc handoff ack` 继续。

## v0.12 新增：观察层自动接管提案（DEC-036）

- `observe workbuddy --auto-handoff`（也支持 `--loop`）：观察到 `needs_takeover` 且联动失败 Attempt 后，为 blocked Work 选择可用执行者（`role in executor/both`、非失败 Agent、quota 可用，按 id 确定性）并写入 `handoffs(status='draft')`，事件为 `takeover.handoff_prepared`。
- 无可用执行者时不创建交接包，写 `takeover.unassigned` 事件（含排除原因）；不影响已存在的 running Attempt 联动。
- 默认关闭；不自动交付/唤醒/执行接管，不创建新 Work/Attempt，不写 WorkBuddy 数据源。重复扫描幂等；开关后开启时可对仍 blocked 的失败 Work 补提案。

## v0.11 新增：WorkBuddy 本地只读观察层（DEC-035）

```bash
ACC_DB=prototype/.demo/acc.db \
  python3 prototype/acc.py observe workbuddy --once --observer-id workbuddy-local:local-pc --since-hours 6
```

- 默认数据源为 `~/.workbuddy/workbuddy.db` 与 `~/.workbuddy/projects`；SQLite 以 `mode=ro` 打开，JSONL 首轮只读尾部 256KB（`--max-tail-bytes`），后续按 `observer_file_cursors.offset` 只读新增字节；文件截断自动重置，不完整末行留待下次。
- 身份四元组：`product=WorkBuddy`、`host=local-pc`、`adapter=workbuddy-local-v1`、`data_source=<db path>`；ACC Session 按 `(agent_id, external_ref)` 隔离，不含 WorkBuddy AI 的 `.workbuddy-ai`。
- 分类优先级：JSONL 尾部 `acp-terminal-state`（`end_turn` + assistant completed/error=false → `completed_normal`；`cancelled` / incomplete / error=true → `needs_takeover`）优先于 DB `status`；无尾部终止信号时按 `error/completed/working/active/archived` 分类，`working` 超时只标 `stale`，不自动失败或接管。
- 幂等：观察事件写 `events` 并用 `dedupe_key` + `INSERT OR IGNORE`；重复扫描无新增重复事件。`observer_scans` 记录 `sessions_scanned/files_read/bytes_read/events_emitted/errors`，`llm_calls` 恒为 0。
- Attempt 联动只对**该 ACC Session 已存在的 running Attempt** 生效：`completed_normal` → `delivered` + Work `in_review`；`needs_takeover` → `failed` + Work `blocked` + watch `detected`；`running/stale/idle/closed/unknown` 不动。观察层不自动创建 Work/Attempt，不执行接管。

## v0.10 新增：本地 OAuth 2.1 + 受保护 HTTP MCP（Phase 1，DEC-033）

目标：让外部协调型 Agent（以 ChatGPT 为代表）按标准 OAuth 2.1 接入 ACC，而不是共享管理员身份或使用固定 Bearer Token。当前只做 Sora 本地闭环，**不接公网隧道，未联调真实 ChatGPT 连接器**；完整端点、安全边界与流程见 `docs/MCP_OAUTH.md`。

```bash
python prototype/acc.py oauth serve --host 127.0.0.1 --port 8765
# 另一个终端：
python prototype/acc.py oauth pending --code <授权页一次性配对码>
python prototype/acc.py oauth reply --code <码> --reply "批准" --work W-1
python prototype/acc.py oauth grants
python prototype/acc.py oauth revoke --grant G-1 --reason "不再授权"
```

- 服务同时做内置 OAuth 2.1 AS 与 MCP Resource Server；`serve` 拒绝非 loopback 绑定。标准端点为 `/authorize`、`/token`、`/register`、`/revoke`、`/.well-known/oauth-authorization-server`、`/.well-known/oauth-protected-resource/mcp`（另有别名 `/.well-known/oauth-protected-resource`、`/oauth/consent/{id}`、`/oauth/consent/{id}/status`、`/healthz`）。
- **CIMD 优先**（HTTPS `client_id` 元数据文档，校验 `client_id`/`redirect_uris`/PKCE；防 SSRF、禁重定向、大小/超时限制；元数据变化撤销旧授权）；**DCR 兜底**（`/register` 初始 `pending`，不自动授权）。
- **配对码 + 当前聊天批准**：授权页只展示请求摘要与一次性配对码（无页面批准按钮）；用户在豆包聊天明确回复「批准/拒绝」后，Agent 用 `oauth reply` 记录 `decided_by=user`、`via=chat`。批准时创建/绑定固定 `chatgpt`（`role=coordinator`）Agent 与 grant；未 `--work` 时无可读 Work。刷新授权页会轮换配对码。
- **令牌**：不透明 access/refresh token 仅存 sha256；access 默认 15 分钟、refresh 30 天并轮换；旧 refresh 重放撤销整个 grant 家族；`oauth revoke` 或 `/revoke` 立即失效；每次请求从 grant 读取最新 `allowed_work_ids`。
- **12 个只读工具**：`acc_status`、`acc_agent_list`、`acc_adapter_matrix`、`acc_session_list`、`acc_work_list/show`、`acc_attempt_list/show`、`acc_artifact_list/show`、`acc_handoff_list/show`；按 `core:read/agent:read/session:read/work:read/artifact:read/handoff:read` 校验，越权返回 `insufficient_scope` / `work_not_allowed` 并写 `remote_audit`（不记明文 token）。不提供审批决定、唤醒、Node/桌面执行、验收、产物核验、`session.message` 等写能力。
- **验证**：`python prototype/test_acc_oauth.py -v` 4 个端到端测试通过（24.697s），覆盖 metadata/401、CIMD 全流程、DCR pending→批准、配对码一次性/拒绝、scope 与 Work allowlist、12 工具、refresh 轮换/重放、grant/`/revoke` 撤销、审计与 SSRF 校验。

## 本机 Agent 盘点（v0.5.1，2026-12-21）

目标：把 Sora 等 PC 上已安装的 Agent 应用纳入 ACC 的 Agent/Node 体系，先做**可复核的盘点与登记**，不急着接 ACP/wake。参考了 CC Switch 的注册表/进程/配置目录探测方式、OpenAgents `registry/*.json` 的安装与校验描述、ACP Registry 的 agent 标识；只复用数据结构与探测思路，不复制其代码（许可证与运行栈不同）。

```bash
acc agent discover [--json] [--snapshot scan.json]        # 只读探测：Windows 注册表 + 运行进程 + PATH + 已知安装路径 + 配置目录
acc agent discover --register --node sora                  # 写入当前 ACC 数据库（幂等）
```

- 目录内置 14 个常见本机 Agent 应用：豆包、WorkBuddy、WorkBuddy AI、TRAE CN、Cursor、Qoder、Qoder CN、ZCode、千问、DeepSeek Harness、HireMe AI、Claude Code、Codex、Microsoft Copilot。
- 登记规则：新 Agent 默认 `role=executor`、`formats=manual`、`capabilities=unknown`、`wake_command=NULL`，绑定 `--node`（需已存在）；已存在 Agent 只补全空的 `product`/`node_id` 与「【本地发现】」备注，**不覆盖**已有 `role/capabilities/formats/plan/wake_command`。重复运行幂等，不重复追加事件。
- 版本选择：运行中版本目录（如 WorkBuddy `versions/5.13.1`）> 注册表版本 > CLI 探测版本；只有配置目录、找不到可执行文件/CLI 的应用标为 `config-only`，`--register` 时跳过。
- Sora 首次登记结果（`prototype/.demo-v05/trial.db`）：发现 14 个可运行应用；新增 12 个，补全已有 `doubao`（产品/节点/备注，保留 `reviewer + observe,verify`）与 `workbuddy`（版本更新为 5.13.1，保留 `executor + observe,wake`）。`WorkBuddy` 与 `WorkBuddy AI` 是两个独立 Agent（国内版 `~/.workbuddy` / 国际版 `~/.workbuddy-ai`）。
- 边界：发现只是元数据登记，不代表这些应用已支持 ACP/无头唤醒或已登录可用；未安装应用不登记（例如本机只发现 `.codebuddy` 残留配置目录、无可执行文件，因此未入册）。

## 会话审批（默认授权流程，2026-12-21）

目标：用户不需要点链接或打开网页。Agent 全程在会话里向用户发出授权请求，用户下一条消息直接回复「批准」或「拒绝」，由 Agent 调用 ACC 记账。

```bash
acc approval ask --id AP-6                         # 输出【ACC 授权请求】，由 Agent 发到聊天里
acc approval reply --id AP-6 --reply "批准" --fingerprint <fp>   # 用户明确回复后记录
```

- `approval ask` 展示审批号、任务/动作、作用域、参数、风险、指纹、有效期；不签发链接。
- `approval reply` 只接受明确的肯定/否定词（`批准/同意/通过/approve/yes`、`拒绝/不同意/驳回/reject/no`，忽略句末标点）；含糊回复直接报错，审批保持 pending。
- 记录时固定写 `decided_by=user`、事件 `via=chat`，并把用户回复原文截断写入 `decision_note`。桌面任务授权批准后对任务内多个动作有效，直到 `approval close`、过期或达到动作上限；`wake` 等其他审批类型仍保持一次性消费。
- 安全边界：会话审批是 **Agent 中介** 的模式，ACC 无法密码学证明聊天里的“批准”确实来自用户；它依赖 Agent  忠实引用用户最新、明确的回复，禁止代替用户编造或推断授权。需要更强身份保证时再用备选移动审批链接。

## v0.5 新增：PC 本地桌面执行器（攻克“宿主设备授权”）

目标：豆包移动端请求桌面操控时会出现「前往电脑版操作 / 手机上不支持当前操作」的宿主权限弹窗，ACC 不去模拟或绕过它；改为在 PC 上提供 ACC 自己的受控执行器：**PC 一次授权，之后按任务授权——用户批准一次 `desktop.task`，任务内白名单动作自动执行**。

### 新增命令

```bash
acc executor up                                        # v1.3 幂等补齐：登记 Node → 一次性授权 → 后台启动 serve（用户已批准 desktop.task 后无需再到 PC 确认）
acc executor up --quiet                                # v1.4 自启/脚本静默模式：不输出，失败只写 ~/.acc/logs/executor-autostart.log
acc executor autostart enable|disable|status           # v1.4 登录自启（Windows HKCU\...\Run\ACCExecutor → pythonw acc.py executor up --quiet）
acc executor enroll --node sora --confirm-pc           # PC 本机一次性授权（运维入口；常规由用户批准 desktop.task 后自动完成）
acc executor status                                    # 授权状态 / 生效中的任务授权 / 排队动作 / 最近执行记录
acc executor act --approval AP-x --action desktop.click --payload '{"x":470,"y":279}'  # 任务内动作排队
acc executor serve [--once] [--workdir prototype/.acc-executor]  # PC 本地执行器（轮询或只跑一轮）
acc executor revoke                                    # 撤销 PC 授权
acc approval request --work W-x --agent workbuddy --action desktop.task \
  --scope sora:desktop --payload '{"task":"领取签到额度","actions":["desktop.click"],"max_actions":5}' --risk high
acc approval close --id AP-x --reason "任务完成"       # 提前结束任务授权并取消排队动作
```

### 任务级授权（`desktop.task`）与安全约束

- 旧的单动作 `desktop.screenshot/click/type_text/press_key` 审批请求被拒绝，必须用 `desktop.task` 一次申请整个任务。任务策略 JSON 只允许 `task`、`actions`、`max_actions`：`task` 省略时取工作项标题；`actions` 默认全部白名单动作，必须是白名单非空子集；`max_actions` 默认 20，范围 1–100。规范化策略参与动作指纹。
- `desktop.task` 未指定 `--expires-at` 时默认 30 分钟后过期；批准后任务内动作由 `executor act` 排队，`executor serve` 自动执行；任务授权不因单个动作被消费，但只允许 user 本人批准（Agent 不能代批）。
- `executor act` / `executor serve` 会校验：任务授权 `approved`、`decided_by=user`、未关闭、未过期、指纹匹配、作用域属于当前已 enroll 的 Node、动作在白名单且在任务 `actions` 内、动作 payload 合法、累计动作数未超过 `max_actions`。
- 任务结束：`approval close` 手动关闭（取消排队动作）；达到 `max_actions` 且无排队动作时自动关闭；过期自动落为 `expired` 并取消排队动作。关闭/过期后不能再排队。
- 白名单仅四个：`desktop.screenshot`（可带 `region`）、`desktop.click`（`x/y/button/double`）、`desktop.type_text`（`text`，剪贴板粘贴）、`desktop.press_key`（`keys`）。不执行任意 shell / 可执行文件。
- 执行器记录每个动作 `executor_runs`（`EX-n`：queued/running/succeeded/failed/cancelled）与事件 `executor.queued/executed/failed`、`approval.task_closed/task_expired`。
- v1.3 起，用户本人对 `desktop.task` 的批准即视为 PC 侧一次性授权，ACC 自动 `enroll` 并拉起 `executor serve`（DEC-042）；`executor enroll --confirm-pc` 保留为显式运维入口；`executor serve` 未授权或 Node 离线/禁用时拒绝运行。移动审批页保留为备选并简化为两个按钮：左红「拒绝」、右绿「批准」；任务与动作仍写入数据库和事件，供 CLI/审计核对。
- 依赖：`python -m pip install -r prototype/requirements-desktop.txt`（pywinauto / Pillow / pywin32；核心 `acc.py` 仍只依赖标准库）。运行 `executor serve` 的进程需要处于可访问交互式桌面的 Windows 用户会话。

### 安全边界（v0.5 仍然很薄）

- 这是 **ACC 自己的本地执行通道**，不是让豆包宿主把它的设备权限授予 ACC；若某动作必须用宿主自己的会话/工具，仍受宿主权限约束。
- PC 一次性授权是本地 CLI 显式命令 + 本地 SQLite `settings` 记录；同一 Windows 用户下的进程可以改库，不是强隔离。更强边界需要独立 Windows 服务账号、设备配对证书和代码签名。
- 仍未做：设备配对/二维码、TLS/mTLS、公网 relay、自动推送、真实手机宿主装载验证、窗口白名单/前台校验、多显示器与 DPI 适配测试。

## v0.4 新增：移动审批桥

目标：让手机侧（豆包移动版或其他宿主）**不必回到 PC 点授权**，也能对 Sora/PC 上的具体动作做本人审批；不先做原生 App。

### 新增命令

```bash
acc bridge serve [--host 127.0.0.1] [--port 8766]
acc approval link --id AP-1 [--ttl 60] [--base-url http://<电脑LAN-IP>:8766] [--format text|json]
```

`acc approval link` 只对 `pending` 审批签发链接；链接包含 `approval_id + token_id + nonce + fingerprint + expires_at`，用本机 HMAC-SHA256 签名，并写入 `approval_tokens` 表。它只在本机 CLI 使用，**不加入 MCP 工具列表**，避免把审批能力回传给发起请求的 Agent。

### 手机页面与状态机

- `GET /approve/<token>`：只展示审批详情（动作/作用域/指纹/风险/过期/说明），不消费 token；手机浏览器/邮件扫描器预览不会误批准。
- `POST /approve/<token>`：本人点击“批准本次动作 / 拒绝”，服务端校验 HMAC、过期、一次性、审批状态与动作指纹，再调用与 CLI 相同的 `decide_approval()`；`decided_by=user`、事件记录 `via=mobile` 与 `token_id`。
- 同一链接再次提交、篡改签名、换指纹、过期 token 均失败；已批准/已拒绝/已过期审批不能签发新链接。
- `acc wake --execute` 的约束不变：审批必须是 `approved`、未过期、未消费，且目标 Agent/work/能力/命令/Node/配额都满足。

### 安全边界（v0.4 仍然很薄）

- 默认只监听 `127.0.0.1`；局域网手机访问需显式 `--host 0.0.0.0`，并且只应在可信 Wi-Fi/私有网络使用，**不要直接暴露公网**。需要跨网络时先走 Tailscale/Headscale 或隧道，并补 TLS。
- 当前身份是“持有签名链接的本人”，还没有设备配对/设备证书/二次确认；链接被转发等于审批权被转发。v0.4 只把链接发给本人，不写入普通日志。
- HMAC 密钥优先取 `ACC_BRIDGE_SECRET`；未设置时持久化在本地 ACC 数据库的 `settings` 表中。本机同用户进程可以读取数据库，因此这不是隔离恶意本机 Agent 的强边界。
- 审批页不执行任何命令；执行仍由 `acc wake --execute` 或 Sora Node Executor 完成。真正的桌面授权（例如豆包宿主的“前往电脑版操作”弹窗）不受 ACC 控制，ACC 只能把具体动作纳入审批流。
- 尚未做：设备配对/二维码、按设备 token、TLS/mTLS、E2E、公网 relay、自动推送（ntfy/微信/飞书）、真实手机宿主装载验证。

## v0.3 新增：MCP 壳与远程宿主入口

目标：让“有手机端的宿主 Agent / 云主机 Agent（控制方）”通过 MCP 调用 ACC 的少量协调工具，而不把完整 CLI 或任意 shell 暴露出去。

### 复用而非自写

| 组件 | 许可证 | 在 v0.3 中的角色 |
|---|---|---|
| 官方 MCP Python SDK（`mcp`） | MIT | `acc_mcp.py` 用 `MCPServer` 暴露工具；`acc_host.py` / 测试用 `Client` 走协议 |
| Supergateway（`npx -y supergateway`） | MIT | 把 `acc_mcp.py` 的 stdio 包装成 Streamable HTTP，自带 `--apiKey` 与 `--tools` 白名单 |
| ACC `acc.py` | 本项目 | 仍是唯一内核；MCP 工具只通过子进程调用它，不复制状态机 |

没有手写 MCP JSON-RPC、SSE/Streamable HTTP 会话、Bearer 校验或工具白名单；协议实现全部来自上述上游。

### 暴露的 10 个窄工具

只读/入口：`acc_status`、`acc_resume`、`acc_agent_list`、`acc_approval_list`、`acc_wake_list`。
写入/受控动作：`acc_work_create`、`acc_approval_request`、`acc_approval_decide`、`acc_node_heartbeat`、`acc_wake`。

不暴露：完整 CLI、`events` 全量日志、任意 shell、`agent wake-config`（唤醒命令只能由用户在本机配置）。审批与唤醒仍受 v0.2 内核的角色、风险、动作指纹、过期和一次性消费约束。

### 本机回环试运行

```powershell
# 1) 安装官方 MCP SDK
python -m pip install -r prototype/requirements.txt

# 2) 启动网关（token 自定；只监听 127.0.0.1）
$env:ACC_MCP_TOKEN = "换成你的随机 token"
npx -y supergateway --stdio "python prototype/acc_mcp.py" `
  --outputTransport streamableHttp --host 127.0.0.1 --port 8765 `
  --apiKey $env:ACC_MCP_TOKEN `
  --tools acc_status --tools acc_resume --tools acc_agent_list `
  --tools acc_approval_list --tools acc_wake_list --tools acc_work_create `
  --tools acc_approval_request --tools acc_approval_decide `
  --tools acc_node_heartbeat --tools acc_wake

# 3) 用宿主替身客户端调用
python prototype/acc_host.py --url http://127.0.0.1:8765/mcp --token $env:ACC_MCP_TOKEN tools
python prototype/acc_host.py --token $env:ACC_MCP_TOKEN status
python prototype/acc_host.py --token $env:ACC_MCP_TOKEN approvals --status pending
```

Windows 上如果 `--stdio` 的 Python 路径含空格，Supergateway 容易拆坏引号：写一个无空格的 `.cmd` 包装脚本（内容为 `@echo off` + `python "完整路径\acc_mcp.py" %*`），把该 `.cmd` 路径传给 `--stdio`。

### 安全边界（v0.3 仍然很薄）

- 默认只监听 `127.0.0.1`；**不要把 `--host 0.0.0.0` 暴露到公网**。个人远程先走 Tailscale/Headscale 等私有网络，再评估 frp/cloudflared；设备配对、TLS/mTLS、E2E 尚未实现。
- `--apiKey` 是单一共享 Bearer token，不是按设备/角色区分的身份；token 泄漏等于拿到这 10 个工具。需要更强身份时先在网关前加私有网络/反向代理鉴权。
- `acc_approval_decide` 可以 `by=user` 远程批准，但**高风险审批仍只能由本人明确确认**；宿主 Agent 不得替用户“默认点同意”。
- `acc_wake --execute` 仍然只执行用户在本机预先配置的 `wake_command`，且需要已批准未消费的审批、在线 Node、`wake` 能力和可用配额。
- v0.3 没有做：Sora Node 主动出站连接/自建 relay、手机 App 配对、ACP `session/request_permission` 桥接、真实手机宿主（豆包移动版）装载验证、云主机 Agent 值守。

### 本机回环试运行记录

2026-12-21 用本机 `127.0.0.1:8765` + Supergateway + `acc_host.py` 走通了“节点心跳 → 创建工作项 → 发起审批 → 用户批准 → 远程读取状态/接手包”的闭环，并以 WorkBuddy 每日签到作为真实桌面任务；**用户实际检查确认两个 WorkBuddy 均未签到成功**，界面上的「今日已领取/已签到」文案不能当作到账凭证。详见 [`trials/workbuddy-checkin-2026-12-21/README.md`](../trials/workbuddy-checkin-2026-12-21/README.md)。

## v0.9 新增：真实对象验证与真实交接试验

对应 `docs/DECISIONS.md` DEC-030；完整报告见 [`trials/v09-real-objects-2026-12-21/REPORT.md`](../trials/v09-real-objects-2026-12-21/REPORT.md)，矩阵快照见 [`docs/ADAPTER_MATRIX.md`](../docs/ADAPTER_MATRIX.md)。

- **真实对象能力（豆包 + WorkBuddy AI 5.12.5）**：逐项实测 `session.list / session.read / session.send / session.resume / session.cancel / result.read`，均在 `adapter matrix` 中按证据声明 supported。WorkBuddy AI 的发现/读取走本地 SQLite `sessions` + JSONL（包含 `providerData.rawUsage` Token），发送/取消/恢复走桌面 UI 自动化；豆包全部走桌面 UI/AX。`codebuddy` CLI 独立运行认证失败，未绕过；两者均**没有拿到稳定原生会话 API**。
- **真实交接 `logslice`**：Agent A（WorkBuddy AI）运行 100.2s 后由 Stop 按钮中断，留下 `core.py`/`cli.py`/`tests/test_core.py` 与 1 个失败用例；ACC 保存产物、快照并生成 `H-1`/`.acc/resume.md`。Agent B（新会话 profile `workbuddy-ai-b`）读取 resume 后仅修测试、补 CLI 测试、更新 README，未重写 core/cli；**35 tests OK**，独立验收 **23/23**。人工对照分支 B2 用 428 字符人工整理 prompt，**30 tests OK**，独立验收 **23/23**。
- **对照指标**：人工状态内容搬运 **0 vs 1 次**（164 字符路径指令 vs 428 字符、3 段状态搬运）；首次有效修改 **49.875s vs 77.394s（约 -35.6%）**；重复实现 A 已完成单元 **0 vs 0**；但总时长 135.3s vs 107.9s、total token **1,265,184 vs 612,439（约 2.07 倍）**、requests 25 vs 12、tool calls 39 vs 18。主因是 B 额外建任务清单、检查 ACC 项目/同级 `repo-manual`，以及 `.acc/resume.md` 中 ACC 命令提示引起探索；**交接减负成立但 Token 开销仍需优化**。
- **试验台账**：本地运行库（不随公开仓库分发；W-1 done、H-1 verified、A-1 failed、A-2 delivered、ART-1..9、能力声明 40 条）；能力证据 `evidence/capabilities_*.json`、矩阵 `evidence/matrix_v09.json`、用量 `evidence/agent_*_usage.json`、验收 `evidence/acceptance_*.json`、回归 `evidence/regression_v09.txt`。

### v0.9 lean resume 复测（Token 成本优化，DEC-031）

针对 v0.9 暴露的交接 Token 约 2.07 倍问题，按方案 2 将 `acc resume` 改为默认 `lean`、保留 `--profile full` 兼容完整证据；完整报告见 [`trials/v09-resume-lean-2026-12-21/REPORT.md`](../trials/v09-resume-lean-2026-12-21/REPORT.md)。

```bash
acc resume --work W-1                 # 默认 lean（操作方命令/仓库外路径/任务清单诱导已移除）
acc resume --work W-1 --profile full  # 兼容旧版完整证据
acc resume --work W-1 --write <仓库目录>  # 写入 <仓库目录>/.acc/resume.md（默认 lean）
```

- `lean` 仅保留工作目录内相对路径产物并记录 `artifacts_omitted`；不输出操作方 `acc handoff/attempt/status/approval/resume/route` 命令、仓库外绝对路径与 `snapshot:` 提示；去掉上一执行者自述块；显式写入“接手执行约束”（只改工作目录、不建任务清单、不读目录外、不调用交接命令行、不重做已有模块）。
- 真实 WorkBuddy AI 5.12.5 Agent B 复测（同一 `logslice` 基线，初跑）：**16 requests / 655,388 tokens**，较 v0.9 B（25 / 1,265,184）**-36.0% 请求、-48.2% Token**，比人工对照 B2（612,439）仅高 7.0%；15 次工具调用、**0 次 TaskCreate/TaskUpdate**（v0.9 B 为 39/12）；首次有效修改 **30.881s**（v0.9 B 49.875s，-38.1%）；仍 0 重复实现（core/cli sha 与起点一致）。
- 初跑单测 29 tests OK；独立验收首轮 22/23（验收脚本硬性要求 README 标题精确为 `## Usage examples`，B 写了 `## Usage`，内容已有完整用法示例），一次 60 字符 follow-up 改标题后 **23/23**。计入 follow-up 共 **18 requests / 757,810 tokens**，仍较 v0.9 B **-28.0% 请求、-40.1% Token**；但该宿主一次极短 follow-up 也花 102,422 tokens，说明把精确验收条件前置写入交接包仍重要。
- 复测台账与证据：`trials/v09-resume-lean-2026-12-21/`（`REPORT.md`、`evidence/agent_b_usage.json`、`evidence/comparison_v09_lean.json`、`evidence/b_final_diff.patch`、`evidence/regression_v09_lean.txt`）；真实/模拟边界：桌面 UI 自动化发送、本地 JSONL 核算 Token，不是原生会话 API。

### v0.9 验收前置与最小读取集复测（DEC-032）

针对 lean 初跑仍存在的 `Glob`、读取包入口/smoke 测试、额外演示命令以及验收精确措辞导致 follow-up 的问题，把机器可判定的验收条件与最小读取集前置到工作项/交接包；完整报告见 [`trials/v09-lean-minread-2026-12-21/REPORT.md`](../trials/v09-lean-minread-2026-12-21/REPORT.md)。

```bash
acc work create --title "..." --goal "..." --acceptance "..." --reviewer acc-verifier \
  --acceptance-check "运行 `python -m unittest discover -s tests -v` 退出码 0 且全部测试通过" \
  --acceptance-check "README.md 精确包含 `## Usage examples` 且不得出现 `not implemented`"
acc handoff prepare --work W-1 --from-attempt A-1 --to-agent workbuddy-ai-c \
  --next-action "..." --verify-cmd "python -m unittest discover -s tests -v" \
  --acceptance-check "补充的可判定条件" \
  --file-to-read README.md --file-to-read logslice/cli.py --file-to-read tests/test_core.py
acc resume --work W-1 --write <仓库目录>
```

- `work_items` 新增 `acceptance_checks`（旧库由 `ensure_columns` 自动迁移）；`handoff prepare --acceptance-check` 缺省继承工作项 checks 并与传入值去重合并，`--file-to-read` 只接受仓库内相对路径（拒绝绝对路径/盘符/`..`）。
- `lean resume` 输出“验收细则（必须逐条满足）”“最小读取集”两节，并明确约束：不列目录/递归搜索；只读相关文件；不读 `__init__.py`/`__main__.py`/smoke/无关测试（除非它就是修改目标）；除 `verify_cmd` 外不跑演示或额外验证命令；验收命令修改前后各跑一次。`full` 兼容展示两节。
- 真实 WorkBuddy AI 5.12.5 Agent B 同 `logslice` 基线复测：**8 requests / 358,633 tokens、0 follow-up、独立验收首轮 23/23、27 tests OK**；较 v0.9 B（25 / 1,265,184）**-68.0% 请求 / -71.65% Token**，较人工对照 B2（12 / 612,439）**-33.33% / -41.44%**，较上一轮 lean 初跑（16 / 655,388）**-50.0% / -45.28%**。
- 工具调用 9 次（Read 4 = resume + 最小读取集 3 文件；Bash 2 = 验收命令修改前后各一次；Edit 2；Write 1），无 Glob、无包入口/smoke 读取、**0 次 TaskCreate/TaskUpdate**；`logslice/core.py` 与 `logslice/cli.py` sha256 与接手前一致。首次有效修改 61.139s（因先跑基线测试，比 lean 初跑慢），总时长 92.167s（仍低于 v0.9 B 135.3s 与 B2 107.9s）。
- 复测台账与证据：`trials/v09-lean-minread-2026-12-21/`（`REPORT.md`、`evidence/resume_lean.md`、`evidence/agent_b_usage.json`、`evidence/comparison_v09_minread.json`、`evidence/retest_acceptance.json`、`evidence/b_final_diff.patch`、`evidence/regression_v09_minread.txt`）。

## v0.8 新增：Agent 两层能力（宿主驱动层默认 + 可选独立 API Agent 层）

对应 `docs/DECISIONS.md` DEC-029；设计与安全边界详见 [`docs/AGENT_LAYERS.md`](../docs/AGENT_LAYERS.md)，实测见 [`trials/v08-agent-layers-2026-12-21/REPORT.md`](../trials/v08-agent-layers-2026-12-21/REPORT.md)。

### 1. 两层状态

```bash
acc agent layers [--format json] [--api-key-env ENV] [--model M] [--base-url URL]
acc adapter matrix --format json   # 含 agent_layers 摘要，version=0.8
```

- **宿主驱动层 hosted（默认）**：豆包等宿主经 Skill / MCP / CLI 驱动 ACC；ACC 是确定性协调内核，不调用模型、不需要 API Key，模型成本归宿主。
- **独立 API Agent 层 standalone_api（显式启用）**：`status=configured|unconfigured`；只显示 `api_key_present` 布尔值、模型、脱敏 `base_url`、环境变量名，不显示 key 值。

### 2. 显式运行独立 API Agent

```bash
export ACC_API_KEY="..."               # 只从环境变量读取；CLI 不提供明文 --api-key 参数
export ACC_API_MODEL="<模型名>"
export ACC_API_BASE_URL="https://api.openai.com/v1"   # 可选；默认 OpenAI 兼容地址；HTTP 仅允许本机回环
acc agent run --prompt "查看 W-1 当前状态，必要时发起审批请求" --work W-1 [--format json]
acc agent run --prompt - --max-steps 6 --timeout 60 --agent acc-standalone
```

- 只有显式 `acc agent run` 才发起模型调用；未配置时非 0 退出、不写运行/调用记录。`--max-steps` 默认 6（1–20）；输出 JSON 含 `run_id/status/steps/model_calls/tool_calls/tokens/final/error`。
- 独立 Agent 默认 `acc-standalone`（自动登记：`managed_by=acc`、`formats=api`、`role=executor`、`capabilities=unknown`，记 `agent.registered`）。
- 工具白名单 10 个（子进程调用同一 `acc.py`，不直接写库）：`acc_status`、`acc_resume`、`acc_work_list`、`acc_agent_list`、`acc_approval_list`、`acc_handoff_show`、`acc_work_create`、`acc_approval_request`、`acc_attempt_progress`、`acc_attempt_artifact`。**不提供** `acc_approval_decide`、`acc_work_accept/reject`、`acc_artifact_verify`、`acc_executor_act`、`acc_wake`、`acc_agent_wake_config`、任意 shell；模型即使请求也会被运行时拒绝并记 `agent.tool_denied`。只能发起 pending 审批；进度/产物工具还要求 Attempt 归属当前独立 Agent（再叠加 fence 校验）。
- 审计与计量：`agent_runs`（RUN-n：status=completed|failed|max_steps、steps、tool_calls、prompt/completion/total_tokens、脱敏 base_url、api_key_env、error、起止时间）与 `model_calls`（每次 HTTP 调用：status=ok|http_error|network_error|invalid_response、http_status、tokens、latency_ms、脱敏 error）；事件 `agent.registered`/`agent.run.started`/`agent.tool_called`/`agent.tool_denied`/`agent.run.completed`/`agent.run.failed`。API Key 不落库、不打印、不入事件；错误信息脱敏 key 与 `sk-*` 模式。
- `acc metrics report` 从 `model_calls` 动态统计 `model_calls_total` 与 `token_usage_total`（无独立调用仍为 0），并输出 `standalone_runs`。

### 3. 真实/模拟/未验证（v0.8）

- **真实**：`acc agent layers` / `acc agent run` 本机运行时；真实子进程工具调用；SQLite 记录、事件、metrics 动态统计；真实 HTTP 客户端访问本机回环假服务（含 401 失败路径）与全库 key 扫描脱敏验证。
- **受控模拟**：端到端测试的模型服务为测试内 `ThreadingHTTPServer` 假 OpenAI 兼容服务（脚本化 tool_call/final/401），**不是真实外部模型**；未用真实 API Key 联调。
- **未验证**：真实外部 API 服务商兼容性/计费/流式；真实 key 配置下的端到端任务；多模型路由与预算上限。Sora 全量 33 tests OK / 1 skip（170.7s）；云主机 vm 干净归档全量 33 tests OK / 1 skip（94.4s）。

## v0.7 新增：能力边界矩阵 + Agent 失效接续闭环 + 成本度量（议题 #2）

对应 `docs/DECISIONS.md` DEC-028 与 `docs/ADAPTER_MATRIX.md`；实测报告见 [`trials/v07-continuity-2026-12-21/REPORT.md`](../trials/v07-continuity-2026-12-21/REPORT.md)。

### 1. 四层能力边界矩阵（默认 unknown，supported 必须附证据）

```bash
acc adapter matrix [--agent claude-code] [--format json]
acc adapter declare --agent <id> --layer session_control --capability start --state supported --evidence "真实调用日志/产物"
acc adapter probe --agent claude-code --live --format json   # 只有真实成功并拿到 session_id 才声明 supported
```

- 四层：`node_remote`（Node 桌面白名单执行）、`agent_integration`、`session_control`、`handoff`。`adapter matrix` 另单独展示 ACC 交接内核与 Node 远程执行，避免把“远程能截屏”当成“能控制原生 Agent Session”。
- Sora 实测：本机发现 14 个 Agent 应用；Claude Code `--live` 因未登录返回 `no_credential`、token=0、耗时 0.921s，所以仅 `agent_integration.discover=supported`，`session_control.start=unknown`，其余能力 unknown（证据 `native-probe.json` / `matrix-claude-code.json`）。
- 受控测试适配器（仅演示 DB）：`worker-a`/`worker-b` 的 `session_control.start`、`worker-b` 的 `handoff.receive/continue`、`doubao` 的 `handoff.verify_handoff` 有真实执行证据；**不是原生商业 Agent**。

### 2. Agent 失效检测与接续

```bash
acc attempt watch --attempt A-1 --pid <执行进程PID> --heartbeat-timeout 30
acc attempt heartbeat --attempt A-1 --fence 1 [--note "..."]     # 或 attempt progress 自动刷新
acc attempt monitor --work W-1 [--heartbeat-timeout 30] [--format json]  # 一次扫描 process_exit / session_closed / agent_unresponsive
acc attempt diagnose --work W-1 --format json
acc attempt fail --attempt A-1 --fence 1 --reason <agent 失效原因> --detail "..."
acc incident record --kind network_unreachable|acc_service_fault --work W-1 --detail "..."  # 网络/ACC 故障不标记 Agent failed
acc incident list [--work W-1]
```

- `monitor` 检出后把 Attempt 落为 failed/blocked，写 `failure.detected`（source=`process_probe|session_state|heartbeat_timeout`）；`diagnose` 给出分类与 `is_agent_failure`：网络断开/Node 离线/ACC 服务故障归为 `network`/`acc_service`，**不会**用 `attempt fail` 给 Agent 记失败。
- 修复了 `diagnose` 在 running Attempt 且存在 open incident 时被误判为 healthy 的问题；`attempt fail` 对 `network_unreachable`/`acc_service_fault` 明确拒绝并提示改用 `incident`。

### 3. 交接增强、证据门与连续性报告

```bash
acc handoff prepare --work W-1 --from-attempt A-1 --to-agent worker-b \
  --constraint "不要重写 slugify" --decision "只追加 word_count" --snapshot-path <项目目录> \
  --next-action "..." --verify-cmd "..."
acc handoff question --id H-1 --question "接手方追问" --asker worker-b
acc artifact verify --id ART-x --by <reviewer> --note "依据"
acc work accept --work W-1 --agent <reviewer> --note "结论"   # 存在 handoff 时必须已有 ≥1 个 verified 产物
acc continuity report --work W-1 [--format md|json]
```

- 交接 JSON/Markdown/resume 渲染 constraints / decisions / snapshot；目标 Agent `handoff.receive != supported` 时明确警告“不宣称目标 Agent 已能自动接续”。
- `work accept` / `handoff verify` 强制证据门：有 handoff 时至少要有一个 `verification=verified` 产物，否则报错“交接确认 ≠ 完成”。
- `continuity report` 输出失效/检测时间与延迟、交接准备/续接耗时、失败到验收总耗时、失败后人工介入数（工作项级 `actor=user` 且非审批事件）、handoff 追问数、重复劳动核验、产物/交接验证与最终结果。
- 演示实测（`demo_v07.py`，受控执行器）`REPORT.json`：result=accepted、duplicate_work_avoided=true、manual_interventions_after_failure=0、handoff_questions=0、artifacts_verified=[ART-3,ART-4]、`VERIFY_OK slugify=3/3 word_count=3/3`；failure_to_handoff_prepare=1.0s、failure_to_resume=2.0s、handoff_delivery=1.0s、total_failure_to_accept=6.0s（秒级时间戳；未采真人对照样本）。

### 4. 成本/流量度量（诚实边界）

```bash
acc metrics sample --component core|core-supervisor|node|node-supervisor --pid <PID> --note "..."
acc metrics report [--format json]
acc usage record --agent <id> --source zcode.session_usage --adapter zcode-app-server --host ZCode \
  --model <model> --prompt-tokens 600 --completion-tokens 400 --cost 0.5 --confidence reported \
  --dedupe-key <唯一键> [--evidence '<json>']
acc usage list [--agent <id>] [--work W] [--limit 50] [--format json]
acc usage summary [--agent <id>] [--format json]
acc usage sync --agent zcode [--format json]      # v1.5 从 ZCode app-server session/usage 只读同步
```

- v0.7 时 `metrics report` 报告 `model_calls_total=0`、`token_usage_total=0`；v0.8 改为从 `model_calls` 动态统计——默认宿主驱动层仍不调用模型，只有显式 `acc agent run` 的调用/token 才计入。v1.5 新增 `host_usage` 表与 `acc usage record/list/summary/sync`：宿主 Agent 自身 token/额度/成本单独记录（`source`/`adapter`/`confidence`/`evidence`/`dedupe_key`），未知字段存 NULL、无记录 Agent 在汇总中标 `unknown`，**不按 0 计**；`metrics report` 的 `host_usage` 字段与文本输出同步展示。`usage sync --agent zcode` 通过 ZCode app-server `session/list` + `session/usage` 只读采集真实 token（本机实测 1 个会话 `totalTokens=2142335`、`confidence=reported`、`cost=null`），重复同步幂等、累计值变化更新同一行。资源样本为跨平台进程累计 CPU 平均值（非瞬时）与 RSS；Core `traffic_counters` 按 UTC 小时桶累计请求数与 JSON payload 字节（不含 HTTP/TLS 头），并保存 Node 上报的 `poll_interval_s`。
- v0.7 实测（详见 `trials/v07-continuity-2026-12-21/RESOURCE_COST.md`）：vm Core 26.0 MB / 运行 354s 平均 CPU 0.61%（冷启 78s 为 0.82%）；Core supervisor 8.6 MB / 0.04%；Sora Node 42.6 MB / 运行 319s 平均 CPU 0.60%（冷启 11.9s 为 3.01%）；Node supervisor 17.5 MB / 0.01%；2s 轮询实测约 0.56 请求/s、payload ≈110 B/s（≈0.40 MB/h，不含 TLS/HTTP 头）。

### 5. 真实/模拟/未验证（v0.7）

- **真实**：`acc.py`/`acc_continuity.py` 全部命令；`demo_v07.py` 真实子进程执行、SIGKILL 终止 worker-a、PID 探针检出 process_exit、文件系统交接包/resume、独立验证脚本、数据库事件/耗时记录；Core↔Node v0.7 部署实测（Node 上报 `poll_interval_s=2.0`、Core traffic 增长）；Claude Code `--live` 真实探测得到 `no_credential`。
- **受控模拟/测试替身**：`acc_worker.py` 是自写的确定性测试执行器（非商业 Agent、零 LLM）；演示中的 `worker-a/b` 与验收动作由 harness 驱动；没有真实原生商业 Agent Session 被控制或接续。
- **未验证/未实现**：Claude Code/Codex/WorkBuddy 等原生 Session list/read/send/resume/cancel；真实 ACP adapter；真人对照交接样本；Tailscale/Headscale/frp 固定入口（仍是 Pinggy 临时隧道）；多 Node 执行器授权。

## v0.6 新增：常开部署架构（Core + Node 主动出站 + mTLS + 进程守护）

对应路线图缺口 2 与 `docs/DECISIONS.md` DEC-027；部署操作见 [`deploy/README.md`](../deploy/README.md)。

### 1. Core：云主机常驻中继（唯一真相源）

- `acc core init-tls --tls-dir <dir> [--san DNS:...|IP:...] [--force]`：调用系统 `openssl` 生成私有 CA 与服务器证书；CA 含 `CA:TRUE,keyCertSign,cRLSign`，服务器证书 SAN 默认含 `localhost/127.0.0.1/acc-core.local` 及临时隧道域名 `*.run.pinggy-free.link / *.lhr.life / *.trycloudflare.com`。
- `acc core pair-code --node <id> --name <名> --platform windows|linux|macos [--ttl 600] [--format json]`：生成一次性 8 位配对码（只存 sha256，TTL 30–3600s）。
- `acc core serve --host 127.0.0.1 --port 8787 --tls-dir <dir>`：HTTPS 服务；`GET /v1/health` 无认证；`POST /v1/pair` 用配对码 + 服务器 TLS 校验签发客户端证书；`/v1/node/me`、`/v1/node/heartbeat`、`/v1/node/poll`、`/v1/node/jobs/<run_id>/result` 全部强制 mTLS 客户端证书，且证书 DER sha256 必须匹配 active 记录。
- `acc core status` 查看节点/凭据/已登记执行器；`acc core revoke --node <id>` 立即撤销客户端证书并清掉该 Node 的执行器授权。
- Core 轮询只在任务级 `desktop.task` 仍 approved/未关闭/未过期/指纹匹配/作用域属于该 Node、动作在白名单且未超 `max_actions` 时才下发；结果回传幂等，写 `executor.executed/failed` 并在达到上限且无排队动作时自动关闭任务授权。

### 2. Node：Sora 主动出站（无入站端口）

- `acc node pair --core https://<host:port> --ca-cert <ca.crt> --node sora --name SORA --platform windows --pair-code <8位码> --state-dir <dir> --confirm-pc`：校验服务器证书主机名与返回指纹后换取客户端证书；必须显式 `--confirm-pc`（PC 本机一次性授权，写入 `node.json` 并同步 Core `executor_enrolled_node`）。
- `acc node remote-status --state-dir <dir>`：用 mTLS 查询 Core 中的本 Node 状态。
- `acc node agent --state-dir <dir> --workdir <dir> --interval 2 [--once]`：主动出站循环（心跳 + poll + 执行 + 回传），不监听端口；每轮在 Node 本地再次校验 `confirm_pc`、动作属于 `allowed_actions` 与 `EXECUTOR_ACTIONS`、payload 合法，再复用 `acc_executor.execute()` 执行 `desktop.screenshot/click/type_text/press_key`；回传失败重试 3 次；收到 401/403（证书撤销）以退出码 2 退出，supervisor 不再拉起。

### 3. 进程守护与实测

- `acc_supervise.py --name <名> --log-dir <dir> -- <命令...>`：子进程崩溃后 2s→30s 指数退避重启，写 `<name>.log/.pid/-supervisor.pid`；退出码 2 不重启；SIGTERM/SIGINT 先终止子进程再退出。
- 2026-12-21 实测（云主机 Core + Pinggy raw TCP 隧道 + Sora Node）：mTLS 配对成功、无证书 401、配对码一次性、缺 `--confirm-pc` 拒绝；Node 心跳持续在线；Core 排队 `desktop.screenshot` 后 Node 约 0–2s 内领取执行，产物 `C:\Users\<user>\.acc\node-out\EX-1-screenshot.png`（1920×1080，196,845 字节），任务 `max_actions=1` 自动关闭；击杀 Core/Node 子进程后 supervisor 自动拉起并自动重连；`core revoke --node sora` 后 `remote-status` 401。该测试用 `desktop.task` 审批是 CLI 写入的部署自检夹具（明确标注非真实用户会话批准），真实流程仍走会话文字批准。
- 测试：`test_acc.py::TestAlwaysOnDeployment.test_core_node_mtls_pair_dispatch_and_revoke`（需 `openssl`，Windows Sora 无 openssl 时 skip，云主机运行）；覆盖无证书 401、配对、配对码复用/缺确认拒绝、remote-status、心跳、任务审批、mTLS poll/result、幂等重复回传、DB/事件与 revoke 后 401。

## v0.2 新增：Node / Approval / Wake

对应“多 Agent 协调 + 远程操控 + 云主机 Agent 控制”的三个问题，但只做本地可验证薄片。

### 1. Node：执行节点

- 表 `nodes`：`id / name / platform / endpoint / status / capabilities / last_seen_at / note`。
- 命令：`node register`、`node heartbeat`、`node bind --node <N> --agent <A>`、`node list`、`node show`。
- 语义：Node 代表 Sora / 云主机等执行宿主；`heartbeat` 只更新状态与 `last_seen_at`，**不自动超时判离线**；v0.2 不发起任何网络连接。
- `agents.node_id` 绑定宿主 Agent；`agent add --node` 或 `node bind` 都可设置。

### 2. Approval：审批中介

- 表 `approvals`：`id / work_id / attempt_id / agent_id / requested_by / action / scope / risk / fingerprint / status / expires_at / decided_by / decided_at / proof_type / proof_ref / consumed_at / consumed_by`。
- 命令：
  - `approval request --work W --agent A [--requested-by B] --action "..." --scope "..." [--risk low|medium|high] [--expires-at ISO] [--attempt A-1 --fence 1]`
  - `approval list [--work W] [--status pending|approved|rejected|expired|all]`
  - `approval show --id AP-1`
  - `approval decide --id AP-1 --decision approve|reject --by user [--fingerprint <fp>] [--note "..."]`
- 约束：
  1. 默认指纹是对 `work_id / attempt_id / agent_id / action / scope / risk / expires_at` 的规范化 SHA-256 前 16 位；决定时传入 `--fingerprint` 可防止“批准被套到另一个动作”。
  2. 只有 `pending` 能决定；过期审批在 list/show/resume/status/decide 时自动落为 `expired`。
  3. `--by user` 为本人；Agent 审批人必须 role=`reviewer`/`both`，且不能是目标 Agent 或 `requested_by`；`risk=high` 只能由 `user` 决定。决定时记录 `proof_type`：`user_cli`（本机 CLI）、`mobile_link`（移动审批链接，`proof_ref` 记 token_id）、`chat_reported`（宿主 Agent 转述用户文字回复）、`agent_reviewer`（reviewer Agent）；`approval show` 会展示来源类型。按 DEC-044，会话文字回复即视为用户本人审批，`proof_type` 仅用于审计区分来源，不降低 `chat_reported` 的审批效力。
  4. 批准**一次性消费**：`wake --execute` 启动时写入 `consumed_at/consumed_by`，重复使用会被拒绝。
  5. `resume` 会把待审批放在最前并给出 `approval decide` 入口；`status --work` 显示审批与唤醒记录。

### 3. Wake：唤醒适配器

- 表 `wakes`：`id / node_id / agent_id / work_id / approval_id / status / command / exit_code / output / started_at / ended_at`。
- 命令：
  - `agent wake-config --id A --command "codex exec ..."`（**只能由用户配置**，请求方不能内联传命令）
  - `wake --agent A [--work W] [--node N]`：默认只生成 `planned` 记录与提示，**不启动进程**；
  - `wake --agent A --work W --approval AP-1 --execute [--timeout 60]`：执行。
  - `wake --list [--work W] [--agent A]`
- `--execute` 必须同时满足：
  1. 有已批准、未过期、未消费、目标 Agent 与工作项匹配的 `--approval`；
  2. Agent 能力声明包含 `wake`（默认 unknown，不能猜）；
  3. Agent 已由用户配置 `wake_command`；
  4. Node（若绑定/指定）状态不是 `offline/disabled`；
  5. Agent `quota_state` 不是不可用状态。
- 执行结果（成功/失败/超时）写入 `wakes` 与事件日志；失败不自动重试。

## v0.1 相对 v0 的优化（保留）

1. **补齐正常验收路径**：`work accept` / `work reject`；验收人校验且不能自验；`handoff verify` 为等价路径并增加门槛。
2. **产物登记 ≠ 已核验**：`verification=registered/verified/rejected`；`artifact verify/list`；交接包与 status 标注核验状态。
3. **Agent 能力默认未知**：`capabilities=unknown`，验证后显式声明；`route` 提示未验证。
4. **配额感知路由**：`agent quota`；`route` 过滤不可用执行者；派单/唤醒拒绝不可用 Agent。
5. **接手入口**：`acc resume --work W [--profile lean|full] [--format json] [--write DIR]`，默认 `lean` 约 1–2 KB（只给接手所需最小信息，不含操作方命令与仓库外路径）；`--profile full` 保留完整证据；可写 `.acc/resume.md`。
6. **交接包三字段**：`entry_commit / next_action / verify_cmd`。
7. **结构化小步进度**：`attempt progress --done/--next/--blocked`。
8. **被动工作区快照**：`acc snapshot` 由协调层记录 git HEAD / dirty / diffstat。
9. **轻量迁移**：旧库自动补列/补表。

### 明确没做的（避免把协调成本变成执行成本）

- 不做完整事件溯源重放、不做全量 transcript 搬运。
- 不要求每个小步都调用 ACC；只保留与正常工程习惯重叠的里程碑记录。
- 不引入 Temporal/Restate 等运行时、不引入重型多角色框架；只借语义（见 `docs/RESEARCH_OPEN_SOURCE.md`）。
- v0.2 不做远程传输、设备配对、中继、E2E、MCP 壳；v0.3 只用 MCP SDK + Supergateway 补了 MCP 壳与本机回环远程入口；v0.4 补了本机 HTTP 移动审批桥（签名单次链接），真实跨公网传输/设备配对/中继/TLS/E2E 仍后置。

## 演示场景（demo.sh）

1. 登记三个免费套餐 Agent。
2. 创建工作项 W-1；WorkBuddy-1 开 External 会话 S-1、A-1（fence=1），小步进度 + 半成品产物 + `snapshot`。
3. 用户贴回额度提示 → `attempt fail --reason quota_exhausted` + `agent quota --state exhausted`。
4. `route` → `handoff prepare` → `resume --write`。
5. WorkBuddy-2 接手（A-2，fence=2）→ deliver → inbox → ack → 推进 → complete。
6. 栅栏演示：旧执行者迟到写入被拒绝。
7. 豆包 `artifact verify` + `work accept`；最终 `status` / `events`。
8. **v0.2**：登记 Sora Node、心跳、绑定 WorkBuddy-2、声明 `wake` 能力、配置本地唤醒命令。
9. 新建 W-2：先 `wake` 生成计划（不启动进程）→ `approval request` 由 doubao 代手机宿主请求唤醒 WorkBuddy-2 → `resume` 显示待审批。
10. 用户 `approval decide --by user` 批准（一次性）→ `wake --execute` 执行并输出结果；重复使用同一审批被拒绝（防重放）。
11. `status --work W-2`、`wake --list`、`events --work W-2` 查看审批/唤醒/事件。

## 哪些是真实的，哪些是模拟的

- **真实**：`acc.py` 全部逻辑与命令、豆包侧的所有读写、示例产物文件、v0.2 唤醒命令的本地子进程执行；v0.3 的 MCP stdio 测试、MCP 壳经 Supergateway 在本机回环暴露、`acc_host.py` 经官方 MCP Client 调用；v0.4 的本地 HTTP 移动审批桥（签名链接、GET 展示、POST 本人批准、单次/过期/指纹校验）；v0.6 的云主机 Core ↔ Sora Node 真实跨网络 mTLS 配对、心跳、远程白名单截图、任务自动关闭、进程被杀自动重启重连与撤销（经 Pinggy raw TCP 临时隧道，均在两台真实环境执行并由测试/数据库/日志核对）；v0.7 的真实子进程终止/PID 探针/文件交接/独立验证演示、Core 流量计数与 `poll_interval_s` 上报、Claude Code `--live` 未登录探测（不存在外部 Agent 或 LLM 调用）；v0.8 的两层状态/独立 Agent 工具循环/审计与 metrics 动态计数（端到端模型服务为本机假 OpenAI 兼容 HTTP 服务，不是真实外部模型）；v0.9 对豆包与 WorkBuddy AI 5.12.5 的真实桌面/本地接口操作与五项 Session 能力实测、真实 `logslice` 任务的 A 中断→ACC 交接→B 接续→独立验收，以及与人工交接分支 B2 的 Token/耗时对照（操作代理经桌面 UI 自动化执行；具体证据见 `trials/v09-real-objects-2026-12-21/`）；以及两轮同基线 Token 复测（lean 初跑与验收前置/最小读取集，共 3 次真实 WorkBuddy AI B 会话，证据见 `trials/v09-resume-lean-2026-12-21/` 与 `trials/v09-lean-minread-2026-12-21/`）。
- **模拟/受控替身**：WorkBuddy-1/2 的进度、产物、确认与失效信号由演示脚本以“用户代为登记”的方式写入；演示脚本里的 Node 心跳是手工命令，演示里的“Sora”只是本地 SQLite 中的节点记录，唤醒命令在本机执行（v0.6 的真实跨网络 Node 见上，不在此模拟范围内）；v0.3 的“远程宿主”是 `acc_host.py` 替身，不是真实手机 App；v0.4 的“手机审批”若仅在电脑浏览器/脚本中验证，也只是本机客户端模拟，不冒充真实手机已完成；v0.7 的 `acc_worker.py` 是确定性受控测试执行器，演示中的 worker-a/worker-b 不是原生商业 Agent，不能据此宣称已接管 Claude Code/Codex/WorkBuddy 等真实会话；v0.8 独立 API 层的端到端测试使用本机假 OpenAI 兼容服务，不冒充真实厂商 API 联调。
- 因此 v0.2/v0.3/v0.4 证明的是：**状态机、安全约束、MCP 传输封装与单次移动审批链接可以按预期工作**；v0.6 证明真实跨网络 Core↔Node mTLS 与受控桌面执行可行；v0.7 证明 ACC 自身的四层边界声明、失效检测、交接/续接/验收证据门与耗时/成本度量在受控执行器上闭环可行；v0.8 证明默认宿主层保持零模型调用，独立 API 层在同内核/白名单/审计约束下可独立完成只读查询、pending 审批发起与自有 Attempt 留痕（假 API 服务验证）；v0.9 证明豆包与 WorkBuddy AI 的真实会话五项能力可经桌面 UI/本地只读路径操作，ACC 能保存真实开发任务的中间状态并让接手 Agent 完成续接与独立验收，但当前仍是 UI 自动化桥接而非稳定原生 API，且交接 Token 成本高于人工对照。跨公网固定入口、真实手机宿主装载、稳定原生商业 Agent API 适配、真实外部模型 API 兼容性仍需单独验证。

## 对应哪些决策

| 决策 | 在原型里的体现 |
|---|---|
| DEC-009 工作连续性中枢 | 只有工作项、尝试、交接、产物；没有任务拆解 |
| DEC-010 双重身份 | 协调面 = CLI/事件/交接/审批；Agent 面 = `SKILL.md` + `doubao` 以 skill 身份接入 |
| DEC-011 Managed / External | `sessions.managed_by`；External 会话的 route 明确不可同会话换模型 |
| DEC-014 Attempt / Handoff / Artifact / Effect | `fence` 防迟到写入；Handoff 四态；Artifact 区分 registered/verified；Intent 幂等键，`unknown` 不重试 |
| DEC-016 免费套餐基线 | 三 Agent 均 `plan=free`；`quota_exhausted` 为一等公民；route 含配额过滤与 `wait_for_reset`；零 API Key |
| DEC-017 单内核双入口 | `acc.py` 即内核 CLI；`SKILL.md` 是 Skill 入口；v0.3 的 `acc_mcp.py` 是 MCP 入口，内部仍调用同一内核 |
| DEC-018 协调净收益约束 | `resume` 精简入口、被动 `snapshot`、里程碑级 `--done/--next/--blocked`、不搬运 transcript、不引入重型引擎 |
| DEC-019 知情的接手方 + 盲额度的失效方 | 接手方主动 `resume` 拉取；失效方不负责临终交接；交接包由协调方从登记产物/快照拼装 |
| DEC-020 v0.2 Node / Approval / Wake | `nodes`、`approvals`、`wakes` 表与命令；动作指纹、角色/风险/过期约束、一次性审批、受控唤醒 |
| DEC-021 v0.3 远程传输与部署拓扑 | 已落地部分：官方 MCP SDK + Supergateway 的 remote MCP 入口（本机回环验证）、`acc_host.py` 宿主替身；出站 Node/relay、设备配对与 E2E 仍待后续 |
| DEC-026 v0.5.1 本机 Agent 盘点 | `LOCAL_AGENT_CATALOG` + `agent discover` 只读探测注册表/进程/PATH/配置目录并幂等登记；能力保持 unknown，不自动配置 wake |
| DEC-027 v0.6 常开部署 | `acc_core.py`（HTTPS/mTLS Core）、`acc_node_agent.py`（Node 主动出站 pair/agent）、`acc_supervise.py`（守护）、`deploy/`；任务级审批/白名单不变，截图等实测见 `deploy/README.md` |
| DEC-022 v0.4 移动审批桥 | `acc bridge serve` 本地 HTTP H5 审批页；`acc approval link` 签发 HMAC 签名、单次、短时、绑定动作指纹的 `/approve/<token>`；只在本机 CLI 签发，不加入 MCP 工具；审批后仍需 `wake --execute` 消费；设备配对/TLS/公网 relay 后置 |
| DEC-028 v0.7 能力矩阵与接续闭环 | `acc_continuity.py` + `acc.py` 包装：`adapter matrix/declare/probe`、`attempt watch/heartbeat/monitor/diagnose`、`incident`、handoff constraints/decisions/snapshot、verify 证据门、`continuity report`、metrics/traffic、`poll_interval_s`；`acc_worker.py` + `demo_v07.py` 真实受控闭环 |
| DEC-029 v0.8 Agent 两层能力 | `acc_agent_runtime.py` + `acc.py`：`agent layers`、`agent run`（OpenAI 兼容 API 最小 Agent loop + 10 工具白名单 + Attempt 归属校验 + API Key 脱敏）；`agent_runs`/`model_calls` 审计；`metrics report` 动态 token 计数；`adapter matrix` 附 `agent_layers`；默认宿主驱动层仍零模型调用 |
| DEC-030 v0.9 真实对象验证 | 豆包/WorkBuddy AI 五项 Session 能力实测与证据化声明（`trials/v09-real-objects-2026-12-21/`）；真实 `logslice` 交接 `W-1/H-1/A-1/A-2`、独立验收与人工对照；矩阵/报告见 `docs/ADAPTER_MATRIX.md` 与同目录 `REPORT.md` |
| DEC-031 v0.9 lean resume | `resume` 默认 `lean`、`--profile full` 兼容；过滤仓库外/绝对路径产物、移除操作方命令与自述块、显式接手约束；复测 `trials/v09-resume-lean-2026-12-21/` |
| DEC-032 v0.9 验收前置与最小读取集 | `work create --acceptance-check`、`handoff prepare --acceptance-check/--file-to-read`、`work_items.acceptance_checks` 旧库迁移；`lean resume` 输出验收细则/最小读取集并禁止额外探索/演示命令；复测 `trials/v09-lean-minread-2026-12-21/` |

## 设计细节：为什么用 `--fence` 而不是“最后写入获胜”

每个 Attempt 的 `fence` 等于它在该工作项里的序号。执行者每次写状态都要带 `--fence`，不匹配就被拒绝；Attempt 一旦 failed/delivered 也不再接受写入。这样旧进程（哪怕还活着）无法覆盖新接手者的状态——这是 ACC 在“多 Agent 接力”里最核心的防错手段。

## 局限与下一步

- **v1.0 的边界（诚实说明）**：`daemon` 的跨天稳定性用 `--once`/`--max-cycles`、单实例锁、心跳与单轮异常退避测试验证，尚未做真实 24h+ 墙钟长跑；`board` 静态模式是只读快照，`board serve`（v1.8）是仅回环、无鉴权、只读的本地页面服务（不是多用户 Web 后台，也不能在页面上执行审批/接管等写操作）；`daemon` 只执行已批准的接管（`takeover.execute`），不代用户批准，也不执行 `wake_command`（仍需独立 wake 审批）；固定公网 HTTPS 入口与真实 ChatGPT/豆包自定义连接器宿主装载仍待用户提供固定 tunnel/域名凭据后联调。
- **固定入口尚未实测**：v0.6 已通过 Pinggy raw TCP 临时隧道（60 分钟租约、重连换端口）验证 Core↔Node 的 mTLS 协议栈，但尚未在真实 Tailscale/Headscale/frp 账号上验证固定入口；Pinggy 不能作为生产入口。
- **设备身份已按 Node 证书落地，其他入口仍是共享 token/签名链接**：`/v1/node/*` 使用私有 CA 签发的 mTLS 客户端证书（可撤销），v0.3 MCP 远程入口仍是 Bearer token，v0.4 移动审批桥仍是签名链接；尚无移动端 UI/真实手机宿主 App，也无 HARP 式对等签名。
- **单 PC 执行器授权与结果回传边界**：`executor_enrolled_node` 仍为单值，多 Node 需后续拆分；结果回传 at-most-once（回传连续失败时 Core 侧动作停留 `running`），截图等产物仍在 Node 本机。
- **移动审批桥尚未公网化**：默认 127.0.0.1，局域网需显式 `--host 0.0.0.0` 且依赖可信 Wi-Fi；没有 TLS、自动推送、设备配对与撤销列表。
- **真实对象 Session 接入仍是 UI/本地只读桥接**：v0.9 已实测豆包与 WorkBuddy AI 的发现/读取/发送/恢复/取消，但 WorkBuddy AI 的发送/取消/恢复依赖桌面 UI 自动化（`codebuddy` CLI 独立运行认证失败、本地端口不是会话 API），豆包全部依赖桌面 UI/AX；尚无稳定原生 API / ACP adapter，UI 版本或窗口状态变化会使适配失效；豆包无 Token 用量接口，WorkBuddy AI `verify_handoff` 未验证。
- **v0.9 交接成本对照暴露新的开销（已由 lean resume 与验收前置/最小读取集优化）**：v0.9 ACC 分支首次有效修改快 27.519s、人工搬运 0 vs 1 次，但 total token 约 2.07 倍（1,265,184 vs 612,439）、requests 25 vs 12、tool calls 39 vs 18；主因是 B 额外任务管理、检查 ACC 项目/同级副本以及 `.acc/resume.md` 中命令提示引发探索。v0.9 lean 复测（DEC-031）将 ACC 分支初跑降到 16 requests / 655,388 tokens（较 v0.9 B -36.0% / -48.2%，较人工 B2 +7.0%），TaskCreate/TaskUpdate 为 0、首次修改 30.881s；计入一次 README 标题措辞 follow-up 为 18 / 757,810 tokens（仍 -28.0% / -40.1%）。v0.9 验收前置/最小读取集复测（DEC-032）进一步降到 **8 requests / 358,633 tokens、0 follow-up、独立验收首轮 23/23**（较 v0.9 B -68.0% / -71.65%，较 lean 初跑 -50.0% / -45.28%）；仍需在豆包等其他宿主与更长任务上复测。
- **失效信号半自动**：v0.7 已有 PID 探针、心跳超时、session closed 与 incident 分类，但无磁盘级持久化轮询守护（`attempt monitor` 是一次性扫描），也未采真人对照交接样本；交接耗时是秒级精度。
- **只验证受控测试执行器**：`acc_worker.py` 是确定性脚本（零 LLM），不是外部 Agent；不能把 `demo_v07.py` 的 accepted 当作原生商业 Agent 能力证据。
- **MCP 壳只覆盖 10 个窄工具**：没有暴露完整 CLI、会话/尝试/产物登记与 `events`；需要这些操作时仍走本机 CLI 或 Skill。
- **独立 API Agent 层只验证到本机假服务**：v0.8 未使用真实外部模型 API 凭据联调，不保证各家 OpenAI 兼容实现差异（工具调用格式/流式/计费）；独立层不自动拆分/调度工作项、不自动批准，尚无预算上限/多模型路由；真实外部 API 联调列为后续。
- **还没有自动失效信号**：免费套餐下 WorkBuddy 是 External，失效信号靠用户粘贴或宿主 Agent 按 `SKILL.md` 主动调用。
- **事件日志仍非完整事件溯源**：是“带事件日志的本地状态管理”，尚无全量重放重建投影。
- 数据库暂为单文件 SQLite，未做并发/迁移版本表。