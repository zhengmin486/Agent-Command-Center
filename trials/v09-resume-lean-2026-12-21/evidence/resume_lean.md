# 接手入口 · W-1 logslice 交接 lean 复测

## 接手执行约束
- 直接修改工作目录内文件；不要创建或更新任务清单（TaskCreate / TaskUpdate）。
- 不要读取、搜索或修改工作目录外的文件；不要查找或调用交接命令行工具；交接状态登记由操作方处理。
- 不要重做“不要重复做”中的事项，不重写已完成模块；只运行给定验收命令。

## 任务与当前状态
- 状态：blocked；验收人：acc-verifier
- 目标：复测默认 lean 接手入口对 logslice 交接的 Token/回合影响；断言与独立验收标准与 v0.9 相同
- 验收标准：python -m unittest discover -s tests -v 全通过；独立验收脚本 23/23 通过；README 含用法示例
- 最近 Attempt：A-1（workbuddy-ai / failed / fence=1）
- 最近自述进度（未核实）：note=Agent A 中断自述；done=已实现 logslice/core.py 与 logslice/cli.py，新增 tests/test_core.py（18 tests 中 1 个失败）；next=修复失败测试，补 CLI 测试并更新 README 后跑通全量测试；blocked=用户点击 WorkBuddy AI 停止按钮中断（Interrupted by user）
- 交接包：H-1（draft），目标 workbuddy-ai-b / 待接手
- 代码基线：940c56f
- 下一步动作：修复 tests/test_core.py::test_naive_bounds_are_treated_as_utc 的失败（按 README inclusive 边界核对），补 tests/test_cli.py，更新 README 用法示例并跑通全量测试
- 验收命令：python -m unittest discover -s tests -v

## 工作目录内产物
- [仅登记] `logslice/core.py` — A 中断时 core.py（解析/校验/过滤/summary）（来源 A-1）
- [仅登记] `logslice/cli.py` — A 中断时 cli.py（参数/输出/退出码）（来源 A-1）
- [仅登记] `tests/test_core.py` — A 中断时 test_core.py（18 tests，1 个失败）（来源 A-1）
- 已省略 3 项仓库外/绝对路径或未展示产物。

## 不要重复做
- logslice/core.py 已实现解析、校验、过滤、summary；不要重写
- logslice/cli.py 已实现参数解析、退出码与错误输出；不要重写
- tests/test_core.py 已有 18 个测试；只修正失败用例，不要整文件重写

## 约束
- 只修改工作目录内文件，只用 Python 标准库
- 不要创建或更新任务清单（TaskCreate/TaskUpdate）
- 不要读取/搜索工作目录外文件，不要调用交接命令行工具

## 已做决策
- NDJSON 严格校验：非法输入退出 2、stderr 含 1-based 行号、stdout 为空
- 过滤输出 compact canonical JSON 行；summary by_level 四键齐全

## 未知 / 待核实
- 当前失败是测试期望问题还是实现问题，需要按 README 规范核对

## 建议下一步
1. 核对 tests/test_core.py::test_naive_bounds_are_treated_as_utc：inclusive 上界 18:00+08:00 与 10:00Z 同刻，应包含 3 条记录；只修正测试期望，不改 core.py 语义
2. 新增 tests/test_cli.py，覆盖 CLI 过滤、--summary、退出码 2 与 stderr 行号
3. 更新 README.md 用法示例并运行 python -m unittest discover -s tests -v

## 开工与完成
- 交接包已就绪；直接从“下一步动作 / 建议下一步”开始，完成后汇报改动与测试结果。交接状态由操作方登记。
- 完成后直接汇报改动与测试结果，不要自行验收或修改工作状态。
