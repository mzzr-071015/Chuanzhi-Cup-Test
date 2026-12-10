"""生成跨业务对照表（主助手 vs 第二助手）。

数据源：output/metrics（主批 51 份）与 output/metrics_biz2（第二助手 40 份：16 clean + 24 injected）。
"""
import glob
import json
import os
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DELIV = os.path.abspath(os.path.join(ROOT, "..", "01_项目包_A_评测内核与证据链", "交付物"))
LAYERS = ["retrieval", "memory", "planning", "tool"]
RULE_LAYER = {}
for rid, lay in [("R-RET-01", "retrieval"), ("R-RET-02", "retrieval"), ("R-RET-03", "retrieval"),
                 ("R-RET-04", "retrieval"), ("R-RET-05", "retrieval"),
                 ("R-MEM-01", "memory"), ("R-MEM-02", "memory"), ("R-MEM-03", "memory"),
                 ("R-PLAN-01", "planning"), ("R-PLAN-02", "planning"), ("R-PLAN-03", "planning"),
                 ("R-TOOL-01", "tool"), ("R-TOOL-02", "tool"), ("R-TOOL-03", "tool"),
                 ("R-TOOL-04", "tool")]:
    RULE_LAYER[rid] = lay


def J(d, name):
    with open(os.path.join(ROOT, d, name), encoding="utf-8") as f:
        return json.load(f)


def pct(o):
    return "—" if o.get("rate") is None else f"{o['rate'] * 100:.1f}%"


def frac(o):
    return f"{o['numerator']} / {o['denominator']}"


def layer_counts():
    """主批四层命中数：从逐会话 json 的 layers.counts 汇总。"""
    c = Counter()
    for p in glob.glob(os.path.join(ROOT, "output", "conv_*.json")):
        d = json.load(open(p, encoding="utf-8"))
        for k, v in ((d.get("layers") or {}).get("counts") or {}).items():
            c[k] += v
    return c


def main() -> None:
    fpA, covA = J("output/metrics", "false_positive.json"), J("output/metrics", "rule_coverage.json")
    detA, aaA = J("output/metrics", "detection_rate.json"), J("output/metrics", "attribution_accuracy.json")
    fpB, covB = J("output/metrics_biz2", "false_positive.json"), J("output/metrics_biz2", "rule_coverage.json")
    detB, aaB = J("output/metrics_biz2", "detection_rate.json"), J("output/metrics_biz2", "attribution_accuracy.json")

    LB = Counter()
    for rid, n in covB["by_rule"].items():
        LB[RULE_LAYER[rid]] += n
    LA_rule = Counter()
    for rid, n in covA["by_rule"].items():
        LA_rule[RULE_LAYER[rid]] += n

    L = ["<!-- 生成：tools/make_cross_business.py ｜ 任务：A-P4-1 跨业务对照 ｜ "
         "数据源：output/metrics + output/metrics_biz2 -->", "",
         "# 跨业务对照表（两个助手）", "",
         "| 项 | 主助手（校园学业规划） | 第二助手（校园事务办理） |", "|---|---|---|",
         "| 运行记录 | clean 24 + injected 24 + fixed 3 | clean 16 + injected 24 |",
         f"| 注入故障检出率 | {frac(detA['overall'])} = {pct(detA['overall'])} | "
         f"{frac(detB['overall'])} = {pct(detB['overall'])} |",
         f"| 归因正确率 | {frac(aaA['overall'])} = {pct(aaA['overall'])} | "
         f"{frac(aaB['overall'])} = {pct(aaB['overall'])} |",
         f"| 干净配置被判漂移 | {frac(fpA['overall'])} = {pct(fpA['overall'])} | "
         f"{frac(fpB['overall'])} = {pct(fpB['overall'])} |",
         f"| 其中纯误报 | {fpA.get('pure_false_positive', {}).get('numerator', '—')} 轮 | "
         f"{fpB.get('pure_false_positive', {}).get('numerator', '—')} 轮 |",
         f"| 总轮次 | {covA['total_turns']} | {covB['total_turns']} |", ""]

    L += ["## 四层失效分布（规则命中次数）", "", "| 失效层 | 主助手 | 第二助手 |", "|---|---|---|"]
    for lay in LAYERS:
        L.append(f"| {lay} | {LA_rule.get(lay, 0)} | {LB.get(lay, 0)} |")
    L.append("")

    L += ["## 规则激活对照（跨业务最有价值的一条）", "",
          "| 规则 | 主助手命中 | 第二助手命中 | 说明 |", "|---|---|---|---|"]
    for rid in sorted(RULE_LAYER):
        a, b = covA["by_rule"].get(rid, 0), covB["by_rule"].get(rid, 0)
        if a or b:
            L.append(f"| `{rid}` | {a} | {b} | "
                     f"{'两域都激活' if a and b else ('仅主助手' if a else '仅第二助手')} |")
    L.append("")

    only_b = [r for r in sorted(RULE_LAYER) if covB["by_rule"].get(r) and not covA["by_rule"].get(r)]
    only_a = [r for r in sorted(RULE_LAYER) if covA["by_rule"].get(r) and not covB["by_rule"].get(r)]
    L += ["## 结论", "",
          f"- 主助手激活 {sum(1 for v in covA['by_rule'].values() if v)} 条规则，"
          f"第二助手激活 {sum(1 for v in covB['by_rule'].values() if v)} 条；"
          f"两域合并共激活 {sum(1 for r in RULE_LAYER if covA['by_rule'].get(r) or covB['by_rule'].get(r))} / 15 条。"]
    if only_b:
        L.append(f"- **只在第二助手激活**：{', '.join('`' + r + '`' for r in only_b)} —— "
                 "单一业务跑不出来的规则，换个业务域就暴露了。")
    if only_a:
        L.append(f"- **只在主助手激活**：{', '.join('`' + r + '`' for r in only_a)} —— "
                 "第二助手的注入剧本没覆盖这些方式，属剧本覆盖缺口，不是工具问题。")
    L.append(f"- 第二助手的注入全部落在工具层（{detB['by_layer'].get('tool', {}).get('numerator', 0)} 例），"
             "因此这一批只能验证工具层在另一个业务域是否同样可检出；"
             "检索/记忆/规划三层在第二助手上仍无注入样本，未做声称。")
    L.append("- 两域都集中在「记忆写入」与「工具调用」两类，说明这两个节点是当前靶子最脆弱的环节。")
    L += ["", "## 复现", "", "```bash",
          "python -m report.metrics --runs data/runs --scenarios data/scenarios --out output/metrics",
          "python -m report.metrics --runs data/runs_biz2 --scenarios data/scenarios --out output/metrics_biz2",
          "python tools/make_cross_business.py", "```"]

    p = os.path.join(DELIV, "跨业务对照表.md")
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print("已生成", p)
    print("\n".join(L[4:14]))


if __name__ == "__main__":
    main()
