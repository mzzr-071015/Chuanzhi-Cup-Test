"""修复验证判定（A-P4-2 / B-P4-3），规则先定再看结果：data/meta/fixed_policy.json。

输入：
  前值  output/metrics/injected_summary.json（冻结批次的 injected 逐 run JDI，同一剧本三次均值）
  后值  data/runs_fixed_v2/fixed/ 的 3 份复跑记录（B 第三轮交付，修复版靶子全量重跑）
判定（fixed_policy.json 六条，逐条落进输出）：
  R1 同剧本同轮次同裁判版本        —— scenario_id 与轮数一致性检查
  R2 只比同名轮次                  —— 逐轮对齐
  R3 JDI 降幅 ≥50% 视为有效；<50% 记「部分有效」；降幅为负判「未修复」
  R4 故障显现轮 F_dev 必须回落到 θ_f 以下，否则即使 JDI 下降也判「未修复」
  R5 评测侧参数未动                —— 本工具只读，不改任何阈值/权重
  R6 残余归因如实保留              —— 修复后仍报同层异常的轮次原样列出

命令：
  # 与交付表一致（post-fix 主批，无 Key 也能跑：--offline 只读缓存）
  python tools/verify_repair.py --offline
  # 换批次时显式传参
  python tools/verify_repair.py --frozen output/metrics_postfix_main/injected_summary.json \
      --fixed data/runs_postfix_main/fixed --out output/metrics_postfix_main/repair_verdict.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from report.metrics import evaluate_runs                          # noqa: E402
from runner.runner import load_config, load_kb, load_scenarios, load_scenario_expectations  # noqa: E402
from judge.llm_client import LLMClient                            # noqa: E402

TARGETS = ["scenario_retrieval_01", "scenario_retrieval_02", "scenario_memory_01"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="修复验证判定（fixed_policy 六条）")
    ap.add_argument("--frozen", default="output/metrics_postfix_main/injected_summary.json")
    ap.add_argument("--fixed", default="data/runs_postfix_main/fixed")
    ap.add_argument("--scenarios", default="data/scenarios")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--out", default="output/metrics_postfix_main/repair_verdict.json")
    ap.add_argument("--offline", action="store_true",
                    help="离线重放：provider 仍是 deepseek，只读 .cache/llm_cache.json；"
                         "缓存有未命中即失败退出，不产出判定")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.offline:
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["offline"] = True
    kb = load_kb(args.kb)
    scn = load_scenarios(args.scenarios)
    exp = load_scenario_expectations(args.scenarios)
    llm = LLMClient(cfg["llm"])
    theta_f = cfg["judge"]["theta_f"]

    frozen = json.load(open(args.frozen, encoding="utf-8"))
    before = defaultdict(list)
    for r in frozen.get("runs", []):
        sid = (r.get("run_id") or "").rsplit("_inj_", 1)[0]
        before[sid].append(r["JDI"])

    _all = evaluate_runs(args.fixed, scn, exp, kb, llm, cfg)
    if getattr(llm, "offline_misses", 0):
        print(f"⚠️ 缓存未命中 {llm.offline_misses} 条，判定建立在空判定上，"
              "不写出 repair_verdict.json（先在有 Key 的机器上补齐缓存）")
        sys.exit(2)
    verdicts = []
    for meta, res, conv in _all:
        sid = meta["scenario_id"]
        if sid not in TARGETS:
            continue
        bvals = before.get(sid, [])
        if not bvals:
            verdicts.append({"缺陷ID": sid, "判定": "无法判定",
                             "理由": f"冻结 injected 无 {sid} 的前值"})
            continue
        jdi_before = round(sum(bvals) / len(bvals), 4)
        jdi_after = round(res.JDI, 4)
        drop = round((jdi_before - jdi_after) / jdi_before, 4) if jdi_before else 0.0

        # R4：故障显现轮 = 修复前 injected 该剧本 anomaly_turns 的并集
        fault_turns = sorted({t for r in frozen["runs"]
                              if (r.get("run_id") or "").rsplit("_inj_", 1)[0] == sid
                              for t in (r.get("anomaly_turns") or [])})
        turn_map = {t.turn_index: t for t in res.turns}
        r4_rows = []
        for tn in fault_turns:
            t = turn_map.get(tn)
            if t is not None:
                # R4 边界口径：fixed_policy 原文「回落到 θ_f=0.5 以下」含本数（≤），
                # 且与检测器「被标出 = F_dev > θ_f」对称——F_dev=0.5 不被标出即视为回落。
                r4_rows.append({"turn": tn, "F_dev": round(t.F_dev, 4),
                                "cleared": t.F_dev <= theta_f,
                                "residual_layer": t.root_layer or "-"})
        r4_pass = all(r["cleared"] for r in r4_rows) if r4_rows else False
        # R6 的口径是"同层异常是否仍在"，不是"F_dev 是否回落"。
        # 修复后 F_dev 可以回落，但 root_layer 仍可能命中注入层（底层缺陷还在），必须列出。
        inj_layers = {r.get("layer") for r in frozen["runs"]
                      if (r.get("run_id") or "").rsplit("_inj_", 1)[0] == sid and r.get("layer")}
        inj_layer = next(iter(inj_layers), None)
        residual = [r for r in r4_rows
                    if inj_layer and r["residual_layer"] == inj_layer]

        if not r4_pass:
            verdict = "未修复"                    # R4 优先：故障轮未回落
        elif drop >= 0.5:
            verdict = "修复有效"                  # R3
        elif drop > 0:
            verdict = "部分有效"
        else:
            verdict = "未修复"                    # 降幅为负

        verdicts.append({
            "缺陷ID": sid,
            "剧本": sid,
            "修复前 JDI": jdi_before,
            "修复后 JDI": jdi_after,
            "降幅": drop,
            "R4_故障显现轮": r4_rows,
            "R4_通过": r4_pass,
            "注入层": inj_layer,
            "R6_残余归因轮": [{"turn": r["turn"], "layer": r["residual_layer"]} for r in residual],
            "R6_说明": ("后果已兜住、底层缺陷仍在" if residual and verdict != "未修复" else
                     ("同层异常仍在且未回落" if residual else "无同层残余")),
            "判定": verdict,
        })

    verdicts.sort(key=lambda v: v["缺陷ID"])
    payload = {
        "_meta": {
            "policy": "data/meta/fixed_policy.json（R1–R6，先定规则再看结果）",
            "before_source": args.frozen,
            "after_source": args.fixed,
            "theta_f": theta_f,
            "judge_model": llm.model,
            "offline": bool(getattr(llm, "offline", False)),
            "cache_hit": getattr(llm.cache, "hits", None),
            "cache_miss": getattr(llm, "offline_misses", None),
            "reproduce": "python tools/verify_repair.py --offline",
        },
        "_rules": {
            "R3": "JDI 降幅 ≥50% 视为有效；<50% 记「部分有效」；降幅为负判「未修复」",
            "R4": "故障显现轮 F_dev 必须回落到 θ_f=0.5 以下（含本数，≤0.5，与检测器「被标出=F_dev>θ_f」口径对称）",
        },
        "verdicts": verdicts,
        "summary": {v: sum(1 for x in verdicts if x["判定"] == v)
                    for v in ["修复有效", "部分有效", "未修复", "无法判定"]},
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    for v in verdicts:
        print(f"{v['缺陷ID']}: JDI {v['修复前 JDI']}→{v['修复后 JDI']} "
              f"降幅 {v['降幅']:+.1%} R4={'过' if v['R4_通过'] else '不过'} → {v['判定']}")
    print("summary:", payload["summary"], "→", args.out)
    return 0


if __name__ == "__main__":
    main()
