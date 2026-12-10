"""把多次稳定性实验汇成一个可对外引用的数。

为什么要汇总而不是挑一次：单次 150 次调用的结果会在 0.90–0.93 之间摆动，
只报最好的那次等于把实验当成选美。这里按**合并口径**给一个点估计，
同时把每次的结果与区间一并落盘。

输入：output/metrics/stability_run{1..N}.json
输出：output/metrics/judge_stability.json（单一真源，供 build_all 消费）
"""
import glob
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
METRICS = os.path.join(ROOT, "output", "metrics")


def _has_judge_error(d: dict) -> bool:
    """P-36 防线：含裁判调用失败的实验不得进合并（失败签名会伪装成完美一致）。"""
    if (d.get("_meta") or {}).get("n_judge_error_repeats", 0):
        return True
    return any(s.get("modal_verdicts") == "<JUDGE_ERROR>"
               for s in d.get("per_sample", []))


def main() -> None:
    files = sorted(glob.glob(os.path.join(METRICS, "stability_run*.json")))
    if not files:
        raise SystemExit("没有 stability_run*.json，先跑 judge.stability")

    kept, skipped = [], []
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        (kept if not _has_judge_error(d) else skipped).append((f, d))
    for f, _ in skipped:
        print(f"⚠️ 剔除含裁判错误的实验：{os.path.basename(f)}")
    if not kept:
        raise SystemExit("所有实验都含裁判调用失败，无可合并数据；请在限流解除后重跑")
    runs = [d for _, d in kept]
    n_input = len(files)
    num = sum(d["agreement"]["numerator"] for d in runs)
    den = sum(d["agreement"]["denominator"] for d in runs)
    snum = sum(d["agreement_strict"]["numerator"] for d in runs)
    sden = sum(d["agreement_strict"]["denominator"] for d in runs)
    rates = [d["agreement"]["rate"] for d in runs]

    base = dict(runs[0])
    base["agreement"] = {
        "numerator": num,
        "denominator": den,
        "rate": round(num / den, 4),
        "threshold": 0.95,
        "passed": (num / den) >= 0.95,
        "definition": "同一输入重复 5 次，verdict 多重集与多数一致的次数占比（多次实验合并口径）",
        "pooled_from": len(runs),
        "per_run_rates": [round(r, 4) for r in rates],
        "range": [round(min(rates), 4), round(max(rates), 4)],
        "mean_of_runs": round(sum(rates) / len(rates), 4),
    }
    base["agreement_strict"] = {
        "numerator": snum,
        "denominator": sden,
        "rate": round(snum / sden, 4),
        "note": "严格口径：连 claim 原文切片也一致才算一致；低于主口径属正常，差值反映切分稳定性",
    }
    base["_meta"] = dict(base.get("_meta") or {})
    base["_meta"]["aggregation"] = (
        f"由 {len(runs)}/{n_input} 次独立实验（每次 sample=30、repeat=5）合并："
        "分子分母各自求和，不取单次最好值"
        + (f"；已剔除 {len(skipped)} 次含裁判调用失败的实验" if skipped else ""))
    base["_meta"]["valid_for_claim"] = True
    base["_meta"]["passed"] = num / den >= 0.95

    out = os.path.join(METRICS, "judge_stability.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    print(f"合并 {len(runs)} 次：{num}/{den} = {num/den:.4f}"
          f"（区间 {min(rates):.4f}–{max(rates):.4f}）→ {out}")


if __name__ == "__main__":
    main()
