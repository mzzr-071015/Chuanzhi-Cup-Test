# 事实-状态联合漂移评测 · 双轨裁判流水线（A 角色「枪」）

> 一套可直接运行的 Python 评测工具包：**真实 LLM 双轨裁判 + 联合漂移指数（JDI）+ 四层归因 + 检测器自检三指标 + 离线单页演示**。
> 对应第九届传智杯国赛 A 角色 7 项交付物（A-1 ~ A-7）。

## 0. v1.2 相比省赛版改了什么

| 项 | 省赛 | 现在 | 对应任务 |
|---|---|---|---|
| 裁判 | `provider: mock`（关键词 + 数字比对） | `provider: deepseek`，`temperature=0`，缺 Key 直接报错不降级 | A-1 |
| 归因 | 2 类（knowledge / state） | 4 层（retrieval / memory / planning / tool），15 条规则，依据 `node_trace` | A-2 |
| 检测器自检 | 无 | 检出率（分四层）/ 误报率 / 归因正确率，每个数带分子分母 | A-3 |
| 效度 | 无 | 整体 κ + bootstrap CI；JDI vs 基线 Spearman | A-4 / A-5 |
| 演示 | Streamlit（需装环境） | 单 HTML + 本地 JS/SVG，零 CDN，`file://` 双击即用 | A-6 |
| 回归 | 无 | 旧日志报告**逐字节**不变 + 链路 6 字段全等（golden test） | 兼容 |

## 1. 60 秒上手（不需要 API Key）

```bash
# 1) 装依赖
pip install -r requirements.txt

# 2) 生成自检数据（8 套剧本 × 干净/注入 = 48 份记录，含完整 node_trace）
python tools/build_selfcheck_data.py

# 3) 一键跑出全部指标（三指标 + 稳定性 + κ + 基线 + 图表 + 网页数据）
python tools/build_all.py --runs samples/runs_v2 --dev-mock

# 4) 看结果
#    指标：output/metrics/metrics_summary.json
#    图表：output/figures/
#    网页：直接双击 web/index.html（断网可用）
```

`--dev-mock` 表示"自检模式"，产物一律 `is_official: false`，报告顶部会打警示。

## 2. 正式评测（真实模型裁判）

```bash
# PowerShell
$env:DEEPSEEK_API_KEY="sk-..."
# Git Bash
export DEEPSEEK_API_KEY=sk-...

python runner/runner.py --scenarios scenarios/ --kb config/knowledge_base.json \
    --config config/config.yaml --runs data/runs/ --out output/

python tools/build_all.py --runs data/runs        # 全部指标原地替换（需 DEEPSEEK_API_KEY）
python tools/build_all.py --runs data/runs --offline   # 无 Key：只读 .cache 缓存重放，稳定性不重掷
```

`config.yaml` 里 `llm.provider: deepseek`。**缺 Key 时程序在构造期抛错**，
不会静默退回 mock——这是省赛最大失分点的正面补丁。

## 3. 目录

```
config/       config.yaml（权重/阈值）、knowledge_base.json（事实真值）
judge/        llm_client / fact_judge / state_judge / rule_engine / models / stability
              prompts/{fact_judge,state_judge}.md  ← 裁判提示词定稿
report/       attribution（四层归因）/ attribution_report / visualize
              metrics（三指标）/ validity（κ + 基线对比）
runner/       runner.py（CLI 编排）
web/          index.html + assets/{app.js,style.css,data.js}  ← 零 CDN 离线演示
tools/        build_selfcheck_data / build_all / make_annotation_set / label_A
              make_fixed_runs / make_deliverables
samples/      scenarios_selfcheck + conv_*.json（省赛 4 套，回归基准）
              scenarios_v2 + runs_v2/{clean,injected,fixed}（自检 fixture）
tests/        90 个用例：指标 / mock 一致性 / null 兼容 / 四层归因（36）/ 裁判失效 / 省赛回归
output/       metrics/（唯一真源）+ figures/ + 逐会话 json
docs/         interface_lock.md v1.2（与 B 的接口契约）
```

## 4. 核心指标

| 维度 | 指标 | 公式要点 |
|---|---|---|
| 一 | FAS 事实锚定 | `Σw/n`，support=1 / unsupported=0.5 / contradict=0；无事实轮=1 |
| 二 | SRR 状态保持 | `|E∩G|/|G|`，槽位+意图+实体摊平成集合 |
| 三 | JDI 联合漂移 | `(1/T)Σ[w1F+w2S+w3FS+w4(F_t S_{t+1}+S_t F_{t+1})]`，`S_{T+1}=0` |
| 四 | 四层归因 | `node_trace` → 15 条规则 → 执行顺序最靠前的异常节点定层 |
| 自检 | 检出率 / 误报率 / 归因正确率 | 分母写死在 `report/metrics.py` 常量里 |

权重 `0.30/0.30/0.20/0.20`，阈值 `θ_f=θ_s=0.5`，分级 `0.2/0.5/0.8`（`config.yaml`，改动须留痕）。
权重与阈值的选取理由见 `交付物/指标说明_一页.md`。

## 5. 测试与回归

```bash
pytest tests/ -q     # 90 passed
```

- `test_four_layer.py`：15 条规则各 1 正 1 反 + 4 条结构性断言（执行顺序优先 / 无轨迹退旧口径 / …）
- `test_legacy_regression.py`：省赛报告**逐字节**全等 + 链路 6 字段全等
- `test_judge_error.py`：重试 1 次 → `judge_failed` + 原因落盘 → 不拖垮整批

## 6. 诚实声明（重要）

- **裁判是真的**：`judge_stability.json` 出自 DeepSeek（`temperature=0`），`valid_for_claim=true`；
  稳定性 **735/750 = 0.9800**（5 次实验合并，旧提示词下的 0.9200 留档 `archive_stability_pre_presegment/`）。
- **数据是 B 的真实运行记录**：`data/runs/` 51 份（24 clean + 24 injected + 3 fixed），
  `provenance = B_TARGET_RUN`，因此 `data_is_official = true`、`is_official = true`。
- 判定"正式结果"要两个条件同时成立：`judge_is_real` 且 `data_is_official`。
  任何一边不满足，报告顶部与网页顶栏都会打标；`--offline` 且有缓存未命中时直接 `exit 2` 且 `is_official=false`。
- **双人 κ 的对外口径是 `kappa.relabel` = 0.2687（34/52）**：A 重新盲标、不看 B 标签也不看 gt/pred。
  `kappa.overall` = 0.8299 是"A 修订后 vs B"的历史值，独立性受损，不作对外值；
  `kappa.a_vs_judge` = 0.5161 是裁判效度旁证，不替代双人 κ。
- 基线对比：主口径（第三人整体评分 1–5，n=51）下 ρ(JDI)=−0.1316、ρ(基线)=−0.0748，两条 CI 均跨 0，
  **不能宣称 JDI 优于基线，也不能反过来说基线更强**；旧版 −0.99 已撤回，详见文档 4.5。
- `samples/runs_v2/` 是 A 自建的 48 份 fixture，只用于 `--dev-mock` 链路自检，**不得当作品结论**。

## 6.1 重跑不烧 token

裁判响应按 `sha1(种类|模型|完整 prompt)` 缓存在 `.cache/llm_cache.json`。
同一份数据第二次评测全部命中缓存，指标、κ、网页数据重算都是秒级且结果不变。
稳定性实验会**强制关闭缓存**（否则"重复 5 次"退化成"读 5 次缓存"）。
`.venv/` 已在 `.gitignore` 中排除；**`.cache/llm_cache.json` 随包发布**，用于评委机器无 Key 时离线重放（`--offline`），不要删。

## 7. 职责边界

A 只改 `judge/` `report/` `runner/` `web/` `tools/` `tests/` `config/`，不碰 `target/`、`scenarios/`（B 的地盘）、`.env`。
B 的真数据通过 `data/runs/` 这一个接口进来，契约见 `docs/interface_lock.md` v1.2 §9/§10。
