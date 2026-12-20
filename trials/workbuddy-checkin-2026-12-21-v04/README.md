# ACC v0.4 试运行记录：移动审批桥 + WorkBuddy 签到 + 桌面操控授权

日期：2026-12-21（UTC+8）
环境：SORA（Windows）
试运行库：`prototype/.demo-v04/trial.db`（已 gitignore）

## 一、移动审批桥（v0.4）

- 启动：`python prototype\acc.py bridge serve --host 0.0.0.0 --port 8766`（PID 35960）
- 健康检查：`http://127.0.0.1:8766/health` → `{"ok":true,"service":"acc-mobile-approval-bridge","version":"0.4"}`
- 局域网地址：`http://192.168.1.2:8766`；Windows 本机通过该地址 GET 审批页成功。
- 说明：本轮两次“手机审批”均由本机 PowerShell HTTP 客户端模拟手机页面的 GET/POST 完成，不是真实手机上的浏览器点击；手机是否可达、Windows 防火墙是否放行尚未验证。

## 二、第一步：重新进行 WorkBuddy 每日签到

### 审批

- 工作项：W-1「重新验证 WorkBuddy 每日签到」
- 审批：AP-1，agent=workbuddy，requested_by=doubao，action=`gui:workbuddy:checkin`，scope=`sora:WorkBuddy`，risk=medium，fingerprint=`1af23da7a33efa5d`
- 流程：`approval link --id AP-1 --ttl 60 --base-url http://192.168.1.2:8766`
  - GET 页面 200，含“批准本次动作”
  - 本机 HTTP POST `decision=approve&fingerprint=1af23da7a33efa5d`
  - AP-1 → `approved`，`decided_by=user`，`decision_note` 记录“试运行：本机 HTTP 客户端模拟手机页面审批”
  - 随后 `wake --agent workbuddy --work W-1 --approval AP-1 --execute` 消费批准并成功执行（WK-1，exit=0，输出 `ACC v0.4 wake-ok: approval consumed and execution recorded`）；AP-1 的 `consumed_by=WK-1`（一次性批准已使用）

### 实际签到结果（界面状态变化 + 成功提示）

1. **WorkBuddy AI 5.12.5**（`E:\Program Files\WorkBuddy\versions\5.12.5\WorkBuddyAI-app.exe`）
   - 点击前：弹窗显示「本月累计已签到 3 天 · 已领取 125 积分」，按钮「签到领 25 积分」可点。
   - 点击后：按钮变为「签到中...」/禁用；约 3 秒后 AX 更新为「本月累计已签到 4 天 · 已领取 150 积分」，第 4 天变为「已签到」，按钮变为「已签到，明天可领 25 积分」。
   - 观察：次数 +1、积分 +25，按钮状态切换为已签。

2. **WorkBuddy 5.13.1**（`D:\WorkBuddy\versions\5.13.1\WorkBuddy-app.exe`）
   - 点击前：打开左下角「Buddy加油站」，卡片显示「每日可领 100 积分，有效期为领取之日起 1 个月」和按钮「立即领取」。
   - 点击后：按钮变为「领取中...」；约 3 秒后 AX 出现文本「领取成功」，原卡片被邀约卡片「邀好友赚积分，最高得 3 万！」替换。
   - 观察：从可领取状态变为成功提示并更新卡片。
   - 备注：本轮开始前再次检查时，按钮仍为「立即领取」，说明上一轮 v0.3 的签到没有实际成功；本轮确实发生了状态变化。

### 证据边界

- 以上是应用界面状态跳变和成功提示，不是账号后端积分流水截图。
- 未在用户账户积分明细/后端独立核验；因此 W-1 保留人工确认，不把界面状态直接等同于已到账。

## 三、第二步：尝试通过 ACC 授权桌面操控

- 工作项：W-2「通过 ACC 尝试授权桌面操控」
- 审批：AP-2，agent=workbuddy，requested_by=doubao，action=`gui:desktop:control`，scope=`sora:desktop:WorkBuddy`，risk=high，fingerprint=`b96372290012a58d`
- 流程：`approval link --id AP-2 --ttl 60 --base-url http://192.168.1.2:8766` → 本机 HTTP GET 200 → 本机 HTTP POST approve → AP-2 `approved`（`decided_by=user`，高风险仅 user）→ `wake --agent workbuddy --work W-2 --approval AP-2 --execute` 成功（WK-2，exit=0，AP-2 已消费）。
- 桌面操作尝试：审批通过后，在 SORA 上调用 `gcu.switchDesktop('main')`，未返回权限错误；随后能读取到主桌面 WorkBuddy 应用列表（WorkBuddyAI-app.exe、WorkBuddy-app.exe 均为 running，Doubao.ChatApp 为 running）。
- 重要边界：
  - ACC 审批只是“该动作已被用户批准”的记录和凭据；它不改变豆包/桌面宿主自身的设备权限。
  - 用户截图中手机豆包出现的「前往电脑版操作 / 手机上不支持当前操作」属于宿主 App 的权限弹窗，ACC v0.4 没有绕过它；这部分仍需宿主自身支持或 PC 端确认。
  - 本次是在 SORA 本机已验证具备桌面工具权限的环境里测试，不能据此证明手机端豆包宿主会放行。

## 四、结论

- v0.4 移动审批桥的最小闭环在 SORA 本机跑通：签发短时/单次/指纹绑定链接 → 页面展示 → POST 审批 → 一次性消费 → wake 执行。
- 两个 WorkBuddy 本轮都观察到了实际的签到成功状态变化；是否到账以用户账号积分明细为准。
- ACC 不能替代宿主级设备授权；要真正做到“手机 ACC 审批替代 PC 弹窗”，需要宿主权限层配合（或后续 App/宿主集成），不是 v0.4 单靠 H5 能完成的。

## 五、试运行后清理

- 已停止移动审批桥进程（PID 35960），确认 8766 端口无监听。
- 已删除本轮使用过的审批链接文件（`ap1-link.json`、`ap2-link.json`）。
- 已修复并验证审批桥日志脱敏：`ApprovalBridgeHandler.log_message` 会把 `/approve/<token>` 替换为 `/approve/<redacted>`，不把完整 token 写入普通日志；已清理试运行日志中的历史 token。
- 本地提交：`80c4f10`（v0.4 功能）+ `7c1079f`（日志脱敏与试运行记录）；`git push` 仍因无法连接 github.com:443 失败。