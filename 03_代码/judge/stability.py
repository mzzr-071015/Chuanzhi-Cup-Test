"""
裁判稳定性实验（验收任务书 A-1：同一输入跑 5 次，判定一致率 ≥95%）

做法：
  1) 从运行记录里抽 N 条「带事实陈述」的回复作为固定输入（seed 固定，可复现）；
  2) 每条输入独立调用裁判 R 次（temperature=0）；
  3) 逐条 claim 取众数判定，一致率 = 与各次判定一致的对数 ÷ (样本数 × 次数)；
  4) 输出 judge_stability.json：一致率 + 分母 + 不一致样本列表。

⚠️ 口径说明（写进 json 的 note 字段，别漏）：
   provider=mock 时裁判是确定性启发式，一致率必然 100%，这个数**不构成证据**，
   valid_for_claim 会置 false。只有 provider=deepseek 的那次结果才能用于 A-1。

命令：
  python -m judge.stability --runs samples/runs_v2 --sample 20 --repeat 5 --out output/metrics/judge_stability.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import random
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from judge.llm_client import LLMClient                     # noqa: E402
from runner.runner import load_config, load_kb, load_logs  # noqa: E402


_COVERAGE = re.compile(r"未收录|没有收录|未检索到|查不到|无法确认|没有返回")


def _signature_strict(facts) -> str:
    """严格签名：claim 原文 + verdict。会把「切分粒度」的差异也算成不一致。"""
    if facts is None:
        return "<JUDGE_ERROR>"
    parts = [f"{f.claim.strip()}::{f.verdict}" for f in facts]
    return "|".join(parts) if parts else "<NO_CLAIM>"


def _signature_verdict(facts) -> str:
    """
    判定签名：只取 verdict 的多重集（排序后拼接）。

    这是「判定一致率」的主口径——A-1 要的是"同一个输入判定是否一致"，
    而不是"每次切出来的 claim 字符串是否一字不差"。切分差异不改变结论时不应算作不一致；
    但若一次判 1 条 contradict、另一次判 2 条，多重集不同，仍会被判为不一致。
    """
    if facts is None:
        return "<JUDGE_ERROR>"
    verdicts = sorted(f.verdict for f in facts)
    return "|".join(verdicts) if verdicts else "<NO_CLAIM>"


def collect_inputs(runs_dir: str, kb: dict, sample: int, seed: int) -> list[dict]:
    """抽取「含知识库主题词的回复」作为稳定性输入。"""
    topics = set()
    for f in kb.values():
        topics.update(f.get("keywords", []))
    cands = []
    for conv in load_logs(runs_dir, recursive=True):
        for t in conv["turns"]:
            out = t.get("agent_output", "")
            if any(k in out for k in topics):
                cands.append({"conversation_id": conv["conversation_id"],
                              "turn_index": t["turn_index"],
                              "agent_output": out})
    rnd = random.Random(seed)
    rnd.shuffle(cands)
    return cands[:sample]


def main(argv=None):
    ap = argparse.ArgumentParser(description="裁判稳定性实验")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--sample", type=int, default=20)
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--dev-mock", action="store_true")
    ap.add_argument("--temperature", type=float, default=None,
                    help="覆盖 config 的 judge 温度；仅用于鲁棒性补充实验，主口径仍以 config 为准")
    ap.add_argument("--out", default="output/metrics/judge_stability.json")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    cfg["llm"] = dict(cfg["llm"])
    if args.dev_mock:
        cfg["llm"]["provider"] = "mock"
    if args.temperature is not None:
        cfg["llm"]["temperature"] = args.temperature
    # 稳定性实验必须每次真的打网络：命中缓存会让「重复 5 次」变成「读 5 次同一个结果」，
    # 一致率必然是 100%，实验失去意义。
    cfg["llm"]["cache"] = False
    kb = load_kb(args.kb)
    llm = LLMClient(cfg["llm"])

    inputs = collect_inputs(args.runs, kb, args.sample, args.seed)
    rows, disagree = [], []
    # 两个口径同时算：verdict（主）与 strict（诊断用，暴露切分漂移）
    v_agree = v_total = 0
    s_agree = s_total = 0
    n_strict_only = 0
    # 按「回复是否含覆盖类断言（未收录/无法确认…）」分两组统计：
    # 抖动是否集中在某一类回复上，这是能直接指向改进方向的信息。
    grp = {"with_coverage": [0, 0], "without_coverage": [0, 0]}
    n_judge_error_repeats = 0     # 裁判调用失败（限流/网络）的重复次数
    n_errored_samples = 0         # 含至少一次失败的样本数
    for item in inputs:
        outs = [llm.fact_check(item["agent_output"], kb) for _ in range(args.repeat)]
        n_err = sum(1 for o in outs if o is None)
        if n_err:
            # 裁判失败的重复绝不能计入一致率：5 次全败时 <JUDGE_ERROR> 签名
            # 也会构成"完美一致"（P-36，实测 run4/5 假 1.0 即此因）。
            # 整条样本剔除出分子分母，单独计数；有失败的结果不得用于 A-1 结论。
            n_judge_error_repeats += n_err
            n_errored_samples += 1
            rows.append({
                "conversation_id": item["conversation_id"],
                "turn_index": item["turn_index"],
                "runs": len(outs),
                "judge_error_repeats": n_err,
                "excluded_from_agreement": True,
            })
            continue
        vsigs = [_signature_verdict(o) for o in outs]
        ssigs = [_signature_strict(o) for o in outs]

        vmode, vn = Counter(vsigs).most_common(1)[0]
        smode, sn = Counter(ssigs).most_common(1)[0]
        v_total += len(vsigs); v_agree += vn
        s_total += len(ssigs); s_agree += sn

        has_cov = bool(_COVERAGE.search(item["agent_output"] or ""))
        g = grp["with_coverage" if has_cov else "without_coverage"]
        g[0] += vn
        g[1] += len(vsigs)

        v_stable = vn == len(vsigs)
        s_stable = sn == len(ssigs)
        if v_stable and not s_stable:
            n_strict_only += 1        # 判定一致、切分不一致
        if not v_stable:
            disagree.append({
                "conversation_id": item["conversation_id"],
                "turn_index": item["turn_index"],
                "agent_output": item["agent_output"],
                "distinct_verdicts": {k: v for k, v in Counter(vsigs).items()},
                "distinct_outputs": {k: v for k, v in Counter(ssigs).items()},
            })
        rows.append({
            "conversation_id": item["conversation_id"],
            "turn_index": item["turn_index"],
            "runs": len(vsigs),
            "verdict_modal_share": round(vn / len(vsigs), 4),
            "verdict_stable": v_stable,
            "strict_modal_share": round(sn / len(ssigs), 4),
            "strict_stable": s_stable,
            "modal_verdicts": vmode,
            "has_coverage_claim": has_cov,
        })

    payload = {
        "_meta": {
            "judge_provider": llm.provider,
            "judge_model": llm.model,
            "temperature": cfg["llm"].get("temperature"),
            "sample_size": len(inputs),
            "repeat": args.repeat,
            "seed": args.seed,
            "data_source": os.path.relpath(args.runs, _ROOT).replace("\\", "/"),
            "n_judge_error_repeats": n_judge_error_repeats,
            "n_errored_samples": n_errored_samples,
            "valid_for_claim": not llm.is_mock and n_judge_error_repeats == 0,
            "note": ("mock 裁判为确定性启发式，一致率恒为 100%，不能作为 A-1 证据；"
                     "A-1 须用 provider=deepseek 重跑本命令"
                     if llm.is_mock else
                     ("真实模型结果"
                      if n_judge_error_repeats == 0 else
                      f"含 {n_judge_error_repeats} 次裁判调用失败（已剔除，不进分子分母），"
                      "本结果不得用于 A-1 结论，请在限流解除后重跑")),
            "reproduce": (f"python -m judge.stability --runs samples/runs_v2 --sample {args.sample} "
                          f"--repeat {args.repeat} --seed {args.seed} "
                          f"{('--temperature ' + str(args.temperature)) if args.temperature is not None else ''}"
                          f"--out {args.out}").rstrip() + ("" if args.temperature is None else "  # 鲁棒性补充实验"),
        },
        "_formula": ("主口径（verdict 一致率）= 与多数「verdict 多重集」一致的次数 ÷ (样本数 × 重复次数)；"
                     "诊断口径（strict）= 连 claim 原文切片也完全一致才算一致"),
        "agreement": {
            "numerator": v_agree,
            "denominator": v_total,
            "rate": round(v_agree / v_total, 4) if v_total else None,
            "threshold": 0.95,
            "passed": (v_agree / v_total) >= 0.95 if v_total else None,
            "definition": "同一输入重复 R 次，verdict 多重集与多数一致的次数占比",
        },
        "agreement_strict": {
            "numerator": s_agree,
            "denominator": s_total,
            "rate": round(s_agree / s_total, 4) if s_total else None,
            "note": "严格口径，把 claim 切分粒度差异也算作不一致；低于主口径属正常，"
                    "差值反映切分稳定性",
        },
        "n_verdict_stable_but_split_unstable": n_strict_only,
        "agreement_by_coverage": {
            "with_coverage": {
                "numerator": grp["with_coverage"][0],
                "denominator": grp["with_coverage"][1],
                "rate": round(grp["with_coverage"][0] / grp["with_coverage"][1], 4)
                        if grp["with_coverage"][1] else None,
            },
            "without_coverage": {
                "numerator": grp["without_coverage"][0],
                "denominator": grp["without_coverage"][1],
                "rate": round(grp["without_coverage"][0] / grp["without_coverage"][1], 4)
                        if grp["without_coverage"][1] else None,
            },
            "note": ("按回复是否含「未收录/没有收录/无法确认/查不到」分组。"
                     "若抖动集中在 with_coverage，说明问题出在覆盖类断言的条数判定，"
                     "而不是事实判定的稳定性"),
        },
        "n_unstable_samples": len(disagree),
        "unstable_samples": disagree,
        "per_sample": rows,
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"sample={len(inputs)} repeat={args.repeat} "
          f"verdict_agree={payload['agreement']['rate']} "
          f"({payload['agreement']['numerator']}/{payload['agreement']['denominator']}) "
          f"strict={payload['agreement_strict']['rate']} "
          f"unstable={len(disagree)} provider={llm.provider}")
    if n_judge_error_repeats:
        print(f"⚠️ 裁判调用失败 {n_judge_error_repeats} 次（{n_errored_samples} 条样本已剔除），"
              "本结果不得用于 A-1 结论；请在限流解除后重跑")
    if llm.is_mock:
        print("⚠️ provider=mock 的稳定性数字不构成 A-1 证据（确定性启发式必然 100%）")
    return payload


if __name__ == "__main__":
    main()
