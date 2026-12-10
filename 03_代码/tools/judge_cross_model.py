"""跨模型裁判一致性对照（回应「单模型、单温度无法区分模型特性」的批评）。

做法：同一批 30 条输入，deepseek-chat 与 deepseek-reasoner 各判一次（temperature=0），
比较两模型的 verdict 多重集一致率。
  - 一致率高 → 裁判判定不依赖特定模型怪癖，"单模型"批评不成立；
  - 一致率低 → 如实写明裁判结论的模型依赖度，并把分歧样本落盘供人工复核。
这是最小成本的跨模型证据（60 次调用），不改变主口径（主口径仍是 deepseek-chat）。

命令：
  python tools/judge_cross_model.py --out output/metrics/judge_cross_model.json
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from judge.stability import collect_inputs, _signature_verdict  # noqa: E402
from judge.llm_client import LLMClient                          # noqa: E402
from runner.runner import load_config, load_kb                  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="跨模型裁判一致性对照")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--sample", type=int, default=30)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--model-b", default="deepseek-reasoner")
    ap.add_argument("--out", default="output/metrics/judge_cross_model.json")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    cfg["llm"] = dict(cfg["llm"])
    cfg["llm"]["cache"] = False          # 对照实验必须真打网络
    kb = load_kb(args.kb)

    cfg_a = copy.deepcopy(cfg)
    cfg_b = copy.deepcopy(cfg)
    cfg_b["llm"]["model"] = args.model_b
    llm_a = LLMClient(cfg_a["llm"])
    llm_b = LLMClient(cfg_b["llm"])

    inputs = collect_inputs(args.runs, kb, args.sample, args.seed)
    agree = total = 0
    disagree = []
    n_err_a = n_err_b = 0
    for item in inputs:
        oa = llm_a.fact_check(item["agent_output"], kb)
        ob = llm_b.fact_check(item["agent_output"], kb)
        sa = _signature_verdict(oa)
        sb = _signature_verdict(ob)
        if oa is None:
            n_err_a += 1
        if ob is None:
            n_err_b += 1
        if oa is None or ob is None:
            continue          # 任一侧失败不计入（P-36 口径）
        total += 1
        if sa == sb:
            agree += 1
        else:
            disagree.append({
                "conversation_id": item["conversation_id"],
                "turn_index": item["turn_index"],
                "model_a": cfg_a["llm"]["model"], "verdicts_a": sa,
                "model_b": args.model_b, "verdicts_b": sb,
                "claims_a": [f"{f.claim[:50]}={f.verdict}" for f in (oa or [])],
                "claims_b": [f"{f.claim[:50]}={f.verdict}" for f in (ob or [])],
            })

    rate = round(agree / total, 4) if total else None
    payload = {
        "_meta": {
            "purpose": "回应「单模型裁判」批评：换模型后判定是否一致",
            "model_a": cfg_a["llm"]["model"], "model_b": args.model_b,
            "temperature": 0, "sample": len(inputs), "seed": args.seed,
            "n_compared": total, "n_err_a": n_err_a, "n_err_b": n_err_b,
            "note": ("主口径仍是 deepseek-chat；本实验只回答「裁判结论是否依赖特定模型」，"
                     "不改变任何已发布指标"),
        },
        "agreement": {"numerator": agree, "denominator": total, "rate": rate,
                      "definition": "两模型对同一输入的 verdict 多重集完全一致的比例"},
        "n_disagree": len(disagree),
        "disagree_samples": disagree[:20],
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"跨模型一致率: {agree}/{total} = {rate}  (model_a={cfg_a['llm']['model']}, "
          f"model_b={args.model_b}, 失败 A={n_err_a} B={n_err_b})")
    print("→", args.out)
    return 0


if __name__ == "__main__":
    main()
