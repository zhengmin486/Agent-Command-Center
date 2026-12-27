# 外部工具链协调：magpie / CC-Switch / DSH Go 与 ACC

- 日期：2026-12-27（本机 Sora / Windows 实测）
- 适用范围：Sora 本机上同时安装并运行的三个外部工具，以及它们与 ACC 的边界
- 状态：草案 v1。前半部分记录已落地的事实，后半部分给出共存规则与待拍板项
- 关联：[DECISIONS.md](DECISIONS.md)（DEC-009 不重复外部 Agent、DEC-013 A2A 预留）、[ROADMAP.md](ROADMAP.md)、[ARCHITECTURE.md](ARCHITECTURE.md)

## 0. 一句话结论

三个工具都围着「本机多个 Agent」做事，但不在同一层：magpie 与 CC-Switch 管**模型通道与配置写入**，DSH Go 管**跨设备客户端、会话入口与群协作**，ACC 管**账本、审批、证据与交接**。三者不会互相替代，但共享三份稀缺资源——同一批 Agent 的配置文件、本机回环端口、同一份模型 Key。协调的本质就是：**每份资源只有一个主人**。任何一份资源出现两个写入方，故障都会表现为「时好时坏、说不清谁改的」。

## 1. 本机安装现状（2026-12-27 实测快照）

| 工具 | 版本 / 来源 | 程序位置 | 用户数据目录 | 当前监听 | 备注 |
| --- | --- | --- | --- | --- | --- |
| magpie | v0.1.7830，`yetone/magpie`（MIT） | `<本地安装目录>\Magpie\magpie.exe`（CLI/TUI）、`magpie-app.exe`（GUI） | `<本地安装目录>\Magpie\data`，经目录联接挂在 `<用户目录>\.config\magpie` | `127.0.0.1:3425`（网关） | `<本地安装目录>\Magpie` 已加入用户 PATH；未设开机自启 |
| CC-Switch | v4.0.63，`farion1231/cc-switch`（MIT）便携版 | `<本地安装目录>\CC-Switch\cc-switch.exe`（同目录 `portable.ini`） | `<本地安装目录>\CC-Switch\data`，经目录联接挂在 `<用户目录>\.cc-switch`；`settings.json` 与原始配置备份按上游设计留在默认目录 | 默认本地路由 `127.0.0.1:15721`（当前**未**监听，路由未启用） | 首次启动会按上游设计把已有 Claude Code / Codex / Gemini CLI / Grok Build / Antigravity 配置导入为 `default` provider（本机是否已生成未逐项核对）；未设开机自启 |
| DSH Go | v2.3.0 桌面便携版，`ccch1mneyyy/dsh-go`（AGPL-3.0，`sdk/`、`examples/` 为 MIT） | `<本地安装目录>\DSH-Go\dsh_go.exe`（自带 Node 22：`<本地安装目录>\DSH-Go\data\node\node.exe`） | `<本地安装目录>\DSH-Go\user-data`，经目录联接挂在 `<用户目录>\.dsh-go` | Agent 主机 `127.0.0.1:53389`（随机端口）；DSH Web 实例 `127.0.0.1:53414`（随机端口）；配对网关未监听（打开配对页才开始监听，UDP 47115 用于局域网发现） | 复用本机全局 DSH（`<用户目录>\AppData\Roaming\npm\node_modules\@deepseek-ai\dsh`）起 `dsh web --patch <数据目录>\agents\dsh\hive.yml`；桌面已有 `DSH Go.lnk`；未设开机自启 |

安装包留存（均在 E 盘）：

- `<本地安装包目录>\CC-Switch-v4.0.63-Windows-Portable.zip`
- `<本地安装包目录>\magpie-windows-amd64.exe`、`magpie-cli-windows-amd64.exe`、`SHA256SUMS`
- `<本地安装包目录>\dsh-go-windows-x64-2.3.0.zip`（108,615,102 B，SHA256 `c91dde75ff129077d3d426cf6472960100718efce2d85411b7e8a4c5e8a14bb0`，与 GitHub release asset digest 一致）

DSH Go 相关环境变量（读自带资源与上游文档，未全量实测）：`DSH_GO_HOST_HOME`（主机程序根，默认 `~/.dsh-go/host`）、`DSH_GO_GATEWAY_HOST`（网关监听地址，默认所有网卡；只做本机验收时设 `127.0.0.1`）、`DSH_GO_RELAY_URL` / `DSH_GO_RELAY_TOKEN`（自建中继）、`DSH_GO_RUNTIME_ROOT`。

> 注：表中端口为本次启动的随机端口，重启会变；只有 magpie 的 3425 与 CC-Switch 的 15721 是固定默认值。

## 2. 三者与 ACC 的职责边界

| 能力 / 资源 | magpie | CC-Switch | DSH Go | ACC |
| --- | --- | --- | --- | --- |
| 供应商预设、Key 托管 | 有（订阅登录态、各编码套餐、按量 Key、本地模型） | 有（19 工具、90+ 供应商预设） | 有（Model Channels，Key 进 DSH 凭据库） | **不做**：不存 Key、不写供应商配置 |
| 本地网关 / 协议互转 | 有（3425，四协议互转、failover） | 有（15721，熔断/健康监控/自动 failover） | 有（配对网关、远程/中继，给手机用） | **不做**：只允许 `ACC_API_BASE_URL` 指向外部网关 |
| 改写 Agent 配置文件 | 原子改写，保留注释与顺序 | 只换关键字段，保留 hooks/MCP/注释，首次改写前备份 | 用 `model-channels.json` + `<dataRoot>/channel-homes/` 隔离目录，不覆写 OAuth 凭据 | **永远不写**任何 Agent 配置 |
| 跨设备 / 手机入口 | 桌面菜单栏 + CLI/TUI/web | 桌面应用 | 手机 App（安卓/iOS/鸿蒙）+ Windows/Linux/macOS 桌面 | 只读远程 MCP（`acc oauth serve`，12 个只读工具） |
| 多 Agent 群协作 / 任务板 | 无 | 无 | **Agent Hive**：跨设备群 + 共享任务板 + 集中「等你批」队列 | 账本、attempt、handoff、审批、验收、证据 |
| 审批语义 | 无 | 无 | 席位权限由各会话自己的设置决定；消息不携带权限，Agent 不能替人批准 | 动作级审批：绑 payload、一次性消费、fence token、可审计 |
| 盘点 / 识别本机 Agent | `magpie ls`（13 个） | 19 工具预设 | agent-host 探测本机 Agent（Claude Code / Codex / Antigravity / Pi / Gemini CLI / OpenCode / Qwen Code / 自定义 ACP） | `acc agent discover`（14 个应用，只读元数据，能力默认 unknown） |

结论沿用已确认口径：**这四项（网关与协议互转、供应商预设/账号轮换、订阅登录态抓取、每 Agent 配置改写、通用资源库分发）ACC 明确不做，直接用现成工具。**

## 3. 冲突面与协调规则

### 3.1 配置文件写入权（最高优先）

重叠面：magpie 与 CC-Switch 都会改写同一批 Agent 的配置文件——Claude Code（`~/.claude/settings.json`）、Codex（`~/.codex/config.toml`）、Gemini CLI、Grok Build、Antigravity 等。两者都做了「保留注释/保留 hooks/原子改写/首次备份」，但**都只防自己出错，不防对方覆盖**：同一字段被后者改写后，前者不知道。dsh-go 走自己的隔离目录（`channel-homes`）并明确不改写用户既有 OAuth 凭据，冲突面最小。

- **R1**：同一台机器、同一时刻，**最多只有一个工具是配置写入方**（在 magpie 与 CC-Switch 中二选一）；另一个要么不启用路由/不改写，要么卸载。dsh-go 不参与这轮写入，ACC 永远不写。
- 状态：**待拍板**（见 §5-1）。拍板前不要把两个工具同时打开路由或同时保存 provider。

### 3.2 API Key 副本

- 现状：magpie 的 Key/登录态落在数据目录（`providers.json`、`logins.json`、`caller-keys.json` 等）；CC-Switch 落在 `cc-switch.db` 与各类 `*_accounts.json`；dsh-go 的渠道 Key 在 DSH 凭据库里。
- 风险：同一把 Key 被抄成三份后，轮换/吊销时漏改一处 → 401 与「用旧账号额度」混在一起，归因成本远大于省下的配置时间；落盘面也翻三倍。
- **R2**：一把 Key 只在**一处入库**（写入方工具的 provider，或 dsh-go 渠道，二者取其一）；其余消费者把 `base_url` 指向本地网关并用占位 key（CC-Switch 路由惯例是 `PROXY_MANAGED`）。禁止三处各存一份真 Key。
- **R3**：任何 Key 不进 ACC、不进仓库、不进文档：ACC 的 `ACC_API_KEY` 只从环境变量读、不落库不打印；本文件只记录位置，不记录值。

### 3.3 网关与端口

| 组件 | 地址 | 现状（2026-12-27） |
| --- | --- | --- |
| magpie 网关 | `127.0.0.1:3425` | 在听 |
| CC-Switch 本地路由 | `127.0.0.1:15721` | 未启用 |
| DSH Go Agent 主机 | `127.0.0.1:<随机>`（`--port 0`） | 本次 53389 |
| DSH Go 的 DSH Web 实例 | `127.0.0.1:<随机>`（`--port 0`） | 本次 53414 |
| DSH Go 配对网关 | 随机端口；UDP 47115 发现广播 | 未监听（打开配对页才开） |

- **R4：网关最多一层，不做链式串联。** 不要出现「Agent → dsh-go 渠道 → magpie 3425 → CC-Switch 15721 → 供应商」这种三层转发；选一条边：Agent → magpie 3425，或 Agent → CC-Switch 15721，或直连供应商。链式时超时、401、额度耗尽无法归因到哪一层，且每层都会改写请求头/模型名。
- **R5**：dsh-go 的主机与 DSH Web 端口每次启动随机，不要在别的工具里写死；需要固定端口时先在本文件登记再改。
- **R6**：一旦打开 dsh-go 的手机配对，网关会绑到非回环网卡，Windows 防火墙需要给 `<本地安装目录>\DSH-Go\data\node\node.exe` 放行（按程序放行，不按端口）；仅做本机脚本验收时设 `DSH_GO_GATEWAY_HOST=127.0.0.1`，此时手机连不上是预期行为。
- **R7**：开机自启最多保留一个（当前三个都未设）。dsh-go 桌面版是「关窗口主机照跑」，要真正退出得从托盘退出，否则会留着 Node 进程和端口。

### 3.4 审批与权限语义：同一个 attempt 只认一个批准账本

- DSH Go Hive：消息不携带权限，每个 Agent 能动什么由它自己的会话设置决定，**Agent 不能替人批准**；有一个集中的「等你批」队列；「人停下任何一个成员，整群停」「来回满 60 次而人一直没说话就停下来问」。
- ACC：动作级审批，绑 payload、一次性消费、fence token、批准与执行分离、产物可验证。
- 冲突点：同一个 Agent 会话既在 dsh-go 手机端等批准，又在 ACC 里挂着 pending 审批 → 手机点了批准，ACC 的 pending 仍是 stale；反过来也是。两边都以为自己代表了用户意志。
- **R8**：由 ACC 托管（有 work item / attempt）的执行，**批准只在 ACC 做**；dsh-go 只当查看或发起入口，不作为批准通道。在 dsh-go 里直接开的会话/群不挂 ACC attempt，ACC 只读观察、不接管。
- **R9**：不要把 ACC 的审批能力接进 dsh-go 手机端；ACC 的只读远程 MCP 与 dsh-go 的远程执行控制是两个平面，别混。ACC 只借 dsh-go Hive 的**设计**（见 §4）。

### 3.5 盘点与登记重叠

- magpie `ls` 认 13 个本机 Agent；CC-Switch 有 19 工具预设；dsh-go agent-host 自己探测本机 Agent 与会话；ACC `agent discover` 登记 14 个应用。四份清单口径不同、会随时间漂移。
- **R10**：盘点结果只是元数据，不等于能力。ACC 的 `agents` 表以 ACC 自己的 discover/observer 为准，不把另三家的清单自动灌进 ACC（避免「登记了 = 可唤醒」误判）。注意 dsh-go 目前不在 ACC 的 14 个应用清单里；ACC 登记的 `deepseek-harness` 指的是 DeepSeek Harness 本体，不自动覆盖 dsh-go。

### 3.6 数据目录与迁移

- 三个用户目录都已落到 E 盘，方式一致：C 盘只留目录联接（junction）：`<用户目录>\.config\magpie`、`<用户目录>\.cc-switch`、`<用户目录>\.dsh-go`。
- 例外：CC-Switch 的 `settings.json`、设备级状态与原始配置备份按上游设计永远留在默认目录，设置里改「CC Switch Configuration Directory」也不搬它。
- 注意：`<本地安装目录>\DSH-Go\data\` 是**程序自带资源**（Node 22、Flutter 资源），不是用户数据；用户数据在 `<本地安装目录>\DSH-Go\user-data\`。
- **R11**：迁移或重装只动 E 盘的实体目录，保持 C 盘联接路径不变；删除联接而不重建，工具会在 C 盘新建空数据目录，表现为「登录和配置全丢了」。
- **R12**：这三个用户目录不进任何 git 仓库、不进网盘同步、不打包给别人。

### 3.7 许可证与代码边界

- dsh-go 核心 AGPL-3.0（`sdk/`、`examples/` 为 MIT；品牌与吉祥物不在 AGPL 内）；magpie MIT；CC-Switch MIT。
- **R13**：不复制 dsh-go 任何代码进 ACC（公开与私有仓库都不行），只借设计思路；ACC 与三者只通过文件 / CLI / HTTP 松耦合，不做进程内嵌入。
- **R14**：对外描述 dsh-go 时必须写明是社区非官方客户端，不与 DeepSeek 官方关联。

### 3.8 更新与供应链

- magpie 每周/每版自动更新，Windows 构建未签名；CC-Switch 桌面应用内升级；dsh-go 桌面版首次向导有自动更新开关（当前未开）。上游节奏不一：截至 2026-12-27，dsh-go 最新 release v2.3.3 只发了 Android APK，Windows 最新完整包仍是 v2.3.0——手机 App 会比桌面主机新。
- **R15**：任一工具升级后复核三件事：端口是否变、数据目录是否移位、是否重写过 Agent 配置（看 `.claude\settings.json`、`.codex\config.toml` 的最近修改时间）。

## 4. ACC 从这三个工具借什么、不借什么

- 从 dsh-go Hive 借（只借思路，不抄代码）：
  1. `done` 报告四段式：`summary` / `changed` 文件 / `checks`（`passed` / `failed` / `skipped`）/ `remaining`，以及主机核验过的 `made` 文件清单——可补进 ACC attempt 的结果结构，替代自由文本。
  2. 人类闸门：「人停下任何一个成员，整群停」「来回满 60 次而人没说话就停下来问」——比单纯超时重试更贴近无人值守的真实。
  3. 成员失联语义：「会话随主机这次运行结束；主机换节点回来或 30 分钟够不着，没答的提问作废并告知对方，其名下未完任务放回群里」——对应 ACC 的 attempt 过期与任务回收。
  4. 按席位增量同步：只回变化的任务和新消息——将来若做只读看板，不做全量轮询。
- 不借：Hive 的五帧 P2P 传输层与群聊式自由对话（ACC 是单机单账本，跨设备群是 dsh-go 的强项）。
- 从 magpie / CC-Switch：只保留「只读消费其产出」这一条（如读 `magpie quota` 做池级额度信号，读不到回退 `unknown`）；不扩台账、不做路由。

## 5. 待拍板清单

1. 唯一配置写入方选 **magpie** 还是 **CC-Switch**；落选的那个是否停用路由或卸载。
2. 网关边缘选哪条边：`127.0.0.1:3425`（magpie） / `127.0.0.1:15721`（CC-Switch） / 直连。
3. 是否开启 dsh-go 的手机配对（会开非回环监听并加 Windows 防火墙规则）。
4. 是否为三者中的某一个设置开机自启（当前均未设）。
5. dsh-go 是否要作为新条目登记进 ACC 的 `agents`（还是继续只把 DSH 记为 `deepseek-harness`）。

## 6. 本次安装实测记录（2026-12-27）

- 下载走 `https://ghproxy.net/<GitHub 原始 URL>` 分片并行（2 MiB/片、12 并发），合并后 SHA256 与 GitHub release asset digest 一致。
- 解压到 `<本地安装目录>\DSH-Go\`（242.6 MB，含 `data\node` 内置 Node 22）；`dsh_go.exe` 为 Flutter 壳。
- 首次启动在 `<用户目录>\.dsh-go` 生成 `agents\host.json`、`agents\gateway\identity.json`、`agents\dsh\hive.yml`、`host\versions\<build>\...`；随后结束进程树（dsh_go + 2 个 node），把该目录整体迁到 `<本地安装目录>\DSH-Go\user-data`，原路径建目录联接；重启后确认继续在 E 盘写入（`agents\hive\talk.jsonl` 等在 E 盘更新时间戳）。
- 复核：`dsh_go.exe` 进程在跑；`127.0.0.1:53389`（Agent 主机）与 `127.0.0.1:53414`（DSH Web）在听；`127.0.0.1:3425` 仍是 magpie；CC-Switch 在跑但不监听端口。
- 安全提醒：`agents\host.json` 内含本机访问 token；`agents\dsh\web.log` 会打印带 token 的 DSH Web URL——这两个文件不要外传、不要贴进文档或截图。

## 7. 相关文件

- [../prototype/README.md](../prototype/README.md)：ACC 原型说明（含 `acc discover` 对 CC Switch 注册表探测的参考）
- [DECISIONS.md](DECISIONS.md)：DEC-009（不重复外部 Agent 能力）、DEC-013（A2A 预留，Proposed）
- [ROADMAP.md](ROADMAP.md)：v0.5.1 本机 Agent 盘点