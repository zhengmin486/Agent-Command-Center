---
name: agent-command-center
description: 协调多个 Agent（例如豆包与两个 WorkBuddy 实例）的工作连续性与交接，并在需要时通过 ACC 登记执行节点、发起一次性审批、在会话里向用户请求文字授权（回复「批准」或「拒绝」）、唤醒宿主机上的 Agent。v0.9 已在真实对象上验证豆包与 WorkBuddy AI 的 Session 发现/读取/发送/恢复/取消并完成真实 `logslice` 交接试验（操作接口为桌面 UI 自动化/本地只读，不是稳定原生 API）。v0.8 起 ACC 有宿主驱动层（默认，豆包等宿主经 Skill/MCP/CLI 驱动、零模型调用）与可选独立 API Agent 层（仅用户明确要求时用 `acc agent run`，使用本机环境变量配置的 OpenAI 兼容 API，不需要其他宿主）。当用户说“那件事到哪了 / 谁在做 / 进度如何”“WorkBuddy 免费额度用完了，换谁做”“把这个活交接给另一个 Agent”“接手某个工作”“登记一下这个工作”“这个会话挂了，帮我接手”“远程唤醒 Sora 上的 Agent / 帮我批准这次操作 / 向我请求授权”“查看 ACC 两层能力 / 让 ACC 自己调 API 跑一个独立 Agent”时使用本技能；本机用 `acc` CLI，远程宿主可改用 ACC 的 MCP 工具（acc_status / acc_resume / acc_approval_* / acc_wake 等）。不要凭空编造状态或用户的授权回复，不要让用户在聊天里发送 API Key。
---

# Agent Command Center（ACC v1.17）

ACC 是一个**默认确定性的本地协调内核**：宿主驱动层零 LLM、零 API Key、本地 SQLite，事件日志是唯一真相源；v0.8 起另有一个**显式启用**的独立 API Agent 层（`acc agent run`，使用用户配置的 OpenAI 兼容 API，不需要其他宿主）。ACC 只负责登记、约束、留痕、生成接手入口与验收，以及 Node / 审批 / 唤醒 / 桌面执行 / 常开部署 / 能力矩阵与失效接续 / 两层 Agent 能力。v0.3 通过官方 MCP SDK + Supergateway 暴露少量 MCP 工具给远程宿主；v0.4 增加本机 HTTP 移动审批桥；v0.5 增加 PC 本地桌面执行器（PC 一次授权 + `desktop.task` 一次任务一次会话文字批准 + 白名单动作自动执行）；v0.6 增加常开部署（云主机 `acc core serve` HTTPS+mTLS 中继，PC `acc node agent` 主动出站）；v0.7 增加能力边界矩阵（`adapter matrix/declare/probe`）、Agent 失效检测与接续（`attempt watch/heartbeat/monitor/diagnose`、`incident`、交接增强、verified 产物证据门、`continuity report`）与资源/流量度量（`metrics sample/report`）；v0.8 把 Agent 能力分成两层：**宿主驱动层（默认）**仍由豆包等宿主经 Skill/MCP/CLI 驱动、ACC 零模型调用；**独立 API Agent 层（显式启用）**由 `acc agent run --prompt ...` 调用 OpenAI 兼容 Chat Completions，默认 Agent `acc-standalone`，默认只能使用协调白名单工具（只读查询、工作项登记、发起 pending 审批、归属自己的 Attempt 进度/产物登记），禁止审批决定/验收/产物核验/桌面执行/唤醒；v1.10 起新增受限工作区通用工具 `fs_list`/`fs_read`（只读）与 `fs_write`/`shell_run`（先创建 pending 审批，用户批准后 `acc agent run --resume RUN-id` 继续，全部限定在 `--workspace` / `ACC_AGENT_WORKSPACE` 目录内，shell_run 只允许白名单命令名且不经 shell）；API Key 只从环境变量读取、不落库不打印；`agent_runs`/`model_calls` 审计，`metrics report` 动态统计模型/Token 调用。v0.9 对豆包与 WorkBuddy AI 的真实 Session 五项能力做了实测并写入能力矩阵，另完成真实 `logslice` 交接试验与两轮 Token 复测（默认 `lean` resume；验收前置+最小读取集后真实 WorkBuddy AI B 一次通过 23/23，8 requests / 358,633 tokens、0 follow-up；操作接口是桌面 UI 自动化/本地只读，不是稳定原生 API）。它不替你做规划、编码或审查。
你（宿主 Agent）负责理解用户意图、调用下面的命令/工具、把结果用人话讲清楚。默认情况下你不需要配置 API Key，也不应该主动要求用户启用独立 API 层。

## 本机入口、远程 MCP 入口与授权方式（会话审批 / 移动审批桥）

- **本机（完整能力）**：仓库根零安装入口 `.\acc.cmd ...`（Windows）/ `./acc ...`（POSIX），或 `python3 prototype/acc.py ...`（下文简写 `acc`）；适合会话/尝试/产物/验收等完整流程。
- **远程宿主（窄工具，经 MCP）**：宿主已连接 ACC 的 remote MCP 时，只能看到以下 10 个工具，语义与 CLI 相同：
  - 只读：`acc_status`、`acc_resume`、`acc_agent_list`、`acc_approval_list`、`acc_wake_list`
  - 受控写入：`acc_work_create`、`acc_approval_request`、`acc_approval_decide`、`acc_node_heartbeat`、`acc_wake`
- **会话审批（默认，2026-12-21）**：`acc approval ask --id AP-6` 生成给用户看的授权请求（动作、作用域、参数、风险、指纹、有效期），由 Agent 原样发到聊天里；**必须等用户下一条消息明确回复「批准」或「拒绝」**，再用 `acc approval reply --id AP-6 --reply "<用户原话>" --fingerprint <fp>` 记账（`decided_by=user`，`via=chat`，原始回复写入 `decision_note`）。用户回复不明确时必须继续追问，不得替用户推断或编造；Agent 自己不能替用户说“批准”。
- **移动审批桥（v0.4，备选，本机 HTTP）**：`acc bridge serve --host 0.0.0.0 --port 8766` 提供手机 H5 审批页；`acc approval link --id AP-1 --base-url http://<电脑LAN-IP>:8766` 为 `pending` 审批签发单次、短时、绑定动作指纹的签名链接。链接只发给本人（手机/人），**不得回传给发起请求的 Agent，不得加入 MCP 工具**；打开链接只展示，点击“批准”才调用与 CLI 相同的决定逻辑（`decided_by=user`，`via=mobile`）。
- 远程连接方式：本机 Supergateway 把 `acc_mcp.py`（stdio）转成 Streamable HTTP，宿主用官方 MCP Client + Bearer token 连接；`acc_host.py` 是宿主替身/排障客户端。
- **外部协调型 Agent（v0.10 本地 Phase 1，OAuth 2.1 + 受保护 `/mcp`）**：`acc oauth serve --host 127.0.0.1 --port 8765` 在本机同时提供内置 OAuth 2.1 AS 与只读 HTTP MCP（仅 loopback，未接公网隧道、未联调真实 ChatGPT）。授权流程：授权页展示一次性配对码 → Agent 运行 `acc oauth pending --code <码>` 把摘要发给用户 → **等用户在当前聊天明确回复「批准」或「拒绝」** → `acc oauth reply --code <码> --reply "<原话>" --work W-1` 记账（`decided_by=user`，`via=chat`；`--work` 可重复，不传则没有可读 Work）。不得替用户批准、不得把配对码当成已授权；授权页刷新会轮换配对码。`acc oauth grants` 查看授权，`acc oauth revoke --grant G-n --reason "..."` 撤销（token 立即失效）。外部协调型 Agent 只有 12 个只读工具（`acc_status/acc_agent_list/acc_adapter_matrix/acc_session_list/acc_work_list|show/acc_attempt_list|show/acc_artifact_list|show/acc_handoff_list|show`），不能审批、唤醒、执行、验收或发消息；CIMD 优先、DCR 兜底。完整说明见 `docs/MCP_OAUTH.md`。
- 远程入口的安全边界：只监听私有网络/回环，默认 `127.0.0.1`；token 是共享密钥；不得把完整 CLI、任意 shell、`agent wake-config` 或 `events` 全量日志暴露给远程宿主；远程审批同样受角色、风险、指纹、过期和一次性消费约束。CLI 独有的 `session/attempt/artifact/work accept` 等操作仍需回到本机或由本机协调层执行。移动审批桥的签名链接也不等于设备身份；跨公网仍需 TLS/私有网络/设备配对。
- **PC 本地桌面执行器（v0.5）**：PC 本机运行 `acc executor enroll --node sora --confirm-pc` 一次性授权；之后桌面授权按**一次任务**申请 `acc approval request --action desktop.task --payload '{"task":"...","actions":[...],"max_actions":N}'`（策略参与动作指纹，必须 `risk=high` 由 user 批准；旧的单动作 `desktop.*` 审批请求会被拒绝），默认在会话里用 `approval ask/reply` 向用户请求一次文字批准（备选：手机审批链接）。批准后任务内白名单动作由 Agent 用 `acc executor act --approval AP-x --action desktop.* --payload ...` 排队，PC 上的 `acc executor serve` 自动执行；任务授权不因单个动作被消费，结束用 `acc approval close` 关闭、默认 30 分钟过期、达到 `max_actions` 自动关闭。这是 ACC 自己在 PC 上的执行通道，**不绕过宿主权限**，也不执行任意 shell；只允许白名单动作。

## 位置与数据库

- CLI：`python3 prototype/acc.py`（下文简写为 `acc`）
- 数据库：默认 `~/.acc/acc.db`；可用环境变量 `ACC_DB` 覆盖（演示用 `prototype/.demo/acc.db`）

## 铁律

1. **先查再答**：任何关于进度、状态、谁在做什么的回答，必须先运行 `acc status --work <W>` / `acc resume --work <W>` / `acc events`，不得凭记忆或猜测。
2. **区分来源**：
   - `attempt progress` 是 Agent 自述（未核实）；
   - `attempt artifact` 只是“已登记”，不等于已核验；只有 `acc artifact verify` 之后才是“已核验”（且只代表该核验人当时的判断）；
   - 交接包里的“ACC 推断”只是推断，“未知”照实引用，不要补全。
3. **接手先拿精简入口**：接手方第一步只运行 `acc resume --work <W>`（默认 `lean`；或读仓库里的 `.acc/resume.md`），先读顶部“接手前必读”三行（已决策约束 / 进行中 / 禁止回滚），确认后 `acc resume --work <W> --ack --by <agent>`，未 `--ack` 前 `attempt artifact/complete` 等写操作会被挂起；再严格按其中的接手执行约束与“最小读取集”：只改工作目录内文件，只读指定文件及需修改的目标，不列目录/递归搜索，不读 `__init__.py`/`__main__.py`/smoke/无关测试，不创建任务清单；除 `verify_cmd` 外不跑演示或额外验证命令，验收命令修改前后各跑一次；逐条满足“验收细则”，不要自行扩展验收口径。需要完整证据再 `acc handoff show --id <H>` 或 `acc resume --work <W> --profile full`。
4. **不越级接管**：只有 `acc route` 给出路径、用户确认后，才 `handoff prepare → deliver`。不要自行假设某会话可以恢复。
5. **验收有权限**：`work accept` / `work reject` / `handoff verify` 只能由工作项登记的 reviewer（或未指定 reviewer 时 role=reviewer/both 的 Agent）执行，且不能由交付该 Attempt 的执行者自验。
6. **审批不越权（v0.2）**：
   - `acc approval request` 只**发起**审批，不代表已批准；
   - 默认走**会话审批**：`approval ask` → 用户文字回复「批准/拒绝」→ `approval reply --reply <原话>`；`approval reply` 只接受明确的批准/拒绝，不得替用户推断或编造回复；只有用户本人明确授权时才可调用 `approval decide --by user`；
  - 非 user 的 `approval decide` 只能由 role=reviewer/both 的 Agent 执行；请求方 `requested_by` 与目标 Agent 不能自批；`risk=high` 只能由 `user` 决定；
   - 审批绑定动作指纹（work/attempt/agent/action/scope/risk/expires_at；v0.5 起有 `payload` 时也绑定规范化 JSON 参数）。一般审批一次性消费；`desktop.task` 任务授权对任务内多个白名单动作有效，受动作白名单、`max_actions`、有效期与 `approval close` 约束，不能复用到别的任务。
   - v0.4：`acc approval link` 生成的是“本人手机审批链接”，**只能发给本人**，不得回传给发起请求的 Agent；链接单次使用、短时有效、绑定同一动作指纹；不要把链接写进普通事件/日志。
   - v0.5：`desktop.task` 必须带策略 `--payload`（只含 `task / actions / max_actions`），且只能由 `user` 批准（Agent 不能代批高风险）；`executor enroll --confirm-pc` 只能由用户在 PC 本机执行；`executor act` 只排队、`executor serve` 只执行已批准、未关闭、未过期、`decided_by=user`、指纹匹配、作用域属于当前 Node 且在白名单与任务策略内的动作；不得给执行器加任意 shell 动作。
7. **唤醒受控（v0.2）**：`acc wake` 默认只生成计划；`--execute` 必须同时满足：已批准且未消费的 `--approval`、Agent 声明 `wake` 能力、用户配置的 `wake_command`、Node 在线、配额可用。请求方不能内联传入命令；不要绕过审批直接启动其他 Agent。
8. **副作用先登记**：push、部署、发消息、下单这类动作，执行前 `acc intent record --idem-key ...`，执行后 `acc intent settle --outcome succeeded|failed|unknown`；`unknown` 时**不要自动重试**，提醒用户人工核对。
9. **能力不夸大（v0.7）**：`acc adapter matrix` 默认全部 `unknown`；只有真实接口验证成功并有证据时才 `adapter declare --state supported --evidence "..."`。Node 远程桌面执行（白名单截屏/点击）≠ 原生 Agent Session 控制；受控测试执行器 `acc_worker.py` ≠ 原生商业 Agent；`discover` 只代表发现应用，不代表能 `session.list/read/send/resume/cancel`。目标 Agent `handoff.receive != supported` 时必须明说降级，不得宣称自动接续。
10. **失效分类与证据门（v0.7）**：Agent 失效（`quota_exhausted/rate_limited/process_exit/agent_unresponsive/session_closed/protocol_error/other`）走 `attempt fail` 或 `attempt monitor` 检出后落库；网络断开（`network_unreachable`）或 ACC 自身故障（`acc_service_fault`）只能用 `acc incident record`，**不得**用 `attempt fail` 给 Agent 记失败。存在 handoff 时，`work accept` / `handoff verify` 前必须至少有一个 `artifact verify` 为 `verified` 的产物（交接确认 ≠ 完成）；实测耗时/人工介入以 `acc continuity report` 为准。
11. **成本纪律（DEC-018）**：不要每个小动作都调 ACC。默认由协调层被动快照（`acc snapshot`）；执行方只在**小里程碑**顺手留一行 `attempt progress`（`--done/--next/--blocked`），优先与正常工程习惯（如小步 git commit）重叠。不要搬运完整 transcript，不要全量重放事件日志。
12. **不改写历史**：只追加事件，不直接改数据库，不删除记录。
13. **两层能力边界（v0.8）**：默认用宿主驱动层（Skill/MCP/CLI），不要求 API Key，ACC 不调用模型。只有用户明确要求启用独立 API Agent 层时才提示配置 `ACC_API_KEY` / `ACC_API_MODEL`（可选 `ACC_API_BASE_URL`）并运行 `acc agent run`；**不得要求用户把 API Key 贴在聊天里**，不把 key 写进命令/文件/事件。独立层默认 `acc-standalone`，只能调用白名单工具（只读查询、`acc_work_create`、`acc_approval_request` 仅 pending、归属自己的 `acc_attempt_progress/artifact`；v1.10 起可在 `--workspace` 内用 `fs_list`/`fs_read` 只读，`fs_write`/`shell_run` 只会先创建 pending 审批并暂停，等用户本人批准后再 `--resume RUN-id` 执行）；它不能批准审批、验收/退回工作项、核验产物、桌面执行、唤醒或执行非白名单命令；其 API 结果与 token 消耗以 `model_calls`/`agent_runs`/`metrics report` 为准，未用真实外部 API 联调前不得宣称已完成真实厂商接入。
14. **真实对象能力边界（v0.9）**：`adapter matrix` 里豆包/WorkBuddy AI 的 `supported` 来自真实桌面操作或本地只读接口的实测证据，**不代表存在稳定原生会话 API**：WorkBuddy AI 用本地 SQLite/JSONL 只读 + 桌面 UI 自动化控制，豆包用桌面 UI/AX；`codebuddy` CLI 独立认证失败、本地端口不是会话 API。UI 自动化依赖窗口/布局/坐标；不得把一次真实试验写成“任意商业 Agent 自动接续”。豆包无 Token 用量接口；WorkBuddy AI 的 `handoff.verify_handoff` 保持 unknown（独立验收由 `acc-verifier` 执行）。
15. **OAuth 授权边界（v0.10）**：`oauth pending` 只是摘要查询，不是批准；必须等用户在当前聊天明确回复「批准」或「拒绝」后才能 `oauth reply --reply "<原话>"`，只接受明确批准/拒绝词，不接受混合句。不要替用户选择 `--work`；未传 `--work` 的 grant 没有任何 Work 读取权限。外部 OAuth MCP 对 ACC 只读；不要把它描述成能审批、唤醒、执行或发消息。撤销用 `oauth revoke --grant G-n`，不要把 token/授权码写入事件、日志或聊天。

## 命令速查

| 场景 | 命令 |
|---|---|
| 总览 / 单个工作项 | `acc status` / `acc status --work W-1` |
| 工作台（静态/实时） | `acc board [--work W] [--output board.html] [--format json]`；`acc board serve [--host 127.0.0.1 --port 8767 --interval 5]` 本地只读页面，自动刷新、搜索与按工作项筛选（默认仅回环；非回环需 `--allow-remote`） |
| 一键工作台 / 登录自启（v1.9） | `acc workbench [--port 8767 --no-open --no-restart --quiet]` 单实例守护 + 自动打开浏览器 + 服务崩溃自动拉起；`acc workbench status [--format json]`、`acc workbench stop`；`acc workbench autostart enable\|disable\|status` |
| 项目级自动交接包（v1.11/v1.12/v1.14） | 用户手动切换 Agent 继续同一项目时：`acc handoff snapshot --repo <项目目录>`（本地零 LLM，生成 `.acc/HANDOFF.md`/`.json` + `AGENTS.md` 受管引用块 + “记忆校验”）；自动刷新：`acc handoff auto --repo <项目目录> [--once]` 或 `acc daemon run --handoff-repo <项目目录>`（输入指纹未变跳过，零 LLM）；新会话入口：`acc handoff resume --repo <项目目录>` 默认只读 L0 索引（≤1300 字符），`--profile l1|l2|full` 展开；细节按需 `acc handoff fetch <section> --repo <项目目录>`（`read-first/timeline/decisions/workspace/next/do-not-redo/verification/unknowns` 或 `l1/l2`）。不替代 `handoff prepare/ack/verify`；豆包会话未接入，列入未知项 |
| 独立 API Agent 运行时（v0.8/v1.10/v1.16/v1.17） | 仅用户明确要求时 `acc agent run --prompt "..." [--workspace <目录>] [--work W-1]`；默认宿主层零 LLM。独立层走 OpenAI 兼容 API，对 408/409/429/5xx/网络错误自动重试（`ACC_LLM_MAX_RETRIES` 默认 2），transcript 保留 reasoning 但不回传；发给模型前按消息/token 预算压缩（`ACC_AGENT_MAX_CONTEXT_MESSAGES` 默认 20、`ACC_AGENT_MAX_CONTEXT_TOKENS` 默认 3000）并截断超长工具结果；工具参数做 JSON Schema 校验；写操作/白名单命令先挂起审批，`--resume RUN-id` 续跑。v1.17 起 15 个工具含 `acc_continue_request`：可预览/申请把交接包续接给其他 Agent（`preview=true` 只读；默认只生成 pending `takeover.continue` 审批或 manual 记录，不能批准、不能派发；批准后由宿主 `acc continue sweep` 执行） |
| 交接语义补全与写门禁（v1.15） | 接手前防误恢复：`acc handoff build --repo <项目目录> --source qianwen [--since-hours 72]`（或仓库根 `python -m acc ...`）一条命令落盘 `.acc/HANDOFF.md/.json`、`.acc/decisions.jsonl`、`.acc/ROLLBACK.json`；摘要顶部与 `acc resume` 均输出必读三行（已决策约束 / 进行中 / 禁止回滚），`acc resume --work W-1 --ack --by <agent>` 确认后才放行 `attempt artifact/complete`；`acc handoff verify --repo <项目目录> [--format json]` 做完整性自检并计算回滚冲突率（禁止内容被恢复时返回码 1）；`acc observe qianwen --repo <目录>` 自动增量同步 decisions。**执行任何“恢复/补回”动作前先对照“禁止回滚”节** |
| 千问→接手摘要一条命令（v1.14） | 用户说“看千问对某仓库改了什么/整理成可接手状态”时：`acc handoff from qianwen --repo <项目目录> [--since-hours 72] [--full] [--format json]`；只读千问本地会话并按仓库过滤无关私人会话，按“收尾说明→git 未提交→验证命令”合成 ≤800 字符摘要（诉求/改了/验证/未提交/下一步），零 LLM。状态速览：`acc observe qianwen --repo <项目目录> --brief`（≤800 字符，`--full` 明细）。仓库根零安装入口：Windows `.\acc.cmd <命令>`，POSIX `./acc <命令>` |
| 运行态轻记忆与入口接入（v1.13） | 日常运行默认不读 ACC；异常/限流/规则不确定时 `acc runtime brief --repo <项目目录> --topic <主题>`（≤800 字符）；踩坑/改口径/修复后 `acc runtime note --repo <项目目录> --kind pitfall\|rule\|fixed\|open --text "..."`（或由 daemon/`handoff auto` 旁路自动抽取到 `.acc/RUNTIME.md/.json`，零 LLM）；新项目接入：`acc integrate install --repo <项目目录>`（幂等写 `ACC:ENTRY` 受管块到 `AGENTS.md` 等入口），自检 `acc integrate status --repo <项目目录>`，卸载 `acc integrate uninstall --repo <项目目录>`。写可全自动，读只能入口触发+按需调用；不改宿主二进制/全局 skill |
| 本地补丁账本 | `acc patch add\|list\|check\|remove`；`observe qianwen` 每轮自动校验并在失效时提示重打脚本 |
| 登记 Agent（能力默认 unknown） | `acc agent add --id <id> --name <名> --plan free --formats skill --role executor\|reviewer\|both [--node sora]` |
| 验证后声明能力 | `acc agent capabilities --id <id> --capabilities observe,resume,wake --note "经…验证"` |
| 外部 OAuth MCP（v0.10） | `acc oauth serve --host 127.0.0.1 --port 8765` · `acc oauth pending --code <码>` · `acc oauth reply --code <码> --reply "批准" --work W-1` · `acc oauth grants` · `acc oauth revoke --grant G-1 --reason "..."` |
| ChatGPT Tunnel（试点） | 本机 `acc_tunnel.py setup` → `acc_tunnel.py doctor` → `acc_tunnel.py run`；tunnel ID 放 `~/.acc/tunnel-client/tunnel-id.txt` 或 `CONTROL_PLANE_TUNNEL_ID`，runtime key 放 `~/.acc/tunnel-client/runtime.key` 或 `CONTROL_PLANE_API_KEY`（不要把 key 发到聊天）；先保持 `oauth serve` 与 tunnel 同时运行，再在 ChatGPT Connector 选择 Tunnel；授权仍走配对码 + 聊天批准。 |
| 更新配额状态 | `acc agent quota --id <id> --state available\|exhausted\|wait_for_reset\|disabled --reset-at "2026-12-21T00:00:00+08:00"` |
| 盘点/登记本机 Agent 应用 | `acc agent discover [--json]`（只读）；`acc agent discover --register --node sora`（幂等登记；新应用能力保持 unknown、不自动配置 wake；不覆盖已有能力/角色） |
| 配置/清除唤醒命令（仅用户） | `acc agent wake-config --id <id> --command "codex exec ..."` / `--clear` |
| 登记执行节点（Sora / 云主机） | `acc node register --id sora --name "Sora" --platform windows [--endpoint ...]` |
| 节点心跳 / 绑定 Agent | `acc node heartbeat --id sora [--status online\|offline\|disabled]`；`acc node bind --node sora --agent <id>` |
| 查看节点 | `acc node list` / `acc node show --id sora` |
| 发起审批（绑定动作指纹） | `acc approval request --work W-1 --agent <被授权 Agent> [--requested-by <请求宿主>] --action "wake:workbuddy-2" --scope "work:W-1" [--payload '{"x":100,"y":200}'] [--risk low\|medium\|high] [--expires-at ISO] [--attempt A-1 --fence 1]` |
| 发起桌面任务授权 | `acc approval request --work W-1 --agent <被授权 Agent> --requested-by <请求宿主> --action desktop.task --scope sora:desktop --payload '{"task":"...","actions":["desktop.click","desktop.screenshot"],"max_actions":10}' --risk high [--expires-at ISO]` |
| 发起会话授权请求（默认） | `acc approval ask --id AP-6 [--format json]`；把输出的【ACC 授权请求】原样发给用户，等待文字回复「批准」或「拒绝」 |
| 按用户文字回复记账 | `acc approval reply --id AP-6 --reply "批准" --fingerprint <fp>`；只接受用户明确文字回复，原话写入 decision_note（via=chat, decided_by=user） |
| 结束任务授权 | `acc approval close --id AP-6 --reason "任务完成"`；取消该任务排队中的动作，之后不能再排队 |
| 查看/手工决定审批 | `acc approval list --work W-1 --status pending`；`acc approval show --id AP-1`；仅本人明确授权时：`acc approval decide --id AP-1 --decision approve\|reject --by user [--fingerprint <fp>]` |
| 签发手机审批链接（仅本机 CLI） | `acc approval link --id AP-1 --base-url http://<电脑LAN-IP>:8766 [--ttl 60]`；只发给本人，不回传请求方 Agent |
| 启动手机审批桥 | `acc bridge serve --host 0.0.0.0 --port 8766`（仅可信局域网；默认 127.0.0.1） |
| PC 一次性授权本地执行器（仅本机） | `acc executor enroll --node sora --confirm-pc`；撤销：`acc executor revoke`；查看：`acc executor status` |
| 任务内动作排队 | `acc executor act --approval AP-6 --action desktop.click --payload '{"x":100,"y":200}'`；只排队，由执行器自动执行 |
| 运行 PC 本地桌面执行器 | `acc executor serve [--once] [--workdir prototype/.acc-executor]`；自动执行已批准 `desktop.task` 下排队且通过白名单/上限/有效期校验的动作 |
| 初始化 Core TLS / 生成配对码 | `acc core init-tls --tls-dir <dir> [--san DNS:...\|IP:...]`；`acc core pair-code --node sora --name SORA --platform windows --ttl 600` |
| 运行/检查/撤销 Core | `acc core serve --host 127.0.0.1 --port 8787 --tls-dir <dir>`；`acc core status`；`acc core revoke --node sora` |
| PC 配对 Node（本机确认） | `acc node pair --core https://<host:port> --ca-cert <ca.crt> --node sora --pair-code <码> --state-dir <dir> --confirm-pc`；`acc node remote-status --state-dir <dir>` |
| 运行 Node 主动出站 Agent | `acc node agent --state-dir <dir> --workdir <dir> --interval 2`（由 `acc_supervise.py --name acc-node -- python ...` 守护） |
| 唤醒计划 / 执行 | `acc wake --agent <id> [--work W-1]`（只计划）；`acc wake --agent <id> --work W-1 --approval AP-1 --execute`；`acc wake --list [--work W-1]` |
| 登记工作项（不拆解） | `acc work create --title "..." --goal "..." --acceptance "..." --reviewer doubao [--acceptance-check "机器可判定的验收细则" ...]`（可重复 `--acceptance-check`，会被 lean resume 继承） |
| 登记会话（用户自开的 External） | `acc session register --agent <id> --title "..." --managed-by user` |
| 开始一次尝试（拿到 Attempt 与 fence） | `acc attempt start --work W-1 --session S-1` |
| 记录小步进度（自述） | `acc attempt progress --attempt A-1 --fence 1 --done "..." --next "..." --blocked "..."` |
| 登记产物（事实，但仅登记） | `acc attempt artifact --attempt A-1 --fence 1 --kind file --locator <路径> --desc "..."` |
| 核验产物 | `acc artifact verify --id ART-1 --by doubao --note "核对内容与依据"`（或 `--status rejected`） |
| 被动快照工作区（协调层付费） | `acc snapshot --work W-1 --path <目录> --note "..."` |
| 登记显式失效（如额度耗尽） | `acc attempt fail --attempt A-1 --fence 1 --reason quota_exhausted --detail "原文提示"`；Agent 失效原因：`quota_exhausted/rate_limited/process_exit/agent_unresponsive/session_closed/protocol_error/other` |
| 看护 Attempt 进程/心跳（v0.7） | `acc attempt watch --attempt A-1 --pid <PID> --heartbeat-timeout 30`；`acc attempt heartbeat --attempt A-1 --fence 1`（progress 也会刷新）；`acc attempt monitor --work W-1 [--heartbeat-timeout 30] [--format json]` 一次扫描 process_exit/session_closed/agent_unresponsive 并自动落失败 |
| 诊断失效 / 记录基础设施故障（v0.7） | `acc attempt diagnose --work W-1 --format json`；`acc incident record --kind network_unreachable\|acc_service_fault --work W-1 --detail "..."`；`acc incident list [--work W-1]`（网络/ACC 故障不得用 attempt fail 归咎 Agent） |
| 能力边界矩阵/声明/探测（v0.7） | `acc adapter matrix [--agent <id>] [--format json]`；`acc adapter declare --agent <id> --layer agent_integration\|session_control\|handoff --capability <cap> --state supported\|unsupported\|unknown --evidence "真实证据"`；`acc adapter probe --agent claude-code [--live] [--format json]`（只有真实成功拿到 session_id 才 supported） |
| 路由建议（含配额可用性） | `acc route --work W-1` |
| 生成交接包 | `acc handoff prepare --work W-1 --from-attempt A-1 --to-agent <接手者> [--entry-commit <sha>] [--next-action "..."] [--verify-cmd "..."] [--acceptance-check "补充验收细则" ...] [--file-to-read <仓库内相对路径> ...] [--next ..] [--unknown ..] [--do-not-redo ..] [--constraint ..] [--decision ..] [--snapshot-path <项目目录>]`（验收细则缺省继承工作项；`--file-to-read` 拒绝绝对路径/盘符/`..`） |
| 查看完整交接包 | `acc handoff show --id H-1 --format md`（或 `--format json`） |
| 交接追问（v0.7） | `acc handoff question --id H-1 --question "..." --asker <agent>` |
| 连续性报告（v0.7） | `acc continuity report --work W-1 [--format md\|json]`（失效/检测延迟、各阶段耗时、失败后人工介入、追问、重复劳动、验证与结果） |
| 资源/成本度量（v0.7/v0.8） | `acc metrics sample --component core\|core-supervisor\|node\|node-supervisor --pid <PID> [--note "..."]`；`acc metrics report [--format json]`（宿主驱动层默认零模型调用；仅显式 `acc agent run` 的调用/token 记入 `model_calls`；CPU 为进程累计平均值；traffic 为 JSON payload 字节，不含 HTTP/TLS 头） |
| 查看 Agent 两层状态（v0.8） | `acc agent layers [--format json] [--api-key-env ENV] [--model M] [--base-url URL]`（只显示 `api_key_present` 布尔值与脱敏地址，不显示 key 值；默认宿主驱动层 `available`，独立 API 层 `configured\|unconfigured`） |
| 显式运行独立 API Agent（v0.8/v1.10） | 先由用户在本机环境设置 `ACC_API_KEY` 与 `ACC_API_MODEL`（可选 `ACC_API_BASE_URL`）；`acc agent run --prompt "..." [--workspace DIR] [--work W-1] [--agent acc-standalone] [--max-steps 6] [--timeout 60] [--format json]`；审批暂停后 `acc agent run --resume RUN-id` 继续。14 工具：协调白名单 + 受限工作区 `fs_list`/`fs_read`/`fs_write`/`shell_run`（写/命令需 pending 审批，限定 `--workspace`，禁止审批决定/验收/核验/桌面执行/唤醒/非白名单命令） |
| **接手方精简入口** | `acc resume --work W-1`（默认 `lean`：只含目录内相对产物、接手约束、验收细则与最小读取集，不含操作方命令/仓库外路径；`--profile full` 兼容完整证据；`--format json`；`--write <项目目录>` 写入 `<目录>/.acc/resume.md`） |
| 接手者收件箱 | `acc inbox --agent workbuddy-2` |
| 投递 / 确认 | `acc handoff deliver --id H-1 --to-attempt A-2` → `acc handoff ack --id H-1 --attempt A-2 --fence 2 --note "我理解：…"` |
| 完成尝试（自述） | `acc attempt complete --attempt A-2 --fence 2 --summary "..."` |
| 验收通过 / 退回 | `acc work accept --work W-1 --agent doubao --note "..."` / `acc work reject --work W-1 --agent doubao --note "差在哪里"` |
| 验收交接包（等价路径） | `acc handoff verify --id H-1 --agent doubao --note "..."`（要求接手 Attempt 已 delivered、工作项 in_review、验收人合格） |
| 事件日志 | `acc events --work W-1` |

### 失效原因（`--reason`）

`quota_exhausted`（免费额度用完，最常见）· `rate_limited`（被限流）· `process_exit`（进程退出，可由 `attempt monitor` 检测）· `agent_unresponsive`（心跳超时）· `session_closed`（会话被回收）· `protocol_error`（协议报错）· `other`。网络断开与 ACC 服务故障不是 Agent 失效，走 `acc incident record`。

## 四个典型流程

### A. 用户说“WorkBuddy-1 额度用完了 / 它那边提示今日额度已用完”

1. `acc status --work <W>` 确认当前 Attempt 与 fence。
2. `acc attempt fail --attempt <A> --fence <f> --reason quota_exhausted --detail "<用户贴回的原文>"`。
3. `acc agent quota --id workbuddy-1 --state exhausted --reset-at "<已知重置时间或省略>"`。
4. `acc route --work <W>` 把配额感知的路径讲给用户选（同 Agent 新会话 / 换 Agent / 等待重置 / 人工桥接）。
5. 若换 Agent：`acc handoff prepare ... --to-agent <接手者> --entry-commit <sha> --next-action "..." --verify-cmd "..." --acceptance-check "<机器可判定的验收细则>" --file-to-read <最小读取集文件>`（把精确标题/退出码/哈希等可判定条件写进验收细则，避免接手方自行解释或验收后再追问）。
6. 需要仓库可见入口时：`acc resume --work <W> --write <项目目录>`，生成 `<项目目录>/.acc/resume.md`（建议项目 `AGENTS.md` 写一句“接手前先读 `.acc/resume.md`”）。

### B. 你是接手者（知道 ACC，主动来拉取）

1. `acc resume --work <W>`（一条命令；若仓库已有 `.acc/resume.md` 也可直接读它）→ 按 `next_action` / `verify_cmd` 开工。若有待审批，resume 会列在最前面。
2. `acc session register --agent <你> ...` → `acc attempt start --work <W> --session <S>`。
3. 若已有交接包：`acc handoff ack --id <H> --attempt <A> --fence <f> --note "我理解：<一句话复述>"`。
4. 每个小里程碑后顺手记录：`acc attempt progress --attempt <A> --fence <f> --done "..." --next "..."`，新产物用 `acc attempt artifact` 登记。
5. `acc attempt complete --attempt <A> --fence <f> --summary "..."`，等待验收人 `acc work accept/reject`（或 `handoff verify`）。

### C. 你是验收人（豆包，`doubao`）

1. 对关键产物运行 `acc artifact verify --id <ART> --by doubao --note "核对依据"`（不是每个产物都必须核验，挑关键项）。
2. 通过：`acc work accept --work <W> --agent doubao --note "核对结论"`（若该工作项有已确认的交接包，会自动置 verified）。
3. 不通过：`acc work reject --work <W> --agent doubao --note "缺什么/哪里不符"`，工作项回到 open，由下一 Attempt 补齐。

### D. 远程宿主请求唤醒 / 需要审批（v0.2）

1. 宿主或 Agent 发起：`acc approval request --work <W> --agent <被授权 Agent> --requested-by <请求宿主> --action "wake:<agent>" --scope "work:<W>" --risk medium`（拿到 `AP-id` 与 `fingerprint`）。
2. 生成会话授权请求：`acc approval ask --id <AP-id>`，把【ACC 授权请求】（谁请求、精确动作、作用域、参数、风险、指纹、有效期）原样发给用户，并以「请直接回复批准或拒绝」结尾；不要让用户“稀里糊涂点同意”。
3. 等用户下一条消息明确回复「批准」或「拒绝」后，记录：`acc approval reply --id <AP-id> --reply "<用户原话>" --fingerprint <fp>`；随后用 `acc approval show --id <AP-id>` 核对 `decided_by=user`、`via=chat` 和 `decision_note`。
   - 用户回复含糊（如“再看看”“应该可以”）时，不得决定；继续追问直到明确批准或拒绝。
   - 只有用户明确要求或会话审批不可用时，才用备选手机审批链接（`acc bridge serve` + `acc approval link`，仅发给本人）。
4. 只有已批准且未消费的审批才能执行：`acc wake --agent <A> --work <W> --approval <AP-id> --execute`；否则只运行 `acc wake --agent <A> --work <W>` 生成计划。
5. 执行后看 `acc wake --list` / `acc status --work <W>`；失败或超时不会自动重试，需重新审批。

> v0.2 的 Node / 心跳 / 唤醒执行在本机数据库与本地子进程上验证；v0.3 的 remote MCP 入口在本机回环与 `acc_host.py` 替身上验证；v0.6 已通过 Pinggy raw TCP 临时隧道完成云主机 Core ↔ Sora Node 的 mTLS 配对、心跳、远程白名单截图、撤销与自动重连实测（见 `deploy/README.md`）。尚未在真实 Tailscale/Headscale/frp 账号上验证固定入口，也没有移动端 UI；Pinggy 60 分钟租约地址会变，不能作为生产入口。不要夸大可用范围。

## 免费套餐下的约定（DEC-016）

- 所有 Agent 默认 `plan=free`；**不要建议用户开通付费/企业套餐**来“解决问题”，优先走换 Agent、等额度重置（`wait_for_reset`）或人工桥接。
- Agent 一般**无法知道自己的剩余额度**：不要要求它判断“还能不能用”，只要求在小里程碑留痕；停止/额度耗尽由外部信号（用户反馈、Managed 适配器退出码）触发。
- 本技能不调用任何模型 API，不产生额外 Token；你只做理解与表达，状态一律来自 `acc` 命令。