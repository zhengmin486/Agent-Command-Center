# ACC v0.7 端到端失效接续实测报告

> 受控测试执行器（acc_worker.py，非原生商业 Agent、零 LLM）验证 ACC 连续性内核；不冒充 Claude Code/Codex/WorkBuddy 原生 Session 接入。

## 结果

- 工作项：W-1（最终状态：done；result=accepted）
- 失效 Attempt：A-1（process_exit，由 acc attempt monitor 通过 Agent 子进程 PID 退出检测，不是重启 Core/Node）
- 接手 Attempt：A-2；交接包：H-1（verified=True）
- 独立验收：doubao 运行 `python verify_text_tools.py` → `VERIFY_OK slugify=3/3 word_count=3/3`，核验产物 2 个，work accept 成功
- 重复劳动检查：通过（slugify/word_count 各一份；B 只读核对 slugify 后仅追加 word_count；duplicate_work_avoided=True）
- 交接包在声明能力前提示目标 handoff.receive=unknown：True（不把脚本驱动包装成自动接续）

## 验收指标记录

| 指标 | 实测 |
| --- | --- |
| 自动化步骤 | init/register/agent/attempt/watch/kill/monitor/diagnose/route/handoff prepare+deliver+ack/resume/worker B/verify/accept，共约 20 条 ACC CLI 步骤（见脚本 demo_v07.py） |
| 失败后人工介入次数 | 0（全程由演示脚本与 Agent 记录驱动；未计入运行演示命令本身） |
| 交接追问次数 | 0 |
| 失效识别来源/延迟 | process_probe；0.0 s |
| 失效→交接包生成 | 1.0 s |
| 失效→B 接手 Attempt 开始 | 2.0 s |
| 交接包生成→投递 | 1.0 s |
| 失效→最终验收 | 6.0 s |
| 重复劳动 | 0（工作日志见下；slugify 仅实现一次） |
| 最终结果 | accepted；已核验产物：ART-3, ART-4 |
| 人工对照样本 | 未采集真人对照样本；本演示只记录自动化流程的人工介入=0（不含运行本演示命令本身） |

## 交接包关键字段（由 ACC 保存，不靠用户复制上下文）

- next_action：在保留已有 slugify 的前提下补全 word_count，然后运行 verify_text_tools.py
- constraints：['只使用 Python 标准库；不安装第三方依赖', '只修改 text_tools.py，不改变验收脚本 verify_text_tools.py']
- decisions：['slugify 采用小写化 + 非字母数字转空格 + 连字符连接']
- do_not_redo：['不要重写或删除 text_tools.py 中已有的 slugify 实现']
- facts 数量：2（含接管前工作区 snapshot 与 A 登记的 file 产物，均为 registered 而非自动宣称 verified）

## 工作日志（去重证据）

```text
A: implemented slugify in text_tools.py
B: checked existing slugify (not rewritten)
B: appended word_count in text_tools.py
```

## 最终 text_tools.py

```python
"""ACC v0.7 continuity demo: tiny text tools (deterministic, stdlib only)."""


def slugify(text):
    """Lowercase ASCII-ish slug: non-alnum -> space, collapse to hyphen."""
    out = []
    for ch in str(text).lower():
        out.append(ch if ch.isalnum() else " ")
    return "-".join("".join(out).split())
def word_count(text):
    """Count whitespace-separated words."""
    return len(str(text).split())
```

## 诚实边界

- 这不是原生商业 Agent Session 控制：Claude Code/Codex/WorkBuddy 等未在本次演示中被声明为 supported；真实 native probe 见 docs/ADAPTER_MATRIX.md。
- 演示脚本直接 kill 了 worker A 子进程；没有测试“Agent 自报额度耗尽/Session 被回收”等真实商业客户端行为。
- 人工交接对照样本尚未采集真人计时数据；不能据此声称比人工快多少倍。

## 复现

```bash
python prototype/demo_v07.py --root <新的空目录> --report <报告.md>
```
