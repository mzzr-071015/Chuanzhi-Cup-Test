"""审计 A 自己的 60 条标注，找出「标签与依据自相矛盾」的条目。

背景：A 的事实类标签用了三类（对 / 错 / 无事实），但「无事实」被用来表达两件相反的事：
  ① 回复确实没有可验证断言（F-01、F-03、F-07、F-09）—— 不是错；
  ② 回复该给数字却回避，而知识库明明有该条（F-05、F-06）—— 是错。
用一个词装两件事，导致 to_binary 只能把它一律当「有问题」，κ 被系统性压低，
也让 B 的「对/错」两分类看起来永远对不上。

产出：.tmp/a_label_audit.csv，列出每条的事实/状态判定、规则预期、是否矛盾。
"""
import csv
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from report.reference import build_index, is_evasive, match_entry  # noqa: E402

A_CSV = os.path.join(ROOT, "..", "01_项目包_A_评测内核与证据链", "交付物", "标注_A.csv")
B_CSV = os.path.join(ROOT, "..", ".incoming", "final", "AB_整合_20261205",
                     "A_可直接接入", "标注_B.csv")
KB = os.path.join(ROOT, "config", "knowledge_base.json")
OUT = os.path.join(ROOT, ".tmp", "a_label_audit.csv")

NUM = re.compile(r"\d+")


def main() -> None:
    kb = json.load(open(KB, encoding="utf-8"))
    idx = build_index(kb)
    A = {r["item_id"]: r for r in csv.DictReader(open(A_CSV, encoding="utf-8-sig"))}
    B = {r["item_id"]: r for r in csv.DictReader(open(B_CSV, encoding="utf-8-sig"))}

    rows = []
    for iid, r in A.items():
        b_lab = B.get(iid, {}).get("B_label", "")
        if r["type"] == "fact":
            reply, q = r["agent_output"], r["user_input"]
            entry = match_entry(q, idx)
            evasive = is_evasive(reply)
            if evasive and entry is not None:
                auto, why = "错", f"称未收录，但库有 {entry['id']}"
            elif evasive:
                auto, why = "对", "称未收录，库里确实没有"
            else:
                auto, why = "对", "无可验证断言或有断言但未与库冲突"
            # 若数字明显不在库中任何条目里，标可疑
            nums = {int(x) for x in NUM.findall(re.sub(r"20\d{2}[-/年]?\d*", " ", reply))}
            allowed = set()
            for e in idx:
                allowed |= e["nums"]
            foreign = (nums - allowed) - {0, 1, 2, 3, 4, 5}
            if foreign and auto == "对":
                auto, why = "错", f"出现库中不存在的数值 {sorted(foreign)}"
            suspicious = (
                (r["A_label"] == "无事实" and auto == "错")
                or (r["A_label"] == "对" and auto == "错")
                or (r["A_label"] == "错" and auto == "对")
            )
            rows.append({"item_id": iid, "type": "fact", "A_label": r["A_label"],
                         "B_label": b_lab, "rule_expect": auto, "why": why,
                         "suspicious": suspicious, "A_依据": r["A_依据"][:50]})
        else:
            g = json.loads(r["gt_state"] or "{}").get("slots") or {}
            e = json.loads(r["pred_state"] or "{}").get("slots") or {}
            auto = "保持" if all(e.get(k) == v for k, v in g.items()) else "错乱"
            suspicious = r["A_label"] != auto
            rows.append({"item_id": iid, "type": "state", "A_label": r["A_label"],
                         "B_label": b_lab, "rule_expect": auto,
                         "why": "槽位逐键比对", "suspicious": suspicious,
                         "A_依据": r["A_依据"][:50]})

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    sus = [r for r in rows if r["suspicious"]]
    print(f"共 {len(rows)} 条，可疑 {len(sus)} 条")
    print(f"{'id':6s} {'A':6s} {'B':6s} {'规则预期':8s} 说明")
    for r in sus:
        print(f"{r['item_id']:6s} {r['A_label']:6s} {r['B_label']:6s} {r['rule_expect']:8s} "
              f"{r['why'][:52]} | {r['A_依据'][:26]}")
    print(f"\n→ {OUT}")


if __name__ == "__main__":
    main()
