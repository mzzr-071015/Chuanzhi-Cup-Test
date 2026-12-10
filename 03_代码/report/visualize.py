"""
可视化（C 负责图示，此处 A 提供可独立运行的 Matplotlib 实现，无需外部 Graphviz）
  plot_turn_metrics  —— FAS / SRR / F_dev / S_dev 逐轮曲线 + JDI 累积曲线
  plot_pollution_graph —— 污染链路有向图（节点=轮次，边=污染方向，根因着色）
图片输出到 output/，供报告内嵌与 Streamlit 展示。
"""
from __future__ import annotations

import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch
from matplotlib import font_manager

from judge.models import EvalResult

# 自动选用系统中文字体，避免图表中文显示为方块（tofu）
# 优先顺序：微软雅黑 / Noto / 黑体，避开 ExtB/ExtG 扩展字体（缺常用字形）
_CJK_PRIORITY = ["Microsoft YaHei", "微软雅黑", "Noto Sans SC", "Noto Sans CJK SC",
                "SimHei", "黑体", "Source Han Sans SC", "WenQuanYi Zen Hei", "SimSun"]
_chosen = None
for _key in _CJK_PRIORITY:
    for _f in font_manager.fontManager.ttflist:
        if _key in _f.name and "Ext" not in _f.name:
            _chosen = _f.name
            break
    if _chosen:
        break
if _chosen:
    plt.rcParams["font.sans-serif"] = [_chosen]
plt.rcParams["axes.unicode_minus"] = False


def plot_turn_metrics(res: EvalResult, out_dir: str) -> str:
    turns = res.turns
    idx = [t.turn_index for t in turns]
    fas = [t.FAS for t in turns]
    srr = [t.SRR for t in turns]
    fdev = [t.F_dev for t in turns]
    sdev = [t.S_dev for t in turns]
    cum = res.JDI_cum

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.5))

    ax1.plot(idx, fas, "o-", label="FAS (事实锚定)", color="#1f77b4")
    ax1.plot(idx, srr, "s-", label="SRR (状态保持)", color="#2ca02c")
    ax1.set_ylim(0, 1.05)
    ax1.set_xlabel("轮次 t")
    ax1.set_ylabel("分数")
    ax1.set_title(f"逐轮事实/状态锚定  ·  {res.conversation_id}")
    ax1.legend(); ax1.grid(alpha=0.3)

    ax2.plot(idx, fdev, "^-", label="F_dev (事实偏差)", color="#d62728")
    ax2.plot(idx, sdev, "v-", label="S_dev (状态错乱)", color="#ff7f0e")
    if cum:
        ax2.plot(idx, cum, "k--", label="JDI 累积", linewidth=2)
    ax2.set_ylim(0, 1.05)
    ax2.set_xlabel("轮次 t")
    ax2.set_ylabel("偏差度")
    ax2.set_title(f"漂移信号 + JDI累积  ·  JDI={res.JDI:.3f} ({res.jdi_level})")
    ax2.legend(); ax2.grid(alpha=0.3)

    fig.tight_layout()
    path = os.path.join(out_dir, f"{res.conversation_id}_metrics.png")
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def plot_pollution_graph(res: EvalResult, out_dir: str) -> str:
    """污染链路有向图：节点=轮次（按漂移类型着色），有向边按 Chain 方向绘制。"""
    turns = res.turns
    idx = [t.turn_index for t in turns]
    if not idx:
        return ""

    fig, ax = plt.subplots(figsize=(min(2 + len(idx) * 1.1, 12), 3.2))
    xs = list(range(len(idx)))
    ys = [0.0] * len(idx)
    ax.plot(xs, ys, "k:", alpha=0.3)

    node_color = {}
    for i, t in enumerate(turns):
        if t.F_dev > 0.5:
            node_color[idx[i]] = "#d62728"   # 事实漂移
        elif t.S_dev > 0.5:
            node_color[idx[i]] = "#ff7f0e"   # 状态漂移
        else:
            node_color[idx[i]] = "#2ca02c"   # 稳定

    # 边
    for ch in res.chains:
        # 沿 start->end 画连续箭头
        seq = list(range(ch.start_turn, ch.end_turn + 1))
        color = "#8b0000" if ch.root_cause == "knowledge" else "#00008b"
        for a, b in zip(seq[:-1], seq[1:]):
            if a not in idx or b not in idx:
                continue
            ia, ib = idx.index(a), idx.index(b)
            arr = FancyArrowPatch((xs[ia], 0), (xs[ib], 0),
                                 arrowstyle="-|>", mutation_scale=14, color=color, lw=2)
            ax.add_patch(arr)

    for i, x in enumerate(xs):
        ax.scatter([x], [0], s=220, c=node_color[idx[i]], zorder=3, edgecolors="k")
        ax.text(x, 0.12, f"t{idx[i]}", ha="center", fontsize=9)

    # 图例
    from matplotlib.lines import Line2D
    legend = [Line2D([0], [0], marker="o", color="w", markerfacecolor="#d62728", markersize=10, label="事实漂移"),
              Line2D([0], [0], marker="o", color="w", markerfacecolor="#ff7f0e", markersize=10, label="状态漂移"),
              Line2D([0], [0], marker="o", color="w", markerfacecolor="#2ca02c", markersize=10, label="稳定"),
              Line2D([0], [0], color="#8b0000", lw=2, label="知识检索层根因链路"),
              Line2D([0], [0], color="#00008b", lw=2, label="状态管理层根因链路")]
    ax.legend(handles=legend, loc="upper center", ncol=5, fontsize=7, bbox_to_anchor=(0.5, -0.18))
    ax.set_ylim(-0.3, 0.3)
    ax.set_xlim(-0.5, len(idx) - 0.5)
    ax.set_yticks([])
    ax.set_title(f"污染链路有向图 · {res.conversation_id}  (JDI={res.JDI:.3f})")
    fig.tight_layout()
    path = os.path.join(out_dir, f"{res.conversation_id}_pollution.png")
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# v1.2 新增：效度与分布的答辩图
# ---------------------------------------------------------------------------
def plot_baseline_compare(rows: list[dict], out_dir: str) -> str:
    """
    JDI 与「出错轮数占比」对同一批人工判定的散点对比（A-5 配图）。

    纵轴优先用**主口径效标**：第三人整体评分（`holistic_score`，1–5）。
    只有整体评分缺失时才退回参照规则分（`human_score`），并在轴标签上写明，
    避免"图还是旧口径、结论已经是新口径"的自相矛盾。
    rows 每项：{conversation_id, JDI, baseline_turn_ratio, holistic_score?, human_score?}
    """
    has_hol = all(r.get("holistic_score") is not None for r in rows) and rows
    ykey, ylabel = (("holistic_score", "第三人整体评分（1–5，主口径）") if has_hol
                    else ("human_score", "参照规则分（0.5×FAS_ref + 0.5×SRR_ref，诊断口径）"))
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.4), sharey=True)
    for ax, key, title, color in [
        (ax1, "JDI", "JDI vs 整体评分", "#d62728"),
        (ax2, "baseline_turn_ratio", "出错轮数占比 vs 整体评分", "#1f77b4"),
    ]:
        xs = [r[key] for r in rows]
        ys = [r[ykey] for r in rows]
        ax.scatter(xs, ys, s=42, alpha=0.75, color=color, edgecolors="k", linewidths=0.4)
        ax.set_xlabel(key)
        ax.set_title(title)
        ax.grid(alpha=0.3)
    ax1.set_ylabel(ylabel)
    fig.suptitle("两种指标对同一批人工判定的解释力对比（n=%d，CI 均跨 0 → 无胜出者）" % len(rows),
                 fontsize=11)
    fig.tight_layout()
    path = os.path.join(out_dir, "jdi_vs_baseline.png")
    fig.savefig(path, dpi=140)
    plt.close(fig)
    return path


def plot_layer_distribution(layer_counts: dict, out_dir: str) -> str:
    """四层失效分布柱状图（A-2 / A-P4-1 用）。"""
    keys = ["retrieval", "memory", "planning", "tool"]
    labels_cn = ["检索层", "记忆层", "规划层", "工具层"]
    vals = [layer_counts.get(k, 0) for k in keys]
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    bars = ax.bar(labels_cn, vals, color=["#4c72b0", "#dd8452", "#55a868", "#c44e52"])
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v + max(vals) * 0.02, str(v),
                ha="center", fontsize=10)
    ax.set_ylabel("命中异常数")
    ax.set_title("四层失效分布（依据 node_trace）")
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    path = os.path.join(out_dir, "layer_distribution.png")
    fig.savefig(path, dpi=140)
    plt.close(fig)
    return path
