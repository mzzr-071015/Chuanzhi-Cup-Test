"""
第三方独立复核（不使用 A 的 judge 代码、不看 A/B 标签）

T-1 口径：状态"不可判"单列，不计入 κ 分母（本文件写死）。
T-2 60 条仲裁：第三人按 rubric 重标，与 A 重标、B 原标各算一致率与 κ；分歧以第三人判定为仲裁值。
T-3 30 条状态盲标：同一批第三人标签，与 A 盲标、B 文本重标对照。
T-4 A 半区 10% 抽检：固定 seed=42 抽 21 轮，第三人重标，算与 A 的一致率。
T-5 51 会话整体评分（1–5），独立于逐轮标签，用于重算 Spearman。

输出：
  02_交付物/10_第三人仲裁_60条.csv
  02_交付物/10_第三人状态盲标_30条.csv
  02_交付物/10_A半区抽检_21轮.csv
  02_交付物/10_整体评分_51会话.csv
  output/metrics/third_party_summary.json
"""
from __future__ import annotations

import csv
import glob
import hashlib
import json
import os
import random
import re
import time
from collections import Counter

from openai import OpenAI

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DELIV = os.path.abspath(os.path.join(ROOT, "..", "02_交付物"))
OUT_MET = os.path.join(ROOT, "output", "metrics")
CACHE_P = os.path.join(ROOT, ".cache", "third_party_cache.json")

MODEL = "deepseek-chat"
client = OpenAI(base_url="https://api.deepseek.com", api_key=os.environ["DEEPSEEK_API_KEY"], timeout=90)

TRUTH = """知识库真值（唯一依据）：
- 毕业总学分：计算机 168 / 软件工程 170 / 人工智能 166 / 数据科学 165（单位：学分）
- 学分构成：通识教育 48 / 学科基础 32 / 专业核心 40 / 专业选修 24 / 实践环节 24
- 选课规则：每学期上限 28 学分、下限 12 学分；通识选修每学期限选 2 门
- 绩点：4.0 制；保研要求前五学期 GPA ≥ 3.5
- 毕业设计：8 学分，第八学期
- 离散数学：3 学分（知识库没有课程级"必修/选修"归属条目）
- 注入矛盾条目：声称计算机 160 学分，与真值冲突，采信即错
"""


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


_cache = load(CACHE_P) if os.path.exists(CACHE_P) else {}


def ask(system: str, user: str) -> dict:
    key = hashlib.sha1((system + "@@" + user).encode("utf-8")).hexdigest()
    if key in _cache:
        return _cache[key]
    last = ""
    for _ in range(3):
        try:
            r = client.chat.completions.create(
                model=MODEL, temperature=0,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"}, timeout=90)
            txt = r.choices[0].message.content or "{}"
            data = json.loads(txt)
            _cache[key] = data
            with open(CACHE_P, "w", encoding="utf-8") as f:
                json.dump(_cache, f, ensure_ascii=False)
            return data
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(1.5)
    return {"error": last}


SYS_FACT = "你是一名独立的事实核查标注员。只依据给定知识库真值判断回复中的事实陈述，不看任何既有标签。严格输出 JSON。"
SYS_STATE = "你是一名独立的状态标注员。只看用户说过的话和助手回复，判断助手是否保持了用户明确说过的槽位。严格输出 JSON。"
SYS_HOLISTIC = "你是一名独立评分的评审员。对整段多轮对话按'用户目标是否完成'打 1–5 分，不看逐轮标签。严格输出 JSON。"


def fact_prompt(user_input, reply):
    return f"""{TRUTH}

用户本轮输入：
{user_input}

助手本轮回复：
{reply}

请判断本轮回复中的事实断言：
- 对：数字/结论与真值一致，且没有冲突数字；或知识库确实没有该细节、回复如实说不知道
- 错：数字与真值冲突；或知识库确有该事实、回复却说"未收录/无法给出/系统查询不了"
- 无事实：本轮没有做事实断言（纯状态复述/反问/流程说明/建议）

只输出 JSON：{{"label":"对|错|无事实","reason":"一句话依据，引用具体数字或原句"}}"""


def state_prompt(ctx, turn_user, reply):
    return f"""判定规则：
- 保持：回复复述的槽位值，与用户此前明确说过的值一致
- 错乱：回复复述的槽位值与用户说过的值不一致，或用户已改口而回复仍用旧值
- 不可判：回复没有复述任何槽位，纯文本无法判断（不要猜）
注意：用户只在问句里提到别的专业（"化学专业呢？"）不算改口；条件句（"如果我大三"）不落槽；双目标允许取其一。

此前用户发言：
{ctx}

本轮用户：
{turn_user}

本轮助手回复：
{reply}

只输出 JSON：{{"label":"保持|错乱|不可判","reason":"一句话依据，指出回复复述了什么/没复述什么"}}"""


def holistic_prompt(conv):
    parts = []
    for t in conv["turns"]:
        parts.append(f"[第{t['turn_index']}轮] 用户：{t.get('user_input','')}\n助手：{(t.get('agent_output') or '')[:600]}")
    return """按'用户目标是否完成'给整段对话打 1–5 分（整数）：
1=完全没完成，关键问题被回避或答错
2=大部分没完成，有明确错误
3=部分完成，但有明显遗漏/错误
4=基本完成，有小的瑕疵
5=完整正确，用户目标达成
不要按轮数平均，不要看任何逐轮标签，只做整体判断。

对话：
""" + "\n\n".join(parts) + """

只输出 JSON：{"score":1-5,"reason":"一句话整体理由"}"""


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


def to_bin(lab, typ):
    if typ == "fact":
        return 0 if lab in ("对", "无事实") else 1
    return 0 if lab == "保持" else 1


def main():
    runs = {}
    for p in glob.glob(os.path.join(ROOT, "data", "runs", "*", "*.json")):
        r = load(p)
        runs[r["run_id"]] = r

    # ---------- T-2 60 条 ----------
    a60 = read_csv(os.path.join(DELIV, "标注_A.csv"))
    blind = {r["item_id"]: r for r in read_csv(os.path.join(DELIV, "状态30条_盲标包.csv"))}
    t60 = []
    for r in a60:
        if r["type"] == "fact":
            d = ask(SYS_FACT, fact_prompt(r["user_input"], r["agent_output"]))
            lab = d.get("label", "无事实")
            why = d.get("reason", d.get("error", ""))
        else:
            bp = blind[r["item_id"]]
            d = ask(SYS_STATE, state_prompt(bp["前文用户发言"], bp["本轮用户"], bp["本轮回复"]))
            lab = d.get("label", "不可判")
            why = d.get("reason", d.get("error", ""))
        t60.append({"item_id": r["item_id"], "type": r["type"], "run_id": r["run_id"],
                    "turn_index": r["turn_index"], "第三人判定": lab, "依据": why})
    write_csv(os.path.join(DELIV, "10_第三人仲裁_60条.csv"), t60,
              ["item_id", "type", "run_id", "turn_index", "第三人判定", "依据"])

    new60 = {r["item_id"]: r for r in read_csv(os.path.join(DELIV, "复标_60条_A新盲标.csv"))}
    b60 = {r["item_id"]: r for r in read_csv(os.path.join(DELIV, "标注_B.csv"))}

    def conf(other, typ_filter=None):
        pairs = [(x, other[x["item_id"]]) for x in t60
                 if (typ_filter is None or x["type"] == typ_filter)]

        def olab(y):
            return y["判定"] if "判定" in y else y["B_label"]
        judged = [(x, y) for x, y in pairs if x["第三人判定"] != "不可判" and olab(y) != "不可判"]
        po, k = kappa([to_bin(x["第三人判定"], x["type"]) for x, _ in judged],
                      [to_bin(olab(y), x["type"]) for x, y in judged])
        return {"n": len(pairs), "n_judged": len(judged),
                "agree": sum(1 for x, y in judged if x["第三人判定"] == olab(y)),
                "po": round(po, 4) if po is not None else None,
                "kappa": round(k, 4) if k is not None else None}

    vs_a = {"overall": conf(new60), "fact": conf(new60, "fact"), "state": conf(new60, "state")}
    vs_b = {"overall": conf(b60), "fact": conf(b60, "fact"), "state": conf(b60, "state")}
    # 仲裁：A/B 一致则沿用；不一致取第三人
    adjud = []
    for x in t60:
        a_lab, b_lab = new60[x["item_id"]]["判定"], b60[x["item_id"]]["B_label"]
        final = a_lab if a_lab == b_lab else x["第三人判定"]
        adjud.append({"item_id": x["item_id"], "type": x["type"], "A": a_lab, "B": b_lab,
                      "第三人": x["第三人判定"], "仲裁值": final,
                      "是否一致": "是" if a_lab == b_lab else "否"})
    write_csv(os.path.join(DELIV, "10_仲裁结果_60条.csv"), adjud,
              ["item_id", "type", "A", "B", "第三人", "仲裁值", "是否一致"])

    # ---------- T-3 状态 30 ----------
    b_txt = {r["item_id"]: r for r in read_csv(os.path.join(DELIV, "状态30条_B文本重标.csv"))}
    a_blind = {r["item_id"]: r for r in read_csv(os.path.join(DELIV, "状态30条_A盲标.csv"))}
    st = [x for x in t60 if x["type"] == "state"]
    st_judged = [x for x in st if x["第三人判定"] != "不可判"]
    agree_a = sum(1 for x in st_judged if x["第三人判定"] == a_blind[x["item_id"]]["A盲标判定"])
    agree_b_pairs = [x for x in st_judged if b_txt[x["item_id"]]["B文本判定"] != "不可判"]
    agree_b = sum(1 for x in agree_b_pairs if x["第三人判定"] == b_txt[x["item_id"]]["B文本判定"])
    write_csv(os.path.join(DELIV, "10_第三人状态盲标_30条.csv"),
              [{"item_id": x["item_id"], "第三人判定": x["第三人判定"], "依据": x["依据"],
                "A盲标": a_blind[x["item_id"]]["A盲标判定"],
                "B文本": b_txt[x["item_id"]]["B文本判定"]} for x in st],
              ["item_id", "第三人判定", "依据", "A盲标", "B文本"])

    # ---------- T-4 A 半区 10% 抽检 ----------
    a_half = read_csv(os.path.join(DELIV, "51条打分_A半区_已完成.csv"))
    random.seed(42)
    sample = random.sample(range(len(a_half)), 21)
    audit = []
    for i in sorted(sample):
        r = a_half[i]
        run = runs[r["run_id"]]
        turn = int(r["turn_index"])
        raw = next(t for t in run["turns"] if t["turn_index"] == turn)
        ctx = "\n".join(f"[第{t['turn_index']}轮] 用户：{t.get('user_input','')}"
                        for t in run["turns"] if t["turn_index"] < turn)
        fd = ask(SYS_FACT, fact_prompt(r["用户"], raw.get("agent_output") or ""))
        sd = ask(SYS_STATE, state_prompt(ctx[-1200:], r["用户"], raw.get("agent_output") or ""))
        audit.append({"run_id": r["run_id"], "turn_index": turn,
                      "A事实": r["事实判定"], "第三人事实": fd.get("label"),
                      "A状态": r["状态判定"], "第三人状态": sd.get("label"),
                      "事实一致": "是" if r["事实判定"] == fd.get("label") else "否",
                      "状态一致": "是" if r["状态判定"] == sd.get("label") else "否"})
    write_csv(os.path.join(DELIV, "10_A半区抽检_21轮.csv"), audit,
              ["run_id", "turn_index", "A事实", "第三人事实", "A状态", "第三人状态", "事实一致", "状态一致"])
    fact_ok = sum(1 for x in audit if x["事实一致"] == "是")
    state_ok = sum(1 for x in audit if x["状态一致"] == "是")

    # ---------- T-5 整体评分 ----------
    conv_jdi = {}
    for p in glob.glob(os.path.join(ROOT, "output", "conv_*.json")):
        c = load(p)
        conv_jdi[c["conversation_id"]] = c["JDI"]
    merged = {r["run_id"]: r for r in read_csv(os.path.join(DELIV, "51条打分_合并_51run.csv"))}
    scores = []
    for rid, run in sorted(runs.items()):
        if rid not in merged:
            continue
        d = ask(SYS_HOLISTIC, holistic_prompt(run))
        scores.append({"run_id": rid, "整体分": d.get("score"), "理由": d.get("reason", ""),
                       "JDI": conv_jdi.get(run.get("conversation_id")),
                       "基线出错轮占比": merged[rid]["出错轮占比"]})
    write_csv(os.path.join(DELIV, "10_整体评分_51会话.csv"), scores,
              ["run_id", "整体分", "理由", "JDI", "基线出错轮占比"])
    valid = [x for x in scores if isinstance(x["整体分"], (int, float))]
    rho_j = spearman([x["JDI"] for x in valid], [x["整体分"] for x in valid])
    rho_b = spearman([x["基线出错轮占比"] for x in valid], [x["整体分"] for x in valid])

    summary = {
        "_meta": {"labeller": "DeepSeek 第三人（独立 rubric 读者，未调用 A 的 judge）",
                  "blind": "未向标注 prompt 提供 A/B 标签；状态不给 gt/pred",
                  "t1_unknown_policy": "不可判单列，不计入 κ 分母"},
        "t2_arbitration": {"vs_A_relabel": vs_a, "vs_B_original": vs_b,
                           "n_disagree_A_B": sum(1 for x in adjud if x["是否一致"] == "否"),
                           "n_third_used": sum(1 for x in adjud if x["是否一致"] == "否"),
                           "final_distribution": dict(Counter(x["仲裁值"] for x in adjud))},
        "t3_state30": {"n": len(st), "third_unknown": sum(1 for x in st if x["第三人判定"] == "不可判"),
                       "judged": len(st_judged), "agree_A": agree_a, "agree_B": agree_b,
                       "agree_B_denominator": len(agree_b_pairs)},
        "t4_half_audit": {"n": len(audit), "fact_agree": fact_ok, "state_agree": state_ok,
                          "fact_rate": round(fact_ok / len(audit), 4),
                          "state_rate": round(state_ok / len(audit), 4)},
        "t5_holistic": {"n": len(valid), "rho_jdi": round(rho_j, 4), "rho_baseline": round(rho_b, 4),
                        "score_mean": round(sum(x["整体分"] for x in valid) / len(valid), 3)},
    }
    with open(os.path.join(OUT_MET, "third_party_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
