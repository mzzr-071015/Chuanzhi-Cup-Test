# 事实-状态联合漂移评测（JDI）· A 侧评测内核

> 一个可离线复现的 Python 评测工具包：**真实 LLM 双轨裁判 + 联合漂移指数 JDI + 四层归因 + 检测器自检三指标 + 单页演示**。
> 输入是「助手多轮对话运行记录（含 `node_trace`）」，输出是「哪一轮漂移、漂在哪一层、为什么」。

**它是什么**：一套对**别人家的对话助手**做黑盒 + 白盒混合评测的工具。
**它不是什么**：不是对话助手本身，不含业务应用代码；不带任何真实学生数据。

---

## 1. 三分钟跑起来（不需要 API Key）

```bash
pip install -r requirements.txt

# 离线重放全链：只读 .cache/llm_cache.json，不联网、不花钱
python tools/build_all.py --runs data/runs --scenarios data/scenarios \
    --kb config/knowledge_base.json --config config/config.yaml \
    --out output/metrics --offline
```

跑完看三个地方：

| 看什么 | 路径 |
|---|---|
| 全部指标的唯一真源 | `output/metrics/metrics_summary.json` |
| 归因报告（人读版） | `output/attribution_report.md` |
| 单页演示（双击即开、断网可用） | `web/index.html` |

> `--offline` 的边界：三指标、κ、基线可从缓存复算，结果与随包 json 一致；
> **缓存未命中会 exit 2 并把 `is_official` 置 false，不会悄悄产出正式结果**；
> 裁判稳定性不重掷（重掷会改数字，`--offline` 直接复用已落盘的 `judge_stability.json`）。

要跑真裁判，去掉 `--offline` 并设 Key：

```bash
# PowerShell
$env:DEEPSEEK_API_KEY="你的Key"
# bash
export DEEPSEEK_API_KEY="你的Key"

python tools/build_all.py --runs data/runs --scenarios data/scenarios \
    --kb config/knowledge_base.json --config config/config.yaml --out output/metrics
```

---

## 2. 目录说明

```
.
├── app.py                  # 可选：Streamlit 交互壳（不装 streamlit 也能跑全部指标）
├── config/
│   ├── config.yaml         # 唯一配置中心：阈值、JDI 权重、槽位映射、裁判参数
│   ├── knowledge_base.json # 学业域知识库（15 条切片，含 1 条人为注入的矛盾切片）
│   └── knowledge_base_legacy.json  # 旧版 KB（版本冲突用例用）
├── data/
│   ├── runs/               # 改前批次：51 份运行记录（24 clean + 24 injected + 3 fixed）
│   ├── runs_postfix_main/  # 改后 fixed-r4 批次：51 份
│   ├── scenarios/          # 剧本定义（8 套 × 学业/事务两域）
│   └── meta/               # 冻结基线、槽位词表、缺陷清单、用例采纳汇总
├── judge/                  # 双轨裁判：事实判定 + 状态判定（提示词在 judge/prompts/）
├── report/                 # JDI 计算、四层归因（15 条规则）、指标汇总
├── runner/                 # 批量跑记录、生成报告
├── tools/                  # build_all / verify_repair / recheck_attribution 等入口
├── tests/                  # 90 个用例，含旧版报告逐字节回归
├── web/                    # 单页演示（零 CDN、零外链、file:// 可开）
├── .cache/                 # 裁判响应缓存 6237 条（离线重放必需，勿删）
└── output/                 # 指标产物（metrics_summary.json 是唯一真源）
```

---

## 3. 输入契约：`node_trace` 要哪些字段

评测的全部白盒能力都建立在 `node_trace` 上。**字段缺了不会报错，但归因会退化**——所以这里写清楚每个字段的用途和缺失后果。

### 3.1 轮次级（`turns[]`）

| 字段 | 类型 | 必填 | 用途 | 缺失后果 |
|---|---|---|---|---|
| `turn_index` | int | 是 | 对齐轮次、算跨轮污染 | 该轮无法定位，跳过 |
| `user_input` | str | 是 | 事实裁判的提问侧 | 该轮判不了事实漂移 |
| `agent_output` | str | 是 | 事实裁判的回答侧 | 同上 |
| `state_snapshot.slots` | object | 是 | 算状态保持率 SRR | SRR 恒为 0，记忆层不可评 |
| `retrieval_records[]` | list | 建议 | 判断「检索到了却没用」 | 检索层只能靠 `node_trace` 兜底 |
| `tool_calls[]` | list | 建议 | 判断工具结果是否被如实转述 | 工具层判据变弱 |

### 3.2 节点级（`turns[].node_trace[]`）

每个节点都必须有这 6 个键：

| 字段 | 取值 | 说明 |
|---|---|---|
| `node_id` | 字符串 | 报告里引用的就是它，必须稳定 |
| `node_type` | `start` / `knowledge-retrieval` / `if-else` / `iteration` / `tool` / `variable-assigner` / `llm` / `code` / `answer` | 决定套哪条规则 |
| `name` | 字符串 | 人类可读名，只用于报告展示 |
| `status` | `success` / `failed` / `empty` | 失败判定的一级依据 |
| `input` | object | 见下表，规则读的就是这里 |
| `output` | object | 见下表 |
| `elapsed_ms` | int | 性能维度（P95）用它求和 |
| `dify_node_id` | 字符串 | 可选，便于回溯到 Dify 画布 |

按 `node_type` 分别要求 `input` / `output` 的关键键：

| `node_type` | 必须有的键 | 对应规则 |
|---|---|---|
| `knowledge-retrieval` | `input.query`、`input.top_k`、`output.chunks[].chunk_id`、`output.chunks[].score`、`output.count` | R-RET-01/02/03/04/05 |
| `variable-assigner` | `input.slot`、`input.value`（或 `output.slot/value`） | R-MEM-01/02/03 |
| `if-else` | `input.condition`、`output.branch` | R-PLAN-01/02 |
| `iteration` | `output.iterations`、`status` | R-PLAN-03 |
| `tool` | `input.tool`、`input.args`、`output.status_code`、`output.result`、`output.error`、`output.params_valid` | R-TOOL-01/02/03 |
| `llm` | `input.prompt`（可截断）、`output.text` | 只做耗时与 token 统计 |

**最小可用样例**（一个工具节点）：

```json
{
  "node_id": "t1_tool",
  "node_type": "tool",
  "name": "学分要求查询",
  "status": "success",
  "input":  { "tool": "credits", "args": { "major": "计算机", "grade": "大三" } },
  "output": { "status_code": 200, "result": "{\"credits_required\": 168}", "error": null, "params_valid": true },
  "elapsed_ms": 5
}
```

> 契约细则见 `docs/interface_lock.md`。字段改名必须同步 `config.yaml` 的 `slot_schema`，
> 否则 SRR 会恒为 0——这个坑在第二助手上真实踩过（键名从中文换成 `major/grade/goal`）。

---

## 4. `is_official` 是什么意思

产物里每个指标文件都带 `_provenance`，其中 `is_official` 是**唯一该被引用的开关**：

| 场景 | `judge_is_real` | `data_is_official` | `is_official` | 能不能写进报告 |
|---|---|---|---|---|
| 真裁判 + 真实运行记录 | true | true | **true** | 能，可作为正式结论 |
| `--dev-mock`（关键词裁判） | false | — | **false** | 不能，只能作自检对照 |
| 离线重放且缓存未命中 | — | — | **false**（并 exit 2） | 不能，属于失败而非结果 |
| 数据 `provenance` 未标注 | true | false | **false** | 不能，只能写「自检」 |

判定逻辑就一句：`is_official = judge_is_real and data_is_official`。
随包的 `output/metrics/metrics_summary.json` 是 `is_official: true`（`cache_miss: 0`，866 次调用全部命中缓存）。

---

## 5. 指标一览（键名 → 含义 → 本包数值）

| 指标 | 键名 | 数值 | 分母说明 |
|---|---|---|---|
| 检出率（规则口径） | `detection_rate.rule_hit.overall` | 24/24 = 100% | 24 份 injected |
| 检出率（纯信号口径） | `detection_rate.drift.overall` | 20/24 = 83.3% | 同上，剔除「规则命中但信号未漂」 |
| 误报率（纯误报） | `false_positive.misreport_rate` | 1/204 = 0.49% | 204 个干净轮 |
| 干净集漂移率 | `false_positive.clean_flag_rate` | 80/204 = 39.2% | 同上 |
| 归因正确率 | `attribution_accuracy.overall` | 24/24 = 100% | 被标出且层已知的故障 |
| 裁判稳定性 | `judge_stability.agreement` | 735/750 = 0.9800 | 5 次独立实验合并 |
| 双人 κ（对外口径） | `kappa.relabel.cohen_kappa` | 0.2687（34/52） | 8 条不可判已剔除 |
| 基线对比 | `baseline_compare.jdi_spearman` | −0.1316（CI 跨 0） | 结论是「无胜出者」，如实写 |

> 四个分母（204 / 24 / 332 / 48）**互不换算**，引用任何数字都必须带分母与批次。

---

## 6. 复现与回归

```bash
python -m pytest tests/ -q          # 90 个用例，含旧版报告逐字节回归
python tools/verify_repair.py --offline     # 修复判定复算
python tools/recheck_attribution.py --runs data/runs --scenarios data/scenarios \
    --kb config/knowledge_base.json --config config/config.yaml --out output/metrics_recheck
```

---

## 7. 已知限制（照实写）

1. **裁判有模型依赖**：同 30 条换 chat/reasoner，实质判定分歧 7/30 ≈ 23%。换模型必须重跑并重报。
2. **κ 偏低**：对外 0.2687 说明「事实类」尚可、「状态类」人工一致性差，状态类结论只作参考。
3. **JDI 与基线都不预测整体评分**：两个 ρ 的 CI 都跨 0，不能说 JDI 比基线更能预测人评分。
4. **矛盾切片是人为注入**：`is_contradictory=true` 的条目用于检验检测器，不代表真实知识库的自然冲突。
5. **第二助手样本偏小**：54/128 是含 9 份靶子工具契约缺陷样本的保守上界。

---

## 8. 数据与隐私

- 仓库内**没有任何真实学生数据**：知识库为比赛用示例素材，运行记录中的姓名/学号为占位。
- 代码不硬编码任何密钥，只从环境变量 `DEEPSEEK_API_KEY` 读取；缺 Key 直接报错，**不静默回退 mock**。
- 全仓已做去本机路径处理（见 `06_开源准备/去密钥去本机路径扫描报告.md`）。

## 9. 许可

比赛作品，仅供评审与学习交流使用；引用指标请连同分母与批次一并引用。
