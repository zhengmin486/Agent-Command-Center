# ACC v0.9 能力边界与 Adapter 矩阵（v0.9 真实对象快照 + v0.8 Agent 两层能力）

> 更新：2026-12-21。原则：**默认 unknown；只有真实接口/探测有证据才声明 supported；unsupported 表示明确不支持；降级路径必须说清楚，不把人工/脚本桥接包装成“自动接续”。**
> v0.8 补充：Agent 能力分两层——默认**宿主驱动层**（豆包等宿主经 Skill/MCP/CLI 驱动 ACC，零模型调用、不需要 API Key）与显式启用的**独立 API Agent 层**（`acc agent run`，OpenAI 兼容 API + 10 工具白名单，默认 `acc-standalone`，`managed_by=acc`、`formats=api`、`capabilities=unknown`）。`acc adapter matrix` 新增 `agent_layers` 摘要（version=0.9）；独立层只是 ACC 内部受控的 API Agent，不是原生商业 Agent，也不改变本矩阵四层的 unknown 状态。详见 `docs/AGENT_LAYERS.md`。
> v0.9 补充：在 `trials/v09-real-objects-2026-12-21/` 对**豆包**与 **WorkBuddy AI 5.12.5** 做真实会话接口验证（发现/读取/发送/恢复/取消），并跑通真实 `logslice` 交接试验；能力逐项写入该试验 DB 的 `adapter_capabilities`（`evidence/matrix_v09.json` 为导出快照）。**注意：两者的发送/取消/恢复均依赖桌面 UI 自动化桥接（WorkBuddy AI 可用本地 SQLite+JSONL 只读；豆包用 AX/坐标），没有拿到可直接控制既有会话的公开原生 API；supported 表示该真实路径已实测可用，不代表存在稳定编程接口。**
> v0.11 补充：`workbuddy-local-v1` 是**只读观察适配器**，不是会话控制适配器。`acc observe workbuddy` 只读 `.workbuddy/workbuddy.db` 与 `projects/**/*.jsonl` 尾部/增量，用于 `session.list/read_status` 的被动观察与失效分类；不能发消息、恢复、取消或接管会话，也不把桌面 UI 自动化包装成原生 API。它只让层 2/3 的 `read_status` 多一条结构化只读证据，不改变四层能力的 supported 判定规则；stale 只标记不接管，Attempt 联动仅限已存在的 running Attempt。详见 `trials/v11-workbuddy-observer-2026-12-21/REPORT.md`。
> v1.1 补充：首批范围锁定 6 个 Agent（WorkBuddy、WorkBuddy AI、豆包桌面、TRAE CN 免费版、千问桌面、ZCode）。本版只增加**本地只读观察**与**数据源可读性探测**，不扩张为控制适配器：WorkBuddy/WorkBuddy AI/ZCode/千问已有本地只读适配器；豆包与 TRAE CN 的本地会话库为非明文/加密存储，暂只能继续走桌面 UI/AX，不伪造本地观察结果。

## 四层严格分开

ACC 把“能远程操作 PC”与“能接管一个原生 Agent Session”分成不同层；任何一层都不能代替另一层的能力声明。

| 层 | 含义 | 当前实现/证据 | 不代表什么 |
| --- | --- | --- | --- |
| 层 1 `node_remote` | PC Node 远程白名单执行（`desktop.*`） | `acc_node_agent.py` + Core mTLS 中继；Sora Node 在线、`confirm_pc=true`、`executor_enrolled=sora`；v0.6 已实测远程截图/撤销/守护重启，v0.7 持续心跳并上报 `poll_interval_s=2.0` | **不等于**能发现/读取/控制 Claude Code、Codex、WorkBuddy 等原生 Agent Session |
| 层 2 `agent_integration` | 原生 Agent 接入：发现、会话列举/读取/发消息/恢复/取消、结果读取 | v0.9 试验 DB：豆包与 WorkBuddy AI 的 `discover/session.list/session.read/session.send/session.resume/session.cancel/result.read` 均以真实操作证据声明 supported（WorkBuddy AI 本地 SQLite+JSONL 只读、桌面 UI 自动化控制；豆包桌面 UI/AX）。`evidence/matrix_v09.json` 可复核 | 均为真实桌面/本地路径验证；**不等于拿到公开原生会话 API**（CLI/端口/代码未提供可用控制接口），也不代表其它 12 个应用已接入 |
| 层 3 `session_control` | Session 控制：启动/恢复/取消/读状态/发消息 | v0.9 试验 DB：豆包与 WorkBuddy AI 的 `start/resume/cancel/read_status/send_message` 均经桌面 UI 自动化实测声明 supported（WorkBuddy AI 的 `read_status` 另可读 SQLite `sessions.status`）；`acc_worker.py` 的受控测试执行器仍保留自己的演示声明 | 桌面 UI 自动化不是稳定原生 API；`read_status` 对豆包只是通过停止按钮/文本稳定观察，不是结构化状态字段 |
| 层 4 `handoff` | 跨 Agent 交接：ACC 内核机制 + 各 Agent 的接收/续接/验收能力 | ACC 内核 `prepare/deliver/ack/verify/resume` = supported；v0.9 真实 `logslice` 试验中 WorkBuddy AI（`workbuddy-ai`/`workbuddy-ai-b`，同一产品的新会话 profile）`receive/continue` = supported（读取 `.acc/resume.md` 并完成剩余工作）；独立验收由 `acc-verifier` 脚本执行（`handoff.verify_handoff` 未由 WorkBuddy AI 自身声明） | 内核支持交接 ≠ 任意 Agent 已能自主读取/接续；豆包未做真实 handoff 接续（`receive/continue/verify_handoff` 仍 unknown）；WorkBuddy AI 的 `verify_handoff` 仍 unknown |

## 命令

```bash
acc adapter matrix [--agent <id>] [--format text|json]      # 查看四层矩阵，默认全部 unknown
acc adapter declare --agent <id> --layer <agent_integration|session_control|handoff> \
  --capability <cap> --state <supported|unsupported|unknown> --evidence "<真实证据>" [--verified-by ...]
acc adapter probe --agent claude-code [--live] [--cli <path>] --format json
```

- 能力目录：
  - `agent_integration`: `discover`, `session.list`, `session.read`, `session.send`, `session.resume`, `session.cancel`, `result.read`
  - `session_control`: `start`, `resume`, `cancel`, `read_status`, `send_message`
  - `handoff`: `receive`, `continue`, `verify_handoff`
- `declare --state supported` 必须带非空 `--evidence`，否则报错；证据写入 `adapter_capabilities` 并记 `adapter.capability_declared` 事件。
- `probe` 先找本机可执行文件并跑 `--version`，只能据此声明 `agent_integration.discover=supported`；`--live` 才做一次最小真实调用（如 Claude Code `-p --output-format json --max-turns 1 --session-id <uuid>`），**只有返回成功且拿到 session_id 才声明 `session_control.start` / `agent_integration.result.read` supported**；凭据不足/报错只把 `start` 记为 `unknown` 并保存失败证据，不把“CLI 存在”当“Session 可控”。`session.resume`、`session.list`、`session.send`、`session.cancel` 等未实测前保持 unknown。

## 2026-12-21 v1.1 首批 6 个 Agent 本地只读观察

范围锁定为 6 个：WorkBuddy（国内版）、WorkBuddy AI（国际版）、豆包桌面、TRAE CN 免费版、千问桌面、ZCode。命令：

```bash
acc observe first-batch --format json     # 只读探测 6 个数据源（不写外部数据）
acc observe workbuddy --format json       # workbuddy-local-v1
acc observe workbuddy-ai --format json    # workbuddy-ai-local-v1（与国内版独立 Agent/产品/适配器）
acc observe zcode --format json           # zcode-local-v1
acc observe qianwen --format json         # qianwen-local-v1（sessions.json + thread-events.jsonl）
```

| Agent | 本地数据源 | 当前只读观察 | 2026-12-21 本机探测 | 控制/接续边界 |
| --- | --- | --- | --- | --- |
| WorkBuddy（国内版） | `.workbuddy/workbuddy.db` + `projects/**/*.jsonl` | `workbuddy-local-v1`：SQLite `mode=ro` + JSONL 增量 | ready（明文 SQLite） | 只读；控制另立适配器 |
| WorkBuddy AI（国际版） | `.workbuddy-ai/workbuddy.db` + `projects/**/*.jsonl` | `workbuddy-ai-local-v1`：与国内版隔离，不共用 Agent/产品四元组 | ready（明文 SQLite） | 只读；v0.9 的桌面 UI 控制证据保持原样 |
| 豆包桌面 | `sdk_storage/*/im.db`、`messages.db` | 未实现本地适配器（非明文 SQLite，读取失败） | encrypted | 仅保留桌面 UI/AX 路径；不把 UI 自动化包装为原生 API |
| TRAE CN 免费版 | `ModularData/ai-agent/database.db`、`Local Storage/config.db` | 未实现本地适配器（非明文 SQLite） | encrypted | `state.vscdb` 仅配置无会话；免费版无 ACP CLI |
| 千问桌面 | `qwen-agent/*/projects/*/sessions/sessions.json` + `thread-events.jsonl` | `qianwen-local-v1`：事件尾部分类（completed/error/started） | ready（JSON + JSONL） | 只读；控制另立适配器 |
| ZCode | `.zcode/cli/db/db.sqlite`（`session`/`turn_usage`/`model_usage` 等） | `zcode-local-v1`：SQLite `mode=ro` + 运行进程存活检查 | ready（明文 SQLite） | 只读；控制另立适配器 |

- 真实本机扫描结果（临时试验 DB，不写外部数据）：WorkBuddy 5 个会话、WorkBuddy AI 11 个会话、千问 2 个窗口内会话、ZCode 1 个会话均完成分类；ZCode 真实会话因 `turn_usage=error` 且错误文本为余额不足，被分类为 `needs_takeover/quota_exhausted`；千问一个未闭合的 `turn_started` 会话被分类为 `stale`；所有适配器 `llm_calls=0`。
- 只读适配器只写 ACC 自己的 `observed_sessions`/`observer_scans`/`events`（事件幂等），不修改任何外部应用数据库/JSON/配置文件；`--auto-handoff` 与 `--request-approval` 仍沿用既有边界（只生成 draft/待批，不自动批准或执行接管）。
- 合成 fixture 测试：`prototype/test_acc_first_batch.py` 8 个用例通过（WorkBuddy AI 隔离、ZCode 分类/幂等/自动交接、千问分类/幂等、6 源探测）；原 `test_acc_observe.py` 13 个用例保持通过。豆包/TRAE 的本地库编码方式未做逆向或绕过。

## 2026-12-21 v0.9 真实对象快照（`trials/v09-real-objects-2026-12-21/`）

证据文件：`evidence/capabilities_workbuddy_ai.json`、`evidence/capabilities_doubao.json`、`evidence/matrix_v09.json`、`evidence/continuity_report_w1.json`；试验 DB（运行库，不随公开仓库分发）。完整报告见同目录 `REPORT.md`。

| 能力（agent_integration） | WorkBuddy AI 5.12.5 | 豆包 Windows 桌面版 | 证据摘要 |
| --- | --- | --- | --- |
| `discover` | supported | supported | WorkBuddy：运行中 `WorkBuddyAI-app.exe` + 配置目录 `C:/Users/<user>/.workbuddy-ai`；豆包：`Doubao.ChatApp` 窗口/AX 侧栏 |
| `session.list` | supported（本地 SQLite `sessions` 只读） | supported（AX 侧栏 `conversation_<id>` 链接枚举） | WorkBuddy 列出本轮 A/B/B2/验证会话；豆包列出主对话/测试会话等 |
| `session.read` | supported（JSONL 事件与 `providerData.rawUsage`） | supported（AX 文本） | WorkBuddy 解析消息/思考/工具调用/用量；豆包读取 OK/RESUMED 与取消后部分文本 |
| `session.send` | supported（桌面 UI 自动化新建任务） | supported（桌面 UI Ctrl+Shift+K 新建对话） | WorkBuddy 新会话 `redacted-session-04-...` 回复 OK；豆包新会话 `redacted-conversation-3` 回复 OK |
| `session.resume` | supported（桌面 UI 点开同一会话追加消息） | supported（点回同一会话追加消息） | WorkBuddy 同会话 `redacted-session-04-...` 发送 005 回复 RESUMED，JSONL 同文件增至 20269 字节；豆包同会话发送 002 回复 RESUMED，URL/ID 不变 |
| `session.cancel` | supported（桌面 UI 点击「停止」） | supported（桌面 UI 点击右下角蓝色停止按钮） | WorkBuddy Agent A 会话 JSONL 末条 `Interrupted by user`；豆包长文请求生成到 5/20 段时停止，2 秒后及约 3 分钟后文本仍停留在 5 段 |
| `result.read` | supported（最终回复 + rawUsage Token 明细） | supported（最终/部分回复文本；**无 Token 用量**） | WorkBuddy 有逐请求 token 统计；豆包 UI/AX 不暴露 token |

- `session_control` 层同步声明：WorkBuddy AI 与豆包的 `start/resume/cancel/read_status/send_message` 均已按真实 UI/本地只读证据声明 supported；其中豆包 `read_status` 是 AX/截图中停止按钮存在/消失与文本稳定，不是结构化状态字段。
- `handoff` 层：WorkBuddy AI（`workbuddy-ai` 与同一产品第二 profile `workbuddy-ai-b`）`receive/continue` = supported（真实 `logslice` 交接：B 读取 `.acc/resume.md`，仅改测试/README，未重写 core/cli；35 tests OK、独立验收 23/23；人工对照 30 tests OK、独立验收 23/23）；WorkBuddy AI `verify_handoff` = unknown（独立验收由 `acc-verifier` 脚本执行）；豆包 `receive/continue/verify_handoff` 均 unknown（未做真实 handoff 接续）。
- **接口边界**：WorkBuddy AI 的会话发送/取消/恢复没有可用公开 API；`codebuddy` CLI 独立运行返回 `Authentication required`，未绕过；本地端口 18489/39141/61538 探测不是会话控制 API。豆包未发现可用本地会话 CLI/数据库，全部走桌面 UI/AX。**不要把上述 supported 解读为“存在稳定原生 API”或“任意商业 Agent 自动接续”。**

## 2026-12-21 v0.7 Sora 实测快照（`trials/v07-continuity-2026-12-21/`）

- 本机盘点（`discover.json`）：Windows 上发现 14 个 Agent 应用（豆包、WorkBuddy、WorkBuddy AI、TRAE CN、Cursor、Qoder、Qoder CN、ZCode、千问、DeepSeek Harness、HireMe AI、Claude Code、Codex、Microsoft Copilot）；`discovered=14, runtime=14, config_only=0`。**盘点只是元数据登记。**
- Claude Code（`native-probe.json`，真实 CLI v2.1.349）：
  - `agent_integration.discover = supported`（证据：`E:\Program Files\ClaudeCode\claude.EXE`，version 2.1.349）。
  - `--live` 最小 print 探测返回 `is_error=true, api_error=no_credential, result="Not logged in"`，`usage` 所有 token=0、耗时 0.921s、session_id 已生成但无有效会话产出；因此 `session_control.start = unknown`（不是 unsupported，也不是 supported）。
  - `session.list/read/send/resume/cancel` 与 `result.read` 均未实测 → unknown。
- 其余 13 个本机应用（v0.7 当时）：未做真实接口登录/调用探测（`codex` CLI 不在 PATH；Cursor 等为桌面应用），全部能力保持 unknown；其中豆包与 WorkBuddy AI 已在 v0.9 另做真实验证（见上方快照）。
- 受控测试适配器（仅在 `demo_v07.py` 的演示 DB 中声明，`REPORT.json` 可复核）：
  - `worker-a`：`session_control.start = supported`（ACC 拉起真实子进程，子进程实际调用 `attempt progress/artifact` 写文件后阻塞，随后被 harness 终止）。
  - `worker-b`：`session_control.start`、`handoff.receive`、`handoff.continue = supported`（子进程真实读取 `.acc/resume.md` 与交接包，ack 后只读核对已有 slugify，仅追加 `word_count`，登记产物并 complete）。
  - `doubao`（演示中的独立验收人）：`handoff.verify_handoff = supported`（独立运行 `verify_text_tools.py` rc=0，核验产物后 `work accept`）。
  - 这些证据只说明 **ACC 连续性内核和受控适配器**能完成闭环，不说明 Claude Code/Codex/WorkBuddy 等原生商业 Agent 已支持自动接续。目标 Agent 未声明 `handoff.receive=supported` 时，`handoff prepare` 会打印降级提示，要求脚本/人工驱动读取 resume。
- 层 1 远程执行（v0.6 实测延续）：Sora Node 证书已配对且 `confirm_pc=true`，`executor_enrolled=sora`，v0.7 Node 上报 `poll_interval_s=2.0`；Core↔Node mTLS 心跳/轮询正常（v0.7 记录流量计数）。这仍只是桌面白名单执行通道。

## 失效分类与降级路径（v0.7）

| 信号 | `acc attempt diagnose` 分类 | 是否 Agent 失效 | 处理 |
| --- | --- | --- | --- |
| Agent 执行进程退出（`attempt watch --pid` 探针） | `agent_process` / `process_exit` | 是 | `attempt monitor` 落库 → `route` → `handoff prepare` |
| Agent 心跳超时（`attempt heartbeat` / progress 未更新） | `agent_unresponsive` | 是 | 同上 |
| Session 已关闭但 Attempt 仍 running | `session_failure` / `session_closed` | 是 | 新建 Session 接续 |
| Agent 自报额度耗尽/限流 | `agent_quota` | 是 | 路由换 Agent 或 `wait_for_reset` |
| 网络断开/Node 离线（`incident record --kind network_unreachable`） | `network` | **否**（不标记 Agent failed） | 先修复链路/Core/Node；`attempt fail --reason network_unreachable` 会被拒绝 |
| ACC 自身服务故障（`incident record --kind acc_service_fault`） | `acc_service` | **否** | 检查 supervisor/日志，不归咎 Agent |
| Agent 显式 `attempt fail --reason ...` | 按原因映射 | 见上 | 记 `failure.detected` source=`explicit_report`；`process_exit` 等可由 watch 检测 source=`process_probe` |

**降级路径**：原生 Agent 能力未验证时，ACC 只能提供：(1) 受控测试适配器/外部脚本执行续接；(2) 人工桥接（用户或宿主把 `acc resume`/`.acc/resume.md` 交给目标 Agent）；(3) API/CLI 探测成功后按证据逐项声明 supported。不得把 (1)/(2) 描述为原生 Agent 自动接续。
## v1.2 控制通道（非桌面 UI 入口，2026-12-21 本机实测）

目标：回答“ACC 能否不点桌面 UI 就向某个 Agent 发指令/读状态/取消”。结论来自本机真实进程、真实 CLI 与真实协议握手，`acc control matrix` 可复现。

| Agent | 通道形态 | 入口 | 版本 | 门禁 / 结论 | session_control |
| --- | --- | --- | --- | --- | --- |
| WorkBuddy 国内版 | CLI + stdio 协议服务 | `<install>/versions/<ver>/resources/app.asar.unpacked/cli/bin/codebuddy` | CLI 2.185.0 | `-p` 报 `Authentication required`：CLI 与桌面端凭据不共享，需一次性 `codebuddy login` | cancel/read_status=supported，start/resume/send_message=unknown |
| WorkBuddy AI 国际版 | 同上（独立 home） | 同上，`%USERPROFILE%\.workbuddy-ai` | CLI 2.181.0 | 同上 | 同上 |
| ZCode | CLI + 自定义 stdio 协议 | `<install>/resources/glm/zcode.cjs` | 0.18.4 | `-p` 报 `Select a model before sending a message`；`app-server` 需客户端应答反向请求 | cancel/read_status=supported，其余 unknown |
| 千问桌面 | 无 | — | — | `agent_host.exe` 为 Node SEA，仅命名管道 + 内部 ticket，无公开 CLI/HTTP 会话接口 | 全部 unsupported |
| 豆包桌面 | 无 | — | — | 本地库非明文，本地端口只回 404 未知路由 | 全部 unsupported |
| TRAE CN | 无 | — | 3.4.37 | `trae-cn` CLI 只能开窗口（`--mode ide|agent`），无会话子命令；无监听端口 | 全部 unsupported |

### WorkBuddy 可用的控制面（已核对 `codebuddy --help`）

- 无头调用：`-p/--print` + `--output-format text|json|stream-json`，`--input-format stream-json` 支持流式输入；
- 续会话：`-r/--resume [sessionId]`、`-c/--continue`、`--session-id <uuid>`、`--fork-session`；
- 协议服务：`--acp`（stdio ndJSON ACP）、`--acp-transport streamable-http`、`--serve`（Web UI + REST，`--port/--auth`）；
- 后台会话：`--bg/--background`、`ps / logs / attach / kill / respawn / daemon`；
- 注意：`ps` 在当前版本对宿主内部路由 `/internal/ps` 返回 `No mapping found`，后台会话面只覆盖 CLI 自己拉起的会话，不覆盖桌面 UI 里正在跑的会话。

### ZCode app-server 协议形状（实测）

- 传输：`node zcode.cjs app-server --stdio`，必须设 `ZCODE_BUILTIN_PROVIDER_CONFIG_FILE=<install>/resources/config/provider/zcode-builtin.json`，否则报“无法定位 CLI ZCode Built-in Provider Config”。
- 信封：`{"id":1,"method":"session/create","params":{...}}` —— **不是 JSON-RPC**，带 `jsonrpc` 字段会被 `-32600` 拒绝；参数不符会返回 Zod 明细（可据此反推 schema）。
- 方法面：`session/create|send|resume|stop|setModel|list|read|events|subscribe|usage`、`session/lifecycle/getState`、`provider/refreshRegistry`。
- `session/create` 必填 `params.workspace.workspacePath` 与 `workspaceKey`；创建过程中服务端会反向请求 `session/requestRuntimePreferences`，客户端 15s 内不应答即 `-32022 Client request timed out`。这是当前 ZCode 全自动控制的唯一缺口。

### ACC 侧实现

- `acc control matrix [--agent] [--no-probe] [--install-dir] [--format json]`：发现入口、跑 `--version` 确认可执行、把能力写进 `adapter_capabilities`（`supported` 必须带证据）。
- `acc control plan`：只输出 argv/环境，不执行；`acc control send`：真正 spawn 并解析 `--output-format json`；`acc control cancel --pid`：终止自己拉起的进程树。
- 门禁分类：`auth_required` / `model_not_selected` / `quota_exhausted` / `config_missing` / `timeout` / `agent_error`，与 `attempt diagnose` 的失效分类口径一致。
- 边界：不代用户登录、不改外部应用配置与数据库、不做桌面 UI 自动化；桌面授权仍走 ACC approval + executor。

## v1.5 控制通道逐项验证（方案 C，2026-12-22 本机非 live 实测）

命令：`acc control verify --agent <id> [--live] [--format json]`。默认非 live 只做无模型调用探测；`--live` 才在临时工作目录执行一次最小 headless 调用，**只有真实成功才声明 `supported`**，被登录/模型/额度门禁挡住时保持 `unknown` 并保存门禁证据。验证结果写入 `adapter_capabilities`（`verified_by=acc control verify`）并记 `control.verified` 事件；`acc board` 新增“控制通道能力”表，`unknown`/`unsupported` 显式降级展示。v1.2 静态矩阵保留为历史探测；**当前状态以 `control verify` 结果为准**。

| Agent | 验证方式 | start | resume | cancel | read_status | send_message | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| WorkBuddy 国内版（CLI 2.185.0） | 非 live：`--help` 参数检查 + 真实 `--acp` 进程启动并取消 | unknown | unknown | supported | unknown | unknown | `--help` 含 `-p/--print`、`--resume`、`stream-json`、`--output-format`；`-p` 受登录门限制未做 live；真实 `--acp` 进程存活 1s 后由 `cancel_pid` 终止 |
| WorkBuddy AI 国际版（CLI 2.181.0） | 同上 | unknown | unknown | supported | unknown | unknown | 同上（独立 home/入口） |
| ZCode（0.18.4） | 非 live：真实 `app-server --stdio` 的 `session/list` + `session/lifecycle/getState` + 取消进程 | unknown | unknown | supported | supported | unknown | 真实返回 1 个会话、`getState=unloaded`，app-server 进程被取消；`-p` 缺模型选择；`session/create` 仍需客户端应答反向请求 `session/requestRuntimePreferences` |
| 千问桌面 | 非 live：`transport=none` | unsupported | unsupported | unsupported | unsupported | unsupported | 无公开非 UI 控制入口 |
| 豆包桌面 | 同上 | unsupported | unsupported | unsupported | unsupported | unsupported | 无公开非 UI 控制入口 |
| TRAE CN | 同上 | unsupported | unsupported | unsupported | unsupported | unsupported | 无公开非 UI 控制入口 |

### 方案 C 结论与下一步

- 目前只有 **cancel**（WorkBuddy 双版 + ZCode）与 **read_status**（ZCode，真实 app-server 只读响应）有非 live 真实证据；`start/resume/send_message` 仍为 `unknown`。v1.6 起 `takeover apply/sweep` 只在**用户另行批准 `takeover.continue`** 且目标 Agent 的 `session_control.send_message=supported`（或具备 `wake` 能力 + `wake_command`）时才会派发；否则登记 `manual` 或记 `blocked + manual_bridge`，不伪造自动接续成功（DEC-046）。
- 要推进 `start/resume/send_message` 的 `supported` 判定，需要在用户明确授权下执行 `--live` 最小调用（可能消耗宿主额度）：WorkBuddy 双版需先一次性 `codebuddy login`；ZCode 需补齐 `session/create` 的反向请求应答或先选模型，并验证 `session/send` / `session/resume`。2026-12-22 本机 live verify 实测：WorkBuddy 国内版/国际版均因未登录返回 `auth_required`（`Authentication required. Please use /login command to sign in...`）；ZCode 返回 `model_not_selected`，真实会话 `sess_f7ed6659-88b5-4613-a191-292ef7027384`（workspace `毕设论文`，模型 GLM-5.4，provider `account:bigmodel-start-plan`）最后一次 turn 错误为「Start Plan 余额不足，请切换模型或订阅 Coding Plan。」；三者 `cancel=supported`，ZCode `read_status=supported`，`start/resume/send_message` 保持 `unknown`。
- ZCode 真实用量：`acc usage sync --agent zcode` 已通过 app-server `session/usage` 只读同步 1 个真实会话，`totalTokens=2142335`（`confidence=reported`，`cost=null` 保持 unknown）；`session/usage` 同时提供 `modelRequestCount/modelErrorCount`，已写入 `host_usage.evidence`。

## v1.18 官方独立 CLI 控制通道（2026-12-23，合成 fixture 验证）

目标：把“首批 6 个 Agent 没有非 UI 入口”的旧结论修正为“桌面内置入口没有；官方独立 CLI 是更稳定的控制面”。`acc control matrix|verify|plan|send` 现在先找官方独立 CLI，再回退桌面内置脚本；发现顺序：`--cli` 显式路径 → `ACC_<AGENT>_CLI` 环境变量 → `PATH` → npm/用户级 bin 常见位置（Windows 含 `%APPDATA%\\npm`）。

| Agent | 官方独立入口 | ACC 组装的 headless 调用 | 门禁 / 边界 |
| --- | --- | --- | --- |
| 千问 / Qwen Code | `qwen` / `qwen-code` | `qwen -p <prompt> --output-format json [--resume <id>] [--continue] [--approval-mode <mode>]` | 需完成 Qwen Code 登录与模型配置；未安装时回退 `transport=none` / unsupported |
| 豆包 | `doubao` | `doubao -p <prompt> [--resume <id>] [-C <dir>] [--permission-mode <mode>]` | 需完成 doubao CLI 登录；官方非交互 `-p` 未提供 JSON 事件流，ACC 只按退出码 + stdout 解析，不假设结构化状态；未安装时回退 none / unsupported |
| TRAE CN | `traecli` / `trae-cli` | `traecli exec --json --sandbox workspace-write [--resume=<id>] [-C <dir>] [--permission-mode <mode>] <prompt>` | 需单独安装并登录；个人版/企业旗舰版权限需实测，门禁分类含 `entitlement_required`；未安装时回退 none / unsupported |
| ZCode | 独立 `zcode` 优先，桌面内置 `zcode.cjs` 回退 | `zcode -p <prompt> --json [--resume <id>] [--cwd <dir>] [--surface terminal]`；app-server/usage 同步仍走 `app-server --stdio` | 独立 CLI 需先选模型；`--prompt` 省略 `--mode` 时默认 yolo，脚本调用应显式传 `--mode`；桌面内置脚本路径保持原 v1.2/v1.5 行为 |

- `plan/send` 新增 `--cli <path>`；独立 CLI 渠道会把 `entry_kind=external-cli`、`executable` 写入矩阵/证据，桌面内置脚本为 `entry_kind=bundled-script`。
- `verify`：非 live 只做 version/help 探测；`--live` 仍只在真实成功且解析到会话 ID 时声明 `start/resume/send_message/read_status=supported`。独立 CLI 没有可用的非模型长驻探测参数时，`cancel` 保持 `unknown`，不借用旧 ACP 结论。
- `_find_session_id` 现在同时扫描 stdout 中的 JSONL 事件和最终结果，覆盖 TRAE `exec --json`、Qwen 会话字段等；`acc continue` 的 control 模式兼容独立可执行文件入口。
- 测试：`prototype/test_acc_v18_external_cli.py` 14 例通过（发现/回退、四类 argv、JSONL 会话 ID、登录/权益门禁、live verify、`--cli` 矩阵）；相关回归 48 例通过。
- 真实本机（Sora）当前未安装 `qwen` / `doubao` / `traecli`，矩阵仍显示 workbuddy/workbuddy-ai/zcode 内置脚本可发现，qianwen/doubao/trae 为 none/unsupported；实机 live 证据需安装并登录对应 CLI 后再补。

## v1.19 控制面可靠性层（2026-12-23，合成 fixture 验证）

在 v1.18 的“官方独立 CLI 优先”之上，补三类可核验控制面对象；它们不改变已有 adapter 能力声明，只改变调用前后的授权/排队/交接方式：

| 能力 | 入口 | 存储 | 关键语义 |
| --- | --- | --- | --- |
| 作用域授权 | `acc grant add/list/show/check/revoke`；`approval request --auto-grant`；`control send --auto-grant` | `consent_grants`（`GR-n`） | agent(+`*`) × action(fnmatch) × workspace × allow/deny paths × max_runs × max_spend_usd × expires_at；`check --consume` 单 UPDATE 原子扣减；命中审批写 `proof_type=scoped_grant`，未命中回退 pending |
| 持久任务队列 | `acc job submit/list/show/claim/ack/heartbeat/retry/cancel/run`；`control send --enqueue --idempotency-key` | `jobs`（`JOB-n`） | 唯一幂等 key；`claim` 以 `BEGIN IMMEDIATE` 领取 queued 或 lease 过期项；attempts 达上限标 failed(`lease_expired`)；ack 校验 lease_owner；`job run` 执行 `control.send` |
| 脱敏 checkpoint | `acc checkpoint build/show` | `.acc/CHECKPOINT.md` / `.acc/checkpoint.json` | 零 LLM；硬字符上限（默认 800）；下一步/已决策/进行中/禁止回滚/压力/阻塞；Bearer、`sk-*`、GitHub token、`token=/api_key=` 脱敏；近 24h 用量未知保持 null |

- 设计来源：coding-fleet（回执/幂等/decision gate）、AgenticHub（consent gate + audit）、hcp（会话尾 checkpoint + 压力/脱敏）、Concord（工作项决策随行）、acpx/harnessmux（lease/owner 与事件模型）。均为机制借鉴、独立实现，不复制源码。
- 边界：`grant` 是个人工具的约束层，不替代高风险审批的 user 身份校验；`job run` 目前只内置 `control.send`，其他 kind 显式 failed 交由外部 worker；checkpoint 只读取本地可见证据，不读取外部云端会话。
- 验证：`prototype/test_acc_v19_control_plane.py` 8 例通过；`test_acc_control`、`test_acc_v15_control_verify`、`test_acc_v16_continue`、`test_acc_v17_agent_dispatch`、`test_acc_v18_external_cli`、`test_acc_v15_handoff_semantics`、`test_acc_handoff_snapshot` 合计 66 例通过。

## v1.20 工作项认领与乐观锁（2026-12-23，合成 fixture 验证）

在 v1.19 控制面可靠性之上补协调层占位与并发保护，不改变 adapter 能力声明：

| 能力 | 入口 | 存储 | 关键语义 |
| --- | --- | --- | --- |
| 工作项认领 | `acc work claim/release/claims/show` | `work_claims`（`C-n`） | 认领带租约（默认 60 分钟）；同工作项部分唯一索引只允许一个 active claim；同 Agent 重复认领续租；租约过期惰性回收；释放/过期保留历史行 |
| 乐观锁 | `work accept/reject`、`attempt start`、`work claim/release` 的 `--expected-version` | `work_items.version` | 版本不匹配直接拒绝并提示重新读取；claim/release/状态流转/观察/接管/连续性联动统一递增 version |

- 设计来源：Concord 的 claim / overlap / expected_version 思路，按 ACC 现有 SQLite + CLI 结构独立实现；未复制源码，也未搬入 transfer_work 等跨 harness 协议。
- 边界：claim 目前是协调占位而非权限门禁；`attempt start` 不强制要求先 claim，保持旧调用兼容；未新增独立 ownership history 表，历史由 `work_claims` 的 released/expired 行承载。
- 验证：`prototype/test_acc_v20_claims.py` 9 例通过；`test_acc_v19_control_plane`、`test_acc_control`、`test_acc_v15_control_verify`、`test_acc_v16_continue`、`test_acc_v17_agent_dispatch`、`test_acc_v18_external_cli`、`test_acc_v15_handoff_semantics`、`test_acc_handoff_snapshot` 合计 75 例通过。

## v1.21 ACP 客户端通道（2026-12-24，真实调用验证）

v1.2/v1.18 的 control 层只会跑一次性 `-p`，拿不到工具循环，实战里改不了文件、跑不了命令。v1.21 补的是“协议层”，把外部 Agent 的执行能力接进 ACC，同时保留 ACC 不产出代码的边界。

| 能力 | 入口 | 存储 | 关键语义 |
| --- | --- | --- | --- |
| ACP 握手 | `acc control acp --agent X --prompt P [--cwd D]` | `events`（`control.acp_turn_*`） | initialize → session/new → session/prompt；拿 sessionId、stopReason、事件流 |
| 权限应答 | `--allow read,search,edit,execute` | 同上（payload.permissions） | `session/request_permission` 由 ACC 按工具类别白名单应答；默认只读；`terminal/create` 二次校验 execute |
| 终端托管 | ACP `terminal/*` | 同上（payload.tools） | create/wait_for_exit/output/kill/release；输出截断 30k；Windows 下由 Agent 侧决定 PowerShell 还是 bash |
| 文件读写 | ACP `fs/read_text_file` / `fs/write_text_file` | 工作目录内 | 相对路径按会话 cwd 解析，自动建父目录 |
| 会话恢复 | `--resume-session <acp sessionId>` | — | 走 `session/load`，能力仍标 unknown 待端到端验证 |

- Agent 侧规格变更：`workbuddy-ai` 从“内置 codebuddy 脚本”改为优先外部 `workbuddy` CLI（`--site workbuddy-ai`），撤掉外部路径上的 `CODEBUDDY_*` 环境变量；`plan_command` 优先用 `channel["flags"]`，两种入口可各自有 argv 形状。
- 为什么不用桌面端：WorkBuddy AI 国际版 WBIPC 的 `http.fetch` 只允许 `content-type`/`accept`，官方对话头（`X-Product: SaaS`、`X-IDE-Type`、`X-Private-Data`、`X-Agent-Intent` 等）由 `VlmProxy` 注入，第三方通道一律 `400 / code 11128`。因此改走浏览器 OAuth + 直连 `www.workbuddy.ai` 的社区 `workbuddy-cli`（无需安装国际版桌面 App）。
- 边界：只支持文本 prompt；权限是类别白名单，未接 `consent_grants` 作用域；`jobs` 未内置 `control.acp` kind；ACP 客户端方法只实现 fs + terminal，未实现 `session/list` 等扩展。
- 验证：`prototype/test_acc_v21_acp.py` 8 例；与 `test_acc_v18_external_cli`、`test_acc_v15_control_verify` 合计 30 例通过。真实调用两轮：只读轮 2.1s（`read_file` 一次，回 `workbuddy-ai-direct-ok`）；写入+执行轮 2.8s（`write_file` 写 `fizzbuzz.py` + `bash python fizzbuzz.py`，回贴 1–15 FizzBuzz 输出）。

## v1.22 ACP 授权门禁与 control.acp 任务队列（2026-12-25，真实调用验证）

v1.21 让 ACC 能通过 ACP 驱动外部 Agent，但“谁能跑、在哪个目录跑、跑几次”没接进 ACC 的授权体系，长任务也不能排队。v1.22 把这两块补齐：

| 能力 | 入口 | 存储 | 关键语义 |
| --- | --- | --- | --- |
| 执行授权门禁 | `acc control acp --agent X --prompt P --cwd D` | `consent_grants`（action `control.acp`） | 默认必须命中 active 授权（agent + 工作区 + 次数/过期）才 spawn Agent；未命中 `grant_denied` 且 0ms 返回；命中扣减一次；`--dry-run` 只预览不扣减；`--no-grant` 显式绕过（仅调试） |
| 路径边界 | 同一授权上的 `--allow-path` / `--deny-path` | 每次运行的 `permissions` / `scope_denials` | 授权匹配是工作区级（`enforce_paths=False`），路径边界由 ACP 客户端在每次工具调用上校验：`session/request_permission` 读 `toolCall.rawInput.path`，`fs/read_text_file` / `fs/write_text_file`、`terminal/create` 客户端侧二次校验；deny 优先，allow 非空时必须落在其内 |
| 任务队列 | `acc control acp --enqueue [--idempotency-key]` → `acc job run [ID]` | `jobs`（kind `control.acp`） | 与 `control.send` 同一套 lease/attempts/retry 状态机；执行前按 `timeout+120s` 续租；失败可 `acc job retry` |
| 审计 | `events`：`control.acp_turn_completed` / `failed` | payload | 新增 `grant_id`、`grant_bypassed`、`scope`、`scope_denials` |

- 授权示例：`acc grant add --agent workbuddy-ai --action control.acp --workspace "E:\tmp\acc-acp-demo" --allow-path "E:\tmp\acc-acp-demo\allowed" --deny-path "E:\tmp\acc-acp-demo\secret" --max-runs 4 --expires-in 60`。
- 两层约束同时生效：授权管“谁/在哪/几次/到何时”，`--allow` 管“这轮能做哪些类别（read/search/edit/execute…）”。
- 边界：`execute` 的 rawInput 只有 command，只能校验 `terminal/create` 的 cwd，命令内部越界读写拦不住——需要更强隔离时不要给 `execute`；`max_spend_usd` 不适用（ACP 轮次无已知成本）；路径受限时拿不到路径的 `edit` 按 `path_required` 拒绝。
- 验证：`prototype/test_acc_v22_acp_grant_jobs.py` 18 例；`control/v15/v18/v19/v20/v21/v22` 合计 82 例通过。真实调用（workbuddy-ai，GR-1）：无授权 `grant_denied` 0ms；授权内写 `allowed/hello.txt` 成功；写 `blocked/bad.txt` 被拒且未落盘；`--enqueue` → `JOB-1` → `job run` → processed。
