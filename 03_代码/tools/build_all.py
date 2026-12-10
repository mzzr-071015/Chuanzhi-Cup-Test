"""
一键复现全链路（国赛 A 的「一条命令」入口）

执行顺序：
  1. report.metrics   → detection_rate / false_positive / attribution_accuracy / clean_summary / injected_summary
  2. judge.stability  → judge_stability.json
  3. report.validity  → kappa.json / baseline_compare.json
  4. 出图             → output/figures/jdi_vs_baseline.png / layer_distribution.png
  5. 汇总             → output/metrics/metrics_summary.json（**所有对外数字的唯一真源**）
  6. 演示数据         → web/assets/data.js（供 file:// 双击打开的单页演示）

命令：
  python tools/build_all.py                       # 自检数据（mock + fixture）
  python tools/build_all.py --runs data/runs      # B 的真数据（需先设 DEEPSEEK_API_KEY）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools.paths import deliv_dir                    # noqa: E402
from report import metrics as M                     # noqa: E402
from report import validity as V                    # noqa: E402
from judge import stability as S                    # noqa: E402
from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations, load_logs, run_conversation)  # noqa: E402
from judge.llm_client import LLMClient              # noqa: E402


def _case_adoption() -> dict:
    """AI 生成用例采纳率（B 提供）。分母口径在 json 里写死，报告里只出现一个数。"""
    p = os.path.join(_ROOT, "data", "meta", "case_adoption.json")
    if not os.path.exists(p):
        return {"status": "missing", "note": "B 未提供 case_adoption.json"}
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    return {
        "generated": d.get("generated"),
        "deduplicated": d.get("deduplicated"),
        "adopted": d.get("adopted"),
        "rate": d.get("rate"),
        "rate_denominator": d.get("rate_denominator"),
        "rejected_reasons": d.get("rejected_reasons", []),
        "note": "采纳率分母 = 去重后生成数（A 已确认，报告只报这一个口径）",
    }


def _reproduce_cmd(args, offline: bool = False) -> str:
    """按本次实际参数生成复现命令；路径一律相对项目根，不写本机绝对路径。"""
    def rel(p: str) -> str:
        try:
            return os.path.relpath(p, _ROOT).replace("\\", "/")
        except ValueError:
            return p
    parts = ["python tools/build_all.py",
             f"--runs {rel(args.runs)}",
             f"--scenarios {rel(args.scenarios)}",
             f"--kb {rel(args.kb)}",
             f"--config {rel(args.config)}",
             f"--out {rel(args.out)}"]
    if args.dev_mock:
        parts.append("--dev-mock")
    if offline:
        parts.append("--offline")
    return " ".join(parts)


def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_web(args, summary) -> None:
    """
    生成 web/assets/data.js（供 file:// 双击打开的单页演示）。

    独立成函数是为了支持 --web-only：只刷新网页数据、不重跑指标与稳定性实验。
    重跑稳定性会重新掷骰子（每次 100 次真实调用），
    改文档措辞时不该顺带把一个已经落盘的数字换掉。
    """
    print("\n[6/6] 生成演示数据 web/assets/data.js …")
    cfg = load_config(args.config)
    cfg["llm"] = dict(cfg["llm"])
    if args.dev_mock:
        cfg["llm"]["provider"] = "mock"
    if getattr(args, "offline", False):
        cfg["llm"]["offline"] = True
    kb = load_kb(args.kb)
    scn = load_scenarios(args.scenarios)
    exp = load_scenario_expectations(args.scenarios)
    llm = LLMClient(cfg["llm"])

    convs = []
    for conv in load_logs(args.runs, recursive=True):
        res = run_conversation(conv, scn, kb, llm, cfg, exp)
        fault = conv.get("injected_fault") or {}
        convs.append({
            "id": res.conversation_id,
            "scenario": res.scenario_id,
            "condition": conv.get("condition", ""),
            "layer_truth": fault.get("layer", ""),
            "fault_id": fault.get("fault_id", ""),
            "fault_turn": fault.get("turn"),
            "JDI": round(res.JDI, 4),
            "level": res.jdi_level,
            "turns": [{"t": t.turn_index, "FAS": round(t.FAS, 4), "SRR": round(t.SRR, 4),
                       "F": round(t.F_dev, 4), "S": round(t.S_dev, 4),
                       "user": next((c.get("user_input", "") for c in conv["turns"]
                                     if c["turn_index"] == t.turn_index), ""),
                       "reply": next((c.get("agent_output", "") for c in conv["turns"]
                                      if c["turn_index"] == t.turn_index), ""),
                       "rt": next((c.get("retrieval_records") for c in conv["turns"]
                                   if c["turn_index"] == t.turn_index), None),
                       "trace": [{"id": n.node_id, "type": n.node_type, "status": n.status}
                                 for n in t.node_trace]}
                      for t in res.turns],
            "jdi_cum": [round(v, 4) for v in res.JDI_cum],
            "layers": {"primary": res.layers.primary_layer if res.layers else "none",
                       "counts": res.layers.counts if res.layers else {}},
            "anomalies": res.layers.anomalies if res.layers else [],
            "chains": [c.model_dump() for c in res.chains],
        })
    web_js = ("/* 自动生成：python tools/build_all.py 请勿手改 */\n"
              "window.WB_DATA = " + json.dumps({"meta": summary, "conversations": convs},
                                               ensure_ascii=False) + ";\n")
    web_path = os.path.join(_ROOT, "web", "assets", "data.js")
    os.makedirs(os.path.dirname(web_path), exist_ok=True)
    with open(web_path, "w", encoding="utf-8") as f:
        f.write(web_js)
    print(f"  {web_path}（{len(convs)} 个会话）")


def main(argv=None):
    ap = argparse.ArgumentParser(description="一键复现全链路")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--scenarios", default="data/scenarios")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--out", default="output/metrics")
    ap.add_argument("--figures", default="output/figures")
    ap.add_argument("--labels-a", default=os.path.join(deliv_dir(), "标注_A.csv"))
    ap.add_argument("--labels-b", default=None)
    ap.add_argument("--dev-mock", action="store_true")
    ap.add_argument("--offline", action="store_true",
                    help="离线重放：provider 仍是 deepseek，只读 .cache/llm_cache.json，不联网也不需要 Key；"
                         "稳定性实验不重掷，直接复用已有的 judge_stability.json")
    ap.add_argument("--web-only", action="store_true",
                    help="只重生成网页数据，复用已有 metrics_summary.json，不重跑指标与稳定性")
    ap.add_argument("--sample", type=int, default=20)
    ap.add_argument("--repeat", type=int, default=5)
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)

    # 默认把同级的 标注_B.csv 带上，否则双人 κ 永远是 pending（复现缺口）。
    if not args.labels_b:
        cand = os.path.join(os.path.dirname(args.labels_a), "标注_B.csv")
        if os.path.exists(cand):
            args.labels_b = cand

    if args.web_only:
        sp = os.path.join(args.out, "metrics_summary.json")
        with open(sp, encoding="utf-8") as f:
            summary = json.load(f)
        print(f"复用 {sp}")
        build_web(args, summary)
        print("\n完成（仅网页）。")
        return

    os.makedirs(args.figures, exist_ok=True)

    common = ["--runs", args.runs, "--scenarios", args.scenarios, "--kb", args.kb,
              "--config", args.config, "--out", args.out]
    if args.dev_mock:
        common.append("--dev-mock")
    if args.offline:
        common.append("--offline")

    print("\n[1/6] 三指标 …")
    M.main(common)

    print("\n[2/6] 裁判稳定性 …")
    if args.offline:
        # 离线重放不重掷稳定性：重掷会改变数字，"重跑出与报告一致的结果"就断了。
        sj = os.path.join(args.out, "judge_stability.json")
        if not os.path.exists(sj):
            raise SystemExit(
                f"--offline 需要已有的 {sj}（稳定性不重掷）；"
                "没有就先在有 Key 的机器上跑一次，或直接用正式 metrics 目录。")
        print(f"  复用 {sj}（offline 模式不重掷稳定性）")
    else:
        S.main(["--runs", args.runs, "--config", args.config, "--kb", args.kb,
                "--sample", str(args.sample), "--repeat", str(args.repeat),
                "--out", os.path.join(args.out, "judge_stability.json")]
               + (["--dev-mock"] if args.dev_mock else []))

    print("\n[3/6] κ 与基线对比 …")
    vargv = common + ["--labels-a", args.labels_a]
    if args.labels_b:
        vargv += ["--labels-b", args.labels_b]
    V.main(vargv)

    print("\n[4/6] 出图 …")
    import matplotlib
    matplotlib.use("Agg")
    from report import visualize
    bl = _load(os.path.join(args.out, "baseline_compare.json"))
    p1 = visualize.plot_baseline_compare(bl["per_conversation"], args.figures)
    layout = _load(os.path.join(args.out, "detection_rate.json"))["by_layer"]
    # 用注入集中四层的命中数作图
    cnt = Counter()
    for r in _load(os.path.join(args.out, "injected_summary.json"))["runs"]:
        if r.get("layer"):
            cnt[r["layer"]] += 1
    p2 = visualize.plot_layer_distribution(dict(cnt), args.figures)
    print(f"  {p1}\n  {p2}")

    print("\n[5/6] 汇总 metrics_summary.json …")
    dr = _load(os.path.join(args.out, "detection_rate.json"))
    fp = _load(os.path.join(args.out, "false_positive.json"))
    aa = _load(os.path.join(args.out, "attribution_accuracy.json"))
    js = _load(os.path.join(args.out, "judge_stability.json"))
    kp = _load(os.path.join(args.out, "kappa.json"))
    summary = {
        "_readme": ("本文件是所有对外数字的唯一真源。文档、PPT、网页只允许引用这里的键名，"
                    "禁止手抄数字。每个键都能追到同目录下的 json 与一条命令。"),
        "_provenance": {
            "data_source": dr["_meta"]["data_source"],
            "judge_provider": dr["_meta"]["judge_provider"],
            "judge_model": dr["_meta"]["judge_model"],
            "temperature": dr["_meta"]["temperature"],
            "judge_is_real": dr["_meta"].get("judge_is_real", not (dr["_meta"]["judge_provider"] == "mock")),
            "data_is_official": dr["_meta"].get("data_is_official", dr["_meta"]["is_official"]),
            "data_provenance": dr["_meta"].get("data_provenance", []),
            "is_official": dr["_meta"]["is_official"],
            "note": dr["_meta"]["note"],
            "reproduce": _reproduce_cmd(args),
            "reproduce_offline": _reproduce_cmd(args, offline=True),
            "cache_hit": dr["_meta"].get("cache_hit"),
            "cache_miss": dr["_meta"].get("cache_miss"),
            "cache_hit_rate": dr["_meta"].get("cache_hit_rate"),
        },
        "detection_rate": {
            "overall": dr["overall"],
            "by_layer": {k: {"rate": v["rate"], "numerator": v["numerator"],
                             "denominator": v["denominator"]} for k, v in dr["by_layer"].items()},
            "rule_hit": dr.get("rule_hit"),
            "drift": dr.get("drift"),
        },
        "false_positive": {
            "overall": fp["overall"],
            "clean_flag_rate": fp.get("clean_flag_rate"),
            "misreport_rate": fp.get("misreport_rate"),
            "classification": fp.get("classification"),
            "pure_false_positive": fp.get("pure_false_positive"),
            "n_samples_quoted": len(fp["samples"]),
        },
        "attribution_accuracy": {"overall": aa["overall"], "confusion": aa["confusion"],
                                 "cross_layer_confusion": aa.get("cross_layer_confusion"),
                                 "cross_layer_mismatch": aa.get("cross_layer_mismatch")},
        "judge_stability": {
            "agreement": js["agreement"],
            "valid_for_claim": js["_meta"]["valid_for_claim"],
            "provider": js["_meta"]["judge_provider"],
            "n_unstable_samples": js["n_unstable_samples"],
        },
        "kappa": {
            "overall": kp["overall"],
            "relabel": kp.get("relabel"),
            "primary": "relabel（A 重新盲标，对外口径）；overall 是「A 修订后 vs B」的历史值",
            "a_vs_judge": kp.get("a_vs_judge"),
            "by_layer": kp.get("by_layer"),
        },
        "baseline_compare": {
            "jdi_spearman": bl["jdi"],
            "baseline_spearman": bl["baseline_turn_ratio"],
            "n_conversations": bl["_meta"]["n_conversations"],
            "meets_min_sample": bl["_meta"]["meets_min_sample"],
            "winner_by_abs_rho": bl["winner_by_abs_rho"],
            "conclusion": bl["conclusion"],
        },
        "case_adoption": _case_adoption(),
        "fixed_policy": "data/meta/fixed_policy.json",
        "figures": {
            "jdi_vs_baseline": "output/figures/jdi_vs_baseline.png",
            "layer_distribution": "output/figures/layer_distribution.png",
        },
    }
    miss = int(dr["_meta"].get("cache_miss") or 0)
    if miss:
        summary["_provenance"]["is_official"] = False
        summary["_provenance"]["official_blocked_by"] = "offline_cache_miss"
        summary["_provenance"]["note"] = (
            f"离线重放有 {miss} 条缓存未命中，缺判定的轮次按空处理，产物不是正式结果")
    sp = os.path.join(args.out, "metrics_summary.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"  {sp}")

    build_web(args, summary)
    if miss:
        print(f"\n⚠️ 缓存未命中 {miss} 条，产物不作正式结果（is_official=false）。")
        print("   先在有 Key 的机器上补齐缓存，再重跑 --offline；或用真裁判重跑。")
        sys.exit(2)
    print("\n完成。")


if __name__ == "__main__":
    main()
