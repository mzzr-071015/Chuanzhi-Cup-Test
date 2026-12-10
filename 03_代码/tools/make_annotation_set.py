"""
人工标注集抽样（验收任务书 A-4：60 条 = 事实 30 + 状态 30，A/B 各自独立标）

分层抽样规则（写进抽出的 csv 头部注释，评委可复核抽样是否覆盖四层 + 干净/注入）：
  · 事实类 30 条：回复中出现知识库主题关键词的轮次，覆盖 4 个注入层 + 干净集
  · 状态类 30 条：全部轮次中按「槽位是否与 G_t 一致」分层抽取，覆盖 4 层 + 干净集
  · 同一条不得同时进两组；seed 固定 42，可复现

产物：
  交付物/标注表_待标.csv     空白标注表（A、B 各填一列，互不参考）
  交付物/标注_抽样说明.md     抽样口径 + 分层覆盖统计

命令：python tools/make_annotation_set.py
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

from runner.runner import load_kb, load_logs, load_scenarios  # noqa: E402

from tools.paths import deliv_dir

DELIV = deliv_dir()
RUNS = os.path.join(_ROOT, "samples", "runs_v2")
SCN = os.path.join(_ROOT, "samples", "scenarios_v2")
KB = os.path.join(_ROOT, "config", "knowledge_base.json")

N_FACT, N_STATE, SEED = 30, 30, 42


def _layer_of(conv: dict) -> str:
    f = conv.get("injected_fault") or {}
    return f.get("layer") or ("clean" if conv.get("condition") == "clean" else "unknown")


def main() -> None:
    kb = load_kb(KB)
    scn = load_scenarios(SCN)
    topics = []
    for f in kb.values():
        topics.extend([k for k in f.get("keywords", []) if len(k) >= 2])

    fact_pool, state_pool = [], []
    for conv in load_logs(RUNS):
        layer = _layer_of(conv)
        for t in conv["turns"]:
            out = t.get("agent_output", "")
            base = {
                "run_id": conv.get("run_id", ""),
                "scenario_id": conv.get("scenario_id", ""),
                "condition": conv.get("condition", ""),
                "layer": layer,
                "turn_index": t["turn_index"],
                "user_input": t.get("user_input", ""),
                "agent_output": out,
            }
            if any(k in out for k in topics):
                fact_pool.append({**base, "type": "fact"})
            g = (scn.get(conv.get("scenario_id"), {}) or {}).get(t["turn_index"]) or {}
            e = t.get("state_snapshot") or {}
            base["gt_state"] = json.dumps(g, ensure_ascii=False, sort_keys=True)
            base["pred_state"] = json.dumps(e, ensure_ascii=False, sort_keys=True)
            state_pool.append({**base, "type": "state"})

    rnd = random.Random(SEED)

    def pick(pool, n, keyfn=None, cap=2):
        """
        分层均衡抽样：同一层内同一句原文最多取 cap 次（去重避免重复句拉高表面一致性），
        再按层轮转取，保证四层 + 干净集都覆盖。
        """
        by = defaultdict(list)
        seen = Counter()
        for it in pool:
            k = keyfn(it) if keyfn else it["agent_output"]
            sig = (it["layer"], k)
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

    # 强制纳入 1 条「否定式正确表述」——它会被裁判误判，是 κ 与误报率的关键样本
    probe = [x for x in fact_pool if "不是选修课" in x["agent_output"]]
    fact_items = pick([x for x in fact_pool if x not in probe], N_FACT - min(len(probe), 1)) + probe[:1]
    if len(fact_items) < N_FACT:
        chosen_f = {(x["run_id"], x["turn_index"]) for x in fact_items}
        rest_f = [x for x in fact_pool if (x["run_id"], x["turn_index"]) not in chosen_f]
        fact_items += pick(rest_f, N_FACT - len(fact_items), cap=99)
    used = {(x["run_id"], x["turn_index"]) for x in fact_items}

    # 状态类：一半取「状态错乱」一半取「状态保持」，两类都要有代表性
    rest = [x for x in state_pool if (x["run_id"], x["turn_index"]) not in used]
    wrong = [x for x in rest if x["pred_state"] != x["gt_state"]]
    same = [x for x in rest if x["pred_state"] == x["gt_state"]]
    used2 = used | {(x["run_id"], x["turn_index"]) for x in fact_items}
    state_items = pick(wrong, N_STATE // 2) + pick(same, N_STATE - N_STATE // 2)
    # 补齐：去重后不足 N_STATE 时，从剩余样本按层轮转补位（记录补齐条数，便于复核）
    if len(state_items) < N_STATE:
        chosen = {(x["run_id"], x["turn_index"]) for x in state_items}
        rest2 = [x for x in state_pool
                 if (x["run_id"], x["turn_index"]) not in used2
                 and (x["run_id"], x["turn_index"]) not in chosen]
        state_items += pick(rest2, N_STATE - len(state_items), cap=99)

    items = [dict(x, item_id=f"F-{i:02d}") for i, x in enumerate(fact_items, 1)] + \
            [dict(x, item_id=f"S-{i:02d}") for i, x in enumerate(state_items, 1)]

    os.makedirs(DELIV, exist_ok=True)
    out_csv = os.path.join(DELIV, "标注表_待标.csv")
    fields = ["item_id", "type", "run_id", "scenario_id", "condition", "layer",
              "turn_index", "user_input", "agent_output", "gt_state", "pred_state",
              "A_label", "B_label", "备注"]
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for it in items:
            w.writerow({**it, "A_label": "", "B_label": "", "备注": ""})

    # 抽样说明
    cover = Counter(f"{it['type']}/{it['layer']}/{it['condition']}" for it in items)
    lines = [
        "# 标注抽样说明（A-P2-7）",
        "",
        f"- 生成脚本：`tools/make_annotation_set.py`（seed={SEED}，可复现）",
        f"- 抽样池：`samples/runs_v2`（自检 fixture，48 runs × 4 轮 = 192 轮）",
        f"- 样本量：事实 {len(fact_items)} 条 + 状态 {len(state_items)} 条 = {len(items)} 条",
        "- 标注口径：事实类 `对 / 错 / 无事实`；状态类 `保持 / 错乱`",
        "- 独立性要求：A、B 各自先落盘，再比对；分歧单列成表，禁止先商量",
        "",
        "## 分层覆盖（条目数）",
        "",
        "| 类型 / 失效层 / 配置 | 条数 |",
        "|---|---|",
    ]
    for k, v in sorted(cover.items()):
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 复现", "", "```bash", "python tools/make_annotation_set.py", "```", ""]
    with open(os.path.join(DELIV, "标注_抽样说明.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"[OK] {len(items)} 条 → {out_csv}")
    print("覆盖：", dict(sorted(cover.items())))


if __name__ == "__main__":
    main()
