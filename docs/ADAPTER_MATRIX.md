# ACC v0.8 能力边界与 Adapter 矩阵（议题 #2 P0；v0.8 附 Agent 两层能力）

> 更新：2026-12-21。原则：**默认 unknown；只有真实接口/探测有证据才声明 supported；unsupported 表示明确不支持；降级路径必须说清楚，不把人工/脚本桥接包装成“自动接续”。**
> v0.8 补充：Agent 能力分两层——默认**宿主驱动层**（豆包等宿主经 Skill/MCP/CLI 驱动 ACC，零模型调用、不需要 API Key）与显式启用的**独立 API Agent 层**（`acc agent run`，OpenAI 兼容 API + 10 工具白名单，默认 `acc-standalone`，`managed_by=acc`、`formats=api`、`capabilities=unknown`）。`acc adapter matrix` 新增 `agent_layers` 摘要（version=0.8）；独立层只是 ACC 内部受控的 API Agent，不是原生商业 Agent，也不改变本矩阵四层的 unknown 状态。详见 `docs/AGENT_LAYERS.md`。

## 四层严格分开

ACC 把“能远程操作 PC”与“能接管一个原生 Agent Session”分成不同层；任何一层都不能代替另一层的能力声明。

| 层 | 含义 | 当前实现/证据 | 不代表什么 |
| --- | --- | --- | --- |
| 层 1 `node_remote` | PC Node 远程白名单执行（`desktop.*`） | `acc_node_agent.py` + Core mTLS 中继；Sora Node 在线、`confirm_pc=true`、`executor_enrolled=sora`；v0.6 已实测远程截图/撤销/守护重启，v0.7 持续心跳并上报 `poll_interval_s=2.0` | **不等于**能发现/读取/控制 Claude Code、Codex、WorkBuddy 等原生 Agent Session |
| 层 2 `agent_integration` | 原生 Agent 接入：发现、会话列举/读取/发消息/恢复/取消、结果读取 | 仅 `discover` 有本机盘点证据（14 个应用）；其余能力默认 unknown | 发现可执行文件/配置目录 ≠ 已登录、可读会话、可发消息 |
| 层 3 `session_control` | Session 控制：启动/恢复/取消/读状态/发消息 | 仅 ACC 受控测试适配器 `acc_worker.py`（`worker-a`/`worker-b`）在 v0.7 演示中实测 `start` = supported（Popen 子进程 + ACC CLI 进度/产物/完成） | 受控测试执行器**不是**原生商业 Agent，不调用 LLM；商业 Agent 仍 unknown |
| 层 4 `handoff` | 跨 Agent 交接：ACC 内核机制 + 各 Agent 的接收/续接/验收能力 | ACC 内核 `prepare/deliver/ack/verify/resume` = supported（确定性内核+回归测试）；`worker-b` 的 `receive`/`continue` 与 `doubao` 的 `verify_handoff` 仅在受控演示中声明 supported | 内核支持交接 ≠ 目标 Agent 已能自主读取/接续；目标 `handoff.receive=unknown` 时 `handoff prepare` 会明确提示需脚本/人工驱动 |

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

## 2026-12-21 Sora 实测快照（`trials/v07-continuity-2026-12-21/`）

- 本机盘点（`discover.json`）：Windows 上发现 14 个 Agent 应用（豆包、WorkBuddy、WorkBuddy AI、TRAE CN、Cursor、Qoder、Qoder CN、ZCode、千问、DeepSeek Harness、HireMe AI、Claude Code、Codex、Microsoft Copilot）；`discovered=14, runtime=14, config_only=0`。**盘点只是元数据登记。**
- Claude Code（`native-probe.json`，真实 CLI v2.1.349）：
  - `agent_integration.discover = supported`（证据：`E:\Program Files\ClaudeCode\claude.EXE`，version 2.1.349）。
  - `--live` 最小 print 探测返回 `is_error=true, api_error=no_credential, result="Not logged in"`，`usage` 所有 token=0、耗时 0.921s、session_id 已生成但无有效会话产出；因此 `session_control.start = unknown`（不是 unsupported，也不是 supported）。
  - `session.list/read/send/resume/cancel` 与 `result.read` 均未实测 → unknown。
- 其余 13 个本机应用：未做真实接口登录/调用探测（`codex` CLI 不在 PATH；Cursor 等为桌面应用），全部能力保持 unknown。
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