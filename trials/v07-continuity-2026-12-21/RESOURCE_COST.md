# ACC v0.7 资源与网络成本实测（议题 #2 P1）

> 采样时间：2026-12-20 21:06–21:07 UTC（2026-12-21 05:06–05:07 +08）。环境：云主机 Linux（Core + supervisor + Pinggy 隧道）与 Sora Windows（Node + supervisor）；Core↔Node 经 Pinggy raw TCP 临时隧道，`acc node agent --interval 2`。
> 说明：`acc metrics sample` 的 CPU% 是**进程自启动以来的平均 CPU**（累计 CPU 时间 / 运行时长），不是瞬时 CPU；RSS 为采样瞬时工作集/常驻内存。v0.7 内核不调用任何 LLM/API，`model_calls_total=0`、`token_usage_total=0`。

## 实测样本

| 组件 | 位置 | PID | RSS | 平均 CPU（累计） | 运行时长 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| Core HTTPS+mTLS 中继 | vm | 8399 | 26,592 KB（≈26.0 MB） | 0.61%（重启后 354.4s 累计 2.17s CPU） | 354.4 s | v0.7 Core，含流量计数写入 SQLite；较早 78.4s 短窗口为 0.82% / 26,364 KB |
| Core supervisor（`acc_supervise.py`） | vm | 4524 | 8,832 KB（≈8.6 MB） | 0.04%（累计 0.94s / 2138s） | 2,138 s | 只守护/重启子进程 |
| Node 主动出站 Agent | Sora | 36632 | 43,652 KB（≈42.6 MB） | 0.60%（运行 318.7s 累计 1.906s CPU） | 318.7 s | v0.7 Node 子进程稳态复采；冷启动 11.9s 首采为 3.01% / 43,368 KB（含 Python/SSL 初始化） |
| Node supervisor（`acc_supervise.py`） | Sora | 24288 | 17,880 KB（≈17.5 MB） | 0.01%（累计 0.109s / 1987s） | 1,987 s | 只守护/重启子进程 |
| Pinggy 隧道 ssh（vm 侧，仅供参考） | vm | 4239 | 未采样 | 未采样 | ~40 min | 免费临时隧道，非生产方案；生产建议 Tailscale/frp 固定入口 |

- 原始采样命令：
  - vm：`python3 prototype/acc.py metrics sample --component core --pid <core.pid> ...`、`--component core-supervisor --pid <supervisor.pid>`
  - Sora：`python prototype\acc.py metrics sample --component node --pid <node.pid> ...`、`--component node-supervisor --pid <supervisor.pid>`（在独立采样库 `%TEMP%\acc-v07-metrics-sora.db`，未污染运行库）
- 说明：CPU% 是“进程自启动以来平均 CPU”，采样窗口越短越受启动成本影响；上表同时保留 Node 冷启动 11.9s（3.01%）与 318.7s 复采（0.60%）、Core 78.4s（0.82%）与 354.4s 复采（0.61%）两档，避免把短窗口当作稳态。supervisor 长期平均为 0.04%（vm）/0.01%（Sora）。

## 轮询与流量（来自 Core v0.7 `traffic_counters`，按 UTC 小时桶累计的 JSON payload 字节，不含 HTTP/TLS 头）

- 配置：`acc node agent --interval 2`；Node 心跳/轮询各一次循环，实际观测约 **0.55 请求/秒**（25.46s 内 14 个请求：心跳 + 轮询），即约 **2 次 JSON 请求/3.6s**（受 TLS/隧道往返与执行循环耗时影响，低于名义 1 次/秒）。
- 25.46s 窗口（21:07:09Z → 21:07:34Z）增量：
  - `requests`: 27 → 41，**+14**
  - `bytes_in`: 2,882 → 4,408，**+1,526 B**（平均 ≈60 B/s）
  - `bytes_out`: 2,429 → 3,675，**+1,246 B**（平均 ≈49 B/s）
  - 合计 payload ≈ **109 B/s ≈ 0.39 MB/小时**（不含 TLS/HTTP 头；TLS 记录开销会再增加一部分，本报告未估算）。
- 合计自 Core v0.7 启动至 21:12:11Z（354.4s）：Node `sora` **198 请求**、21,414 B in、17,622 B out（平均 ≈0.56 请求/s、payload ≈110 B/s ≈0.40 MB/小时，不含 TLS/HTTP 头）；`nodes.sora.poll_interval_s=2.0`，`status=online`，`last_seen_at` 持续更新。
- 心跳事件限频：Core 对 `node.connected/node.heartbeat` 事件日志按 60s 最少间隔写一次（避免 2s 心跳淹没事件日志）；v0.7 流量计数每请求 UPSERT 到按小时桶的 SQLite 行（低成本，但 2s 轮询下仍是高频写入，若进一步优化可改为 Core 内存累计每 60s 落盘；列为后续优化项）。

## 模型调用与 Token

- ACC v0.7 内核代码路径**不调用任何模型 API**：`acc metrics report` 固定报告 `model_calls_total=0`、`token_usage_total=0`（确定性内核，无 HTTP 模型客户端）。
- 外部 Agent 自身的模型调用不在 ACC 度量内：本次受控测试执行器 `acc_worker.py` 是纯本地脚本，**0 模型调用 / 0 token**；原生 Claude Code `--live` 探测因未登录失败，返回 usage 全 0、tokens=0（`native-probe.json` 可复核）。
- 未做 LLM 轮询：所有状态转换由 CLI/事件驱动；`attempt monitor` 是一次性扫描，未设置高频自动 LLM 巡检。

## 回归验证

- `TestAlwaysOnDeployment` 额外断言 Core 记录流量计数（`requests >= 2`、bytes>0）与 `nodes.poll_interval_s=0.1`（测试用 interval）。
- `TestContinuity.test_metrics_sample_and_report_zero_model_calls` 跨平台测试 Linux/Windows 进程 RSS/CPU 采样与零模型调用报告。