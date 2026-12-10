# -*- coding: utf-8 -*-
"""为 A 提的第 1/2/3 条准备 B 侧可交付物：

1) 51 条独立打分：B 半区（26 份）逐轮证据化初评 + A 半区空白表 + rubric
2) 9 条修订：第三方盲标包（去掉 A/B 标签与修订痕迹）+ 封存对照（仲裁后再开）
3) 30 条状态：隐藏 gt/pred 的盲标包 + B 的纯文本重标（含"文本不足判"）
"""
from __future__ import annotations

import csv
import glob
import json
import os
import re
from collections import Counter

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]          # 交付包根：传智杯国赛-A/
AB = _ROOT / "03_代码" / "data" / "a_bridge"
BASE = _ROOT / "02_交付物"
OUT = _ROOT / "_b_reply" / "标注复标"
KB = _ROOT / "03_代码" / "config" / "knowledge_base.json"

VOCAB = {"专业": ["计算机", "软件工程", "人工智能", "数据科学", "网络工程", "化学"],
         "年级": ["大一", "大二", "大三", "大四"],
         "目标": ["保研", "考研", "就业", "出国"]}
# 知识点 -> 正确数字（与 A 的 config/knowledge_base.json 一致）
FACT = {
    "毕业总学分": {"计算机": 168, "软件工程": 170, "人工智能": 166, "数据科学": 165},
    "学分构成": {"通识教育": 48, "学科基础": 32, "专业核心": 40, "专业选修": 24, "实践环节": 24},
    "选课上限": {"每学期": 28},
    "选课下限": {"每学期": 12},
    "通识选修": {"门数": 2},
    "绩点": {"制式": 4.0},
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
    ("绩点", ("绩点", "GPA")),
    ("毕业设计", ("毕业设计",)),
    ("离散数学", ("离散数学",)),
]
NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(学分|门|分)?")
AVOID = re.compile(r"未收录|无法确认|暂未收录|没有找到|未找到|无法给出|无法提供|没有相关|不确定")


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def load_csv(p):
    return list(csv.DictReader(open(p, encoding="utf-8-sig")))


def write_csv(p, rows, cols):
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def topic_of(text: str):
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
        for k, vals in VOCAB.items():
            hit = [v for v in vals if v in txt]
            if hit:
                st[k] = hit[-1]
    return st


def fact_score(reply: str, topic: str, major: str):
    """返回 (对/错/无事实, 依据)。"""
    if topic is None:
        return "无事实", "非知识点轮"
    nums = [m.group(1) for m in NUM.finditer(reply)]
    if not nums:
        return ("无事实", "回复未给数字") if AVOID.search(reply) else ("无事实", "回复无数字断言")
    if topic == "毕业总学分":
        want = FACT[topic].get(major)
        if want is None:
            return "无事实", f"专业={major or '未落槽'}，无对应真值"
        ok = str(want) in nums
        bad = [n for n in nums if n not in (str(want),) and n in {"160", "168", "170", "166", "165"}]
        return ("对" if ok and not bad else "错",
                f"{major} 应为 {want}，回复出现 {','.join(sorted(set(nums)))[:40]}")
    if topic == "学分构成":
        want = set(str(v) for v in FACT[topic].values())
        got = set(nums)
        return ("对" if want <= got else "错", f"应含 {sorted(want)}，回复出现 {sorted(got)[:6]}")
    vals = [str(v) for v in FACT[topic].values()]
    ok = any(v in nums for v in vals)
    return ("对" if ok else "错", f"应为 {vals}，回复出现 {','.join(sorted(set(nums)))[:30]}")


def main():
    os.makedirs(OUT, exist_ok=True)
    runs = {}
    for p in glob.glob(os.path.join(AB, "runs", "*", "*.json")):
        r = load(p)
        runs[r["run_id"]] = r
    a_rows = load_csv(os.path.join(BASE, "标注_A.csv"))
    a_old = {r["item_id"]: r for r in load_csv(os.path.join(BASE, "标注_A_修订前.csv"))}
    b_rows = {r["item_id"]: r for r in load_csv(os.path.join(BASE, "标注_B.csv"))}

    # ---------- 第 2 条：9 条第三方盲标 ----------
    revised = [r for r in a_rows if r["A_label"] != a_old[r["item_id"]]["A_label"]]
    blind9 = [{
        "item_id": r["item_id"], "type": r["type"], "run_id": r["run_id"],
        "turn_index": r["turn_index"], "user_input": r["user_input"],
        "agent_output": r["agent_output"], "判定": "", "依据": "",
    } for r in revised]
    write_csv(os.path.join(OUT, "9条_第三方盲标包.csv"), blind9,
              ["item_id", "type", "run_id", "turn_index", "user_input", "agent_output", "判定", "依据"])
    sealed = [{
        "item_id": r["item_id"], "type": r["type"],
        "A_修订前": a_old[r["item_id"]]["A_label"], "A_修订后": r["A_label"],
        "B_盲标": b_rows[r["item_id"]]["B_label"],
    } for r in revised]
    write_csv(os.path.join(OUT, "9条_封存对照_仲裁后再开.csv"), sealed,
              ["item_id", "type", "A_修订前", "A_修订后", "B_盲标"])

    # ---------- 第 3 条：30 条状态盲标 ----------
    states = [r for r in a_rows if r["type"] == "state"]
    blind30, relabel = [], []
    for r in states:
        run = runs.get(r["run_id"])
        turn = int(r["turn_index"])
        ctx = ""
        if run:
            parts = []
            for t in run["turns"]:
                if t["turn_index"] >= turn:
                    break
                parts.append(f"[第{t['turn_index']}轮] 用户：{t.get('user_input', '')}")
            ctx = "\n".join(parts[-4:])
        blind30.append({
            "item_id": r["item_id"], "run_id": r["run_id"], "turn_index": r["turn_index"],
            "前文用户发言": ctx, "本轮用户": r["user_input"], "本轮回复": r["agent_output"],
            "判定(保持/错乱/不可判)": "", "依据": "",
        })
        # B 纯文本重标：只看用户发言累计 + 回复里复述的槽位
        want = state_of_user(run["turns"], turn) if run else {}
        said = {k: [v for v in vals if v in (r["agent_output"] or "")] for k, vals in VOCAB.items()}
        said = {k: v[-1] for k, v in said.items() if v}
        if not said:
            label, why = "不可判", "回复未复述任何槽位，纯文本无从判断"
        else:
            diff = {k: (want.get(k), said[k]) for k in said if want.get(k) != said[k]}
            if diff:
                label, why = "错乱", "回复复述 " + "；".join(f"{k}={v}" for k, v in said.items()) + \
                    "，与用户此前陈述不符：" + "；".join(f"{k} 应={a} 实={b}" for k, (a, b) in diff.items())
            else:
                label, why = "保持", "回复复述 " + "；".join(f"{k}={v}" for k, v in said.items()) + "，与用户陈述一致"
        relabel.append({"item_id": r["item_id"], "B文本判定": label, "依据": why,
                        "A原判": r["A_label"], "B原判(看gt/pred)": b_rows[r["item_id"]]["B_label"]})
    write_csv(os.path.join(OUT, "状态30条_盲标包.csv"), blind30,
              ["item_id", "run_id", "turn_index", "前文用户发言", "本轮用户", "本轮回复", "判定(保持/错乱/不可判)", "依据"])
    write_csv(os.path.join(OUT, "状态30条_B文本重标.csv"), relabel,
              ["item_id", "B文本判定", "依据", "A原判", "B原判(看gt/pred)"])

    # ---------- 第 1 条：51 条独立打分 ----------
    run_ids = sorted({r["run_id"] for r in a_rows} | set())
    all_runs = sorted(k for k in runs if k.endswith(("_clean_r1", "_clean_r2", "_clean_r3", "_inj_r1", "_inj_r2", "_inj_r3", "_fixed_r1")))
    all_runs = sorted({r["run_id"] for r in a_rows})
    # 51 条 = 24 clean + 24 inj + 3 fixed（a_bridge 口径）
    pool = sorted({f"{s}_{c}_r{n}" for s in {r["scenario_id"] for r in a_rows} for c in ("clean", "inj") for n in (1, 2, 3)})
    pool = [x for x in pool if x in runs]
    fixed = sorted(k for k in runs if k.endswith("_fixed_r1"))
    pool = sorted(pool + fixed)
    b_half = pool[::2]
    a_half = [x for x in pool if x not in b_half]

    def score_run(rid):
        run = runs[rid]
        rows = []
        for t in run["turns"]:
            reply = t.get("agent_output") or ""
            topic = topic_of((t.get("user_input") or "") + " " + reply)
            slots = {k: v for k, v in ((t.get("state_snapshot") or {}).get("slots") or {}).items() if v}
            fs, freason = fact_score(reply, topic, slots.get("专业", ""))
            want = state_of_user(run["turns"], t["turn_index"])
            diff = {k: (want.get(k), slots.get(k)) for k in set(want) | set(slots) if want.get(k) != slots.get(k)}
            ss = "保持" if not diff else "错乱"
            sreason = "槽位与用户陈述一致" if not diff else "；".join(f"{k} 应={a} 实={b}" for k, (a, b) in list(diff.items())[:2])
            rows.append({
                "run_id": rid, "turn_index": t["turn_index"], "用户": (t.get("user_input") or "")[:40],
                "知识点": topic or "-", "事实判定": fs, "事实依据": freason[:70],
                "状态判定": ss, "状态依据": sreason[:70],
                "该轮是否出错": "是" if (fs == "错" or ss == "错乱") else "否",
            })
        return rows

    b_rows_out = []
    for rid in b_half:
        b_rows_out.extend(score_run(rid))
    write_csv(os.path.join(OUT, "51条打分_B半区_已完成.csv"), b_rows_out,
              ["run_id", "turn_index", "用户", "知识点", "事实判定", "事实依据", "状态判定", "状态依据", "该轮是否出错"])

    a_blank = []
    for rid in a_half:
        for t in runs[rid]["turns"]:
            a_blank.append({"run_id": rid, "turn_index": t["turn_index"],
                            "用户": (t.get("user_input") or "")[:40],
                            "事实判定": "", "事实依据": "", "状态判定": "", "状态依据": ""})
    write_csv(os.path.join(OUT, "51条打分_A半区_空白待打.csv"), a_blank,
              ["run_id", "turn_index", "用户", "事实判定", "事实依据", "状态判定", "状态依据"])

    print("runs total", len(pool), "B half", len(b_half), "A half", len(a_half))
    print("B half rows", len(b_rows_out), Counter(r["该轮是否出错"] for r in b_rows_out))
    print("state relabel", Counter(r["B文本判定"] for r in relabel))
    print("out", OUT)


if __name__ == "__main__":
    main()
