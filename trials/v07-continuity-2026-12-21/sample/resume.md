# 接手入口 · W-1 文本工具 slugify 与 word_count（受控接续演示）

- 状态：blocked；验收人：doubao
- 目标：在 text_tools.py 实现 slugify 与 word_count，不安装第三方依赖
- 验收标准：verify_text_tools.py 全部断言通过；text_tools.py 中 slugify 实现只保留一份且由 B 续接时未重写
- 最近 Attempt：A-1（worker-a / failed / fence=1）
- 最近自述进度（未核实）：done=已实现 slugify 于 text_tools.py（基础用例人工核对）；next=实现 word_count 并运行 verify_text_tools.py
- 交接包：H-1（draft），目标 worker-b / 待接手
- 代码基线：workspace-no-git
- 下一步动作：在保留已有 slugify 的前提下补全 word_count，然后运行 verify_text_tools.py
- 验收命令：python verify_text_tools.py

## 产物（优先级：已核验 → 仅登记）
- [仅登记] `D:\Temp\acc-v07-trial-run\workspace\text_tools.py` — A 部分成果：text_tools.py 仅含 slugify（待 B 补全 word_count）（来源 A-1）
- [仅登记] `snapshot:D:\Temp\acc-v07-trial-run\workspace@nogit` — 非 git 目录：3 个文件 / 764 字节（来源 A-1）

## 不要重复做
- 不要重写或删除 text_tools.py 中已有的 slugify 实现

## 约束
- 只使用 Python 标准库；不安装第三方依赖
- 只修改 text_tools.py，不改变验收脚本 verify_text_tools.py

## 已做决策
- slugify 采用小写化 + 非字母数字转空格 + 连字符连接

## 未知 / 待核实
- verify_text_tools.py 尚未由独立验收人运行

## 建议下一步
1. 只读核对已有 slugify 有效（禁止重写）
2. 在 text_tools.py 追加 word_count

## 上一执行者自述（未经核实）
- 已完成：已实现 slugify 于 text_tools.py（基础用例人工核对）；下一步：实现 word_count 并运行 verify_text_tools.py

## 待办 / 下一步命令
- 交接包 H-1 已生成但尚未投递：接手者开新会话后 acc attempt start → acc handoff deliver → ack。

---
接手者：先按上面“下一步动作 / 验收命令”开工，再 `acc handoff ack`；完成后 `acc attempt complete`。
