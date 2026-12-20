# ACC v0.8 Agent 两层能力（宿主驱动层 + 可选独立 API 层）

> 对应决策：DEC-029（修订 DEC-017“手动接 API 模型不列入路线图”的旧表述）。
> 一句话：**默认仍由豆包等宿主驱动 ACC（零 LLM、零 API Key）；需要时显式执行 `acc agent run`，ACC 自己调用 OpenAI 兼容 API，作为独立 Agent 在同一个内核和审计约束下运行。**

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
      └── 工具白名单（子进程调用同一份 acc.py CLI）
             ▼
        ACC 同一 SQLite 内核（agent_runs / model_calls / events 留痕）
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
```

参数：

- `--prompt`：必填；传 `-` 从标准输入读取。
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

## 4. 独立 Agent 的工具白名单（10 个）

独立层不直接访问数据库；Agent loop 把工具调用映射为 `acc.py` 子进程命令（与 MCP 壳相同的隔离方式）。白名单：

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

**禁止（不在工具 schema、也不在可执行表里）**：

- 审批决定：`acc_approval_decide`
- 工作项验收/退回：`acc_work_accept` / `acc_work_reject`
- 产物核验：`acc_artifact_verify`
- 桌面执行/排队：`acc_executor_act` / `acc_executor_serve`
- 唤醒与唤醒命令：`acc_wake` / `acc_agent_wake_config`
- 任意 shell、事件全量导出、MCP 工具管理、直接数据库语句

防御不只靠提示词：即使模型在 `tool_calls` 中请求白名单外工具，运行时也会拒绝并写 `agent.tool_denied` 事件，返回错误给模型，不执行。`acc_attempt_progress` / `acc_attempt_artifact` 还额外校验目标 Attempt 的 `agent_id` 必须等于当前独立 Agent，再交由内核 `fence` 校验；试图改其他 Agent 的 Attempt 会记 `agent.tool_denied`（`reason=attempt_not_owned`）。

## 5. 审计与成本

新增 SQLite 表：

- `agent_runs`：`id(RUN-n)`、`ts`、`agent_id`、`work_id`、`layer=standalone_api`、`provider`、`model`、脱敏 `base_url`、`api_key_env`（只存变量名）、`status=running|completed|failed|max_steps`、`steps`（模型轮数）、`tool_calls`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`final_text`、`error`、`started_at`、`ended_at`。
- `model_calls`：`id`、`run_id`、`ts`、`provider`、`model`、脱敏 `base_url`、`purpose=chat.completions`、`status=ok|http_error|network_error|invalid_response`、`http_status`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`latency_ms`、脱敏 `error`。
- 事件：`agent.registered`、`agent.run.started`、`agent.tool_called`（工具名、ok、参数摘要）、`agent.tool_denied`（工具名、原因）、`agent.run.completed`、`agent.run.failed`。

**API Key 永不进入** `agent_runs`、`model_calls`、`events`、stdout/stderr。

`acc metrics report [--format json]` 从 `model_calls` 动态统计：

- `model_calls_total`：`model_calls` 行数（空库为 0）
- `token_usage_total`：`SUM(total_tokens)`（空库为 0）
- `standalone_runs`：按状态汇总独立 API 运行次数、steps、tool_calls、tokens
- `model_policy_note` 明确“宿主驱动层默认不调用模型；仅显式 `acc agent run` 会计入 `model_calls`”。

## 6. 诚实边界（v0.8）

- **真实（本机可复现）**：`acc agent layers`、`acc agent run`、工具白名单子进程调用、SQLite 审计/计量、`metrics report` 动态统计；测试用标准库 `ThreadingHTTPServer` 起**本机假 OpenAI 兼容服务**完成 tool-call 循环、token 汇总、HTTP 401 失败脱敏、`max_steps` 与白名单拒绝验证。
- **未验证**：未使用真实外部 API Key 对 OpenAI/其他兼容服务商做联调；不同厂商对 `tools`/`tool_calls`/`tool_choice`、流式、计费字段的兼容差异未逐一验证；未验证网关代理/企业 TLS 代理场景。
- **不声称**：独立 API 层不会自动把任务拆成多工作项，不会自动批准审批/验收/核验产物/执行桌面动作；`acc-standalone` 是 ACC 内部登记的独立 Agent，不是原生商业 Agent（WorkBuddy/Claude Code 等）；宿主驱动层仍是默认、零模型调用的主路径。

## 7. 回归测试

```bash
python3 prototype/test_acc.py                 # 全量（v0.2–v0.8）
python3 prototype/test_acc.py TestAgentLayers -v
```

`TestAgentLayers` 8 个用例覆盖：两层状态与 key 不打印、HTTP 拒绝与 URL 校验、tool-call 循环与 token/审计/脱敏、高权限工具拒绝、只创建 pending 审批 + 进度/产物登记、Attempt 归属拒绝、缺配置零模型调用、HTTP 401 脱敏失败、`max_steps`。Sora 与云主机 vm 全量均为 33 tests OK / 1 skip（skip 分别为需 openssl 的 v0.6 用例与仅 Windows 的桌面截图用例），详见 `trials/v08-agent-layers-2026-12-21/REPORT.md`。