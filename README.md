# Agent Command Center

面向异构 AI Agent 的工作连续性、资源调度与跨 Agent 接续协调系统。

## 3 条命令上手

仓库自带零安装入口（Windows 用 `.\acc.cmd` 或 `.\acc.ps1`，macOS/Linux 用 `./acc`，自动找本地 Python，无需全局安装）：

```powershell
.\acc.cmd observe qianwen --repo . --brief   # 按仓库过滤千问会话，输出 ≤800 字符状态简报
.\acc.cmd handoff from qianwen --repo .      # 一条命令合成接手摘要（改动/验证/未提交/下一步）
.\acc.cmd handoff resume --repo .            # 默认只读 L0 交接索引；细节用 handoff fetch <section>
```

## 项目定位

Agent Command Center（ACC）协调多个独立 Agent、模型与执行会话，重点处理单个 Agent 难以独立解决的跨执行者问题，例如执行恢复、模型资源切换、会话接续和上下文交接。

ACC 不重复实现外部 Agent 已经能够独立完成的专业执行能力。项目处于产品定义、架构设计与最小原型阶段，尚未确定最终技术栈；可运行原型见 [prototype/](prototype/README.md)（Python 标准库单文件 + SKILL.md，默认宿主驱动层零 LLM 调用；v0.8 起可选显式启用独立 API Agent 层；v0.9 完成豆包与 WorkBuddy AI 真实对象验证；v1.11/v1.12 增加项目级自动交接包、记忆校验与输入指纹自动刷新；v1.13 增加运行态轻记忆与项目入口自动注入；v1.14 增加零安装根入口、千问→接手摘要一条命令、`observe qianwen --brief` 与交接包 L0/L1/L2 按需拉取）。

ACC 具有**双重身份**（DEC-010）：

- **协调系统**：面向外部 Agent 与会话的控制平面（登记、观察、存活判定、交接、资源切换、审计）。
- **Agent**：自身可被调用、有记忆、有决策、有工具、有权限边界的智能体，以同伴身份参与协作（Skill / MCP / 对等协议 / 团队同事等形态）。

## 文档导航

- [原型 ACC v0.11：WorkBuddy 本地只读观察层（自动发现 + 增量游标 + 规则分类 + Attempt 联动；叠加 v0.10 本地 OAuth MCP、v0.9 真实对象验证）](prototype/README.md)
- [v0.11 WorkBuddy 本地观察层试验报告（只读 SQLite/JSONL、零 LLM 调用、事件幂等、stale 不自动接管）](trials/v11-workbuddy-observer-2026-12-21/REPORT.md)
- [v0.10 本地 OAuth 2.1 + 远程 MCP 接入说明（内置 AS/RS、CIMD 优先 + DCR 兜底、配对码 + 聊天批准、12 个只读工具、本地启动/边界，以及 ChatGPT Secure MCP Tunnel 试点）](docs/MCP_OAUTH.md)
- [v0.9 真实对象验证与交接试验报告（2026-12-21，豆包/WorkBuddy AI 五项能力实测 + logslice A→B 交接 + 人工对照指标）](trials/v09-real-objects-2026-12-21/REPORT.md)
- [v0.9 lean resume Token 成本复测报告（2026-12-21，默认 lean / 兼容 full；初跑 16 req / 655,388 tokens，含一次 follow-up 18 / 757,810）](trials/v09-resume-lean-2026-12-21/REPORT.md)
- [v0.9 验收前置与最小读取集复测报告（2026-12-21，accepted-checks / files-to-read；真实 WorkBuddy AI B 一次通过 23/23，8 req / 358,633 tokens，0 follow-up）](trials/v09-lean-minread-2026-12-21/REPORT.md)
- [v0.8 Agent 两层能力设计（hosted 默认零模型调用 + 可选 standalone_api 白名单/审计/密钥卫生）](docs/AGENT_LAYERS.md)
- [v0.8 实测与交付报告（2026-12-21，两层冒烟 + 本机假 OpenAI 兼容服务端到端 + Sora/vm 全量 33 tests OK / 1 skip）](trials/v08-agent-layers-2026-12-21/REPORT.md)
- [v0.7 能力边界与 Adapter 矩阵（四层分开、默认 unknown、证据规则）](docs/ADAPTER_MATRIX.md)
- [v0.7 实测与交付报告（2026-12-21，受控测试执行器端到端闭环 + 原生 CLI 探测 + 资源流量）](trials/v07-continuity-2026-12-21/REPORT.md)
- [v0.6 常开部署指南（云主机 Core / Sora Node / TLS 与配对 / 进程守护）](deploy/README.md)（`python3 prototype/test_acc.py`、`python3 prototype/test_acc_mcp.py`、`bash prototype/demo.sh` 可直接跑）
- [v0.3 试运行（2026-12-21）：远程 MCP 链路 + WorkBuddy 每日签到](trials/workbuddy-checkin-2026-12-21/README.md)（本机回环 Supergateway + `acc_host.py` 走通创建工作项/审批/验收；**WorkBuddy 实际未签到成功**，界面文案不代表到账）
- [ACC v0 首次试用评估报告（内部工具项目，已脱敏）](docs/ACC_V0_TRIAL_ASSESSMENT_2026-12-20.md)（评估 ACC 是否真正发挥跨 Agent 协调与接续作用；原始试用记录与运行库不随公开仓库分发）
- [调研：ACC 的双面——协调系统与 Agent](docs/RESEARCH_DUAL_ASPECTS.md)
- [代码复用与移植清单](docs/CODE_REUSE_PLAN.md)
- [讨论归档：ACC 的职责边界与核心价值](docs/DISCUSSION_LOG.md)
- [产品需求文档](docs/PRD.md)
- [架构设计草案](docs/ARCHITECTURE.md)
- [路线图](docs/ROADMAP.md)
- [技术与产品决策记录](docs/DECISIONS.md)
- [开源参考调研（2026-12-20，含 v0.2 远程/审批、v0.4 移动审批增补）](docs/RESEARCH_OPEN_SOURCE.md)

## 当前讨论基线

- **Agent 面（DEC-017，经 DEC-029 修订）**：单内核、双层——第一层是默认的**宿主驱动层**（Skill + MCP + CLI，由豆包等宿主驱动，ACC 零模型调用、不需要 API Key）；第二层是显式启用的**独立 API Agent 层**（`acc agent run`，OpenAI 兼容 API + 窄工具白名单 + 同内核审批/fence/审计，不需要其他宿主；API Key 只从环境变量读取、不落库不打印）。
- **免费套餐基线（DEC-016）**：所有被协调 Agent 与 ACC 自身按免费套餐权限设计——不假设付费/企业权益（TRAE CLI、OpenAPI、AI 同事等），ACC 不自备 LLM API Key；额度耗尽是常态。首批 Managed 目标为 Codex CLI（ChatGPT Free），豆包 CLI 视免费可用性而定，TRAE 降为 External-only（人工桥接 / Skill 推送）。
- 外部 Agent（首批为 Codex CLI 与豆包工作（豆包 CLI）；TRAE、Cursor 随后）承担可独立完成的专业任务。
- ACC 的核心资产是工作状态的持久化与失效转移，不重复外部 Agent 的规划与执行能力（DEC-009）。
- ACC 同时按“协调系统 + Agent”两个方面建设（DEC-010）。
- **协调净收益约束（DEC-018）**：协调开销必须低于它避免的返工与人工搬运；默认由协调层被动快照/拼装交接包，执行方只在里程碑留痕，不搬运全量 transcript；以“首次有效修改成本”检验交接质量。
- **交接语义（DEC-019）**：失效方知情但额度不可知，不负责临终交接；接手方知情并主动 `acc resume` 拉取；交接包由协调方从可核验产物事后拼装；验收路径为 `work accept / work reject`。
- **v0.2 远程薄片（DEC-020）**：新增 Node / Approval / Wake 三个本地可验证对象——节点登记与心跳、动作指纹审批（角色/风险/过期约束、一次性消费）、受控唤醒（默认只计划，执行需已批准审批 + `wake` 能力 + 用户配置命令 + 在线 Node）。
- **v0.3 MCP 入口（DEC-021 已落地部分）**：`acc_mcp.py` 用官方 MCP Python SDK 暴露 10 个窄工具，`acc_host.py` 用官方 MCP Client 走 Streamable HTTP + Bearer token；Supergateway（MIT）负责 stdio ↔ Streamable HTTP、API Key 与工具白名单。目前只在本机回环验证；Tailscale/Headscale/frp、真实手机宿主、Sora Node 出站连接与设备配对仍后置。
- **v0.4 移动审批桥（DEC-022）**：`acc bridge serve` 提供本机 H5 审批页；`acc approval link` 签发 HMAC 签名、单次、短时、绑定动作指纹的 `/approve/<token>` 链接。GET 只展示，POST 才由本人批准/拒绝，复用 CLI 同一审批内核；链接只在本机 CLI 签发、不加入 MCP 工具。默认 127.0.0.1，局域网需显式 `--host 0.0.0.0`；设备配对、TLS、公网 relay 仍后置。
- **v0.5 PC 本地桌面执行器（DEC-023 / DEC-024 / DEC-025）**：不模拟、不绕过豆包宿主设备权限弹窗；改为 PC 上一次性 `executor enroll --confirm-pc` 授权 ACC 本地执行器。桌面授权按**一次任务**申请（`approval request --action desktop.task --payload '{"task":"...","actions":[...],"max_actions":N}'`），默认用**会话审批**：Agent 发 `approval ask` 的授权请求，用户文字回复「批准/拒绝」，Agent 用 `approval reply` 记账（via=chat）。批准后任务内白名单动作由 `acc executor act --approval AP-x --action desktop.* --payload ...` 排队，`executor serve` 自动执行，任务授权不因单个动作被消费；任务可 `approval close` 提前关闭、默认 30 分钟过期、达到动作上限自动关闭。白名单仅 screenshot/click/type_text/press_key，不执行任意 shell，复用 pywinauto/Pillow/pywin32。
- **v0.6 常开部署架构（DEC-027）**：云主机常驻 `acc core serve`（HTTPS + mTLS 中继，私有 CA、一次性配对码、客户端证书指纹与撤销，SQLite 仍是唯一真相源）；Sora Node 运行 `acc node agent` 主动出站心跳/轮询/回传，不监听入站端口；远程桌面动作仍受 `desktop.task` 任务级批准、白名单、上限与有效期约束；`acc_supervise.py` 负责崩溃重启。已通过 Pinggy raw TCP 临时隧道完成跨云主机↔Sora 实测（配对、心跳、远程截图、自动关闭、杀进程自动重启重连、撤销 401）；生产固定入口建议 Tailscale/Headscale 或 frp，移动端 UI 仍待后续。
- **v0.7 能力边界与失效接续（DEC-028，议题 #2）**：新增 `adapter matrix/declare/probe` 把 Node 远程执行、原生 Agent 接入、Session 控制、跨 Agent 交接四层分开（默认 unknown，supported 必须附证据）；`attempt watch/heartbeat/monitor/diagnose` 基于 PID/心跳/session/Node 在线度检出 Agent 失效并分类，网络/ACC 自身故障只记 `incident` 不归咎 Agent；`handoff prepare` 支持约束/决策/快照，`work accept`/`handoff verify` 要求至少一个 verified 产物，`continuity report` 汇总失效到验收的耗时/人工介入/追问/重复劳动；Core 记录 `poll_interval_s` 与请求/流量计数，`metrics sample/report` 跨平台采样资源并报告零模型调用；受控测试执行器 `acc_worker.py` + `demo_v07.py` 真实跑通闭环（明确不是原生商业 Agent）；Sora 本机 Claude Code `--live` 探测因未登录 `no_credential`，原生 Session 控制能力仍标 unknown。详见 `docs/ADAPTER_MATRIX.md` 与 `trials/v07-continuity-2026-12-21/`。
- **v0.8 Agent 两层能力（DEC-029）**：`acc agent layers` 查看两层状态；默认宿主驱动层不调用模型；显式 `acc agent run --prompt ...` 才由 ACC 调用用户配置的 OpenAI 兼容 API（`ACC_API_BASE_URL`/`ACC_API_KEY`/`ACC_API_MODEL` 或 `--model`/`--base-url`/`--api-key-env`），默认 Agent `acc-standalone`，工具白名单 10 个（只读查询、工作项登记、发起 pending 审批、归属当前 Agent 的 Attempt 进度/登记产物），禁止审批决定/验收/产物核验/桌面执行/唤醒/任意 shell；`agent_runs`/`model_calls`/events 审计、`metrics report` 动态统计 token 调用；API Key 不落库不打印。端到端验证用本机假 OpenAI 兼容服务，未使用真实外部 API 凭据联调（诚实边界见 `docs/AGENT_LAYERS.md` 与 `trials/v08-agent-layers-2026-12-21/REPORT.md`）。
- **v0.9 真实对象验证（DEC-030）**：在 `trials/v09-real-objects-2026-12-21/` 对豆包与 WorkBuddy AI 5.12.5 逐项实测 Session 发现/读取/发送/恢复/取消并声明能力矩阵；真实 `logslice` 开发任务由 Agent A 部分实现后中断，ACC 保存产物与交接包，Agent B 读取 `.acc/resume.md` 继续完成，独立验收 23/23（35 tests OK），人工对照同任务 23/23（30 tests OK）。对照：人工状态内容搬运 0 vs 1 次、首次有效修改 49.875s vs 77.394s（约 -35.6%）、重复实现均为 0，但 total token 1,265,184 vs 612,439（约 2.07 倍），交接减负仍需优化。**接口边界**：两者发送/取消/恢复依赖桌面 UI 自动化，WorkBuddy AI 另有本地 SQLite+JSONL 只读，豆包用 AX；未取得稳定原生会话 API，详见 `docs/ADAPTER_MATRIX.md` 与 `trials/v09-real-objects-2026-12-21/REPORT.md`。
- **v0.9 lean resume Token 复测（DEC-031）**：`acc resume` 默认 `lean`（只留目录内相对产物与接手约束，移除操作方命令/仓库外路径/自述块），`--profile full` 保留完整证据。真实 WorkBuddy AI Agent B 同 `logslice` 基线初跑 16 requests / 655,388 tokens（较 v0.9 B -36.0% / -48.2%，较人工对照 B2 +7.0%）、15 次工具调用且 0 次 TaskCreate/TaskUpdate、首次有效修改 30.881s（-38.1%）；单测 29 tests OK，独立验收首轮 22/23（验收脚本精确要求 README 标题 `## Usage examples`，B 写 `## Usage`），一次短 follow-up 改标题后 23/23；计入 follow-up 共 18 / 757,810 tokens（仍 -28.0% / -40.1%）。详见 `trials/v09-resume-lean-2026-12-21/REPORT.md`。
- **v0.9 验收前置与最小读取集（DEC-032）**：`work create --acceptance-check` 与 `handoff prepare --acceptance-check/--file-to-read` 把机器可判定的验收细则与最小读取集写入工作项/交接包，`lean resume` 逐条展示并约束“不列目录/不递归搜索、不读包入口/smoke/无关测试、除验收命令外不跑演示/额外验证、验收命令修改前后各跑一次”。真实 WorkBuddy AI Agent B 同 `logslice` 基线一次跑完：**8 requests / 358,633 tokens、0 follow-up、独立验收首轮 23/23、27 tests OK**（较 v0.9 B -68.0% 请求 / -71.65% Token；较上一轮 lean 初跑 -50.0% / -45.28%）；9 次工具调用，0 次 TaskCreate/TaskUpdate，无 Glob/包入口/smoke 读取，core/cli sha256 与基线一致。详见 `trials/v09-lean-minread-2026-12-21/REPORT.md`。
- **v0.10 本地 OAuth MCP（DEC-033，Phase 1）**：`acc oauth serve` 在 `127.0.0.1` 同时提供 OAuth 2.1 Authorization Server 与受保护的 Streamable HTTP MCP；CIMD 优先、DCR 兜底（注册客户端初始 pending），一次性配对码在授权页展示、由用户在当前聊天明确回复「批准/拒绝」后经 `acc oauth reply` 记账并绑定固定 `chatgpt`（`coordinator`）Agent 与显式 `--work` 授权范围；OAuth token 不透明且仅存哈希，支持 refresh 轮换/重放撤销与 CLI/`/revoke` 撤销，`/mcp` 只暴露 12 个只读工具并按 scope 与 Work allowlist 鉴权。详见 `docs/MCP_OAUTH.md`；当前仅本地完成测试，未接公网隧道、未联调真实 ChatGPT。ChatGPT 接入试点采用 OpenAI 官方 `tunnel-client` 作为本机传输层（不替代 OAuth、不放公网入站端口），已完成本地 `doctor` 兼容性预检，真实控制面连接待本机 runtime 凭据后继续（DEC-034）。
- **v0.11 本地只读观察层（DEC-035）**：`acc observe workbuddy` 以 `workbuddy-local-v1` 只读打开 `~/.workbuddy/workbuddy.db`（SQLite `mode=ro`）与 `projects/**/*.jsonl` 尾部/增量字节，按 `(agent_id, external_ref)` 隔离 ACC Session，自动发现真实 WorkBuddy 会话并分类为 `running/completed_normal/needs_takeover/stale/idle/closed`；JSONL 尾部终止信号优先于 DB `status`，纯时间阈值只标 `stale` 不自动接管。事件用 `dedupe_key` 幂等，扫描/文件游标增量；`observe list/status` 可查，`llm_calls` 恒为 0。只有该 ACC Session 上已存在的 `running` Attempt 才联动（完结 → delivered/in_review，接管 → failed/blocked），不自动创建 Work/Attempt、不读写 WorkBuddy AI 的 `.workbuddy-ai`。详见 `prototype/README.md` 与 `trials/v11-workbuddy-observer-2026-12-21/REPORT.md`。
- **v1.1 首批 6 个 Agent 本地只读观察（DEC-040）**：首批范围锁定 WorkBuddy（国内版）、WorkBuddy AI（国际版）、豆包桌面、TRAE CN 免费版、千问桌面、ZCode。新增 `observe workbuddy-ai`（`workbuddy-ai-local-v1`）、`observe zcode`（`zcode-local-v1`）、`observe qianwen`（`qianwen-local-v1`）和 `observe first-batch` 数据源探测；均零 LLM、只读外部数据、事件幂等，不扩张为控制适配器。豆包与 TRAE 的本地会话库为非明文 SQLite，继续保留桌面 UI/AX 路径；千问、ZCode、WorkBuddy 双版已有结构化只读会话来源。详见 `docs/ADAPTER_MATRIX.md`。
- **v1.2 控制通道（DEC-041）**：新增 `acc control matrix|plan|send|cancel`，按 Agent 发现“非桌面 UI”入口（安装根→settings 缓存→环境变量→Windows 卸载注册表），跑 `--version` 验证可执行，并把 `session_control` 能力按证据写入 `adapter_capabilities`。实测：WorkBuddy 双版自带 `codebuddy` CLI（`-p`/`--output-format json`/`--resume`/`--session-id`/`--acp`/`--serve`/`ps|attach|kill`），CLI 与桌面凭据不共享，需一次性 `codebuddy login`；ZCode 自带 `zcode.cjs`（`-p`/`--resume`/`--json`/`app-server --stdio`），app-server 为 newline-JSON 非 JSON-RPC，`session/create|send|resume|stop|setModel` 已探明但需客户端应答反向请求；千问、豆包、TRAE CN 无公开非 UI 入口，显式记 `unsupported`，不改外部配置/数据库、不代登录。详见 `docs/ADAPTER_MATRIX.md` v1.2 章节。- Session 分 Managed（ACC 拉起，可控）与 External（用户自开，仅登记/人工桥接）两类（DEC-011）。
- **v1.3 桌面执行器自动就绪（DEC-042）**：用户本人对 `desktop.task` 的批准（会话回复「批准」/ `approval decide --by user` / 移动审批页）即视为 PC 侧一次性授权——ACC 自动按审批 scope 登记 Node、写入一次性授权并后台拉起 `executor serve`（日志 `~/.acc/logs/executor-serve.log`），不再要求人到 PC 敲 `executor enroll --confirm-pc`；只认 user 本人决定，拒绝或 Agent 批准不触发，已授权给别的 Node 不擅自切换；历史遗留用 `acc executor up [--approval AP-x]` 幂等补齐；`approval request --action desktop.task` 与 `executor status` 输出执行器就绪/依赖状态。实测：豆包另一会话移动端批准 AP-2 后，桌面截图/点击经 ACC 执行器完成即梦出图任务。
- **v1.4 桌面执行器登录自启与值守兜底（DEC-043）**：新增 `acc executor autostart enable|disable|status`（Windows 写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\ACCExecutor`，用 venv 的 `pythonw.exe` 登录时静默执行 `executor up --quiet`；POSIX 写 `~/.config/autostart/acc-executor.desktop`）、`executor up --quiet`（不输出，失败只追加 `~/.acc/logs/executor-autostart.log`）与 `acc daemon run` 每轮 `_executor_keepalive` 兜底补拉；三者只对已授权 Node 恢复 serve 进程，不自动 enroll、不改变授权状态。实测：停掉 serve 后以注册表命令 1 秒内自动拉起新进程。
- **v1.5 独立审查后加固**：daemon 支持多源只读观察（`--source workbuddy|workbuddy-ai|zcode|qianwen|all`，每源独立 observer_id 与异常隔离）；`next_id()` 改用 `id_counters` 原子计数；审批决定与 `takeover apply` 审批消费改为数据库条件更新 CAS；`artifact verify` 禁止执行者自验并要求符合 reviewer 规则；审批来源 `proof_type/proof_ref` 仅审计区分来源（DEC-044 会话回复即用户审批）；新增 `host_usage` 表与 `acc usage record/list/summary/sync`（未知不按 0 计，ZCode `session/usage` 只读同步，DEC-045）；新增 `acc control verify`（非 live 真实进程/协议探测 + `--live` 最小调用门禁，board 显式展示控制能力降级）；版本号统一由 `ACC_VERSION` 驱动 Core/Node/MCP/board/连续性报告；修正发布文档命令示例。审查报告见 `.acc/workai-review-2026-12-21.md`。
- **v1.6 接管续接派发（P0-2，DEC-046）**：新增 `continuations` 表与 `acc continue plan|request|list|show|sweep`，在既有 `takeover.execute` 之外增加独立的动作级审批 `takeover.continue`（绑定 handoff/work/from_attempt/to_agent、交接包 payload SHA256 与提示词 SHA256，一次性消费）；`takeover request --with-continue` 同时发起两个审批，`takeover apply --continue-approval` 交付后立即派发，`takeover sweep`/`daemon run` 自动清扫已批准的续接审批。派发模式按真实验证过的能力选择：`session_control.send_message=supported` 且有受支持控制通道 → `control`（headless CLI 发送，续接已有会话）；Agent 具备 `wake` 能力并有用户配置的 `wake_command` → `wake_command`（子进程注入 `ACC_CONTINUATION_ID/APPROVAL_ID/HANDOFF_ID/WORK_ID/ATTEMPT_ID/TO_AGENT/SESSION_ID/PROMPT_FILE/PROMPT`）；否则登记 `manual` 并输出人工桥接提示，不假装派发。控制通道返回 `auth_required/quota_exhausted/model_not_selected/config_missing` 时如实记 `blocked` + `action_required=manual_bridge` 与回执，不伪造成功。工作台新增“接管续接派发”表；外部调用须同时具备两个已批准审批，未代用户批准、未代登录。
- **v1.7 本地环境补丁账本**：新增 `agent_patches` 表与 `acc patch add|list|check|remove`，登记宿主补丁目标/版本基线/期望 sha256/重打脚本/回滚备份；升级或覆盖后自动判定 `stale/version_changed/missing` 并写 `patch.invalidated`，提示重打脚本；`observe qianwen` 每轮自动校验并返回失效补丁。
- **v1.8 实时工作台**：重构 `acc board` 前端（页签分区、待处理聚合、搜索与按工作项筛选、可折叠明细、补丁账本展示），新增 `acc board serve` 本地只读 HTTP 服务（默认 `127.0.0.1:8767`，页面自动刷新，`/api/board` JSON、`/partial` 片段，每次请求只读查库；非回环绑定需显式 `--allow-remote`）。
- **v1.9 一键工作台（轻量桌面化第 1 步）**：新增 `acc workbench` 一条命令启动单实例守护（`~/.acc/workbench` 状态/锁、`~/.acc/logs/workbench.log`）、健康检查后自动打开浏览器、服务子进程异常退出指数退避自动拉起；`acc workbench status|stop`；`acc workbench autostart enable|disable|status` 配置登录自启（Windows `HKCU\...\Run\ACCWorkbench`，Linux `~/.config/autostart`）。
- **v1.10 独立 Agent 通用工具（受限工作区 + 审批 + 恢复）**：独立 API Agent 层新增 `fs_list` / `fs_read`（只读）、`fs_write` 与 `shell_run`（白名单命令，`shell=False`）共 4 个通用工具（白名单 14 个）；全部限定在 `--workspace` / `ACC_AGENT_WORKSPACE` 目录内（解析 symlink 后校验越界）；`fs_write`（risk=medium）与 `shell_run`（risk=high）先创建 pending 审批并暂停为 `status=waiting_approval`，用户批准后 `acc agent run --resume RUN-id` 继续并一次性消费审批；`agent_runs` 新增 `workspace` / `transcript` 持久化与自动迁移；`shell_run` 子进程剔除 API Key/Token 等敏感环境变量。诚实边界：`shell_run` 不是 OS 级沙箱，批准前需核对 argv；仍未用真实外部 API Key 联调（本机假 OpenAI 服务测试 11 个用例通过）。
- **v1.11 项目级自动交接包（切换 Agent 不必人工复述）**：`acc handoff snapshot --repo <目录>` 以本地确定性解析（零 LLM、不发网络请求）收集 git 状态/diff、项目内 `.workbuddy/memory` 与 `.workbuddy-ai/memory` 日志、WorkBuddy 双版项目的会话日志，生成 `.acc/HANDOFF.md` + `.acc/HANDOFF.json`（结构：最近在做什么 / 为什么这样做 / 工作区事实 / 下一步与未决 / 不要重复做 / 未知与边界），并在 `AGENTS.md` 顶部维护受管引用块（只写 2 行指针，幂等）；`acc handoff resume --repo <目录>` 输出给新会话的启动摘要（默认 ≤6000 字符，超长截断并指向完整文件）。不替代已有的 `handoff prepare/ack/verify` 工作项交接，而是补齐“用户手动切换客户端”场景下无需上个 Agent 主动配合的默认入口。仅在本地项目实测（真实 WorkBuddy/WorkBuddy AI 会话 + git 未提交改动）；豆包桌面会话未接入，仍列入未知项；3 个测试通过。
- **v1.12 记忆校验 + 自动刷新（让交接包持续可信且保持最新）**：`handoff snapshot` 新增第 7 节“记忆校验”，把 memory/会话自述逐条对照工作区事实——引用文件缺失标 `missing_file`，提交/完成声明遇到未提交改动标 `needs_review`，测试/验收声明无结果记录标 `unverified`，工作区干净且提交可核对标 `ok`，并写入 `verification.summary` 与未知项；新增 `acc handoff auto --repo <目录> [--interval 30 --once]`，用输入指纹（git HEAD/status/diff、memory 与会话文件 mtime、非 git 源码、剥离受管块后的 AGENTS.md）判断是否变化，未变跳过、变化才重写（零 LLM）；`acc daemon run --handoff-repo <目录>`（可重复）在每轮值守自动刷新并只在变化时记 `handoff.snapshot` 事件（`trigger=auto|daemon|manual`）；ACC 生成的 `.acc`、`.workbuddy*`、AGENTS.md 受管块不会自触发。真实 getjob 项目实测刷新幂等，7 个交接包测试通过。
- **v1.13 运行态轻记忆 + 项目入口自动注入（让 Agent 自动接入 ACC）**：新增 `acc runtime note --repo <目录> --kind pitfall|rule|fixed|open --text "..."`、`acc runtime brief --repo <目录> [--topic ...]`、`acc runtime refresh`，生成小而精的 `.acc/RUNTIME.md` + `.acc/RUNTIME.json`（手工条目写 `.acc/runtime-notes.jsonl`，并旁路从 memory/会话自动抽取运行规则、踩坑与修复，零 LLM、无网络；brief 默认 ≤800 字符，用于异常/限流/规则不确定时按需查询，日常运行默认不用读）；新增 `acc integrate install|status|uninstall --repo <目录>`，幂等写入极短受管块 `ACC:ENTRY` 到 `AGENTS.md`（总是）及已存在的 `CLAUDE.md`/`.workbuddy*/memory/MEMORY.md`，只放触发指令、不放交接内容，`status` 自检入口块/交接包/运行记忆/最近使用迹象与宿主 skill；`handoff auto` 与 `daemon --handoff-repo` 同步刷新 RUNTIME 并记 `runtime.refresh` 事件。边界：写可全自动，读只能入口触发+按需调用；不改宿主二进制/全局 skill，桌面 UI 类宿主无法被可靠注入。真实 getjob 项目实测接入就绪（HANDOFF 9868 字符、RUNTIME 2021 字符/10 条经验），5 个新测试与既有交接/守护测试通过。
- **v1.14 任务导向入口 + 交接包分层（DEC-047）**：仓库根新增零安装入口 `acc.cmd`/`acc.ps1`/`acc`；新增 `acc handoff from qianwen --repo <目录>`，只读解析千问 `sessions.json`/`thread-events.jsonl` 并按仓库过滤无关私人会话，合并千问收尾说明（优先）、git 未提交状态、事件内写文件与验证命令，一条命令输出 ≤800 字符接手摘要（`--full` 给明细，JSON 含 `sessions/changed_files/verification/next/unknowns`，`llm_calls=0`）；`acc observe qianwen` 支持 `--repo` 过滤与默认 ≤800 字符状态 brief（`--full` 保留原明细）；`acc handoff resume` 默认只读 L0 索引（≤1300 字符，`--profile l1|l2|full` 逐层展开），新增 `acc handoff fetch <section> --repo <目录>` 按需拉取单节（`read-first/timeline/decisions/workspace/next/do-not-redo/verification/unknowns`）。目标是把“从用户意图到可直接接手的摘要”压成一条命令并直接降低每轮上下文体积；`continue --estimate`/ROI 自动降级等 P0-2 项与 P1/P2 仍暂缓。详见 `prototype/README.md`。
- 工作目标不应绑定某一个 Agent 或某一个 Session。
- 未经讨论和验证，不把候选实现方案或外部产品能力写成既定事实。

详细讨论记录见 [docs/DISCUSSION_LOG.md](docs/DISCUSSION_LOG.md)。现有 PRD、架构和路线图已按 2026-12-20 的定位收敛与双重身份修订，仍属草案。