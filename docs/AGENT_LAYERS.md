# ACC v0.8 Agent 两层能力（宿主驱动层 + 可选独立 API 层）

> 对应决策：DEC-029（修订 DEC-017“手动接 API 模型不列入路线图”的旧表述）。
> 一句话：**默认仍由豆包等宿主驱动 ACC（零 LLM、零 API Key）；需要时显式执行 `acc agent run`，ACC 自己调用 OpenAI 兼容 API，作为独立 Agent 在同一个内核和审计约束下运行。**
> v1.10 补充：独立层新增受限工作区通用工具 `fs_list` / `fs_read`（只读）、`fs_write` 与 `shell_run`（副作用/高风险，需 pending 审批 + `--resume` 继续），全部限定在 `--workspace` 目录内。

## 1. 两层结构

```
层 1：宿主驱动层 hosted（默认，常开可用）
  豆包 / 其他宿主 Agent
      │  Skill (prototype/SKILL.md) / MCP (acc_mcp.py) / CLI (acc.py)
      ▼
  ACC 确定性协调内核（SQLite · 审批 · fence · 交接 · 验收 · 审计）
      └─ 不调用模型 API；模型成本归宿主；不需要 API Key

层 2：独立 API Agent 层 standalone_api（显式启用，opt-in）
  acc agent run --prompt "..."
      │  最小 Agent loop（acc_agent_runtime.py，标准库 urllib，无第三方依赖）
      ├── OpenAI 兼容 /chat/completions（仅 HTTPS；本机回环允许 HTTP）
      └── 工具白名单（协调工具经 acc.py CLI；v1.10 通用工具在受限工作区内直接执行/审批后执行）
             ▼
        ACC 同一 SQLite 内核（agent_runs / model_calls / events / approvals 留痕）
```

两层不是两套系统：共享同一 CLI 内核、同一数据库和同一套审批/fence/验收/审计语义。区别只是“谁驱动模型调用”。

## 2. 查看两层状态

```bash
# 默认：不读取/不显示任何 key 值，只显示布尔 presence
acc agent layers
acc agent layers --format json
acc agent layers --api-key-env MY_CUSTOM_KEY_ENV --model my-model --base-url https://gateway.example.com/v1
```

输出要点（`--format json`）：

- `layers.hosted`：`status=available`、`default=true`、`api_key_required=false`、入口列表、模型成本归宿主。
- `layers.standalone_api`：`status=configured|unconfigured`、`default=false`、`provider=openai-compatible`、脱敏 `base_url`、`model`、`api_key_env`、`api_key_present`、`missing[]`、`tool_whitelist[]`、`forbidden[]`、`audit`、`recent_runs[]`。
- 任何情况下都不输出 API Key 值；`--base-url`/环境变量中的内嵌凭据、查询参数、片段会被拒绝进入就绪状态。

`acc adapter matrix` 也会带 `agent_layers` 摘要（版本 0.8）。

## 3. 配置与运行独立 API 层

环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ACC_API_BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容 API 基地址；自动补全 `/chat/completions`（已以该后缀结尾则不重复追加） |
| `ACC_API_KEY` | 无 | API Key；**仅从环境变量读取**，不落库、不打印、不入事件 |
| `ACC_API_MODEL` | 无 | 模型名（必填，或 `--model` 覆盖） |
| `ACC_API_KEY` 的替代 | — | `--api-key-env` 指定其他环境变量名；不提供明文 `--api-key` 参数，避免进入 shell history |

```bash
export ACC_API_KEY="..."                  # 仅当前进程环境；不要写进仓库/脚本
export ACC_API_MODEL="gpt-4o-mini"       # 示例：按你的网关/服务商实际模型名填写
export ACC_API_BASE_URL="https://api.openai.com/v1"

acc agent run --prompt "查看 W-1 当前状态，必要时发起审批请求" --work W-1
acc agent run --prompt - --format json < prompt.txt
acc agent run --prompt "..." --agent my-standalone --max-steps 8 --timeout 60
acc agent run --prompt "读取 README 并总结" --workspace D:\work\demo
acc agent run --resume RUN-1                    # 用户批准 pending 审批后继续等待审批的运行
```

参数：

- `--prompt`：初始运行必填；传 `-` 从标准输入读取；`--resume` 时不要再传。
- `--resume RUN-id`：继续一个 `status=waiting_approval` 的运行（加载持久化 transcript；累计 steps/tokens 写回同一 RUN；工作区必须与原运行一致；若累计 steps 已达 `--max-steps` 可传更大的值）。
- `--workspace PATH`：受限工作区根目录；省略时取 `ACC_AGENT_WORKSPACE`，再否则当前目录。`fs_*` 与 `shell_run` 的路径/cwd 都不能越出该目录（解析 symlink 后校验）。
- `--agent`：独立 Agent ID，默认 `acc-standalone`；不存在时自动登记（`managed_by=acc`、`formats=api`、`role=executor`、`capabilities=unknown`，记 `agent.registered`）。
- `--work`：可选工作项上下文（只写入审计/事件和提示词，不自动改工作项状态）。
- `--model` / `--base-url` / `--api-key-env`：覆盖环境变量配置。
- `--max-steps`：模型调用轮数上限，默认 6，范围 1–20；达到上限仍未得到最终回复则 `status=max_steps`、退出码非 0。
- `--timeout`：单次 HTTP 超时秒数，默认 60，范围 1–600。
- `--format text|json`：`json` 输出结构化 `run_id/status/steps/model_calls/tool_calls/tokens/final/error`；失败时 stdout 给 JSON、stderr 给错误、退出码非 0。

### 未配置时会发生什么

未设置 API Key 或模型时，`acc agent run` 直接以非 0 退出并说明缺少项；**不发起网络请求，不写 `agent_runs`/`model_calls`**。宿主驱动层（Skill/MCP/CLI）完全不受影响。

### 安全校验

- 只允许 `https://` 基地址；`http://` 仅允许 `127.0.0.1` / `localhost` / `::1`（本机测试/本地网关）。
- 拒绝 URL 内嵌 `user:pass@`、查询参数 `?` 与片段 `#`。
- API Key 只从环境变量读取；错误文本、HTTP 响应片段与数据库记录前均做脱敏（替换 key 值及 `sk-*` 模式）。
- 工具输出超过 12000 字符截断，避免撑爆上下文。

## 4. 独立 Agent 的工具白名单（14 个）

独立层不直接访问数据库；协调工具通过 `acc.py` CLI 子进程执行，通用工具（v1.10）由运行时在受限工作区内直接处理。白名单：

| 工具 | 映射命令 | 语义 |
|---|---|---|
| `acc_status` | `acc status [--work W]` | 总览或工作项状态（只读） |
| `acc_resume` | `acc resume --work W --format json` | 接手精简入口（只读） |
| `acc_work_list` | `acc work list` | 工作项列表（只读） |
| `acc_agent_list` | `acc agent list` | Agent/能力/配额/节点（只读） |
| `acc_approval_list` | `acc approval list [--work W] [--status S]` | 审批列表（只读） |
| `acc_handoff_show` | `acc handoff show --id H --format json` | 交接包详情（只读） |
| `acc_work_create` | `acc work create --title --goal --acceptance --reviewer` | 登记工作项（不拆解） |
| `acc_approval_request` | `acc approval request --requested-by <当前独立 Agent> ...` | **只创建 pending 审批请求**，不决定 |
| `acc_attempt_progress` | `acc attempt progress --attempt --fence ...` | 记录归属当前独立 Agent 的 Attempt 进度（自述；fence 必填） |
| `acc_attempt_artifact` | `acc attempt artifact --attempt --fence ...` | 登记归属当前独立 Agent 的 Attempt 产物（仅 `registered`，不代表已核验） |
| `fs_list`（v1.10） | 运行时直接执行 | 列出受限工作区内目录（只读，最多 200 项；校验真实路径不越界） |
| `fs_read`（v1.10） | 运行时直接执行 | 按行读取工作区内文本文件（只读，最多 512KB / 1000 行；拒绝二进制与越界路径） |
| `fs_write`（v1.10） | 审批后运行时执行 | 创建/覆盖工作区内文本文件；先创建 pending 审批，用户批准并消费后执行，内容 SHA256/字节数/预览绑定在审批 payload 与指纹中 |
| `shell_run`（v1.10） | 审批后运行时执行 | 在工作区 cwd 内以 `shell=False` 运行白名单命令（`python/python3/py/pytest/node/npm/pnpm/npx/git`，可用 `ACC_AGENT_ALLOWED_COMMANDS` 覆盖）；`argv` 绑定审批，risk=high 仅用户可批；子进程环境剔除 API Key/Token/Secret/Password 等变量 |

**禁止（不在工具 schema、也不在可执行表里）**：

- 审批决定：`acc_approval_decide`
- 工作项验收/退回：`acc_work_accept` / `acc_work_reject`
- 产物核验：`acc_artifact_verify`
- 桌面执行/排队：`acc_executor_act` / `acc_executor_serve`
- 唤醒与唤醒命令：`acc_wake` / `acc_agent_wake_config`
- 任意未在白名单内的命令、带路径/盘符的命令名、绕过审批的写操作、事件全量导出、MCP 工具管理、直接数据库语句

### 通用工具的审批与恢复流程（v1.10）

1. 模型调用 `fs_write` 或 `shell_run`：运行时先校验参数与工作区边界（越界/非白名单命令立即返回 `ERROR`，不创建审批）；校验通过后查找同 Agent、同 action、同 work、同 scope/risk、payload 完全一致且未消费的审批：
   - 已有 `approved`：条件更新 `consumed_at/consumed_by=RUN-id` 一次性消费（写 `approval.consumed` 事件），立即执行；
   - 已有 `pending`：复用，不重复创建；
   - 没有：创建 pending 审批（`agent.fs.write` risk=medium / `agent.shell.run` risk=high，24 小时过期），写 `approval.requested` 事件。
   - 已有 `rejected` 的相同动作：返回拒绝错误并记 `agent.tool_denied(reason=approval_rejected)`，不重复骚扰审批。
2. 需要等待审批时，运行以 `status=waiting_approval` 暂停；`--format json` 输出 `waiting_approvals[]`（审批号/动作/风险/指纹/摘要/payload）与 `resume` 命令；`agent_runs.transcript` 保存消息记录。
3. 用户在聊天里确认后走既有审批流程：`acc approval ask --id AP-x` → 用户回复「批准」→ `acc approval reply --id AP-x --reply "批准" --fingerprint <fp>`（或 `acc approval decide`）；批准仍是一次性的。
4. 再执行 `acc agent run --resume RUN-1`：加载 transcript 继续对话；模型重试相同工具调用时匹配到已批准审批并消费执行；不同参数会再创建新的 pending 审批。

防御不只靠提示词：即使模型在 `tool_calls` 中请求白名单外工具，运行时也会拒绝并写 `agent.tool_denied` 事件，返回错误给模型，不执行。`acc_attempt_progress` / `acc_attempt_artifact` 还额外校验目标 Attempt 的 `agent_id` 必须等于当前独立 Agent，再交由内核 `fence` 校验；试图改其他 Agent 的 Attempt 会记 `agent.tool_denied`（`reason=attempt_not_owned`）。

## 5. 审计与成本

新增 SQLite 表：

- `agent_runs`：`id(RUN-n)`、`ts`、`agent_id`、`work_id`、`layer=standalone_api`、`provider`、`model`、脱敏 `base_url`、`api_key_env`（只存变量名）、`status=running|completed|failed|max_steps|waiting_approval`、`steps`（累计模型轮数）、`tool_calls`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`final_text`、`error`、`started_at`、`ended_at`、`workspace`（v1.10 工作区根目录）、`transcript`（v1.10 对话/工具消息 JSON，供 `--resume` 恢复；本地 SQLite 存储，不存 API Key）。
- `model_calls`：`id`、`run_id`、`ts`、`provider`、`model`、脱敏 `base_url`、`purpose=chat.completions`、`status=ok|http_error|network_error|invalid_response`、`http_status`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`latency_ms`、脱敏 `error`。
- 事件：`agent.registered`、`agent.run.started`、`agent.run.resumed`、`agent.tool_called`（工具名、ok、参数摘要、审批号/待批号）、`agent.tool_denied`（工具名、原因）、`agent.run.waiting_approval`、`agent.run.completed`、`agent.run.failed`；通用工具审批复用 `approval.requested` / `approval.approved` / `approval.consumed` / `approval.expired`。

**API Key 永不进入** `agent_runs`、`model_calls`、`events`、stdout/stderr。

`acc metrics report [--format json]` 从 `model_calls` 动态统计：

- `model_calls_total`：`model_calls` 行数（空库为 0）
- `token_usage_total`：`SUM(total_tokens)`（空库为 0）
- `standalone_runs`：按状态汇总独立 API 运行次数、steps、tool_calls、tokens
- `model_policy_note` 明确“宿主驱动层默认不调用模型；仅显式 `acc agent run` 会计入 `model_calls`”。

## 6. 诚实边界（v1.10）

- **真实（本机可复现）**：`acc agent layers`、`acc agent run`（含 `--resume`）、14 个工具白名单、工作区路径边界（`..`/绝对路径/symlink 解析后校验）、`fs_write` 与 `shell_run` 的 pending 审批→批准→一次性消费→`--resume` 继续、`shell_run` 命令名白名单与子进程敏感环境变量剔除、SQLite 审计/计量/transcript、`metrics report` 动态统计；测试用标准库 `ThreadingHTTPServer` 起**本机假 OpenAI 兼容服务**完成 tool-call 循环、token 汇总、HTTP 401 失败脱敏、`max_steps` 与白名单拒绝验证。
- **未验证 / 限制**：未使用真实外部 API Key 对 OpenAI/其他兼容服务商做联调；不同厂商对 `tools`/`tool_calls`/`tool_choice`、流式、计费字段的兼容差异未逐一验证；未验证网关代理/企业 TLS 代理场景。`fs_*` 的边界是受限工作区，但 `shell_run` 是经用户逐次批准的白名单命令，以当前操作系统用户权限运行、不是 OS 级沙箱（`python`/`git` 等仍可能访问工作区外文件，批准前必须核对 argv）；子进程环境剔除了敏感变量，但命令仍可能读取本机其它文件，不能把批准当作无害背书。
- **不声称**：独立 API 层不会自动把任务拆成多工作项，不会自动批准审批/验收/核验产物/执行桌面动作；审批等待是“暂停 + `--resume`”，不是后台自动唤醒；`acc-standalone` 是 ACC 内部登记的独立 Agent，不是原生商业 Agent（WorkBuddy/Claude Code 等）；宿主驱动层仍是默认、零模型调用的主路径。

## 7. 回归测试

```bash
python3 prototype/test_acc.py                 # 全量（v0.2–v1.10）
python3 prototype/test_acc.py TestAgentLayers -v
```

`TestAgentLayers` 11 个用例覆盖：两层状态与 key 不打印、HTTP 拒绝与 URL 校验、tool-call 循环与 token/审计/脱敏、高权限工具拒绝、只创建 pending 审批 + 进度/产物登记、Attempt 归属拒绝、缺配置零模型调用、HTTP 401 脱敏失败、`max_steps`、v1.10 只读通用工具与工作区越界拒绝、`fs_write` 审批→批准→`--resume`→一次性消费→新审批、`shell_run` 非白名单拒绝/审批/环境变量剔除（原 v0.8 为 8 个，v1.10 新增 3 个）。