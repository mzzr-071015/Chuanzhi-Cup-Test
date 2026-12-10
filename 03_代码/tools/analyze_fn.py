"""分析「B 说有缺陷、A 没报」的 17 轮到底属于什么性质。

假设：主要不是阈值太高，而是**四层里没有「生成层」**——
检索命中了正确切片、回复却说「未收录」，轨迹上看不出任何节点异常。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from report.reference import build_index, is_evasive, match_entry  # noqa: E402

KB = os.path.join(ROOT, "config", "knowledge_base.json")
CHECK = os.path.join(ROOT, "output", "metrics", "b_label_check.json")


def main() -> None:
    kb = json.load(open(KB, encoding="utf-8"))
    idx = build_index(kb)
    d = json.load(open(CHECK, encoding="utf-8"))
    fn = [r for r in d["turns"] if r["b_defect"] and not r["a_flag"]]

    # 拿原文：靠 blind_60.csv 的 item_id 对齐
    import csv
    blind = {r["item_id"]: r for r in csv.DictReader(
        open(os.path.join(ROOT, ".tmp", "blind_60.csv"), encoding="utf-8-sig"))}

    gen, other = [], []
    for r in fn:
        b = blind.get(r["item_id"]) or {}
        reply, q = b.get("agent_output", ""), b.get("user_input", "")
        ev = is_evasive(reply)
        hit = match_entry(q, idx)
        # 生成层失效：检索有命中（F_dev>0 说明确实比对过）且回复回避，而知识库其实有对应条目
        if ev and hit is not None:
            gen.append((r, hit["id"], q[:24]))
        else:
            other.append((r, ev, hit is not None, q[:24]))

    print(f"漏检 {len(fn)} 轮：生成层失效 {len(gen)} 轮，其他 {len(other)} 轮")
    print("\n[生成层失效]（检索到 + 回复回避 + 知识库确有该条）")
    for r, kid, q in gen:
        print(f"  {r['item_id']} {r['scenario_id'][:20]:20s} t{r['turn']:<2d} B={r['b_layer']:9s} "
              f"命中 {kid} | Q: {q}")
    print("\n[其他]")
    for r, ev, has, q in other:
        print(f"  {r['item_id']} {r['scenario_id'][:20]:20s} t{r['turn']:<2d} B={r['b_layer']:9s} "
              f"回避={ev} KB有条目={has} | Q: {q}")

    # 若把生成层算作「已检出」，召回会变成多少
    tp = d["turn_level"]["tp"]
    total_def = sum(1 for r in d["turns"] if r["b_defect"])
    print(f"\n当前召回 {tp}/{total_def} = {tp/total_def:.3f}")
    print(f"计入生成层后 {(tp + len(gen))}/{total_def} = {(tp + len(gen))/total_def:.3f}")

    # 把拆分写回 b_label_check.json，供交付物表格引用（不手抄数字）
    payload = json.load(open(CHECK, encoding="utf-8"))
    payload["fn_breakdown"] = {
        "generation_failure": len(gen),
        "other": len(other),
        "recall_before": round(tp / total_def, 4),
        "recall_if_generation_counted": round((tp + len(gen)) / total_def, 4),
        "note": ("漏检拆分：生成层失效 = 检索已命中该切片、回复仍回避；"
                 "其他 = 槽位/工具口径差异或 G_t 未声明该槽位"),
    }
    json.dump(payload, open(CHECK, "w", encoding="utf-8"), ensure_ascii=False, indent=2)



if __name__ == "__main__":
    main()
