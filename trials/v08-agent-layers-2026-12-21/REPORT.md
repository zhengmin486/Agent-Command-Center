# ACC v0.8 Agent 两层能力实测与交付报告

日期：2026-12-21（Asia/Shanghai）
对应决策：`docs/DECISIONS.md` DEC-029；设计说明：`docs/AGENT_LAYERS.md`
仓库：`https://github.com/<owner>/Agent-Command-Center`（main）

## 1. 需求与产物

用户要求把 ACC 的 Agent 能力分成两层：

1. **宿主驱动层（hosted，默认）**：像现在这样由豆包作为宿主，通过 Skill / MCP / CLI 驱动 ACC；ACC 保持确定性协调内核，零 LLM、零 API Key，模型成本归宿主。
2. **独立 API Agent 层（standalone_api，显式启用）**：必要时接入 API，ACC 自己运行最小 Agent loop，作为独立 Agent 使用，不需要其他宿主。

v0.8 新增/修改：

- `prototype/acc_agent_runtime.py`：两层状态 `build_layers`、配置解析、OpenAI 兼容 `/chat/completions` 调用、10 工具窄白名单（子进程复用 `acc.py` CLI）、Attempt 归属与 fence 校验、API Key 脱敏、`agent_runs`/`model_calls` 审计。
- `prototype/acc.py`：`agent layers`、`agent run`；`agent add --managed-by acc`；新增 `agent_runs`、`model_calls` 表；版本与帮助升级 v0.8。
- `prototype/acc_continuity.py`：`adapter matrix` 增加 `agent_layers` 摘要、版本 0.8；`continuity report`/`metrics report` 版本 0.8，`metrics report` 动态统计 `model_calls_total`/`token_usage_total` 与 `standalone_runs`。
- `prototype/acc_core.py` / `prototype/acc_node_agent.py`：版本信息同步 v0.8（复用 v0.7 常开部署与流量计数，无协议变更）。
- `prototype/test_acc.py`：新增 `TestAgentLayers` 8 个用例；`TestContinuity` 版本断言更新 0.8。
- 文档：新增 `docs/AGENT_LAYERS.md`、DEC-029；更新 `README.md`、`prototype/README.md`、`prototype/SKILL.md`、`docs/ROADMAP.md`、`docs/ADAPTER_MATRIX.md`、`deploy/README.md`。

## 2. 两层能力冒烟（Sora，空临时 DB）

命令：`ACC_DB=<临时库> python prototype/acc.py agent layers`（未设置任何 `ACC_API_*` 环境变量）。

结果摘要：

```
ACC v0.8 Agent 两层能力
[1] 宿主驱动层（默认）：available（default=True）
    驱动方：豆包等宿主 Agent 通过 Skill / MCP / CLI 调用 ACC
    入口：Skill (prototype/SKILL.md) / MCP (prototype/acc_mcp.py) / CLI (prototype/acc.py)
    模型成本：宿主 Agent；API Key 不需要
[2] 独立 API Agent 层（显式启用）：unconfigured（default=False）
    驱动方：ACC 内置最小 Agent loop 直接调用用户配置的 OpenAI 兼容 API
    入口：acc agent run --prompt ...
    配置：provider=openai-compatible base_url=https://api.openai.com/v1 model=- api_key_env=ACC_API_KEY key_present=no
    未就绪：未设置 API Key（环境变量 ACC_API_KEY）；未设置模型（--model 或环境变量 ACC_API_MODEL）
    工具白名单（10）：acc_status, acc_resume, acc_work_list, acc_agent_list, acc_approval_list,
      acc_handoff_show, acc_work_create, acc_approval_request, acc_attempt_progress, acc_attempt_artifact
    禁止：acc_approval_decide, acc_work_accept, acc_work_reject, acc_artifact_verify, acc_executor_act,
      acc_wake, acc_agent_wake_config, shell/任意命令
    审计：agent_runs, model_calls, events（不保存 API Key）
```

`adapter matrix --format json` 同步输出 `version=0.8`、`agent_layers.layers.hosted.status=available`、`standalone_api.status=unconfigured`（完整 JSON 见同目录 `matrix-smoke.json`）。

## 3. 端到端验证：本机假 OpenAI 兼容服务

> **诚实标注**：以下端到端运行时验证使用的是标准库 `ThreadingHTTPServer` 启动的**本机假 OpenAI 兼容服务**（`127.0.0.1` 随机端口），用于验证 ACC 的 Agent loop、工具白名单、fence/归属、审计、计量与失败路径；**不是**对真实外部模型服务商的联调，没有使用任何真实 API Key，也没有调用公网模型 API。

`TestAgentLayers` 8 个用例全部通过（Sora `17.221s`；云主机 vm 全量中同样 8 个通过）：

1. `test_layers_default_and_configured_never_print_key`：默认层状态；配置后 `standalone_api=configured` 且输出不含 key 值；非本机 HTTP 被拒（缺 HTTPS 错误）；`agent_layers` 仅展示 present 布尔值与脱敏地址。
2. `test_standalone_agent_tool_loop_audit_tokens_and_redaction`：
   - 假服务第一轮返回 tool_call `acc_status({"work":"W-1"})`，第二轮返回最终文本；
   - `agent run --format json` 结果：`layer=standalone_api`、`status=completed`、`steps=2`、`model_calls=2`、`tool_calls[0].name=acc_status` 且 `ok=true`、`tokens={prompt:22, completion:11, total:33}`；
   - 第一次 HTTP 请求带 `Authorization: Bearer <key>`、`model=fake-model`、`tools` 仅含白名单且不含 `acc_approval_decide`/`acc_work_accept`/`acc_artifact_verify`/`acc_wake`/`executor_act`；第二次请求带回 tool 结果消息；
   - SQLite 核对：`agent_runs` 字段（status/steps/tool_calls/tokens/api_key_env/base_url/layer/ended_at）正确；`model_calls` 2 行均 `status=ok`、`http_status=200`、token 合计 33；事件含 `agent.registered`、`agent.run.started`、`agent.tool_called`、`agent.run.completed`；`acc-standalone` 自动登记为 `managed_by=acc`、`formats=api`；
   - 扫描全部 SQLite 表确认测试 key 未落库；stdout/stderr、`status` 输出也不含 key；`metrics report` 返回 `version=0.8`、`model_calls_total=2`、`token_usage_total=33`、`standalone_runs[0].status=completed`；`adapter matrix` 的 `agent_layers` 为 configured。
3. `test_standalone_agent_forbidden_tool_denied_even_if_model_asks`：模型请求 `acc_approval_decide` 与 `acc_work_accept`；运行时全部拒绝并记 `agent.tool_denied`；审批 AP-1 仍为 `pending`、`decided_by=NULL`，工作项未 done，`agent.tool_called` 计数为 0。
4. `test_standalone_agent_can_only_request_pending_approval_and_report_progress`：独立 Agent（已登记会话 S-1、Attempt A-1）依次调用 `acc_approval_request`（desktop.task，白名单策略 `desktop.screenshot`）、`acc_attempt_progress`（fence=1）、`acc_attempt_artifact`（fence=1）；全部成功；审批 AP-1 为 `pending`、`requested_by=acc-standalone`、`agent_id=acc-standalone`；产物仅 `registered`；事件含 `approval.requested`/`attempt.progress`/`artifact.added`，无 `approval.approved`。
5. `test_standalone_agent_cannot_touch_other_agents_attempt`：独立 Agent 尝试对属于 workbuddy-1 的 A-1 调 `acc_attempt_progress`/`acc_attempt_artifact`；均被拒（`denied=true`），事件原因均为 `attempt_not_owned`，无进度/产物写入。
6. `test_standalone_agent_missing_config_makes_zero_model_calls`：未配置 key/model 时 `agent run` 非 0 退出，提示缺少 `ACC_API_KEY` 等；`agent_runs`/`model_calls` 均为 0 行。
7. `test_standalone_agent_http_401_fails_and_redacts_key`：假服务返回 401 且在响应体中回显 key；`agent run` 失败、退出码非 0；stdout/stderr 不含 key；`agent_runs.status=failed`、error 含 401；`model_calls` 1 行 `http_error`/`http_status=401`/tokens=0；事件 `agent.run.failed=1`、`agent.run.completed=0`；全库扫描不含 key。
8. `test_standalone_agent_max_steps_is_enforced`：假服务持续返回工具调用；`--max-steps 2` 结果为 `status=max_steps`、`steps=2`、`model_calls=2`、`tool_calls=2`；`agent_runs`/`model_calls`/`agent.run.failed` 核对一致。

## 4. 全量回归结果（Sora 与云主机 vm）

| 环境 | 命令 | 结果 | 耗时 | 跳过说明 | 日志 |
|---|---|---|---|---|---|
| Sora（Windows 本机） | `python prototype/test_acc.py` | **33 tests OK / 1 skip** | 170.748s | 需系统 `openssl` 的 v0.6 mTLS 用例 | `sora-tests.log` |
| 云主机 vm（Linux） | 解压本次提交归档后 `python3 prototype/test_acc.py` | **33 tests OK / 1 skip** | 94.441s | 仅 Windows 本机的桌面截图用例 | `vm-tests.log` |

- 全量 33 个用例 = 原有 25 个 + 新增 `TestAgentLayers` 8 个；Sora 与 vm 均通过全部 32 个非跳过用例，v0.8 新增 8 个用例在两环境均通过。
- 云主机复测使用的是本次提交 `git archive` 的干净副本（`/tmp/acc-v08-verify`），未修改既有常开 Core/Node 进程与部署目录；本轮未重新部署常驻进程，仅确认代码与测试在 Linux/Python 3 环境同样通过。

## 5. 真实 / 受控模拟 / 未验证

- **真实**：`acc agent layers`、`acc agent run` 本地运行时；真实子进程调用 `acc.py` CLI 工具；真实 SQLite 事务、事件、token 记账与 metrics 动态统计；真实 HTTP 客户端访问本机回环假服务（含 401/超时/错误路径）；API Key 不落库、不输出、错误脱敏验证。
- **受控模拟**：OpenAI 兼容模型服务为测试内 `ThreadingHTTPServer` 假服务（返回脚本化 tool_call/final/401），不是真实模型厂商；本报告不据此声称已与真实外部模型完成联调。
- **未验证**：真实外部 API 服务商兼容性/计费口径/流式；真实 API Key 配置下的端到端任务；常开 Core/Node 进程重部署后的 v0.8 跨机联调（本轮 vm 仅跑干净归档的全量回归测试，未替换常驻进程）。

## 6. 结论

v0.8 已把 Agent 能力拆成“默认宿主驱动层（零模型调用）”与“显式独立 API Agent 层（OpenAI 兼容 API + 窄工具白名单 + 同内核审批/fence/审计）”。独立层能够在不依赖其他宿主的情况下完成只读查询、工作项登记、发起 pending 审批与归属 Attempt 的进度/产物登记；不能批准审批、验收、核验产物、执行桌面动作或跑任意 shell。所有模型调用与 token 消耗可在 `model_calls`/`agent_runs`/`metrics report` 中审计，API Key 不进入数据库与日志。