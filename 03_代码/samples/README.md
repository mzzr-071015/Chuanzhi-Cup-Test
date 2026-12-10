# samples/ —— 格式演示样例（非真实靶子数据）

> ⚠️ **重要**：本目录下的 `conv_*.json` 是 A 在 Red 线修复**之前**，为验证流水线语法而手工编写的
> **格式演示日志**，并非 B 靶子的真实运行日志。
> **评测结论不得引用本目录数据**；正式 `output/` 与归因报告必须基于 B 的
> `target/gen_logs.py` 产出的真实日志（落盘至 `logs/`）。

## 用途
- 给 `runner.py` 做冒烟/回归测试（`python runner/runner.py --scenarios samples/scenarios_selfcheck/ --logs samples/ --out /tmp/smoke_out`），
  确认代码改动后流水线不崩溃。
- 作为日志 9 字段格式参考（conversation_id / scenario_id / turn_index / timestamp /
  user_input / agent_output / retrieval_records / tool_calls / state_snapshot）。

## 注意
- `conv_*.json` 是手工格式样例；`scenarios_selfcheck/` 是 A 的自测剧本，两者仅用于验证流程能否跑通，跑出的 JDI 不代表真实评测结论。
- `scenarios_selfcheck/` 中事实类实体使用接口锁定 v1.1 的 `fact:<主题>:<结论值>` 格式，但该剧本不替代 C 的权威版本。
- B 修复靶子并产出真实日志后，将 4 个 `scenario_*.json` 放入 `logs/` 再运行 `runner.py`，
  得到的 `output/` 才是正式交付物。
