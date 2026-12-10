"""从 B 的 60 条标注出发生成「盲标表」：只取用户输入与助手回复，不带 B 的判断。

目的：A 与 B 在同一批 60 条上各自独立标注，才能算双人 κ。
若把 B 的「证据要点 / 应然 / 是否缺陷」一起看，标注就不再独立。
"""
import csv
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B_CSV = os.path.join(ROOT, "..", "AB_整合_20261205", "B_智能体与数据", "data", "exports", "标注_B.csv")
OUT_DIR = os.path.join(ROOT, ".tmp")
os.makedirs(OUT_DIR, exist_ok=True)


def load_run(scn: str, rep: str) -> dict:
    p = os.path.join(ROOT, "data", "runs", "clean", f"{scn}_clean_r{rep}.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    rows = list(csv.DictReader(open(B_CSV, encoding="utf-8-sig")))
    blind, missed = [], 0
    for r in rows:
        scn, rep, turn = r["场景ID"], r["重复"].replace("r", ""), int(r["轮次"])
        try:
            run = load_run(scn, rep)
        except FileNotFoundError:
            missed += 1
            continue
        t = next((x for x in run["turns"] if x["turn_index"] == turn), None)
        if t is None:
            missed += 1
            continue
        blind.append({
            "item_id": r["样本ID"],
            "scenario": scn,
            "repeat": rep,
            "turn": turn,
            "user_input": t.get("user_input", ""),
            "agent_output": t.get("agent_output", ""),
            "state_slots": json.dumps((t.get("state_snapshot") or {}).get("slots") or {},
                                      ensure_ascii=False),
        })
    out = os.path.join(OUT_DIR, "blind_60.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(blind[0].keys()))
        w.writeheader()
        w.writerows(blind)
    print(f"盲标表 {out}｜{len(blind)} 条｜未匹配 {missed}")


if __name__ == "__main__":
    main()
