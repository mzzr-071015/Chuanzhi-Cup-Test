"""检测器误报边界扫描：θ_f 扫描，输出「检出率-误报率」权衡曲线（回应"测不出误报边界"）。

批评点：注入全是单点单轮可复位，没有阴性样本，测不出检测器的误报边界。
回应：误报边界不需要新注入——clean 组 204+128 轮本身就是阴性样本，
       对 θ_f 做连续扫描即可得到 (检出率, 误报率) 权衡曲线：
       阈值越低检出越高但误报越高，阈值越高反之；曲线的"拐点"就是可用工作区间。
口径：
  检出(θ) = 存在轮次 F_dev>θ 或 S_dev>θ_s(固定0.5) 的注入 run 占比
  误报(θ) = F_dev>θ 或 S_dev>θ_s 的 clean 轮次占比
全部裁判调用命中冻结缓存，零 API 成本。θ_s 不扫（S_dev 抖动另有实验）。

命令：
  python tools/threshold_sweep.py --out output/metrics/threshold_sweep.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from report.metrics import evaluate_runs                          # noqa: E402
from runner.runner import load_config, load_kb, load_scenarios, load_scenario_expectations  # noqa: E402
from judge.llm_client import LLMClient                            # noqa: E402

THETAS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]


def main(argv=None):
    ap = argparse.ArgumentParser(description="θ_f 阈值扫描：检出-误报权衡")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--scenarios", default="data/scenarios")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--theta-s", type=float, default=0.5)
    ap.add_argument("--out", default="output/metrics/threshold_sweep.json")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    kb = load_kb(args.kb)
    scn = load_scenarios(args.scenarios)
    exp = load_scenario_expectations(args.scenarios)
    llm = LLMClient(cfg["llm"])

    _all = evaluate_runs(args.runs, scn, exp, kb, llm, cfg)
    clean = [x for x in _all if (x[0].get("condition") or "") == "clean"]
    inj = [x for x in _all if (x[0].get("condition") or "") == "injected"]
    n_inj = len(inj)
    clean_F = [(t.F_dev, t.S_dev) for _, res, _ in clean for t in res.turns]
    inj_F = [[(t.F_dev, t.S_dev) for t in res.turns] for _, res, _ in inj]
    n_clean_turns = len(clean_F)

    curve = []
    for th in THETAS:
        fp = sum(1 for f, s in clean_F if f > th or s > args.theta_s)
        det = sum(1 for turns in inj_F if any(f > th or s > args.theta_s for f, s in turns))
        curve.append({
            "theta_f": th,
            "detection": {"numerator": det, "denominator": n_inj,
                          "rate": round(det / n_inj, 4) if n_inj else None},
            "false_positive": {"numerator": fp, "denominator": n_clean_turns,
                               "rate": round(fp / n_clean_turns, 4) if n_clean_turns else None},
        })

    payload = {
        "_meta": {
            "purpose": ("回应「注入全是单点单轮、测不出误报边界」的批评：clean 组本身就是阴性样本，"
                        "对 θ_f 连续扫描得到检出-误报权衡曲线，拐点即可用工作区间"),
            "data_source": os.path.relpath(args.runs, _ROOT).replace("\\", "/"),
            "judge_model": llm.model, "temperature": cfg["llm"].get("temperature"),
            "theta_s_fixed": args.theta_s, "n_injected_runs": n_inj,
            "n_clean_turns": n_clean_turns,
            "note": ("全部命中冻结缓存，零 API 成本；θ_s 固定不扫。"
                     "⚠️ 双口径：本曲线的「检出」只走漂移通道（F_dev/S_dev），"
                     "主口径（run 级检出 24/24）还含四层轨迹通道（node_trace 异常，与 θ 无关）——"
                     "retrieval_02 三例冲突注入改后无轨迹、只走漂移通道，故扫描在 θ≥0.5 显示 21/24"),
        },
        "curve": curve,
        "current_operating_point": next(c for c in curve if c["theta_f"] == cfg["judge"]["theta_f"]),
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    for c in curve:
        print(f"θ_f={c['theta_f']:.1f}  检出 {c['detection']['numerator']:>2}/{n_inj}"
              f" = {c['detection']['rate']:.3f}   误报 {c['false_positive']['numerator']:>3}/{n_clean_turns}"
              f" = {c['false_positive']['rate']:.3f}")
    print("→", args.out)
    return 0


if __name__ == "__main__":
    main()
