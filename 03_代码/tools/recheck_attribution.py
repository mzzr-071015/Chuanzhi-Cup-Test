"""只跑「四层规则」的归因复算，不调用真实裁判（不花钱、不需要 Key）。

用途：改 `report/attribution.py` 的规则后，验证归因正确率会不会变。
FAS/SRR/JDI 依赖裁判，本工具用 **mock 裁判** 走一遍 runner（保证 `expected_*`、GT、矛盾切片
这些剧本字段按 `runner.py` 的同一套逻辑注入节点 input），只取 `node_trace` 的规则结论；
`attribution_accuracy` 的口径与 `report/metrics.py` 完全一致（同一 `_node_anomalies`、同一
「首个异常轮的 root_layer」、同一「只统计被规则标出且层已知的故障」分母）。

命令：
  python tools/recheck_attribution.py --runs data/runs_r5 --scenarios data/scenarios_b3 \
      --out output/metrics_r5_attrib_recheck
  python tools/recheck_attribution.py --runs data/runs --scenarios data/scenarios --out /tmp/chk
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

from report.metrics import evaluate_runs                                  # noqa: E402
from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations)                    # noqa: E402
from judge.llm_client import LLMClient                                    # noqa: E402

LAYERS = ("retrieval", "memory", "planning", "tool")


def _union_scenarios(dirs: list[str]) -> str:
    """把多个剧本目录并成一个临时目录（biz2 的 id 与主批前缀不同，必须并起来才能覆盖 88 份）。"""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="scn_union_")
    for d in dirs:
        for f in os.listdir(d):
            if f.endswith(".json"):
                shutil.copy2(os.path.join(d, f), tmp)
    return tmp


def evaluate(runs_dir: str, scn_dirs: list[str], kb_path: str, cfg_path: str) -> dict:
    scn_dir = _union_scenarios(scn_dirs)
    cfg = load_config(cfg_path)
    cfg["llm"] = dict(cfg["llm"])
    cfg["llm"]["provider"] = "mock"     # 只借 runner 走一遍「剧本字段注入」，不产生 API 调用
    kb = load_kb(kb_path)
    scn = load_scenarios(scn_dir)
    exp = load_scenario_expectations(scn_dir)
    llm = LLMClient(cfg["llm"])

    rows, confusion = [], Counter()
    hit = total = 0
    for meta, res, _conv in evaluate_runs(runs_dir, scn, exp, kb, llm, cfg):
        if (meta.get("condition") or "") != "injected":
            continue
        fault = meta.get("injected_fault") or {}
        layer = (fault.get("layer") or "").strip()
        anom = [t for t in res.turns if t.layer_anomalies]
        predicted = (anom[0].root_layer or "unknown") if anom else "unknown"
        if not layer or layer not in LAYERS or not anom:
            rows.append({"run_id": meta.get("run_id"), "layer": layer or None,
                         "predicted": predicted, "counted": False,
                         "note": "无规则异常或层未知，不计入分母"})
            continue
        total += 1
        ok = predicted == layer
        hit += int(ok)
        confusion[f"{layer}->{predicted}"] += 1
        rows.append({"run_id": meta.get("run_id"), "layer": layer, "predicted": predicted,
                     "correct": ok, "counted": True,
                     "first_anomaly_turn": anom[0].turn_index,
                     "rules": [a["rule_id"] for a in anom[0].layer_anomalies]})
    return {
        "_meta": {"runs": os.path.relpath(runs_dir, _ROOT).replace("\\", "/"),
                  "scenarios": [os.path.relpath(d, _ROOT).replace("\\", "/") for d in scn_dirs],
                  "judge": "mock（仅用于注入剧本字段；归因结论只来自 node_trace 规则）",
                  "note": "口径与 metrics.attribution_accuracy 一致：首次异常轮的 root_layer vs injected_fault.layer"},
        "overall": {"numerator": hit, "denominator": total,
                    "rate": round(hit / total, 4) if total else None},
        "confusion": dict(sorted(confusion.items())),
        "cross_layer_mismatch": sum(v for k, v in confusion.items()
                                    if k.split("->")[0] != k.split("->")[1]),
        "per_run": rows,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="四层规则归因复算（mock 裁判，仅注入剧本字段）")
    ap.add_argument("--runs", default="data/runs_r5")
    ap.add_argument("--scenarios", default="data/scenarios_b3,data/scenarios",
                    help="逗号分隔；会自动并成一个临时目录（主批与 biz2 的剧本 id 不同）")
    ap.add_argument("--kb", default="config/knowledge_base_b3.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--out", default="output/metrics_r5_attrib_recheck")
    args = ap.parse_args(argv)

    payload = evaluate(args.runs, [x for x in args.scenarios.split(",") if x], args.kb, args.config)
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "attribution_accuracy.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    ov = payload["overall"]
    print(f"归因正确率（规则复算）{ov['numerator']}/{ov['denominator']} = {ov['rate']}")
    print("confusion:", payload["confusion"], "| 跨层误判:", payload["cross_layer_mismatch"])
    print("→", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
