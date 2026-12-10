"""
归因分析报告生成（Markdown，对齐 A 文档 §4.4 / 验收任务书 A-2）

输出结构（旧版部分逐字节不变）：
  - 会话级 JDI / 等级
  - 逐轮 FAS / SRR / 漂移标记
  - 每条污染链路：起点、方向、根因、证据

v1.2 新增：仅当该会话具备 node_trace 时，额外追加「四层失效分布」小节。
无 node_trace 的旧日志不追加任何内容，保证省赛报告的 markdown 逐字节可回归。

命令：python -m report.attribution_report --from output/   # 由已有 conv_*.json 重生成
"""
from __future__ import annotations

from judge.models import EvalResult, LAYER_CN, LAYERS


def _root_cause_cn(rc: str) -> str:
    return {
        "knowledge": "知识检索层缺陷",
        "state": "状态管理层缺陷",
        "retrieval": "检索层缺陷",
        "memory": "记忆层缺陷",
        "planning": "规划层缺陷",
        "tool": "工具层缺陷",
    }.get(rc, rc)


PROVIDER_CN = {"mock": "mock（离线启发式，非 AI 裁判）", "deepseek": "DeepSeek"}


def render_result(res: EvalResult) -> str:
    lines: list[str] = []
    lines.append(f"## 会话 `{res.conversation_id}`（剧本 `{res.scenario_id}`）")
    lines.append("")
    lines.append(f"- **联合漂移指数 JDI** = `{res.JDI:.4f}`  →  等级：**{res.jdi_level}**")
    lines.append(f"- **轮次数** = {len(res.turns)}，污染链路数 = {len(res.chains)}")
    lines.append("")

    # 逐轮表
    lines.append("### 逐轮指标")
    lines.append("| 轮次 | FAS | SRR | F_dev | S_dev | 事实漂移 | 状态漂移 | 裁判失效 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for t in res.turns:
        fd = "✔" if t.F_dev > 0.5 else ""
        sd = "✔" if t.S_dev > 0.5 else ""
        jf = "⚠" if t.judge_failed else ""
        lines.append(
            f"| {t.turn_index} | {t.FAS:.2f} | {t.SRR:.2f} | {t.F_dev:.2f} | {t.S_dev:.2f} | {fd} | {sd} | {jf} |"
        )
    lines.append("")

    # 累积曲线
    if res.JDI_cum:
        cum = " → ".join(f"{v:.2f}" for v in res.JDI_cum)
        lines.append(f"**JDI 累积曲线**: {cum}")
        lines.append("")

    # 污染链路
    lines.append("### 污染链路归因")
    if not res.chains:
        lines.append("未检测到显著污染链路（JDI 处于稳定/轻微区间）。")
    for ch in res.chains:
        lines.append(f"- **{ch.chain_id}**（{ch.direction}）")
        lines.append(f"  - 起点轮次：第 {ch.start_turn} 轮  →  终点轮次：第 {ch.end_turn} 轮")
        lines.append(f"  - 根因二分类：**{_root_cause_cn(ch.root_cause)}**")
        for ev in ch.evidence:
            lines.append(f"  - 证据：{ev}")
    lines.append("")

    # ---- v1.2：四层失效分布（仅当有 node_trace）----
    if res.layers is not None and res.layers.trace_available:
        lines.append(render_layer_section(res))
    return "\n".join(lines)


def render_layer_section(res: EvalResult) -> str:
    """四层失效分布小节。"""
    lay = res.layers
    out: list[str] = []
    out.append("### 四层失效分布（依据 node_trace）")
    out.append("")
    out.append("| 失效层 | 命中异常数 | 说明 |")
    out.append("|---|---|---|")
    for k in LAYERS:
        out.append(f"| {LAYER_CN[k]} | {lay.counts.get(k, 0)} | `{k}` |")
    out.append("")
    out.append(f"- **主失效层**：{LAYER_CN.get(lay.primary_layer, lay.primary_layer)}"
               f"（`{lay.primary_layer}`）")
    if lay.anomalies:
        out.append("")
        out.append("| 轮次 | 层 | 规则 | 节点 | 判据 |")
        out.append("|---|---|---|---|---|")
        for a in lay.anomalies:
            out.append(f"| {a.get('turn')} | {a.get('layer')} | {a.get('rule_id')} | "
                       f"`{a.get('node_id') or '-'}` | {a.get('reason')} |")
    out.append("")
    return "\n".join(out)


def render_report(results: list[EvalResult], title: str = "事实-状态联合漂移评测 · 归因分析报告") -> str:
    out: list[str] = [f"# {title}", ""]
    avg_jdi = sum(r.JDI for r in results) / len(results) if results else 0.0
    out.append(f"> 平均 JDI = `{avg_jdi:.4f}`；会话数 = {len(results)}")
    prov = results[0].judge_provider if results else ""
    if prov:
        src = results[0].data_provenance
        if not src:
            src_txt = "未标注（无法确认是否为真实运行记录）"
        elif src == "B_TARGET_RUN":
            src_txt = "`B_TARGET_RUN`（真实靶子运行记录）"
        else:
            src_txt = f"`{src}`（自检 fixture）"
        out.append(f"> 裁判：`{prov}` / `{results[0].judge_model}`；运行记录来源：{src_txt}；"
                   f"正式结论：{'是' if results[0].is_official else '否'}")
        if prov == "mock":
            out.append("> ⚠️ 本报告由 mock 启发式裁判生成，**不得作为对外评测结论**。")
        elif results[0].data_provenance == "SELFCHECK_FIXTURE":
            out.append("> ⚠️ 裁判为真实模型，但输入是 A 自建的自检 fixture（非 B 的真实运行记录）。"
                       "本报告可用于证明裁判与归因链路可用，**不得作为作品评测结论**。")
    out.append("")
    for r in results:
        out.append(render_result(r))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# CLI：由已落盘的 conv_*.json 重新渲染报告（不重跑裁判）
# ---------------------------------------------------------------------------
def main(argv=None):  # pragma: no cover
    import argparse
    import glob
    import json
    import os

    ap = argparse.ArgumentParser(description="由 output/*.json 重生成归因报告")
    ap.add_argument("--from", dest="src", default="output/", help="目录：含 conv_*.json")
    ap.add_argument("--out", default=None, help="输出 md 路径，默认 <src>/attribution_report.md")
    args = ap.parse_args(argv)

    files = sorted(p for p in glob.glob(os.path.join(args.src, "*.json"))
                   if os.path.basename(p).startswith("conv_"))
    results = [EvalResult(**json.load(open(p, encoding="utf-8"))) for p in files]
    md = render_report(results)
    target = args.out or os.path.join(args.src, "attribution_report.md")
    with open(target, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"[OK] {len(results)} 个会话 → {target}")


if __name__ == "__main__":  # pragma: no cover
    main()
