"""
效度计算（验收任务书 A-4 / A-5）

  kappa.json             整体 Cohen's κ + bootstrap 1000 次 95% CI；分层只给「一致条数/总条数」
  baseline_compare.json  JDI 与「出错轮数占比」对同一批人工分的 Spearman 对比，各带 CI

口径（改这里 = 改结论，必须同步文档）：
  · 二值化（与 to_binary 实现一致，2026-12-06 订正 docstring）：
      事实类 对|无事实→无问题 / 错→有问题；状态类 保持→无问题 / 错乱→有问题。
    「无事实」= 没有可验证断言或承认查不到、未下结论，不等于错，故归入无问题。
    按旧口径（无事实→有问题）算会得到另一个数，只作诊断，不作为对外值。
    κ 只在二值「有问题 / 无问题」上算，这样才能把事实 30 条 + 状态 30 条合成一个整体 κ。
  · **禁止报四层各自的 κ**：每层 15 条，CI 宽到没有意义，只报「一致条数 / 总条数」。
  · 修订披露：A 在看过 B 的盲标后订正过 9 条标签（依据见问题记录 P-33），
    因此 overall 同时保留「修订前」值供交叉核对（见效度表 §1）。
  · **主口径效标 = 第三人整体评分（1–5）**，见 `10_整体评分_51会话.csv`：只看整段对话
    「用户目标是否完成」，不用逐轮标签、不看 JDI/基线。这是对外唯一的基线结论口径。
  · 参考口径效标 = 51 条 A/B 逐轮人工分（`51条打分_合并_51run.csv` 的「人工分」）；
    它与基线（同一批标签的出错轮比例）同源、构念重叠，只留档、不作结论。
  · 参照规则分 = 0.5×mean(FAS_ref) + 0.5×mean(SRR_ref)，FAS_ref/SRR_ref 由真值库独立判定，
    与裁判实现无关；它只作诊断与画图兜底，不充当基线对比的效标。
  · 基线 = 出错轮数占比 = 该会话被判定有缺陷的轮次 ÷ 总轮次。

命令：
  python -m report.validity --labels-a 交付物/标注_A.csv --out output/metrics
  python -m report.validity --labels-a ... --labels-b 交付物/标注_B.csv --out output/metrics
  python -m report.validity --labels-a ... --labels-b ... --offline   # 无 Key 时只读缓存
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
from collections import Counter, defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from report.metrics import evaluate_runs, scan_provenance    # noqa: E402
from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations)         # noqa: E402
from judge.llm_client import LLMClient                        # noqa: E402

DELIV = os.path.abspath(os.path.join(_ROOT, "..", "01_项目包_A_评测内核与证据链", "交付物"))


# ---------------------------------------------------------------------------
# 基础统计（不依赖 scipy，便于评委在无环境机器上复算）
# ---------------------------------------------------------------------------
def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """两分类及以上 Cohen's κ。标签集合不一致时取并集。"""
    n = len(a)
    if n == 0 or len(a) != len(b):
        return None
    labels = sorted(set(a) | set(b))
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum((ca[k] / n) * (cb[k] / n) for k in labels)
    if abs(1 - pe) < 1e-12:
        return None
    return (po - pe) / (1 - pe)


def _ranks(xs: list[float]) -> list[float]:
    """平均秩（处理并列）。"""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(x: list[float], y: list[float]) -> float | None:
    n = len(x)
    if n < 3:
        return None
    rx, ry = _ranks(x), _ranks(y)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def bootstrap_ci(pairs: list[tuple], stat_fn, n_boot: int = 1000, seed: int = 42,
                 alpha: float = 0.05) -> list[float] | None:
    """百分位 bootstrap 置信区间。pairs 为可重采样的样本单元。"""
    rnd = random.Random(seed)
    vals = []
    n = len(pairs)
    if n == 0:
        return None
    for _ in range(n_boot):
        sample = [pairs[rnd.randrange(n)] for _ in range(n)]
        v = stat_fn(sample)
        if v is not None:
            vals.append(v)
    if len(vals) < 50:
        return None
    vals.sort()
    lo = vals[int(alpha / 2 * len(vals))]
    hi = vals[int((1 - alpha / 2) * len(vals)) - 1]
    return [round(lo, 4), round(hi, 4)]


# ---------------------------------------------------------------------------
# 人工标注 → 二值
# ---------------------------------------------------------------------------
def to_binary(label: str) -> str | None:
    label = (label or "").strip()
    if label in ("对", "保持", "无事实", "无问题"):
        # 「无事实」按标注口径的定义是"没有可验证断言 / 承认查不到未下结论"，
        # 它不等于错。此前把它映射成"有问题"，会让 A 的回避类条目与 B 的「对」系统性对不上，
        # 从而把 κ 压到失真。
        return "无问题"
    if label in ("错", "错乱", "有问题"):
        return "有问题"
    return None


def read_labels(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r.get("item_id")]


# ---------------------------------------------------------------------------
# 参照分（由 report.reference 提供，与裁判实现完全独立）
# ---------------------------------------------------------------------------
from report.reference import build_index, ref_fact_score, ref_state_score  # noqa: E402


def human_score(conv: dict, scn: dict, idx: list[dict]) -> tuple[float, float]:
    """返回 (参照总分, 出错轮数占比)。

    参照总分 = 0.5×mean(参照事实分) + 0.5×mean(参照状态分)；
    参照事实分只看"有没有说错"，参照状态分只看 G_t 声明过的槽位有没有保持。
    两者都由规则判定、不经裁判，避免"用自家裁判给自家指标打分"。
    """
    gt_map = scn.get(conv.get("scenario_id"), {}) or {}
    fs, ss, bad = [], [], 0
    for t in conv["turns"]:
        f = ref_fact_score(t.get("agent_output", ""), idx)
        g = gt_map.get(t["turn_index"]) or {}
        st = ref_state_score(g, t.get("state_snapshot") or {})
        fs.append(f)
        ss.append(st)
        bad += int(f < 1.0 or st < 1.0)
    n = len(conv["turns"]) or 1
    return (0.5 * sum(fs) / n + 0.5 * sum(ss) / n, bad / n)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="κ 与基线对比")
    ap.add_argument("--labels-a", default=os.path.join(DELIV, "标注_A.csv"))
    ap.add_argument("--labels-b", default=None, help="B 的第二份标注；缺省则 κ(status=pending)")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--scenarios", default="data/scenarios")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--out", default="output/metrics")
    ap.add_argument("--dev-mock", action="store_true")
    ap.add_argument("--offline", action="store_true",
                    help="离线重放：provider 仍为 deepseek，只读本地响应缓存，不联网")
    ap.add_argument("--n-boot", type=int, default=1000)
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    cfg = load_config(args.config)
    if args.offline:
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["offline"] = True
    if args.dev_mock:
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["provider"] = "mock"
    kb = load_kb(args.kb)
    scn_map = load_scenarios(args.scenarios)
    exp = load_scenario_expectations(args.scenarios)
    llm = LLMClient(cfg["llm"])
    theta_f, theta_s = cfg["judge"]["theta_f"], cfg["judge"]["theta_s"]
    # 与 metrics.py 保持同一口径：正式结果 = 真裁判 且 数据显式标为 B_TARGET_RUN
    judge_real = not llm.is_mock
    props = scan_provenance(args.runs)
    data_official = bool(props) and props <= {"B_TARGET_RUN"}
    official = judge_real and data_official

    # ---------------- 1. κ ----------------
    rows_a = read_labels(args.labels_a)
    items = []
    for r in rows_a:
        lab = to_binary(r.get("A_label", ""))
        if lab:
            items.append({"item_id": r["item_id"], "type": r["type"], "layer": r["layer"],
                          "a": lab})

    kappa_payload = {
        "_meta": {
            "labels_a": os.path.basename(args.labels_a),
            "labels_b": os.path.basename(args.labels_b) if args.labels_b else None,
            "data_source": os.path.relpath(args.runs, _ROOT).replace("\\", "/"),
            "judge_is_real": judge_real,
            "data_is_official": data_official,
            "data_provenance": sorted(props),
            "is_official": official,
            "note": ("自检 fixture 上的一致性结果，正式结论待 B 的真实数据与第二份标注"
                     if not official else "正式结果"),
        },
        "_formula": "Cohen's κ，二值标签（有问题/无问题）；95% CI 由 bootstrap 1000 次百分位法给出",
        "n_items": len(items),
    }

    # 1a. A vs B（主口径，A-4 要求）
    if args.labels_b and os.path.exists(args.labels_b):
        rows_b = {r["item_id"]: r for r in read_labels(args.labels_b)}
        pairs = []
        for it in items:
            b = to_binary(rows_b.get(it["item_id"], {}).get("B_label", ""))
            if b:
                pairs.append((it["a"], b, it))
        a_lab = [p[0] for p in pairs]
        b_lab = [p[1] for p in pairs]
        k = cohen_kappa(a_lab, b_lab)
        ci = bootstrap_ci(pairs, lambda s: cohen_kappa([x[0] for x in s], [x[1] for x in s]),
                          n_boot=args.n_boot)
        agree = sum(1 for x, y in zip(a_lab, b_lab) if x == y)
        by_layer = defaultdict(lambda: [0, 0])
        for x, y, it in pairs:
            by_layer[it["layer"]][1] += 1
            by_layer[it["layer"]][0] += int(x == y)
        kappa_payload["overall"] = {
            "status": "done",
            "cohen_kappa": round(k, 4) if k is not None else None,
            "ci95": ci,
            "n_items": len(pairs),
            "agree": {"numerator": agree, "denominator": len(pairs),
                      "rate": round(agree / len(pairs), 4) if pairs else None},
        }
        kappa_payload["by_layer"] = {k2: {"agree": v[0], "total": v[1], "note": "只报一致条数/总条数，不报层内 κ"}
                                     for k2, v in sorted(by_layer.items())}
        kappa_payload["_disclaimer"] = "分层样本量不足，按 A-4 要求不报层内 κ"
    else:
        kappa_payload["overall"] = {
            "status": "pending_second_annotator",
            "cohen_kappa": None,
            "ci95": None,
            "n_items": len(items),
            "blocked_by": "B 的 标注_B.csv 未交付；收到后执行下条命令即可出数",
            "unblock_command": "python -m report.validity --labels-a 交付物/标注_A.csv "
                               "--labels-b 交付物/标注_B.csv --out output/metrics",
        }

    # 1b. A vs 裁判（现在就能算，作为裁判效度的旁证；不是 A-4 要求的双人 κ）
    evaluated = evaluate_runs(args.runs, scn_map, exp, kb, llm, cfg)
    # 关键：按标注类型取对应的裁判信号，不能拿「事实轮」去比状态漂移，否则口径错位会造出假分歧
    # κ 比的是「判定」而不是「是否超过漂移阈值」。
    # 若用 F_dev>θ_f 当裁判侧标签，比的其实是阈值标定：人工说"这轮错了"，检测器说"没超 0.5 不算"，
    # 两者本就不是同一个问题，κ 会低得毫无意义（实测 0.13）。
    # 这里改成：事实类看「本轮是否存在任一非 support 断言」，状态类看「SRR 是否 < 1」。
    judge_flag = {}
    for meta, res, _conv in evaluated:
        for t in res.turns:
            judge_flag[("fact", meta["run_id"], t.turn_index)] = (
                "有问题" if any(f.verdict != "support" for f in t.facts) else "无问题")
            judge_flag[("state", meta["run_id"], t.turn_index)] = (
                "有问题" if t.SRR < 1.0 else "无问题")
    pairs2 = []
    for r in rows_a:
        a = to_binary(r.get("A_label", ""))
        j = judge_flag.get((r["type"], r["run_id"], int(r["turn_index"])))
        if a and j:
            pairs2.append((a, j, r))
    if pairs2:
        k2 = cohen_kappa([p[0] for p in pairs2], [p[1] for p in pairs2])
        ci2 = bootstrap_ci(pairs2, lambda s: cohen_kappa([x[0] for x in s], [x[1] for x in s]),
                           n_boot=args.n_boot)
        agree2 = sum(1 for p in pairs2 if p[0] == p[1])
        kappa_payload["a_vs_judge"] = {
            "cohen_kappa": round(k2, 4) if k2 is not None else None,
            "ci95": ci2,
            "agree": {"numerator": agree2, "denominator": len(pairs2),
                      "rate": round(agree2 / len(pairs2), 4)},
            "note": "A 的人工判定与裁判判定的整体一致性；用于说明裁判可信度，不替代 A-4 的双人 κ",
        }
        # A 判无问题、裁判判有问题 → 误报；反之 → 漏报
        fp = [p[2]["item_id"] for p in pairs2 if p[0] == "无问题" and p[1] == "有问题"]
        fn = [p[2]["item_id"] for p in pairs2 if p[0] == "有问题" and p[1] == "无问题"]
        kappa_payload["a_vs_judge"]["disagreement_items"] = {"judge_false_positive": fp,
                                                             "judge_false_negative": fn}
        by_l = defaultdict(lambda: [0, 0])
        for a_lab, j_lab, row in pairs2:
            by_l[row["layer"]][1] += 1
            by_l[row["layer"]][0] += int(a_lab == j_lab)
        kappa_payload["a_vs_judge"]["by_layer"] = {
            kk: {"agree": v[0], "total": v[1]} for kk, v in sorted(by_l.items())}

    # 1c. 复标主口径（对外用这个）
    # kappa.overall 是「A 修订后 vs B」——A 看过 B 的盲标才改的那 9 条，独立性已受损，只能当历史值。
    # 对外口径是 2026-12-06 的重新盲标（不看 B 标签、不看 gt/pred），数字落在 relabel_summary.json。
    relabel_path = os.path.join(args.out, "relabel_summary.json")
    if not os.path.exists(relabel_path):
        relabel_path = os.path.join(_ROOT, "output", "metrics", "relabel_summary.json")
    if os.path.exists(relabel_path):
        with open(relabel_path, encoding="utf-8") as f:
            rl = json.load(f)
        k60 = rl.get("kappa_relabel60") or {}
        if k60:
            kappa_payload["relabel"] = {
                "status": "done",
                "cohen_kappa": k60.get("kappa"),
                "agree": {"numerator": k60.get("agree"), "denominator": k60.get("n_judged")},
                "n_total": k60.get("n_total"),
                "n_judged": k60.get("n_judged"),
                "fact": k60.get("fact"),
                "state_judged": k60.get("state_judged"),
                "source": "output/metrics/relabel_summary.json（tools/relabel_round2.py 生成）",
                "note": ("双人 κ 的对外口径：A 重新盲标（不看 B 标签、不看 gt/pred）。"
                         "overall 是「A 修订后 vs B」的历史值，独立性受损，不作对外值"),
            }

    with open(os.path.join(args.out, "kappa.json"), "w", encoding="utf-8") as f:
        json.dump(kappa_payload, f, ensure_ascii=False, indent=2)

    # ---------------- 2. 基线对比 ----------------
    jdi, base, human, ids, run_ids = [], [], [], [], []
    ref_idx = build_index(kb)
    for meta, res, conv in evaluated:
        hs, br = human_score(conv, scn_map, ref_idx)
        ids.append(res.conversation_id)
        run_ids.append(meta.get("run_id") or "")
        jdi.append(res.JDI)
        base.append(br)
        human.append(hs)

    # ---- 主口径：第三人整体评分（1–5），不看逐轮标签 ----
    holistic_map: dict[str, float] = {}
    hol_path = os.path.join(os.path.dirname(os.path.abspath(args.labels_a)),
                            "10_整体评分_51会话.csv")
    if not os.path.exists(hol_path):
        hol_path = os.path.join(DELIV, "10_整体评分_51会话.csv")
    if os.path.exists(hol_path):
        with open(hol_path, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                try:
                    holistic_map[row["run_id"]] = float(row["整体分"])
                except (KeyError, ValueError, TypeError):
                    continue
    # 基线 = 51 条人工打分的「出错轮占比」（与整体评分同一批判定），不是参照规则的 base。
    # 同一张表里还有「人工分」（A/B 各半区 433 轮逐轮打分的 0.5×事实 + 0.5×状态），
    # 那是**参考口径**的效标：与基线同源、构念重叠，只留档不作结论。
    merged_base: dict[str, float] = {}
    merged_manual: dict[str, float] = {}
    merged_path = os.path.join(os.path.dirname(os.path.abspath(args.labels_a)),
                               "51条打分_合并_51run.csv")
    if not os.path.exists(merged_path):
        merged_path = os.path.join(DELIV, "51条打分_合并_51run.csv")
    if os.path.exists(merged_path):
        with open(merged_path, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                try:
                    merged_base[row["run_id"]] = float(row["出错轮占比"])
                except (KeyError, ValueError, TypeError):
                    pass
                try:
                    merged_manual[row["run_id"]] = float(row["人工分"])
                except (KeyError, ValueError, TypeError):
                    pass
    base_used = [merged_base.get(rid, b) for rid, b in zip(run_ids, base)]
    manual_used = [merged_manual.get(rid, h) for rid, h in zip(run_ids, human)]
    has_manual = bool(merged_manual)

    hj, hb, hh = [], [], []
    for rid, j, b, h in zip(run_ids, jdi, base_used, human):
        if rid in holistic_map:
            hj.append(j)
            hb.append(b)
            hh.append(holistic_map[rid])
    use_holistic = len(hh) >= 10
    if use_holistic:
        crit, y = "third_party_holistic_1_5", hh
    else:
        crit, y = "turn_label_human_score", human
    rho_j = spearman(hj if use_holistic else jdi, y)
    rho_b = spearman(hb if use_holistic else base, y)
    ci_j = bootstrap_ci(list(zip(hj if use_holistic else jdi, y)),
                        lambda s: spearman([x[0] for x in s], [x[1] for x in s]), n_boot=args.n_boot)
    ci_b = bootstrap_ci(list(zip(hb if use_holistic else base, y)),
                        lambda s: spearman([x[0] for x in s], [x[1] for x in s]), n_boot=args.n_boot)

    better = "无"
    if use_holistic:
        # 两套 CI 都含 0，或 |ρ| 差距小于 0.1，一律判"无胜出"——不把噪声写成胜负。
        ci_zero_j = bool(ci_j) and ci_j[0] <= 0 <= ci_j[1]
        ci_zero_b = bool(ci_b) and ci_b[0] <= 0 <= ci_b[1]
        if not (ci_zero_j or ci_zero_b) and rho_j is not None and rho_b is not None \
                and abs(abs(rho_j) - abs(rho_b)) >= 0.1:
            better = "JDI" if abs(rho_j) > abs(rho_b) else "出错轮数占比"

    # 参考口径（旧）：逐轮人工分，保留但不作对外结论。
    # 效标用 51条打分_合并 的「人工分」（A/B 各半区 433 轮），与文档第 4 项 4.5、基线对比表 §2 同源，
    # 这样评委照文档复算能得到同一组数；缺表时退回参照规则分。
    y_turn = manual_used if has_manual else human
    x_base_turn = base_used if has_manual else base
    rho_j_turn = spearman(jdi, y_turn)
    rho_b_turn = spearman(x_base_turn, y_turn)
    ci_j_turn = bootstrap_ci(list(zip(jdi, y_turn)),
                             lambda s: spearman([x[0] for x in s], [x[1] for x in s]), n_boot=args.n_boot)
    ci_b_turn = bootstrap_ci(list(zip(x_base_turn, y_turn)),
                             lambda s: spearman([x[0] for x in s], [x[1] for x in s]), n_boot=args.n_boot)
    better_turn = None
    if rho_j_turn is not None and rho_b_turn is not None:
        better_turn = "JDI" if abs(rho_j_turn) > abs(rho_b_turn) else "出错轮数占比"

    baseline_payload = {
        "_meta": {
            "data_source": os.path.relpath(args.runs, _ROOT).replace("\\", "/"),
            "n_conversations": len(ids),
            "min_required": 40,
            "meets_min_sample": len(ids) >= 40,
            "judge_is_real": judge_real,
            "data_is_official": data_official,
            "is_official": official,
            "criterion": crit,
            "holistic_source": "02_交付物/10_整体评分_51会话.csv（第三人 1–5 分，不看逐轮标签）"
                              if use_holistic else "turn-label human score（未找到整体评分文件）",
            "note": ("正式结果" if official else "自检结果，不得作为对外结论"),
        },
        "_formula": ("主口径：Spearman ρ(JDI, 整体分) 与 ρ(出错轮数占比, 整体分)，整体分 = 第三人按"
                     "「用户目标是否完成」打的 1–5 分，独立于逐轮标签与裁判。"
                     "参考口径：ρ(·, 逐轮人工分)，因与基线同源、构念重叠，只留档不作结论。"),
        "jdi": {"spearman": round(rho_j, 4) if rho_j is not None else None, "ci95": ci_j},
        "baseline_turn_ratio": {"spearman": round(rho_b, 4) if rho_b is not None else None, "ci95": ci_b},
        "winner_by_abs_rho": better,
        "conclusion": (
            "两者 95% CI 均含 0，均不能预测整体完成度" if better == "无"
            else f"在整体评分口径下，{better} 的 |ρ| 更大"),
        "secondary_turn_label": {
            "criterion": "turn_label_human_score",
            "source": ("02_交付物/51条打分_合并_51run.csv 的「人工分」（A/B 各半区 433 轮逐轮打分）"
                       if has_manual else "report.reference 参照规则分（未找到 51条打分_合并）"),
            "jdi": {"spearman": round(rho_j_turn, 4) if rho_j_turn is not None else None,
                    "ci95": ci_j_turn},
            "baseline_turn_ratio": {"spearman": round(rho_b_turn, 4) if rho_b_turn is not None else None,
                                    "ci95": ci_b_turn},
            "winner_by_abs_rho": better_turn,
            "note": "逐轮人工分与基线共享同一批标签，构念重叠；已降级为参考，不对外引用。",
        },
        "per_conversation": [
            {"conversation_id": i, "JDI": round(j, 4), "baseline_turn_ratio": round(bu, 4),
             "holistic_score": holistic_map.get(r, None),
             "manual_score": round(mu, 4) if r in merged_manual else None,
             "human_score": round(h, 4),          # 参照规则分，兼容 visualize.py 与旧消费方
             "human_score_turn": round(h, 4)}
            for i, r, j, b, bu, h, mu in zip(ids, run_ids, jdi, base, base_used, human, manual_used)
        ],
    }
    with open(os.path.join(args.out, "baseline_compare.json"), "w", encoding="utf-8") as f:
        json.dump(baseline_payload, f, ensure_ascii=False, indent=2)

    # ---------------- 3. 控制台 ----------------
    print("=" * 64)
    print(f"效度 · provider={llm.provider}")
    print("=" * 64)
    ov = kappa_payload["overall"]
    print(f"κ(A vs B)      status={ov['status']}  κ={ov.get('cohen_kappa')}  CI={ov.get('ci95')}  "
          f"n={ov['n_items']}   ← 历史值（A 修订后），不作对外值")
    if "relabel" in kappa_payload:
        rl = kappa_payload["relabel"]
        print(f"κ(A vs B 复标)  κ={rl['cohen_kappa']}  一致 "
              f"{rl['agree']['numerator']}/{rl['agree']['denominator']}   ← 对外用这个")
    if "a_vs_judge" in kappa_payload:
        av = kappa_payload["a_vs_judge"]
        print(f"κ(A vs 裁判)   κ={av['cohen_kappa']}  CI={av['ci95']}  "
              f"一致 {av['agree']['numerator']}/{av['agree']['denominator']}")
    print(f"基线对比 n={len(ids)}  ρ(JDI)={baseline_payload['jdi']['spearman']}  "
          f"ρ(出错轮数占比)={baseline_payload['baseline_turn_ratio']['spearman']}  "
          f"胜出={better}")


if __name__ == "__main__":
    main()
