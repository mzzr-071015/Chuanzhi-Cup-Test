# 旧基线口径归档（turn-label human score）

- 文件：`baseline_compare_turnratio.json`
- 口径：人工分 = 0.5×mean(FAS_ref)+0.5×mean(SRR_ref)，与「出错轮数占比」共享逐轮标签
- 为何归档：构念重叠，ρ(基线)=−0.9866 是构造产物；2026-12-07 起主口径改为第三人整体评分（1–5）
- 复现旧值：`python -m report.validity --labels-a ../02_交付物/标注_A.csv --labels-b ../02_交付物/标注_B.csv --runs data/runs --scenarios data/scenarios --out output/metrics`
- 现行口径见 `output/metrics/baseline_compare.json`
