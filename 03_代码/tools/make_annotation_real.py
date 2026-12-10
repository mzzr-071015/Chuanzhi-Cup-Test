"""
从 B 的真实运行记录重抽 60 条人工标注集（替换原先基于自检 fixture 的那一版）

为什么重抽：原 60 条来自 A 自建 fixture（`samples/runs_v2`），主题是省赛的「离散数学/170 学分」，
而项目现在评的是 B 的真实靶子（培养方案 2024 / 168 学分 / 办事指南）。标注必须落在真实数据上，
否则 κ 算的是另一个业务的一致性。

抽样口径（与 A 的标注文档一致，可复现）：
  · 事实类 30 条：回复中出现真值库主题词或数字的轮次，覆盖四层 + 干净
  · 状态类 30 条：G_t 声明过槽位的轮次，一半「保持」一半「错乱」
  · 同一原文每层最多取 2 次；seed 固定

产物：交付物/标注表_待标.csv（B 用这份填 B_label）
命令：python tools/make_annotation_real.py
"""
from __future__ import annotations

import csv
import json
import os
import random
import sys
from collections import Counter, defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools.paths import deliv_dir            # noqa: E402
from runner.runner import load_kb, load_scenarios  # noqa: E402

RUNS = os.path.join(_ROOT, "data", "runs")
SCN = os.path.join(_ROOT, "data", "scenarios")
KB = os.path.join(_ROOT, "config", "knowledge_base.json")
N_FACT, N_STATE, SEED = 30, 30, 42


def _load_runs() -> list[dict]:
    out = []
    for sub in ("clean", "injected", "fixed"):
        d = os.path.join(RUNS, sub)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".json"):
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    out.append(json.load(f))
    return out


def main() -> None:
    kb = load_kb(KB)
    topics = []
    for v in kb.values():
        if v.get("is_contradictory"):
            continue
        topics.extend(v.get("keywords") or [])
    scn = load_scenarios(SCN)

    fact_pool, state_pool = [], []
    for conv in _load_runs():
        fault = conv.get("injected_fault") or {}
        layer = fault.get("layer") or ("clean" if conv.get("condition") == "clean" else
                                       ("fixed" if conv.get("condition") == "fixed" else "unknown"))
        gt = scn.get(conv.get("scenario_id"), {})
        for t in conv.get("turns", []):
            out = t.get("agent_output", "") or ""
            base = {
                "run_id": conv.get("run_id", ""),
                "scenario_id": conv.get("scenario_id", ""),
                "condition": conv.get("condition", ""),
                "layer": layer,
                "turn_index": t["turn_index"],
                "user_input": t.get("user_input", ""),
                "agent_output": out,
            }
            if any(k in out for k in topics) or any(ch.isdigit() for ch in out):
                fact_pool.append({**base, "type": "fact", "gt_state": "", "pred_state": ""})
            g = gt.get(t["turn_index"]) or {}
            if g.get("slots"):
                state_pool.append({
                    **base, "type": "state",
                    "gt_state": json.dumps(g, ensure_ascii=False, sort_keys=True),
                    "pred_state": json.dumps(t.get("state_snapshot") or {}, ensure_ascii=False,
                                             sort_keys=True),
                })

    rnd = random.Random(SEED)

    def pick(pool, n, cap=2):
        by, seen = defaultdict(list), Counter()
        for it in pool:
            sig = (it["layer"], it["agent_output"][:80])
            if seen[sig] >= cap:
                continue
            seen[sig] += 1
            by[it["layer"]].append(it)
        for k in by:
            rnd.shuffle(by[k])
        out, keys, i = [], sorted(by), 0
        while len(out) < n and any(by[k] for k in keys):
            k = keys[i % len(keys)]
            if by[k]:
                out.append(by[k].pop())
            i += 1
        return out

    fact_items = pick(fact_pool, N_FACT)
    used = {(x["run_id"], x["turn_index"]) for x in fact_items}
    rest = [x for x in state_pool if (x["run_id"], x["turn_index"]) not in used]
    keep = [x for x in rest if x["gt_state"] == x["pred_state"]]
    bad = [x for x in rest if x["gt_state"] != x["pred_state"]]
    state_items = pick(bad, N_STATE // 2) + pick(keep, N_STATE - N_STATE // 2)

    items = ([dict(x, item_id=f"F-{i:02d}") for i, x in enumerate(fact_items, 1)] +
             [dict(x, item_id=f"S-{i:02d}") for i, x in enumerate(state_items, 1)])

    deliv = deliv_dir()
    out_csv = os.path.join(deliv, "标注表_待标.csv")
    fields = ["item_id", "type", "run_id", "scenario_id", "condition", "layer",
              "turn_index", "user_input", "agent_output", "gt_state", "pred_state",
              "A_label", "B_label", "备注"]
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for it in items:
            w.writerow({**it, "A_label": "", "B_label": "", "备注": ""})

    cover = Counter(f"{it['type']}/{it['layer']}" for it in items)
    with open(os.path.join(deliv, "标注_抽样说明.md"), "w", encoding="utf-8") as f:
        f.write("# 标注抽样说明（A-P2-7）\n\n")
        f.write(f"- 生成脚本：`tools/make_annotation_real.py`（seed={SEED}，可复现）\n")
        f.write("- 抽样池：`data/runs/`（B 的真实运行记录：clean 24 + injected 24 + fixed 3）\n")
        f.write(f"- 样本量：事实 {len(fact_items)} 条 + 状态 {len(state_items)} 条 = {len(items)} 条\n")
        f.write("- 标注口径：事实类 `对 / 错 / 无事实`；状态类 `保持 / 错乱`\n")
        f.write("- 真值依据：`config/knowledge_base.json`（13 条权威条目，已排除 2 条人为矛盾条目）\n\n")
        f.write("## 分层覆盖\n\n| 类型/层 | 条数 |\n|---|---|\n")
        for k, v in sorted(cover.items()):
            f.write(f"| {k} | {v} |\n")

    print(f"[OK] {len(items)} 条 → {out_csv}")
    print("覆盖：", dict(sorted(cover.items())))


if __name__ == "__main__":
    main()
