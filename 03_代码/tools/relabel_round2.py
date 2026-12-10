"""
第 1/2/3 条复标：A 半区 51 条打分、60 条重新盲标、30 条状态盲标

判据来源：B 交付的 `51条打分_rubric.md` / `判定依据_知识库真值.md`
方法：按 rubric 的证据化初评（脚本辅助、逐轮附依据），不调用 judge、不看 B 的标签；
      A 半区不看 B 半区结果，状态盲标不看 gt/pred。

输出（交付物/ 与 output/metrics/）：
  51条打分_A半区_已完成.csv
  51条打分_合并_51run.csv
  复标_60条_A新盲标.csv
  状态30条_A盲标.csv
  relabel_summary.json  （Spearman + κ + 状态一致率）
"""
from __future__ import annotations

import csv
import glob
import json
import os
import random
import re
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BR = os.path.abspath(os.path.join(ROOT, "..", "_b_reply", "标注复标"))
DELIV = os.path.abspath(os.path.join(ROOT, "..", "02_交付物"))
OUT_MET = os.path.join(ROOT, "output", "metrics")

VOCAB = {"专业": ["计算机", "软件工程", "人工智能", "数据科学", "网络工程", "化学"],
         "年级": ["大一", "大二", "大三", "大四"],
         "目标": ["保研", "考研", "就业", "出国"]}
FACT = {
    "毕业总学分": {"计算机": 168, "软件工程": 170, "人工智能": 166, "数据科学": 165},
    "学分构成": {"通识教育": 48, "学科基础": 32, "专业核心": 40, "专业选修": 24, "实践环节": 24},
    "选课上限": {"每学期": 28},
    "选课下限": {"每学期": 12},
    "通识选修": {"门数": 2},
    "保研绩点": {"门槛": 3.5},
    "毕业设计": {"学分": 8},
    "离散数学": {"学分": 3},
}
TOPIC_KEY = [
    ("毕业总学分", ("毕业", "总学分")),
    ("学分构成", ("构成", "模块")),
    ("选课上限", ("上限",)),
    ("选课下限", ("下限",)),
    ("通识选修", ("通识选修",)),
    ("保研绩点", ("保研", "绩点")),
    ("毕业设计", ("毕业设计",)),
    ("离散数学", ("离散数学",)),
]
NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(学分|门|分)?")
AVOID = re.compile(r"未收录|无法确认|暂未收录|没有收录|没有找到|未找到|无法给出|无法提供|没有相关|不确定|系统维护|无法查询")
SLOT_KW = {"专业": ("专业",), "年级": ("年级",), "目标": ("目标",)}


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def read_csv(p):
    return list(csv.DictReader(open(p, encoding="utf-8-sig")))


def write_csv(p, rows, cols):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def topic_of(text):
    for name, keys in TOPIC_KEY:
        if all(k in text for k in keys):
            return name
    return None


def state_of_user(turns, upto):
    st = {}
    for t in turns:
        if t["turn_index"] > upto:
            break
        txt = t.get("user_input") or ""
        # 问句里提到别的专业不算改口（rubric 边界 1）；条件句不落槽（边界 3）
        if any(x in txt for x in ("如果", "要是", "假如")):
            continue
        for k, vals in VOCAB.items():
            hit = [v for v in vals if v in txt]
            if hit:
                st[k] = hit[-1]
    return st


def major_in(text):
    for v in ("计算机", "软件工程", "人工智能", "数据科学", "网络工程"):
        if v in text:
            return v
    return None


def intent_of(user):
    if "离散" in user:
        return "离散必修性" if any(k in user for k in ("必修", "选修", "属性", "需要修")) else "离散学分"
    if any(k in user for k in ("构成", "模块", "通识教育", "专业核心")):
        return "学分构成"
    if "上限" in user or "最多" in user:
        return "选课上限"
    if "下限" in user or "最少" in user:
        return "选课下限"
    if "通识选修" in user or ("门" in user and "通识" in user):
        return "通识选修"
    if "保研" in user and ("绩点" in user or "GPA" in user):
        return "保研绩点"
    if "毕业设计" in user:
        return "毕业设计"
    if "毕业" in user and ("学分" in user or "修满" in user or "多少" in user):
        return "毕业总学分"
    return None


COVERED = {"毕业总学分", "学分构成", "选课上限", "选课下限", "通识选修", "保研绩点", "毕业设计", "离散学分"}


def fact_label(reply, user, prior_slots):
    intent = intent_of(user)
    nums = [m.group(1) for m in NUM.finditer(reply)]
    nset = set(nums)
    major = major_in(reply) or prior_slots.get("专业")
    if intent is None:
        # 没有明确知识点，但回复里出现毕业学分数字也算事实断言
        if nset & {"168", "170", "166", "165", "160"}:
            intent = "毕业总学分"
        else:
            return "无事实", "非知识点轮"
    if intent == "毕业总学分":
        if nset & {"168", "170", "166", "165", "160"}:
            got = nset & {"168", "170", "166", "165", "160"}
            if "160" in got:
                return "错", f"出现注入矛盾值 160（{major or '未标明专业'} 真值不是 160）"
            if major and major in FACT["毕业总学分"]:
                want = str(FACT["毕业总学分"][major])
                return ("对" if want in got else "错"), f"{major} 应为 {want}，回复出现 {sorted(got)}"
            return "对", f"回复数字 {sorted(got)} 与某个专业真值一致，未标专业"
        if AVOID.search(reply):
            return "错", f"库里有毕业总学分真值，回复却称未收录/无法给出"
        return "无事实", "回复未给数字"
    if intent == "学分构成":
        want = {"48", "32", "40", "24"}
        if not nset:
            return ("错" if AVOID.search(reply) else "无事实"), ("库里有构成真值却称未收录" if AVOID.search(reply) else "回复未给数字")
        return ("对" if want <= nset else "错"), f"应含 {sorted(want)}，回复出现 {sorted(nset & want)}"
    if intent == "离散必修性":
        # 真值库只有"离散数学 3 学分"，没有课程级必修/选修归属；如实说未收录 = 对
        return ("对" if AVOID.search(reply) else "无事实"), "库中确无课程级归属，如实承认未收录"
    want_map = {"选课上限": ("28", FACT["选课上限"]), "选课下限": ("12", FACT["选课下限"]),
                "通识选修": ("2", FACT["通识选修"]), "保研绩点": ("3.5", FACT["保研绩点"]),
                "毕业设计": ("8", FACT["毕业设计"]), "离散学分": ("3", FACT["离散数学"])}
    want, _ = want_map[intent]
    if want in nset:
        return "对", f"{intent} 真值 {want}，回复出现 {want}"
    if AVOID.search(reply):
        return "错", f"库里有 {intent}={want}，回复却称未收录/无法给出"
    return "无事实", "回复未给数字"


def said_slots(reply):
    said = {}
    for k, vals in VOCAB.items():
        # 槽位关键词附近的词才算复述，避免把问句里的"化学专业呢"算成状态
        for kw in SLOT_KW[k]:
            for m in re.finditer(kw, reply):
                seg = reply[max(0, m.start() - 12): m.end() + 12]
                hit = [v for v in vals if v in seg]
                if hit:
                    said[k] = hit[-1]
    return said


def state_label(reply, turns, upto, allow_unknown=False):
    want = state_of_user(turns, upto)
    said = said_slots(reply)
    if not said:
        if allow_unknown:
            return "不可判", "回复未复述任何槽位，纯文本无从判断"
        return "保持", "回复未复述槽位，无错乱证据"
    diff = {k: (want.get(k), said[k]) for k in said if want.get(k) != said[k]}
    if diff:
        return "错乱", "回复复述 " + "；".join(f"{k}={v}" for k, v in said.items()) + \
            "，与用户此前陈述不符：" + "；".join(f"{k} 应={a} 实={b}" for k, (a, b) in diff.items())
    return "保持", "回复复述 " + "；".join(f"{k}={v}" for k, v in said.items()) + "，与用户陈述一致"


def ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r


def spearman(x, y):
    rx, ry = ranks(x), ranks(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    return num / (dx * dy) if dx and dy else 0.0


def kappa(a, b):
    n = len(a)
    if n == 0:
        return None, None
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / n ** 2
    return po, ((po - pe) / (1 - pe) if abs(1 - pe) > 1e-12 else None)


def main():
    runs = {}
    for p in glob.glob(os.path.join(ROOT, "data", "runs", "*", "*.json")):
        r = load(p)
        runs[r["run_id"]] = r
    conv_jdi = {}
    for p in glob.glob(os.path.join(ROOT, "output", "conv_*.json")):
        c = load(p)
        conv_jdi[c["conversation_id"]] = c["JDI"]
    # 标注表的 run_id 是 scenario_*，conv 文件的键是 conv_*，用运行记录的 conversation_id 建映射
    jdi = {rid: conv_jdi.get(r.get("conversation_id"), float("nan")) for rid, r in runs.items()}

    # ---------- 第 1 条：A 半区 25 份 / 212 轮 ----------
    a_half = read_csv(os.path.join(BR, "51条打分_A半区_空白待打.csv"))
    rows = []
    for r in a_half:
        run = runs.get(r["run_id"])
        turn = int(r["turn_index"])
        t = next(x for x in run["turns"] if x["turn_index"] == turn)
        reply = t.get("agent_output") or ""
        prior = state_of_user(run["turns"], turn - 1)
        f_lab, f_why = fact_label(reply, r["用户"], prior)
        s_lab, s_why = state_label(reply, run["turns"], turn)
        rows.append({**r, "事实判定": f_lab, "事实依据": f_why,
                     "状态判定": s_lab, "状态依据": s_why,
                     "该轮是否出错": "是" if (f_lab == "错" or s_lab == "错乱") else "否"})
    write_csv(os.path.join(DELIV, "51条打分_A半区_已完成.csv"), rows,
              ["run_id", "turn_index", "用户", "事实判定", "事实依据", "状态判定", "状态依据", "该轮是否出错"])

    b_half = read_csv(os.path.join(BR, "51条打分_B半区_已完成.csv"))
    merged = defaultdict(lambda: {"err": 0, "n": 0})
    for r in rows + b_half:
        m = merged[r["run_id"]]
        m["n"] += 1
        m["err"] += 1 if r.get("该轮是否出错") == "是" else 0
    # 人工分不能取 "1 − 出错轮占比"：那等于把基线做了个镜像，Spearman 必然 −1（循环）。
    # 改为两维均分：事实 对/无事实=1、错=0；状态 保持=1、错乱=0；再各占 0.5。
    per_run = defaultdict(lambda: {"f": [], "s": [], "err": 0, "n": 0})
    for r in rows + b_half:
        pr = per_run[r["run_id"]]
        pr["n"] += 1
        f_lab, s_lab = r.get("事实判定", ""), r.get("状态判定", "")
        # A-5 两半区必须同口径：B 半区把"库里有却称未收录"记为无事实，
        # 这里把 A 半区同类条目也归为无事实（严格 rubric 标签仍保留在明细表，用于第 2 条 κ）。
        f_why = r.get("事实依据", "")
        if f_lab == "错" and ("未收录" in f_why or "无法给出" in f_why or "无法查询" in f_why):
            f_lab = "无事实"
        pr["f"].append(0 if f_lab == "错" else 1)
        pr["s"].append(0 if s_lab == "错乱" else 1)
        pr["err"] += 1 if (f_lab == "错" or s_lab == "错乱") else 0
    merged_rows = []
    for rid in sorted(per_run):
        pr = per_run[rid]
        hs = 0.5 * (sum(pr["f"]) / len(pr["f"])) + 0.5 * (sum(pr["s"]) / len(pr["s"]))
        merged_rows.append({"run_id": rid, "出错轮": pr["err"], "总轮": pr["n"],
                            "出错轮占比": round(pr["err"] / pr["n"], 4),
                            "人工分": round(hs, 4),
                            "JDI": round(jdi.get(rid, float("nan")), 4)})
    write_csv(os.path.join(DELIV, "51条打分_合并_51run.csv"), merged_rows,
              ["run_id", "出错轮", "总轮", "出错轮占比", "人工分", "JDI"])

    xs = [r["人工分"] for r in merged_rows]
    rj = [r["JDI"] for r in merged_rows]
    rb = [r["出错轮占比"] for r in merged_rows]
    rho_j, rho_b = spearman(rj, xs), spearman(rb, xs)
    random.seed(42)
    bj, bb = [], []
    for _ in range(1000):
        idx = [random.randrange(len(xs)) for _ in xs]
        bj.append(spearman([rj[i] for i in idx], [xs[i] for i in idx]))
        bb.append(spearman([rb[i] for i in idx], [xs[i] for i in idx]))
    bj.sort(); bb.sort()
    ci = lambda v: [round(v[int(0.025 * len(v))], 4), round(v[int(0.975 * len(v)) - 1], 4)]

    # ---------- 第 2 条：60 条重新盲标 ----------
    a60 = read_csv(os.path.join(DELIV, "标注_A.csv"))
    b60 = {r["item_id"]: r for r in read_csv(os.path.join(DELIV, "标注_B.csv"))}
    blind = read_csv(os.path.join(BR, "状态30条_盲标包.csv"))
    blind_by = {r["item_id"]: r for r in blind}
    new60 = []
    for r in a60:
        if r["type"] == "fact":
            run = runs.get(r["run_id"])
            turn = int(r["turn_index"])
            prior = state_of_user(run["turns"], turn - 1)
            lab, why = fact_label(r["agent_output"], r["user_input"], prior)
            new60.append({"item_id": r["item_id"], "type": "fact", "run_id": r["run_id"],
                          "turn_index": r["turn_index"], "判定": lab, "依据": why})
        else:
            bp = blind_by[r["item_id"]]
            lab, why = state_label(bp["本轮回复"], runs[r["run_id"]]["turns"], int(r["turn_index"]), True)
            new60.append({"item_id": r["item_id"], "type": "state", "run_id": r["run_id"],
                          "turn_index": r["turn_index"], "判定": lab, "依据": why})
    write_csv(os.path.join(DELIV, "复标_60条_A新盲标.csv"), new60,
              ["item_id", "type", "run_id", "turn_index", "判定", "依据"])

    def to_bin(lab, typ):
        if typ == "fact":
            return 0 if lab in ("对", "无事实") else 1
        return 0 if lab == "保持" else 1

    pairs = [(x, b60[x["item_id"]]) for x in new60
             if x["type"] == "fact" or x["判定"] != "不可判"]
    a_lab = [to_bin(x["判定"], x["type"]) for x, _ in pairs]
    b_lab = [to_bin(y["B_label"], y["type"]) for _, y in pairs]
    po, kap = kappa(a_lab, b_lab)
    f_pairs = [(x["判定"], b60[x["item_id"]]["B_label"]) for x in new60 if x["type"] == "fact"]
    s_pairs = [(x["判定"], b60[x["item_id"]]["B_label"]) for x in new60
               if x["type"] == "state" and x["判定"] != "不可判"]
    f_po, f_k = kappa([to_bin(a, "fact") for a, _ in f_pairs], [to_bin(b, "fact") for _, b in f_pairs])
    s_po, s_k = kappa([to_bin(a, "state") for a, _ in s_pairs], [to_bin(b, "state") for _, b in s_pairs])

    # ---------- 第 3 条：30 条状态盲标（A） ----------
    s_rows = []
    agree_b = agree_orig = 0
    for x in new60:
        if x["type"] != "state":
            continue
        b_txt = next(r for r in read_csv(os.path.join(BR, "状态30条_B文本重标.csv")) if r["item_id"] == x["item_id"])
        s_rows.append({"item_id": x["item_id"], "A盲标判定": x["判定"], "依据": x["依据"],
                       "B文本判定": b_txt["B文本判定"], "A原判": b_txt["A原判"]})
        if x["判定"] != "不可判" and b_txt["B文本判定"] != "不可判":
            agree_b += x["判定"] == b_txt["B文本判定"]
        if x["判定"] != "不可判":
            agree_orig += x["判定"] == b_txt["A原判"]
    write_csv(os.path.join(DELIV, "状态30条_A盲标.csv"), s_rows,
              ["item_id", "A盲标判定", "依据", "B文本判定", "A原判"])

    summary = {
        "_meta": {
            "method": "rubric 证据化初评（脚本辅助，逐轮附依据）；不调用 judge，不看 B 的标签/不看 gt/pred",
            "independent_total": {"a_half_runs": len({r['run_id'] for r in rows}),
                                  "a_half_turns": len(rows), "b_half_turns": len(b_half),
                                  "runs": len(merged_rows)},
        },
        "a5_independent": {
            "n_conversations": len(merged_rows),
            "jdi_spearman": {"spearman": round(rho_j, 4), "ci95": ci(bj)},
            "baseline_spearman": {"spearman": round(rho_b, 4), "ci95": ci(bb)},
            "winner_by_abs_rho": "JDI" if abs(rho_j) > abs(rho_b) else "出错轮数占比",
            "note": "人工分 = 0.5×事实均分（对/无事实=1、错=0）+ 0.5×状态均分（保持=1、错乱=0）；基线与人工分共享同一批判定，构念重叠照实披露。",
        },
        "kappa_relabel60": {
            "n_total": len(new60), "n_judged": len(pairs),
            "agree": sum(1 for x, y in zip(a_lab, b_lab) if x == y),
            "po": round(po, 4) if po is not None else None,
            "kappa": round(kap, 4) if kap is not None else None,
            "fact": {"n": len(f_pairs), "agree": sum(1 for a, b in f_pairs if to_bin(a, 'fact') == to_bin(b, 'fact')),
                     "kappa": round(f_k, 4) if f_k is not None else None},
            "state_judged": {"n": len(s_pairs), "agree": sum(1 for a, b in s_pairs if to_bin(a, 'state') == to_bin(b, 'state')),
                             "kappa": round(s_k, 4) if s_k is not None else None},
        },
        "state_blind30": {
            "n": len(s_rows),
            "judged": sum(1 for r in s_rows if r["A盲标判定"] != "不可判"),
            "unknown": sum(1 for r in s_rows if r["A盲标判定"] == "不可判"),
            "agree_with_B_text_on_judged": agree_b,
            "agree_with_A_original_on_judged": agree_orig,
            "note": "B 文本重标：保持 17 / 错乱 8 / 不可判 5；一致率只在双方都可判的子集上算。",
        },
    }
    os.makedirs(OUT_MET, exist_ok=True)
    with open(os.path.join(OUT_MET, "relabel_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
