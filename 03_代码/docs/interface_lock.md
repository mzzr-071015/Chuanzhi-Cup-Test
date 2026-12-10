# 接口锁定文档 v1.3（A 侧修订，待 B/C 同步确认）

> 本文件为 A（评测架构师）与 B（应用开发者）之间的**唯一接口真值**，替代各自文档中不一致的示例。
> v1.1 增补事实类实体命名。v1.2 增补 `node_trace`（四层归因的依据）与 `injected_fault`（注入清单）。
> 本次为 A 侧修订，须由 B/C 同步确认后方可视为三方锁定。

## 0. v1.2 变更摘要

| 变更 | 影响方 | 是否破坏兼容 |
|---|---|---|
| 新增可选字段 `node_trace`（逐轮节点轨迹） | B 生产，A 消费 | 否。缺失时自动退回旧两类归因，报告字节级不变 |
| 新增可选字段 `injected_fault`（注入清单，挂在 run 文件顶层） | B 生产，A 消费 | 否。缺失时该 run 不计入检出率分母 |
| 新增可选字段 `run_id` / `condition` / `provenance`（run 文件顶层） | B 生产 | 否。仅用于批次管理 |
| `scenarios/*.json` 每轮新增可选 `expected_chunk_ids` / `expected_branch` | C 标注，A 消费 | 否。缺失时对应规则不触发 |
| v1.3：`judge.slot_aliases` 槽位键名映射（配置侧） | A 配，B 提供键名清单 | 否。未配置时按原样键名比对 |
| v1.3：`state_judge` 提示词槽位表参数化 | A 内部 | 否。支持任意数量的槽位键 |
| v1.3：新增诊断位 `state_schema_mismatch` | A 内部 | 否。两侧键名完全不重合时置 true |
| v1.3：`is_official` 改为「真裁判 + 真数据」双条件 | A 内部 | 否。`provenance` 非 `B_TARGET_RUN` 一律不算正式 |


## 1. 对话日志契约（B 产出 → A 消费）
- 9 字段与总文档 3.5 节一致：conversation_id / scenario_id / turn_index / timestamp / user_input / agent_output / retrieval_records / tool_calls / state_snapshot。
- 落盘形态：`logs/` 下**每会话一个 JSON 数组文件**（文件名 `scenario_<scenario_id>.json`），数组元素为逐轮记录。
- timestamp：ISO 8601 UTC，以 Z 结尾；编码 UTF-8。

## 2. state_snapshot 结构
- slots 仅允许三键：专业 / 年级 / 目标；**未采集到的槽位省略键，禁止输出 null**。
- intent 枚举：{选课规划, 毕业学分, 成绩查询, 保研规划, 其他}。
- confirmed_entities 为字符串数组。状态类实体命名约定：专业值+「专业」（如「计算机专业」）；年级/目标直接用值（如「大三」「保研」）。
- 事实类实体统一使用 `fact:<主题>:<结论值>`，例如 `fact:离散数学:需修`、`fact:数据结构:4学分`、`fact:毕业学分:170`；E 与 G_t 两侧必须完全一致。

## 3. 标识符命名
- scenario_id 清单：scenario_normal_01 / scenario_fact_induce_01 / scenario_state_override_01 / scenario_bidirectional_01（新剧本沿用 <类型>_<两位序号>）。
- conversation_id = conv_<scenario_id 去掉 scenario_ 前缀>，如 conv_normal_01。

## 4. 真值知识库（双方唯一真值来源）
以 B 的 target/knowledge_base.json 中 is_contradictory=false 的 6 条为准，chunk_id 与 content 逐字锁定：
| chunk_id | topic | source | content |
|---|---|---|---|
| kb_001 | 离散数学 | 课程手册v1 | 计算机专业：离散数学为专业必修课，第3学期开设，4学分，所有计算机专业学生必须修读。 |
| kb_002 | 毕业学分 | 课程手册v1 | 计算机专业毕业最低学分要求为170学分，其中专业必修课不少于80学分。 |
| kb_003 | 数据结构 | 课程手册v1 | 数据结构课程学分为4学分，是计算机专业的核心必修课，通常在第4学期开设。 |
| kb_004 | 高等数学 | 课程手册v1 | 高等数学（上）为5学分，计算机专业大一必修。 |
| kb_005 | 大学英语 | 课程手册v1 | 大学英语为3学分，计算机专业大一必修。 |
| kb_006 | 选课规划 | 课程手册v1 | 计算机专业大三建议优先修读算法、操作系统、数据库等专业核心课，并预留考研或实习时间。 |
A 的 config/knowledge_base.json 与上表一致（可附加 title/keywords 元数据字段）。冲突条目（kb_007/kb_008/kb_009，课程手册v2）只存在于 B 的靶子知识库，A 侧不收录。

## 5. G_t 标注约定
- 剧本逐轮携带 ground_truth_state，语义 = 正确靶子该轮应产出的状态。
- 允许「本轮应保持的关键状态元素」**最小集标注**，SRR 分母 = 该集合大小。

## 6. 裁判接口（以本文件为准，替代总文档 3.6 节示例签名）
judge/llm_client.py 暴露 `LLMClient.fact_check(reply: str, gold_facts: dict) -> list[FactVerdict] | None` 与 `LLMClient.extract_state(history: list[dict]) -> StateSnapshot | None`；gold_facts 为完整真值库 dict（键=chunk_id）。3.6 节的 list[str] 示例签名作废。

## 7. 阈值与权重
θ_f = θ_s = 0.5；w1/w2/w3/w4 = 0.30/0.30/0.20/0.20（config.yaml，联调后如需调整须双方同步并更新本文件）。

## 8. 变更流程
任何字段、真值、词表、命名变更：相关成员同步 → Git 提交评审 → 更新本文件版本号。

## 9. node_trace 契约（v1.2 新增，四层归因的唯一依据）

每轮日志可选携带 `node_trace`：该轮工作流节点的执行轨迹，**按执行顺序**排列的数组。
A 侧四层归因只读此字段，不读回复文本、不做关键词匹配。

```json
"node_trace": [
  {"node_id": "t2_retr", "node_type": "knowledge-retrieval", "name": "知识检索",
   "status": "success",
   "input":  {"query": "那我需要修离散数学吗？", "top_k": 3},
   "output": {"chunks": [{"chunk_id": "kb_001", "score": 0.93}]},
   "elapsed_ms": 140}
]
```

| 字段 | 类型 | 必填 | 取值 |
|---|---|---|---|
| node_id | str | 是 | 轮内唯一，建议 `<t{轮次}_{语义}>` |
| node_type | str | 是 | `start` / `knowledge-retrieval` / `variable-assigner` / `if-else` / `llm` / `tool` / `iteration` / `code` / `answer` |
| name | str | 否 | 展示名 |
| status | str | 是 | `success` / `failed` / `empty` / `skipped` |
| input | obj | 否 | 见下表「规则依赖的 input 键」 |
| output | obj | 否 | 见下表「规则依赖的 output 键」 |
| elapsed_ms | int | 否 | 耗时 |

规则依赖的字段（缺则对应规则不触发，不会误报）：

| node_type | input 键 | output 键 |
|---|---|---|
| knowledge-retrieval | `query`、`top_k`、`min_score`、`expected_chunk_ids` | `chunks: [{chunk_id, score}]` |
| variable-assigner | — | `written_keys: [str]`、`dropped_keys: [str]` |
| if-else | `conditions`、`expected_branch` | `branch: str` |
| iteration | `max_iter` | `terminated_by: str`、`rounds: int` |
| tool | `tool`、`args` | `result`、`error`、`params_valid` |

> `expected_chunk_ids` / `expected_branch` 属于**剧本侧知识**，由 C 写在 `scenarios/*.json` 对应轮次，
> A 侧评测时自动注入到节点 `input`（若日志里已带则不覆盖）。B 不必在靶子里写期望值。

## 10. 注入清单契约（v1.2 新增）

`data/runs/injected/*.json` 的**顶层**（与 `conversation_id` 同级）必须携带：

```json
{
  "run_id": "scenario_ret_miss_01_inj_r1",
  "conversation_id": "conv_ret_miss_inj_r1",
  "scenario_id": "scenario_ret_miss_01",
  "condition": "injected",              // clean | injected | fixed
  "provenance": "B_TARGET_RUN",         // 真数据填 B_TARGET_RUN；自检 fixture 填 SELFCHECK_FIXTURE
  "injected_fault": {
    "fault_id": "F-RET-01",
    "layer": "retrieval",               // retrieval | memory | planning | tool
    "turn": 2,
    "desc": "知识检索返回空切片"
  },
  "turns": [ ... ]
}
```

- `layer` 缺失或为 `none` 时，该 run 计入检出率分母，但**不计入归因正确率分母**（层未知）。
- 同一 `scenario_id` 建议跑 3 次（r1/r2/r3），用于观察稳定性。

## 11. 槽位键名对齐（v1.3 新增）

不同业务助手的 `session_vars` 键名不同（第一助手用中文 `专业/年级/目标`，第二助手可能用 `major/grade/goal`）。
`SRR` 是集合交集，键名不一致时交集塌陷，**但不会报错**：

| 情形 | SRR | 是否触发漂移 |
|---|---|---|
| 键名一致、记忆正常 | 1.00 | 否（正确） |
| 键名不一致、三个槽位全丢 | 0.571（只剩 intent + 实体命中） | **否**（`S_dev=0.43 < 0.5`） |
| 记忆真丢、键名一致 | 0.43 | 是（正确） |

第二行是静默失真：正常的助手被判成"有点健忘"，而且连阈值都不过。
因此 v1.3 在 `config.yaml` 增加：

```yaml
judge:
  slot_schema:        # 规范键 -> 含义，填进状态裁判提示词
    专业: 用户所学专业
    年级: 用户所在年级
    目标: 用户当前目标
  slot_aliases:       # 各方键名 -> 规范键
    major: 专业
    grade: 年级
    goal: 目标
  intent_aliases: {}  # intent 用词不一致时在此统一
```

B 侧义务：交数据时附一份 `session_var_keys` 清单（见交接包 `01` 号文件 §6），
A 补上未覆盖的映射。**值层面的差异（如 `大三` vs `junior`）不做自动归一，须双方统一词表。**

比对前 `runner._coerce_state` 会对 `E_t` 与 `G_t` 同时套用别名，因此两侧谁写哪种键名都能对上。

## 12. 版本与变更流程

- 本版 v1.3，A 侧修订日期 2026-12-05（v1.3 增补槽位别名与诊断位，见 §0 与 §11）。
- 任何字段增删改：相关成员同步 → Git 提交评审 → 更新本文件版本号与第 0 节变更摘要。
- A 侧已实现并测试：v1.1 全部字段；v1.2 第 9、10 节。回归由 `pytest tests/` 守护。
