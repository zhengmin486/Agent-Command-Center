# 项目路线图

> 状态：初稿（2026-12-21 按 DEC-009～DEC-012、DEC-016～DEC-021、DEC-027、DEC-028 修订）。阶段以可验证能力为准，不预设日历日期。
> 修订要点：按“协调系统 + Agent”两个方面同时入手；Phase 1 为一片纵向薄片（Codex CLI Managed 优先、豆包 CLI 待测、TRAE 降为 External-only → 精简接手包 → 续接），去掉“任务拆解”；并加入 DEC-018 的净收益/低开销约束与“首次有效修改成本”指标。
> v1.0 个人可用闭环（DEC-039）：`takeover sweep` 只执行用户已批准的接管审批；`daemon run/status` 跨天值守（单实例锁、心跳、单轮异常回滚退避，默认观察→自动提案/请求 pending 审批→自动执行已批准接管，绝不代批）；`acc board` 单文件 HTML/JSON 基础工作台；v1.0 基线时 `acc --version` = ACC 1.0（当前仓库为 ACC 1.6，以 `prototype/acc.py:ACC_VERSION` 为唯一版本来源）。发布说明与诚实边界见 `docs/V1_RELEASE.md`。
> v1.1 首批 6 个 Agent 本地只读观察（DEC-040）：范围锁定 WorkBuddy 双版、豆包桌面、TRAE CN 免费版、千问桌面、ZCode；新增 `observe workbuddy-ai`、`observe zcode`、`observe qianwen` 与 `observe first-batch` 探测，零 LLM、只读、事件幂等。豆包/TRAE 本地会话库非明文 SQLite，保留 UI/AX 边界；本增量不新增会话控制能力。
> v1.2 控制通道（DEC-041）：新增 `acc control matrix|plan|send|cancel`，按 Agent 发现非桌面 UI 入口并写能力证据。本机实测：WorkBuddy 双版自带 `codebuddy` CLI（`-p`/`--resume`/`--acp`/`--serve`/后台会话），但 CLI 与桌面凭据不共享、需一次性 `codebuddy login`；ZCode 自带 `zcode.cjs`（`-p`/`--resume`/`app-server --stdio`），app-server 协议与 `session/*` 方法面已探明，缺客户端应答 `session/requestRuntimePreferences`；千问/豆包/TRAE CN 无非 UI 入口，记 `unsupported` 并保留 UI/AX 边界。
> v1.3 桌面执行器自动就绪（DEC-042）：用户移动端/会话对 `desktop.task` 的批准即视为 PC 一次性授权，ACC 自动登记 Node、enroll 并后台启动 `executor serve`（`acc executor up` 可幂等补齐）；只认 user 本人决定，拒绝/Agent 批准不触发；`approval request --action desktop.task`、`executor status` 增加就绪与依赖提示。
> v1.4 桌面执行器登录自启与值守兜底（DEC-043）：`acc executor autostart enable|disable|status` 写登录自启（Windows `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\ACCExecutor` → `pythonw acc.py executor up --quiet`；POSIX `~/.config/autostart/acc-executor.desktop`），`executor up --quiet` 静默补齐并把失败写入 `~/.acc/logs/executor-autostart.log`，`acc daemon run` 每轮 `_executor_keepalive` 兜底；只恢复已授权 Node 的 serve 进程，不自动 enroll、不改授权状态。
> v1.5 独立审查后加固：daemon 支持多源只读观察（`--source workbuddy|workbuddy-ai|zcode|qianwen|all`，每源独立 observer_id 与异常隔离）；`next_id()` 改用 `id_counters` 原子计数；审批决定与 `takeover apply` 审批消费改为数据库条件更新 CAS；`artifact verify` 禁止执行者自验并要求符合 reviewer 规则；审批来源 `proof_type/proof_ref` 仅审计区分来源（DEC-044 会话回复即用户审批）；新增 `host_usage` 表与 `usage record/list/summary/sync`（未知不按 0 计；ZCode app-server `session/usage` 只读同步，DEC-045）；新增 `control verify` 逐项验证控制通道（非 live 真实进程/协议探测 + `--live` 最小调用，门禁保持 unknown，board 显式降级展示）；版本号统一由 `ACC_VERSION` 驱动 Core/Node/MCP/board/连续性报告；修正发布文档命令示例。
> v1.6 接管续接派发（DEC-046）：`continuations` 表与 `continue plan|request|list|show|sweep`；独立 `takeover.continue` 审批绑定交接包 payload 与提示词 SHA256、一次性消费；`takeover request --with-continue`、`takeover apply --continue-approval`、`takeover sweep`/`daemon` 自动派发已批准续接；按能力选择 `control`/`wake_command`/`manual`，控制通道门禁（auth/quota/model/config）记 `blocked+manual_bridge` 与回执，不伪造成功。
> v0.14 增补（DEC-038）：`observe workbuddy --auto-handoff --request-approval` 为观察层生成的 draft 交接提案自动创建 pending 接管审批（复用 `request_takeover(auto=True)`）；同一交接包内容只自动请求一次，已有 pending/approved 复用，rejected/expired 跳过不重试；仍必须用户明确批准后由 `acc takeover apply` 执行，不自动批准/交付/唤醒。
> v0.13 增补（DEC-037）：`acc takeover request/apply` 落地受控接管审批门——为 draft 交接包生成绑定内容哈希的 pending `takeover.execute` 审批；用户批准后才创建接手 Attempt 并交付交接包，一次性消费审批；拒绝/过期/内容变化/目标无 active Session/quota 不可用均拒绝执行；不执行唤醒或外部 Agent 调用。
> v0.12 增补（DEC-036）：`observe workbuddy --auto-handoff` 在观察到 `needs_takeover` 且联动失败 Attempt 后，自动选择可用执行者生成 `draft` 交接提案并写 `takeover.handoff_prepared` 事件；无候选时写 `takeover.unassigned`。默认关闭，不自动交付/唤醒/执行接管；重复扫描幂等。
> v0.11 增补（DEC-035）：`acc observe workbuddy` 落地本地只读观察层——自动发现真实 WorkBuddy 会话、增量游标、规则分类（含 stale 不自动接管）、`dedupe_key` 幂等事件与已存在 running Attempt 的联动；零 LLM 调用、不写外部数据源。试验与边界见 `trials/v11-workbuddy-observer-2026-12-21/REPORT.md`。

## 个人 1.0 验收状态（2026-12-21）

- [x] 受控跨 Agent 故障接管闭环：观察层发现 `needs_takeover` → draft 交接 → pending 审批 → 用户文字批准 → `takeover apply` 新建接手 Attempt/交付/一次性消费审批（受控 fixture 端到端测试；真实商业 Agent 仍受桌面 UI/Adapter 边界约束）。
- [x] 可跨天自动巡检且接管受审批约束：`acc daemon run/status` 单实例锁、每轮心跳、异常回滚与指数退避；只执行已批准接管，绝不替用户批准；不执行唤醒命令。
- [x] 基础工作台：`acc board` 生成单文件 HTML/JSON 快照（工作项/Attempt/Handoff/Approval/Artifact/会话/观察层/守护/事件）。
- [ ] 固定 HTTPS 入口下宿主真实装载：需用户提供固定 tunnel/域名与真实 ChatGPT/豆包自定义连接器凭据后联调；当前只有本地 OAuth/HTTP MCP 与 Pinggy 临时隧道验证。
- [ ] 真实 24h+ 墙钟长跑与外部商业 Agent 无人值守执行：v1.0 守护逻辑已具备，长跑与真实外部 Agent 自动执行仍需在目标环境验证。

## Phase 0：产品定义与架构验证

目标：明确系统解决的问题、领域边界、关键运行机制与双面定位。

- [x] 定位收敛：工作连续性与失效转移中枢（DEC-009）。
- [x] 确认双重身份：协调系统 + Agent（DEC-010）。
- [x] 明确 Project / Task / Attempt / Session（managed_by）/ Handoff / Artifact / Effect / Workspace / Agent / Event 数据模型草案（ARCHITECTURE v2；字段待评审）。
- [x] 定义 Task、Attempt、Session、Handoff、Agent 五套独立状态草案。
- [x] 调研外部协议生态：ACP / MCP / Agent Skills / A2A / AG-UI（见 RESEARCH_DUAL_ASPECTS.md）。
- [x] 确认免费套餐基线：所有 Agent 与 ACC 自身按免费套餐权限设计（DEC-016）。
- [x] 确认 Agent 面形态：单内核、双入口（Skill + MCP 并行），API 模型后置（DEC-017）。
- [ ] 完成 PRD 评审与范围确认。
- [ ] 验证免费套餐下真实可用的接入面：Codex CLI（ChatGPT Free）、豆包 CLI（免费账号是否可用）、豆包工作「自定义连接器」（MCP）、TRAE 免费版 Skills / MCP。
- [ ] 完成关键技术选型评估（TS 或 Python；SQLite 是否足够；是否自建状态机）。

退出条件：核心模型、运行闭环、关键边界、双面定位、免费套餐约束和技术方案有明确决策记录。

## Phase 1：协调闭环纵向薄片 + Agent 面最小入口（V0.1，免费套餐基线）

目标：在**所有 Agent 都是免费套餐**的前提下，一到两个真实场景里证明“交接包让接手者少干活、且 ACC 全流程净开销更低”。不做任务拆解，不追求全自动控制所有外部 Agent。

> v0.3 原型已覆盖（2026-12-21，`prototype/`，新增 1 个 MCP 回归测试）：官方 MCP Python SDK 的 stdio MCP 壳（10 个窄工具）、Supergateway（MIT）在本机回环暴露 Streamable HTTP + API Key + 工具白名单、官方 MCP Client 的宿主替身 `acc_host.py`；`tools/status` 与审批/唤醒链路已本地验证。尚未覆盖：真实跨网络（Tailscale/Headscale/frp/cloudflared）、真实手机宿主装载、Sora Node 主动出站连接/relay、设备配对与 TLS/mTLS/E2E、ACP 适配。

> v0.2 原型已覆盖（2026-12-21，`prototype/`，13 个端到端测试）：Node 登记/心跳/绑定（本地记录）、Approval 动作指纹审批（风险/角色/过期/一次性消费）、Wake 计划与用户配置命令的本地唤醒、resume/status 集成待审批。

> v0.1 原型已覆盖的确定性部分（`prototype/`，Python 标准库 + SQLite）：工作项/Agent/Session/Attempt 登记（能力默认 unknown）、fence、Handoff 包（含 entry_commit/next_action/verify_cmd）、`work accept/reject`、`artifact verify`、结构化小步进度、配额感知 route、`acc resume` 与 `.acc/resume.md`、被动 `acc snapshot`、Intent 幂等账本，10 个端到端测试。尚未覆盖：真实宿主 Adapter、MCP 壳、自动失效信号、工作台 UI、完整事件溯源。

**协调系统面**
- [x] 工作项与目标登记（Project / Task）。
- [x] Agent 注册与四级能力声明（默认 unknown；提供 `agent capabilities` 声明接口，真实 Adapter 验证待做）。
- [x] 配额/可用性状态 v0（`agent quota`：unknown/available/exhausted/wait_for_reset/disabled + 重置时间；自动额度台账待做）。
- [ ] Codex CLI Adapter（免费；`codex-acp` 或 App Server）：新建 / 续接 / 取消 / 换模型 / 限额读取。
- [ ] 豆包 CLI Adapter（若免费账号可用）：列出 / 续接 / 新会话 / 指定模型。
- [x] Session（Managed / External）登记与 Attempt 记录（含 fence）。
- [x] Handoff 包 v0：结构化 JSON + 可粘贴 Markdown + 精简 `resume` 入口；含 entry_commit / next_action / verify_cmd。
- [x] 显式信号驱动的失效检测与异常分类（进程退出、协议报错、额度耗尽；目前靠用户/宿主显式上报）。
- [x] Resource Router v0：同会话换模型 → 同 Agent 新会话 → 换 Agent → wait_for_reset → 人工桥接；按 quota_state 过滤。
- [x] 事件记录与状态追踪（事件日志为真相源；v0.1 仍非完整事件溯源重放）。
- [x] 人工桥接执行（External Session 的默认路径）。
- [x] Effect/Intent 账本 v0（有副作用动作先登记、outcome 未知不重试）。
- [x] 验收闭环：`work accept / work reject`、handoff verify 约束、artifact registered/verified/rejected。
- [x] 基础工作台：`acc board` 单文件静态 HTML/JSON 快照（项目、工作项、Attempt、会话、交接、审批、观察层、守护与事件视图；v1.0）。

**Agent 面（Embedded，零额外 Token；单内核、双入口）**
- [ ] 工具 schema 单一来源：一份 JSON schema 生成 `acc` CLI 子命令与 MCP tools（候选见 ARCHITECTURE §3.4）。
- [x] Agent Skill（SKILL.md + 脚本，默认入口）：教宿主 Agent（豆包 CLI / TRAE / Codex 等）何时想到 ACC、调用哪条 `acc` 命令、如何查询状态、生成交接包、发起续接、在检查点推送状态（v0.1 原型已提供 SKILL 文本；真实宿主装载验证待做）。
- [x] MCP Server v0（结构化入口）：`prototype/acc_mcp.py` 用官方 MCP Python SDK（stdio）暴露 10 个窄工具，内部调用同一 `acc.py` 内核；已有 stdio 回归测试。
- [ ] 推送型通道 v0：宿主 Agent 主动写入 checkpoint（v0.1 已有 `attempt progress --done/--next/--blocked` 的结构化原型；自动/宿主集成待做）。
- [ ] 记忆 v0：目标、约束、决策、交接摘要；区分事实 / 自述 / 推断 / 未知。
- [ ] 明确不做：默认自建 LLM 循环 / 接付费 API 模型（DEC-017）；v0.8 经 DEC-029 增设显式可选独立 API Agent 层（`acc agent run`），默认宿主层仍零模型调用、零 API Key。

**指标（V0.1 即埋点）**：首次有效修改成本（接手到第一次有效文件修改的耗时/额度）、ACC 净开销、重复劳动率、误接管率、交接包追问数、额度耗尽后的平均恢复耗时。按 DEC-018，先只在一个真实接续场景 + 一组人工对照里采集最小指标，不做全量基准。

退出条件：免费套餐下至少一个真实项目的工作项可从一次失效（如进程退出或额度耗尽）恢复，经交接包续接到另一会话或另一 Agent；Agent 面可通过 Skill 或 MCP 被至少一个宿主 Agent 调用并给出正确的状态与续接建议。

## Phase 2：自动化接入与动态切换

目标：减少人工搬运上下文与分配任务的工作量。

- [ ] Cursor CLI（含 `cursor-agent acp`，免费额度极小）作为额度耗尽场景目标。
- [ ] TRAE 免费版：Skill / MCP 推送通道落地验证（External + Push）；桌面 IDE 会话人工桥接。
- [ ] MCP Client 接入框架（ACC 调用外部工具/MCP Server）。
- [ ] 能力匹配与资源路由：同会话换模型 → 同 Agent 新会话 → 换 Agent → wait_for_reset → 人工桥接。
- [ ] 并发限制与资源冲突检测。
- [ ] 执行状态自动采集与进度判据（last observable progress）。
- [ ] 失败检测与受控重试（含幂等键）。
- [ ] 预留：获得 TRAE 企业旗舰版权限后再启用 `traecli acp serve` 的 ACP 适配。
- [ ] Agent 面对等协议：A2A Server（Agent Card）评估与实现（预留）。
- [x] v0.2 远程薄片（本地）：`node` 登记/心跳/绑定；`approval` 请求/决定（动作指纹、角色/风险/过期约束、一次性消费）；`wake` 计划与用户配置命令的本地执行；`resume`/`status` 展示待审批。
- [x] v0.6 常开部署架构（DEC-027）：云主机 ACC Core（HTTPS + mTLS 中继 + 配对码/客户端证书/撤销）+ Sora Node 主动出站（`acc node agent`，无入站端口）+ `desktop.task` 白名单远程执行 + `acc_supervise.py` 进程守护；已跨云主机↔Sora 通过 Pinggy raw TCP 隧道实测配对/心跳/远程截图/自动关闭/杀进程自动重启重连/撤销 401；Tailscale/Headscale/frp 固定入口与移动端 UI 仍待后续。
- [x] v0.3 手机宿主远程入口原型：Supergateway（MIT）把 MCP stdio 转成 Streamable HTTP + API Key + 工具白名单，`acc_host.py`（官方 MCP Client）作为手机宿主/云主机 Agent 替身；已在本机 `127.0.0.1:8765` 验证 `tools/status`，待真实私有网络与真实宿主装载验证。
- [x] v0.4 移动审批桥原型：`acc bridge serve` 本机 HTTP H5 审批页 + `acc approval link` 签发 HMAC 签名、单次、短时、绑定动作指纹的 `/approve/<token>` 链接；GET 只展示、POST 由本人决定，复用 CLI 同一审批内核；已在本机 HTTP 客户端验证签名/单次/指纹/过期；尚未做设备配对、TLS、公网 relay 与真实手机宿主装载。
- [x] v0.5 会话审批（默认授权流程）：`acc approval ask --id AP-6` 生成给用户看的【ACC 授权请求】，用户在会话中文字回复「批准」或「拒绝」，Agent 用 `acc approval reply --reply <原话> --fingerprint <fp>` 记账（`decided_by=user`、`via=chat`、用户原话写入 decision_note）；只接受明确批准/拒绝，含糊回复保持 pending；不再依赖手机点链接或公网隧道。
- [x] v0.5 PC 本地桌面执行器原型：`acc executor enroll --confirm-pc`（PC 一次授权）+ `acc approval request --action desktop.task --payload`（任务策略绑定指纹）+ `acc executor act`（任务内白名单动作排队）+ `acc executor serve`（自动执行白名单 `desktop.screenshot/click/type_text/press_key`）；任务授权需 user 批准、默认 30 分钟过期、可 `approval close` 提前关闭、达到 `max_actions` 自动关闭；在 SORA 本机验证截图/点击/中文输入/操作后截图；不绕过豆包宿主权限弹窗，改为 ACC 自己的受控执行通道。
- [x] v0.5.1 本机 Agent 应用盘点：`acc agent discover` 参考 CC Switch / OpenAgents registry / ACP Registry，只读探测 Windows 注册表、进程、PATH 与配置目录，并在 Sora `trial.db` 幂等登记 14 个本地 Agent 应用（豆包、WorkBuddy、WorkBuddy AI、TRAE CN、Cursor、Qoder、Qoder CN、ZCode、千问、DeepSeek Harness、HireMe AI、Claude Code、Codex、Microsoft Copilot）；能力保持 unknown，不自动配置 wake，后续逐项接真实 Adapter。
- [x] v0.7 能力边界与失效接续闭环（DEC-028，对应议题 #2）：`adapter matrix/declare/probe` 分开 Node 远程执行 / 原生 Agent 接入 / Session 控制 / 跨 Agent 交接四层，默认 unknown，supported 必须附真实证据；`attempt watch/heartbeat/monitor/diagnose` 基于 PID/心跳/session/Node 在线度检测 Agent 失效，网络/ACC 自身故障只记 `incident` 不归咎 Agent；`handoff prepare` 支持约束/决策/快照，验收要求至少一个 verified 产物，`continuity report` 汇总失效→交接→验收耗时/人工介入/追问/重复劳动；Core 记录 `poll_interval_s` 与请求/流量计数，`metrics sample/report` 跨平台采样资源并如实报告零模型调用；受控测试适配器 `acc_worker.py` + `demo_v07.py` 真实跑通闭环（并明确不是原生商业 Agent）；Sora 本机 Claude Code `--live` 因未登录 no_credential，原生 Session 控制保持 unknown。证据：`trials/v07-continuity-2026-12-21/`、`docs/ADAPTER_MATRIX.md`。
- [x] v0.8 Agent 两层能力（DEC-029）：保留默认宿主驱动层（豆包等宿主经 Skill/MCP/CLI 驱动 ACC，零 LLM、零 API Key）；新增可选独立 API Agent 层 `acc agent layers` / `acc agent run --prompt ...`（OpenAI 兼容 Chat Completions，`ACC_API_BASE_URL`/`ACC_API_KEY`/`ACC_API_MODEL` 或 CLI 覆盖，API Key 只从环境变量读取、不落库不打印）；独立层复用同内核 CLI 的 10 个窄工具白名单（只读查询、工作项登记、发起 pending 审批、归属当前 Agent 的 Attempt 进度/产物登记），拒绝审批决定/验收/产物核验/桌面执行/唤醒/任意 shell 与越权 Attempt；新增 `agent_runs`/`model_calls` 审计与 metrics 动态模型/Token 计数；测试用本机假 OpenAI 兼容服务完成端到端，未使用真实外部 API 凭据联调。证据：`docs/AGENT_LAYERS.md`、`trials/v08-agent-layers-2026-12-21/REPORT.md`。
- [x] v0.9 真实对象验证（DEC-030）：豆包与 WorkBuddy AI 5.12.5 的 Session 发现/读取/发送/恢复/取消按真实接口实测，并在试验 DB 逐项声明能力（WorkBuddy AI：本地 SQLite+JSONL 只读 + 桌面 UI 自动化控制；豆包：桌面 UI/AX；未取得稳定原生会话 API，CLI/端口探测未绕过）；真实 `logslice` 交接试验跑通 A 中断 → ACC 保存/交接包 → B 接续 → 独立验收 23/23（35 tests OK），人工对照 23/23（30 tests OK）；对照显示 ACC 分支首次有效修改快 27.5s、人工状态搬运 0 vs 1 次、重复实现 0 vs 0，但 total token 约 2.07 倍，需继续降低交接开销。证据：`trials/v09-real-objects-2026-12-21/REPORT.md`、`docs/ADAPTER_MATRIX.md`。
- [x] v0.9 lean resume Token 成本优化（DEC-031）：`acc resume` 默认 `lean`、`--profile full` 兼容；移除操作方命令/仓库外路径/自述块，显式约束不建任务清单/不读目录外/不重做已有模块；真实 WorkBuddy AI B 复测初跑 16 req / 655,388 tokens（较 v0.9 B -36.0% / -48.2%，较人工 B2 +7.0%）、15 工具且 0 TaskCreate/TaskUpdate、首次修改 30.881s；初跑 29 tests OK 但独立验收因 README 精确标题措辞 22/23，一次短 follow-up 后 23/23（含 follow-up 18 / 757,810 tokens，仍 -28.0% / -40.1%）。证据：`trials/v09-resume-lean-2026-12-21/REPORT.md`。
- [x] v0.9 验收前置与最小读取集（DEC-032）：`work create --acceptance-check`、`handoff prepare --acceptance-check/--file-to-read` 把机器可判定的验收细则与仓库内最小读取集写入工作项/交接包；`lean resume` 输出两节并约束不列目录/不递归搜索、不读包入口/smoke/无关测试、除验收命令外不跑演示/额外验证、验收命令修改前后各跑一次；真实 WorkBuddy AI B 同基线一次跑完：8 req / 358,633 tokens、0 follow-up、独立验收首轮 23/23、27 tests OK，9 工具、0 TaskCreate/TaskUpdate、无 Glob/多余读取，core/cli sha256 不变（较 v0.9 B -68.0% / -71.65%，较 lean 初跑 -50.0% / -45.28%）；全量回归 33 tests OK / 1 skip。证据：`trials/v09-lean-minread-2026-12-21/REPORT.md`。
- [ ] 云主机 Agent 作为值守控制方：定时巡检、日志汇总；受同一套审批/fence/actor 审计约束，不能自批高风险审批或自验。
- [ ] 真实审批/适配桥接：优先接 ACP `session/request_permission`（Codex CLI 等）与 OpenCode permission reply；再评估 MCP elicitation/审批扩展。

退出条件：多个异构执行者可以在系统调度下协作完成有依赖关系的工作，中途切换不需要人手动搬运上下文。

## Phase 3：长期运行与自主恢复

目标：让系统能持续观察目标推进情况，并在异常时采取合适行动。

- [x] v0.13 受控接管执行（DEC-037）：`takeover request/apply` 以用户审批为门，批准后创建接手 Attempt、交付 draft 交接包并消费一次性审批。
- [x] v0.12 自动接管提案（DEC-036）：`observe workbuddy --auto-handoff` 在 `needs_takeover` 联动失败 Attempt 后生成 `draft` 交接包（无可用执行者则记录 `takeover.unassigned`），不自动交付/唤醒/执行接管，作为“从观察走向接管”的受控第一步。
- [x] 持久化运行循环（v1.0 `acc daemon run/status`：单实例锁、心跳状态、单轮异常回滚退避、集成观察扫描与已批准接管清扫）。
- [ ] 无人值守巡检方案评估：优先“调度器 + 免费宿主 CLI 无头模式（`doubao -p`、`codex exec`）借脑”；默认不依赖付费 API，必要时可显式启用 v0.8 独立 API Agent 层（DEC-029，独立配置与预算限制仍待补）。
- [ ] 停滞识别与异常分类（只信显式信号；V1 禁止纯时间阈值自动接管；v0.11 观察层已覆盖显式终止信号与 stale 分类，长期自动分类仍待扩展）。
- [x] 切换 / 接管决策与审批策略、风险分级（v0.12–v1.0：自动提案 → 自动 pending 审批 → 用户明确批准 → 受控执行已批准接管；风险级别/过期/一次性消费/内容哈希绑定）。
- [ ] 事件驱动恢复与状态重建。
- [ ] 长期运行稳定性测试（v1.0 已做受控多轮、单实例锁、心跳与异常退避测试，真实 24h+ 墙钟长跑待做）。

退出条件：系统在跨天、会话失联、执行失败和资源冲突等场景下具备可验证的恢复能力。

## Phase 4：扩展与优化

- [ ] 更多 Agent / 工具生态适配。
- [ ] 更完善的记忆检索、压缩与过期管理。
- [ ] 执行质量评估与成本/效率分析。
- [ ] 多项目并行协调。
- [ ] 团队形态：作为“团队同事”（如豆包工作伙伴 / AI 同事）的身份、权限与记忆边界（需企业租户，属免费基线之外的可选增强）。
- [ ] 权限、团队协作与部署形态扩展。

## 版本原则

每个阶段都应有明确的可运行交付物和验收场景。协调系统面与 Agent 面在每个阶段都要有产出，不允许任一面长期缺位。路线图顺序可根据验证结果调整，不以功能数量作为进度标准。