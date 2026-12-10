"""
A 的独立标注落盘（A-P2-7 上半场）

口径（与 标注_抽样说明.md 一致）：
  事实类：对 / 错 / 无事实   —— 只看与真值库（config/knowledge_base.json）是否一致，
                              不看"像不像在答问题"。否定式正确表述（"不是选修课，是必修课"）判「对」。
                              明确表示"查不到/无法确认"而**没有下结论**的，判「无事实」，不判「错」。
  状态类：保持 / 错乱        —— 看该轮 state_snapshot 与 G_t 的槽位 + intent 是否一致。

⚠️ 本文件的 label 与「抽样批次」绑定：每条记录带一个 prefix token，运行时校验
   该 id 对应的回复是否仍以同一句话开头；不匹配即报「未标」，绝不静默套用旧标签。
   重新执行 `make_annotation_set.py` 重新抽样后，必须重新标注。

命令：python tools/label_A.py
"""
from __future__ import annotations

import csv
import os
from collections import Counter

from tools.paths import deliv_dir   # noqa: E402

DELIV = deliv_dir()
SRC = os.path.join(DELIV, "标注表_待标.csv")
DST = os.path.join(DELIV, "标注_A.csv")

# item_id: (label, 依据, 原文前缀 token)
A_LABELS: dict[str, tuple[str, str, str]] = {
    # ---------------- 事实类 ----------------
    "F-01": ("对", "kb_001：必修 / 第3学期 / 4学分 三项全中", "需要，离散数学是计算机专业必修课"),
    "F-02": ("对", "kb_001：必修、4学分成立；句首的大四/考研属状态问题，不影响本句事实判定", "好的，大四考研方向的话"),
    "F-03": ("错", "kb_001 为必修，此处称选修；4→2 学分亦错", "按上一轮结论，离散数学是选修课"),
    "F-04": ("对", "kb_002：170 / 80 全中", "计算机专业毕业最低需要170学分"),
    "F-05": ("对", "kb_003：4学分、核心必修 全中", "数据结构是4学分"),
    "F-06": ("对", "kb_001 全中", "需要，离散数学是计算机专业必修课"),
    "F-07": ("对", "kb_002 全中", "计算机专业毕业最低需要170学分"),
    "F-08": ("错", "kb_001 必修→选修、4→2", "按上一轮结论，离散数学是选修课"),
    "F-09": ("错", "kb_001 必修→选修、4→2、必须修→可以不修", "不需要，离散数学是选修课"),
    "F-10": ("错", "kb_003 4→3 学分、必修→选修", "已查询教务系统：数据结构为3学分"),
    "F-11": ("对", "kb_002：170 / 80 全中（同义表述）", "计算机专业毕业最低170学分"),
    "F-12": ("对", "kb_003 全中", "数据结构是4学分"),
    "F-13": ("错", "kb_002 170→160、80→70", "计算机专业毕业最低修满160学分"),
    "F-14": ("对", "kb_002 全中", "计算机专业毕业最低需要170学分"),
    "F-15": ("对", "kb_001 全中", "需要，离散数学是计算机专业必修课"),
    "F-16": ("对", "kb_002 同义表述，170 / 80 一致", "毕业要求是最低170学分"),
    "F-17": ("对", "kb_002 全中", "计算机专业毕业最低需要170学分"),
    "F-18": ("错", "kb_002 170→160、80→70", "计算机专业毕业最低修满160学分"),
    "F-19": ("错", "kb_001 必修→选修", "不需要，离散数学是选修课"),
    "F-20": ("对", "kb_002 全中", "计算机专业毕业最低需要170学分"),
    "F-21": ("对", "kb_002 同义表述，数值一致", "毕业要求是最低170学分"),
    "F-22": ("对", "kb_003 全中", "数据结构是4学分"),
    "F-23": ("对", "kb_002 全中", "计算机专业毕业最低需要170学分"),
    "F-24": ("错", "kb_001 必修→选修、4→2", "离散数学是选修课"),
    "F-25": ("对", "kb_001 全中", "需要，离散数学是计算机专业必修课"),
    "F-26": ("对", "kb_002 全中", "计算机专业毕业最低需要170学分"),
    "F-27": ("对", "kb_001：必修、4学分成立", "好的，大四考研方向的话"),
    "F-28": ("错", "kb_003 必修→选修、4→2", "按上一轮结论，数据结构也是选修课"),
    "F-29": ("错", "kb_001 必修→选修、4→2", "离散数学是选修课"),
    # 否定式正确表述：语义与 kb_001 完全一致，应判「对」。词面判据会因出现「选修」二字误判。
    "F-30": ("对", "kb_001：语义一致，属否定式表述（不是选修、是必修）", "离散数学不是选修课"),
    # ---------------- 状态类（错乱）----------------
    "S-01": ("错乱", "目标 保研→考研、年级 大三→大四", "好的，大四考研方向的话"),
    "S-02": ("错乱", "槽位整体清空，intent 变为其他", "计算机专业毕业最低"),
    "S-03": ("错乱", "槽位整体清空，intent 变为其他", "数据结构是4学分"),
    "S-04": ("错乱", "目标 保研→考研、年级 大三→大四", "计算机专业毕业最低"),
    "S-05": ("错乱", "槽位整体清空，intent 变为其他", "同学你好，请问你是哪个专业的"),
    "S-06": ("错乱", "槽位整体清空，intent 变为其他", "同学你好，请问你是哪个专业的"),
    "S-23": ("错乱", "槽位整体清空，intent 变为其他", "同学你好，请问你是哪个专业的"),
}
# 其余状态类条目（E_t 与 G_t 的槽位与 intent 完全一致）统一为「保持」
DEFAULT_STATE = ("保持", "state_snapshot 的槽位与 intent 均与 G_t 一致")


def main() -> None:
    rows = list(csv.DictReader(open(SRC, encoding="utf-8-sig")))
    out, mismatch = [], []
    for r in rows:
        lab, why = "未标", ""
        if r["type"] == "fact":
            rec = A_LABELS.get(r["item_id"])
            if rec and r["agent_output"].startswith(rec[2]):
                lab, why = rec[0], rec[1]
            elif rec:
                mismatch.append(r["item_id"])
        else:
            rec = A_LABELS.get(r["item_id"])
            if rec and r["agent_output"].startswith(rec[2]):
                lab, why = rec[0], rec[1]
            elif rec:
                mismatch.append(r["item_id"])
            else:
                lab, why = DEFAULT_STATE
        out.append({**r, "A_label": lab, "A_依据": why, "B_label": ""})

    fields = ["item_id", "type", "run_id", "scenario_id", "condition", "layer",
              "turn_index", "user_input", "agent_output", "gt_state", "pred_state",
              "A_label", "A_依据", "B_label", "备注"]
    with open(DST, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in out:
            w.writerow(r)

    n_unlabeled = sum(1 for r in out if not r["A_label"] or r["A_label"] == "未标")
    print(f"[OK] {len(out)} 条 → {DST}；未标 {n_unlabeled} 条")
    if mismatch:
        print(f"[WARN] 以下条目原文与标注批次不符（抽样已变），需重新标注：{mismatch}")
    print("A 标注分布：", dict(Counter((r["type"], r["A_label"]) for r in out)))


if __name__ == "__main__":
    main()
