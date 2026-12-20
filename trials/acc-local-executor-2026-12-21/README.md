# ACC v0.5 试运行记录：PC 本地桌面执行器（PC 一次授权 + 手机逐次审批）

> 历史记录：本次试运行发生在按动作逐次授权阶段。后续已按 DEC-025 改为**一次任务一次批准**（`desktop.task` + `executor act` + `approval close`），任务内多个白名单动作无需逐次请求用户批准；下方记录保留当时证据原貌。

日期：2026-12-21（UTC+8）
环境：SORA（Windows）
试运行库：`prototype/.demo-v05/trial.db`（已 gitignore）
输出目录：`prototype/.demo-v05/desktop-out/`（已 gitignore，含试运行截图）

## 一、为什么这条路能绕开“宿主授权弹窗”

豆包移动端在请求桌面操控时会弹出「前往电脑版操作 / 手机上不支持当前操作」，这是宿主 App 的设备权限边界，ACC 没有去模拟或绕过它。

v0.5 换了一个思路：**不要求宿主把桌面权限授予 ACC，而是让 ACC 在 PC 上拥有自己的本地执行器。**

- **PC 只授权一次**：用户在 PC 本机运行 `acc executor enroll --node sora --confirm-pc`，显式授权 ACC 本地执行器；之后无需再在 PC 点任何授权。
- **每次动作手机审批**：任何 `desktop.*` 动作必须先生成 ACC 审批（带精确 JSON 参数，参数参与动作指纹），由本人在手机 H5 审批页批准；PC 执行器只执行已批准、未过期、未消费且由 `user` 批准的审批。
- **执行器白名单**：`desktop.screenshot / desktop.click / desktop.type_text / desktop.press_key`；不执行任意 shell、不启动任意可执行文件。

## 二、试运行过程

### 1. 初始化与 PC 一次性授权

- 登记 Node `sora`（online）、Agent `doubao`（reviewer）、`workbuddy`（executor，绑定 sora）。
- 创建 W-1「通过 ACC 本地执行器完成桌面操控（绕过宿主设备授权）」。
- 运行 `executor enroll --node sora --confirm-pc` → 日志记录 `executor.enrolled`。
- 启动移动审批桥：`python prototype\acc.py bridge serve --host 0.0.0.0 --port 8766`。
- 启动一个临时 WinForms 测试窗口「ACC Executor Test Target」，输入框屏幕中心坐标由窗口自己写入 `target_result.json`（本次为 `(470, 279)`）。

### 2. 手机审批与本地执行结果

所有审批均为 `risk=high`，经本机 HTTP 客户端模拟手机 H5 页面 GET/POST 批准（不是真实手机点击）；审批页显示动作参数（`动作参数` 字段）。

| 审批 | 动作 | 参数 | 执行记录 | 结果 |
|---|---|---|---|---|
| AP-1 | `desktop.screenshot` | `{"region":[0,0,1920,1080]}` | EX-1 | 成功；保存 `desktop-out/EX-1-screenshot.png` |
| AP-2 | `desktop.click` | `{"button":"left","x":470,"y":279}` | EX-2 | **失败**：pywinauto `mouse.click()` 不接受 `double` 参数（实现 bug，已修） |
| AP-3 | `desktop.type_text` | `{"text":"ACC v0.5 本地执行器：手机审批通过，桌面输入成功"}` | EX-3 | 成功；测试窗口 `target_result.json` 收到完整中文文本 |
| AP-4 | `desktop.click` | 同 AP-2 | EX-4 | 重试成功；执行前光标 `(10,10)`，执行后 `(470,279)` |
| AP-5 | `desktop.screenshot` | `{"region":[0,0,1920,1080]}` | EX-5 | 成功；`EX-5-screenshot.png` 显示测试窗口已收到文本 |

- 每次审批只能消费一次；`consumed_by` 记录为对应 `EX-n`；AP-2 即使执行失败也已消费，未自动重试，重试使用新审批 AP-4。
- AP-3 在未点击的情况下也成功，是因为测试窗口启动时已聚焦输入框；AP-4 单独验证了真实鼠标移动与点击。
- 截图证据：`EX-5-screenshot.png`（试运行产物，未提交；最终回复中附上）。

### 3. 安全与失败路径验证

- `test_acc.py TestDesktopExecutor` 覆盖：
  - 未 `--confirm-pc` 不能 enroll；未 enroll 不能 serve；
  - `payload` 参与动作指纹，坐标变化导致指纹不同；
  - reviewer Agent 批准 `desktop.*` 时执行器仍拒绝（只接受 `decided_by=user`）；
  - 篡改 DB 中 `payload` 后指纹失配，执行器跳过且不消费审批；
  - 真实截图审批执行一次后再次 `--once` 不会重复执行；
  - `executor revoke` 后 `serve` 拒绝。
- 发现并修复：`acc_executor._click` 对 `pywinauto.mouse.click` 传了不存在的 `double` 参数；修复为双击调用 `mouse.double_click`。

## 三、边界与限制

- 本方案**不绕过**豆包宿主自身的设备权限弹窗；它让 ACC 不再依赖宿主授予桌面权限，而是由 PC 上的 ACC 本地执行器直接操作键鼠。若某个动作必须使用宿主 Agent 自己的会话/工具（例如宿主内部专属能力），仍受宿主权限约束。
- PC 一次性授权目前是本地 CLI 显式命令 + 本地 SQLite 记录；同一 Windows 用户下的恶意进程仍可读写数据库，这不是强隔离边界。更强做法是独立 Windows 服务/低权限用户 + 设备配对证书。
- 移动审批仍是局域网 HTTP + 签名单次链接；没有 TLS/设备配对/公网 relay；本机 HTTP 客户端模拟不等于真实手机已验证。
- `desktop.click/type_text/press_key` 是真实键鼠输入，可能影响正在使用的窗口；运行执行器时应保证 PC 可被控制，或后续增加窗口白名单/前台校验。

## 四、试运行后清理

- 已停止移动审批桥与 WinForms 测试窗口。
- 已清理审批桥日志中的完整 `/approve/<token>`（脱敏为 `/approve/<redacted>`）；确认 8766 端口无监听。
- 未提交 `.demo-v05/` 下的 DB、截图、测试窗口脚本与日志。