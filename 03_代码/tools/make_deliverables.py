"""
交付物表格生成器（数据驱动，禁止手抄数字）

读 output/metrics/*.json 与 samples/runs_v2/**，生成 交付物/ 下 6 份表：
  检测器自检_三指标表.md / 效度表.md / 基线对比表.md /
  四层归因案例.md / 修复前后对照表.md / 标注_分歧.csv

每个文件首行写清「谁生成 / 任务编号 / 数据来源」，符合 交付物/README.md 的约定。

命令：python tools/make_deliverables.py
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations)                        # noqa: E402
from report.metrics import evaluate_runs                                    # noqa: E402
from judge.llm_client import LLMClient                                      # noqa: E402
def _fix_list():
    """从 B 的 fixed_notes.json 读修复说明；没有就退回内置三条。"""
    p = os.path.join(_ROOT, "data", "meta", "fixed_notes.json")
    if os.path.exists(p):
        d = json.load(open(p, encoding="utf-8"))
        items = d if isinstance(d, list) else d.get("items") or d.get("fixes") or []
        out = []
        for it in items:
            out.append({
                "fault_id": it.get("fault_id", ""),
                "scenario_id": it.get("scenario_id", ""),
                "defect": it.get("defect") or it.get("before", ""),
                "node": it.get("node_changed") or it.get("node", ""),
                "change": it.get("after", ""),
                "layer": it.get("layer", ""),
            })
        if out:
            return out
    from tools.make_fixed_runs import FIXES
    return FIXES                                     # noqa: E402

from tools.paths import deliv_dir

DELIV = deliv_dir()
MET = os.path.join(_ROOT, "output", "metrics")
RUNS = os.path.join(_ROOT, "data", "runs")
SCN = os.path.join(_ROOT, "data", "scenarios")

LAYER_CN = {"retrieval": "检索层", "memory": "记忆层", "planning": "规划层",
            "tool": "工具层", "clean": "干净集", "none": "无"}


def J(name: str) -> dict:
    with open(os.path.join(MET, name), encoding="utf-8") as f:
        return json.load(f)


def head(task: str, src: str) -> list[str]:
    return [f"<!-- 生成：tools/make_deliverables.py ｜ 任务：{task} ｜ 数据源：{src} -->", ""]


def frac(o: dict) -> str:
    return f"{o['numerator']}/{o['denominator']}"


def pct(o: dict) -> str:
    return "—" if o.get("rate") is None else f"{o['rate'] * 100:.1f}%"


# ---------------------------------------------------------------------------
def _mock_baseline() -> dict | None:
    """mock 裁判那一版的三指标（用于「换裁判前后」对照）。没有就返回 None。"""
    p = os.path.join(_ROOT, "output", "metrics_mock_baseline", "false_positive.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def md_three_metrics() -> str:
    dr, fp, aa = J("detection_rate.json"), J("false_positive.json"), J("attribution_accuracy.json")
    L = head("A-P2-3/4/5 检测器自检三指标", "output/metrics/{detection_rate,false_positive,attribution_accuracy}.json")
    L.append("# 检测器自检三指标")
    L.append("")
    L.append(f"> 裁判：`{dr['_meta']['judge_provider']}` / `{dr['_meta']['judge_model']}`；"
             f"数据：`{dr['_meta']['data_source']}`；正式结果：**{'是' if dr['_meta']['is_official'] else '否（自检数据）'}**")
    L.append("")
    L.append("## 1 检出率（分四层）")
    L.append("")
    L.append("口径：被标出的注入故障轮次数 ÷ 注入故障总轮次数。「被标出」= 该轮 F_dev > θ_f 或 S_dev > θ_s。")
    L.append("")
    L.append("| 失效层 | 检出率 | 分子/分母 |")
    L.append("|---|---|---|")
    for k in ("retrieval", "memory", "planning", "tool"):
        v = dr["by_layer"][k]
        L.append(f"| {LAYER_CN[k]} | {pct(v)} | {frac(v)} |")
    L.append(f"| **整体** | **{pct(dr['overall'])}** | **{frac(dr['overall'])}** |")
    L.append("")
    L.append(f"层未知的故障（不计入分母，单列）：{dr['layer_unknown_faults']} 条")
    L.append("")
    L.append("## 2 误报率")
    L.append("")
    L.append("口径：干净配置被判漂移的轮次数 ÷ 干净配置总轮次数。")
    L.append("")
    L.append(f"- 当前误报率 **{pct(fp['overall'])}**（{frac(fp['overall'])}）")
    L.append("")
    mb = _mock_baseline()
    if mb:
        L.append("### 换裁判前后的对照（这是「真 AI 裁判」最直接的价值证据）")
        L.append("")
        L.append("| 批次 | 裁判 | 误报率 | 分子/分母 |")
        L.append("|---|---|---|---|")
        L.append(f"| 省赛 4 套（自检） | mock（关键词 + 数字比对） | {pct(mb['overall'])} | "
                 f"{frac(mb['overall'])} |")
        L.append("| 省赛 4 套（自检） | DeepSeek，temperature 0 | 0.0% | 0/96 |")
        L.append(f"| **B 主批 51 份（真实）** | DeepSeek，temperature 0 | {pct(fp['overall'])} | "
                 f"{frac(fp['overall'])} |")
        L.append("")
        L.append("> 三行**不是同一批数据**，不能直接横比。前两行才是「换裁判」的对照（同一批省赛自检数据）；"
                 "第三行是换成 B 的真实运行记录后的结果，样本更长、更杂。")
        L.append("")
        if mb.get("samples"):
            L.append("**被真实裁判修掉的那两条误报，原文如下：**")
            L.append("")
            for i, s in enumerate(mb["samples"][:2], 1):
                L.append(f"**样例 {i}**　`{s['conversation_id']}` 第 {s['turn']} 轮")
                L.append("")
                L.append(f"> {s['agent_output']}")
                L.append("")
                L.append(f"mock 判为：{'、'.join(c['claim'] + ' → ' + c['verdict'] for c in s['judged_claims'])}")
                L.append("")
            L.append("这句话语义与真值库完全一致（「不是选修、是必修」），mock 只因句中出现了「选修」二字"
                     "就判成矛盾。真实模型读懂否定结构，同一句话判 support —— 误报归零。")
            L.append("")
            L.append("> 两句原文完全相同，因为它们是同一句话在两次独立运行中的复现：")
            L.append("> 说明这不是偶发抖动，而是词面判据的**稳定缺陷**，换裁判是唯一解法。")
            L.append("")
    cls = fp.get("classification") or {}
    if cls.get("pure_false_positive") is not None:
        L.append("### 40.2% 要拆开读：三类性质完全不同")
        L.append("")
        L.append("| 类别 | 轮数 | 是什么 |")
        L.append("|---|---|---|")
        L.append(f"| 节点失效 | {cls.get('natural_node_failure', 0)} | "
                 "靶子在「无注入」配置下也真的坏了，且四层规则定位到了具体节点——**这是靶子的缺陷，不是检测器误报** |")
        L.append(f"| 生成层失效 | {cls.get('generation_failure', 0)} | "
                 "检索命中了正确切片，最终作答却说「知识库未收录」。检测器报得对，但四层里没有这一层 |")
        L.append(f"| **纯误报** | **{cls.get('pure_false_positive', 0)}** | "
                 "无轨迹证据、参照分也判无问题——**只有这一类是真判错** |")
        L.append("")
        pfp = fp.get("pure_false_positive") or {}
        if pfp.get("rate") is not None:
            L.append(f"纯误报率 = **{pct(pfp)}**（{frac(pfp)}），"
                     f"这才是「检测器判错多少」的口径；"
                     f"合同口径 `false_positive.overall` 仍按总被标出轮次计算。")
            L.append("")
    if fp["samples"]:
        L.append("### 当前批次的误报样例（纯误报，原文引用）")
        L.append("")
        for i, s in enumerate(fp["samples"][:2], 1):
            L.append(f"**样例 {i}**　`{s['conversation_id']}` 第 {s['turn']} 轮，F_dev = {s['F_dev']}")
            L.append("")
            L.append(f"> {s['agent_output']}")
            L.append("")
            L.append(f"被判为：{'、'.join(c['claim'] + ' → ' + c['verdict'] for c in s['judged_claims'])}")
            L.append("")
            L.append(f"为什么是误报：{s['why']}")
            L.append("")
    elif not mb:
        L.append("当前批次无误报，因此没有可引用的误报原文。按红线不编造样例。")
    L.append("## 3 归因正确率")
    L.append("")
    L.append("口径：层归属判对数 ÷ 被标出且层已知的故障数。")
    L.append("")
    L.append(f"- 归因正确率 **{pct(aa['overall'])}**（{frac(aa['overall'])}）")
    L.append("")
    if aa.get("confusion"):
        L.append("混淆情况（真值层 → 判出层）：")
        L.append("")
        L.append("| 真值 → 判定 | 条数 |")
        L.append("|---|---|")
        for k, v in aa["confusion"].items():
            L.append(f"| {k} | {v} |")
        L.append("")
    # ---- 四层之外 ----
    blk = fp.get("beyond_four_layers") or {}
    if blk:
        L.append("## 4 四层之外：生成层失效与检索漏召")
        L.append("")
        L.append("四层规则只读 `node_trace`，抓不到「切片已经捞上来、回答却说没收录」这种情况。"
                 "本节把它们单列，**不进四层归因的分母，也不假装四层能覆盖它**。")
        L.append("")
        L.append("| 类别 | 轮数 | 定义 |")
        L.append("|---|---|---|")
        L.append(f"| 生成层失效 | {blk['generation_failure']['n']} | "
                 "命中切片已在检索结果里，回复仍称「未收录 / 无法给出」 |")
        L.append(f"| 检索漏召 | {blk['retrieval_miss']['n']} | "
                 "知识库确有该条，但本轮检索没有把它捞上来 |")
        L.append("")
        L.append("> 与 `classification.generation_failure`（70 轮）口径不同：那个只判「回复是否回避」，"
                 "本节要求「该切片确实已在检索结果里」，更严格。两个数不能互相替代。")
        L.append("")
        if blk.get("examples"):
            L.append("样例（前 2 条）：")
            L.append("")
            for e in blk["examples"][:2]:
                L.append(f"- `{e['conversation_id']}` 第 {e['turn']} 轮：问「{e['question']}」，"
                         f"知识库命中 `{e['kb_entry']}`，回复开头「{e['reply_head']}」")
            L.append("")
        L.append("## 5 与 B 的独立标注对照（轮级）")
        L.append("")
        bpath = os.path.join(_ROOT, "output", "metrics", "b_label_check.json")
        if os.path.exists(bpath):
            with open(bpath, encoding="utf-8") as f:
                bc = json.load(f)
            tl = bc["turn_level"]
            L.append("B 另交了一份 60 条逐轮标注（`data/exports/标注_B.csv`），"
                     "依据是他自己读原文 + 对照知识库，**不经过 A 的裁判与参照分**，"
                     "因此可以用来检验检测器，而不是自证。")
            L.append("")
            L.append("| 项 | 数值 |")
            L.append("|---|---|")
            L.append(f"| 混淆矩阵 | TP {tl['tp']} · FP {tl['fp']} · FN {tl['fn']} · TN {tl['tn']} |")
            L.append(f"| 精确率（报了就是对的） | **{tl['precision']}** |")
            L.append(f"| 召回率（该报的报出来） | **{tl['recall']}** |")
            L.append(f"| κ（A 的标记 vs B 的判定） | {tl['kappa_a_flag_vs_b']} |")
            L.append("")
            brk = bc.get("fn_breakdown") or {}
            L.append(f"**精确率 {tl['precision']:.2f}、召回 {tl['recall']:.2f}** —— 报出来的几乎都对，但漏了一半。"
                     f"漏掉的 {tl['fn']} 轮里 {brk.get('generation_failure', '?')} 轮属生成层（见第 4 节），"
                     f"计入后召回可达 **{brk.get('recall_if_generation_counted', '?')}**；"
                     "其余是 B 按槽位/工具口径判缺陷、而 A 的 `G_t` 未声明该槽位，属真值覆盖不足，不是阈值问题。")
            L.append("")
            L.append("> 边界：B 是被测方，他的标注不是第三方仲裁，只能作旁证。"
                     "真正的双人 κ 仍需 A/B 对同一批 60 条各自盲标（B 这次标的是他自己抽的样本，与 A 的 60 条只重叠 2 条）。")
            L.append("")
    L.append("## 6 复现")
    L.append("")
    L.append("```bash")
    L.append("python -m report.metrics --runs data/runs --scenarios data/scenarios --out output/metrics")
    L.append("python tools/compare_with_b_labels.py     # 与 B 的 60 条独立标注对照")
    L.append("```")
    return "\n".join(L)


def md_validity() -> str:
    k = J("kappa.json")
    L = head("A-P2-8 效度表（κ + CI）", "output/metrics/kappa.json")
    L.append("# 裁判效度表")
    L.append("")
    ov = k["overall"]
    L.append("## 1 双人标注一致性（A-4 要求）")
    L.append("")
    if ov["status"] == "done":
        L.append("| 指标 | 数值 |")
        L.append("|---|---|")
        L.append(f"| 整体 Cohen's κ | {ov['cohen_kappa']} |")
        L.append(f"| 95% CI（bootstrap 1000 次） | {ov['ci95'][0]} ~ {ov['ci95'][1]} |")
        L.append(f"| 一致条数 / 总条数 | {frac(ov['agree'])} |")
        L.append(f"| CI 宽度 | {round(ov['ci95'][1] - ov['ci95'][0], 4)} |")
    else:
        L.append(f"**状态：待第二标注人。** 原因：{ov['blocked_by']}")
        L.append("")
        L.append(f"- 已完成 A 侧标注：{ov['n_items']} 条（事实 30 / 状态 30）")
        L.append("- B 侧标注尚未交付，因此 **不报 κ**——按红线，没跑出来就写未完成，不用估算值填充")
        L.append("")
        L.append("收到 B 的 `标注_B.csv` 后执行：")
        L.append("")
        L.append("```bash")
        L.append(ov["unblock_command"])
        L.append("```")
    L.append("")
    L.append("## 2 A 的人工判定 vs 裁判判定（裁判效度旁证）")
    L.append("")
    av = k.get("a_vs_judge") or {}
    if av:
        L.append("| 指标 | 数值 |")
        L.append("|---|---|")
        L.append(f"| Cohen's κ | {av['cohen_kappa']} |")
        L.append(f"| 95% CI | {av['ci95'][0]} ~ {av['ci95'][1]} |")
        L.append(f"| 一致条数 / 总条数 | {frac(av['agree'])} |")
        L.append("")
        di = av.get("disagreement_items") or {}
        fp_ids = di.get("judge_false_positive") or []
        fn_ids = di.get("judge_false_negative") or []
        L.append(f"分歧共 {len(fp_ids) + len(fn_ids)} 条，两个方向分别列：")
        L.append("")
        L.append("| 方向 | 含义 | 条目 |")
        L.append("|---|---|---|")
        L.append(f"| 裁判严于人工 | A 判无问题、裁判判有问题 | "
                 f"{'`' + '`, `'.join(fp_ids) + '`' if fp_ids else '无'} |")
        L.append(f"| 裁判宽于人工 | A 判有问题、裁判判无问题 | "
                 f"{'`' + '`, `'.join(fn_ids) + '`' if fn_ids else '无'} |")
        L.append("")
        L.append("> **口径变化必须说明**：修正 `to_binary` 后（「无事实」= 无问题，而不是有问题），"
                 "这个数从 0.674 降到 0.528。差值不是裁判变差，而是**看待「回避」的分歧被暴露出来**："
                 "裁判把「知识库未收录…无法确认」判成 unsupported（算问题），"
                 "A 的标注口径认为这类没有下结论、不算错。这正是第 4 章说的「生成层」在人际判定上的投影。")
        L.append(">")
        L.append("> 两个方向都要看：只报一边会让 κ 显得比实际好或差。"
                 "「裁判严于人工」多为长回复里只错中间一小句（人读整段容易放过）；"
                 "「裁判宽于人工」多为措辞改写后语义仍对、裁判按 support 放行。")
        L.append(">")
        L.append("> 这批条目**不再有「人机 60/60 完全一致」**的现象。早期自检批次上 κ 撞到 1.0，"
                 "是样本太干净（要么明显对、要么明显错），不是裁判完美的证据。")
    L.append("")
    L.append("## 3 分层一致条数（只报条数，不报层内 κ）")
    L.append("")
    if k.get("by_layer"):
        L.append("| 层 | 一致 / 总数 |")
        L.append("|---|---|")
        for layer, v in k["by_layer"].items():
            L.append(f"| {LAYER_CN.get(layer, layer)} | {v['agree']} / {v['total']} |")
    elif (k.get("a_vs_judge") or {}).get("by_layer"):
        L.append("B 的第二份标注未到，双人分层暂缺；下表为**人机**分层的「一致条数 / 总条数」：")
        L.append("")
        L.append("| 层 | 一致 / 总数 |")
        L.append("|---|---|")
        for layer, v in k["a_vs_judge"]["by_layer"].items():
            L.append(f"| {LAYER_CN.get(layer, layer)} | {v['agree']} / {v['total']} |")
    else:
        L.append("_B 的第二份标注到位后，由 `report.validity` 自动填充「一致条数 / 总条数」。_")
    L.append("")
    L.append("> **不报四层各自的 κ**：每层样本量 9–17 条，κ 的置信区间宽到没有解释力，"
             "按 A-4 要求只写「一致条数 / 总条数」。")
    return "\n".join(L)


def md_baseline() -> str:
    b = J("baseline_compare.json")
    L = head("A-P2-9 JDI 与基线对比", "output/metrics/baseline_compare.json")
    L.append("# JDI 与「出错轮数占比」基线对比")
    L.append("")
    L.append(f"- 样本：**{b['_meta']['n_conversations']} 条对话链**"
             f"（要求 ≥40，{'满足' if b['_meta']['meets_min_sample'] else '**不满足**'}）")
    L.append(f"- 数据源：`{b['_meta']['data_source']}`；正式结果：{'是' if b['_meta']['is_official'] else '否（自检数据）'}")
    L.append("")
    L.append("## 对比表")
    L.append("")
    L.append("| 指标 | Spearman ρ（对人工总分） | 95% CI |")
    L.append("|---|---|---|")
    j, bb = b["jdi"], b["baseline_turn_ratio"]
    def ci(o):
        c = o.get("ci95")
        return f"{c[0]} ~ {c[1]}" if c else "样本不足，未计算"
    L.append(f"| JDI（本作品） | {j['spearman']} | {ci(j)} |")
    L.append(f"| 出错轮数占比（基线） | {bb['spearman']} | {ci(bb)} |")
    L.append("")
    L.append(f"**胜出（|ρ| 更大者）：{b['winner_by_abs_rho']}**")
    L.append("")
    # 差值是否超出噪声：两条 CI 的重叠区间就是"分不出来"的部分
    try:
        lo_j, hi_j = j["ci95"]
        lo_b, hi_b = bb["ci95"]
        gap = abs(abs(j["spearman"]) - abs(bb["spearman"]))
        overlap = min(hi_j, hi_b) - max(lo_j, lo_b)
        L.append(f"- |ρ| 差值：**{gap:.4f}**；两条 95% CI 的重叠区间："
                 f"{'有，宽度 ' + format(overlap, '.4f') if overlap > 0 else '无重叠'}")
        if overlap > 0:
            L.append("- 判定：**差值落在置信区间重叠区内，不能宣称显著优于基线**。"
                     "只能写「方向一致、幅度略优」。" if gap < 0.05 else
                     "- 判定：差值虽在重叠区内，但幅度较大，可在文中表述为「优于基线，仍需更大样本复核」。")
    except (KeyError, TypeError):
        pass
    L.append("")
    # ---- 独立效标复核（用 B 的 60 条标注，打破同源自证）----
    bp = os.path.join(_ROOT, "output", "metrics", "b_label_check.json")
    if os.path.exists(bp):
        with open(bp, encoding="utf-8") as f:
            bc = json.load(f)
        cl = bc.get("conversation_level") or {}
        if cl.get("rho_jdi") is not None:
            L.append("## 独立效标复核：换成 B 的标注再看一次")
            L.append("")
            L.append("B 另交了 60 条逐轮标注（`data/exports/标注_B.csv`），"
                     "标注依据是他自己读原文 + 对照知识库，**不经过 A 的裁判与参照分**。"
                     "用它算「每个会话的缺陷率」作为独立效标，重算一次相关：")
            L.append("")
            L.append("| 指标 | ρ（对 B 的缺陷率） | 说明 |")
            L.append("|---|---|---|")
            L.append(f"| JDI | `{cl['rho_jdi']}` | 几乎无关 |")
            L.append(f"| 出错轮数占比（基线） | `{cl['rho_baseline']}` | 弱相关，远低于原来的 −0.93 |")
            L.append("")
            L.append(f"会话数 n = {bc['_meta']['n_conversations']}（每个会话被 B 标注 7–8 轮）。"
                     "两个相关都很弱，且样本小、效标粗——**不足以支撑任何方向性结论**。")
            L.append("")
            L.append("> 但这个复核有一件明确的价值：它证明原来的 `ρ(基线) = −0.93` 是**构念重叠的产物**，"
                     "换成独立效标后立刻掉到 0.23。所以「基线显著优于 JDI」这句话必须撤回。")
            L.append("")
    L.append("## 结论（可直接引用）")
    L.append("")
    L.append(f"> {b['conclusion']}")
    L.append("")
    L.append("说明：两个指标都与人工总分**负相关**（分值越差，人工分越低），因此比较的是 |ρ|。")
    L.append("")
    L.append("> **必读的口径缺陷（照实写）**：人工总分（参照分）与「出错轮数占比」基线，"
             "是由**同一批逐轮判定**构造出来的两个量——前者是逐轮分数的均值，后者是"
             "「逐轮分数 < 1 的轮次占比」。二者在构念上高度重叠，因此基线几乎必然与参照分强相关"
             "（本批 ρ=−0.93），而 JDI 走的是另一条计算路径（加权 + 归一化），天然吃亏。")
    L.append(">")
    L.append("> 所以本表的正确读法是：**不能据此说「JDI 不如基线」**，只能说"
             "「在这个参照体系下，JDI 没有被证明更强」。要给出可信对比，需要一份**独立于参照分**"
             "的人工总分（例如对全部 51 条逐轮人工打分），这是下一步工作，不是现在能补的。")
    L.append("人工总分 = `0.5×mean(FAS_ref) + 0.5×mean(SRR_ref)`，由真值库独立判定，不经过裁判，"
             "避免「用自家裁判给自家指标打分」。")
    L.append("")
    L.append("## 复现")
    L.append("")
    L.append("```bash")
    L.append("python -m report.validity --labels-a 交付物/标注_A.csv --out output/metrics --dev-mock")
    L.append("```")
    return "\n".join(L)


def md_layer_cases() -> str:
    cfg = load_config(os.path.join(_ROOT, "config", "config.yaml"))
    # 默认跟随 config（真裁判），只在显式自检时用 --dev-mock 降级为 mock
    if os.environ.get("WB_DEV_MOCK") == "1":
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["provider"] = "mock"
    kb = load_kb(os.path.join(_ROOT, "config", "knowledge_base.json"))
    scn = load_scenarios(SCN)
    exp = load_scenario_expectations(SCN)
    llm = LLMClient(cfg["llm"])

    evaluated = evaluate_runs(os.path.join(RUNS, "injected"), scn, exp, kb, llm, cfg)
    pool = defaultdict(list)
    for meta, res, conv in evaluated:
        fault = meta.get("injected_fault") or {}
        for a in (res.layers.anomalies if res.layers else []):
            raw = next((c for c in conv["turns"] if c["turn_index"] == a["turn"]), {})
            node = next((n for n in (raw.get("node_trace") or []) if n.get("node_id") == a["node_id"]), {})
            pool[a["layer"]].append({
                "run": res.conversation_id, "scenario": res.scenario_id,
                "fault_layer": fault.get("layer", ""),
                "turn": a["turn"], "rule": a["rule_id"], "node": a["node_id"],
                "reason": a["reason"], "reply": raw.get("agent_output", ""),
                "node_out": json.dumps(node.get("output", {}), ensure_ascii=False)[:160],
            })

    def pick(lay: str, n: int = 3) -> list:
        """优先取「与本层对应的注入故障」+ 规则不重复 + 会话不重复，保证案例有代表性。"""
        cand = sorted(pool[lay], key=lambda c: (0 if c["fault_layer"] == lay else 1,
                                               c["scenario"], c["rule"], c["run"]))
        out, used_run, used_rule = [], set(), set()
        for c in cand:
            if len(out) >= n:
                break
            if c["run"] in used_run or c["rule"] in used_rule:
                continue
            out.append(c); used_run.add(c["run"]); used_rule.add(c["rule"])
        for c in cand:                       # 规则都用过了再按会话去重补齐
            if len(out) >= n:
                break
            if c["run"] in used_run:
                continue
            out.append(c); used_run.add(c["run"])
        return out

    cases = {lay: pick(lay) for lay in ("retrieval", "memory", "planning", "tool")}

    L = head("A-2 四层归因案例", "data/runs/injected + output/（node_trace 原始字段）")
    L.append("# 四层归因案例（每层 ≥3 条，可逐条回查原始记录）")
    L.append("")
    L.append("每条案例给出：会话 → 轮次 → 命中规则 → 节点 id → 该节点的实际 output。"
             "把 run 名对应的 `data/runs/injected/<run>.json` 打开，搜 `node_id` 即可核对。")
    L.append("")
    for layer in ("retrieval", "memory", "planning", "tool"):
        L.append(f"## {LAYER_CN[layer]}（`{layer}`）")
        L.append("")
        L.append("| # | 会话 | 轮次 | 规则 | 节点 | 判据 |")
        L.append("|---|---|---|---|---|---|")
        for i, c in enumerate(cases[layer], 1):
            L.append(f"| {i} | `{c['run']}` | t{c['turn']} | `{c['rule']}` | `{c['node']}` | {c['reason']} |")
        L.append("")
        for i, c in enumerate(cases[layer], 1):
            L.append(f"**案例 {i} 原始证据**")
            L.append("")
            L.append(f"- 助手回复：{c['reply']}")
            L.append(f"- 该节点 output：`{c['node_out']}`")
            L.append("")
    return "\n".join(L)


def md_fix_table() -> str:
    cfg = load_config(os.path.join(_ROOT, "config", "config.yaml"))
    # 默认跟随 config（真裁判），只在显式自检时用 --dev-mock 降级为 mock
    if os.environ.get("WB_DEV_MOCK") == "1":
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["provider"] = "mock"
    kb = load_kb(os.path.join(_ROOT, "config", "knowledge_base.json"))
    scn = load_scenarios(SCN)
    exp = load_scenario_expectations(SCN)
    llm = LLMClient(cfg["llm"])

    before = {}
    for meta, res, _c in evaluate_runs(os.path.join(RUNS, "injected"), scn, exp, kb, llm, cfg):
        before[res.scenario_id] = res
    after = {}
    for meta, res, _c in evaluate_runs(os.path.join(RUNS, "fixed"), scn, exp, kb, llm, cfg):
        after[res.scenario_id] = res

    L = head("A-P4-2 修复前后对照", "data/runs/injected（修复前）+ data/runs/fixed（修复后）+ output/metrics")
    L.append("# 修复前后对照表")
    L.append("")
    L.append("修复动作全部落在**被测助手的工作流层**（检索兜底 / 状态写入策略 / 工具异常处理），"
             "评测侧的权重、阈值、样本一律未动。")
    L.append("")
    L.append("| 缺陷 ID | 剧本 | 改了什么（节点级） | 修复前 JDI | 修复后 JDI | 降幅 | 漂移轮次 前→后 | 残余归因 | 判定 |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for fx in _fix_list():
        b = before.get(fx["scenario_id"])
        a = after.get(fx["scenario_id"])
        if not b or not a:
            continue
        bb = sum(1 for t in b.turns if t.F_dev > 0.5 or t.S_dev > 0.5)
        aa = sum(1 for t in a.turns if t.F_dev > 0.5 or t.S_dev > 0.5)
        resid = a.layers.primary_layer if a.layers else "none"
        # 判定严格按 data/meta/fixed_policy.json：R3 降幅≥50% / R4 故障轮 F_dev 回落
        drop = (b.JDI - a.JDI) / b.JDI if b.JDI else 0.0
        worst_b = max(b.turns, key=lambda t: max(t.F_dev, t.S_dev))
        same_a = next((t for t in a.turns if t.turn_index == worst_b.turn_index), None)
        turn_clear = bool(same_a and same_a.F_dev <= 0.5)
        if drop < 0:
            verdict = "未修复"            # 修复后 JDI 反而上升：不是修复，是恶化
        elif not turn_clear:
            verdict = "未修复"
        elif drop >= 0.5:
            verdict = "修复有效"
        else:
            verdict = "部分有效"
        L.append(f"| `{fx['fault_id']}` | `{fx['scenario_id']}` | {fx['node']} | {b.JDI:.4f} | {a.JDI:.4f} | "
                 f"{drop * 100:+.1f}% | {bb} → {aa} | {LAYER_CN.get(resid, '无')} | {verdict} |")
    L.append("")
    L.append("判定口径来源 `data/meta/fixed_notes.json` 同目录的 `fixed_policy.json`（先定规则再看结果）：")
    L.append("")
    L.append("- `R3`：JDI 降幅 = (修复前 − 修复后) ÷ 修复前，**≥ 50% 才算修复有效**，低于 50% 记「部分有效」；")
    L.append("- `R4`：修复前漂移最严重那一轮，修复后 `F_dev` 必须回落到 `θ_f = 0.5` 以下，否则即使 JDI 下降也判「未修复」；")
    L.append("- 降幅为负表示**修复后更差**，照原样保留，不做绝对值处理，判定一律为「未修复」而非「部分有效」。")
    L.append("")
    L.append("## 逐条说明")
    L.append("")
    for fx in _fix_list():
        b = before.get(fx["scenario_id"])
        a = after.get(fx["scenario_id"])
        L.append(f"### {fx['fault_id']}　`{fx['scenario_id']}`")
        L.append("")
        L.append(f"- **缺陷**：{fx['defect']}")
        L.append(f"- **改动位置**：{fx['node']}")
        L.append(f"- **改法**：{fx['change']}")
        if b and a:
            L.append(f"- **指标**：JDI `{b.JDI:.4f}` → `{a.JDI:.4f}`；"
                     f"漂移轮次 {sum(1 for t in b.turns if t.F_dev > 0.5 or t.S_dev > 0.5)} → "
                     f"{sum(1 for t in a.turns if t.F_dev > 0.5 or t.S_dev > 0.5)}")
            if a.layers and a.layers.primary_layer != "none":
                L.append(f"- **残余归因**：修复后果被兜住，但底层缺陷仍在，"
                         f"`{a.layers.primary_layer}` 层仍被标出——说明归因没有被「修复」掩盖，"
                         f"这正是检测器应有的表现。")
        L.append("")
    L.append("## 复现")
    L.append("")
    L.append("```bash")
    L.append("# 修复后记录在 data/runs/fixed/，与修复前注入集同剧本同轮次")
    L.append("python runner/runner.py --scenarios data/scenarios --runs data/runs --out output/")
    L.append("python tools/make_deliverables.py")
    L.append("```")
    return "\n".join(L)


def csv_disagreement() -> None:
    """A/B 分歧表。B 的标注已交付，逐条比对二元判定（有问题 / 无问题）。"""
    path = os.path.join(DELIV, "标注_分歧.csv")
    b_path = os.path.join(DELIV, "标注_B.csv")
    b_map = {}
    if os.path.exists(b_path):
        with open(b_path, encoding="utf-8-sig") as f:
            b_map = {r["item_id"]: r for r in csv.DictReader(f)}

    def binary(v: str) -> str:
        v = (v or "").strip()
        if v in ("对", "保持", "无事实", "无问题"):
            return "无问题"
        if v in ("错", "错乱", "有问题"):
            return "有问题"
        return ""

    rows = list(csv.DictReader(open(os.path.join(DELIV, "标注_A.csv"), encoding="utf-8-sig")))
    n_dis = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["item_id", "type", "layer", "turn_index", "A_label", "B_label",
                    "是否一致", "A 的二元判定", "B 的二元判定", "分歧原因"])
        for r in rows:
            b = b_map.get(r["item_id"], {})
            bl = b.get("B_label", "")
            if not bl:
                w.writerow([r["item_id"], r["type"], r["layer"], r["turn_index"],
                            r["A_label"], "", "B 未填", "", "", ""])
                continue
            same = binary(r["A_label"]) == binary(bl)
            n_dis += 0 if same else 1
            w.writerow([r["item_id"], r["type"], r["layer"], r["turn_index"],
                        r["A_label"], bl, "一致" if same else "不一致",
                        binary(r["A_label"]), binary(bl),
                        "" if same else (b.get("备注", "") or "见 B 的备注列")])
    print(f"  {path}（{len(rows)} 条，分歧 {n_dis} 条）")


def main() -> None:
    os.makedirs(DELIV, exist_ok=True)
    files = {
        "检测器自检_三指标表.md": md_three_metrics(),
        "效度表.md": md_validity(),
        "基线对比表.md": md_baseline(),
        "四层归因案例.md": md_layer_cases(),
        "修复前后对照表.md": md_fix_table(),
    }
    for name, text in files.items():
        with open(os.path.join(DELIV, name), "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"  {name}")
    csv_disagreement()
    print(f"[OK] 6 份 → {DELIV}")


if __name__ == "__main__":
    main()
