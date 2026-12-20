# 交接包 H-1 · W-1 文本工具 slugify 与 word_count（受控接续演示）

- 交接：worker-a / A-1（受控执行器 A 开始实现 slugify） → worker-b（新 Attempt，fence 2）
- 工作项目标：在 text_tools.py 实现 slugify 与 word_count，不安装第三方依赖
- 验收标准：verify_text_tools.py 全部断言通过；text_tools.py 中 slugify 实现只保留一份且由 B 续接时未重写
- 交接包状态：verified
- 代码基线（entry_commit）：workspace-no-git
- 下一步动作（next_action）：在保留已有 slugify 的前提下补全 word_count，然后运行 verify_text_tools.py
- 验收命令（verify_cmd）：python verify_text_tools.py

## 已登记产物（登记 ≠ 已核验；已核验也仅代表该核验人当时的判断）
- [仅登记] [file] `D:\Temp\acc-v07-trial-run\workspace\text_tools.py` — A 部分成果：text_tools.py 仅含 slugify（待 B 补全 word_count）（来源 A-1）
- [仅登记] [snapshot] `snapshot:D:\Temp\acc-v07-trial-run\workspace@nogit` — 非 git 目录：3 个文件 / 764 字节（来源 A-1）

## 上一执行者自述（未经核实）
- 已完成：已实现 slugify 于 text_tools.py（基础用例人工核对）；下一步：实现 word_count 并运行 verify_text_tools.py

## ACC 推断
- 上一尝试 A-1 由 worker-a 执行，因 受控执行器 A 开始实现 slugify 失效；工作项当前状态为 blocked。
- 未观察到该工作项的 attempt.completed 事件，因此按 ACC 规则推断：验收标准尚未全部满足。

## 未知 / 待核实
- verify_text_tools.py 尚未由独立验收人运行

## 建议下一步
1. 只读核对已有 slugify 有效（禁止重写）
2. 在 text_tools.py 追加 word_count

## 不要重复做
- 不要重写或删除 text_tools.py 中已有的 slugify 实现

## 约束
- 只使用 Python 标准库；不安装第三方依赖
- 只修改 text_tools.py，不改变验收脚本 verify_text_tools.py

## 已做决策
- slugify 采用小写化 + 非字母数字转空格 + 连字符连接

---
接手者：先运行 `acc resume --work <W>` 拿到精简入口，再 `acc handoff ack`；完成后 `acc attempt complete`，验收由 `acc work accept/reject` 完成。
