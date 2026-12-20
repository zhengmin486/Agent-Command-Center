#!/usr/bin/env bash
# ACC v0.2 演示：协调「豆包」与两个「WorkBuddy」实例，并演示 Node / 审批 / 唤醒薄片。
# 场景：WorkBuddy-1 接了工作项，做到一半免费额度耗尽 → ACC 生成交接包 → WorkBuddy-2 接手完成 → 豆包验收。
# 说明：豆包侧的命令是真实执行的；WorkBuddy-1/2 在演示中以「用户代为登记显式信号」的方式模拟（本机未安装 WorkBuddy）。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
export ACC_DB="$DIR/.demo/acc.db"
rm -rf "$DIR/.demo"
mkdir -p "$DIR/.demo"
ACC="python3 $DIR/acc.py"

hr() { printf '\n========== %s ==========\n' "$1"; }

hr "0. 初始化"
$ACC init

hr "1. 登记三个 Agent：豆包（验收人，Skill 接入）+ WorkBuddy-1 + WorkBuddy-2（执行者，External / 人工桥接）"
$ACC agent add --id doubao --name "豆包" --product "豆包 / Doubao" --plan free --managed-by host --formats skill --role reviewer --capabilities observe,verify --note "Skill 接入：通过 acc CLI 读写状态"
$ACC agent add --id workbuddy-1 --name "WorkBuddy-1（工作伙伴 A）" --product "豆包工作 WorkBuddy" --plan free --managed-by user --formats manual,skill --role executor --capabilities observe --note "免费套餐，额度按日重置"
$ACC agent add --id workbuddy-2 --name "WorkBuddy-2（工作伙伴 B）" --product "豆包工作 WorkBuddy" --plan free --managed-by user --formats manual,skill --role executor --capabilities observe --note "免费套餐，WorkBuddy-1 额度耗尽时的接手者"
$ACC agent list

hr "2. 创建一个小工作项：起草 ACC V0.1 工具 schema 草案"
$ACC work create \
  --title "起草 ACC V0.1 工具 schema 草案" \
  --goal "按 ARCHITECTURE §3.4 列出 V0.1 候选工具，每个工具给出 name、description、input/output schema 与风险级别" \
  --acceptance "8 个工具齐全；每个都有 name/description/input_schema/output_schema/risk；输出到 prototype/examples/tool-schema-draft.json" \
  --reviewer doubao

hr "3. WorkBuddy-1 接活（External 会话，用户自开）"
$ACC session register --agent workbuddy-1 --title "WorkBuddy-1 桌面会话" --ref "workbuddy-desktop:#1" --managed-by user
$ACC attempt start --work W-1 --session S-1 --note "WorkBuddy-1 开始处理"
$ACC attempt progress --attempt A-1 --fence 1 \
  --done "已完成 6/8 个工具草案，写到 prototype/examples/tool-schema-v0.5.json" \
  --next "补齐 acc_handoff_ack、acc_quota 两个工具并逐项自检" \
  --blocked "尚未运行 JSON 校验"
$ACC attempt artifact --attempt A-1 --fence 1 --kind file --locator "prototype/examples/tool-schema-v0.5.json" --desc "草稿 v0.5：前 6 个工具，未校验"
echo "-- 协调层被动快照（不要求执行方配合，也不消耗执行方额度）："
$ACC snapshot --work W-1 --path "$DIR/examples" --note "WorkBuddy-1 半成品目录"

hr "4. WorkBuddy-1 免费额度耗尽（用户把提示贴回来 → 登记为显式信号；同时更新配额状态）"
$ACC attempt fail --attempt A-1 --fence 1 --reason quota_exhausted --detail "用户粘贴 WorkBuddy-1 提示：今日免费额度已用完，明日自动重置"
$ACC agent quota --id workbuddy-1 --state exhausted --reset-at "2026-12-21T00:00:00+08:00" --note "按日重置"

hr "5. ACC 配额感知路由建议"
$ACC route --work W-1

hr "6. 生成交接包（给 WorkBuddy-2；含 entry_commit / next_action / verify_cmd 三个接手入口字段）"
ENTRY_COMMIT="$(git -C "$DIR/.." rev-parse --short HEAD 2>/dev/null || echo unknown)"
$ACC handoff prepare --work W-1 --from-attempt A-1 --to-agent workbuddy-2 \
  --entry-commit "$ENTRY_COMMIT" \
  --next-action "在 v0.5 草稿上补齐 acc_handoff_ack 与 acc_quota，并逐项自检 5 个字段" \
  --verify-cmd "python3 -m json.tool prototype/examples/tool-schema-draft.json" \
  --next "在草稿 v0.5 上补齐缺失的 2 个工具（acc_handoff_ack、acc_quota）" \
  --next "按 acceptance 逐项自检 8 个工具的 5 个字段，输出最终文件 prototype/examples/tool-schema-draft.json" \
  --unknown "上一执行者自检过哪些字段（未说明）" \
  --do-not-redo "不要重写已完成的 6 个工具（除非发现字段缺失）" \
  --do-not-redo "不要重新调研 ARCHITECTURE §3.4（工具清单已给出）"
$ACC handoff show --id H-1 --format md

hr "6b. 接手方精简入口：一条命令拿到 resume（并写入 .acc/resume.md 供只读仓库的 Agent 直接读取）"
$ACC resume --work W-1 --write "$DIR/.demo/project"

hr "7. WorkBuddy-2 接手（新会话 + 新 Attempt，fence=2）"
$ACC session register --agent workbuddy-2 --title "WorkBuddy-2 桌面会话" --ref "workbuddy-desktop:#2" --managed-by user
$ACC attempt start --work W-1 --session S-2 --note "WorkBuddy-2 接手"
$ACC handoff deliver --id H-1 --to-attempt A-2
$ACC inbox --agent workbuddy-2
$ACC handoff ack --id H-1 --attempt A-2 --fence 2 --note "我理解：在 v0.5 草稿上补齐剩余 2 个工具并逐项自检 5 个字段，不重写已有 6 个。"

hr "8. WorkBuddy-2 推进并交付"
$ACC attempt progress --attempt A-2 --fence 2 \
  --done "已补齐 acc_handoff_ack 与 acc_quota，并逐项自检 8 个工具的 5 个字段" \
  --next "等待验收"
$ACC attempt artifact --attempt A-2 --fence 2 --kind file --locator "prototype/examples/tool-schema-draft.json" --desc "最终草案 v1：8 个工具齐全"
$ACC attempt complete --attempt A-2 --fence 2 --summary "已按验收标准补齐 8 个工具并输出 prototype/examples/tool-schema-draft.json"

hr "9. 栅栏演示：旧执行者的迟到写入被拒绝"
echo "-- 9a. WorkBuddy-1 拿着旧 Attempt A-1 / fence=1 写入："
$ACC attempt progress --attempt A-1 --fence 1 --note "迟到的进度（应被拒绝）" 2>&1 || true
echo "-- 9b. 即使误用当前 Attempt A-2，但持旧 fence=1："
$ACC attempt progress --attempt A-2 --fence 1 --note "迟到的进度（应被拒绝）" 2>&1 || true
echo "（以上两条是预期的拒绝信息：旧执行者不能覆盖新接手者的状态）"

hr "10. 豆包验收（先核验产物，再用统一的 work accept 验收；交接包自动置 verified）"
$ACC artifact verify --id ART-3 --by doubao --note "已核对 prototype/examples/tool-schema-draft.json：8 个工具齐全，字段完整"
$ACC work accept --work W-1 --agent doubao --note "已核对产物与验收标准，通过验收。"

hr "11. 最终状态"
$ACC status --work W-1

hr "12. 事件日志（唯一真相源）"
$ACC events --work W-1

hr "13. v0.2：登记 Sora 执行节点，绑定 WorkBuddy-2，并配置唤醒命令"
$ACC node register --id sora --name "Sora（Windows 常开 PC）" --platform windows --endpoint "relay://sora" --note "执行节点；v0.2 只做本地记录，真实出站连接后续接入"
$ACC node heartbeat --id sora --note "在线"
$ACC node bind --node sora --agent workbuddy-2
$ACC agent capabilities --id workbuddy-2 --capabilities observe,wake --note "demo: 验证无头唤醒命令可运行"
$ACC agent wake-config --id workbuddy-2 --command "python3 -c \"print('workbuddy-2 woken on Sora')\""
$ACC node show --id sora

hr "14. 新建远程值守工作项：手机上的宿主请求 ACC 唤醒 WorkBuddy-2"
$ACC work create \
  --title "夜间远程值守：唤醒 WorkBuddy-2 整理次日待办" \
  --goal "由手机端通过 ACC 发起唤醒请求，经人工审批后，在 Sora 上唤醒 WorkBuddy-2 执行" \
  --acceptance "审批已批准且只消费一次；唤醒命令退出码为 0；事件日志可追溯" \
  --reviewer doubao
$ACC wake --agent workbuddy-2 --work W-2 --note "先看计划，不启动进程"
$ACC approval request --work W-2 --agent workbuddy-2 --requested-by doubao \
  --action "wake:workbuddy-2" --scope "work:W-2" --risk medium \
  --expires-at "2026-12-31T00:00:00+08:00" \
  --note "手机端值守请求：夜间唤醒 WorkBuddy-2 一次"
$ACC approval list --work W-2 --status pending
echo "-- 接手方/宿主通过 resume 看到待审批："
$ACC resume --work W-2

hr "15. 用户在手机上批准（一次性），ACC 才执行唤醒"
$ACC approval decide --id AP-1 --decision approve --by user --note "手机上确认：只允许本次唤醒"
$ACC approval show --id AP-1
$ACC wake --agent workbuddy-2 --work W-2 --approval AP-1 --execute --timeout 30
echo "-- 同一审批再次执行会被拒绝（防重放）："
$ACC wake --agent workbuddy-2 --work W-2 --approval AP-1 --execute 2>&1 || true

hr "16. v0.2 状态与唤醒记录"
$ACC status --work W-2
$ACC wake --list --work W-2
$ACC events --work W-2
