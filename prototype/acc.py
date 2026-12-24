#!/usr/bin/env python3
"""ACC v0.9 —— 真实对象验证版：在 v0.8 Agent 两层能力之上，用豆包与 WorkBuddy AI
完成 Session 发现/读取/发送/恢复/取消和真实跨会话交接试验，并按证据声明能力矩阵；
不把桌面 UI 自动化桥接包装成原生会话 API。

设计要点（对应 docs/DECISIONS.md）：
- 确定性内核 + 默认零 LLM：宿主驱动层不含任何模型调用，不含付费 API Key（DEC-016 / DEC-017 / DEC-029）。
- 单内核、多入口：本 CLI 即内核；SKILL.md / MCP 壳复用同一组命令（DEC-017）。
- 事件日志是唯一真相源（events 表只追加）；其余表是投影。
- Attempt 带 fence（= 该工作项内的第几次尝试）；旧 fence 的写入被拒绝（DEC-014）。
- 交接包区分：已验证事实 / 上一执行者自述 / ACC 推断 / 未知（DEC-014）。
- 额度耗尽（quota_exhausted）是一等失效原因；路由含 wait_for_reset（DEC-016）。
- v0.4 移动审批桥：HMAC 签名、单次、短时、绑定动作指纹的审批链接；GET 只展示，POST 才由本人决定。
- 会话审批（默认）：`approval ask` 输出授权请求，用户文字回复「批准/拒绝」后由 `approval reply` 记账（via=chat）。
- v0.5 桌面授权按任务生效：`approval request --action desktop.task` 绑定任务策略（允许动作 / 上限 / 有效期），
  用户批准一次即可覆盖整个任务；任务内动作用 `executor act --approval AP-x` 排队，由执行器校验白名单、
  策略与上限后自动执行；任务结束用 `approval close --id AP-x` 关闭，到期或达到上限自动失效。
- v0.6 常开部署：`acc core serve` 在云主机常驻 HTTPS + mTLS 中继；Sora Node 用一次性配对码
  换客户端证书后主动出站连接（不监听入站端口），通过心跳/轮询拉取 Core 上已批准的白名单动作并回传结果。
  Core 仍是唯一真相源；`acc_supervise.py` 提供跨平台进程守护，部署脚本见 deploy/。
- v0.7 接续闭环（DEC-028）：`adapter` 四层能力矩阵（PC Node 远程执行 / 原生 Agent 接入 / Session 控制 /
  跨 Agent 交接）默认 unknown，只有真实接口证据才能声明 supported；`attempt watch/heartbeat/monitor`
  看护的是 Agent 执行进程与心跳（不是只守 Core/Node 服务进程）；`incident` 记录网络/ACC 服务故障，
  不归咎 Agent；有交接包时验收必须至少有一个 `verified` 产物；`metrics` / `continuity report`
  量化资源、流量、人工介入与接续耗时。受限测试执行器见 acc_worker.py + demo_v07.py（不冒充原生商业 Agent）。
- v0.8 Agent 两层（DEC-029）：`acc agent layers` 展示宿主驱动层（默认，零模型调用）与独立 API 层
  （显式 `acc agent run`，OpenAI 兼容 Chat Completions，窄工具白名单，同内核审批/fence/审计）。
  API Key 只从环境变量读取、不入库不打印；调用/token 记入 model_calls；不能批准审批/验收/核验产物/桌面执行。
- v0.9 真实对象验证（DEC-030）：豆包与 WorkBuddy AI 的 Session 能力按实际接口声明（WorkBuddy AI：本地
  SQLite/JSONL 读取 + 桌面 UI 自动化操作；豆包：桌面 UI/AX 读取与操作）；真实 logslice 交接试验完成
  A 中断 → ACC 保存/拼装交接包 → B 接手 → 独立验收，并记录人工搬运与 Token/时间对照。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DEFAULT_DB = os.environ.get("ACC_DB") or os.path.expanduser("~/.acc/acc.db")
ACC_VERSION = "1.22"

QUOTA_STATES = ("unknown", "available", "exhausted", "wait_for_reset", "disabled")
UNAVAILABLE_QUOTA = ("exhausted", "wait_for_reset", "disabled")
ARTIFACT_VERIFICATION = ("verified", "rejected")
NODE_STATUS = ("unknown", "online", "offline", "disabled")
APPROVAL_RISK = ("low", "medium", "high")
APPROVAL_STATUS = ("pending", "approved", "rejected", "expired")

EXECUTOR_ACTIONS = ("desktop.screenshot", "desktop.click", "desktop.type_text", "desktop.press_key")
TASK_ACTION = "desktop.task"
TASK_DEFAULT_MAX_ACTIONS = 20
TASK_DEFAULT_TTL_MINUTES = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  product TEXT,
  plan TEXT DEFAULT 'free',
  managed_by TEXT DEFAULT 'host',        -- host=宿主 Agent 拉起的; user=用户自开的 External 会话
  formats TEXT DEFAULT 'skill',           -- skill / mcp / manual
  role TEXT DEFAULT 'executor',           -- executor / reviewer / both / coordinator
  capabilities TEXT DEFAULT 'unknown',      -- 默认未知；经真实 Adapter 验证后再声明 observe/steer/resume/replace
  quota_state TEXT DEFAULT 'unknown',       -- unknown / available / exhausted / wait_for_reset / disabled
  quota_reset_at TEXT,
  note TEXT,
  node_id TEXT,                           -- 绑定到哪个执行节点（Sora / 云主机）
  wake_command TEXT,                      -- 该 Agent 被唤醒时运行的无头命令（由用户配置，不由请求方传入）
  host TEXT,                              -- v0.11 身份：运行宿主（local-pc / cloud-host / external）
  adapter TEXT,                           -- v0.11 身份：观测/接入适配器 ID
  data_source TEXT,                       -- v0.11 身份：可验证的数据源（路径/端点），区分同名产品
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS work_items (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  goal TEXT,
  acceptance TEXT,
  acceptance_checks TEXT,
  status TEXT DEFAULT 'open',             -- open / in_progress / blocked / in_review / done
  reviewer TEXT,
  version INTEGER DEFAULT 1,              -- v1.20 乐观锁版本；任何工作项状态/认领变更都 +1
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS work_claims (
  id TEXT PRIMARY KEY,
  work_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  session_id TEXT,
  status TEXT DEFAULT 'active',           -- active / released / expired
  lease_expires_at TEXT,
  note TEXT,
  created_at TEXT,
  updated_at TEXT,
  released_at TEXT,
  release_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_work_claims_active
  ON work_claims(work_id) WHERE status='active';
CREATE INDEX IF NOT EXISTS idx_work_claims_agent ON work_claims(agent_id, status);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  title TEXT,
  external_ref TEXT,                      -- 外部 Session ID；与 agent_id 组成逻辑唯一键
  managed_by TEXT DEFAULT 'user',         -- acc / user
  status TEXT DEFAULT 'active',           -- active / closed
  created_at TEXT,
  closed_at TEXT,
  source_product TEXT,                    -- v0.11 来源产品（WorkBuddy / WorkBuddy AI 不混用）
  observed_via TEXT,                      -- v0.11 观测适配器 ID
  last_seen_at TEXT,                      -- v0.11 最近一次被观测到的时间
  observed_status TEXT,                   -- v0.11 外部原始状态（如 completed/working/cancelled）
  observed_classification TEXT,           -- v0.11 规则分类（completed_normal/needs_takeover/stale/running/...）
  state_confidence TEXT,                  -- high / medium / low
  observation_evidence TEXT               -- JSON 证据摘要（不含完整对话）
);
CREATE TABLE IF NOT EXISTS attempts (
  id TEXT PRIMARY KEY,
  work_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  attempt_no INTEGER NOT NULL,
  fence INTEGER NOT NULL,
  status TEXT DEFAULT 'running',          -- running / delivered / failed / cancelled
  note TEXT,
  started_at TEXT,
  ended_at TEXT,
  last_heartbeat_at TEXT,
  failure_reason TEXT,
  failure_detail TEXT,
  summary TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  attempt_id TEXT,
  kind TEXT,                              -- file / commit / patch / pr / report / link / snapshot
  locator TEXT,
  description TEXT,
  verification TEXT DEFAULT 'registered', -- registered（仅登记） / verified（已核验） / rejected（核验未通过）
  verified_by TEXT,
  verified_at TEXT,
  verification_note TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS handoffs (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  from_attempt TEXT,
  to_agent TEXT,
  to_attempt TEXT,
  status TEXT DEFAULT 'draft',            -- draft / delivered / acknowledged / verified
  payload TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS resume_acks (
  work_id TEXT PRIMARY KEY,
  handoff_id TEXT,
  payload_sha256 TEXT,
  acked_by TEXT,
  acked_at TEXT
);
CREATE TABLE IF NOT EXISTS intents (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  attempt_id TEXT,
  action TEXT,
  idem_key TEXT UNIQUE,
  status TEXT DEFAULT 'recorded',         -- recorded / succeeded / failed / unknown
  detail TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT,
  type TEXT,
  work_id TEXT,
  attempt_id TEXT,
  agent_id TEXT,
  actor TEXT,
  payload TEXT,
  dedupe_key TEXT                         -- v0.11 观察事件幂等键（普通事件为 NULL）
);
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  platform TEXT,
  endpoint TEXT,
  status TEXT DEFAULT 'unknown',           -- unknown / online / offline / disabled
  capabilities TEXT DEFAULT '',
  last_seen_at TEXT,
  note TEXT,
  created_at TEXT,
  poll_interval_s REAL
);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  attempt_id TEXT,
  agent_id TEXT NOT NULL,                  -- 请求/被授权执行的 Agent
  action TEXT NOT NULL,
  scope TEXT NOT NULL,
  payload TEXT,                            -- v0.5 可选动作参数（JSON）；参与指纹，避免批准被套到另一组参数
  risk TEXT DEFAULT 'medium',              -- low / medium / high
  fingerprint TEXT NOT NULL,               -- 绑定到具体动作；决定时可校验
  status TEXT DEFAULT 'pending',           -- pending / approved / rejected / expired
  expires_at TEXT,
  decided_by TEXT,
  decided_at TEXT,
  decision_note TEXT,
  proof_type TEXT,                         -- user_cli / mobile_link / chat_reported / agent_reviewer
  proof_ref TEXT,                          -- 移动审批链接 token_id 等证据指针
  consumed_at TEXT,                        -- 被一次 wake 消费的时间（非任务级审批仍是一次性）
  consumed_by TEXT,                        -- 消费它的 wake id
  note TEXT,
  requested_by TEXT,
  created_at TEXT,
  task_closed_at TEXT,                     -- desktop.task 任务授权关闭时间（手动/到期/达到上限）
  task_close_reason TEXT
);
CREATE TABLE IF NOT EXISTS wakes (
  id TEXT PRIMARY KEY,
  node_id TEXT,
  agent_id TEXT NOT NULL,
  work_id TEXT,
  approval_id TEXT,
  status TEXT DEFAULT 'planned',           -- planned / succeeded / failed
  command TEXT,
  exit_code INTEGER,
  output TEXT,
  note TEXT,
  created_at TEXT,
  started_at TEXT,
  ended_at TEXT
);
CREATE TABLE IF NOT EXISTS approval_tokens (
  id TEXT PRIMARY KEY,                     -- 单次审批链接 ID（不暴露给请求方 Agent）
  approval_id TEXT NOT NULL,
  nonce TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  issued_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  used_by TEXT,
  channel TEXT DEFAULT 'mobile',
  note TEXT
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS executor_runs (
  id TEXT PRIMARY KEY,
  approval_id TEXT NOT NULL,
  node_id TEXT,
  action TEXT NOT NULL,
  payload TEXT,
  status TEXT DEFAULT 'running',           -- queued / running / succeeded / failed
  result TEXT,
  error TEXT,
  output_path TEXT,
  started_at TEXT,
  ended_at TEXT
);
CREATE TABLE IF NOT EXISTS node_pair_codes (
  code_hash TEXT PRIMARY KEY,              -- sha256(code)；不保存明文配对码
  node_id TEXT NOT NULL,
  node_name TEXT,
  platform TEXT,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS node_credentials (
  node_id TEXT PRIMARY KEY,
  cert_pem TEXT NOT NULL,
  cert_sha256 TEXT NOT NULL,               -- 客户端证书 DER 的 sha256；用于撤销与严格绑定
  status TEXT DEFAULT 'active',            -- active / revoked
  confirm_pc INTEGER DEFAULT 0,
  paired_at TEXT,
  last_seen_at TEXT,
  last_ip TEXT,
  note TEXT
);
CREATE TABLE IF NOT EXISTS adapter_capabilities (
  agent_id TEXT NOT NULL,
  layer TEXT NOT NULL,                     -- agent_integration / session_control / handoff
  capability TEXT NOT NULL,
  state TEXT DEFAULT 'unknown',            -- unknown / supported / unsupported
  evidence TEXT,
  verified_by TEXT,
  verified_at TEXT,
  note TEXT,
  PRIMARY KEY(agent_id, layer, capability)
);
CREATE TABLE IF NOT EXISTS attempt_watches (
  attempt_id TEXT PRIMARY KEY,
  work_id TEXT NOT NULL,
  pid INTEGER,
  heartbeat_timeout REAL DEFAULT 90,
  recorded_at TEXT,
  last_check_at TEXT,
  last_heartbeat_at TEXT,
  status TEXT DEFAULT 'watching'           -- watching / detected
);
CREATE TABLE IF NOT EXISTS agent_patches (
  id TEXT PRIMARY KEY,                      -- P-n
  agent_id TEXT NOT NULL,
  name TEXT NOT NULL,
  target_path TEXT NOT NULL,                -- 被补丁的本地文件（仅存本地 ACC DB，不进公开仓库）
  baseline_version TEXT,                    -- 打补丁时的 Agent 版本
  version_marker TEXT,                      -- 版本标记路径：目录取 basename，文件取首行
  patched_sha256 TEXT,                      -- 补丁生效时目标文件 sha256
  baseline_sha256 TEXT,                     -- 补丁前原始文件 sha256
  patch_script TEXT,                        -- 升级后重打补丁的脚本路径
  rollback_backup TEXT,                     -- 回滚备份路径
  idempotent_check TEXT,                    -- 幂等自检说明/命令
  status TEXT DEFAULT 'active',             -- active / verified / stale / version_changed / missing
  last_check_at TEXT,
  last_check_detail TEXT,
  note TEXT,
  created_at TEXT,
  updated_at TEXT,
  UNIQUE(agent_id, name)
);
CREATE TABLE IF NOT EXISTS observed_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  observer_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  session_id TEXT NOT NULL,               -- ACC Session id
  external_session_id TEXT NOT NULL,
  source_product TEXT,
  observed_via TEXT,
  data_source TEXT,
  title TEXT,
  external_status TEXT,
  classification TEXT,                    -- running / completed_normal / needs_takeover / stale / idle / closed / unknown
  confidence TEXT,                        -- high / medium / low
  failure_reason TEXT,
  failure_detail TEXT,
  external_created_at TEXT,
  external_updated_at TEXT,
  external_last_activity_at TEXT,
  last_seen_at TEXT,
  last_event_ts INTEGER,                  -- JSONL 最新事件时间（epoch ms）
  last_stop_reason TEXT,                  -- JSONL acp-terminal-state.stopReason
  last_stop_ts INTEGER,
  last_assistant_status TEXT,
  last_assistant_error INTEGER,
  jsonl_path TEXT,
  jsonl_size INTEGER,
  jsonl_mtime TEXT,
  evidence TEXT,
  created_at TEXT,
  updated_at TEXT,
  UNIQUE(observer_id, agent_id, external_session_id)
);
CREATE TABLE IF NOT EXISTS observer_cursors (
  observer_id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  cursor TEXT,
  updated_at TEXT,
  PRIMARY KEY(observer_id, source_key)
);
CREATE TABLE IF NOT EXISTS observer_file_cursors (
  observer_id TEXT NOT NULL,
  path TEXT NOT NULL,
  offset INTEGER DEFAULT 0,
  size INTEGER DEFAULT 0,
  mtime TEXT,
  last_event_ts INTEGER,
  last_stop_reason TEXT,
  last_stop_ts INTEGER,
  last_assistant_status TEXT,
  last_assistant_error INTEGER,
  updated_at TEXT,
  PRIMARY KEY(observer_id, path)
);
CREATE TABLE IF NOT EXISTS observer_scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  observer_id TEXT NOT NULL,
  adapter TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  duration_ms REAL,
  sessions_scanned INTEGER DEFAULT 0,
  sessions_changed INTEGER DEFAULT 0,
  files_read INTEGER DEFAULT 0,
  bytes_read INTEGER DEFAULT 0,
  events_emitted INTEGER DEFAULT 0,
  errors INTEGER DEFAULT 0,
  llm_calls INTEGER DEFAULT 0,
  note TEXT
);
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY,
  work_id TEXT,
  attempt_id TEXT,
  node_id TEXT,
  kind TEXT NOT NULL,                      -- network_unreachable / acc_service_fault / other
  detail TEXT,
  status TEXT DEFAULT 'open',              -- open / resolved
  created_at TEXT,
  resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS resource_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT,
  component TEXT,
  pid INTEGER,
  rss_kb REAL,
  cpu_percent REAL,
  interval_sec REAL,
  note TEXT
);
CREATE TABLE IF NOT EXISTS traffic_counters (
  bucket TEXT NOT NULL,                    -- UTC 小时桶 YYYY-MM-DDTHH
  node_id TEXT NOT NULL,
  requests INTEGER DEFAULT 0,
  bytes_in INTEGER DEFAULT 0,
  bytes_out INTEGER DEFAULT 0,
  PRIMARY KEY(bucket, node_id)
);
CREATE TABLE IF NOT EXISTS agent_runs (
  id TEXT PRIMARY KEY,                     -- 独立 API Agent 一次运行（RUN-n）
  ts TEXT,
  agent_id TEXT NOT NULL,
  work_id TEXT,
  layer TEXT DEFAULT 'standalone_api',     -- 仅独立 API 层写此表；宿主驱动层不调用模型
  provider TEXT,
  model TEXT,
  base_url TEXT,                           -- 去掉 userinfo/query 的展示地址，不含 API Key
  api_key_env TEXT,                         -- 环境变量名，不存 key 值
  status TEXT DEFAULT 'running',           -- running / completed / failed / max_steps
  steps INTEGER DEFAULT 0,                 -- 模型调用轮数
  tool_calls INTEGER DEFAULT 0,             -- 工具调用次数
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  total_tokens INTEGER DEFAULT 0,
  final_text TEXT,
  error TEXT,
  started_at TEXT,
  ended_at TEXT,
  workspace TEXT,                            -- v1.10 受限工作区根目录（fs_* / shell_run 只能在此目录内）
  transcript TEXT                            -- v1.10 持久化消息记录（--resume 恢复用；不存 API Key）
);
CREATE TABLE IF NOT EXISTS model_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  ts TEXT,
  provider TEXT,
  model TEXT,
  base_url TEXT,
  purpose TEXT DEFAULT 'chat.completions',
  status TEXT,                             -- ok / http_error / network_error / invalid_response
  http_status INTEGER,
  prompt_tokens INTEGER DEFAULT 0,
  completion_tokens INTEGER DEFAULT 0,
  total_tokens INTEGER DEFAULT 0,
  latency_ms INTEGER,
  error TEXT                                -- 已脱敏；永不存 API Key
);

-- v1.5 宿主 Agent 真实 token/额度/成本采集（与独立 API 层 model_calls 分开）。
-- 未知字段存 NULL、无记录的 Agent 汇总为 unknown，禁止用 0 冒充；dedupe_key 支持幂等采集。
CREATE TABLE IF NOT EXISTS host_usage (
  id TEXT PRIMARY KEY,                      -- HU-n
  ts TEXT NOT NULL,                         -- 用量发生/记录时间（UTC ISO 8601）
  agent_id TEXT NOT NULL,
  work_id TEXT,
  attempt_id TEXT,
  session_id TEXT,
  host TEXT,                                -- 宿主/产品标识（如 ZCode、WorkBuddy）
  adapter TEXT,                             -- 采集适配器（如 zcode-local-v1、manual、zcode-app-server）
  source TEXT NOT NULL,                     -- 数据来源（zcode.session_usage / manual / agent_reported ...）
  model TEXT,
  prompt_tokens INTEGER,                    -- NULL = 未知（不能用 0 冒充）
  completion_tokens INTEGER,
  total_tokens INTEGER,
  cost_amount REAL,                         -- NULL = 未知
  currency TEXT DEFAULT 'CNY',
  cost_is_estimate INTEGER DEFAULT 0,       -- 1=估算/折算；0=宿主原值或未提供
  confidence TEXT NOT NULL DEFAULT 'unknown',  -- verified / reported / estimated / unknown
  evidence TEXT,                            -- JSON 证据（原始字段/命令/文件指针/响应摘要）
  note TEXT,
  dedupe_key TEXT,
  created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_host_usage_dedupe_key
  ON host_usage(dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_host_usage_agent_ts ON host_usage(agent_id, ts);

-- v1.6 接管后的受控接续派发（P0-2）：把已批准接管真正送到目标 Agent 并回写回执。
-- mode: control（已验证 send_message 的非 UI 通道）/ wake_command（用户配置的唤醒桥）/ manual（无自动通道，人工桥接）
-- status: planned（待审批/待派发）/ manual（需人工桥接）/ running / succeeded / failed / blocked（有通道但被门禁挡住）
CREATE TABLE IF NOT EXISTS continuations (
  id TEXT PRIMARY KEY,                      -- CT-n
  handoff_id TEXT NOT NULL,
  work_id TEXT NOT NULL,
  to_agent TEXT NOT NULL,
  from_attempt TEXT,
  attempt_id TEXT,                          -- 接管后目标 Attempt（delivered 后回填）
  session_id TEXT,                          -- ACC Session
  approval_id TEXT,                         -- takeover.continue 一次性审批
  mode TEXT NOT NULL,                       -- control / wake_command / manual
  status TEXT NOT NULL,                     -- planned / manual / running / succeeded / failed / blocked
  prompt TEXT,                              -- 派发给目标 Agent 的接续提示词
  prompt_sha256 TEXT,
  command TEXT,                             -- 命令/argv 摘要（提示词长文本以哈希替代）
  gate TEXT,                                -- 阻塞门禁（auth_required / model_not_selected / quota_exhausted / ...）
  failure_reason TEXT,
  receipt TEXT,                             -- JSON 回执：ok/exit_code/duration_ms/result_session/detail 等
  output TEXT,                              -- 截断输出（最多 500 字符）
  created_at TEXT,
  started_at TEXT,
  ended_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_continuations_handoff ON continuations(handoff_id);
CREATE INDEX IF NOT EXISTS idx_continuations_work ON continuations(work_id);
CREATE INDEX IF NOT EXISTS idx_continuations_approval ON continuations(approval_id);

-- 远程 MCP 的 OAuth 2.1 授权（v0.10）：不透明 token 只存 sha256 哈希；
-- ChatGPT 固定映射到预置的 coordinator Agent，不因客户端注册自动获得权限。
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY,
  client_type TEXT NOT NULL,                -- cimd / dcr
  client_name TEXT,
  metadata TEXT,                            -- 客户端元数据 JSON 快照（不含 access/refresh token）
  redirect_uris TEXT NOT NULL,              -- JSON 数组
  client_secret TEXT,                       -- 仅 DCR 机密客户端可能非空
  token_endpoint_auth_method TEXT DEFAULT 'none',
  grant_types TEXT,
  scopes TEXT,
  agent_id TEXT,                            -- 配对批准后固定为 chatgpt
  status TEXT DEFAULT 'pending',            -- pending / approved / revoked
  approved_at TEXT,
  revoked_at TEXT,
  metadata_fetched_at TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_grants (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  client_id TEXT,
  scopes TEXT NOT NULL,                     -- 空格分隔
  allowed_work_ids TEXT,                    -- JSON 数组；空数组表示不允许任何工作项
  status TEXT DEFAULT 'active',             -- active / revoked / expired
  expires_at TEXT,
  created_at TEXT,
  revoked_at TEXT,
  revoked_reason TEXT,
  approved_by TEXT,
  approved_via TEXT
);
CREATE TABLE IF NOT EXISTS oauth_auth_requests (
  id TEXT PRIMARY KEY,                      -- 高熵随机值，同时是 /oauth/consent/<id> 的路径秘密
  pairing_code_hash TEXT,                   -- 一次性配对码的 sha256；页面每次加载轮换
  client_id TEXT NOT NULL,
  redirect_uri TEXT NOT NULL,
  redirect_uri_explicit INTEGER DEFAULT 1,
  code_challenge TEXT NOT NULL,
  state TEXT,
  scopes TEXT,                              -- 空格分隔
  resource TEXT,
  issuer TEXT,
  status TEXT DEFAULT 'pending',            -- pending / approved / rejected / expired
  expires_at TEXT NOT NULL,
  created_at TEXT,
  decided_at TEXT,
  decided_by TEXT,
  decision_reply TEXT,
  grant_id TEXT,
  redirect_url TEXT,                        -- 仅在批准后短时保存；含一次性授权码
  consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS oauth_codes (
  code_hash TEXT PRIMARY KEY,
  request_id TEXT,                          -- 对应的授权请求（仅内部关联，不写入日志）
  client_id TEXT NOT NULL,
  grant_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  scopes TEXT NOT NULL,
  code_challenge TEXT NOT NULL,
  redirect_uri TEXT NOT NULL,
  redirect_uri_explicit INTEGER DEFAULT 1,
  resource TEXT,
  subject TEXT,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
  token_hash TEXT PRIMARY KEY,               -- 不透明 access/refresh token 的 sha256
  token_type TEXT NOT NULL,                 -- access / refresh
  client_id TEXT NOT NULL,
  grant_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  scopes TEXT NOT NULL,
  resource TEXT,
  subject TEXT,
  expires_at TEXT NOT NULL,
  created_at TEXT,
  revoked_at TEXT,
  replaced_by_hash TEXT
);
CREATE TABLE IF NOT EXISTS oauth_consents (
  id TEXT PRIMARY KEY,
  request_id TEXT,
  grant_id TEXT,
  client_id TEXT,
  agent_id TEXT,
  scopes TEXT,
  allowed_work_ids TEXT,
  decision TEXT,                            -- approved / rejected
  decided_by TEXT,
  via TEXT,
  reply_text TEXT,
  summary TEXT,
  decided_at TEXT
);
CREATE TABLE IF NOT EXISTS remote_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT,
  actor TEXT,
  client_id TEXT,
  grant_id TEXT,
  tool TEXT,
  scope TEXT,
  work_id TEXT,
  allowed INTEGER,
  ok INTEGER,
  detail TEXT
);
-- v1.19 作用域授权：按 agent + action + workspace/path + 次数/花费/过期约束，可被审批与 control 复用
CREATE TABLE IF NOT EXISTS consent_grants (
  id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,                  -- 具体 Agent 或 '*'
  action TEXT NOT NULL,                    -- 支持 fnmatch：control.* / approval.* / '*'
  workspace TEXT DEFAULT '*',              -- 授权工作区根；'*' 表示不限
  allowed_paths TEXT,                      -- JSON 数组；空表示不限制
  denied_paths TEXT,                       -- JSON 数组；优先于 allowed_paths
  max_runs INTEGER,                        -- NULL = 不限
  used_runs INTEGER DEFAULT 0,
  max_spend_usd REAL,                      -- NULL = 不限
  spent_usd REAL DEFAULT 0,
  status TEXT DEFAULT 'active',            -- active / revoked / expired
  expires_at TEXT,
  reason TEXT,
  created_by TEXT DEFAULT 'user',
  created_at TEXT,
  last_used_at TEXT,
  revoked_at TEXT,
  revoked_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_consent_grants_agent ON consent_grants(agent_id, action, status);

-- v1.19 持久控制任务队列：幂等 key + lease + queued/claimed/processed/failed/cancelled 回执
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  idempotency_key TEXT,
  agent_id TEXT,
  kind TEXT NOT NULL DEFAULT 'control.send',
  payload TEXT NOT NULL,
  state TEXT DEFAULT 'queued',             -- queued / claimed / processed / failed / cancelled
  attempts INTEGER DEFAULT 0,
  max_attempts INTEGER DEFAULT 3,
  lease_owner TEXT,
  lease_expires_at TEXT,
  result TEXT,
  error TEXT,
  work_id TEXT,
  created_at TEXT,
  claimed_at TEXT,
  finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_idem ON jobs(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, created_at);

CREATE TABLE IF NOT EXISTS id_counters (
  table_name TEXT PRIMARY KEY,
  value INTEGER NOT NULL DEFAULT 0
);
"""


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_dt(value: str):
    """解析 ISO 8601 时间；无时区按 UTC 处理，统一返回 aware UTC datetime。

    库函数语义：格式非法抛 ValueError（不退出进程），由 CLI 入口统一转为 die。
    """
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"时间格式无效：{value}（请用 ISO 8601，例如 2026-12-21T23:00:00+08:00）"
        ) from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def die(msg: str, code: int = 1) -> "NoReturn":
    print(f"错误：{msg}", file=sys.stderr)
    sys.exit(code)


def db_path() -> str:
    p = os.environ.get("ACC_DB") or DEFAULT_DB
    return os.path.abspath(os.path.expanduser(p))


def ensure_columns(conn: sqlite3.Connection):
    """轻量迁移：对旧版 v0 数据库补齐新列，避免已有试用库报废。"""
    wanted = {
        "agents": [
            ("quota_state", "TEXT DEFAULT 'unknown'"),
            ("quota_reset_at", "TEXT"),
            ("node_id", "TEXT"),
            ("wake_command", "TEXT"),
            ("host", "TEXT"),
            ("adapter", "TEXT"),
            ("data_source", "TEXT"),
        ],
        "sessions": [
            ("source_product", "TEXT"),
            ("observed_via", "TEXT"),
            ("last_seen_at", "TEXT"),
            ("observed_status", "TEXT"),
            ("observed_classification", "TEXT"),
            ("state_confidence", "TEXT"),
            ("observation_evidence", "TEXT"),
        ],
        "events": [
            ("dedupe_key", "TEXT"),
        ],
        "work_items": [
            ("acceptance_checks", "TEXT"),
            ("version", "INTEGER DEFAULT 1"),
        ],
        "artifacts": [
            ("verification", "TEXT DEFAULT 'registered'"),
            ("verified_by", "TEXT"),
            ("verified_at", "TEXT"),
            ("verification_note", "TEXT"),
        ],
        "approvals": [
            ("payload", "TEXT"),
            ("proof_type", "TEXT"),
            ("proof_ref", "TEXT"),
            ("consumed_at", "TEXT"),
            ("consumed_by", "TEXT"),
            ("task_closed_at", "TEXT"),
            ("task_close_reason", "TEXT"),
        ],
        "attempts": [
            ("last_heartbeat_at", "TEXT"),
            ("failure_reason", "TEXT"),
            ("failure_detail", "TEXT"),
            ("summary", "TEXT"),
        ],
        "nodes": [
            ("poll_interval_s", "REAL"),
        ],
        "agent_runs": [
            ("workspace", "TEXT"),
            ("transcript", "TEXT"),
        ],
    }
    for table, cols in wanted.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, decl in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    # v0.11 逻辑唯一键：同一 Agent 的同一外部 Session 只应有一条 ACC Session。
    # 为兼容旧库，若历史数据已有重复则降级为非唯一索引，不让连接直接失败。
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_agent_external_ref"
            " ON sessions(agent_id, external_ref)"
            " WHERE external_ref IS NOT NULL AND external_ref != ''"
        )
    except sqlite3.IntegrityError:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_agent_external_ref_nonunique"
            " ON sessions(agent_id, external_ref)"
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_dedupe_key"
        " ON events(dedupe_key) WHERE dedupe_key IS NOT NULL"
    )


def connect() -> sqlite3.Connection:
    p = db_path()
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.executescript(SCHEMA)
    ensure_columns(conn)
    return conn


def next_id(conn: sqlite3.Connection, table: str, prefix: str) -> str:
    """原子分配业务 ID（如 AP-1 / W-2）。

    旧实现用 COUNT(*)+1，并发写库会拿到相同编号，删除后还会复用。这里改用
    id_counters 计数表：首次从现有最大数字后缀初始化，之后在写事务内自增。
    """
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError(f"非法表名：{table}")
    row = conn.execute("SELECT value FROM id_counters WHERE table_name=?", (table,)).fetchone()
    if row is None:
        max_n = 0
        for existing in conn.execute(f"SELECT id FROM {table}").fetchall():
            m = re.search(r"(\d+)$", str(existing[0]))
            if m:
                max_n = max(max_n, int(m.group(1)))
        conn.execute("INSERT OR IGNORE INTO id_counters(table_name,value) VALUES(?,?)", (table, max_n))
    cur = conn.execute("UPDATE id_counters SET value=value+1 WHERE table_name=?", (table,))
    if cur.rowcount != 1:
        raise RuntimeError(f"无法分配 {table} 的下一个 ID")
    n = conn.execute("SELECT value FROM id_counters WHERE table_name=?", (table,)).fetchone()[0]
    return f"{prefix}-{n}"


def log(conn, type_: str, actor: str, work_id=None, attempt_id=None, agent_id=None, payload=None):
    conn.execute(
        "INSERT INTO events(ts, type, work_id, attempt_id, agent_id, actor, payload) VALUES (?,?,?,?,?,?,?)",
        (now(), type_, work_id, attempt_id, agent_id, actor, json.dumps(payload or {}, ensure_ascii=False)),
    )


def canonical_payload(payload) -> str:
    """把动作参数规范化为稳定 JSON 字符串；空值返回空串（兼容无 payload 的旧审批）。"""
    if payload is None or payload == "":
        return ""
    obj = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(obj, dict):
        raise ValueError("payload 必须是 JSON 对象（dict）。")
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def approval_fingerprint(work_id, attempt_id, agent_id, action, scope, risk, expires_at=None, payload=None) -> str:
    """把审批绑定到具体动作：同一组字段得到同一指纹，改动任一项（包括 payload）都会失配。"""
    data = {
        "work_id": work_id or "",
        "attempt_id": attempt_id or "",
        "agent_id": agent_id or "",
        "action": action or "",
        "scope": scope or "",
        "risk": risk or "",
        "expires_at": expires_at or "",
    }
    payload_text = canonical_payload(payload)
    if payload_text:
        data["payload"] = payload_text
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def normalize_task_policy(payload, default_task: str = "") -> dict:
    """规范化 desktop.task 的任务授权策略：任务描述 / 允许动作 / 最多动作数。"""
    if payload is None or payload == "":
        obj = {}
    elif isinstance(payload, str):
        try:
            obj = json.loads(payload)
        except Exception as e:
            raise ValueError(f"任务授权 payload 不是有效 JSON：{e}")
    else:
        obj = payload
    if not isinstance(obj, dict):
        raise ValueError("任务授权 payload 必须是 JSON 对象。")
    extra = set(obj) - {"task", "actions", "max_actions"}
    if extra:
        raise ValueError(f"任务授权 payload 含未知字段：{', '.join(sorted(extra))}（只支持 task / actions / max_actions）。")
    task = obj.get("task", default_task)
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task 必须是非空字符串。")
    task = task.strip()
    if len(task) > 200:
        raise ValueError("task 过长（最多 200 字符）。")
    raw_actions = obj.get("actions", list(EXECUTOR_ACTIONS))
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ValueError("actions 必须是非空数组。")
    if any(not isinstance(a, str) for a in raw_actions):
        raise ValueError("actions 每一项必须是字符串。")
    unknown = [a for a in raw_actions if a not in EXECUTOR_ACTIONS]
    if unknown:
        raise ValueError(f"actions 含不在白名单内的动作：{', '.join(unknown)}")
    actions = [a for a in EXECUTOR_ACTIONS if a in set(raw_actions)]
    max_actions = obj.get("max_actions", TASK_DEFAULT_MAX_ACTIONS)
    if isinstance(max_actions, bool) or not isinstance(max_actions, int) or not (1 <= max_actions <= 100):
        raise ValueError("max_actions 必须是 1–100 的整数。")
    return {"task": task, "actions": actions, "max_actions": max_actions}


def _task_policy_from_row(ap) -> dict:
    try:
        raw = json.loads(ap["payload"] or "{}")
    except Exception as e:
        raise ValueError(f"任务授权策略不是有效 JSON：{e}")
    return normalize_task_policy(raw, ap["work_id"] or "")


def _task_usage(conn, ap_id: str) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS total,"
        " COALESCE(SUM(CASE WHEN status='queued' THEN 1 ELSE 0 END), 0) AS queued,"
        " COALESCE(SUM(CASE WHEN status IN ('running','succeeded','failed') THEN 1 ELSE 0 END), 0) AS executed"
        " FROM executor_runs WHERE approval_id=?",
        (ap_id,),
    ).fetchone()
    return {"total": int(row["total"]), "queued": int(row["queued"]), "executed": int(row["executed"])}


def validate_desktop_payload(action: str, payload: dict):
    """在排队前校验 desktop.* 动作参数，避免无效动作占用任务授权额度。"""
    if not isinstance(payload, dict):
        raise ValueError("动作参数 payload 必须是 JSON 对象。")
    if action == "desktop.screenshot":
        region = payload.get("region")
        if region is not None:
            if (not isinstance(region, list) or len(region) != 4
                    or any(isinstance(v, bool) or not isinstance(v, int) for v in region)):
                raise ValueError("desktop.screenshot 的 region 必须是四个整数 [left, top, right, bottom]。")
        return
    if action == "desktop.click":
        for key in ("x", "y"):
            v = payload.get(key)
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError(f"desktop.click 需要整数 {key}。")
        if payload.get("button", "left") not in ("left", "right", "middle"):
            raise ValueError("desktop.click 的 button 只能是 left / right / middle。")
        if "double" in payload and not isinstance(payload.get("double"), bool):
            raise ValueError("desktop.click 的 double 必须是布尔值。")
        return
    if action == "desktop.type_text":
        text = payload.get("text")
        if not isinstance(text, str):
            raise ValueError("desktop.type_text 需要字符串 text。")
        if len(text) > 2000:
            raise ValueError("desktop.type_text 的 text 过长（最多 2000 字符）。")
        return
    if action == "desktop.press_key":
        keys = payload.get("keys")
        if not isinstance(keys, str) or not (1 <= len(keys) <= 128):
            raise ValueError("desktop.press_key 需要 1–128 字符的字符串 keys。")
        return
    raise ValueError(f"动作 {action} 不在 ACC 本地执行器白名单中。")


def expire_approvals(conn) -> int:
    """把已过期的 pending 审批落为 expired，并关闭已过期但未关闭的 desktop.task 任务授权。"""
    rows = conn.execute(
        "SELECT * FROM approvals WHERE status='pending' AND expires_at IS NOT NULL"
    ).fetchall()
    n = 0
    for r in rows:
        if parse_iso_dt(r["expires_at"]) <= datetime.now(timezone.utc):
            conn.execute(
                "UPDATE approvals SET status='expired', decided_by='acc', decided_at=?, decision_note=? WHERE id=?",
                (now(), "expired automatically", r["id"]),
            )
            log(conn, "approval.expired", "acc", work_id=r["work_id"], attempt_id=r["attempt_id"],
                agent_id=r["agent_id"], payload={"approval": r["id"], "expires_at": r["expires_at"]})
            n += 1
    tasks = conn.execute(
        "SELECT * FROM approvals WHERE action=? AND status='approved' AND task_closed_at IS NULL"
        " AND expires_at IS NOT NULL",
        (TASK_ACTION,),
    ).fetchall()
    for r in tasks:
        if parse_iso_dt(r["expires_at"]) <= datetime.now(timezone.utc):
            ts = now()
            conn.execute(
                "UPDATE approvals SET status='expired', task_closed_at=?, task_close_reason=? WHERE id=?",
                (ts, "授权已过期", r["id"]),
            )
            conn.execute(
                "UPDATE executor_runs SET status='cancelled', error=?, ended_at=? WHERE approval_id=? AND status='queued'",
                ("任务授权已过期", ts, r["id"]),
            )
            log(conn, "approval.task_expired", "acc", work_id=r["work_id"], attempt_id=r["attempt_id"],
                agent_id=r["agent_id"], payload={"approval": r["id"], "expires_at": r["expires_at"]})
    return n


# --------------------------------------------------------------------------- #
# v0.4 移动审批桥：单次签名链接 + 本人审批
# --------------------------------------------------------------------------- #

def get_bridge_secret(conn) -> str:
    """取得本机 HMAC 密钥：优先环境变量；否则持久化在本地 ACC 库中。"""
    env = os.environ.get("ACC_BRIDGE_SECRET")
    if env:
        return env
    row = conn.execute("SELECT value FROM settings WHERE key='bridge_secret'").fetchone()
    if row and row["value"]:
        return row["value"]
    secret = secrets.token_hex(32)
    conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('bridge_secret',?)", (secret,))
    conn.commit()
    row = conn.execute("SELECT value FROM settings WHERE key='bridge_secret'").fetchone()
    return row["value"]


def _b64url_nopad(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def issue_approval_token(conn, ap, ttl_minutes: int = 60, note: str = ""):
    """为 pending 审批签发单次链接 token；token 不过期不消费，不可复用。"""
    if int(ttl_minutes) <= 0:
        raise ValueError("--ttl 必须是正整数（分钟）。")
    now_dt = datetime.now(timezone.utc)
    exp_dt = now_dt + timedelta(minutes=int(ttl_minutes))
    tid = "T-" + secrets.token_hex(6)
    nonce = secrets.token_urlsafe(18)
    payload = {
        "v": 1,
        "a": ap["id"],
        "t": tid,
        "n": nonce,
        "f": ap["fingerprint"],
        "e": int(exp_dt.timestamp()),
    }
    body = _b64url_nopad(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(get_bridge_secret(conn).encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    token = f"{body}.{sig}"
    expires_at = exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO approval_tokens(id, approval_id, nonce, fingerprint, issued_at, expires_at, channel, note)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (tid, ap["id"], nonce, ap["fingerprint"], now(), expires_at, "mobile", note),
    )
    log(conn, "approval.link_issued", "user", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
        agent_id=ap["agent_id"], payload={"approval": ap["id"], "token_id": tid, "expires_at": expires_at,
                                          "channel": "mobile"})
    return tid, token, expires_at


def verify_approval_token(conn, token: str):
    """校验签名、一次性、过期、审批状态与动作指纹；失败抛 ValueError。"""
    if not token or token.count(".") != 1:
        raise ValueError("审批链接格式无效。")
    body, sig = token.rsplit(".", 1)
    expected = hmac.new(get_bridge_secret(conn).encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise ValueError("审批链接签名无效。")
    try:
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
    except Exception:
        raise ValueError("审批链接内容无效。")
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise ValueError("审批链接版本无效。")
    tid = str(payload.get("t") or "")
    row = conn.execute("SELECT * FROM approval_tokens WHERE id=?", (tid,)).fetchone()
    if row is None:
        raise ValueError("审批链接不存在。")
    if row["approval_id"] != str(payload.get("a") or "") or row["nonce"] != str(payload.get("n") or ""):
        raise ValueError("审批链接与签发记录不一致。")
    if row["fingerprint"] != str(payload.get("f") or ""):
        raise ValueError("审批链接绑定的动作指纹不一致。")
    if row["used_at"]:
        raise ValueError(f"审批链接已在 {row['used_at']} 使用；批准是一次性的，请重新申请。")
    if parse_iso_dt(row["expires_at"]) <= datetime.now(timezone.utc):
        raise ValueError("审批链接已过期，请重新生成。")
    expire_approvals(conn)
    conn.commit()
    ap = conn.execute("SELECT * FROM approvals WHERE id=?", (row["approval_id"],)).fetchone()
    if ap is None:
        raise ValueError("审批不存在。")
    if ap["status"] != "pending":
        raise ValueError(f"审批 {ap['id']} 当前状态为 {ap['status']}，不能再通过链接决定。")
    if ap["fingerprint"] != row["fingerprint"]:
        raise ValueError("审批链接绑定的动作指纹与当前审批不一致（防止批准被套到另一个动作）。")
    return row, ap


def decide_approval(conn, ap_id: str, decision: str, by: str = "user", note: str = "",
                    fingerprint: str = None, via: str = "cli", token_id: str = None,
                    proof_type: str = None, proof_ref: str = None):
    """统一审批决定逻辑（CLI 与移动审批桥共用）；失败抛 ValueError。

    proof_type 区分用户来源证明强度，供审计与后续高风险策略使用：
    - user_cli：本机 CLI 由 user 直接决定；
    - mobile_link：移动审批链接（HMAC 签名 + 单次消费，token_id 记入 proof_ref）；
    - chat_reported：宿主 Agent 转述用户文字回复（未独立验证来源，不能等同于强证明）；
    - agent_reviewer：reviewer/both Agent 决定。
    """
    if decision not in ("approve", "reject"):
        raise ValueError("decision 只能是 approve 或 reject。")
    expire_approvals(conn)
    conn.commit()
    ap = conn.execute("SELECT * FROM approvals WHERE id=?", (ap_id,)).fetchone()
    if ap is None:
        raise ValueError(f"Approval 不存在：{ap_id}")
    if ap["status"] != "pending":
        raise ValueError(f"审批 {ap['id']} 当前状态为 {ap['status']}，只有 pending 才能决定。")
    if fingerprint and fingerprint != ap["fingerprint"]:
        raise ValueError(f"指纹不匹配：审批 {ap['id']} 绑定 {ap['fingerprint']}，收到 {fingerprint}；拒绝把这个决定套到另一个动作上。")
    by = by or "user"
    if by != "user":
        ag = conn.execute("SELECT * FROM agents WHERE id=?", (by,)).fetchone()
        if ag is None:
            raise ValueError(f"Agent 不存在：{by}")
        if by == ap["agent_id"] or by == ap["requested_by"]:
            raise ValueError(f"请求者/目标 Agent {by} 不能自己批准/拒绝自己的审批。")
        if ag["role"] not in ("reviewer", "both"):
            raise ValueError(f"审批人 {by} 的角色为 {ag['role']}，不是 reviewer/both。")
        if ap["risk"] == "high":
            raise ValueError("高风险审批只能由 user（手机/本人）决定，Agent 不能代批。")
    if not proof_type:
        if via == "mobile" and token_id:
            proof_type = "mobile_link"
        elif via == "chat":
            proof_type = "chat_reported"
        elif by == "user":
            proof_type = "user_cli"
        else:
            proof_type = "agent_reviewer"
    if proof_ref is None:
        proof_ref = token_id or ""
    status = "approved" if decision == "approve" else "rejected"
    cur = conn.execute(
        "UPDATE approvals SET status=?, decided_by=?, decided_at=?, decision_note=?,"
        " proof_type=?, proof_ref=? WHERE id=? AND status='pending'",
        (status, by, now(), note, proof_type, proof_ref, ap["id"]),
    )
    if cur.rowcount != 1:
        current = conn.execute("SELECT status FROM approvals WHERE id=?", (ap["id"],)).fetchone()
        raise ValueError(f"审批 {ap['id']} 已被并发处理为 {current['status'] if current else 'unknown'}，本次决定未生效。")
    log(conn, f"approval.{status}", by, work_id=ap["work_id"], attempt_id=ap["attempt_id"], agent_id=ap["agent_id"],
        payload={"approval": ap["id"], "decision": decision, "note": note, "fingerprint": ap["fingerprint"],
                 "via": via, "proof_type": proof_type, **({"proof_ref": proof_ref} if proof_ref else {}),
                 **({"token_id": token_id} if token_id else {})})
    return conn.execute("SELECT * FROM approvals WHERE id=?", (ap["id"],)).fetchone()


def get_row(conn, table: str, key: str, what: str) -> sqlite3.Row:
    """按主键取一行；不存在抛 ValueError（库函数语义，不退出进程）。"""
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (key,)).fetchone()
    if row is None:
        raise ValueError(f"{what} 不存在：{key}")
    return row


def check_fence(conn, attempt_id: str, fence: int, need_running: bool = True) -> sqlite3.Row:
    """校验 Attempt 的 fence 与运行状态；失败抛 ValueError（不退出进程）。"""
    a = get_row(conn, "attempts", attempt_id, "Attempt")
    if int(fence) != int(a["fence"]):
        raise ValueError(
            f"fence 不匹配：{attempt_id} 当前 fence={a['fence']}，收到 {fence}。"
            "拒绝迟到/过期写入（旧执行者不能覆盖新接手者）。"
        )
    if need_running and a["status"] != "running":
        raise ValueError(f"{attempt_id} 状态为 {a['status']}，不是在运行中的 Attempt，不能再写入。")
    return a


# --------------------------------------------------------------------------- #
# 输出格式
# --------------------------------------------------------------------------- #

def _artifact_status_label(x) -> str:
    v = x.get("verification") or "registered"
    if v == "verified":
        by = x.get("verified_by")
        return f"已核验{'·' + by if by else ''}"
    if v == "rejected":
        return "核验未通过"
    return "仅登记"


def render_handoff_md(h: sqlite3.Row) -> str:
    p = json.loads(h["payload"])
    w = p["work"]
    src = p["from"]
    dst = p["to"]
    lines = [
        f"# 交接包 {h['id']} · {w['id']} {w['title']}",
        "",
        f"- 交接：{src['agent']} / {src['attempt']}（{src['failure']}） → {dst['agent']}（新 Attempt，fence {p['fence']}）",
        f"- 工作项目标：{w['goal'] or '（未填写）'}",
        f"- 验收标准：{w['acceptance'] or '（未填写）'}",
        f"- 交接包状态：{h['status']}",
        f"- 代码基线（entry_commit）：{p.get('entry_commit') or '（未指定）'}",
        f"- 下一步动作（next_action）：{p.get('next_action') or '（见下方“建议下一步”）'}",
        f"- 验收命令（verify_cmd）：{p.get('verify_cmd') or '（未指定）'}",
        "",
    ]
    if p.get("acceptance_checks"):
        lines.append("## 验收细则（必须逐条满足）")
        lines += [f"- {x}" for x in p["acceptance_checks"]]
        lines.append("")
    if p.get("files_to_read"):
        lines.append("## 最小读取集")
        lines.append("- 只读以下文件及需要修改的目标：" + "、".join(f"`{x}`" for x in p["files_to_read"]))
        lines.append("")
    lines += [
        "## 已登记产物（登记 ≠ 已核验；已核验也仅代表该核验人当时的判断）",
    ]
    if p["facts"]:
        for f in p["facts"]:
            src_att = f.get("attempt") or "被动快照"
            lines.append(
                f"- [{_artifact_status_label(f)}] [{f['kind']}] `{f['locator']}` — {f['description'] or '（无说明）'}"
                f"（来源 {src_att}）"
            )
    else:
        lines.append("- （无已登记产物）")
    lines += ["", "## 上一执行者自述（未经核实）"]
    if p["self_reports"]:
        lines += [f"- {s}" for s in p["self_reports"]]
    else:
        lines.append("- （无）")
    lines += ["", "## ACC 推断"]
    lines += [f"- {s}" for s in p["inferences"]] if p["inferences"] else ["- （无）"]
    lines += ["", "## 未知 / 待核实"]
    lines += [f"- {s}" for s in p["unknowns"]] if p["unknowns"] else ["- （无）"]
    lines += ["", "## 建议下一步"]
    lines += [f"{i}. {s}" for i, s in enumerate(p["next_steps"], 1)] if p["next_steps"] else ["- （无）"]
    lines += ["", "## 不要重复做"]
    lines += [f"- {s}" for s in p["do_not_redo"]] if p["do_not_redo"] else ["- （无）"]
    if p.get("constraints"):
        lines += ["", "## 约束"] + [f"- {s}" for s in p["constraints"]]
    if p.get("decisions"):
        lines += ["", "## 已做决策"] + [f"- {s}" for s in p["decisions"]]
    lines += [
        "",
        "---",
        "接手者：先运行 `acc resume --work <W>` 拿到精简入口，再 `acc handoff ack`；完成后 `acc attempt complete`，验收由 `acc work accept/reject` 完成。",
    ]
    return "\n".join(lines)


def print_table(rows, headers):
    if not rows:
        print("（空）")
        return
    widths = [len(h) for h in headers]
    str_rows = []
    for r in rows:
        sr = [str(x) if x is not None else "" for x in r]
        str_rows.append(sr)
        for i, c in enumerate(sr):
            widths[i] = max(widths[i], len(c))
    print("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    for sr in str_rows:
        print("  ".join(sr[i].ljust(widths[i]) for i in range(len(headers))))


# --------------------------------------------------------------------------- #
# 命令实现
# --------------------------------------------------------------------------- #

def cmd_init(args):
    conn = connect()
    conn.commit()
    print(f"ACC 已初始化，数据库：{db_path()}")


def cmd_agent_add(args):
    conn = connect()
    if conn.execute("SELECT 1 FROM agents WHERE id=?", (args.id,)).fetchone():
        die(f"Agent 已存在：{args.id}")
    if args.node:
        get_row(conn, "nodes", args.node, "Node")
    conn.execute(
        "INSERT INTO agents(id, name, product, plan, managed_by, formats, role, capabilities, note, node_id, wake_command, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (args.id, args.name, args.product, args.plan, args.managed_by, args.formats, args.role,
         args.capabilities, args.note, args.node, args.wake_command, now()),
    )
    log(conn, "agent.registered", "user", agent_id=args.id,
        payload={"name": args.name, "plan": args.plan, "formats": args.formats, "role": args.role,
                 "capabilities": args.capabilities, "capabilities_source": "declared",
                 "node_id": args.node, "wake_configured": bool(args.wake_command)})
    conn.commit()
    print(f"已登记 Agent {args.id}（{args.name}，plan={args.plan}，formats={args.formats}，role={args.role}，capabilities={args.capabilities}）")
    if args.capabilities == "unknown":
        print("提示：能力默认 unknown；经真实 Adapter 验证后再用 `acc agent capabilities --id ... --capabilities ...` 声明。")


def cmd_agent_list(args):
    conn = connect()
    rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
    print_table(
        [[r["id"], r["name"], r["product"], r["plan"], r["managed_by"], r["formats"], r["role"],
          r["capabilities"], r["quota_state"], r["quota_reset_at"] or "", r["node_id"] or "",
          "yes" if r["wake_command"] else ""] for r in rows],
        ["id", "name", "product", "plan", "managed_by", "formats", "role", "capabilities", "quota_state", "quota_reset_at", "node", "wake_cfg"],
    )


def cmd_agent_capabilities(args):
    conn = connect()
    get_row(conn, "agents", args.id, "Agent")
    caps = args.capabilities.strip() or "unknown"
    conn.execute("UPDATE agents SET capabilities=? WHERE id=?", (caps, args.id))
    log(conn, "agent.capabilities_declared", "user", agent_id=args.id,
        payload={"capabilities": caps, "note": args.note,
                 "source": "declared_after_verification" if args.note else "declared"})
    conn.commit()
    print(f"Agent {args.id} 能力声明 → {caps}" + (f"（备注：{args.note}）" if args.note else ""))


def cmd_agent_quota(args):
    conn = connect()
    get_row(conn, "agents", args.id, "Agent")
    conn.execute(
        "UPDATE agents SET quota_state=?, quota_reset_at=COALESCE(?, quota_reset_at) WHERE id=?",
        (args.state, args.reset_at, args.id),
    )
    log(conn, "agent.quota_updated", "user", agent_id=args.id,
        payload={"state": args.state, "reset_at": args.reset_at, "note": args.note})
    conn.commit()
    print(f"Agent {args.id} 配额状态 → {args.state}" + (f"（重置时间：{args.reset_at}）" if args.reset_at else ""))


def cmd_agent_wake_config(args):
    conn = connect()
    ag = get_row(conn, "agents", args.id, "Agent")
    if args.clear:
        cmd = None
    elif args.command:
        cmd = args.command
    else:
        die("需要 --command \"...\" 或 --clear。")
    conn.execute("UPDATE agents SET wake_command=? WHERE id=?", (cmd, ag["id"]))
    log(conn, "agent.wake_configured", "user", agent_id=ag["id"],
        payload={"command": cmd, "cleared": bool(args.clear)})
    conn.commit()
    if cmd:
        print(f"Agent {ag['id']} 唤醒命令已配置（仅由用户配置；wake 请求方不能内联传入命令）。")
    else:
        print(f"Agent {ag['id']} 唤醒命令已清除。")


# --------------------------------------------------------------------------- #
# v0.5.1：本机 Agent 应用盘点（agent discover）
# 参考开源注册表（CC Switch 的注册表/进程/配置目录探测、OpenAgents registry 的
# 安装与校验描述、ACP registry 的 agent 标识）做本地只读发现与幂等登记：
# - 只登记发现的已安装应用；仅剩配置目录的记为 config-only，不写入。
# - 新 Agent 的能力保持 unknown、wake_command 保持空；不声称已接 ACP/MCP Adapter。
# - 已存在的 Agent 只补全空 product/node 与发现备注，不覆盖 role/capabilities/wake/formats。
# --------------------------------------------------------------------------- #

LOCAL_AGENT_CATALOG = (
    {
        "id": "doubao", "name": "豆包", "product": "Doubao", "category": "desktop-assistant",
        "role": "reviewer", "formats": "skill",
        "registry": r"^豆包(?:\s|$)", "exe": r"(?:^|[\\/])Doubao\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%LOCALAPPDATA%\\Doubao", "%APPDATA%\\Doubao"),
    },
    {
        "id": "workbuddy", "name": "WorkBuddy", "product": "WorkBuddy", "category": "desktop-agent",
        "role": "executor", "formats": "manual",
        "registry": r"^WorkBuddy(?!\s*AI)(?:\s|$)", "exe": r"(?:^|[\\/])WorkBuddy(?:-app)?\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.workbuddy", "%LOCALAPPDATA%\\WorkBuddy", "%APPDATA%\\WorkBuddy"),
    },
    {
        "id": "workbuddy-ai", "name": "WorkBuddy AI", "product": "WorkBuddy AI", "category": "desktop-agent",
        "role": "executor", "formats": "manual",
        "registry": r"^WorkBuddy\s+AI(?:\s|$)", "exe": r"(?:^|[\\/])WorkBuddyAI(?:-app)?\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.workbuddy-ai", "%APPDATA%\\WorkBuddy AI"),
    },
    {
        "id": "trae-cn", "name": "TRAE CN", "product": "TRAE CN", "category": "ai-ide",
        "role": "executor", "formats": "manual",
        "registry": r"^TRAE CN(?:\s|\()", "exe": r"(?:^|[\\/])Trae CN\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.trae-cn", "%APPDATA%\\Trae CN"),
    },
    {
        "id": "cursor", "name": "Cursor", "product": "Cursor", "category": "ai-ide",
        "role": "executor", "formats": "manual",
        "registry": r"^Cursor(?:\s+\(User\))?(?:\s|$)", "exe": r"(?:^|[\\/])Cursor\.exe$",
        "cli": ("cursor",), "known_paths": (), "probe_version": True,
        "config_dirs": ("%USERPROFILE%\\.cursor", "%LOCALAPPDATA%\\Cursor", "%APPDATA%\\Cursor"),
    },
    {
        "id": "qoder", "name": "Qoder", "product": "Qoder", "category": "ai-ide",
        "role": "executor", "formats": "manual",
        "registry": r"^Qoder(?!\s*CN)(?:\s|$)", "exe": r"(?:^|[\\/])Qoder\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.qoder", "%LOCALAPPDATA%\\Qoder", "%APPDATA%\\Qoder", "%APPDATA%\\com.qoder.app.stable"),
    },
    {
        "id": "qoder-cn", "name": "Qoder CN", "product": "Qoder CN", "category": "ai-ide",
        "role": "executor", "formats": "manual",
        "registry": r"^Qoder\s+CN(?:\s|$)", "exe": r"(?:^|[\\/])Qoder CN\.exe$",
        "install_exe": ("Qoder CN.exe",),
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.qoder-cn", "%LOCALAPPDATA%\\Qoder CN", "%APPDATA%\\com.qodercn.app.stable"),
    },
    {
        "id": "zcode", "name": "ZCode", "product": "ZCode", "category": "ai-ide",
        "role": "executor", "formats": "manual",
        "registry": r"^ZCode(?:\s|$)", "exe": r"(?:^|[\\/])ZCode\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.zcode", "%APPDATA%\\ZCode"),
    },
    {
        "id": "qianwen", "name": "千问", "product": "Qianwen", "category": "desktop-assistant",
        "role": "executor", "formats": "manual",
        "registry": r"^千问(?:\s|$)", "exe": r"(?:^|[\\/])qianwen\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.qwen-agent", "%LOCALAPPDATA%\\Qianwen"),
    },
    {
        "id": "deepseek-harness", "name": "DeepSeek Harness", "product": "DeepSeek Harness", "category": "coding-agent",
        "role": "executor", "formats": "manual",
        "registry": r"^DeepSeek Harness(?:\s|$)", "exe": r"(?:^|[\\/])DeepSeek Harness\.exe$",
        "cli": ("dsh",), "known_paths": (), "probe_version": True,
        "config_dirs": ("%USERPROFILE%\\.dsh", "%APPDATA%\\@deepseek-ai"),
    },
    {
        "id": "hireme", "name": "HireMe AI", "product": "HireMe AI", "category": "job-assistant",
        "role": "executor", "formats": "manual",
        "registry": r"^HireMe AI(?:\s|$)", "exe": r"(?:^|[\\/])HireMe AI\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%LOCALAPPDATA%\\@hiremedesktop-updater", "%APPDATA%\\@hireme"),
    },
    {
        "id": "claude-code", "name": "Claude Code", "product": "Claude Code", "category": "coding-agent",
        "role": "executor", "formats": "manual",
        "registry": r"^Claude Code(?:\s|$)", "exe": r"(?:^|[\\/])claude\.exe$",
        "cli": ("claude",), "known_paths": (
            "%LOCALAPPDATA%\\Programs\\ClaudeCode\\claude.exe",
            "%ProgramFiles%\\ClaudeCode\\claude.exe",
        ), "probe_version": True,
        "config_dirs": ("%USERPROFILE%\\.claude",),
    },
    {
        "id": "codex", "name": "Codex", "product": "Codex CLI", "category": "coding-agent",
        "role": "executor", "formats": "manual",
        "registry": r"^Codex(?:\s|$)", "exe": r"(?:^|[\\/])codex\.exe$",
        "cli": ("codex",), "known_paths": (
            "%USERPROFILE%\\.codex\\plugins\\.plugin-appserver\\codex.exe",
        ), "probe_version": True,
        "config_dirs": ("%USERPROFILE%\\.codex",),
    },
    {
        "id": "microsoft-copilot", "name": "Microsoft Copilot", "product": "Microsoft Copilot", "category": "desktop-assistant",
        "role": "executor", "formats": "manual",
        "registry": r"^Copilot(?:\s|$)", "exe": r"(?:^|[\\/])copilotapp\.exe$",
        "cli": (), "known_paths": (), "probe_version": False,
        "config_dirs": ("%USERPROFILE%\\.copilot", "%LOCALAPPDATA%\\copilot"),
    },
)


def _local_path(value):
    return os.path.normpath(os.path.expanduser(os.path.expandvars(str(value))))


def _norm_local_path(value):
    return os.path.normcase(_local_path(value))


def _extract_icon_exe(value):
    text = (value or "").strip().strip('"')
    if not text:
        return ""
    text = re.sub(r",\s*-?\d+\s*$", "", text).strip().strip('"')
    return text if text.lower().endswith((".exe", ".cmd", ".bat")) else ""


def _collect_windows_registry():
    if os.name != "nt":
        return []
    import winreg
    entries = []
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, base in roots:
        try:
            base_key = winreg.OpenKey(hive, base)
        except OSError:
            continue
        with base_key:
            index = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(base_key, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(base_key, sub_name) as sub:
                        def val(name):
                            try:
                                return winreg.QueryValueEx(sub, name)[0]
                            except OSError:
                                return ""
                        display = val("DisplayName")
                        if display:
                            entries.append({
                                "name": display,
                                "version": val("DisplayVersion"),
                                "install_location": val("InstallLocation"),
                                "icon": val("DisplayIcon"),
                            })
                except OSError:
                    continue
    return entries


def _collect_windows_process_paths():
    if os.name != "nt":
        return []
    script = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
              "Get-Process -ErrorAction SilentlyContinue | ForEach-Object { $_.Path } | "
              "Where-Object { $_ } | Sort-Object -Unique")
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in (p.stdout or "").splitlines() if line.strip()]


def _probe_cli_version(path):
    if not path or not os.path.isfile(path):
        return ""
    suffix = os.path.splitext(path)[1].lower()
    cmd = ["cmd", "/c", path, "--version"] if suffix in (".cmd", ".bat") else [path, "--version"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=6)
    except (OSError, subprocess.SubprocessError):
        return ""
    text = (p.stdout or "") + "\n" + (p.stderr or "")
    m = re.search(r"\d+\.\d+(?:\.\d+)*(?:-[0-9A-Za-z.-]+)?", text)
    return m.group(0) if m else ""


def _collect_local_agent_snapshot():
    cli = {}
    extra_paths = []
    existing_dirs = []
    entry_targets = {}
    for entry in LOCAL_AGENT_CATALOG:
        target = None
        for name in entry["cli"]:
            if name not in cli:
                resolved = shutil.which(name)
                if resolved:
                    cli[name] = os.path.normpath(resolved)
            if cli.get(name) and target is None:
                target = cli[name]
        for pattern in entry["known_paths"]:
            expanded = _local_path(pattern)
            if os.path.isfile(expanded):
                if expanded not in extra_paths:
                    extra_paths.append(expanded)
                if target is None:
                    target = expanded
        for pattern in entry["config_dirs"]:
            expanded = _local_path(pattern)
            if os.path.isdir(expanded) and expanded not in existing_dirs:
                existing_dirs.append(expanded)
        if entry.get("probe_version") and target:
            entry_targets[entry["id"]] = target
    versions = {}
    for entry_id, target in entry_targets.items():
        version = _probe_cli_version(target)
        if version:
            versions[entry_id] = version
    return {
        "platform": "windows" if os.name == "nt" else sys.platform,
        "registry": _collect_windows_registry(),
        "processes": _collect_windows_process_paths(),
        "cli": cli,
        "extra_paths": extra_paths,
        "existing_dirs": existing_dirs,
        "versions": versions,
    }


def _match_local_agents(entry, snapshot):
    evidence = []
    registry_exes = []
    process_exes = []
    extra_exes = []
    cli_paths = []
    registry_versions = []
    config_hits = []

    for reg in snapshot.get("registry", []) or []:
        name = str(reg.get("name") or "")
        pattern = entry.get("registry")
        if pattern and re.search(pattern, name, re.I):
            version = str(reg.get("version") or "")
            label = name if version and version in name else (name + (f" {version}" if version else ""))
            evidence.append("registry:" + label)
            if version:
                registry_versions.append(version)
            exe = _extract_icon_exe(reg.get("icon") or reg.get("display_icon") or "")
            if not exe:
                icon_path = str(reg.get("icon") or reg.get("display_icon") or "").strip().strip('"')
                icon_dir = os.path.dirname(re.sub(r",\s*-?\d+\s*$", "", icon_path)) if icon_path else ""
                bases = [str(reg.get("install_location") or "").strip().strip('"'), icon_dir]
                for base in bases:
                    if not base:
                        continue
                    for exe_name in entry.get("install_exe", ()):
                        candidate = os.path.join(base, exe_name)
                        if os.path.isfile(candidate):
                            exe = os.path.normpath(candidate)
                            break
                    if exe:
                        break
            if exe:
                registry_exes.append(exe)

    exe_pattern = entry.get("exe")
    for path in snapshot.get("processes", []) or []:
        if exe_pattern and re.search(exe_pattern, str(path), re.I):
            evidence.append("process:" + str(path))
            process_exes.append(str(path))
    for path in snapshot.get("extra_paths", []) or []:
        if exe_pattern and re.search(exe_pattern, str(path), re.I):
            evidence.append("path:" + str(path))
            extra_exes.append(str(path))
    for name in entry.get("cli", ()):
        path = (snapshot.get("cli") or {}).get(name)
        if path:
            evidence.append(f"cli:{name} -> {path}")
            cli_paths.append(str(path))

    existing = {_norm_local_path(p) for p in snapshot.get("existing_dirs", []) or []}
    for pattern in entry.get("config_dirs", ()):
        expanded = _local_path(pattern)
        if _norm_local_path(expanded) in existing and expanded not in config_hits:
            config_hits.append(expanded)
            evidence.append("config:" + expanded)

    runtime = bool(registry_exes or process_exes or extra_exes or cli_paths
                   or any(e.startswith("registry:") for e in evidence))
    if not runtime and not config_hits:
        return None

    def pick_exe(candidates):
        for p in candidates:
            if re.search(r"[\\/]versions[\\/][^\\/]+[\\/]", str(p), re.I):
                return str(p)
        return str(candidates[0]) if candidates else ""

    ordered_exes = process_exes + registry_exes + extra_exes
    executable = pick_exe(ordered_exes)
    primary_cli = cli_paths[0] if cli_paths else ""

    path_version = ""
    for p in ordered_exes:
        m = re.search(r"[\\/]versions[\\/]([^\\/]+)[\\/]", str(p), re.I)
        if m:
            path_version = m.group(1)
            break
    versions = snapshot.get("versions") or {}
    version = path_version or (registry_versions[0] if registry_versions else "") or versions.get(entry["id"], "")
    if not version:
        for p in ordered_exes:
            if os.path.isfile(p) and os.name == "nt":
                # 只作为展示兜底；不改变任何校验/能力声明
                try:
                    import subprocess as _sp
                    out = _sp.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                         f"(Get-Item -LiteralPath '{p.replace(chr(39), chr(39)*2)}').VersionInfo.ProductVersion"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                    ).stdout.strip()
                    m = re.search(r"\d+\.\d+(?:\.\d+)*(?:-[0-9A-Za-z.-]+)?", out)
                    if m:
                        version = m.group(0)
                        break
                except (OSError, subprocess.SubprocessError):
                    pass

    return {
        "id": entry["id"],
        "name": entry["name"],
        "product": entry["product"],
        "category": entry["category"],
        "role": entry["role"],
        "formats": entry["formats"],
        "version": version or "",
        "runtime": runtime,
        "executable": executable,
        "cli": primary_cli,
        "config_dirs": config_hits,
        "evidence": evidence,
    }


def discover_local_agents(snapshot):
    found = []
    for entry in LOCAL_AGENT_CATALOG:
        matched = _match_local_agents(entry, snapshot)
        if matched:
            found.append(matched)
    found.sort(key=lambda x: x["id"])
    return found


def _merge_discovery_note(existing_note, discovery_note):
    marker = "【本地发现】"
    existing_note = existing_note or ""
    if marker in existing_note:
        prefix = existing_note.split(marker, 1)[0]
    elif existing_note.strip():
        prefix = existing_note.rstrip("；; ") + "；"
    else:
        prefix = ""
    return prefix + marker + discovery_note


def _discovery_note(item):
    brief = []
    if item["executable"]:
        brief.append("程序=" + item["executable"])
    if item["cli"]:
        brief.append("CLI=" + item["cli"])
    if item["config_dirs"]:
        brief.append("配置=" + "、".join(item["config_dirs"]))
    brief.append("版本=" + (item["version"] or "未知"))
    return "；".join(brief)


def cmd_agent_discover(args):
    if args.snapshot:
        try:
            snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            die(f"读取快照失败：{exc}")
    else:
        snapshot = _collect_local_agent_snapshot()
    results = discover_local_agents(snapshot)

    if not args.register:
        for item in results:
            item["registration"] = "dry_run"
    else:
        conn = connect()
        if args.node:
            get_row(conn, "nodes", args.node, "Node")
        existing_rows = {r["id"]: r for r in conn.execute("SELECT * FROM agents").fetchall()}
        for item in results:
            if not item["runtime"]:
                item["registration"] = "skipped_config_only"
                continue
            row = existing_rows.get(item["id"])
            note = _merge_discovery_note(row["note"] if row else None, _discovery_note(item))
            if row:
                updates = {}
                if not (row["product"] or "").strip() and item["product"]:
                    updates["product"] = item["product"]
                if args.node and not row["node_id"]:
                    updates["node_id"] = args.node
                if note != (row["note"] or ""):
                    updates["note"] = note
                if updates:
                    sets = ", ".join(f"{k}=?" for k in updates)
                    conn.execute(f"UPDATE agents SET {sets} WHERE id=?", (*updates.values(), item["id"]))
                    log(conn, "agent.discovered", "user", agent_id=item["id"],
                        payload={"updated_fields": sorted(updates), "version": item["version"],
                                 "executable": item["executable"], "evidence": item["evidence"]})
                    item["registration"] = "updated"
                else:
                    item["registration"] = "unchanged"
            else:
                conn.execute(
                    "INSERT INTO agents(id, name, product, plan, managed_by, formats, role, capabilities, note, node_id, wake_command, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (item["id"], item["name"], item["product"], "free", "user", item["formats"],
                     item["role"], "unknown", note, args.node, None, now()),
                )
                log(conn, "agent.registered", "user", agent_id=item["id"],
                    payload={"name": item["name"], "product": item["product"], "plan": "free",
                             "formats": item["formats"], "role": item["role"], "capabilities": "unknown",
                             "capabilities_source": "local_discovery_default", "node_id": args.node,
                             "wake_configured": False, "version": item["version"],
                             "executable": item["executable"], "evidence": item["evidence"]})
                item["registration"] = "new"
        conn.commit()
        conn.close()

    if args.json:
        summary = {
            "discovered": len(results),
            "runtime": sum(1 for r in results if r["runtime"]),
            "config_only": sum(1 for r in results if not r["runtime"]),
        }
        for key in ("new", "updated", "unchanged", "skipped_config_only"):
            if any(r.get("registration") == key for r in results):
                summary[key] = sum(1 for r in results if r.get("registration") == key)
        print(json.dumps({"platform": snapshot.get("platform", ""), "node": args.node,
                          "agents": results, "summary": summary}, ensure_ascii=False, indent=2))
        return

    rows = []
    labels = {"dry_run": "待登记", "new": "新增", "updated": "已更新", "unchanged": "已存在",
              "skipped_config_only": "仅配置(跳过)"}
    for item in results:
        sources = ",".join(sorted({e.split(":", 1)[0] for e in item["evidence"]}))
        rows.append([item["id"], item["name"], item["version"] or "—", item["category"],
                     sources, labels.get(item["registration"], item["registration"])])
    print_table(rows, ["id", "name", "version", "category", "sources", "status"])
    runtime_count = sum(1 for r in results if r["runtime"])
    print(f"共发现 {len(results)} 个本机 Agent 应用（可运行 {runtime_count}，仅配置 {len(results)-runtime_count}）。")
    if args.register:
        counts = {}
        for item in results:
            counts[item["registration"]] = counts.get(item["registration"], 0) + 1
        print("登记结果：" + "，".join(f"{labels.get(k, k)} {v}" for k, v in counts.items() if k != "dry_run") + "。")
        print("提示：新登记 Agent 能力保持 unknown、wake_command 为空；经真实 Adapter 验证后再声明。")
    else:
        print("未写入数据库；加 --register --node sora 登记。")


# --------------------------------------------------------------------------- #
# v0.2：Node / Approval / Wake（远程宿主、审批中介、唤醒适配器）
# --------------------------------------------------------------------------- #

def cmd_node_register(args):
    conn = connect()
    if conn.execute("SELECT 1 FROM nodes WHERE id=?", (args.id,)).fetchone():
        die(f"Node 已存在：{args.id}")
    conn.execute(
        "INSERT INTO nodes(id, name, platform, endpoint, status, capabilities, note, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (args.id, args.name, args.platform, args.endpoint, "unknown", args.capabilities, args.note, now()),
    )
    log(conn, "node.registered", "user", payload={"node": args.id, "name": args.name,
        "platform": args.platform, "endpoint": args.endpoint, "capabilities": args.capabilities})
    conn.commit()
    print(f"已登记 Node {args.id}（{args.name}，platform={args.platform or '未指定'}，status=unknown）")
    print(f"下一步：acc node heartbeat --id {args.id} 标记在线并刷新 last_seen_at；acc node bind --node {args.id} --agent <A> 绑定宿主 Agent。")


def cmd_node_list(args):
    conn = connect()
    rows = conn.execute(
        "SELECT n.*, (SELECT COUNT(*) FROM agents a WHERE a.node_id = n.id) AS agent_count"
        " FROM nodes n ORDER BY n.id"
    ).fetchall()
    print_table(
        [[r["id"], r["name"], r["platform"] or "", r["status"], r["last_seen_at"] or "",
          r["agent_count"], r["endpoint"] or ""] for r in rows],
        ["id", "name", "platform", "status", "last_seen_at", "agents", "endpoint"],
    )


def cmd_node_show(args):
    conn = connect()
    n = get_row(conn, "nodes", args.id, "Node")
    print(f"Node {n['id']}  {n['name']}  [{n['status']}]")
    print(f"  platform：{n['platform'] or '（未指定）'}")
    print(f"  endpoint：{n['endpoint'] or '（未指定）'}")
    print(f"  capabilities：{n['capabilities'] or '（未指定）'}")
    print(f"  last_seen_at：{n['last_seen_at'] or '（尚未心跳）'}")
    if n["note"]:
        print(f"  note：{n['note']}")
    agents = conn.execute("SELECT id, name, role, capabilities, quota_state FROM agents WHERE node_id=? ORDER BY id", (n["id"],)).fetchall()
    print("  绑定 Agent：" + ("（无）" if not agents else ""))
    for a in agents:
        print(f"    {a['id']}  {a['name']}  role={a['role']}  capabilities={a['capabilities']}  quota={a['quota_state']}")
    wakes = conn.execute("SELECT * FROM wakes WHERE node_id=? ORDER BY id DESC LIMIT 5", (n["id"],)).fetchall()
    print("  最近唤醒：" + ("（无）" if not wakes else ""))
    for w in wakes:
        print(f"    {w['id']}  [{w['status']}]  agent={w['agent_id']}  work={w['work_id'] or '-'}  approval={w['approval_id'] or '-'}")


def cmd_node_heartbeat(args):
    conn = connect()
    n = get_row(conn, "nodes", args.id, "Node")
    status = args.status or "online"
    conn.execute(
        "UPDATE nodes SET status=?, last_seen_at=?, note=COALESCE(?, note) WHERE id=?",
        (status, now(), args.note, n["id"]),
    )
    log(conn, "node.heartbeat", args.actor, agent_id=args.actor if args.actor != "user" else None,
        payload={"node": n["id"], "status": status, "note": args.note})
    conn.commit()
    print(f"Node {n['id']} 心跳已记录：status={status}，last_seen_at={now()}")


def cmd_node_bind(args):
    conn = connect()
    n = get_row(conn, "nodes", args.node, "Node")
    a = get_row(conn, "agents", args.agent, "Agent")
    conn.execute("UPDATE agents SET node_id=? WHERE id=?", (n["id"], a["id"]))
    log(conn, "node.agent_bound", "user", agent_id=a["id"], payload={"node": n["id"], "agent": a["id"]})
    conn.commit()
    print(f"Agent {a['id']} 已绑定到 Node {n['id']}（{n['name']}）。")


def _approval_expired(ap) -> bool:
    return bool(ap["expires_at"] and parse_iso_dt(ap["expires_at"]) <= datetime.now(timezone.utc))


def cmd_approval_request(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    ag = get_row(conn, "agents", args.agent, "Agent")
    attempt_id = None
    if args.attempt:
        if args.fence is None:
            die("--attempt 需要同时提供 --fence，确保是当前运行中的 Attempt 在请求审批。")
        a = check_fence(conn, args.attempt, args.fence)
        if a["work_id"] != w["id"]:
            die(f"Attempt {a['id']} 不属于工作项 {w['id']}。")
        if a["agent_id"] != ag["id"]:
            die(f"Attempt {a['id']} 的 agent 是 {a['agent_id']}，与 --agent {ag['id']} 不一致。")
        attempt_id = a["id"]
    elif args.fence is not None:
        die("--fence 只能与 --attempt 一起使用。")
    expires_at = args.expires_at
    if expires_at:
        if parse_iso_dt(expires_at) <= datetime.now(timezone.utc):
            die("--expires-at 必须晚于当前时间。")
    requested_by = args.requested_by or ag["id"]
    if args.requested_by:
        get_row(conn, "agents", args.requested_by, "请求 Agent")
    raw_payload = None
    if getattr(args, "payload", None) is not None:
        try:
            raw_payload = json.loads(args.payload)
        except Exception as e:
            die(f"--payload 不是有效 JSON：{e}")
        if not isinstance(raw_payload, dict):
            die("--payload 必须是 JSON 对象（dict）。")
    payload = None
    policy = None
    if args.action.startswith("desktop."):
        if args.action != TASK_ACTION:
            die(
                "desktop.* 授权已改为任务级：请使用 --action desktop.task "
                "一次申请整个任务，再用 acc executor act --approval <AP> 提交任务内动作。"
            )
        try:
            policy = normalize_task_policy(raw_payload, w["title"])
        except ValueError as e:
            die(f"--payload 无效：{e}")
        payload = canonical_payload(policy)
        if not expires_at:
            expires_at = (datetime.now(timezone.utc) + timedelta(minutes=TASK_DEFAULT_TTL_MINUTES)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
    elif raw_payload is not None:
        payload = canonical_payload(raw_payload)
    if payload and args.fingerprint:
        die("带 --payload 的审批必须由系统计算指纹，不能手填 --fingerprint。")
    fp = args.fingerprint or approval_fingerprint(
        w["id"], attempt_id, ag["id"], args.action, args.scope, args.risk, expires_at, payload
    )
    auto_grant = None
    if getattr(args, "auto_grant", False):
        try:
            gmod = _import_v06("acc_grants")
            gws = gmod.guess_workspace(raw_payload, args.scope)
            cres = gmod.check_grant(conn, ag["id"], args.action, workspace=gws,
                                    path=gws, consume=True)
        except Exception as e:
            cres = {"allowed": False, "reason": f"grant_check_error:{e}"}
        if cres.get("allowed"):
            auto_grant = cres
    apid = next_id(conn, "approvals", "AP")
    if auto_grant:
        g = auto_grant["grant"]
        by = f"grant:{g['id']}"
        conn.execute(
            "INSERT INTO approvals(id, work_id, attempt_id, agent_id, action, scope, payload, risk, fingerprint,"
            " status, expires_at, note, requested_by, created_at, decided_by, decided_at, decision_note,"
            " proof_type, proof_ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (apid, w["id"], attempt_id, ag["id"], args.action, args.scope, payload, args.risk, fp,
             "approved", expires_at, args.note, requested_by, now(), by, now(),
             f"auto-granted by {g['id']}", "scoped_grant", g["id"]),
        )
        log(conn, "approval.requested", requested_by, work_id=w["id"], attempt_id=attempt_id, agent_id=ag["id"],
            payload={"approval": apid, "action": args.action, "scope": args.scope, "risk": args.risk,
                     "fingerprint": fp, "expires_at": expires_at, "note": args.note,
                     "payload": payload, "auto_grant": g["id"]})
        log(conn, "approval.approved", by, work_id=w["id"], attempt_id=attempt_id, agent_id=ag["id"],
            payload={"approval": apid, "decision": "approve", "fingerprint": fp, "via": "grant",
                     "proof_type": "scoped_grant", "proof_ref": g["id"], "grant_id": g["id"],
                     "remaining_runs": g.get("remaining_runs"),
                     "remaining_spend_usd": g.get("remaining_spend_usd")})
        conn.commit()
        print(f"已提交审批 {apid}：{ag['id']} 请求 [{args.risk}] {args.action}（scope={args.scope}）")
        print(f"  已由作用域授权 {g['id']} 自动批准（命中 {g['action']} @ {g['workspace']}）；已扣减 1 次")
        if g.get("remaining_runs") is not None:
            print(f"  剩余次数：{g['remaining_runs']}")
        if g.get("remaining_spend_usd") is not None:
            print(f"  剩余额度：{g['remaining_spend_usd']}")
        print(f"  fingerprint={fp}；approval 状态=approved")
        return
    conn.execute(
        "INSERT INTO approvals(id, work_id, attempt_id, agent_id, action, scope, payload, risk, fingerprint,"
        " status, expires_at, note, requested_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (apid, w["id"], attempt_id, ag["id"], args.action, args.scope, payload, args.risk, fp,
         "pending", expires_at, args.note, requested_by, now()),
    )
    log(conn, "approval.requested", requested_by, work_id=w["id"], attempt_id=attempt_id, agent_id=ag["id"],
        payload={"approval": apid, "action": args.action, "scope": args.scope, "risk": args.risk,
                 "fingerprint": fp, "expires_at": expires_at, "note": args.note,
                 "payload": payload})
    conn.commit()
    print(f"已提交审批 {apid}：{ag['id']} 请求 [{args.risk}] {args.action}（scope={args.scope}）")
    if policy:
        print(f"  task={policy['task']}")
        print(f"  actions={','.join(policy['actions'])}；max_actions={policy['max_actions']}（一次任务授权覆盖整个任务）")
        node_id = (args.scope or "").split(":", 1)[0].strip()
        if (_setting_get(conn, "executor_enrolled_node") == node_id
                and _pid_alive(_setting_get(conn, "executor_serve_pid"))):
            print("  桌面执行器：已就绪。")
        else:
            print("  桌面执行器：尚未就绪；用户在本会话/移动端回复「批准」后，ACC 会自动登记 Node、完成 PC 一次性授权"
                  "并后台启动执行器（无需再到 PC 确认）。")
    elif payload:
        print(f"  payload={payload}")
    print(f"  fingerprint={fp}；状态=pending" + (f"；过期时间={expires_at}" if expires_at else "（不过期）"))
    if args.risk == "high":
        print("  高风险审批只能由 user 决定。")
    print(f"  决定：acc approval decide --id {apid} --decision approve|reject --by user --fingerprint {fp}")


def cmd_approval_list(args):
    conn = connect()
    expire_approvals(conn)
    conn.commit()
    sql = "SELECT * FROM approvals WHERE 1=1"
    params = []
    if args.work:
        sql += " AND work_id=?"
        params.append(args.work)
    if args.status and args.status != "all":
        sql += " AND status=?"
        params.append(args.status)
    sql += " ORDER BY id"
    rows = conn.execute(sql, params).fetchall()
    print_table(
        [[r["id"], r["work_id"], r["agent_id"], r["risk"], r["status"], r["action"], r["scope"],
          r["expires_at"] or "", r["fingerprint"]] for r in rows],
        ["id", "work", "agent", "risk", "status", "action", "scope", "expires_at", "fingerprint"],
    )


def cmd_approval_show(args):
    conn = connect()
    expire_approvals(conn)
    conn.commit()
    ap = get_row(conn, "approvals", args.id, "Approval")
    print(f"Approval {ap['id']}  [{ap['status']}]")
    print(f"  work：{ap['work_id'] or '（无）'}；attempt：{ap['attempt_id'] or '（无）'}；agent：{ap['agent_id']}")
    print(f"  action：{ap['action']}")
    print(f"  scope：{ap['scope']}")
    task_policy = None
    if ap["action"] == TASK_ACTION and ap["payload"]:
        try:
            task_policy = _task_policy_from_row(ap)
        except ValueError as e:
            print(f"  task：无法解析（{e}）")
        if task_policy:
            print(f"  task：{task_policy['task']}")
            print(f"  授权动作：{', '.join(task_policy['actions'])}；最多执行：{task_policy['max_actions']} 个动作")
            usage = _task_usage(conn, ap["id"])
            print(f"  动作进度：共 {usage['total']}/{task_policy['max_actions']}（排队 {usage['queued']}，已结束 {usage['executed']}）")
        if ap["task_closed_at"]:
            print(f"  任务授权关闭：{ap['task_closed_at']}；原因：{ap['task_close_reason'] or '-'}")
    elif ap["payload"]:
        print(f"  payload：{ap['payload']}")
    print(f"  risk：{ap['risk']}；fingerprint：{ap['fingerprint']}")
    print(f"  expires_at：{ap['expires_at'] or '（不过期）'}")
    print(f"  requested_by：{ap['requested_by']}；created_at：{ap['created_at']}")
    if ap["note"]:
        print(f"  note：{ap['note']}")
    if ap["decided_by"]:
        print(f"  decided_by：{ap['decided_by']}；decided_at：{ap['decided_at']}；decision_note：{ap['decision_note'] or ''}")
        proof_type = ap["proof_type"] if "proof_type" in ap.keys() else None
        proof_ref = ap["proof_ref"] if "proof_ref" in ap.keys() else None
        if proof_type:
            print(f"  proof_type：{proof_type}" + (f"；proof_ref：{proof_ref}" if proof_ref else ""))
    if ap["consumed_at"]:
        print(f"  consumed_at：{ap['consumed_at']}；consumed_by：{ap['consumed_by'] or '-'}（一次性批准已使用）")
    if ap["action"] == TASK_ACTION and ap["status"] == "approved" and not ap["task_closed_at"]:
        print(f"  任务内动作：acc executor act --approval {ap['id']} --action desktop.click --payload '{{\"x\":100,\"y\":200}}'")
        print(f"  任务结束：acc approval close --id {ap['id']} --reason '任务完成'")
    if ap["status"] == "pending":
        active_links = conn.execute(
            "SELECT COUNT(*) FROM approval_tokens WHERE approval_id=? AND used_at IS NULL AND expires_at > ?",
            (ap["id"], now()),
        ).fetchone()[0]
        print(f"  会话审批：运行 acc approval ask --id {ap['id']} 生成给用户的文字授权请求；有效移动审批链接：{active_links} 条（备选）")


def cmd_approval_decide(args):
    conn = connect()
    try:
        ap = decide_approval(conn, args.id, args.decision, args.by or "user", args.note or "", args.fingerprint)
    except ValueError as e:
        die(str(e))
    conn.commit()
    provisioned = _executor_autoprovision(conn, ap, "approval-decide")
    if provisioned:
        conn.commit()
    label = "已批准" if ap["status"] == "approved" else "已拒绝"
    print(f"审批 {ap['id']} → {ap['status']}（by {ap['decided_by']}）{label}：{ap['action']}（agent={ap['agent_id']}，fingerprint={ap['fingerprint']}）")
    if ap["status"] == "approved" and ap["action"] == TASK_ACTION:
        _print_provision(provisioned)
        print("本次任务授权已生效；任务内动作用 acc executor act --approval " + ap["id"]
              + " 排队；任务结束后用 acc approval close --id " + ap["id"] + " 关闭。")
    elif ap["status"] == "approved":
        print("仅对本次动作有效；唤醒时使用：acc wake --agent <A> --work <W> --approval " + ap["id"] + " --execute")


CHAT_APPROVE_WORDS = {"批准", "同意", "通过", "approve", "approved", "yes"}
CHAT_REJECT_WORDS = {"拒绝", "不同意", "驳回", "reject", "rejected", "no"}


def _parse_chat_reply(reply: str) -> str:
    text = (reply or "").strip().strip("。.!！,，;；:： ").lower()
    if not text:
        raise ValueError("缺少用户文字回复（--reply）。")
    if text in CHAT_APPROVE_WORDS:
        return "approve"
    if text in CHAT_REJECT_WORDS:
        return "reject"
    raise ValueError("用户回复不是明确的「批准」或「拒绝」；不要代替用户决定，请继续向用户确认。")


def cmd_approval_ask(args):
    conn = connect()
    expire_approvals(conn)
    conn.commit()
    ap = get_row(conn, "approvals", args.id, "Approval")
    if ap["status"] != "pending":
        die(f"审批 {ap['id']} 当前状态为 {ap['status']}，只有 pending 才能发起会话授权请求。")
    payload = ap["payload"] or "{}"
    policy = None
    if ap["action"] == TASK_ACTION:
        try:
            policy = _task_policy_from_row(ap)
        except ValueError as e:
            die(f"任务授权策略无效：{e}")
        prompt = (
            "【ACC 授权请求】\n"
            f"审批：{ap['id']}\n"
            f"任务：{policy['task']}\n"
            f"工作项：{ap['work_id'] or '（无）'}\n"
            f"授权动作：{', '.join(policy['actions'])}\n"
            f"最多执行：{policy['max_actions']} 个动作\n"
            f"作用域：{ap['scope']}\n"
            f"风险：{ap['risk']}\n"
            f"指纹：{ap['fingerprint']}\n"
            f"有效期至：{ap['expires_at'] or '（不过期）'}\n"
            "请直接回复「批准」或「拒绝」。"
        )
    else:
        prompt = (
            "【ACC 授权请求】\n"
            f"审批：{ap['id']}\n"
            f"动作：{ap['action']}\n"
            f"作用域：{ap['scope']}\n"
            f"参数：{payload}\n"
            f"风险：{ap['risk']}\n"
            f"指纹：{ap['fingerprint']}\n"
            f"有效期至：{ap['expires_at'] or '（不过期）'}\n"
            "请直接回复「批准」或「拒绝」。"
        )
    log(conn, "approval.asked", "assistant", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
        agent_id=ap["agent_id"],
        payload={"approval": ap["id"], "channel": "chat", "action": ap["action"],
                 "fingerprint": ap["fingerprint"], **({"task": policy["task"]} if policy else {})})
    conn.commit()
    if args.format == "json":
        out = {"approval_id": ap["id"], "action": ap["action"], "scope": ap["scope"],
               "payload": payload, "risk": ap["risk"], "fingerprint": ap["fingerprint"],
               "expires_at": ap["expires_at"], "prompt": prompt}
        if policy:
            out["task"] = policy["task"]
            out["policy"] = policy
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(prompt)


def cmd_approval_reply(args):
    conn = connect()
    try:
        decision = _parse_chat_reply(args.reply)
        raw = (args.reply or "").strip()
        ap = decide_approval(
            conn, args.id, decision, "user", f"会话审批；用户文字回复：{raw[:400]}",
            args.fingerprint, via="chat",
        )
    except ValueError as e:
        conn.rollback()
        die(str(e))
    conn.commit()
    provisioned = _executor_autoprovision(conn, ap, "chat-reply")
    if provisioned:
        conn.commit()
    label = "已批准" if ap["status"] == "approved" else "已拒绝"
    print(f"审批 {ap['id']} → {ap['status']}（by {ap['decided_by']}，via chat）{label}："
          f"{ap['action']}（agent={ap['agent_id']}，fingerprint={ap['fingerprint']}）")
    print(f"  用户文字回复：{(args.reply or '').strip()[:400]}")
    if ap["status"] == "approved":
        if ap["action"] == TASK_ACTION:
            _print_provision(provisioned)
            print(f"本次任务授权已生效；任务内动作用 acc executor act --approval {ap['id']} 排队，执行器自动执行；"
                  f"任务结束后用 acc approval close --id {ap['id']} 关闭。")
        else:
            print("仅对本次动作有效；本地执行器会自动消费该一次性批准。")


def cmd_approval_close(args):
    conn = connect()
    ap = get_row(conn, "approvals", args.id, "Approval")
    if ap["action"] != TASK_ACTION:
        die(f"审批 {ap['id']} 的动作是 {ap['action']}，只有 desktop.task 任务授权可以 close。")
    if ap["status"] != "approved":
        die(f"审批 {ap['id']} 当前状态为 {ap['status']}，只有已批准的 desktop.task 才能 close。")
    if ap["task_closed_at"]:
        print(f"审批 {ap['id']} 的任务授权已在 {ap['task_closed_at']} 关闭（原因：{ap['task_close_reason'] or '-'}）。")
        return
    ts = now()
    reason = (args.reason or "").strip() or "手动关闭"
    conn.execute("UPDATE approvals SET task_closed_at=?, task_close_reason=? WHERE id=?",
                 (ts, reason, ap["id"]))
    cur = conn.execute(
        "UPDATE executor_runs SET status='cancelled', error=?, ended_at=? WHERE approval_id=? AND status='queued'",
        (f"任务授权关闭：{reason}", ts, ap["id"]),
    )
    log(conn, "approval.task_closed", "assistant", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
        agent_id=ap["agent_id"],
        payload={"approval": ap["id"], "reason": reason, "cancelled_queued": cur.rowcount})
    conn.commit()
    print(f"已关闭任务授权 {ap['id']}：{reason}；取消排队动作 {cur.rowcount} 条。")


def _bridge_base_url(args_or_base=None, port: int = 8766) -> str:
    if isinstance(args_or_base, str) and args_or_base:
        return args_or_base.rstrip("/")
    base = os.environ.get("ACC_BRIDGE_BASE_URL")
    if base:
        return base.rstrip("/")
    return f"http://127.0.0.1:{port}"


def cmd_approval_link(args):
    conn = connect()
    expire_approvals(conn)
    conn.commit()
    ap = get_row(conn, "approvals", args.id, "Approval")
    if ap["status"] != "pending":
        die(f"审批 {ap['id']} 当前状态为 {ap['status']}，只有 pending 才能签发移动审批链接。")
    try:
        tid, token, expires_at = issue_approval_token(conn, ap, args.ttl, args.note or "")
    except ValueError as e:
        die(str(e))
    conn.commit()
    base = _bridge_base_url(args.base_url, args.port)
    url = f"{base}/approve/{token}"
    if args.format == "json":
        print(json.dumps({"approval_id": ap["id"], "token_id": tid, "expires_at": expires_at,
                          "fingerprint": ap["fingerprint"], "url": url}, ensure_ascii=False))
    else:
        print(f"已为审批 {ap['id']} 签发移动审批链接（{args.ttl} 分钟内有效，单次使用）：")
        print(f"  {url}")
        print(f"  fingerprint={ap['fingerprint']}；审批状态仍为 pending，必须由本人在手机页面点击批准/拒绝。")
        print("  提示：链接只发给本人；不要回传给发起请求的 Agent。手机需能访问该地址（本机回环仅本机；局域网用电脑 LAN IP）。")


def _bridge_page(title: str, body: str) -> bytes:
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex,nofollow">
<title>{html.escape(title)} · ACC</title>
<style>
:root {{ color-scheme: light dark; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; min-height: 100vh; padding: 20px; display: flex; align-items: center; justify-content: center;
  font: 16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: #f5f5f7; color: #1d1d1f; }}
main {{ width: 100%; max-width: 560px; margin: 0 auto; background: #fff; border-radius: 14px; padding: 20px;
  box-shadow: 0 2px 16px rgba(0,0,0,.08); }}
h1 {{ font-size: 20px; margin: 0 0 14px; }}
h2 {{ font-size: 16px; margin: 18px 0 8px; }}
p {{ margin: 8px 0; }}
button {{ width: 100%; padding: 14px; margin-top: 12px; border: 0; border-radius: 12px; font: 600 16px/1.2 inherit;
  color: #fff; cursor: pointer; }}
form.decision {{ display: flex; gap: 16px; }}
form.decision button {{ flex: 1; margin-top: 0; padding: 24px 12px; font-size: 20px; border-radius: 16px; }}
.approve {{ background: #16a34a; }}
.reject {{ background: #dc2626; }}
.status {{ padding: 10px 12px; border-radius: 10px; margin: 10px 0; background: #e8f5e9; color: #1b5e20; }}
.status.err {{ background: #ffebee; color: #b71c1c; }}
@media (prefers-color-scheme: dark) {{
  body {{ background: #111; color: #f2f2f7; }}
  main {{ background: #1c1c1e; box-shadow: none; }}
  .approve {{ background: #16a34a; }}
  .reject {{ background: #dc2626; }}
}}
</style>
</head>
<body><main>{body}</main></body>
</html>"""
    return page.encode("utf-8")


def _render_approval_get(token: str):
    conn = connect()
    try:
        row, ap = verify_approval_token(conn, token)
    except ValueError as e:
        body = f"<h1>审批链接不可用</h1><div class=\"status err\">{html.escape(str(e))}</div>"
        return 400, _bridge_page("审批链接不可用", body)
    body = f"""<form method="post" action="" class="decision">
  <input type="hidden" name="fingerprint" value="{html.escape(str(ap['fingerprint']))}">
  <button class="reject" type="submit" name="decision" value="reject">拒绝</button>
  <button class="approve" type="submit" name="decision" value="approve">批准</button>
</form>"""
    return 200, _bridge_page("ACC 移动审批", body)


def _render_approval_post(token: str, form: dict):
    decision = (form.get("decision") or [""])[0].strip()
    if decision not in ("approve", "reject"):
        body = "<h1>审批失败</h1><div class=\"status err\">缺少有效的 decision（approve / reject）。</div>"
        return 400, _bridge_page("审批失败", body)
    note = (form.get("note") or [""])[0].strip()[:500]
    fingerprint = (form.get("fingerprint") or [""])[0].strip() or None
    conn = connect()
    provisioned = []
    try:
        row, ap = verify_approval_token(conn, token)
        ap2 = decide_approval(conn, ap["id"], decision, "user", note or "approved via mobile link",
                              fingerprint, via="mobile", token_id=row["id"])
        cur = conn.execute(
            "UPDATE approval_tokens SET used_at=?, used_by=? WHERE id=? AND used_at IS NULL",
            (now(), "user", row["id"]),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise ValueError("审批链接已被使用；批准是一次性的，请重新申请。")
        conn.commit()
        provisioned = _executor_autoprovision(conn, ap2, "mobile-link")
        if provisioned:
            conn.commit()
    except ValueError as e:
        conn.rollback()
        body = f"<h1>审批未完成</h1><div class=\"status err\">{html.escape(str(e))}</div>"
        return 400, _bridge_page("审批未完成", body)
    finally:
        conn.close()
    label = "已批准" if ap2["status"] == "approved" else "已拒绝"
    extra = "".join(f"<p>{html.escape(m)}</p>" for m in _provision_lines(provisioned))
    body = f"""<h1>{label}</h1>
<div class="status">审批 <code>{html.escape(ap2['id'])}</code> 已由本人通过移动审批链接决定为 <strong>{html.escape(ap2['status'])}</strong>。</div>
<p>动作：<code>{html.escape(str(ap2['action']))}</code></p>
<p>指纹：<code>{html.escape(str(ap2['fingerprint']))}</code></p>
{extra}<p>可以回到电脑/调度器执行受控动作；此链接已失效。</p>"""
    return 200, _bridge_page(label, body)


class ApprovalBridgeHandler(BaseHTTPRequestHandler):
    server_version = f"ACC-MobileBridge/{ACC_VERSION}"

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            payload = json.dumps({"ok": True, "service": "acc-mobile-approval-bridge", "version": ACC_VERSION}).encode("utf-8")
            self._send(200, payload, "application/json; charset=utf-8")
            return
        if path.startswith("/approve/"):
            status, body = _render_approval_get(path[len("/approve/"):])
            self._send(status, body)
            return
        if path == "/":
            self._send(200, _bridge_page("ACC 移动审批桥",
                                         "<h1>ACC 移动审批桥</h1><p>请打开审批链接 <code>/approve/&lt;token&gt;</code>。</p>"))
            return
        self._send(404, _bridge_page("未找到", "<h1>未找到</h1><div class=\"status err\">页面不存在。</div>"))

    def do_POST(self):
        path = urlparse(self.path).path
        if not path.startswith("/approve/"):
            self._send(404, _bridge_page("未找到", "<h1>未找到</h1><div class=\"status err\">页面不存在。</div>"))
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 8192:
            self._send(400, _bridge_page("请求无效", "<h1>请求无效</h1><div class=\"status err\">请求体为空或过大。</div>"))
            return
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = parse_qs(raw, keep_blank_values=True)
        status, body = _render_approval_post(path[len("/approve/"):], form)
        self._send(status, body)

    def log_message(self, fmt, *args):
        msg = fmt % args
        msg = re.sub(r"/approve/[A-Za-z0-9._~%\-]+", "/approve/<redacted>", msg)
        print(f"[bridge] {self.address_string()} - {msg}", flush=True)


def cmd_bridge_serve(args):
    if not (0 <= int(args.port) <= 65535):
        die("--port 必须在 0–65535 之间。")
    server = ThreadingHTTPServer((args.host, int(args.port)), ApprovalBridgeHandler)
    actual_port = server.server_address[1]
    print(f"ACC 移动审批桥已启动：http://{args.host}:{actual_port}（Ctrl+C 停止）", flush=True)
    if args.host in ("0.0.0.0", "::"):
        print("  注意：正在监听所有网卡；仅用于可信局域网/私有网络，不要直接暴露公网。", flush=True)
        try:
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                if not ip.startswith("127."):
                    print(f"  局域网地址：http://{ip}:{actual_port}/", flush=True)
        except OSError:
            pass
    print("  手机端：打开 acc approval link 生成的 /approve/<token> 链接即可审批。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nACC 移动审批桥已停止。", flush=True)
    finally:
        server.server_close()


# --------------------------------------------------------------------------- #
# v0.5 本地桌面执行器：PC 一次授权 + 任务级审批（一次任务批准覆盖整个任务）
# --------------------------------------------------------------------------- #


def _setting_get(conn, key: str):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else None


def _setting_set(conn, key: str, value: str):
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def _acc_home() -> str:
    return os.path.join(os.path.expanduser("~"), ".acc")


def _executor_venv_python():
    venv = os.path.join(_acc_home(), "executor-venv")
    p = os.path.join(venv, "Scripts" if os.name == "nt" else "bin",
                     "python.exe" if os.name == "nt" else "python")
    return p if os.path.exists(p) else None


def _python_has_desktop_deps(py: str) -> bool:
    """探测解释器能否 import 桌面依赖（PIL / pywinauto / pywin32）；只做 find_spec，不真正加载 GUI。"""
    code = (
        "import importlib.util as u, sys\n"
        "mods = ['PIL', 'pywinauto'] + (['win32clipboard', 'win32con'] if sys.platform == 'win32' else [])\n"
        "sys.exit(0 if all(u.find_spec(m) for m in mods) else 3)\n"
    )
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception:
        return False


def _executor_python():
    """选一个能跑桌面执行器的解释器：当前解释器 → ~/.acc/executor-venv → （都缺依赖时）当前解释器。"""
    if _python_has_desktop_deps(sys.executable):
        return sys.executable, True
    cand = _executor_venv_python()
    if cand and _python_has_desktop_deps(cand):
        return cand, True
    return sys.executable, False


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _env_switch(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off")


def _executor_serve_alive(conn) -> bool:
    return _pid_alive(_setting_get(conn, "executor_serve_pid"))


def _spawn_executor_serve(conn, workdir: str = None, interval: float = 1.0):
    """脱离当前进程后台拉起 `acc executor serve`；返回 (pid, log_path)。"""
    py, _deps = _executor_python()
    wd = workdir or _setting_get(conn, "executor_workdir") or os.path.join(_acc_home(), "executor-out")
    os.makedirs(wd, exist_ok=True)
    logs = os.path.join(_acc_home(), "logs")
    os.makedirs(logs, exist_ok=True)
    log_path = os.path.join(logs, "executor-serve.log")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["ACC_DB"] = db_path()
    logf = open(log_path, "ab")
    try:
        kwargs = dict(stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT, cwd=wd, env=env,
                      close_fds=True)
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        p = subprocess.Popen([py, os.path.abspath(__file__), "executor", "serve",
                              "--workdir", wd, "--interval", str(interval)], **kwargs)
    finally:
        logf.close()
    _setting_set(conn, "executor_serve_pid", str(p.pid))
    _setting_set(conn, "executor_serve_started_at", now())
    _setting_set(conn, "executor_workdir", wd)
    return p.pid, log_path


def _executor_provision(conn, node_id: str, approval_id: str = None, via: str = "auto",
                        explicit: bool = False, spawn: bool = True, workdir: str = None) -> list:
    """PC 端一次性授权与执行器的自动/显式就绪：登记 Node → enroll → 后台启动 serve。

    用户本人对 desktop.task 的批准（会话文字 / 移动审批页 / decide --by user）就是 PC 侧确认，
    ACC 代替用户在本机完成 enroll 与启动，用户无需再碰 PC。显式 `executor enroll --confirm-pc`
    保留为运维入口；`explicit=True` 时不受 ACC_EXECUTOR_AUTO_PROVISION 开关影响。
    返回做了哪些动作的字符串列表，例如 ["node.registered:sora", "executor.enrolled:sora", "executor.serve_started:1234"]。
    """
    actions = []
    ts = now()
    src = {"via": via, "approval": approval_id} if approval_id else {"via": via}
    n = conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
    if n is None:
        import platform as _platform
        conn.execute(
            "INSERT INTO nodes(id, name, platform, endpoint, status, capabilities, note, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (node_id, _platform.node() or node_id, "windows" if os.name == "nt" else sys.platform,
             "", "online", "desktop.*", f"由 ACC 自动登记（{via}）", ts),
        )
        log(conn, "node.registered", "acc",
            payload={"node": node_id, "auto": True, **src})
        actions.append(f"node.registered:{node_id}")
    enrolled = _setting_get(conn, "executor_enrolled_node")
    if not enrolled:
        _setting_set(conn, "executor_enrolled_node", node_id)
        _setting_set(conn, "executor_enrolled_at", ts)
        _setting_set(conn, "executor_enrolled_via", f"{via}:{approval_id or '-'}")
        log(conn, "executor.enrolled", "acc",
            payload={"node": node_id, "scope": "desktop.*", "auto": not explicit, **src,
                     "note": "用户本人已在会话/移动审批中确认 desktop.task；PC 侧一次性授权由 ACC 代为完成"})
        actions.append(f"executor.enrolled:{node_id}")
    elif enrolled != node_id:
        actions.append(f"executor.enrolled-elsewhere:{enrolled}")
        return actions
    if spawn and _env_switch("ACC_EXECUTOR_AUTOSPAWN") and not _executor_serve_alive(conn):
        pid, log_path = _spawn_executor_serve(conn, workdir=workdir)
        log(conn, "executor.serve_started", "acc", payload={"pid": pid, "log": log_path, **src})
        actions.append(f"executor.serve_started:{pid}")
    return actions


def _executor_autoprovision(conn, ap, via: str) -> list:
    """审批被 user 本人批准为 desktop.task 时的自动就绪钩子；其它情况不动。"""
    if ap["action"] != TASK_ACTION or ap["status"] != "approved" or ap["decided_by"] != "user":
        return []
    if not _env_switch("ACC_EXECUTOR_AUTO_PROVISION"):
        return []
    node_id = (ap["scope"] or "").split(":", 1)[0].strip()
    if not node_id:
        return []
    return _executor_provision(conn, node_id, ap["id"], via)


def _executor_keepalive(conn, via: str = "daemon-keepalive") -> dict:
    """已授权执行器但进程不在时补拉（PC 重启 / 进程被杀后的兜底）。

    只恢复宿主进程，不改变任何授权状态：未 enroll 不会自动 enroll，Node offline/disabled 不拉起。
    返回 {"node": ..., "spawned": pid|None, "reason": "alive|spawned|not_enrolled|spawn_disabled|node_offline|..."}。
    """
    enrolled = _setting_get(conn, "executor_enrolled_node")
    if not enrolled:
        return {"node": "", "spawned": None, "reason": "not_enrolled"}
    if not _env_switch("ACC_EXECUTOR_AUTOSPAWN"):
        return {"node": enrolled, "spawned": None, "reason": "spawn_disabled"}
    if _executor_serve_alive(conn):
        return {"node": enrolled, "spawned": None, "reason": "alive"}
    row = conn.execute("SELECT * FROM nodes WHERE id=?", (enrolled,)).fetchone()
    if row is not None and row["status"] in ("offline", "disabled"):
        return {"node": enrolled, "spawned": None, "reason": f"node_{row['status']}"}
    pid, log_path = _spawn_executor_serve(conn)
    log(conn, "executor.serve_started", "acc", payload={"pid": pid, "log": log_path, "via": via})
    return {"node": enrolled, "spawned": pid, "reason": "spawned"}


def _provision_lines(actions: list) -> list:
    msgs = []
    for a in actions:
        kind, _, arg = a.partition(":")
        if kind == "node.registered":
            msgs.append(f"已自动登记 Node {arg}（当前机器）")
        elif kind == "executor.enrolled":
            msgs.append(f"已在 PC 自动完成一次性授权：Node {arg}（你已在会话/移动端确认，无需再到 PC 操作）")
        elif kind == "executor.enrolled-elsewhere":
            msgs.append(f"注意：本机执行器当前授权的是 Node {arg}，与本次任务不一致，未自动改动")
        elif kind == "executor.serve_started":
            msgs.append(f"已后台启动桌面执行器（pid={arg}），任务内动作用 acc executor act --approval AP-x 排队即可")
    return msgs


def _print_provision(actions: list) -> None:
    for m in _provision_lines(actions):
        print("  " + m)


def cmd_executor_enroll(args):
    conn = connect()
    n = get_row(conn, "nodes", args.node, "Node")
    if not args.confirm_pc:
        die("必须在 PC 本机显式加上 --confirm-pc 完成一次性授权；手机审批不能代替这一步。")
    _setting_set(conn, "executor_enrolled_node", n["id"])
    _setting_set(conn, "executor_enrolled_at", now())
    log(conn, "executor.enrolled", "user", payload={"node": n["id"], "scope": "desktop.*", "note": args.note or ""})
    conn.commit()
    print(f"已在 PC 本机完成一次性授权：Node {n['id']}（{n['name']}）可运行 ACC 本地桌面执行器。")
    print("  之后 desktop.* 按任务申请授权（desktop.task，一次任务一次批准）；任务内动作由执行器校验白名单与上限后自动执行。")
    print("  PC 端授权可在本机用 executor revoke 撤销；单个任务授权可用 approval close 提前关闭。")


def cmd_executor_revoke(args):
    conn = connect()
    old = _setting_get(conn, "executor_enrolled_node")
    if old:
        _setting_set(conn, "executor_enrolled_node", "")
        log(conn, "executor.revoked", "user", payload={"node": old, "note": args.note or ""})
        conn.commit()
        print(f"已撤销 Node {old} 的 ACC 本地执行器授权。")
    else:
        print("当前没有已授权的 ACC 本地执行器。")


def cmd_executor_status(args):
    conn = connect()
    expire_approvals(conn)
    conn.commit()
    enrolled = _setting_get(conn, "executor_enrolled_node")
    enrolled_at = _setting_get(conn, "executor_enrolled_at")
    print(f"ACC 本地执行器：{('已授权 Node ' + enrolled) if enrolled else '未授权（用户批准 desktop.task 后会自动完成一次性授权；也可在 PC 上运行 executor enroll --confirm-pc）'}")
    if enrolled_at:
        print(f"  授权时间：{enrolled_at}；任务内允许动作：{', '.join(EXECUTOR_ACTIONS)}")
    pid = _setting_get(conn, "executor_serve_pid")
    if _pid_alive(pid):
        print(f"  执行器进程：运行中 pid={pid}（启动于 {_setting_get(conn, 'executor_serve_started_at') or '-'}）")
    else:
        print("  执行器进程：未运行（用户批准 desktop.task 后自动拉起，或运行 acc executor up）")
    py, deps_ok = _executor_python()
    print(f"  桌面依赖：{'就绪（' + py + '）' if deps_ok else '缺失：需安装 pywinauto/Pillow/pywin32（pip install -r prototype/requirements-desktop.txt）'}")
    _auto_on, _auto_cmd, _auto_loc = _autostart_read()
    print(f"  登录自启：{'已开启（' + _auto_loc + '）' if _auto_on else '未开启（acc executor autostart enable 可开启）'}")
    active = conn.execute(
        "SELECT * FROM approvals WHERE action=? AND status='approved' AND task_closed_at IS NULL ORDER BY id",
        (TASK_ACTION,),
    ).fetchall()
    queued_rows = conn.execute("SELECT * FROM executor_runs WHERE status='queued' ORDER BY rowid").fetchall()
    print(f"  生效中的任务授权：{len(active)} 条" + (f"（{', '.join(r['id'] for r in active)}）" if active else ""))
    for ap in active:
        try:
            _validate_task_approval(ap, enrolled)
            policy = _task_policy_from_row(ap)
            usage = _task_usage(conn, ap["id"])
            print(f"    {ap['id']}  work={ap['work_id']}  task={policy['task']}  "
                  f"进度={usage['total']}/{policy['max_actions']}（排队 {usage['queued']}）  "
                  f"actions={','.join(policy['actions'])}  expires={ap['expires_at'] or '无'}")
        except ValueError as e:
            print(f"    {ap['id']}  无效：{e}")
    print(f"  已排队动作：{len(queued_rows)} 条" + (f"（{', '.join(r['id'] for r in queued_rows)}）" if queued_rows else ""))
    runs = conn.execute("SELECT * FROM executor_runs ORDER BY rowid DESC LIMIT 10").fetchall()
    if runs:
        print("  最近动作：")
        for r in runs:
            print(f"    {r['id']}  {r['approval_id']}  [{r['status']}]  {r['action']}"
                  + (f"  → {r['output_path']}" if r["output_path"] else "")
                  + (f"  err={r['error']}" if r["error"] else ""))


def _validate_task_approval(ap, node_id: str = None) -> dict:
    """校验 desktop.task 任务授权当前有效，并返回规范化策略；失效抛 ValueError。"""
    if ap["action"] != TASK_ACTION:
        raise ValueError(f"审批 {ap['id']} 的动作是 {ap['action']}，不是任务级桌面授权 {TASK_ACTION}。")
    if ap["status"] != "approved":
        raise ValueError(f"任务授权 {ap['id']} 当前状态为 {ap['status']}，只有 approved 才能执行任务内动作。")
    if ap["decided_by"] != "user":
        raise ValueError("desktop.* 任务授权只能由 user 本人批准，Agent 不能代批。")
    if ap["task_closed_at"]:
        raise ValueError(f"任务授权已关闭（{ap['task_closed_at']}）：{ap['task_close_reason'] or '无原因'}。")
    if _approval_expired(ap):
        raise ValueError("任务授权已过期。")
    if not ap["payload"]:
        raise ValueError("任务授权缺少策略 payload。")
    try:
        policy = _task_policy_from_row(ap)
    except ValueError as e:
        raise ValueError(f"任务授权策略无效：{e}")
    expected = approval_fingerprint(
        ap["work_id"], ap["attempt_id"], ap["agent_id"], ap["action"], ap["scope"], ap["risk"],
        ap["expires_at"], ap["payload"],
    )
    if expected != ap["fingerprint"]:
        raise ValueError(f"任务授权指纹与当前字段/策略不匹配（记录 {ap['fingerprint']}，重算 {expected}）。")
    if node_id and not ap["scope"].startswith(f"{node_id}:desktop"):
        raise ValueError(f"任务授权作用域 {ap['scope']} 不属于当前 Node {node_id}。")
    return policy


def cmd_executor_act(args):
    """在已批准的任务授权（desktop.task）下排队一个白名单动作，由 executor serve 自动执行。"""
    conn = connect()
    try:
        expire_approvals(conn)
        conn.commit()
        ap = get_row(conn, "approvals", args.approval, "Approval")
        enrolled = _setting_get(conn, "executor_enrolled_node")
        if not enrolled:
            raise ValueError("尚未完成 PC 一次性授权；请先在本机运行：acc executor enroll --node <N> --confirm-pc"
                             "（或用户已批准 desktop.task 后运行 acc executor up --approval AP-x 自动补齐）")
        policy = _validate_task_approval(ap, enrolled)
        if args.action == TASK_ACTION or args.action not in EXECUTOR_ACTIONS:
            raise ValueError(f"动作 {args.action} 不在 ACC 本地执行器白名单中。")
        if args.action not in policy["actions"]:
            raise ValueError(f"动作 {args.action} 不在本次任务授权范围内（允许：{', '.join(policy['actions'])}）。")
        try:
            payload_obj = json.loads(args.payload) if args.payload else {}
        except Exception as e:
            raise ValueError(f"--payload 不是有效 JSON：{e}")
        validate_desktop_payload(args.action, payload_obj)
        payload_text = canonical_payload(payload_obj)
        usage = _task_usage(conn, ap["id"])
        if usage["total"] >= policy["max_actions"]:
            raise ValueError(f"已达任务授权动作上限（{policy['max_actions']} 个），请重新申请任务授权。")
        run_id = next_id(conn, "executor_runs", "EX")
        conn.execute(
            "INSERT INTO executor_runs(id, approval_id, node_id, action, payload, status, started_at)"
            " VALUES (?,?,?,?,?,?,NULL)",
            (run_id, ap["id"], enrolled, args.action, payload_text, "queued"),
        )
        log(conn, "executor.queued", "assistant", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
            agent_id=ap["agent_id"],
            payload={"run": run_id, "approval": ap["id"], "action": args.action, "payload": payload_text})
        conn.commit()
    except ValueError as e:
        conn.rollback()
        die(str(e))
    if args.format == "json":
        print(json.dumps({"run_id": run_id, "approval_id": ap["id"], "action": args.action,
                          "payload": payload_text, "status": "queued"}, ensure_ascii=False))
    else:
        print(f"已排队 {run_id}（任务授权 {ap['id']}）：{args.action} payload={payload_text}；本地执行器会自动执行。")


def cmd_executor_up(args):
    """一键补齐 PC 执行器就绪：登记 Node → 一次性授权 → 后台启动 serve（幂等）。

    授权来源：用户本人已批准的 desktop.task（--approval AP-x，或库里最近一条生效中的任务授权），
    或显式 --node。确认来自用户本人，不需要再有人在 PC 上敲 --confirm-pc。
    `--quiet` 供登录自启（pythonw，无控制台）使用：不打印，失败只写 ~/.acc/logs/executor-autostart.log。
    """
    quiet = bool(getattr(args, "quiet", False))

    def _fail(msg: str):
        if not quiet:
            die(msg)
        try:
            logs = os.path.join(_acc_home(), "logs")
            os.makedirs(logs, exist_ok=True)
            with open(os.path.join(logs, "executor-autostart.log"), "a", encoding="utf-8") as f:
                f.write(f"{now()} executor up 未执行：{msg}\n")
        except Exception:
            pass

    conn = connect()
    expire_approvals(conn)
    conn.commit()
    node_id = args.node
    ap = None
    if args.approval:
        ap = conn.execute("SELECT * FROM approvals WHERE id=?", (args.approval,)).fetchone()
        if ap is None:
            return _fail(f"Approval 不存在：{args.approval}")
        if ap["action"] != TASK_ACTION:
            return _fail(f"审批 {ap['id']} 的动作是 {ap['action']}，只有 {TASK_ACTION} 可用于执行器授权。")
        if ap["status"] != "approved" or ap["decided_by"] != "user":
            return _fail(f"审批 {ap['id']} 必须由 user 本人批准（当前 status={ap['status']}，decided_by={ap['decided_by'] or '-'}）。")
        node_id = node_id or (ap["scope"] or "").split(":", 1)[0].strip()
    if not node_id:
        node_id = _setting_get(conn, "executor_enrolled_node") or ""
    if not node_id:
        row = conn.execute(
            "SELECT * FROM approvals WHERE action=? AND status='approved' AND decided_by='user'"
            " AND task_closed_at IS NULL ORDER BY rowid DESC LIMIT 1", (TASK_ACTION,)).fetchone()
        if row is not None:
            ap = ap or row
            node_id = (row["scope"] or "").split(":", 1)[0].strip()
    if not node_id:
        return _fail("找不到要授权的 Node：请传 --node <N>，或先让用户批准一个 desktop.task 再运行 --approval AP-x。")
    if ap is not None:
        try:
            _validate_task_approval(ap)
        except ValueError as e:
            return _fail(f"任务授权无效：{e}")
    actions = _executor_provision(conn, node_id, ap["id"] if ap is not None else None, via="executor-up",
                                  explicit=True, spawn=not args.no_spawn, workdir=args.workdir)
    conn.commit()
    if quiet:
        return
    if args.format == "json":
        print(json.dumps({"node": node_id, "approval": ap["id"] if ap is not None else None,
                          "actions": actions}, ensure_ascii=False))
        return
    print(f"PC 执行器就绪检查：node={node_id}"
          + (f"，授权来源审批 {ap['id']}（user 已批准）" if ap is not None else ""))
    if actions:
        _print_provision(actions)
    else:
        print("  已就绪：Node 已登记、执行器已授权且进程在运行，无需改动。")


AUTOSTART_VALUE_NAME = "ACCExecutor"
AUTOSTART_REG_DEFAULT = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _autostart_python() -> str:
    """登录自启用无控制台解释器（pythonw）；没有就退回普通解释器。"""
    py, _deps = _executor_python()
    if os.name == "nt":
        cand = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return py


def _autostart_command() -> str:
    return f'"{_autostart_python()}" "{os.path.abspath(__file__)}" executor up --quiet'


def _autostart_location() -> str:
    if os.name == "nt":
        path = os.environ.get("ACC_AUTOSTART_REG_PATH", AUTOSTART_REG_DEFAULT)
        return f"HKCU\\{path}\\{AUTOSTART_VALUE_NAME}"
    return os.path.join(os.path.expanduser("~"), ".config", "autostart", "acc-executor.desktop")


def _autostart_read():
    """返回 (enabled, command, location)。"""
    loc = _autostart_location()
    if os.name == "nt":
        import winreg
        path = os.environ.get("ACC_AUTOSTART_REG_PATH", AUTOSTART_REG_DEFAULT)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as k:
                val, _t = winreg.QueryValueEx(k, AUTOSTART_VALUE_NAME)
                return True, str(val), loc
        except FileNotFoundError:
            return False, None, loc
    if os.path.exists(loc):
        cmd = None
        try:
            for line in open(loc, encoding="utf-8"):
                if line.startswith("Exec="):
                    cmd = line.strip()[5:]
        except OSError:
            pass
        return True, cmd, loc
    return False, None, loc


def _autostart_write(command: str) -> str:
    loc = _autostart_location()
    if os.name == "nt":
        import winreg
        path = os.environ.get("ACC_AUTOSTART_REG_PATH", AUTOSTART_REG_DEFAULT)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, command)
        return loc
    os.makedirs(os.path.dirname(loc), exist_ok=True)
    with open(loc, "w", encoding="utf-8", newline="\n") as f:
        f.write("[Desktop Entry]\nType=Application\nName=ACC Executor\n"
                "Comment=ACC desktop executor (idempotent `executor up` at login)\n"
                f"Exec={command}\nX-GNOME-Autostart-enabled=true\n")
    return loc


def _autostart_delete() -> bool:
    loc = _autostart_location()
    if os.name == "nt":
        import winreg
        path = os.environ.get("ACC_AUTOSTART_REG_PATH", AUTOSTART_REG_DEFAULT)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, AUTOSTART_VALUE_NAME)
            return True
        except FileNotFoundError:
            return False
    if os.path.exists(loc):
        os.remove(loc)
        return True
    return False


def cmd_executor_autostart(args):
    conn = connect()
    act = args.action
    if act == "enable":
        cmd = _autostart_command()
        loc = _autostart_write(cmd)
        log(conn, "executor.autostart", "user", payload={"enabled": True, "command": cmd, "location": loc})
        conn.commit()
        print(f"已开启登录自启：{loc}")
        print(f"  登录时执行：{cmd}")
        print("  该命令只做幂等补齐：已授权才拉起执行器；未授权时静默跳过，不会自动批准任何审批。")
        return
    if act == "disable":
        removed = _autostart_delete()
        log(conn, "executor.autostart", "user", payload={"enabled": False, "removed": removed})
        conn.commit()
        print("已关闭登录自启。" if removed else "登录自启原本就未开启。")
        return
    enabled, cmd, loc = _autostart_read()
    if enabled:
        print(f"登录自启：已开启（{loc}）")
        print(f"  命令：{cmd}")
        if cmd != _autostart_command():
            print(f"  注意：与当前解释器/脚本路径不一致，当前应为：{_autostart_command()}（可重新 enable 刷新）")
    else:
        print(f"登录自启：未开启（{loc}）")
        print("  开启：acc executor autostart enable")


def _auto_close_task_if_done(conn, ap, policy: dict):
    usage = _task_usage(conn, ap["id"])
    if usage["queued"] == 0 and usage["total"] >= policy["max_actions"]:
        ts = now()
        reason = f"达到任务授权动作上限（{policy['max_actions']}）"
        cur = conn.execute(
            "UPDATE approvals SET task_closed_at=?, task_close_reason=? WHERE id=? AND task_closed_at IS NULL",
            (ts, reason, ap["id"]),
        )
        if cur.rowcount:
            log(conn, "approval.task_closed", "acc", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
                agent_id=ap["agent_id"], payload={"approval": ap["id"], "reason": reason, "auto": True})
            conn.commit()
            print(f"[executor] 任务授权 {ap['id']} 已自动关闭：{reason}", flush=True)


def cmd_executor_serve(args):
    if float(args.interval) <= 0:
        die("--interval 必须大于 0 秒。")
    conn = connect()
    enrolled = _setting_get(conn, "executor_enrolled_node")
    if not enrolled:
        die("尚未完成 PC 一次性授权；请先在本机运行：acc executor enroll --node <N> --confirm-pc")
    if args.node and args.node != enrolled:
        die(f"当前授权的是 Node {enrolled}，不是 {args.node}；请先在 PC 上重新授权。")
    n = get_row(conn, "nodes", enrolled, "Node")
    if n["status"] in ("offline", "disabled"):
        die(f"Node {n['id']} 状态为 {n['status']}，不能运行本地执行器。")
    workdir = os.path.abspath(args.workdir)
    Path(workdir).mkdir(parents=True, exist_ok=True)
    print(f"ACC 本地桌面执行器已授权并运行：node={n['id']}；输出目录={workdir}；任务内白名单={', '.join(EXECUTOR_ACTIONS)}", flush=True)
    if not args.once:
        print("  等待已批准的 desktop.task 任务授权（一次任务一次批准）；任务内动作由 executor act 排队后自动执行（Ctrl+C 停止）。", flush=True)

    def process_once() -> int:
        conn2 = connect()
        expire_approvals(conn2)
        conn2.commit()
        tasks = conn2.execute(
            "SELECT * FROM approvals WHERE action=? AND status='approved' AND task_closed_at IS NULL ORDER BY id",
            (TASK_ACTION,),
        ).fetchall()
        valid_tasks = {}
        policies = {}
        for ap in tasks:
            try:
                policies[ap["id"]] = _validate_task_approval(ap, n["id"])
                valid_tasks[ap["id"]] = ap
            except ValueError as e:
                print(f"[executor] 跳过任务授权 {ap['id']}：{e}", flush=True)
        queued = conn2.execute(
            "SELECT * FROM executor_runs WHERE status='queued' ORDER BY rowid"
        ).fetchall()
        processed = 0
        for run in queued:
            ap = valid_tasks.get(run["approval_id"])
            if ap is None:
                continue
            policy = policies[ap["id"]]
            run_id = run["id"]
            try:
                if run["action"] not in policy["actions"]:
                    raise ValueError(f"动作 {run['action']} 不在本次任务授权范围内（允许：{', '.join(policy['actions'])}）")
                if run["action"] not in EXECUTOR_ACTIONS:
                    raise ValueError(f"动作 {run['action']} 不在 ACC 本地执行器白名单中。")
                try:
                    payload = json.loads(run["payload"] or "{}")
                except Exception as e:
                    raise ValueError(f"动作参数 payload 不是有效 JSON：{e}")
                validate_desktop_payload(run["action"], payload)
            except ValueError as e:
                err = f"ValueError: {e}"
                conn2.execute(
                    "UPDATE executor_runs SET status='failed', error=?, ended_at=? WHERE id=? AND status='queued'",
                    (err, now(), run_id),
                )
                log(conn2, "executor.failed", "executor", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
                    agent_id=ap["agent_id"],
                    payload={"run": run_id, "approval": ap["id"], "action": run["action"], "error": err})
                conn2.commit()
                print(f"[executor] {run_id} 失败：{err}", flush=True)
                _auto_close_task_if_done(conn2, ap, policy)
                continue
            cur = conn2.execute(
                "UPDATE executor_runs SET status='running', started_at=? WHERE id=? AND status='queued'",
                (now(), run_id),
            )
            if cur.rowcount != 1:
                conn2.rollback()
                continue
            conn2.commit()
            processed += 1
            print(f"[executor] 执行 {run_id} ← {ap['id']} {run['action']} payload={run['payload']}", flush=True)
            try:
                import acc_executor  # 延迟导入：核心 acc.py 仍不强制依赖 pywinauto/Pillow
                out = acc_executor.execute(run["action"], payload, workdir, run_id)
                result = out.get("result") if isinstance(out, dict) else out
                output_path = out.get("output_path") if isinstance(out, dict) else None
                result_text = json.dumps(result, ensure_ascii=False, sort_keys=True) if result is not None else ""
                conn2.execute(
                    "UPDATE executor_runs SET status='succeeded', result=?, output_path=?, ended_at=? WHERE id=?",
                    (result_text, output_path, now(), run_id),
                )
                log(conn2, "executor.executed", "executor", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
                    agent_id=ap["agent_id"],
                    payload={"run": run_id, "approval": ap["id"], "action": run["action"],
                             "result": result, "output_path": output_path})
                conn2.commit()
                print(f"[executor] {run_id} 成功" + (f"：{output_path}" if output_path else f"：{result_text}"), flush=True)
                _auto_close_task_if_done(conn2, ap, policy)
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                conn2.execute(
                    "UPDATE executor_runs SET status='failed', error=?, ended_at=? WHERE id=?",
                    (err, now(), run_id),
                )
                log(conn2, "executor.failed", "executor", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
                    agent_id=ap["agent_id"],
                    payload={"run": run_id, "approval": ap["id"], "action": run["action"], "error": err})
                conn2.commit()
                print(f"[executor] {run_id} 失败：{err}", flush=True)
                _auto_close_task_if_done(conn2, ap, policy)
        conn2.close()
        return processed

    if args.once:
        process_once()
        return
    try:
        while True:
            process_once()
            time.sleep(float(args.interval))
    except KeyboardInterrupt:
        print("\nACC 本地桌面执行器已停止。", flush=True)


def _caps_set(ag) -> set:
    return {x.strip() for x in (ag["capabilities"] or "").split(",") if x.strip()}


def cmd_wake(args):
    conn = connect()
    if args.list_wakes:
        sql = ("SELECT w.*, a.name AS agent_name, n.name AS node_name, ww.title AS work_title"
               " FROM wakes w LEFT JOIN agents a ON a.id=w.agent_id"
               " LEFT JOIN nodes n ON n.id=w.node_id"
               " LEFT JOIN work_items ww ON ww.id=w.work_id WHERE 1=1")
        params = []
        if args.work:
            sql += " AND w.work_id=?"
            params.append(args.work)
        if args.agent:
            sql += " AND w.agent_id=?"
            params.append(args.agent)
        sql += " ORDER BY w.id"
        rows = conn.execute(sql, params).fetchall()
        print_table(
            [[r["id"], r["agent_id"], r["node_id"] or "-", r["work_id"] or "-", r["approval_id"] or "-",
              r["status"], r["exit_code"] if r["exit_code"] is not None else "", r["created_at"] or ""] for r in rows],
            ["id", "agent", "node", "work", "approval", "status", "exit", "created_at"],
        )
        return
    if not args.agent:
        die("wake 需要 --agent <id>，或用 acc wake --list 查看唤醒记录。")
    ag = get_row(conn, "agents", args.agent, "Agent")
    w = get_row(conn, "work_items", args.work, "工作项") if args.work else None
    if ag["quota_state"] in UNAVAILABLE_QUOTA:
        die(f"Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不可唤醒；先更新配额或 wait_for_reset。")
    node = None
    node_id = args.node or ag["node_id"]
    if node_id:
        node = get_row(conn, "nodes", node_id, "Node")
        if node["status"] in ("offline", "disabled"):
            die(f"Node {node_id} 状态为 {node['status']}，无法唤醒 {ag['id']}。")
        if args.execute and node["status"] != "online":
            die(f"Node {node_id} 状态为 {node['status']}，尚未 online；--execute 需要在线 Node。")
    ap = None
    if args.approval:
        expire_approvals(conn)
        conn.commit()
        ap = get_row(conn, "approvals", args.approval, "Approval")
        if ap["status"] != "approved":
            die(f"审批 {ap['id']} 状态为 {ap['status']}，不是 approved，不能用于唤醒。")
        if _approval_expired(ap):
            conn.execute("UPDATE approvals SET status='expired', decided_by='acc', decided_at=?, decision_note=? WHERE id=?",
                         (now(), "expired at wake", ap["id"]))
            log(conn, "approval.expired", "acc", work_id=ap["work_id"], attempt_id=ap["attempt_id"],
                agent_id=ap["agent_id"], payload={"approval": ap["id"], "expires_at": ap["expires_at"], "via": "wake"})
            conn.commit()
            die(f"审批 {ap['id']} 已过期，不能用于唤醒。")
        if ap["agent_id"] != ag["id"]:
            die(f"审批 {ap['id']} 的目标 Agent 是 {ap['agent_id']}，不是 {ag['id']}。")
        if ap["consumed_at"]:
            die(f"审批 {ap['id']} 已在 {ap['consumed_at']} 被 {ap['consumed_by'] or '一次唤醒'} 使用；批准是一次性的，请重新申请。")
        if ap["work_id"]:
            if w is None:
                w = get_row(conn, "work_items", ap["work_id"], "工作项")
            elif w["id"] != ap["work_id"]:
                die(f"审批 {ap['id']} 属于工作项 {ap['work_id']}，与 --work {w['id']} 不一致。")
    caps = _caps_set(ag)
    capable = "wake" in caps
    has_cmd = bool(ag["wake_command"])
    work_id = w["id"] if w else None

    if args.execute:
        if ap is None:
            die("--execute 必须提供已批准的 --approval；默认不带 --execute 只生成唤醒计划。")
        if ap["consumed_at"]:
            die(f"审批 {ap['id']} 已在 {ap['consumed_at']} 被 {ap['consumed_by'] or '一次唤醒'} 使用；批准是一次性的，请重新申请。")
        if not capable:
            die(f"Agent {ag['id']} 未声明 wake 能力；请先经真实 Adapter 验证并 acc agent capabilities --id {ag['id']} --capabilities ...,wake")
        if not has_cmd:
            die(f"Agent {ag['id']} 未配置 wake_command；请由用户运行 acc agent wake-config --id {ag['id']} --command \"...\"")
        wid = next_id(conn, "wakes", "WK")
        t = now()
        conn.execute(
            "INSERT INTO wakes(id, node_id, agent_id, work_id, approval_id, status, command, note, created_at, started_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (wid, node_id, ag["id"], work_id, ap["id"], "running", ag["wake_command"], args.note, t, t),
        )
        conn.execute("UPDATE approvals SET consumed_at=?, consumed_by=? WHERE id=?", (t, wid, ap["id"]))
        log(conn, "wake.started", args.actor if hasattr(args, "actor") else "user",
            work_id=work_id, agent_id=ag["id"],
            payload={"wake": wid, "node": node_id, "approval": ap["id"], "command": ag["wake_command"]})
        conn.commit()
        try:
            proc = subprocess.run(ag["wake_command"], shell=True, capture_output=True, text=True, timeout=args.timeout)
            raw_out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
            out = _short(raw_out, 500)
            if proc.returncode == 0:
                conn.execute("UPDATE wakes SET status='succeeded', exit_code=?, output=?, ended_at=? WHERE id=?",
                             (proc.returncode, out, now(), wid))
                log(conn, "wake.succeeded", "acc", work_id=work_id, agent_id=ag["id"],
                    payload={"wake": wid, "node": node_id, "approval": ap["id"], "exit_code": proc.returncode,
                             "output": out})
                conn.commit()
                print(f"已唤醒 {ag['id']}（{wid}，node={node_id or '-'}，approval={ap['id']}，exit=0）。")
                if out:
                    print(f"  输出：{out}")
                print(f"记录：acc wake --list --work {work_id}" if work_id else "记录：acc wake --list")
                return
            conn.execute("UPDATE wakes SET status='failed', exit_code=?, output=?, ended_at=? WHERE id=?",
                         (proc.returncode, out, now(), wid))
            log(conn, "wake.failed", "acc", work_id=work_id, agent_id=ag["id"],
                payload={"wake": wid, "node": node_id, "approval": ap["id"], "exit_code": proc.returncode, "output": out})
            conn.commit()
            die(f"唤醒 {wid} 失败（exit={proc.returncode}）：{out}")
        except subprocess.TimeoutExpired:
            out = f"timeout after {args.timeout}s"
            conn.execute("UPDATE wakes SET status='failed', exit_code=NULL, output=?, ended_at=? WHERE id=?", (out, now(), wid))
            log(conn, "wake.failed", "acc", work_id=work_id, agent_id=ag["id"],
                payload={"wake": wid, "node": node_id, "approval": ap["id"], "timeout": args.timeout})
            conn.commit()
            die(f"唤醒 {wid} 超时（{args.timeout}s）。")
        except OSError as e:
            out = _short(str(e), 500)
            conn.execute("UPDATE wakes SET status='failed', exit_code=NULL, output=?, ended_at=? WHERE id=?", (out, now(), wid))
            log(conn, "wake.failed", "acc", work_id=work_id, agent_id=ag["id"],
                payload={"wake": wid, "node": node_id, "approval": ap["id"], "error": out})
            conn.commit()
            die(f"唤醒 {wid} 启动失败：{out}")

    # 默认：只生成唤醒计划，不执行任何进程
    warnings = []
    if not capable:
        warnings.append("未声明 wake 能力")
    if not has_cmd:
        warnings.append("未配置 wake_command")
    if not node_id:
        warnings.append("未绑定 Node")
    if ap is None:
        warnings.append("尚无已批准审批（--execute 时必须提供）")
    wid = next_id(conn, "wakes", "WK")
    conn.execute(
        "INSERT INTO wakes(id, node_id, agent_id, work_id, approval_id, status, command, note, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, node_id, ag["id"], work_id, ap["id"] if ap else None, "planned", ag["wake_command"], args.note, now()),
    )
    log(conn, "wake.planned", "user", work_id=work_id, agent_id=ag["id"],
        payload={"wake": wid, "node": node_id, "approval": ap["id"] if ap else None, "warnings": warnings})
    conn.commit()
    print(f"已生成唤醒计划 {wid}：agent={ag['id']}，node={node_id or '（未绑定）'}，work={work_id or '（未指定）'}，approval={ap['id'] if ap else '（无）'}")
    if warnings:
        print("  注意：" + "；".join(warnings))
    print("  仅生成计划，未启动任何进程。真正执行需要：已批准审批 + wake 能力 + 用户配置的 wake_command + 在线 Node。")
    print(f"  执行：acc wake --agent {ag['id']}" + (f" --work {work_id}" if work_id else "") + " --approval <AP-id> --execute")


def cmd_work_create(args):
    conn = connect()
    wid = next_id(conn, "work_items", "W")
    t = now()
    checks = []
    for c in (getattr(args, "acceptance_check", None) or []):
        c = " ".join(str(c).split())
        if c and c not in checks:
            checks.append(c)
    conn.execute(
        "INSERT INTO work_items(id, title, goal, acceptance, acceptance_checks, status, reviewer, version, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (wid, args.title, args.goal, args.acceptance, json.dumps(checks, ensure_ascii=False) if checks else None,
         "open", args.reviewer, 1, t, t),
    )
    log(conn, "work.created", "user", work_id=wid,
        payload={"title": args.title, "reviewer": args.reviewer, "acceptance_checks": checks})
    conn.commit()
    print(f"已创建 {wid}：{args.title}")


def cmd_work_list(args):
    conn = connect()
    rows = conn.execute("SELECT * FROM work_items ORDER BY id").fetchall()
    print_table([[r["id"], r["status"], f"v{r['version'] or 1}", r["title"], r["reviewer"]] for r in rows],
                ["id", "status", "version", "title", "reviewer"])


def _latest_attempt(conn, work_id: str):
    return conn.execute(
        "SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no DESC LIMIT 1", (work_id,)
    ).fetchone()


def _validate_reviewer(conn, w, agent_id: str, attempt):
    """验收人身份校验：指定了 reviewer 就必须是它；未指定则必须是 reviewer/both 角色；且不能自验。"""
    agent = get_row(conn, "agents", agent_id, "Agent")
    if w["reviewer"]:
        if agent_id != w["reviewer"]:
            die(f"工作项 {w['id']} 登记的验收人是 {w['reviewer']}，不是 {agent_id}。")
    elif agent["role"] not in ("reviewer", "both"):
        die(f"工作项未指定验收人，且 {agent_id} 的角色为 {agent['role']}，不是 reviewer/both。")
    if attempt is not None and agent_id == attempt["agent_id"]:
        die(f"验收人 {agent_id} 不能同时是交付 Attempt {attempt['id']} 的执行 Agent（禁止自验）。")
    return agent


def cmd_work_accept(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    _import_v06("acc_claims").check_work_version(w, getattr(args, "expected_version", None))
    if w["status"] != "in_review":
        die(f"工作项 {w['id']} 状态为 {w['status']}，只有 in_review 才能验收。")
    latest = _latest_attempt(conn, w["id"])
    if latest is None or latest["status"] != "delivered":
        die(f"工作项 {w['id']} 最新的 Attempt 尚未 delivered，不能验收。")
    _validate_reviewer(conn, w, args.agent, latest)
    has_handoff = conn.execute("SELECT id FROM handoffs WHERE work_id=? LIMIT 1", (w["id"],)).fetchone()
    verified_art = conn.execute(
        "SELECT id FROM artifacts WHERE work_id=? AND verification='verified' LIMIT 1", (w["id"],)
    ).fetchone()
    if has_handoff and not verified_art:
        die(f"工作项 {w['id']} 存在交接包，但尚无已核验产物（verification=verified）；"
            "交接确认 ≠ 完成，不能仅凭接手方 complete 验收。先用 acc artifact verify 核验至少一个产物。")
    conn.execute("UPDATE work_items SET status='done', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (now(), w["id"]))
    hs = conn.execute(
        "SELECT id FROM handoffs WHERE work_id=? AND to_attempt=? AND status='acknowledged'",
        (w["id"], latest["id"]),
    ).fetchall()
    for h in hs:
        conn.execute("UPDATE handoffs SET status='verified', updated_at=? WHERE id=?", (now(), h["id"]))
        log(conn, "handoff.verified", args.agent, work_id=w["id"], attempt_id=latest["id"], agent_id=args.agent,
            payload={"handoff": h["id"], "note": args.note, "via": "work.accept"})
    log(conn, "work.accepted", args.agent, work_id=w["id"], attempt_id=latest["id"], agent_id=args.agent,
        payload={"note": args.note, "handoffs": [h["id"] for h in hs], "attempt": latest["id"]})
    conn.commit()
    print(f"{args.agent} 已验收通过 {w['id']}（依据 Attempt {latest['id']}）→ done。")
    if hs:
        print("同时将交接包标记为 verified：" + "、".join(h["id"] for h in hs))


def cmd_work_reject(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    _import_v06("acc_claims").check_work_version(w, getattr(args, "expected_version", None))
    if w["status"] != "in_review":
        die(f"工作项 {w['id']} 状态为 {w['status']}，只有 in_review 才能退回。")
    latest = _latest_attempt(conn, w["id"])
    if latest is None or latest["status"] != "delivered":
        die(f"工作项 {w['id']} 最新的 Attempt 尚未 delivered，不能退回。")
    _validate_reviewer(conn, w, args.agent, latest)
    conn.execute("UPDATE work_items SET status='open', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (now(), w["id"]))
    log(conn, "work.rejected", args.agent, work_id=w["id"], attempt_id=latest["id"], agent_id=args.agent,
        payload={"note": args.note, "attempt": latest["id"]})
    conn.commit()
    print(f"{args.agent} 已退回 {w['id']}（依据 Attempt {latest['id']}）→ open。")
    print(f"下一步：为新 Attempt 登记新 Session（或复用 active Session），acc attempt start --work {w['id']} --session <S-id>。")


def cmd_session_register(args):
    conn = connect()
    get_row(conn, "agents", args.agent, "Agent")
    sid = next_id(conn, "sessions", "S")
    conn.execute(
        "INSERT INTO sessions(id, agent_id, title, external_ref, managed_by, status, created_at) VALUES (?,?,?,?,?,?,?)",
        (sid, args.agent, args.title, args.ref, args.managed_by, "active", now()),
    )
    log(conn, "session.registered", "user", agent_id=args.agent,
        payload={"session": sid, "managed_by": args.managed_by, "ref": args.ref})
    conn.commit()
    print(f"已登记会话 {sid}（agent={args.agent}，managed_by={args.managed_by}）")


def cmd_session_close(args):
    conn = connect()
    s = get_row(conn, "sessions", args.id, "Session")
    conn.execute("UPDATE sessions SET status='closed', closed_at=? WHERE id=?", (now(), s["id"]))
    log(conn, "session.closed", "user", agent_id=s["agent_id"], payload={"session": s["id"]})
    conn.commit()
    print(f"会话 {s['id']} 已关闭")


def cmd_attempt_start(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    _import_v06("acc_claims").check_work_version(w, getattr(args, "expected_version", None))
    s = get_row(conn, "sessions", args.session, "Session")
    if w["status"] == "done":
        die(f"工作项 {w['id']} 已完成（done），不能开始新的 Attempt；如需返工请新建工作项。")
    if s["status"] != "active":
        die(f"Session {s['id']} 不是 active 状态。")
    ag = get_row(conn, "agents", s["agent_id"], "Agent")
    if ag["quota_state"] in UNAVAILABLE_QUOTA:
        die(f"Agent {ag['id']} 当前 quota_state={ag['quota_state']}，不可派单；请先更新配额状态或换 Agent。")
    running = conn.execute(
        "SELECT id FROM attempts WHERE work_id=? AND status='running'", (w["id"],)
    ).fetchone()
    if running:
        die(f"工作项 {w['id']} 已有运行中的 Attempt {running['id']}；请先 complete / fail 它。")
    n = conn.execute("SELECT COALESCE(MAX(attempt_no), 0) FROM attempts WHERE work_id=?", (w["id"],)).fetchone()[0] + 1
    aid = next_id(conn, "attempts", "A")
    conn.execute(
        "INSERT INTO attempts(id, work_id, session_id, agent_id, attempt_no, fence, status, note, started_at, last_heartbeat_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (aid, w["id"], s["id"], s["agent_id"], n, n, "running", args.note, now(), now()),
    )
    conn.execute("UPDATE work_items SET status='in_progress', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (now(), w["id"]))
    log(conn, "attempt.started", s["agent_id"], work_id=w["id"], attempt_id=aid, agent_id=s["agent_id"],
        payload={"session": s["id"], "attempt_no": n, "fence": n})
    conn.commit()
    print(f"已开始 {aid}（work={w['id']}，agent={s['agent_id']}，session={s['id']}，fence={n}）")


def cmd_attempt_progress(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    if not any([args.note, args.done, args.next, args.blocked]):
        die("至少提供 --note / --done / --next / --blocked 之一。")
    payload = {"note": args.note or "", "done": args.done, "next": args.next, "blocked": args.blocked,
               "source": "agent_self_report"}
    conn.execute("UPDATE attempts SET last_heartbeat_at=? WHERE id=?", (now(), a["id"]))
    conn.execute("UPDATE attempt_watches SET last_heartbeat_at=?, last_check_at=? WHERE attempt_id=?", (now(), now(), a["id"]))
    log(conn, "attempt.progress", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload=payload)
    conn.commit()
    parts = []
    if args.done:
        parts.append(f"已完成：{args.done}")
    if args.next:
        parts.append(f"下一步：{args.next}")
    if args.blocked:
        parts.append(f"阻塞：{args.blocked}")
    if args.note:
        parts.append(f"备注：{args.note}")
    print("已记录进度（Agent 自述）：" + "；".join(parts))


def cmd_attempt_artifact(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    _require_resume_ack(conn, a["work_id"], "登记产物")
    art = next_id(conn, "artifacts", "ART")
    conn.execute(
        "INSERT INTO artifacts(id, work_id, attempt_id, kind, locator, description, created_at) VALUES (?,?,?,?,?,?,?)",
        (art, a["work_id"], a["id"], args.kind, args.locator, args.desc, now()),
    )
    log(conn, "artifact.added", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"artifact": art, "kind": args.kind, "locator": args.locator})
    conn.commit()
    print(f"已登记产物 {art}：[{args.kind}] {args.locator}（verification=registered，仅登记不代表已核验）")


def cmd_artifact_verify(args):
    conn = connect()
    art = get_row(conn, "artifacts", args.id, "Artifact")
    if args.by != "user":
        # 核验人必须符合工作项 reviewer 规则，且不能是产物所属 Attempt 的执行 Agent。
        w = get_row(conn, "work_items", art["work_id"], "工作项")
        latest = _latest_attempt(conn, art["work_id"])
        _validate_reviewer(conn, w, args.by, latest)
        if art["attempt_id"]:
            producer = conn.execute(
                "SELECT agent_id FROM attempts WHERE id=?", (art["attempt_id"],)
            ).fetchone()
            if producer is not None and producer["agent_id"] == args.by:
                die(f"核验人 {args.by} 不能同时是产物 {art['id']} 所属 Attempt {art['attempt_id']} 的执行 Agent（禁止自验）。")
    conn.execute(
        "UPDATE artifacts SET verification=?, verified_by=?, verified_at=?, verification_note=? WHERE id=?",
        (args.status, args.by, now(), args.note, art["id"]),
    )
    # 同步尚未验收的交接包中的产物核验状态，避免 show 看到旧快照
    for h in conn.execute(
        "SELECT id, payload FROM handoffs WHERE work_id=? AND status != 'verified'", (art["work_id"],)
    ).fetchall():
        payload = json.loads(h["payload"])
        changed = False
        for f in payload.get("facts", []):
            if f.get("artifact_id") == art["id"] or (not f.get("artifact_id") and f.get("locator") == art["locator"]):
                f["verification"] = args.status
                f["verified_by"] = args.by
                changed = True
        if changed:
            conn.execute("UPDATE handoffs SET payload=?, updated_at=? WHERE id=?",
                         (json.dumps(payload, ensure_ascii=False, indent=2), now(), h["id"]))
    log(conn, f"artifact.{args.status}", args.by, work_id=art["work_id"], attempt_id=art["attempt_id"],
        agent_id=args.by, payload={"artifact": art["id"], "status": args.status, "note": args.note})
    conn.commit()
    label = "已核验" if args.status == "verified" else "核验未通过"
    print(f"产物 {art['id']} → {label}（by {args.by}）" + (f"：{args.note}" if args.note else ""))


def cmd_artifact_list(args):
    conn = connect()
    if args.work:
        rows = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (args.work,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM artifacts ORDER BY id").fetchall()
    print_table(
        [[r["id"], r["work_id"], r["attempt_id"] or "-", r["kind"], r["locator"], r["verification"],
          r["verified_by"] or ""] for r in rows],
        ["id", "work", "attempt", "kind", "locator", "verification", "verified_by"],
    )


AGENT_FAILURE_REASONS = ("quota_exhausted", "rate_limited", "process_exit", "session_closed",
                         "protocol_error", "agent_unresponsive", "other")
INFRA_FAILURE_REASONS = ("network_unreachable", "acc_service_fault")


def cmd_attempt_fail(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    if args.reason in INFRA_FAILURE_REASONS:
        die(f"{args.reason} 属于网络/ACC 服务故障，不应把 Agent 标记为 failed；"
            f"请改用 acc incident record --kind {args.reason} --work {a['work_id']} --detail \"...\" 记录环境事件。")
    if args.reason not in AGENT_FAILURE_REASONS:
        die(f"未知失效原因 {args.reason}；可选：{', '.join(AGENT_FAILURE_REASONS)}")
    ts = now()
    conn.execute(
        "UPDATE attempts SET status='failed', ended_at=?, note=?, failure_reason=?, failure_detail=? WHERE id=?",
        (ts, f"{args.reason}: {args.detail}" if args.detail else args.reason,
         args.reason, args.detail or f"failure_reason={args.reason}", a["id"]),
    )
    conn.execute("UPDATE work_items SET status='blocked', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (ts, a["work_id"]))
    conn.execute("UPDATE attempt_watches SET status='detected', last_check_at=? WHERE attempt_id=?", (ts, a["id"]))
    log(conn, "attempt.failed", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"reason": args.reason, "detail": args.detail, "source": "explicit_report"})
    log(conn, "failure.detected", "agent", work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"reason": args.reason, "detail": args.detail, "source": "explicit_report", "detected_at": ts})
    if args.reason == "quota_exhausted":
        log(conn, "quota.exhausted", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
            payload={"detail": args.detail})
    conn.commit()
    print(f"已记录失效：{a['id']}（{args.reason}）。工作项 {a['work_id']} → blocked。")
    print(f"下一步：acc route --work {a['work_id']}；然后 acc handoff prepare --work {a['work_id']} --from-attempt {a['id']} --to-agent <接手 Agent>")
    print("提示：网络中断/ACC 服务故障不是 Agent 失效，请用 acc incident record 记录；Agent 进程/心跳由 acc attempt monitor 检测。")


def cmd_attempt_complete(args):
    conn = connect()
    a = check_fence(conn, args.attempt, args.fence)
    _require_resume_ack(conn, a["work_id"], "完成 Attempt")
    conn.execute("UPDATE attempts SET status='delivered', ended_at=?, note=?, summary=? WHERE id=?",
                 (now(), args.summary, args.summary, a["id"]))
    conn.execute("UPDATE work_items SET status='in_review', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (now(), a["work_id"]))
    log(conn, "attempt.completed", a["agent_id"], work_id=a["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"summary": args.summary, "source": "agent_self_report"})
    conn.commit()
    print(f"已标记 {a['id']} 为 delivered（自述完成）；工作项 {a['work_id']} → in_review，等待验收。")


def cmd_route(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    failed = conn.execute(
        "SELECT * FROM attempts WHERE work_id=? AND status='failed' ORDER BY attempt_no DESC LIMIT 1", (w["id"],)
    ).fetchone()
    if failed is None:
        print(f"工作项 {w['id']} 没有失效的 Attempt，无需路由。")
        return
    fs = get_row(conn, "sessions", failed["session_id"], "Session")
    fa = get_row(conn, "agents", failed["agent_id"], "Agent")
    rows = conn.execute(
        "SELECT * FROM agents WHERE role IN ('executor','both') AND id != ? ORDER BY id", (failed["agent_id"],)
    ).fetchall()
    available = [c for c in rows if c["quota_state"] not in UNAVAILABLE_QUOTA]
    unavailable = [c for c in rows if c["quota_state"] in UNAVAILABLE_QUOTA]

    print(f"路由建议（{w['id']}，失效尝试 {failed['id']} / {failed['agent_id']}，原因：{failed['note']}）")
    print("  1. 同会话换模型        — " + ("可用（Managed 会话）" if fs["managed_by"] == "acc"
                                         else f"不可用（External 会话 managed_by={fs['managed_by']}，ACC 不能控制）"))
    if fa["quota_state"] in UNAVAILABLE_QUOTA:
        print(f"  2. 同 Agent 新会话     — 暂不可用（{fa['id']} quota_state={fa['quota_state']}"
              + (f"，重置时间 {fa['quota_reset_at']}" if fa["quota_reset_at"] else "") + "）")
    else:
        print(f"  2. 同 Agent 新会话     — 可尝试（{fa['id']} quota_state={fa['quota_state']}）")
    if available:
        desc = []
        for c in available:
            caps = c["capabilities"] or "unknown"
            warn = "，能力未验证" if caps == "unknown" else ""
            desc.append(f"{c['id']}（{c['name']}，capabilities={caps}{warn}）")
        print("  3. 换 Agent            — 可切换：" + "、".join(desc))
    else:
        print("  3. 换 Agent            — 当前没有可用执行者（其余执行者均缺额度/被禁用或不存在）")
    if unavailable:
        print("     已排除：" + "、".join(
            f"{c['id']}（quota_state={c['quota_state']}" + (f"，重置时间 {c['quota_reset_at']}" if c["quota_reset_at"] else "") + "）"
            for c in unavailable))
    reset_hint = f"（{failed['agent_id']} 重置时间：{fa['quota_reset_at']}）" if fa["quota_reset_at"] else "（重置时间未知）"
    print(f"  4. wait_for_reset      — 等待 {failed['agent_id']} 的免费额度重置后再开新会话 {reset_hint}")
    print("  5. 人工桥接            — 始终可用（把精简接手包粘贴给任一 Agent）")

    if available:
        first = available[0]
        print(f"建议：优先 3 → 换 Agent {first['id']}；派单前用 `acc agent quota` 确认其额度并核实 capabilities。")
    elif fa["quota_state"] not in UNAVAILABLE_QUOTA:
        print(f"建议：优先 2 → {fa['id']} 开新会话；或 4 wait_for_reset / 5 人工桥接。")
    else:
        print("建议：4 wait_for_reset 或 5 人工桥接；恢复可用后先更新 `acc agent quota --id <id> --state available`。")
    print(f"提示：若选择换 Agent，运行 acc handoff prepare --work {w['id']} --from-attempt {failed['id']} --to-agent <Agent>")


def cmd_handoff_prepare(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    a = get_row(conn, "attempts", args.from_attempt, "Attempt")
    if a["work_id"] != w["id"]:
        die(f"Attempt {a['id']} 不属于工作项 {w['id']}。")
    if a["status"] != "failed":
        die(f"Attempt {a['id']} 状态为 {a['status']}，只有 failed 的尝试才能生成交接包。")
    to_agent = get_row(conn, "agents", args.to_agent, "Agent")
    if to_agent["id"] == a["agent_id"]:
        die("接手 Agent 不能与失效 Agent 相同；同 Agent 续接请直接开新会话。")
    if to_agent["quota_state"] in UNAVAILABLE_QUOTA:
        die(f"接手 Agent {to_agent['id']} 当前 quota_state={to_agent['quota_state']}，不可派单；"
            "请先用 `acc agent quota` 更新额度状态，或改选其他 Agent / wait_for_reset。")

    if args.snapshot_path:
        snap = _workspace_snapshot(args.snapshot_path)
        locator = f"snapshot:{snap['path']}@{snap['head'] or 'nogit'}"
        snap_bits = []
        if snap["head"]:
            snap_bits.append(f"git HEAD {snap['head']}")
            snap_bits.append(f"dirty {len(snap['dirty'])} 个文件")
            if snap["diffstat"]:
                snap_bits.append(snap["diffstat"])
        else:
            snap_bits.append(f"非 git 目录：{snap['file_count']} 个文件 / {snap['bytes']} 字节")
        art_snap = next_id(conn, "artifacts", "ART")
        conn.execute(
            "INSERT INTO artifacts(id, work_id, attempt_id, kind, locator, description, created_at) VALUES (?,?,?,?,?,?,?)",
            (art_snap, w["id"], a["id"], "snapshot", locator, _short("；".join(snap_bits), 240), now()),
        )
        log(conn, "workspace.snapshot", "acc", work_id=w["id"], attempt_id=a["id"],
            payload={**snap, "artifact": art_snap, "note": "handoff.prepare snapshot"})

    arts = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
    facts = [{"kind": x["kind"], "locator": x["locator"], "description": x["description"], "attempt": x["attempt_id"],
              "verification": x["verification"] or "registered", "verified_by": x["verified_by"],
              "artifact_id": x["id"]} for x in arts]
    reports = []
    last_progress_next = None
    for e in conn.execute(
        "SELECT payload FROM events WHERE attempt_id=? AND type='attempt.progress' ORDER BY seq", (a["id"],)
    ).fetchall():
        pl = json.loads(e["payload"])
        parts = []
        if pl.get("done"):
            parts.append(f"已完成：{pl['done']}")
        if pl.get("next"):
            parts.append(f"下一步：{pl['next']}")
            last_progress_next = pl["next"]
        if pl.get("blocked"):
            parts.append(f"阻塞：{pl['blocked']}")
        if pl.get("note"):
            parts.append(pl["note"])
        if parts:
            reports.append("；".join(parts))
    reason = a["note"] or "failed"
    inferences = [
        f"上一尝试 {a['id']} 由 {a['agent_id']} 执行，因 {reason} 失效；工作项当前状态为 blocked。",
        "未观察到该工作项的 attempt.completed 事件，因此按 ACC 规则推断：验收标准尚未全部满足。",
    ]
    unknowns = args.unknown or ["接手后需自行核对上述产物的当前状态与完整性（ACC 不做全量内容重放）。"]
    next_steps = args.next or (["按“下一步动作 / 建议下一步”继续未完成部分。"]
                               + (["完成后运行验收命令（若已提供），再回报结果。"] if args.verify_cmd else []))
    do_not_redo = args.do_not_redo or []
    constraints = args.constraint or []
    in_progress = args.in_progress or []
    do_not_revert = args.do_not_revert or []
    decisions = args.decision or []
    acceptance_checks = []
    for c in _json_str_list(w["acceptance_checks"]) + (getattr(args, "acceptance_check", None) or []):
        c = " ".join(str(c).split())
        if c and c not in acceptance_checks:
            acceptance_checks.append(c)
    files_to_read = []
    for p in (getattr(args, "file_to_read", None) or []):
        p = str(p or "").strip().replace("\\", "/")
        if not _is_repo_relative_locator(p):
            die(f"--file-to-read 必须是工作目录内相对路径（不能是绝对路径、含 .. 或盘符）：{p or '（空）'}")
        if p not in files_to_read:
            files_to_read.append(p)
    next_action = args.next_action or last_progress_next or (next_steps[0] if next_steps else None)
    fence = conn.execute("SELECT COALESCE(MAX(fence),0) FROM attempts WHERE work_id=?", (w["id"],)).fetchone()[0] + 1
    target_cap = {"state": "unknown", "evidence": ""}
    try:
        target_cap = _import_v06("acc_continuity").get_capability(conn, to_agent["id"], "handoff", "receive")
    except Exception:
        pass

    hid = next_id(conn, "handoffs", "H")
    payload = {
        "handoff_id": hid,
        "work": {"id": w["id"], "title": w["title"], "goal": w["goal"], "acceptance": w["acceptance"]},
        "from": {"agent": a["agent_id"], "attempt": a["id"], "session": a["session_id"], "failure": reason},
        "to": {"agent": to_agent["id"], "handoff_receive_capability": target_cap.get("state", "unknown")},
        "fence": fence,
        "entry_commit": args.entry_commit,
        "next_action": next_action,
        "verify_cmd": args.verify_cmd,
        "facts": facts,
        "self_reports": reports,
        "inferences": inferences,
        "unknowns": unknowns,
        "next_steps": next_steps,
        "do_not_redo": do_not_redo,
        "constraints": constraints,
        "decisions": decisions,
        "in_progress": in_progress,
        "do_not_revert": do_not_revert,
        "schema": 2,
        "acceptance_checks": acceptance_checks,
        "files_to_read": files_to_read,
    }
    t = now()
    conn.execute(
        "INSERT INTO handoffs(id, work_id, from_attempt, to_agent, status, payload, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (hid, w["id"], a["id"], to_agent["id"], "draft", json.dumps(payload, ensure_ascii=False, indent=2), t, t),
    )
    log(conn, "handoff.prepared", "acc", work_id=w["id"], attempt_id=a["id"], agent_id=to_agent["id"],
        payload={"handoff": hid, "to_agent": to_agent["id"], "fence": fence,
                 "acceptance_checks": len(acceptance_checks), "files_to_read": len(files_to_read)})
    conn.commit()
    print(f"已生成交接包 {hid}（draft，目标 {to_agent['id']}，fence={fence}）")
    if target_cap.get("state") != "supported":
        print(f"注意：目标 {to_agent['id']} 的 handoff.receive 能力为 {target_cap.get('state', 'unknown')}；"
              "本交接需脚本/人工驱动接手方读取 resume，不宣称目标 Agent 已能自动接续。")
        print(f"      能力声明参考：acc adapter declare --agent {to_agent['id']} --layer handoff --capability receive "
              "--state supported --evidence \"<实测依据>\"")
    print(f"查看完整包：acc handoff show --id {hid} --format md")
    print(f"接手方精简入口：acc resume --work {w['id']}；或写入项目：acc resume --work {w['id']} --write <项目目录>")
    print(f"接手者 {to_agent['id']} 开好新会话后：acc attempt start --work {w['id']} --session <S-id>，再 acc handoff deliver --id {hid} --to-attempt <A-id>")


def cmd_handoff_show(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if args.format == "json":
        print(json.dumps(json.loads(h["payload"]), ensure_ascii=False, indent=2))
    else:
        print(render_handoff_md(h))


def cmd_handoff_deliver(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if h["status"] != "draft":
        die(f"Handoff {h['id']} 状态为 {h['status']}，只有 draft 才能 deliver。")
    a = get_row(conn, "attempts", args.to_attempt, "Attempt")
    if a["work_id"] != h["work_id"]:
        die(f"Attempt {a['id']} 不属于工作项 {h['work_id']}。")
    if a["agent_id"] != h["to_agent"]:
        die(f"Attempt {a['id']} 的 agent 为 {a['agent_id']}，与交接包目标 {h['to_agent']} 不一致。")
    if a["status"] != "running":
        die(f"Attempt {a['id']} 状态为 {a['status']}，不是 running。")
    conn.execute("UPDATE handoffs SET to_attempt=?, status='delivered', updated_at=? WHERE id=?", (a["id"], now(), h["id"]))
    log(conn, "handoff.delivered", "acc", work_id=h["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"handoff": h["id"], "to_attempt": a["id"]})
    conn.commit()
    print(f"交接包 {h['id']} 已投递给 {a['agent_id']} / {a['id']}（delivered）。等待接手者确认。")


def _handoff_payload_sha(h) -> str:
    import hashlib
    return hashlib.sha256((h["payload"] or "").encode("utf-8", errors="ignore")).hexdigest()


def _record_resume_ack(conn, work_id: str, h, by: str = "agent"):
    """记录接手方已读交接包（acc resume --ack 或 handoff ack 均可）。"""
    t = now()
    conn.execute(
        "INSERT OR REPLACE INTO resume_acks(work_id, handoff_id, payload_sha256, acked_by, acked_at) "
        "VALUES (?,?,?,?,?)",
        (work_id, h["id"], _handoff_payload_sha(h), by, t),
    )
    log(conn, "resume.acknowledged", by, work_id=work_id, payload={"handoff": h["id"], "by": by})
    return t


def _resume_ack_status(conn, w) -> dict:
    h = conn.execute(
        "SELECT * FROM handoffs WHERE work_id=? ORDER BY id DESC LIMIT 1", (w["id"],)
    ).fetchone()
    if not h:
        return {"required": False, "acked": True, "handoff_id": None, "acked_at": None}
    ack = conn.execute("SELECT * FROM resume_acks WHERE work_id=?", (w["id"],)).fetchone()
    sha = _handoff_payload_sha(h)
    acked = bool(ack and ack["handoff_id"] == h["id"] and ack["payload_sha256"] == sha)
    required = h["status"] == "delivered"
    return {"required": required, "acked": acked or not required, "handoff_id": h["id"],
            "handoff_status": h["status"], "acked_at": ack["acked_at"] if ack else None,
            "acked_by": ack["acked_by"] if ack else None}


def _require_resume_ack(conn, work_id: str, action: str = "写操作"):
    """接手方在确认交接包前，工作项写操作一律挂起。"""
    h = conn.execute(
        "SELECT * FROM handoffs WHERE work_id=? ORDER BY id DESC LIMIT 1", (work_id,)
    ).fetchone()
    if not h or h["status"] != "delivered":
        return
    ack = conn.execute("SELECT * FROM resume_acks WHERE work_id=?", (work_id,)).fetchone()
    if ack and ack["handoff_id"] == h["id"] and ack["payload_sha256"] == _handoff_payload_sha(h):
        return
    die(f"接手门禁：交接包 {h['id']} 已投递但尚未确认，{action}已挂起。"
        f"请先运行 acc resume --work {work_id} --ack（先读“已决策/进行中/禁止回滚”三行）再继续。")


def cmd_handoff_ack(args):
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if h["status"] != "delivered":
        die(f"Handoff {h['id']} 状态为 {h['status']}，只有 delivered 才能 ack。")
    a = check_fence(conn, args.attempt, args.fence)
    if a["id"] != h["to_attempt"]:
        die(f"ack 的 Attempt {a['id']} 不是交接包的接手 Attempt {h['to_attempt']}。")
    conn.execute("UPDATE handoffs SET status='acknowledged', updated_at=? WHERE id=?", (now(), h["id"]))
    _record_resume_ack(conn, h["work_id"], h, by=a["agent_id"])
    log(conn, "handoff.acknowledged", a["agent_id"], work_id=h["work_id"], attempt_id=a["id"], agent_id=a["agent_id"],
        payload={"handoff": h["id"], "note": args.note, "source": "agent_self_report"})
    conn.commit()
    print(f"{a['agent_id']} 已确认接手 {h['id']}：“{args.note}”")


def _verify_repo_package(repo_path: str, fmt: str = "text") -> int:
    ad = _import_v06("acc_decisions")
    repo = Path(repo_path).expanduser().resolve()
    if not repo.is_dir():
        die(f"项目目录不存在：{repo}")
    hp = repo / ".acc" / "HANDOFF.json"
    if hp.is_file():
        try:
            snap = json.loads(hp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            snap = {"repo": str(repo)}
    else:
        hc = _import_v06("acc_handoff_collect")
        snap = hc.build_snapshot(repo)
    comp = ad.completeness_check(snap, repo=repo)
    metric = ad.write_rollback_metric(repo)
    comp["rollback_conflicts"] = metric.get("rollback_conflicts") or []
    comp["rollback_conflict_count"] = metric.get("rollback_conflict_count", 0)
    comp["rollback_conflict_rate"] = metric.get("rollback_conflict_rate", 0.0)
    if fmt == "json":
        print(json.dumps(comp, ensure_ascii=False, indent=2))
    else:
        print(f"ACC 交接包完整性自检 · {snap.get('repo_name') or repo.name}")
        print(f"状态：{comp['status']}")
        for c in comp.get("checks") or []:
            print(f"- [{'通过' if c.get('ok') else '缺项'}] {c.get('label')}：{c.get('detail')}")
        print(f"回滚冲突：{comp['rollback_conflict_count']} 处（回滚冲突率 {comp['rollback_conflict_rate']}）")
        for cf in comp.get("rollback_conflicts") or []:
            print(f"  - 禁止内容 '{cf.get('term')}' 重新出现在 `{cf.get('path')}`（决策：{cf.get('text')}）")
        if comp["status"] != "ok":
            print("结论：needs_review —— 缺项已标注，不要当作完整交接包直接交给接手方。")
    return 0 if comp["status"] == "ok" else 1


def cmd_handoff_verify(args):
    if getattr(args, "repo", None):
        return _verify_repo_package(args.repo, getattr(args, "format", "text"))
    if not getattr(args, "id", None):
        die("handoff verify 需要 --id <H-id>（工作项交接包）或 --repo <目录>（项目交接包完整性自检）。")
    if not getattr(args, "agent", None):
        die("工作项交接包验收需要 --agent <验收人>。")
    conn = connect()
    h = get_row(conn, "handoffs", args.id, "Handoff")
    if h["status"] != "acknowledged":
        die(f"Handoff {h['id']} 状态为 {h['status']}，只有 acknowledged 才能 verify。")
    w = get_row(conn, "work_items", h["work_id"], "工作项")
    if w["status"] != "in_review":
        die(f"工作项 {w['id']} 状态为 {w['status']}，只有接手 Attempt 已 complete 并进入 in_review 后才能验收交接包。")
    to_attempt = get_row(conn, "attempts", h["to_attempt"], "接手 Attempt")
    if to_attempt["status"] != "delivered":
        die(f"接手 Attempt {to_attempt['id']} 状态为 {to_attempt['status']}，尚未 delivered，不能 verify。")
    latest = _latest_attempt(conn, w["id"])
    if latest is None or latest["id"] != to_attempt["id"]:
        die(f"交接包 {h['id']} 的接手 Attempt {to_attempt['id']} 不是工作项 {w['id']} 的最新 Attempt，不能据此验收。")
    _validate_reviewer(conn, w, args.agent, to_attempt)
    verified_art = conn.execute(
        "SELECT id FROM artifacts WHERE work_id=? AND verification='verified' LIMIT 1", (w["id"],)
    ).fetchone()
    if not verified_art:
        die(f"交接包 {h['id']} 验收前必须至少有一个已核验产物（verification=verified）；"
            "请先运行 acc artifact verify --id <ART-id> --by <验收人> --note \"核验证据\"。")
    hp = json.loads(h["payload"] or "{}")
    checks = [
        {"id": "decisions", "label": "已决策（用户明确指令）",
         "ok": bool(hp.get("decisions") or hp.get("constraints")),
         "detail": f"{len(hp.get('decisions') or [])} 条决策 / {len(hp.get('constraints') or [])} 条约束"},
        {"id": "in_progress", "label": "进行中 / 未完成",
         "ok": bool(hp.get("in_progress")), "detail": f"{len(hp.get('in_progress') or [])} 条"},
        {"id": "do_not_revert", "label": "禁止回滚",
         "ok": bool(hp.get("do_not_revert")), "detail": f"{len(hp.get('do_not_revert') or [])} 条"},
    ]
    failed = [c["id"] for c in checks if not c["ok"]]
    completeness = {
        "status": "ok" if not failed else "needs_review",
        "checks": checks,
        "failed": failed,
        "rollback_conflict_count": int(hp.get("rollback_conflict_count") or 0),
        "rollback_conflict_rate": float(hp.get("rollback_conflict_rate") or 0.0),
    }
    if failed and getattr(args, "require_complete", False):
        die(f"交接包 {h['id']} 完整性自检 needs_review（缺少：{', '.join(failed)}），"
            "请补齐 --decision/--in-progress/--do-not-revert 后重新生成。")
    conn.execute("UPDATE handoffs SET status='verified', updated_at=? WHERE id=?", (now(), h["id"]))
    conn.execute("UPDATE work_items SET status='done', version=COALESCE(version,1)+1, updated_at=? WHERE id=?", (now(), w["id"]))
    log(conn, "handoff.verified", args.agent, work_id=w["id"], attempt_id=to_attempt["id"], agent_id=args.agent,
        payload={"handoff": h["id"], "note": args.note, "completeness": completeness})
    log(conn, "work.accepted", args.agent, work_id=w["id"], attempt_id=to_attempt["id"], agent_id=args.agent,
        payload={"note": args.note, "handoffs": [h["id"]], "attempt": to_attempt["id"], "via": "handoff.verify"})
    conn.commit()
    if completeness["status"] != "ok":
        print(f"完整性自检：needs_review（缺少：{', '.join(failed)}）；已记录，不要把本包当完整交接。")
    print(f"{args.agent} 已验收交接包 {h['id']}（依据接手 Attempt {to_attempt['id']}）；工作项 {w['id']} → done；"
          f"回滚冲突率 {completeness['rollback_conflict_rate']}。")


def cmd_inbox(args):
    conn = connect()
    rows = conn.execute(
        "SELECT h.*, w.title FROM handoffs h JOIN work_items w ON w.id = h.work_id "
        "WHERE h.to_agent=? AND h.status != 'verified' ORDER BY h.id",
        (args.agent,),
    ).fetchall()
    if not rows:
        print(f"{args.agent} 的收件箱为空。")
        return
    for h in rows:
        print(f"{h['id']}  [{h['status']}]  {h['work_id']} {h['title']}")
    print("查看交接包：acc handoff show --id <H-id> --format md")


def _short(s, limit: int = 160) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _json_str_list(raw) -> list:
    """读取数据库/交接包里的字符串列表字段；兼容 NULL、旧库与非法 JSON。"""
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(obj, list):
        return []
    return [str(x).strip() for x in obj if str(x).strip()]


def _latest_progress(conn, attempt_id=None):
    if not attempt_id:
        return {}
    e = conn.execute(
        "SELECT payload FROM events WHERE attempt_id=? AND type='attempt.progress' ORDER BY seq DESC LIMIT 1",
        (attempt_id,),
    ).fetchone()
    return json.loads(e["payload"]) if e else {}


def _is_repo_relative_locator(locator: str) -> bool:
    """lean resume 只展示仓库内相对路径，避免把试验证据目录/绝对路径带给接手 Agent。"""
    s = (locator or "").strip().replace("\\", "/")
    if not s or s.startswith("/") or s.startswith("~") or ":" in s:
        return False
    return ".." not in [p for p in s.split("/") if p]


def _lean_pending(w, latest, h, pending_approvals_total: int) -> str:
    """lean resume 不携带操作方命令，只告诉接手 Agent 当前该做什么/不该做什么。"""
    if w["status"] == "in_review":
        pending = "等待验收人完成验收；接手者不要自行验收或修改状态。"
    elif w["status"] == "done":
        pending = "已完成，无需接手。"
    elif latest and latest["status"] == "failed":
        if h and h["status"] in ("draft", "delivered", "acknowledged"):
            pending = "交接包已就绪；直接从“下一步动作 / 建议下一步”开始，完成后汇报改动与测试结果。交接状态由操作方登记。"
        else:
            pending = "尚无可用交接包：需操作方先生成交接包后再接手。"
    elif latest and latest["status"] == "running":
        pending = "之前尝试仍标记为运行中：先由操作方确认失效并处理，接手者暂不要覆盖其改动。"
    else:
        pending = "尚未开始或已退回：需操作方登记会话与尝试后再接手。"
    if pending_approvals_total:
        pending = f"待审批 {pending_approvals_total} 项由用户/验收人处理，接手者不要代为决定。" + pending
    return pending


def build_resume(conn, w, profile: str = "lean") -> dict:
    """接手方的精简入口：一次查询拿到定位所需的最小充分信息（目标受控，约 1–2 KB）。"""
    expire_approvals(conn)
    latest = _latest_attempt(conn, w["id"])
    progress = _latest_progress(conn, latest["id"]) if latest else {}
    h = conn.execute(
        "SELECT * FROM handoffs WHERE work_id=? ORDER BY id DESC LIMIT 1", (w["id"],)
    ).fetchone()
    hp = json.loads(h["payload"]) if h else {}
    arts = conn.execute(
        "SELECT * FROM artifacts WHERE work_id=? ORDER BY "
        "CASE verification WHEN 'verified' THEN 0 WHEN 'registered' THEN 1 ELSE 2 END, id",
        (w["id"],),
    ).fetchall()
    pending_approvals = conn.execute(
        "SELECT * FROM approvals WHERE work_id=? AND status='pending' ORDER BY id LIMIT 5", (w["id"],)
    ).fetchall()
    pending_approvals_total = conn.execute(
        "SELECT COUNT(*) FROM approvals WHERE work_id=? AND status='pending'", (w["id"],)
    ).fetchone()[0]
    if w["status"] == "in_review":
        pending = f"等待验收：由 {w['reviewer'] or 'reviewer/both 角色 Agent'} 运行 acc work accept/reject --work {w['id']} --agent <验收人> --note \"...\""
    elif w["status"] == "done":
        pending = "已完成，无需接手。"
    elif latest and latest["status"] == "failed":
        if h and h["status"] == "draft":
            pending = f"交接包 {h['id']} 已生成但尚未投递：接手者开新会话后 acc attempt start → acc handoff deliver → ack。"
        elif h and h["status"] in ("delivered", "acknowledged"):
            pending = f"交接包 {h['id']} 状态为 {h['status']}：按 resume 内容继续；先 ack（若尚未）再动手。"
        else:
            pending = f"尚无交接包：先 acc route --work {w['id']}，再 acc handoff prepare --work {w['id']} --from-attempt {latest['id']} --to-agent <接手者>。"
    elif latest and latest["status"] == "running":
        pending = f"Attempt {latest['id']} 正在运行（agent={latest['agent_id']}）；接手前先确认其已失效并执行 acc attempt fail。"
    else:
        pending = f"未开始或已退回：登记/复用 Session 后 acc attempt start --work {w['id']} --session <S-id>。"
    if pending_approvals_total:
        pending = (f"待审批 {pending_approvals_total} 项：先 acc approval decide --id <AP-id> --decision approve|reject --by user；"
                   + pending)
    artifact_rows = [{
        "id": a["id"], "kind": a["kind"], "locator": a["locator"], "description": _short(a["description"], 120),
        "verification": a["verification"] or "registered", "verified_by": a["verified_by"],
        "attempt": a["attempt_id"],
    } for a in arts[:8]]
    if profile == "lean":
        artifact_rows = [a for a in artifact_rows if _is_repo_relative_locator(a["locator"])]
    resume_checks = _json_str_list(hp.get("acceptance_checks")) if hp else []
    if not resume_checks:
        resume_checks = _json_str_list(w["acceptance_checks"])
    d = {
        "profile": profile,
        "work": {"id": w["id"], "title": w["title"], "status": w["status"], "goal": w["goal"],
                 "acceptance": w["acceptance"], "acceptance_checks": [_short(x, 300) for x in resume_checks[:10]],
                 "reviewer": w["reviewer"]},
        "latest_attempt": None if latest is None else {
            "id": latest["id"], "agent": latest["agent_id"], "status": latest["status"],
            "fence": latest["fence"], "note": _short(latest["note"], 120),
            "progress": {k: _short(v, 140) for k, v in progress.items() if v and k in ("done", "next", "blocked", "note")},
        },
        "handoff": None if h is None else {
            "id": h["id"], "status": h["status"], "from_attempt": h["from_attempt"], "to_agent": h["to_agent"],
            "to_attempt": h["to_attempt"], "entry_commit": hp.get("entry_commit"),
            "next_action": _short(hp.get("next_action"), 160), "verify_cmd": _short(hp.get("verify_cmd"), 160),
            "next_steps": [_short(x, 160) for x in hp.get("next_steps", [])[:5]],
            "do_not_redo": [_short(x, 160) for x in hp.get("do_not_redo", [])[:5]],
            "constraints": [_short(x, 160) for x in hp.get("constraints", [])[:4]],
            "decisions": [_short(x, 160) for x in hp.get("decisions", [])[:4]],
            "in_progress": [_short(x, 160) for x in hp.get("in_progress", [])[:5]],
            "do_not_revert": [_short(x, 160) for x in hp.get("do_not_revert", [])[:5]],
            "unknowns": [_short(x, 160) for x in hp.get("unknowns", [])[:4]],
            "files_to_read": [_short(x, 120) for x in hp.get("files_to_read", [])[:8]],
            "self_reports": [_short(x, 140) for x in hp.get("self_reports", [])[-3:]],
        },
        "artifacts": artifact_rows,
        "pending_approvals": [{
            "id": ap["id"], "agent": ap["agent_id"], "action": _short(ap["action"], 120),
            "scope": _short(ap["scope"], 120), "risk": ap["risk"],
            "expires_at": ap["expires_at"], "fingerprint": ap["fingerprint"],
        } for ap in pending_approvals],
        "pending_approvals_total": pending_approvals_total,
        "artifacts_total": len(arts),
        "pending": pending,
    }
    if profile == "lean":
        d["artifacts_omitted"] = len(arts) - len(artifact_rows)
        d["pending"] = _lean_pending(w, latest, h, pending_approvals_total)
        if d["handoff"]:
            d["handoff"].pop("self_reports", None)
    d["resume_ack"] = _resume_ack_status(conn, w)
    d["preflight"] = {
        "decisions": [_short(x, 180) for x in (hp.get("decisions") or [])[:5]] + [_short(x, 160) for x in (hp.get("constraints") or [])[:3]],
        "in_progress": [_short(x, 180) for x in (hp.get("in_progress") or [])[:5]] or
                       ([_short(progress.get("next"), 180)] if progress.get("next") else []),
        "do_not_revert": [_short(x, 180) for x in (hp.get("do_not_revert") or [])[:5]],
    }
    return d


def _render_resume_md_lean(d: dict) -> str:
    """默认接手入口：只给接手 Agent 必要信息，不含操作方命令、重复自述与仓库外绝对路径。"""
    w = d["work"]
    la = d["latest_attempt"]
    h = d["handoff"]
    lines = [
        f"# 接手入口 · {w['id']} {w['title']}",
        "",
        "## 接手前必读（先读三行再动手）",
        f"- 已决策约束：{'；'.join(d.get('preflight', {}).get('decisions') or []) or '（交接包未记录）'}",
        f"- 进行中：{'；'.join(d.get('preflight', {}).get('in_progress') or []) or '（交接包未记录）'}",
        f"- 禁止回滚：{'；'.join(d.get('preflight', {}).get('do_not_revert') or []) or '（无；任何“恢复/补回”前先核对）'}",
        f"- 接手确认：{('已确认 @ ' + str(d['resume_ack']['acked_at'])) if (d.get('resume_ack') or {}).get('acked') else '尚未确认；先运行 acc resume --work ' + w['id'] + ' --ack，确认前写操作挂起'}",
        "",
        "## 接手执行约束",
        "- 直接修改工作目录内文件；不要创建或更新任务清单（TaskCreate / TaskUpdate）。",
        "- 不要读取、搜索或修改工作目录外的文件；不要查找或调用交接命令行工具；交接状态登记由操作方处理。",
        "- 不要列目录或递归搜索；只读与本次修改直接相关的文件；不要读包入口（__init__.py / __main__.py）或 smoke/无关测试，除非它就是修改目标。",
        "- 不要重做“不要重复做”中的事项，不重写已完成模块；除给定验收命令外不要运行演示或额外验证命令，验收命令修改前后各运行一次即可。",
        "",
        "## 任务与当前状态",
        f"- 状态：{w['status']}；验收人：{w['reviewer'] or '（未指定）'}",
        f"- 目标：{_short(w['goal'], 180) or '（未填写）'}",
        f"- 验收标准：{_short(w['acceptance'], 180) or '（未填写）'}",
    ]
    if la:
        lines.append(f"- 最近 Attempt：{la['id']}（{la['agent']} / {la['status']} / fence={la['fence']}）")
        pr = la.get("progress") or {}
        if pr:
            bits = [f"{k}={v}" for k, v in pr.items()]
            lines.append("- 最近自述进度（未核实）：" + "；".join(bits))
    if h:
        lines.append(f"- 交接包：{h['id']}（{h['status']}），目标 {h['to_agent']} / {h['to_attempt'] or '待接手'}")
        lines.append(f"- 代码基线：{h['entry_commit'] or '（未指定）'}")
        lines.append(f"- 下一步动作：{h['next_action'] or '（未指定）'}")
        lines.append(f"- 验收命令：{h['verify_cmd'] or '（未指定）'}")
    else:
        lines.append("- 交接包：（无）")
    lines += ["", "## 验收细则（必须逐条满足）"]
    if w.get("acceptance_checks"):
        lines += [f"- {x}" for x in w["acceptance_checks"]]
    else:
        lines.append("- （未单列；以“验收标准”与“验收命令”为准）")
    if h and h.get("files_to_read"):
        lines += [
            "", "## 最小读取集",
            "- 只读以下文件及需要修改的目标：" + "、".join(f"`{x}`" for x in h["files_to_read"]),
            "- 不要列目录，不要读取其他实现、入口或 smoke 文件。",
        ]
    if d.get("pending_approvals"):
        lines += ["", "## 待审批（接手者不要代为决定）"]
        for ap in d["pending_approvals"]:
            lines.append(f"- {ap['id']} [{ap['risk']}] {ap['agent']}：{ap['action']}（由用户/验收人处理）")
        if d.get("pending_approvals_total", 0) > len(d["pending_approvals"]):
            lines.append(f"- 共 {d['pending_approvals_total']} 项待审批，均由用户/验收人处理。")
    lines += ["", "## 工作目录内产物"]
    if d["artifacts"]:
        for a in d["artifacts"]:
            by = f"·{a['verified_by']}" if a.get("verified_by") else ""
            label = {"verified": f"已核验{by}", "rejected": "核验未通过", "registered": "仅登记"}.get(a["verification"], "仅登记")
            lines.append(f"- [{label}] `{a['locator']}` — {a['description'] or '（无说明）'}（来源 {a['attempt'] or '被动快照'}）")
    else:
        lines.append("- （无仓库内相对路径产物；请直接查看工作目录现有文件与 git diff）")
    if d.get("artifacts_omitted"):
        lines.append(f"- 已省略 {d['artifacts_omitted']} 项仓库外/绝对路径或未展示产物。")
    if h:
        if h.get("do_not_redo"):
            lines += ["", "## 不要重复做"] + [f"- {x}" for x in h["do_not_redo"]]
        if h.get("constraints"):
            lines += ["", "## 约束"] + [f"- {x}" for x in h["constraints"]]
        if h.get("decisions"):
            lines += ["", "## 已做决策"] + [f"- {x}" for x in h["decisions"]]
        if h.get("in_progress"):
            lines += ["", "## 进行中 / 未完成"] + [f"- {x}" for x in h["in_progress"]]
        if h.get("do_not_revert"):
            lines += ["", "## 禁止回滚（恢复前先对照）"] + [f"- {x}" for x in h["do_not_revert"]]
        if h.get("unknowns"):
            lines += ["", "## 未知 / 待核实"] + [f"- {x}" for x in h["unknowns"]]
        if h.get("next_steps"):
            lines += ["", "## 建议下一步"] + [f"{i}. {x}" for i, x in enumerate(h["next_steps"], 1)]
    lines += ["", "## 开工与完成", f"- {d['pending']}",
              "- 完成后直接汇报改动与测试结果，不要自行验收或修改工作状态。"]
    return "\n".join(lines)


def render_resume_md(d: dict, profile: str = None) -> str:
    profile = profile or d.get("profile", "full")
    if profile == "lean":
        return _render_resume_md_lean(d)
    w = d["work"]
    la = d["latest_attempt"]
    h = d["handoff"]
    lines = [
        f"# 接手入口 · {w['id']} {w['title']}",
        "",
        "## 接手前必读（先读三行再动手）",
        f"- 已决策约束：{'；'.join(d.get('preflight', {}).get('decisions') or []) or '（交接包未记录）'}",
        f"- 进行中：{'；'.join(d.get('preflight', {}).get('in_progress') or []) or '（交接包未记录）'}",
        f"- 禁止回滚：{'；'.join(d.get('preflight', {}).get('do_not_revert') or []) or '（无；任何“恢复/补回”前先核对）'}",
        f"- 接手确认：{('已确认 @ ' + str(d['resume_ack']['acked_at'])) if (d.get('resume_ack') or {}).get('acked') else '尚未确认；先运行 acc resume --work ' + w['id'] + ' --ack，确认前写操作挂起'}",
        "",
        f"- 状态：{w['status']}；验收人：{w['reviewer'] or '（未指定）'}",
        f"- 目标：{_short(w['goal'], 180) or '（未填写）'}",
        f"- 验收标准：{_short(w['acceptance'], 180) or '（未填写）'}",
    ]
    if la:
        lines.append(f"- 最近 Attempt：{la['id']}（{la['agent']} / {la['status']} / fence={la['fence']}）")
        pr = la.get("progress") or {}
        if pr:
            bits = [f"{k}={v}" for k, v in pr.items()]
            lines.append("- 最近自述进度（未核实）：" + "；".join(bits))
    if h:
        lines.append(f"- 交接包：{h['id']}（{h['status']}），目标 {h['to_agent']} / {h['to_attempt'] or '待接手'}")
        lines.append(f"- 代码基线：{h['entry_commit'] or '（未指定）'}")
        lines.append(f"- 下一步动作：{h['next_action'] or '（未指定）'}")
        lines.append(f"- 验收命令：{h['verify_cmd'] or '（未指定）'}")
    else:
        lines.append("- 交接包：（无）")
    if w.get("acceptance_checks"):
        lines += ["", "## 验收细则（必须逐条满足）"] + [f"- {x}" for x in w["acceptance_checks"]]
    if h and h.get("files_to_read"):
        lines += ["", "## 最小读取集",
                  "- 只读以下文件及需要修改的目标：" + "、".join(f"`{x}`" for x in h["files_to_read"])]
    if d.get("pending_approvals"):
        lines += ["", "## 待审批（需 user 或 reviewer 决定）"]
        for ap in d["pending_approvals"]:
            lines.append(f"- {ap['id']} [{ap['risk']}] {ap['agent']}：{ap['action']}（scope={ap['scope']}，fingerprint={ap['fingerprint']}，expires={ap['expires_at'] or '不过期'}）")
        if d.get("pending_approvals_total", 0) > len(d["pending_approvals"]):
            lines.append(f"- …另有 {d['pending_approvals_total'] - len(d['pending_approvals'])} 项，见 acc approval list --work {w['id']} --status pending")
        lines.append("- 决定：acc approval decide --id <AP-id> --decision approve|reject --by user --fingerprint <指纹>")
    lines += ["", "## 产物（优先级：已核验 → 仅登记）"]
    if d["artifacts"]:
        for a in d["artifacts"]:
            by = f"·{a['verified_by']}" if a.get("verified_by") else ""
            label = {"verified": f"已核验{by}", "rejected": "核验未通过", "registered": "仅登记"}.get(a["verification"], "仅登记")
            lines.append(f"- [{label}] `{a['locator']}` — {a['description'] or '（无说明）'}（来源 {a['attempt'] or '被动快照'}）")
        if d["artifacts_total"] > len(d["artifacts"]):
            lines.append(f"- …另有 {d['artifacts_total'] - len(d['artifacts'])} 项，见 acc status --work {w['id']}")
    else:
        lines.append("- （无）")
    if h:
        if h["do_not_redo"]:
            lines += ["", "## 不要重复做"] + [f"- {x}" for x in h["do_not_redo"]]
        if h.get("constraints"):
            lines += ["", "## 约束"] + [f"- {x}" for x in h["constraints"]]
        if h.get("decisions"):
            lines += ["", "## 已做决策"] + [f"- {x}" for x in h["decisions"]]
        if h.get("in_progress"):
            lines += ["", "## 进行中 / 未完成"] + [f"- {x}" for x in h["in_progress"]]
        if h.get("do_not_revert"):
            lines += ["", "## 禁止回滚（恢复前先对照）"] + [f"- {x}" for x in h["do_not_revert"]]
        if h["unknowns"]:
            lines += ["", "## 未知 / 待核实"] + [f"- {x}" for x in h["unknowns"]]
        if h["next_steps"]:
            lines += ["", "## 建议下一步"] + [f"{i}. {x}" for i, x in enumerate(h["next_steps"], 1)]
        if h["self_reports"]:
            lines += ["", "## 上一执行者自述（未经核实）"] + [f"- {x}" for x in h["self_reports"]]
    lines += ["", "## 待办 / 下一步命令", f"- {d['pending']}",
              "", "---",
              "接手者：先按上面“下一步动作 / 验收命令”开工，再 `acc handoff ack`；完成后 `acc attempt complete`。"]
    return "\n".join(lines)


def cmd_resume(args):
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    profile = getattr(args, "profile", "lean")
    if getattr(args, "ack", False):
        h = conn.execute("SELECT * FROM handoffs WHERE work_id=? ORDER BY id DESC LIMIT 1", (w["id"],)).fetchone()
        if not h:
            die(f"工作项 {w['id']} 还没有交接包，无法确认接手。")
        _record_resume_ack(conn, w["id"], h, by=getattr(args, "by", None) or "agent")
        if h["status"] == "delivered":
            conn.execute("UPDATE handoffs SET status='acknowledged', updated_at=? WHERE id=?", (now(), h["id"]))
            log(conn, "handoff.acknowledged", getattr(args, "by", None) or "agent", work_id=w["id"],
                payload={"handoff": h["id"], "via": "resume --ack"})
        conn.commit()
    d = build_resume(conn, w, profile=profile)
    conn.commit()
    text = json.dumps(d, ensure_ascii=False, indent=2) if args.format == "json" else render_resume_md(d, profile)
    if args.write:
        out = Path(args.write).expanduser().resolve() / ".acc" / "resume.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"已写入接手入口：{out}（{len(text)} 字符）")
    print(text)
    if getattr(args, "ack", False):
        print(f"\n已确认接手工作项 {w['id']}（交接包 {d['resume_ack'].get('handoff_id') or '—'}）；写操作已解除挂起。")


def _workspace_snapshot(path: str) -> dict:
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        die(f"快照路径不存在或不是目录：{p}")
    head, dirty, diffstat = None, [], ""
    try:
        r = subprocess.run(["git", "-C", str(p), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            head = r.stdout.strip()
            st = subprocess.run(["git", "-C", str(p), "status", "--porcelain", "--", "."], capture_output=True, text=True, timeout=10)
            dirty = [" ".join(line.split()) for line in st.stdout.splitlines() if line.strip()][:20]
            ds = subprocess.run(["git", "-C", str(p), "diff", "--stat", "--", "."], capture_output=True, text=True, timeout=10)
            diffstat = _short((ds.stdout.strip().splitlines() or [""])[-1], 160)
    except (OSError, subprocess.SubprocessError):
        pass
    count, total = 0, 0
    if not head:
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in (".git", ".acc", "node_modules", "__pycache__")]
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                    count += 1
                except OSError:
                    pass
                if count >= 5000:
                    break
            if count >= 5000:
                break
    return {"path": str(p), "head": head, "dirty": dirty, "diffstat": diffstat,
            "file_count": count if not head else None, "bytes": total if not head else None}


def cmd_snapshot(args):
    """被动工作区快照：由协调层付出成本，不要求执行中的 Agent 配合。"""
    conn = connect()
    w = get_row(conn, "work_items", args.work, "工作项")
    snap = _workspace_snapshot(args.path)
    locator = f"snapshot:{snap['path']}@{snap['head'] or 'nogit'}"
    summary = []
    if snap["head"]:
        summary.append(f"git HEAD {snap['head']}")
        summary.append(f"dirty {len(snap['dirty'])} 个文件")
        if snap["diffstat"]:
            summary.append(snap["diffstat"])
    else:
        summary.append(f"非 git 目录：{snap['file_count']} 个文件 / {snap['bytes']} 字节")
    if args.note:
        summary.append(args.note)
    art = next_id(conn, "artifacts", "ART")
    conn.execute(
        "INSERT INTO artifacts(id, work_id, attempt_id, kind, locator, description, created_at) VALUES (?,?,?,?,?,?,?)",
        (art, w["id"], None, "snapshot", locator, _short("；".join(summary), 240), now()),
    )
    log(conn, "workspace.snapshot", "acc", work_id=w["id"], payload={**snap, "artifact": art, "note": args.note})
    conn.commit()
    print(f"已记录工作区快照 {art}：{_short('；'.join(summary), 240)}")


def cmd_events(args):
    conn = connect()
    if args.work:
        rows = conn.execute("SELECT * FROM events WHERE work_id=? ORDER BY seq", (args.work,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
    for e in rows:
        payload = json.loads(e["payload"])
        short = json.dumps(payload, ensure_ascii=False)
        if len(short) > 110:
            short = short[:107] + "..."
        print(f"#{e['seq']:<3} {e['ts']}  {e['type']:<20} actor={e['actor']:<12} {short}")


def cmd_intent_record(args):
    conn = connect()
    get_row(conn, "work_items", args.work, "工作项")
    existing = conn.execute("SELECT * FROM intents WHERE idem_key=?", (args.idem_key,)).fetchone()
    if existing:
        print(f"幂等命中：{existing['id']}（{existing['action']} → {existing['status']}），未重复登记。")
        return
    iid = next_id(conn, "intents", "I")
    t = now()
    conn.execute(
        "INSERT INTO intents(id, work_id, attempt_id, action, idem_key, status, detail, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (iid, args.work, args.attempt, args.action, args.idem_key, "recorded", args.detail, t, t),
    )
    log(conn, "intent.recorded", args.attempt or "acc", work_id=args.work, attempt_id=args.attempt,
        payload={"intent": iid, "action": args.action, "idem_key": args.idem_key})
    conn.commit()
    print(f"已登记副作用意图 {iid}：{args.action}（idem_key={args.idem_key}，status=recorded）。执行后请 settle。")


def cmd_intent_settle(args):
    conn = connect()
    it = get_row(conn, "intents", args.id, "Intent")
    conn.execute("UPDATE intents SET status=?, detail=COALESCE(?, detail), updated_at=? WHERE id=?",
                 (args.outcome, args.detail, now(), it["id"]))
    log(conn, "intent.settled", "acc", work_id=it["work_id"], attempt_id=it["attempt_id"],
        payload={"intent": it["id"], "outcome": args.outcome})
    conn.commit()
    print(f"Intent {it['id']} → {args.outcome}。")
    if args.outcome == "unknown":
        print("outcome 未知 ≠ 失败：禁止自动重试，需人工核对或查询外部状态。")


def cmd_status(args):
    conn = connect()
    expire_approvals(conn)
    conn.commit()
    if args.work:
        w = get_row(conn, "work_items", args.work, "工作项")
        print(f"{w['id']}  {w['title']}   [{w['status']}]  v{w['version'] or 1}")
        print(f"  目标：{w['goal'] or '（无）'}")
        print(f"  验收：{w['acceptance'] or '（无）'}")
        print(f"  验收人：{w['reviewer'] or '（未指定）'}")
        print("  执行尝试：")
        for a in conn.execute("SELECT * FROM attempts WHERE work_id=? ORDER BY attempt_no", (w["id"],)).fetchall():
            print(f"    {a['id']}  {a['agent_id']:<12} {a['session_id']:<4} fence={a['fence']}  {a['status']:<10} {a['note'] or ''}")
        hs = conn.execute("SELECT * FROM handoffs WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        print("  交接：" + ("（无）" if not hs else ""))
        for h in hs:
            print(f"    {h['id']}  [{h['status']}]  {h['from_attempt']} → {h['to_agent']} / {h['to_attempt'] or '（待接手）'}")
        aps = conn.execute("SELECT * FROM approvals WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        print("  审批：" + ("（无）" if not aps else ""))
        for ap in aps:
            print(f"    {ap['id']}  [{ap['status']}]  {ap['agent_id']}  request={ap['action']}  risk={ap['risk']}  fp={ap['fingerprint']}")
        ws = conn.execute("SELECT * FROM wakes WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        print("  唤醒：" + ("（无）" if not ws else ""))
        for wk in ws:
            print(f"    {wk['id']}  [{wk['status']}]  agent={wk['agent_id']}  node={wk['node_id'] or '-'}  approval={wk['approval_id'] or '-'}")
        arts = conn.execute("SELECT * FROM artifacts WHERE work_id=? ORDER BY id", (w["id"],)).fetchall()
        print("  产物：" + ("（无）" if not arts else ""))
        for x in arts:
            v = x["verification"] or "registered"
            by = f"·{x['verified_by']}" if x["verified_by"] else ""
            label = {"verified": f"已核验{by}", "rejected": "核验未通过", "registered": "仅登记"}.get(v, "仅登记")
            print(f"    {x['id']}  [{x['kind']}] {x['locator']}  ({x['attempt_id'] or '被动快照'})  [{label}]")
        last = conn.execute("SELECT * FROM events WHERE work_id=? ORDER BY seq DESC LIMIT 3", (w["id"],)).fetchall()
        print("  最近事件：")
        for e in reversed(last):
            print(f"    #{e['seq']} {e['type']}  {e['ts']}")
    else:
        print(f"数据库：{db_path()}")
        print("Agents：")
        rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
        print_table([[r["id"], r["name"], r["plan"], r["role"], r["formats"], r["capabilities"], r["quota_state"]]
                     for r in rows], ["id", "name", "plan", "role", "formats", "capabilities", "quota_state"])
        print("Work items：")
        rows = conn.execute("SELECT * FROM work_items ORDER BY id").fetchall()
        print_table([[r["id"], r["status"], r["title"]] for r in rows], ["id", "status", "title"])
        print("Nodes：")
        rows = conn.execute("SELECT * FROM nodes ORDER BY id").fetchall()
        print_table([[r["id"], r["name"], r["platform"] or "", r["status"], r["last_seen_at"] or ""] for r in rows],
                    ["id", "name", "platform", "status", "last_seen_at"])
        print("Pending approvals：")
        rows = conn.execute("SELECT * FROM approvals WHERE status='pending' ORDER BY id").fetchall()
        print_table([[r["id"], r["work_id"], r["agent_id"], r["risk"], r["action"], r["expires_at"] or ""] for r in rows],
                    ["id", "work", "agent", "risk", "action", "expires_at"])


# --------------------------------------------------------------------------- #
# v0.6 常开部署命令入口（实现分别在 acc_core.py / acc_node_agent.py）
# --------------------------------------------------------------------------- #


def _import_v06(module: str):
    import importlib
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    return importlib.import_module(module)


def cmd_core_init_tls(args):
    _import_v06("acc_core").cmd_core_init_tls(args)


def cmd_core_pair_code(args):
    _import_v06("acc_core").cmd_core_pair_code(args)


def cmd_core_serve(args):
    _import_v06("acc_core").cmd_core_serve(args)


def cmd_core_status(args):
    _import_v06("acc_core").cmd_core_status(args)


def cmd_core_revoke(args):
    _import_v06("acc_core").cmd_core_revoke(args)


def cmd_node_pair(args):
    _import_v06("acc_node_agent").cmd_node_pair(args)


def cmd_node_agent(args):
    _import_v06("acc_node_agent").cmd_node_agent(args)


def cmd_node_remote_status(args):
    _import_v06("acc_node_agent").cmd_node_remote_status(args)


# --------------------------------------------------------------------------- #
# v0.7 连续性/能力边界命令入口（实现分别在 acc_continuity.py / acc_worker.py）
# --------------------------------------------------------------------------- #


def cmd_adapter_matrix(args):
    _import_v06("acc_continuity").cmd_adapter_matrix(args)


def cmd_adapter_declare(args):
    _import_v06("acc_continuity").cmd_adapter_declare(args)


def cmd_adapter_probe(args):
    _import_v06("acc_continuity").cmd_adapter_probe(args)


def cmd_attempt_heartbeat(args):
    _import_v06("acc_continuity").cmd_attempt_heartbeat(args)


def cmd_attempt_watch(args):
    _import_v06("acc_continuity").cmd_attempt_watch(args)


def cmd_attempt_monitor(args):
    _import_v06("acc_continuity").cmd_attempt_monitor(args)


def cmd_attempt_diagnose(args):
    _import_v06("acc_continuity").cmd_attempt_diagnose(args)


def cmd_incident_record(args):
    _import_v06("acc_continuity").cmd_incident_record(args)


def cmd_incident_list(args):
    _import_v06("acc_continuity").cmd_incident_list(args)


def cmd_metrics_sample(args):
    _import_v06("acc_continuity").cmd_metrics_sample(args)


def cmd_metrics_report(args):
    _import_v06("acc_continuity").cmd_metrics_report(args)


def cmd_usage_record(args):
    _import_v06("acc_host_usage").cmd_usage_record(args)


def cmd_usage_list(args):
    _import_v06("acc_host_usage").cmd_usage_list(args)


def cmd_usage_summary(args):
    _import_v06("acc_host_usage").cmd_usage_summary(args)


def cmd_usage_sync(args):
    _import_v06("acc_host_usage").cmd_usage_sync(args)


def cmd_continuity_report(args):
    _import_v06("acc_continuity").cmd_continuity_report(args)


def cmd_handoff_question(args):
    _import_v06("acc_continuity").cmd_handoff_question(args)


def _log_handoff_snapshot(res: dict, repo: Path, trigger: str, verification: dict | None = None) -> None:
    try:
        conn = connect()
        ver = verification if verification is not None else (res.get("verification") or {})
        log(conn, "handoff.snapshot", "acc", payload={
            "repo": str(repo), "rel": res.get("rel"), "sha256": res.get("sha256"),
            "fingerprint": res.get("fingerprint"),
            "sessions": res.get("sessions", 0),
            "memory_files": res.get("memory_files", 0),
            "git_repos": res.get("git_repos", 0),
            "agents_md_updated": res.get("agents_md_updated", False),
            "trigger": trigger,
            "verification": (ver.get("summary") or {}),
            "llm_calls": 0,
        })
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"提示：交接包已写入，但记录 ACC 事件失败：{e}", file=sys.stderr)


def _log_runtime_refresh(res: dict, repo: Path, trigger: str) -> None:
    try:
        conn = connect()
        log(conn, "runtime.refresh", "acc", payload={
            "repo": str(repo), "rel": res.get("rel"), "sha256": res.get("sha256"),
            "fingerprint": res.get("fingerprint"),
            "counts": res.get("counts") or {}, "items": res.get("items", 0),
            "trigger": trigger, "llm_calls": 0,
        })
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"提示：RUNTIME 已写入，但记录 ACC 事件失败：{e}", file=sys.stderr)


def cmd_handoff_snapshot_auto(args):
    """v1.11/v1.12 项目级自动交接包：本地确定性采集（零 LLM），写入 .acc/HANDOFF.md。"""
    hc = _import_v06("acc_handoff_collect")
    repo = Path(args.repo).expanduser()
    try:
        repo = repo.resolve()
    except Exception:
        pass
    if not repo.is_dir():
        die(f"项目目录不存在：{repo}")
    if args.dry_run:
        try:
            snap = hc.build_snapshot(repo, since_hours=args.since_hours, max_sessions=args.max_sessions)
        except Exception as e:
            die(f"生成交接包失败：{e}")
        if args.format == "json":
            print(json.dumps(snap, ensure_ascii=False, indent=2))
        else:
            print(hc.render_markdown(snap), end="")
        return
    try:
        res = hc.refresh_snapshot(repo, since_hours=args.since_hours, max_sessions=args.max_sessions,
                                  agents_md=not args.no_agents_md, force=True)
    except Exception as e:
        die(f"写入交接包失败：{e}")
    _log_handoff_snapshot(res, repo, "manual")
    if args.format == "json":
        print(json.dumps({"ok": True, **res, "llm_calls": 0}, ensure_ascii=False, indent=2))
        return
    print(f"已生成自动交接包：{res['md_path']}（{res['chars']} 字符，sha256={res['sha256'][:12]}）")
    print(f"机器可读：{res['json_path']}")
    print(f"采集：会话 {res.get('sessions', 0)} 个；memory 文件 {res.get('memory_files', 0)} 个；"
          f"git 仓库 {res.get('git_repos', 0)} 个；零 LLM 调用")
    vs = res.get("verification_summary") or {}
    if vs.get("checked"):
        print(f"记忆校验：{vs.get('checked', 0)} 条自述中 需复核 {vs.get('needs_review', 0)}、"
              f"文件缺失 {vs.get('missing_file', 0)}、未验证 {vs.get('unverified', 0)}、通过 {vs.get('ok', 0)}")
    if not args.no_agents_md:
        print("AGENTS.md 引用块：" + ("已更新" if res["agents_md_updated"] else "已是最新"))
    print(f"接手方启动摘要：acc handoff resume --repo {repo}")


def cmd_handoff_auto(args):
    """v1.12 周期检查项目输入指纹，变化时自动刷新交接包（本地零 LLM）。"""
    hc = _import_v06("acc_handoff_collect")
    rt = _import_v06("acc_runtime")
    repo = Path(args.repo).expanduser()
    try:
        repo = repo.resolve()
    except Exception:
        pass
    if not repo.is_dir():
        die(f"项目目录不存在：{repo}")
    interval = max(1.0, float(args.interval))
    first = True
    while True:
        res = None
        try:
            res = hc.refresh_snapshot(repo, since_hours=args.since_hours, max_sessions=args.max_sessions,
                                      agents_md=not args.no_agents_md)
        except Exception as e:
            if args.once:
                die(f"刷新交接包失败：{e}")
            print(f"[{datetime.now().strftime('%H:%M:%S')}] 刷新失败：{e}", file=sys.stderr, flush=True)
        rt_res = None
        try:
            rt_res = rt.refresh_runtime(repo, since_hours=args.since_hours, max_sessions=args.max_sessions)
            if rt_res.get("changed"):
                _log_runtime_refresh(rt_res, repo, "auto")
        except Exception as e:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] 刷新 RUNTIME 失败：{e}", file=sys.stderr, flush=True)
        if res is not None:
            if res.get("changed"):
                _log_handoff_snapshot(res, repo, "auto")
            if args.format == "json":
                print(json.dumps({"ok": True, "trigger": "auto", "repo": str(repo),
                                  "llm_calls": 0, "runtime": rt_res, **res},
                                 ensure_ascii=False), flush=True)
            elif res.get("changed") or args.once or first:
                status = "已刷新" if res.get("changed") else "无变化（跳过）"
                vs = res.get("verification_summary") or {}
                extra = ""
                if vs.get("checked"):
                    extra = (f"；记忆校验 {vs.get('checked', 0)} 条（需复核 {vs.get('needs_review', 0)}、"
                             f"文件缺失 {vs.get('missing_file', 0)}、未验证 {vs.get('unverified', 0)}）")
                print(f"[{datetime.now().strftime('%H:%M:%S')}] {status}：{res['md_path']}"
                      f"（{res['chars']} 字符，sha256={res['sha256'][:12]}{extra}）", flush=True)
            first = False
        if args.once:
            break
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            break


def cmd_runtime_refresh(args):
    return _import_v06("acc_runtime").cmd_runtime_refresh(args)


def cmd_runtime_brief(args):
    return _import_v06("acc_runtime").cmd_runtime_brief(args)


def cmd_runtime_note(args):
    rt = _import_v06("acc_runtime")
    repo = Path(args.repo).expanduser()
    try:
        repo = repo.resolve()
    except Exception:
        pass
    try:
        note = rt.add_note(repo, args.kind, args.text)
    except Exception as e:
        die(f"记录运行经验失败：{e}")
    res = rt.refresh_runtime(repo, since_hours=72, force=True)
    _log_runtime_refresh(res, repo, "note")
    try:
        conn = connect()
        log(conn, "runtime.note", "acc", payload={
            "repo": str(repo), "kind": note["kind"], "text_len": len(note["text"]),
            "llm_calls": 0,
        })
        conn.commit()
        conn.close()
    except Exception:
        pass
    if args.format == "json":
        print(json.dumps({"ok": True, "note": note, "runtime": res}, ensure_ascii=False, indent=2))
    else:
        print(f"已记录运行经验 [{note['kind']}]：{note['text'][:120]}")
        print(f"已更新：{res['md_path']}（条目 {res.get('items', 0)}，零 LLM）")
    return 0


def cmd_integrate_install(args):
    return _import_v06("acc_integrate").cmd_integrate_install(args)


def cmd_integrate_uninstall(args):
    return _import_v06("acc_integrate").cmd_integrate_uninstall(args)


def cmd_integrate_status(args):
    return _import_v06("acc_integrate").cmd_integrate_status(args)


def cmd_handoff_resume_repo(args):
    """v1.11 读取 .acc/HANDOFF.md/.json，输出给新会话的启动摘要。"""
    hc = _import_v06("acc_handoff_collect")
    repo = Path(args.repo).expanduser()
    try:
        repo = repo.resolve()
    except Exception:
        pass
    if not repo.is_dir():
        die(f"项目目录不存在：{repo}")
    json_path = repo / ".acc" / "HANDOFF.json"
    md_path = repo / ".acc" / "HANDOFF.md"
    if json_path.exists():
        try:
            snap = json.loads(json_path.read_text(encoding="utf-8"))
            print(hc.render_resume(snap, fmt=args.format, max_chars=args.max_chars,
                                   profile=getattr(args, "profile", "l0") or "l0"), end="")
            return
        except Exception as e:
            die(f"读取交接包失败：{e}")
    if md_path.exists():
        if args.format == "json":
            die("只有 .acc/HANDOFF.md，没有 .acc/HANDOFF.json；请先重新运行 acc handoff snapshot。")
        text = md_path.read_text(encoding="utf-8", errors="ignore")
        if args.format == "prompt":
            header = f"你正在接手项目 `{repo}`。先读 `.acc/HANDOFF.md`；请先核对工作区事实，不要重复已完成事项。\n\n---\n\n"
            limit = max(1000, int(args.max_chars or 6000) - len(header))
            if len(text) > limit:
                text = text[: max(0, limit - 30)].rstrip() + "\n…（已截断）\n"
            print(header + text, end="")
        else:
            print(text, end="")
        return
    die(f"未找到 {md_path}；请先运行：acc handoff snapshot --repo {repo}")


def cmd_handoff_fetch(args):
    """v1.14 按章节/层级拉取交接包内容（默认 L0 索引，按需 l1/l2 或具体章节）。"""
    hc = _import_v06("acc_handoff_collect")
    repo = Path(args.repo).expanduser()
    try:
        repo = repo.resolve()
    except Exception:
        pass
    if not repo.is_dir():
        die(f"项目目录不存在：{repo}")
    md_path = repo / ".acc" / "HANDOFF.md"
    json_path = repo / ".acc" / "HANDOFF.json"
    snap = {}
    if json_path.is_file():
        try:
            snap = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as e:
            die(f"读取 HANDOFF.json 失败：{e}")
    if not md_path.is_file() and not snap:
        die(f"未找到 {md_path}；请先运行：acc handoff snapshot --repo {repo}")
    md = md_path.read_text(encoding="utf-8", errors="ignore") if md_path.is_file() else hc.render_markdown(snap)
    section = str(args.section or "l0").strip()
    if section.lower() in ("l0", "index", "l1", "summary", "l2", "all", "full") and not snap:
        die("缺少 .acc/HANDOFF.json，无法生成 l0/l1/l2；请先运行 acc handoff snapshot。")
    text = hc.fetch_section(snap, md, section, max_chars=getattr(args, "max_chars", None))
    if text is None:
        aliases = "/".join(hc.FETCH_SECTIONS)
        die(f"未知章节：{section}；可用：l0 / l1 / l2 / {aliases}")
    print(text, end="")


def cmd_handoff_from(args):
    """v1.14 任务导向一条命令：千问会话 + 本仓库 git → ≤800 字符接手摘要。"""
    return _import_v06("acc_handoff_from").cmd_handoff_from(args)


def cmd_handoff_build(args):
    """v1.15 一条命令落盘：.acc/HANDOFF.md + HANDOFF.json + decisions.jsonl（千问来源）。"""
    return _import_v06("acc_handoff_from").cmd_handoff_build(args)


# --------------------------------------------------------------------------- #
# v0.11 本地只读观察层命令入口（实现见 acc_observe.py）
# --------------------------------------------------------------------------- #


def cmd_observe_workbuddy(args):
    _import_v06("acc_observe").cmd_observe_workbuddy(args)


def cmd_observe_workbuddy_ai(args):
    _import_v06("acc_observe").cmd_observe_workbuddy_ai(args)


def cmd_observe_zcode(args):
    _import_v06("acc_observe_zcode").cmd_observe_zcode(args)


def cmd_observe_qianwen(args):
    _import_v06("acc_observe_qianwen").cmd_observe_qianwen(args)


def cmd_observe_first_batch(args):
    _import_v06("acc_observe_probe").cmd_observe_first_batch(args)


def cmd_observe_list(args):
    _import_v06("acc_observe").cmd_observe_list(args)


def cmd_observe_status(args):
    _import_v06("acc_observe").cmd_observe_status(args)


# ---------------------------------------------------------------------------
# v0.13 受控接管执行命令入口（实现见 acc_takeover.py）
# ---------------------------------------------------------------------------


def cmd_takeover_request(args):
    _import_v06("acc_takeover").cmd_takeover_request(args)


def cmd_takeover_apply(args):
    _import_v06("acc_takeover").cmd_takeover_apply(args)


def cmd_takeover_sweep(args):
    _import_v06("acc_takeover").cmd_takeover_sweep(args)


# --------------------------------------------------------------------------- #
# v1.0 跨天值守守护与基础工作台命令入口
# --------------------------------------------------------------------------- #


def cmd_daemon_run(args):
    _import_v06("acc_daemon").cmd_daemon_run(args)


def cmd_daemon_status(args):
    _import_v06("acc_daemon").cmd_daemon_status(args)


def cmd_board(args):
    _import_v06("acc_board").cmd_board(args)


def cmd_board_serve(args):
    _import_v06("acc_board").cmd_board_serve(args)


def cmd_workbench(args):
    _import_v06("acc_workbench").cmd_workbench(args)


def cmd_workbench_status(args):
    _import_v06("acc_workbench").cmd_workbench_status(args)


def cmd_workbench_stop(args):
    _import_v06("acc_workbench").cmd_workbench_stop(args)


def cmd_workbench_autostart(args):
    _import_v06("acc_workbench").cmd_workbench_autostart(args)


# --------------------------------------------------------------------------- #
# v0.8 Agent 两层能力命令入口（实现见 acc_agent_runtime.py）
# --------------------------------------------------------------------------- #


def cmd_agent_layers(args):
    _import_v06("acc_agent_runtime").cmd_agent_layers(args)


def cmd_agent_run(args):
    _import_v06("acc_agent_runtime").cmd_agent_run(args)


# --------------------------------------------------------------------------- #
# 参数解析
# --------------------------------------------------------------------------- #

def _oauth_module():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import acc_oauth
    return acc_oauth


def cmd_oauth_pending(args):
    try:
        out = _oauth_module().pending_summary(args.code)
    except ValueError as e:
        die(str(e))
    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False))
        return
    print("【ACC OAuth 授权请求】")
    print(f"客户端：{out['client_name'] or '（未命名）'}")
    print(f"client_id：{out['client_id']}")
    print(f"回调地址：{out['redirect_uri']}")
    print(f"申请 scope：{' '.join(out['scopes'])}")
    print(f"资源：{out['resource']}")
    print(f"有效期至：{out['expires_at']}")
    print("请在当前聊天中由用户明确回复「批准」或「拒绝」，再执行：")
    print(f"  acc oauth reply --code {args.code} --reply \"用户原话\" [--work W-1 ...]")
    print("未提供 --work 时，该授权不允许读取任何工作项（默认最小权限）。")


def cmd_oauth_reply(args):
    try:
        out = _oauth_module().record_chat_reply(
            args.code, args.reply, allowed_work_ids=args.work or [], agent_id=args.agent
        )
    except ValueError as e:
        die(str(e))
    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False))
        return
    label = "已批准" if out["status"] == "approved" else "已拒绝"
    print(f"OAuth 请求{label}（by={out['decided_by']}，via={out['via']}，client_id={out['client_id']}）。")
    if out["status"] == "approved":
        print(f"Grant：{out['grant_id']}  Agent：{out['agent_id']}")
        print(f"Scopes：{' '.join(out['scopes'])}")
        print(f"允许的工作项：{', '.join(out['allowed_work_ids']) if out['allowed_work_ids'] else '（无）'}")
        print(f"用户文字回复：{out['reply_text'][:400]}")
        print("请回到浏览器授权页，页面会自动跳回客户端；若未跳转，可刷新该页。")


def cmd_oauth_grants(args):
    rows = _oauth_module().list_grants()
    if args.format == "json":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if not rows:
        print("（暂无 OAuth 授权）")
        return
    print_table(
        [[r["id"], r["status"], r["agent_id"], r["client_id"], r["scopes"],
          ",".join(r["allowed_work_ids"]) or "-", r["expires_at"] or "-", r["created_at"]] for r in rows],
        ["id", "status", "agent", "client", "scopes", "allowed_works", "expires_at", "created_at"],
    )


def cmd_oauth_revoke(args):
    try:
        out = _oauth_module().revoke_grant(args.grant, args.reason)
    except ValueError as e:
        die(str(e))
    print(f"已撤销 Grant {out['grant_id']}（{out['revoked_tokens']} 个 token 立即失效），原因：{out['reason'] or '（未填写）'}")


def cmd_oauth_connector_token(args):
    try:
        out = _oauth_module().issue_connector_token(
            args.agent, allowed_work_ids=args.work or [], scopes=args.scope or None,
            ttl_days=args.ttl_days, public_url=args.public_url, note=args.note,
        )
    except ValueError as e:
        die(str(e))
    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False))
        return
    print("【ACC Connector Token（明文仅本次显示，请立即保存到受控位置）】")
    print(f"Agent：{out['agent_id']}  Grant：{out['grant_id']}  Client：{out['client_id']}")
    print(f"MCP 地址：{out['resource']}")
    print(f"Authorization Header：Bearer {out['token']}")
    print(f"Scopes：{' '.join(out['scopes'])}")
    print(f"允许的工作项：{', '.join(out['allowed_work_ids']) if out['allowed_work_ids'] else '（无）'}")
    print(f"有效期至：{out['expires_at']}")
    print(f"撤销：acc oauth revoke --grant {out['grant_id']}")


def cmd_oauth_serve(args):
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import acc_mcp_http
    acc_mcp_http.serve(host=args.host, port=args.port, public_url=args.public_url, dcr_enabled=not args.disable_dcr)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="acc", description=f"ACC v{ACC_VERSION} — 个人可用闭环版（工作连续性/失效转移内核 + 观察层自动提案与审批 + 已批准接管自动执行 + 跨天值守守护（支持多源只读观察）+ 静态工作台 + 首批 6 个 Agent 本地只读观察 + 非桌面 UI 控制通道 + 用户移动端确认即自动完成 PC 执行器授权 + 执行器登录自启与值守兜底 + 本地环境补丁账本 + 实时工作台 + 一键工作台/登录自启）")
    p.add_argument("--version", action="version", version=f"ACC {ACC_VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="初始化数据库").set_defaults(func=cmd_init)

    # agent
    pa = sub.add_parser("agent", help="Agent 登记、两层能力与配额状态").add_subparsers(dest="sub", required=True)
    x = pa.add_parser("add"); x.add_argument("--id", required=True); x.add_argument("--name", required=True)
    x.add_argument("--product", default=""); x.add_argument("--plan", default="free")
    x.add_argument("--managed-by", default="host", choices=["host", "user", "acc"])
    x.add_argument("--formats", default="skill"); x.add_argument("--role", default="executor", choices=["executor", "reviewer", "both", "coordinator"])
    x.add_argument("--capabilities", default="unknown", help="默认 unknown；验证后再声明，如 observe,resume,wake")
    x.add_argument("--node", default=None, help="绑定执行节点（先 acc node register）")
    x.add_argument("--wake-command", default=None, help="唤醒时运行的无头命令（仅用户配置）")
    x.add_argument("--note", default=None)
    x.set_defaults(func=cmd_agent_add)
    x = pa.add_parser("list"); x.set_defaults(func=cmd_agent_list)
    x = pa.add_parser("capabilities", help="在真实 Adapter 验证后声明能力")
    x.add_argument("--id", required=True); x.add_argument("--capabilities", required=True); x.add_argument("--note", default=None)
    x.set_defaults(func=cmd_agent_capabilities)
    x = pa.add_parser("quota", help="更新 Agent 配额/可用状态")
    x.add_argument("--id", required=True); x.add_argument("--state", required=True, choices=list(QUOTA_STATES))
    x.add_argument("--reset-at", default=None); x.add_argument("--note", default=None)
    x.set_defaults(func=cmd_agent_quota)
    x = pa.add_parser("wake-config", help="由用户配置/清除 Agent 的唤醒命令（wake 请求不能内联传入命令）")
    x.add_argument("--id", required=True); x.add_argument("--command", default=None); x.add_argument("--clear", action="store_true")
    x.set_defaults(func=cmd_agent_wake_config)
    x = pa.add_parser("discover", help="只读盘点本机 Agent 应用，并可幂等登记到 ACC（注册表/进程/PATH/配置目录）")
    x.add_argument("--register", action="store_true", help="写入当前 ACC 数据库；已存在 Agent 仅补全空字段与发现备注，不覆盖能力/角色/wake")
    x.add_argument("--node", default=None, help="新登记 Agent 绑定的执行节点（需已存在）")
    x.add_argument("--json", action="store_true", help="输出 JSON")
    x.add_argument("--snapshot", default=None, help="从探测快照 JSON 读取（离线测试/复核；不访问本机）")
    x.set_defaults(func=cmd_agent_discover)
    x = pa.add_parser("layers", help="查看 Agent 两层能力：宿主驱动层（默认）/ 独立 API 层（显式启用）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.add_argument("--api-key-env", default=None, help="API Key 所在环境变量名（默认 ACC_API_KEY；不读取也不打印值）")
    x.add_argument("--model", default=None, help="覆盖 ACC_API_MODEL 的模型名")
    x.add_argument("--base-url", default=None, help="覆盖 ACC_API_BASE_URL 的 OpenAI 兼容 API 基地址")
    x.set_defaults(func=cmd_agent_layers)
    x = pa.add_parser("run", help="显式运行独立 API Agent 层（OpenAI 兼容 API；协调工具 + 受限工作区文件读写/白名单命令，写操作需审批）")
    x.add_argument("--prompt", default=None, help="任务提示；传 - 从标准输入读取（使用 --resume 时可省略）")
    x.add_argument("--resume", default=None, help="继续一个等待审批（waiting_approval）的 Run ID，如 RUN-1")
    x.add_argument("--workspace", default=None, help="受限工作区根目录（默认 ACC_AGENT_WORKSPACE 或当前目录）；fs_*/shell_run 不能越界")
    x.add_argument("--agent", default=None, help="独立 Agent ID（默认 acc-standalone；不存在则自动登记）")
    x.add_argument("--work", default=None, help="可选工作项上下文（只记审计/事件与提示，不自动改状态）")
    x.add_argument("--model", default=None, help="覆盖 ACC_API_MODEL 的模型名")
    x.add_argument("--base-url", default=None, help="覆盖 ACC_API_BASE_URL 的 OpenAI 兼容 API 基地址")
    x.add_argument("--api-key-env", default=None, help="API Key 所在环境变量名（默认 ACC_API_KEY）")
    x.add_argument("--max-steps", type=int, default=6, help="累计最多模型调用轮数（1–20，默认 6；--resume 时沿用累计值）")
    x.add_argument("--timeout", type=float, default=60, help="单次 API 调用超时秒数（默认 60）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_agent_run)

    # core：云主机常驻 Core 中继（HTTPS + mTLS + 一次性设备配对）
    pc = sub.add_parser("core", help="云主机常驻 ACC Core（HTTPS + mTLS 中继 / 设备配对 / 远程白名单动作下发）").add_subparsers(dest="sub", required=True)
    x = pc.add_parser("init-tls", help="生成 Core 私有 CA 与服务器证书（自签 CA；可加 Tunnel/Tailscale/frp 域名的 SAN）")
    x.add_argument("--tls-dir", default="~/.acc/core/tls")
    x.add_argument("--san", action="append", default=[], help="额外 SAN，如 DNS:acc.example.com 或 IP:100.64.0.2（可重复）")
    x.add_argument("--force", action="store_true", help="覆盖已有 CA/证书（注意：旧客户端证书将失效）")
    x.set_defaults(func=cmd_core_init_tls)
    x = pc.add_parser("pair-code", help="生成一次性短时设备配对码（必须在 Core 本机运行）")
    x.add_argument("--node", required=True, help="Node id，如 sora")
    x.add_argument("--name", default=None, help="Node 显示名（默认沿用已有 Node 或 id）")
    x.add_argument("--platform", default="")
    x.add_argument("--ttl", type=int, default=600, help="配对码有效期（秒），默认 600")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_core_pair_code)
    x = pc.add_parser("serve", help="启动常驻 HTTPS+mTLS Core 中继（需配合固定 TCP 入口：Tailscale/frp/隧道）")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8787)
    x.add_argument("--tls-dir", default="~/.acc/core/tls")
    x.set_defaults(func=cmd_core_serve)
    x = pc.add_parser("status", help="查看 Core 配对凭据、在册 Node 与远程动作队列")
    x.set_defaults(func=cmd_core_status)
    x = pc.add_parser("revoke", help="撤销某个 Node 的客户端证书与 PC 执行器授权")
    x.add_argument("--node", required=True)
    x.add_argument("--note", default="")
    x.set_defaults(func=cmd_core_revoke)

    # node
    pn = sub.add_parser("node", help="执行节点（Sora / 云主机，主动出站连接的宿主）").add_subparsers(dest="sub", required=True)
    x = pn.add_parser("register"); x.add_argument("--id", required=True); x.add_argument("--name", required=True)
    x.add_argument("--platform", default=""); x.add_argument("--endpoint", default=None)
    x.add_argument("--capabilities", default=""); x.add_argument("--note", default=None)
    x.set_defaults(func=cmd_node_register)
    x = pn.add_parser("list"); x.set_defaults(func=cmd_node_list)
    x = pn.add_parser("show"); x.add_argument("--id", required=True); x.set_defaults(func=cmd_node_show)
    x = pn.add_parser("heartbeat"); x.add_argument("--id", required=True)
    x.add_argument("--status", default="online", choices=list(NODE_STATUS)); x.add_argument("--note", default=None)
    x.add_argument("--actor", default="user")
    x.set_defaults(func=cmd_node_heartbeat)
    x = pn.add_parser("bind"); x.add_argument("--node", required=True); x.add_argument("--agent", required=True)
    x.set_defaults(func=cmd_node_bind)
    x = pn.add_parser("pair", help="用一次性配对码向 Core 换取客户端证书（PC 本机必须显式 --confirm-pc）")
    x.add_argument("--core", required=True, help="Core 的 HTTPS 基地址，如 https://acc.example.com:8787")
    x.add_argument("--ca-cert", required=True, help="Core 私有 CA 证书文件（用于校验服务器证书；勿关闭校验）")
    x.add_argument("--node", required=True, help="Node id，必须与 Core 生成的配对码一致")
    x.add_argument("--pair-code", required=True)
    x.add_argument("--name", default="")
    x.add_argument("--platform", default="windows")
    x.add_argument("--state-dir", default="~/.acc/node")
    x.add_argument("--confirm-pc", action="store_true", help="必须在 PC 本机显式确认：允许该 Node 运行白名单桌面动作")
    x.set_defaults(func=cmd_node_pair)
    x = pn.add_parser("agent", help="运行主动出站 Node Agent（心跳 + 轮询 + 执行白名单桌面动作；不监听入站端口）")
    x.add_argument("--state-dir", default="~/.acc/node")
    x.add_argument("--workdir", default="prototype/.acc-node-out", help="截图等输出目录（Node 本机）")
    x.add_argument("--interval", type=float, default=2.0, help="心跳/轮询间隔秒数，默认 2")
    x.add_argument("--once", action="store_true", help="只执行一轮心跳+轮询+处理任务后退出（测试/排障）")
    x.set_defaults(func=cmd_node_agent)
    x = pn.add_parser("remote-status", help="通过 mTLS 查询 Node 在 Core 侧的登记状态（验证连通与证书）")
    x.add_argument("--state-dir", default="~/.acc/node")
    x.set_defaults(func=cmd_node_remote_status)

    # approval
    pap = sub.add_parser("approval", help="审批中介（绑定动作指纹 / 风险 / 过期 / 审批人）").add_subparsers(dest="sub", required=True)
    x = pap.add_parser("request")
    x.add_argument("--work", required=True); x.add_argument("--agent", required=True)
    x.add_argument("--requested-by", default=None, help="发起请求的宿主 Agent（默认同被授权 Agent）")
    x.add_argument("--action", required=True); x.add_argument("--scope", required=True)
    x.add_argument("--payload", default=None, help="可选动作参数（JSON 对象）；desktop.task 为任务策略 {task, actions, max_actions}")
    x.add_argument("--attempt", default=None); x.add_argument("--fence", type=int, default=None)
    x.add_argument("--risk", default="medium", choices=list(APPROVAL_RISK))
    x.add_argument("--expires-at", default=None); x.add_argument("--fingerprint", default=None)
    x.add_argument("--note", default="")
    x.add_argument("--auto-grant", action="store_true",
                   help="v1.19：若存在匹配的 active grant（agent/action/workspace/次数/花费/过期），直接批准并扣减一次")
    x.set_defaults(func=cmd_approval_request)
    x = pap.add_parser("list"); x.add_argument("--work", default=None)
    x.add_argument("--status", default=None, choices=list(APPROVAL_STATUS) + ["all"])
    x.set_defaults(func=cmd_approval_list)
    x = pap.add_parser("show"); x.add_argument("--id", required=True); x.set_defaults(func=cmd_approval_show)
    x = pap.add_parser("decide")
    x.add_argument("--id", required=True); x.add_argument("--decision", required=True, choices=["approve", "reject"])
    x.add_argument("--by", default="user"); x.add_argument("--note", default="")
    x.add_argument("--fingerprint", default=None)
    x.set_defaults(func=cmd_approval_decide)
    x = pap.add_parser("ask", help="生成给用户看的会话授权请求（不签发链接；用于聊天里文字确认）")
    x.add_argument("--id", required=True)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_approval_ask)
    x = pap.add_parser("reply", help="根据用户文字回复记录会话审批（仅接受明确的批准/拒绝）")
    x.add_argument("--id", required=True)
    x.add_argument("--reply", required=True, help="用户文字回复原文，例如 批准 / 拒绝")
    x.add_argument("--fingerprint", default=None)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_approval_reply)
    x = pap.add_parser("close", help="提前关闭已批准的 desktop.task 任务授权（取消排队中的动作）")
    x.add_argument("--id", required=True)
    x.add_argument("--reason", default="", help="关闭原因")
    x.set_defaults(func=cmd_approval_close)
    x = pap.add_parser("link", help="为 pending 审批签发移动审批链接（单次/短时/绑定动作指纹；仅本机 CLI）")
    x.add_argument("--id", required=True)
    x.add_argument("--ttl", type=int, default=60, help="链接有效期（分钟），默认 60")
    x.add_argument("--base-url", default=None, help="手机可访问的基地址，例如 http://192.168.1.20:8766")
    x.add_argument("--port", type=int, default=8766, help="未提供 --base-url 时使用的本地端口")
    x.add_argument("--note", default="")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_approval_link)

    # bridge：移动审批桥（H5 审批页）
    pb = sub.add_parser("bridge", help="移动审批桥（H5 审批页 + 单次签名链接）").add_subparsers(dest="sub", required=True)
    x = pb.add_parser("serve", help="启动手机审批页 HTTP 服务（默认仅 127.0.0.1；局域网用 --host 0.0.0.0）")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8766)
    x.set_defaults(func=cmd_bridge_serve)

    # executor：PC 本地桌面执行器（PC 一次授权；desktop.task 一次任务一次批准）
    pe = sub.add_parser("executor", help="PC 本地桌面执行器（仅白名单 desktop.*；用户移动端批准 desktop.task 即自动完成 PC 一次性授权）").add_subparsers(dest="sub", required=True)
    x = pe.add_parser("enroll", help="在 PC 本机显式完成一次性授权（运维入口；常规由用户批准 desktop.task 后自动完成）")
    x.add_argument("--node", required=True); x.add_argument("--confirm-pc", action="store_true")
    x.add_argument("--note", default="")
    x.set_defaults(func=cmd_executor_enroll)
    x = pe.add_parser("revoke", help="撤销 PC 本地执行器授权"); x.add_argument("--note", default="")
    x.set_defaults(func=cmd_executor_revoke)
    x = pe.add_parser("up", help="补齐 PC 执行器就绪（登记 Node → 一次性授权 → 后台启动 serve；幂等，用户批准 desktop.task 后自动可用）")
    x.add_argument("--node", default=None)
    x.add_argument("--approval", default=None, help="已由 user 批准的 desktop.task 审批 ID（省略则用已授权 Node 或最近一条生效任务授权）")
    x.add_argument("--workdir", default=None, help="截图等执行输出目录（默认 ~/.acc/executor-out）")
    x.add_argument("--no-spawn", action="store_true", help="只做登记/授权，不拉起后台进程")
    x.add_argument("--quiet", action="store_true", help="不打印（供登录自启 pythonw 使用；失败写入 ~/.acc/logs/executor-autostart.log）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_executor_up)
    x = pe.add_parser("autostart", help="登录自启：enable / disable / status（PC 重启后由登录项执行 executor up 自动拉起执行器）")
    x.add_argument("action", choices=["enable", "disable", "status"])
    x.set_defaults(func=cmd_executor_autostart)
    x = pe.add_parser("status", help="查看本地执行器授权、生效中的任务授权、排队动作与最近执行记录")
    x.set_defaults(func=cmd_executor_status)
    x = pe.add_parser("act", help="在已批准的 desktop.task 任务授权下排队一个白名单动作")
    x.add_argument("--approval", required=True, help="已批准的 desktop.task 审批 ID")
    x.add_argument("--action", required=True)
    x.add_argument("--payload", default=None, help="该动作的参数 JSON（如截图可选 region；点击需 x/y）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_executor_act)
    x = pe.add_parser("serve", help="运行本地桌面执行器（默认轮询；--once 只处理一轮）")
    x.add_argument("--node", default=None, help="默认使用 PC 上已授权的 Node")
    x.add_argument("--workdir", default="prototype/.acc-executor", help="截图等执行输出目录")
    x.add_argument("--once", action="store_true")
    x.add_argument("--interval", type=float, default=1.0)
    x.set_defaults(func=cmd_executor_serve)

    # wake
    x = sub.add_parser("wake", help="唤醒计划/执行（默认只计划；--execute 需已批准审批）")
    x.add_argument("--agent", default=None); x.add_argument("--work", default=None); x.add_argument("--node", default=None)
    x.add_argument("--approval", default=None); x.add_argument("--execute", action="store_true")
    x.add_argument("--timeout", type=int, default=60); x.add_argument("--note", default="")
    x.add_argument("--list", action="store_true", dest="list_wakes")
    x.set_defaults(func=cmd_wake)

    # work
    pw = sub.add_parser("work", help="工作项").add_subparsers(dest="sub", required=True)
    x = pw.add_parser("create"); x.add_argument("--title", required=True); x.add_argument("--goal", default=None)
    x.add_argument("--acceptance", default=None); x.add_argument("--reviewer", default=None)
    x.add_argument("--acceptance-check", action="append", default=None,
                   help="机器可判定的验收细则（可多次；交接时进入 lean resume 的“验收细则”）")
    x.set_defaults(func=cmd_work_create)
    x = pw.add_parser("list"); x.set_defaults(func=cmd_work_list)
    x = pw.add_parser("accept", help="验收通过（in_review → done）")
    x.add_argument("--work", required=True); x.add_argument("--agent", required=True); x.add_argument("--note", default="")
    x.add_argument("--expected-version", type=int, default=None, help="乐观锁：必须等于当前 work version")
    x.set_defaults(func=cmd_work_accept)
    x = pw.add_parser("reject", help="验收退回（in_review → open）")
    x.add_argument("--work", required=True); x.add_argument("--agent", required=True); x.add_argument("--note", required=True)
    x.add_argument("--expected-version", type=int, default=None, help="乐观锁：必须等于当前 work version")
    x.set_defaults(func=cmd_work_reject)
    # v1.20 工作项认领与乐观锁（claim / release / claims / show）
    _import_v06("acc_claims").add_parser(pw)

    # session
    ps = sub.add_parser("session", help="会话").add_subparsers(dest="sub", required=True)
    x = ps.add_parser("register"); x.add_argument("--agent", required=True); x.add_argument("--title", default="")
    x.add_argument("--ref", default=None); x.add_argument("--managed-by", default="user", choices=["acc", "user"])
    x.set_defaults(func=cmd_session_register)
    x = ps.add_parser("close"); x.add_argument("--id", required=True); x.set_defaults(func=cmd_session_close)

    # attempt
    pt = sub.add_parser("attempt", help="执行尝试").add_subparsers(dest="sub", required=True)
    x = pt.add_parser("start"); x.add_argument("--work", required=True); x.add_argument("--session", required=True)
    x.add_argument("--note", default=None)
    x.add_argument("--expected-version", type=int, default=None, help="乐观锁：必须等于当前 work version")
    x.set_defaults(func=cmd_attempt_start)
    x = pt.add_parser("progress"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--note", default=None, help="自由文本（自述）")
    x.add_argument("--done", default=None, help="已完成的小步")
    x.add_argument("--next", default=None, help="下一步（写前日志 / 交接提示）")
    x.add_argument("--blocked", default=None, help="当前阻塞或未知项")
    x.set_defaults(func=cmd_attempt_progress)
    x = pt.add_parser("artifact"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--kind", default="file"); x.add_argument("--locator", required=True); x.add_argument("--desc", default="")
    x.set_defaults(func=cmd_attempt_artifact)
    x = pt.add_parser("fail"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--reason", required=True, choices=list(AGENT_FAILURE_REASONS))
    x.add_argument("--detail", default=None); x.set_defaults(func=cmd_attempt_fail)
    x = pt.add_parser("complete"); x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--summary", default=""); x.set_defaults(func=cmd_attempt_complete)
    x = pt.add_parser("heartbeat", help="记录运行中 Agent Attempt 的心跳（v0.7）")
    x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--note", default=""); x.set_defaults(func=cmd_attempt_heartbeat)
    x = pt.add_parser("watch", help="绑定 Agent 执行进程 PID 与心跳阈值，供尝试级失效看护（v0.7）")
    x.add_argument("--attempt", required=True); x.add_argument("--fence", type=int, required=True)
    x.add_argument("--pid", type=int, required=True); x.add_argument("--heartbeat-timeout", type=float, default=90.0)
    x.set_defaults(func=cmd_attempt_watch)
    x = pt.add_parser("monitor", help="一次看护扫描：检测 Agent 进程退出/会话关闭/心跳超时并落库（v0.7）")
    x.add_argument("--work", default=None); x.add_argument("--heartbeat-timeout", type=float, default=90.0)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_attempt_monitor)
    x = pt.add_parser("diagnose", help="诊断工作项最新 Attempt 的失效分类（Agent/会话/额度/网络/ACC 服务）")
    x.add_argument("--work", required=True); x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_attempt_diagnose)

    # adapter：四层能力边界（v0.7 议题 #2 P0）
    pad = sub.add_parser("adapter", help="Agent 接入能力边界：四层矩阵 / 显式声明 / 真实接口探测（默认 unknown）").add_subparsers(dest="sub", required=True)
    x = pad.add_parser("matrix", help="查看四层能力矩阵（Node 远程执行 / 原生 Agent 接入 / Session 控制 / 跨 Agent 交接）")
    x.add_argument("--agent", default=None); x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_adapter_matrix)
    x = pad.add_parser("declare", help="显式声明某 Agent 某层能力（supported 必须带真实证据）")
    x.add_argument("--agent", required=True); x.add_argument("--layer", required=True, choices=["agent_integration", "session_control", "handoff"])
    x.add_argument("--capability", required=True); x.add_argument("--state", required=True, choices=["supported", "unsupported", "unknown"])
    x.add_argument("--evidence", default=""); x.add_argument("--verified-by", default=""); x.add_argument("--note", default="")
    x.set_defaults(func=cmd_adapter_declare)
    x = pad.add_parser("probe", help="探测本机 Agent CLI；--live 会发起一次最小真实调用并据结果声明/保持 unknown")
    x.add_argument("--agent", required=True); x.add_argument("--cli", default=""); x.add_argument("--live", action="store_true")
    x.add_argument("--model", default="haiku"); x.add_argument("--timeout", type=int, default=60)
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_adapter_probe)

    # incident：环境/ACC 服务故障，区别于 Agent 失效（v0.7）
    pinc = sub.add_parser("incident", help="记录/查看环境或 ACC 服务事件（网络中断/ACC 自身故障，不标记 Agent 失效）").add_subparsers(dest="sub", required=True)
    x = pinc.add_parser("record"); x.add_argument("--work", default=None); x.add_argument("--attempt", default=None)
    x.add_argument("--node", default=None); x.add_argument("--kind", required=True, choices=["network_unreachable", "acc_service_fault", "other"])
    x.add_argument("--detail", default=""); x.set_defaults(func=cmd_incident_record)
    x = pinc.add_parser("list"); x.add_argument("--work", default=None); x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_incident_list)

    # metrics / continuity report（v0.7）
    x = sub.add_parser("metrics", help="资源/流量/模型调用成本度量（v0.7）").add_subparsers(dest="sub", required=True)
    xm = x.add_parser("sample"); xm.add_argument("--component", required=True); xm.add_argument("--pid", type=int, required=True)
    xm.add_argument("--interval", type=float, default=0); xm.add_argument("--note", default="")
    xm.add_argument("--format", default="text", choices=["text", "json"]); xm.set_defaults(func=cmd_metrics_sample)
    xm = x.add_parser("report"); xm.add_argument("--format", default="text", choices=["text", "json"]); xm.set_defaults(func=cmd_metrics_report)

    # v1.5 宿主 Agent 真实 token/额度/成本采集（host_usage）
    x = sub.add_parser("usage", help="宿主 Agent 真实 token/额度/成本记录与汇总（unknown 不按 0 计）").add_subparsers(dest="sub", required=True)
    xr = x.add_parser("record", help="记录一条宿主用量（未知字段留空/存 NULL，不填 0）")
    xr.add_argument("--agent", required=True)
    xr.add_argument("--source", required=True, help="来源标识（如 zcode.session_usage / manual / agent_reported）")
    xr.add_argument("--adapter", default="", help="采集适配器（如 zcode-local-v1 / zcode-app-server / manual）")
    xr.add_argument("--host", default="", help="宿主/产品标识（如 ZCode / WorkBuddy）")
    xr.add_argument("--work", default=None); xr.add_argument("--attempt", default=None); xr.add_argument("--session", default=None)
    xr.add_argument("--model", default="")
    xr.add_argument("--prompt-tokens", type=int, default=None)
    xr.add_argument("--completion-tokens", type=int, default=None)
    xr.add_argument("--total-tokens", type=int, default=None)
    xr.add_argument("--cost", type=float, default=None, help="成本金额；未知时不要传 0")
    xr.add_argument("--currency", default="CNY")
    xr.add_argument("--cost-is-estimate", action="store_true", help="成本为估算/折算值（非宿主账单原值）")
    xr.add_argument("--confidence", default="unknown", choices=["verified", "reported", "estimated", "unknown"])
    xr.add_argument("--ts", default=None, help="用量发生/记录时间（ISO 8601；默认当前时间）")
    xr.add_argument("--dedupe-key", default=None, help="幂等键；重复采集同一用量时跳过")
    xr.add_argument("--evidence", default="", help="证据：JSON 字符串或说明文本")
    xr.add_argument("--note", default="")
    xr.add_argument("--format", default="text", choices=["text", "json"]); xr.set_defaults(func=cmd_usage_record)
    xl = x.add_parser("list", help="列出宿主用量记录")
    xl.add_argument("--agent", default=None); xl.add_argument("--work", default=None)
    xl.add_argument("--limit", type=int, default=50)
    xl.add_argument("--format", default="text", choices=["text", "json"]); xl.set_defaults(func=cmd_usage_list)
    xs = x.add_parser("summary", help="按 Agent 汇总宿主用量（unknown 显式标出，不按 0 计）")
    xs.add_argument("--agent", default=None)
    xs.add_argument("--format", default="text", choices=["text", "json"]); xs.set_defaults(func=cmd_usage_summary)
    xy = x.add_parser("sync", help="从宿主本地协议服务同步真实用量（当前支持 --agent zcode）")
    xy.add_argument("--agent", required=True)
    xy.add_argument("--install-dir", default=None)
    xy.add_argument("--max-sessions", type=int, default=100)
    xy.add_argument("--timeout", type=float, default=15.0)
    xy.add_argument("--format", default="text", choices=["text", "json"]); xy.set_defaults(func=cmd_usage_sync)

    x = sub.add_parser("continuity", help="连续性报告（故障、交接、人工介入、耗时、验收证据；v0.7）").add_subparsers(dest="sub", required=True)
    xc = x.add_parser("report"); xc.add_argument("--work", required=True); xc.add_argument("--format", default="text", choices=["text", "json"])
    xc.set_defaults(func=cmd_continuity_report)

    # artifact verification
    par = sub.add_parser("artifact", help="产物登记后的核验（登记 ≠ 已核验）").add_subparsers(dest="sub", required=True)
    x = par.add_parser("verify"); x.add_argument("--id", required=True); x.add_argument("--by", required=True)
    x.add_argument("--status", default="verified", choices=list(ARTIFACT_VERIFICATION)); x.add_argument("--note", default="")
    x.set_defaults(func=cmd_artifact_verify)
    x = par.add_parser("list"); x.add_argument("--work", default=None); x.set_defaults(func=cmd_artifact_list)

    # route / handoff / inbox
    x = sub.add_parser("route", help="根据失效尝试给出续接路径建议"); x.add_argument("--work", required=True)
    x.set_defaults(func=cmd_route)

    ph = sub.add_parser("handoff", help="交接包").add_subparsers(dest="sub", required=True)
    x = ph.add_parser("prepare"); x.add_argument("--work", required=True); x.add_argument("--from-attempt", required=True)
    x.add_argument("--to-agent", required=True)
    x.add_argument("--entry-commit", default=None, help="接手方应从哪个 commit/基线开始（entry_commit）")
    x.add_argument("--next-action", default=None, help="一句话下一步动作（缺省取上一执行者最后的 next 或第一条 --next）")
    x.add_argument("--verify-cmd", default=None, help="接手方完成后用于自检的验收命令（verify_cmd）")
    x.add_argument("--next", action="append", default=None, help="建议下一步（可多次）")
    x.add_argument("--unknown", action="append", default=None, help="未知/待核实（可多次）")
    x.add_argument("--do-not-redo", action="append", default=None, help="不要重复做（可多次）")
    x.add_argument("--constraint", action="append", default=None, help="约束（可多次，v0.7）")
    x.add_argument("--decision", action="append", default=None, help="已做决策（可多次，v0.7）")
    x.add_argument("--in-progress", action="append", default=None, help="进行中/未完成项（可多次，v1.15）")
    x.add_argument("--do-not-revert", action="append", default=None, help="禁止回滚/禁止恢复的内容（可多次，v1.15）")
    x.add_argument("--acceptance-check", action="append", default=None,
                   help="验收必须逐条满足的精确条件（可多次；缺省继承工作项的 --acceptance-check）")
    x.add_argument("--file-to-read", action="append", default=None,
                   help="最小读取集：只读的仓库内相对路径文件（可多次；写入 lean resume）")
    x.add_argument("--snapshot-path", default=None, help="项目目录：生成接管前工作区快照并登记为 snapshot 产物（v0.7）")
    x.set_defaults(func=cmd_handoff_prepare)
    x = ph.add_parser("show"); x.add_argument("--id", required=True); x.add_argument("--format", default="md", choices=["md", "json"])
    x.set_defaults(func=cmd_handoff_show)
    x = ph.add_parser("deliver"); x.add_argument("--id", required=True); x.add_argument("--to-attempt", required=True)
    x.set_defaults(func=cmd_handoff_deliver)
    x = ph.add_parser("ack"); x.add_argument("--id", required=True); x.add_argument("--attempt", required=True)
    x.add_argument("--fence", type=int, required=True); x.add_argument("--note", required=True)
    x.set_defaults(func=cmd_handoff_ack)
    x = ph.add_parser("verify", help="交接包完整性自检；--id 校验工作项交接包，--repo 校验仓库 .acc 交接包（v1.15）")
    x.add_argument("--id", default=None, help="工作项交接包 Handoff id（H-id）")
    x.add_argument("--agent", default=None, help="验收人 Agent id（工作项模式必填）")
    x.add_argument("--repo", default=None, help="项目目录：只做交接包完整性自检与回滚冲突指标")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.add_argument("--require-complete", action="store_true", help="工作项模式：完整性缺项时拒绝验收")
    x.add_argument("--note", default=""); x.set_defaults(func=cmd_handoff_verify)
    x = ph.add_parser("question", help="记录接手方对交接包的追问次数（v0.7 连续性指标）")
    x.add_argument("--id", required=True); x.add_argument("--note", required=True); x.add_argument("--by", default="agent")
    x.set_defaults(func=cmd_handoff_question)
    x = ph.add_parser("snapshot", help="项目级自动交接包（v1.11，本地确定性解析、零 LLM）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--since-hours", type=int, default=72, help="回看小时数（1–720，默认 72）")
    x.add_argument("--max-sessions", type=int, default=6, help="最多采集会话数（1–30，默认 6）")
    x.add_argument("--dry-run", action="store_true", help="只输出，不写入 .acc/HANDOFF.md 与 AGENTS.md")
    x.add_argument("--no-agents-md", action="store_true", help="不更新 AGENTS.md 引用块")
    x.add_argument("--format", default="md", choices=["md", "json"], help="标准输出格式")
    x.set_defaults(func=cmd_handoff_snapshot_auto)
    x = ph.add_parser("auto", help="周期检查输入指纹，有变化时自动刷新项目交接包（v1.12，零 LLM）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--interval", type=float, default=30.0, help="检查间隔秒（默认 30）")
    x.add_argument("--once", action="store_true", help="只检查一次（适合 cron/守护调用）")
    x.add_argument("--since-hours", type=int, default=72, help="回看小时数（1–720，默认 72）")
    x.add_argument("--max-sessions", type=int, default=6, help="最多采集会话数（1–30，默认 6）")
    x.add_argument("--no-agents-md", action="store_true", help="不更新 AGENTS.md 引用块")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_handoff_auto)
    x = ph.add_parser("resume", help="读取项目交接包，输出给新会话的启动摘要（v1.11；v1.14 默认 L0 索引）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--format", default="prompt", choices=["prompt", "md", "json"])
    x.add_argument("--profile", default="l0", choices=["l0", "l1", "l2", "full"],
                   help="默认 l0（L0 索引 ≤1200 字符）；l1 关键摘要；l2/full 完整交接包")
    x.add_argument("--max-chars", type=int, default=None, help="输出最大字符数（默认按 profile：l0=1200/l1=3000/l2=6000）")
    x.set_defaults(func=cmd_handoff_resume_repo)
    x = ph.add_parser("fetch", help="v1.14 按章节/层级按需拉取交接包：l0/l1/l2 或 read-first/timeline/decisions/workspace/next/do-not-redo/verification/unknowns")
    x.add_argument("section", help="章节名或层级")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--max-chars", type=int, default=None, help="输出最大字符数（可选）")
    x.set_defaults(func=cmd_handoff_fetch)
    x = ph.add_parser("from", help="v1.14 任务导向入口：从千问会话 + 本仓库 git 生成可直接接手的摘要（零 LLM）")
    x.add_argument("agent", nargs="?", default="qianwen", choices=["qianwen", "all"],
                   help="会话来源（默认 qianwen）")
    x.add_argument("--repo", default=".", help="目标仓库目录（按 cwd/projectPath/工具路径过滤会话）")
    x.add_argument("--home", default=None, help="千问 qwen-agent 数据根目录（默认 LOCALAPPDATA 下）")
    x.add_argument("--session", default=None, help="指定会话 id 或标题片段（可选）")
    x.add_argument("--since-hours", type=float, default=72, help="回看小时数（默认 72）")
    x.add_argument("--max-sessions", type=int, default=10, help="最多匹配会话数（默认 10）")
    x.add_argument("--max-chars", type=int, default=800, help="brief 最大字符数（默认 800）")
    x.add_argument("--full", action="store_true", help="输出完整文本明细（默认 brief）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_handoff_from)
    x = ph.add_parser("build", help="v1.15 一条命令落盘 .acc/HANDOFF.md/.json + decisions.jsonl 并输出 ≤800 字摘要（零安装：python -m acc handoff build --repo <path> --source qianwen）")
    x.add_argument("--repo", default=".", help="目标仓库目录")
    x.add_argument("--source", default="qianwen", choices=["qianwen", "all"], help="会话来源（默认 qianwen）")
    x.add_argument("--home", default=None, help="千问 qwen-agent 数据根目录（默认 LOCALAPPDATA 下）")
    x.add_argument("--session", default=None, help="指定会话 id 或标题片段（可选）")
    x.add_argument("--since-hours", type=float, default=72, help="回看小时数（默认 72）")
    x.add_argument("--max-sessions", type=int, default=10, help="最多匹配会话数（默认 10）")
    x.add_argument("--max-chars", type=int, default=800, help="brief 最大字符数（默认 800）")
    x.add_argument("--full", action="store_true", help="输出完整文本明细（默认 brief）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_handoff_build)

    # v1.13 运行态轻记忆（runtime note/brief/refresh）
    pr = sub.add_parser("runtime", help="运行态轻记忆（v1.13：运行规则/踩坑/修复/开放问题；零 LLM）").add_subparsers(dest="sub", required=True)
    x = pr.add_parser("note", help="手工追加一条运行经验（pitfall|rule|fixed|open）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--kind", required=True, choices=["pitfall", "rule", "fixed", "open"])
    x.add_argument("--text", required=True, help="一句话经验（会写入 .acc/runtime-notes.jsonl 并刷新 RUNTIME）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_runtime_note)
    x = pr.add_parser("brief", help="按需输出运行简报（默认 ≤800 字符；日常运行不要每轮调用）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--topic", default=None, help="主题/关键词（空白或逗号分隔）")
    x.add_argument("--max-chars", type=int, default=800, help="输出最大字符数（默认 800）")
    x.add_argument("--since-hours", type=int, default=72, help="缺少 RUNTIME 时回看小时数（默认 72）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_runtime_brief)
    x = pr.add_parser("refresh", help="刷新 .acc/RUNTIME.md/.json（输入指纹未变则跳过）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--since-hours", type=int, default=72, help="回看小时数（默认 72）")
    x.add_argument("--max-sessions", type=int, default=6, help="最多采集会话数（默认 6）")
    x.add_argument("--force", action="store_true", help="忽略输入指纹强制刷新")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_runtime_refresh)

    # v1.13 项目入口自动注入/自检（integrate install/status/uninstall）
    pi = sub.add_parser("integrate", help="项目入口自动接入 ACC（v1.13：写入受管 ACC:ENTRY 块）").add_subparsers(dest="sub", required=True)
    x = pi.add_parser("install", help="幂等写入 ACC:ENTRY 受管块到 AGENTS.md 等入口，并刷新 HANDOFF/RUNTIME")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--no-refresh", action="store_true", help="不刷新 HANDOFF/RUNTIME")
    x.add_argument("--dry-run", action="store_true", help="只报告将写入哪些文件，不实际写入")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_integrate_install)
    x = pi.add_parser("uninstall", help="移除入口文件中的 ACC:ENTRY 受管块（保留原文）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_integrate_uninstall)
    x = pi.add_parser("status", help="自检 ACC 接入状态（入口块/交接包/运行记忆/最近使用迹象）")
    x.add_argument("--repo", default=".", help="项目目录（默认当前目录）")
    x.add_argument("--days", type=int, default=7, help="使用迹象回看天数（默认 7）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_integrate_status)

    x = sub.add_parser("inbox", help="查看某 Agent 待处理的交接包"); x.add_argument("--agent", required=True)
    x.set_defaults(func=cmd_inbox)

    x = sub.add_parser("resume", help="接手方精简入口（默认 lean；先读“已决策/进行中/禁止回滚”三行；--ack 确认后写操作才放行）")
    x.add_argument("--work", required=True); x.add_argument("--format", default="md", choices=["md", "json"])
    x.add_argument("--profile", default="lean", choices=["lean", "full"],
                   help="lean=只给接手 Agent 的最小信息（无操作命令/仓库外绝对路径，默认）；full=兼容旧版完整证据")
    x.add_argument("--ack", action="store_true", help="确认已阅读交接包（已决策/进行中/禁止回滚）；确认前写操作挂起")
    x.add_argument("--by", default=None, help="确认者标识（默认 agent；也可写接手 Agent id）")
    x.add_argument("--write", default=None, help="项目目录；写入 <dir>/.acc/resume.md")
    x.set_defaults(func=cmd_resume)

    x = sub.add_parser("snapshot", help="被动记录工作区快照（不要求执行方配合）")
    x.add_argument("--work", required=True); x.add_argument("--path", required=True); x.add_argument("--note", default="")
    x.set_defaults(func=cmd_snapshot)

    x = sub.add_parser("events", help="查看事件日志"); x.add_argument("--work", default=None); x.set_defaults(func=cmd_events)

    pi = sub.add_parser("intent", help="副作用意图账本").add_subparsers(dest="sub", required=True)
    x = pi.add_parser("record"); x.add_argument("--work", required=True); x.add_argument("--attempt", default=None)
    x.add_argument("--action", required=True); x.add_argument("--idem-key", required=True); x.add_argument("--detail", default="")
    x.set_defaults(func=cmd_intent_record)
    x = pi.add_parser("settle"); x.add_argument("--id", required=True); x.add_argument("--outcome", required=True, choices=["succeeded", "failed", "unknown"])
    x.add_argument("--detail", default=None); x.set_defaults(func=cmd_intent_settle)

    # oauth：远程 MCP 的 OAuth 2.1 授权（本地配对码 + 当前聊天文字批准）
    po = sub.add_parser("oauth", help="远程 MCP 的 OAuth 2.1 授权管理（本地配对码 + 聊天批准）").add_subparsers(dest="sub", required=True)
    x = po.add_parser("pending", help="按配对码查看待批准的 OAuth 请求摘要")
    x.add_argument("--code", required=True); x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_oauth_pending)
    x = po.add_parser("reply", help="根据用户明确文字回复批准/拒绝 OAuth 请求（仅本机 CLI）")
    x.add_argument("--code", required=True); x.add_argument("--reply", required=True)
    x.add_argument("--work", action="append", default=None, help="允许访问的 Work id（可多次；缺省不允许任何工作项）")
    x.add_argument("--agent", default="chatgpt", help="映射到的 coordinator Agent id（默认 chatgpt；豆包可用 doubao-cloud）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_oauth_reply)
    x = po.add_parser("connector-token", help="签发可撤销的静态 Bearer connector token（用于仅支持自定义 Authorization 头的宿主）")
    x.add_argument("--agent", default="doubao-cloud", help="coordinator Agent id（默认 doubao-cloud）")
    x.add_argument("--work", action="append", default=None, help="允许访问的 Work id（可多次；缺省不允许任何工作项）")
    x.add_argument("--scope", action="append", default=None, help="允许的只读 scope（可多次；缺省全部只读 scope）")
    x.add_argument("--ttl-days", type=int, default=30, help="有效天数（1–3650，默认 30）")
    x.add_argument("--public-url", default=None, help="HTTPS 公网基地址；缺省读 ACC_OAUTH_PUBLIC_URL")
    x.add_argument("--note", default="", help="用途备注（写入审计，不写入 token）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_oauth_connector_token)
    x = po.add_parser("grants", help="查看 OAuth 授权及允许的 Work")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_oauth_grants)
    x = po.add_parser("revoke", help="撤销一个 OAuth 授权并立即使其 token 失效")
    x.add_argument("--grant", required=True); x.add_argument("--reason", default="")
    x.set_defaults(func=cmd_oauth_revoke)
    x = po.add_parser("serve", help="启动本地 OAuth 2.1 授权服务 + Streamable HTTP MCP（默认仅 127.0.0.1）")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8765)
    x.add_argument("--public-url", default=None, help="对外/浏览器访问基地址（本地默认 http://127.0.0.1:<port>）")
    x.add_argument("--disable-dcr", action="store_true", help="关闭 Dynamic Client Registration（仅保留 CIMD）")
    x.set_defaults(func=cmd_oauth_serve)

    # v0.11 本地只读观察层
    po = sub.add_parser("observe", help="本地只读观察层（v0.11/v0.12；不调用模型、不写外部数据源）").add_subparsers(dest="sub", required=True)
    x = po.add_parser("workbuddy", help="单轮/常驻扫描真实 WorkBuddy 本地会话（workbuddy-local-v1）")
    x.add_argument("--home", default=None, help="WorkBuddy 数据根目录（默认 ~/.workbuddy）")
    x.add_argument("--db", default=None, help="覆盖 SQLite 路径（默认 <home>/workbuddy.db）")
    x.add_argument("--projects-dir", default=None, help="覆盖 projects 目录（默认 <home>/projects）")
    x.add_argument("--observer-id", default=None, help="观察者 ID（默认 workbuddy-local:<hostname>）")
    x.add_argument("--agent", default="workbuddy", help="ACC Agent ID（默认 workbuddy；不观察 workbuddy-ai）")
    x.add_argument("--once", action="store_true", help="单轮扫描（默认行为）")
    x.add_argument("--loop", action="store_true", help="常驻循环扫描")
    x.add_argument("--interval", type=int, default=15, help="循环间隔秒（默认 15）")
    x.add_argument("--since-hours", type=float, default=24, help="首轮候选时间窗（默认 24 小时）")
    x.add_argument("--stale-seconds", type=int, default=900, help="working 会话 stale 阈值（默认 900 秒）")
    x.add_argument("--active-seconds", type=int, default=120, help="active 会话 running 阈值（默认 120 秒）")
    x.add_argument("--max-sessions", type=int, default=200, help="单轮最多扫描会话数（默认 200）")
    x.add_argument("--max-tail-bytes", type=int, default=262144, help="JSONL 首轮尾部字节数（默认 256KB）")
    x.add_argument("--auto-handoff", action="store_true", help="观察到 needs_takeover 时自动生成 draft 交接提案（默认关闭；不自动接管）")
    x.add_argument("--request-approval", action="store_true", help="配合 --auto-handoff：为 draft 交接提案自动创建 pending 接管审批（需用户批准；拒绝/过期不重试）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_workbuddy)
    x = po.add_parser("workbuddy-ai", help="单轮/常驻扫描真实 WorkBuddy AI 本地会话（workbuddy-ai-local-v1）")
    x.add_argument("--home", default=None, help="WorkBuddy AI 数据根目录（默认 ~/.workbuddy-ai）")
    x.add_argument("--db", default=None, help="覆盖 SQLite 路径（默认 <home>/workbuddy.db）")
    x.add_argument("--projects-dir", default=None, help="覆盖 projects 目录（默认 <home>/projects）")
    x.add_argument("--observer-id", default=None, help="观察者 ID（默认 workbuddy-ai-local:<hostname>）")
    x.add_argument("--agent", default="workbuddy-ai", help="ACC Agent ID（默认 workbuddy-ai）")
    x.add_argument("--once", action="store_true", help="单轮扫描（默认行为）")
    x.add_argument("--loop", action="store_true", help="常驻循环扫描")
    x.add_argument("--interval", type=int, default=15, help="循环间隔秒（默认 15）")
    x.add_argument("--since-hours", type=float, default=24, help="首轮候选时间窗（默认 24 小时）")
    x.add_argument("--stale-seconds", type=int, default=900, help="working 会话 stale 阈值（默认 900 秒）")
    x.add_argument("--active-seconds", type=int, default=120, help="active 会话 running 阈值（默认 120 秒）")
    x.add_argument("--max-sessions", type=int, default=200, help="单轮最多扫描会话数（默认 200）")
    x.add_argument("--max-tail-bytes", type=int, default=262144, help="JSONL 首轮尾部字节数（默认 256KB）")
    x.add_argument("--auto-handoff", action="store_true", help="观察到 needs_takeover 时自动生成 draft 交接提案")
    x.add_argument("--request-approval", action="store_true", help="配合 --auto-handoff 创建 pending 接管审批")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_workbuddy_ai)
    _import_v06("acc_observe_zcode").add_parser(po)
    _import_v06("acc_observe_qianwen").add_parser(po)
    _import_v06("acc_observe_probe").add_parser(po)
    x = po.add_parser("list", help="查看已观察会话")
    x.add_argument("--agent", default=None); x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_list)
    x = po.add_parser("status", help="查看观察计数、最近扫描与累计（llm_calls 恒为 0）")
    x.add_argument("--observer-id", default=None); x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_observe_status)

    # v1.2 控制通道：非桌面 UI 入口的发现与受控调用
    _import_v06("acc_control").add_parser(sub)

    # v0.13 受控接管执行（审批门）
    ptk = sub.add_parser("takeover", help="受控接管：发起审批并在批准后创建接手 Attempt、交付 draft 交接包（v0.13）").add_subparsers(dest="sub", required=True)
    x = ptk.add_parser("request", help="为 draft 交接包发起 pending 接管审批（不改变状态）")
    x.add_argument("--handoff", required=True); x.add_argument("--risk", default="medium", choices=["low", "medium", "high"])
    x.add_argument("--ttl-minutes", type=int, default=30); x.add_argument("--note", default="")
    x.add_argument("--with-continue", action="store_true",
                   help="同时创建接管后的接续派发审批（takeover.continue；目标无自动通道时只登记 manual）")
    x.add_argument("--continue-ttl-minutes", type=int, default=None,
                   help="接续审批过期分钟数（默认同 --ttl-minutes）")
    x.set_defaults(func=cmd_takeover_request)
    x = ptk.add_parser("apply", help="凭已批准的接管审批创建接手 Attempt 并交付交接包")
    x.add_argument("--handoff", required=True); x.add_argument("--approval", required=True)
    x.add_argument("--session", default=None, help="指定接手 active Session（默认取目标 Agent 最近 active Session）")
    x.add_argument("--continue-approval", default=None,
                   help="交付后立即用该已批准的 takeover.continue 审批派发接续（v1.6）")
    x.add_argument("--continue-timeout", type=float, default=300.0)
    x.add_argument("--continue-cwd", default=None, help="控制通道/wake_command 的工作目录（可选）")
    x.set_defaults(func=cmd_takeover_apply)
    x = ptk.add_parser("sweep", help="批量执行已由用户批准的接管审批，并派发已批准的接续（不创建/修改审批决定，幂等）")
    x.add_argument("--work", default=None); x.add_argument("--handoff", default=None)
    x.add_argument("--session", default=None); x.add_argument("--format", default="text", choices=["text", "json"])
    x.add_argument("--no-continue", dest="dispatch_continuations", action="store_false", default=True,
                   help="只清扫 takeover.execute，不派发 takeover.continue")
    x.add_argument("--continue-timeout", type=float, default=300.0)
    x.add_argument("--continue-cwd", default=None)
    x.set_defaults(func=cmd_takeover_sweep)

    # v1.6 接管后的接续派发（P0-2）
    _import_v06("acc_continue").add_parser(sub)

    # v1.0 跨天值守守护（观察 -> 自动提案/请求审批 -> 自动执行已批准接管）
    pd = sub.add_parser("daemon", help="v1.0 跨天值守守护：周期观察 + 自动提案/请求审批 + 执行已批准接管").add_subparsers(dest="sub", required=True)
    def _add_observer_source_args(x):
        x.add_argument("--source", action="append", default=None,
                       choices=["workbuddy", "workbuddy-ai", "zcode", "qianwen", "all"],
                       help="观察源，可重复；默认 workbuddy；all=四个可读源")
        x.add_argument("--home", default=None, help="WorkBuddy 数据根目录（默认 ~/.workbuddy）")
        x.add_argument("--db", default=None, help="覆盖 WorkBuddy SQLite 路径（默认 <home>/workbuddy.db）")
        x.add_argument("--projects-dir", default=None, help="覆盖 WorkBuddy projects 目录（默认 <home>/projects）")
        x.add_argument("--workbuddy-ai-home", default=None, help="WorkBuddy AI 数据根目录（默认 ~/.workbuddy-ai）")
        x.add_argument("--workbuddy-ai-db", default=None, help="覆盖 WorkBuddy AI SQLite 路径")
        x.add_argument("--workbuddy-ai-projects-dir", default=None, help="覆盖 WorkBuddy AI projects 目录")
        x.add_argument("--zcode-home", default=None, help="ZCode 数据根目录（默认 ~/.zcode）")
        x.add_argument("--zcode-db", default=None, help="覆盖 ZCode SQLite 路径（默认 <home>/cli/db/db.sqlite）")
        x.add_argument("--qianwen-home", default=None, help="千问数据根目录（默认 LOCALAPPDATA 下的 Qianwen 目录）")
        x.add_argument("--qianwen-events-dir", default=None, help="只扫描指定千问 sessions 目录（调试用）")
        x.add_argument("--observer-id", default=None, help="观察者/守护 ID（默认按单源或多源自动生成）")
        x.add_argument("--agent", default=None, help="单源时覆盖 Agent ID；多源时仅覆盖 WorkBuddy 源的 Agent ID")
        x.add_argument("--since-hours", type=float, default=24)
        x.add_argument("--stale-seconds", type=int, default=900)
        x.add_argument("--active-seconds", type=int, default=120)
        x.add_argument("--max-sessions", type=int, default=200)
        x.add_argument("--max-tail-bytes", type=int, default=262144)
    x = pd.add_parser("run", help="运行值守守护（单实例锁 + 心跳；默认自动提案/请求审批/执行已批准接管）")
    _add_observer_source_args(x)
    x.add_argument("--interval", type=float, default=15.0, help="循环间隔秒（默认 15）")
    x.add_argument("--auto-handoff", action=argparse.BooleanOptionalAction, default=True,
                   help="观察到 needs_takeover 时自动生成 draft 交接提案（默认开启）")
    x.add_argument("--request-approval", action=argparse.BooleanOptionalAction, default=True,
                   help="为 draft 交接提案自动创建 pending 接管审批（默认开启；需 auto-handoff）")
    x.add_argument("--auto-apply", action=argparse.BooleanOptionalAction, default=True,
                   help="每轮执行用户已批准的 takeover.execute 审批并派发已批准的 takeover.continue 接续（默认开启；绝不替用户批准）")
    x.add_argument("--continue-timeout", type=float, default=300.0,
                   help="每轮接续派发的外部调用超时秒数（默认 300）")
    x.add_argument("--continue-cwd", default=None, help="接续派发的工作目录（可选）")
    x.add_argument("--handoff-repo", action="append", default=None,
                   help="项目目录（可重复）：每轮按输入指纹自动刷新项目级交接包（v1.12，零 LLM）")
    x.add_argument("--handoff-since-hours", type=int, default=72,
                   help="自动交接包回看小时数（默认 72）")
    x.add_argument("--max-cycles", type=int, default=0, help="最多执行轮数（0=无限；用于测试/一次性巡检）")
    x.add_argument("--once", action="store_true", help="只跑一轮（等价 --max-cycles 1）")
    x.add_argument("--lock-file", default=None, help="单实例锁文件（默认 <ACC_DB>.daemon-<observer>.lock）")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_daemon_run)
    x = pd.add_parser("status", help="查看值守守护状态与心跳")
    x.add_argument("--observer-id", default=None, help="只查看指定观察者；省略则列出全部")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_daemon_status)

    # v1.0/v1.8 工作台：静态 HTML / JSON 快照 + 本地只读 HTTP 服务（自动刷新）
    pb = sub.add_parser("board", help="工作台：生成单文件 HTML/JSON 快照，或 serve 启动本地只读服务")
    pb.add_argument("--work", default=None, help="只展示指定工作项")
    pb.add_argument("--limit", type=int, default=20, help="列表/事件条数上限（默认 20）")
    pb.add_argument("--output", default=None, help="写入 HTML 文件（省略则输出到 stdout）")
    pb.add_argument("--format", default="html", choices=["html", "json"])
    pb.set_defaults(func=cmd_board)
    pb_subs = pb.add_subparsers(dest="board_cmd")
    pbs = pb_subs.add_parser("serve", help="启动本地只读工作台服务（页面自动刷新，默认 127.0.0.1:8767）")
    pbs.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅回环；非回环需 --allow-remote）")
    pbs.add_argument("--port", type=int, default=8767, help="监听端口（0 表示系统分配）")
    pbs.add_argument("--work", default=argparse.SUPPRESS, help="只展示指定工作项")
    pbs.add_argument("--limit", type=int, default=argparse.SUPPRESS, help="列表/事件条数上限（默认 20）")
    pbs.add_argument("--interval", type=int, default=5, help="页面自动刷新秒数（0 关闭，默认 5）")
    pbs.add_argument("--allow-remote", action="store_true", help="允许绑定非回环地址（无鉴权，谨慎使用）")
    pbs.set_defaults(func=cmd_board_serve)

    # v1.9 一键工作台：单实例守护只读服务 + 自动打开浏览器 + 异常自动重启 + 登录自启
    pw = sub.add_parser("workbench", help="v1.9 一键工作台：启动/守护只读服务并打开浏览器；支持 status/stop/autostart")
    pw.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅回环；非回环需 --allow-remote）")
    pw.add_argument("--port", type=int, default=8767, help="监听端口（默认 8767）")
    pw.add_argument("--interval", type=int, default=5, help="页面自动刷新秒数（0 关闭，默认 5）")
    pw.add_argument("--work", default=None, help="只展示指定工作项")
    pw.add_argument("--limit", type=int, default=20, help="列表/事件条数上限（默认 20）")
    pw.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    pw.add_argument("--no-restart", action="store_true", help="服务异常退出后不自动重启")
    pw.add_argument("--quiet", action="store_true", help="不输出常规日志（登录自启用）")
    pw.add_argument("--allow-remote", action="store_true", help="允许绑定非回环地址（无鉴权，谨慎使用）")
    pw.set_defaults(func=cmd_workbench)
    pws = pw.add_subparsers(dest="workbench_cmd")
    x = pws.add_parser("status", help="查看工作台运行状态与登录自启")
    x.add_argument("--format", default="text", choices=["text", "json"])
    x.set_defaults(func=cmd_workbench_status)
    x = pws.add_parser("stop", help="停止当前工作台守护与服务")
    x.set_defaults(func=cmd_workbench_stop)
    pwa = pws.add_parser("autostart", help="工作台登录自启管理：enable/disable/status")
    pwa_sub = pwa.add_subparsers(dest="action", required=True)
    for act, hlp in (("enable", "开启登录自启（后台静默运行，不自动打开浏览器）"),
                     ("disable", "关闭登录自启"),
                     ("status", "查看登录自启")):
        x = pwa_sub.add_parser(act, help=hlp)
        x.set_defaults(func=cmd_workbench_autostart)

    # v1.7 本地环境补丁账本：Agent 宿主补丁登记 + 升级/覆盖后失效校验
    _import_v06("acc_patch").add_parser(sub)
    # v1.19 控制面可靠性：作用域授权 / 持久任务队列 / 脱敏 checkpoint
    _import_v06("acc_grants").add_parser(sub)
    _import_v06("acc_jobs").add_parser(sub)
    _import_v06("acc_checkpoint").add_parser(sub)

    x = sub.add_parser("status", help="总览或单个工作项详情"); x.add_argument("--work", default=None); x.set_defaults(func=cmd_status)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        rc = args.func(args)
    except ValueError as exc:
        die(str(exc))
    if isinstance(rc, int) and rc:
        sys.exit(rc)


if __name__ == "__main__":
    main()

