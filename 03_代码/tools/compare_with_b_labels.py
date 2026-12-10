"""用 B 的 60 条独立标注做两件事：

1. 检出率的对外验证（轮级）：A 的检测器 vs B 人工判读，算混淆矩阵、精确率/召回率与 κ。
2. 基线对比的独立效标（会话级）：B 的逐轮缺陷率不经过 A 的裁判与参照分，
   用它作为独立标准，重算 JDI 与「出错轮数占比」的秩相关。

为什么需要这一步：A-5 的原有困境是「参照分」和「基线」由同一批逐轮判定构造，构念重叠。
B 的标注来自另一条路径（B 自己读原文 + 对照知识库），因此可以用它打破同源自证。
产出：output/metrics/b_label_check.json + 控制台摘要。
"""
import csv
import json
import os
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

B_CSV = os.path.join(ROOT, "..", "AB_整合_20261205", "B_智能体与数据",
                     "data", "exports", "标注_B.csv")
OUT = os.path.join(ROOT, "output", "metrics", "b_label_check.json")
THETA = 0.5


def spearman(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None

    def rank(v):
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2 + 1
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r

    rx, ry = rank(xs), rank(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    n = len(a)
    if n == 0:
        return None
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb.get(k, 0) for k in ca) / (n * n)
    if pe >= 1:
        return None
    return (po - pe) / (1 - pe)


def load_conv(scn: str, rep: str) -> dict | None:
    # 结果文件名去掉了 scenario_ 前缀：conv_retrieval_01_clean_r1.json
    short = scn.replace("scenario_", "")
    p = os.path.join(ROOT, "output", f"conv_{short}_clean_r{rep}.json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    rows = list(csv.DictReader(open(B_CSV, encoding="utf-8-sig")))
    turn_rows, missed = [], 0
    per_conv_b = defaultdict(lambda: [0, 0])       # conv -> [缺陷数, 标注数]

    for r in rows:
        scn, rep, turn = r["场景ID"], r["重复"].replace("r", ""), int(r["轮次"])
        conv = load_conv(scn, rep)
        if conv is None:
            missed += 1
            continue
        t = next((x for x in conv["turns"] if x["turn_index"] == turn), None)
        if t is None:
            missed += 1
            continue
        b_def = r["是否缺陷"].strip() == "是"
        a_flag = (t["F_dev"] > THETA) or (t["S_dev"] > THETA)
        turn_rows.append({
            "item_id": r["样本ID"], "conversation_id": conv["conversation_id"],
            "scenario_id": scn, "repeat": rep, "turn": turn,
            "b_defect": b_def, "b_layer": (r["主失效层"] if b_def else "无"),
            "a_flag": a_flag, "a_layer": t.get("root_layer") or "unknown",
            "F_dev": round(t["F_dev"], 4), "S_dev": round(t["S_dev"], 4),
            "has_trace_anomaly": bool(t.get("layer_anomalies")),
        })
        per_conv_b[conv["conversation_id"]][1] += 1
        per_conv_b[conv["conversation_id"]][0] += int(b_def)

    tp = sum(1 for x in turn_rows if x["b_defect"] and x["a_flag"])
    fp = sum(1 for x in turn_rows if not x["b_defect"] and x["a_flag"])
    fn = sum(1 for x in turn_rows if x["b_defect"] and not x["a_flag"])
    tn = sum(1 for x in turn_rows if not x["b_defect"] and not x["a_flag"])
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    f1 = (2 * prec * rec / (prec + rec)) if (prec and rec) else None
    kappa = cohen_kappa(["缺陷" if x["b_defect"] else "无缺陷" for x in turn_rows],
                        ["缺陷" if x["a_flag"] else "无缺陷" for x in turn_rows])

    # 层一致：只比双方都判「有问题」的条目
    both = [x for x in turn_rows if x["b_defect"] and x["a_flag"] and x["b_layer"] != "无"]
    layer_hit = sum(1 for x in both if x["a_layer"] == x["b_layer"])
    layer_conf = defaultdict(lambda: Counter())
    for x in both:
        layer_conf[x["b_layer"]][x["a_layer"]] += 1

    # ---- 会话级：用 B 的缺陷率当独立效标 ----
    per_conv_jdi = {}
    for cid in per_conv_b:
        conv = next((load_conv(x["scenario_id"], x["repeat"])
                     for x in turn_rows if x["conversation_id"] == cid), None)
        if conv:
            per_conv_jdi[cid] = conv["JDI"]
    bc_path = os.path.join(ROOT, "output", "metrics", "baseline_compare.json")
    base_map = {}
    if os.path.exists(bc_path):
        with open(bc_path, encoding="utf-8") as f:
            bc = json.load(f)
        for row in bc.get("per_conversation", []):
            base_map[row["conversation_id"]] = row["baseline_turn_ratio"]

    cids = [c for c in per_conv_b if c in per_conv_jdi and c in base_map]
    b_rate = [per_conv_b[c][0] / per_conv_b[c][1] for c in cids]
    jdi = [per_conv_jdi[c] for c in cids]
    baseline = [base_map[c] for c in cids]
    rho_jdi = spearman(jdi, b_rate)
    rho_base = spearman(baseline, b_rate)

    payload = {
        "_meta": {
            "source": "B 的 data/exports/标注_B.csv（60 条逐轮独立标注）",
            "purpose": "① 轮级检出对外验证；② 会话级基线对比的独立效标",
            "n_turns": len(turn_rows),
            "n_conversations": len(cids),
            "theta": THETA,
            "missed": missed,
            "note": ("B 的标注与 A 的裁判、参照分完全独立：B 依据自己读原文 + 对照知识库判定。"
                     "但它由被测方给出，不是第三方，只能作旁证，不能替代 A 的人工标注。"),
        },
        "turn_level": {
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": round(prec, 4) if prec is not None else None,
            "recall": round(rec, 4) if rec is not None else None,
            "f1": round(f1, 4) if f1 else None,
            "kappa_a_flag_vs_b": round(kappa, 4) if kappa is not None else None,
            "agreement": f"{tp + tn}/{len(turn_rows)}",
        },
        "layer_agreement": {
            "n_both_flagged": len(both),
            "agree": layer_hit,
            "confusion": {k: dict(v) for k, v in layer_conf.items()},
        },
        "conversation_level": {
            "criterion": "B 的逐轮缺陷率（缺陷轮数 ÷ 该会话被 B 标注的轮数）",
            "rho_jdi": round(rho_jdi, 4) if rho_jdi is not None else None,
            "rho_baseline": round(rho_base, 4) if rho_base is not None else None,
            "winner_by_abs_rho": (
                "JDI" if rho_jdi is not None and rho_base is not None
                and abs(rho_jdi) > abs(rho_base) else "出错轮数占比"),
        },
        "turns": turn_rows,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"[轮级] TP={tp} FP={fp} FN={fn} TN={tn} "
          f"精确率={prec:.3f} 召回率={rec:.3f} κ={kappa:.3f}" if prec and rec else "[轮级] 数据不足")
    print(f"[层一致] {layer_hit}/{len(both)}")
    print(f"[会话级] n={len(cids)} ρ(JDI)={rho_jdi} ρ(基线)={rho_base}")
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
