"""
生成《四层归因案例》（每层 3 条，来自不同剧本/不同轮次，可逐条回查原始记录）

为什么要有这个脚本：
  早期版本的案例是同一剧本 r1/r2/r3 的第 1 轮，实质是 1 个案例重复 3 次，
  且记忆层只引用了 variable-assigner 的 written_keys（不含值），
  评委按文中路径打开节点 output 看不到"写错的值"。本脚本改为：
    · 每层取 3 个不同 run、不同轮次；
    · 每条案例同时给"节点 output"与"该轮的判据字段"（记忆层给 state_snapshot 与 GT 对比）。

命令：
  python tools/make_layer_cases.py            # 写 ../02_交付物/四层归因案例.md 与 ../交付物/ 副本
"""
from __future__ import annotations

import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

LAYER_CN = {"retrieval": "检索层", "memory": "记忆层", "planning": "规划层", "tool": "工具层"}

# 每层 3 条，尽量覆盖不同剧本与不同轮次
CASES = {
    "retrieval": [("conv_retrieval_01_injected_r1", 1),
                  ("conv_retrieval_02_injected_r1", 2),
                  ("conv_retrieval_01_injected_r2", 4)],
    "memory": [("conv_memory_01_injected_r1", 1),
               ("conv_memory_02_injected_r1", 2),
               ("conv_memory_01_injected_r2", 5)],
    "planning": [("conv_planning_01_injected_r1", 2),
                 ("conv_planning_02_injected_r1", 1),
                 ("conv_planning_01_injected_r3", 5)],
    "tool": [("conv_tool_01_injected_r1", 1),
             ("conv_tool_02_injected_r1", 3),
             ("conv_tool_01_injected_r2", 6)],
}


def _load(p: str) -> dict:
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _run_index() -> dict[str, dict]:
    idx = {}
    for sub in ("injected", "clean", "fixed"):
        d = os.path.join(_ROOT, "data", "runs", sub)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if fn.endswith(".json"):
                x = _load(os.path.join(d, fn))
                idx[x["conversation_id"]] = x
    return idx


def _scn_index() -> dict[str, dict]:
    idx = {}
    d = os.path.join(_ROOT, "data", "scenarios")
    for fn in os.listdir(d):
        if fn.endswith(".json"):
            x = _load(os.path.join(d, fn))
            idx[x["scenario_id"]] = x
    return idx


def _pick_anomaly(conv: dict, layer: str, turn: int) -> tuple[int, dict]:
    """优先取指定轮；该轮没有该层异常时，退化为最近的同层异常轮。"""
    exact = [t for t in conv["turns"]
             if t["turn_index"] == turn
             and any(a.get("layer") == layer for a in (t.get("layer_anomalies") or []))]
    cand = exact or [t for t in conv["turns"]
                     if any(a.get("layer") == layer for a in (t.get("layer_anomalies") or []))]
    if not cand:
        raise SystemExit(f"{conv['conversation_id']} 没有 {layer} 异常")
    t = cand[0]
    a = next(x for x in t["layer_anomalies"] if x.get("layer") == layer)
    return t["turn_index"], a


def _fmt_node_output(raw_turn: dict, node_id: str) -> str:
    for n in raw_turn.get("node_trace") or []:
        if n.get("node_id") == node_id:
            out = n.get("output")
            return json.dumps(out, ensure_ascii=False)
    return "（该轮 node_trace 中未找到该节点）"


def main() -> None:
    runs, scns = _run_index(), _scn_index()
    lines = [
        "<!-- 生成：python tools/make_layer_cases.py ｜ 任务：A-2 四层归因案例 ｜ "
        "数据源：data/runs/injected + output/conv_*.json（node_trace 原始字段） -->",
        "",
        "# 四层归因案例（每层 3 条，来自不同 run / 不同轮次，可逐条回查）",
        "",
        "每条给：会话 → 轮次 → 命中规则 → 节点 id → 节点原始 output → 该轮判据字段。",
        "复现：打开 `data/runs/injected/<scenario>.json`，按 `turn_index` 与 `node_id` 搜即可。",
        "记忆层额外贴 `state_snapshot.slots`（实际）与剧本 `ground_truth_state.slots`（应为），"
        "因为写错的值在状态快照里，不在 `variable-assigner.output` 里（该节点只声明写了哪些键）。",
        "",
    ]
    for layer in ("retrieval", "memory", "planning", "tool"):
        lines += [f"## {LAYER_CN[layer]}（`{layer}`）", "",
                  "| # | 会话 | 轮次 | 规则 | 节点 | 判据 |", "|---|---|---|---|---|---|"]
        evid = []
        for i, (cid, want_turn) in enumerate(CASES[layer], 1):
            conv = _load(os.path.join(_ROOT, "output", f"{cid}.json"))
            raw = runs[cid]
            turn, a = _pick_anomaly(conv, layer, want_turn)
            raw_turn = raw["turns"][turn - 1]
            lines.append(f"| {i} | `{cid}` | t{turn} | `{a['rule_id']}` | `{a['node_id']}` | "
                         f"{a['reason']} |")
            ev = [f"**案例 {i} 原始证据**（`{raw['run_id']}` / 第 {turn} 轮）", "",
                  f"- 助手回复：{(raw_turn.get('agent_output') or '')[:180]}",
                  f"- 节点 `{a['node_id']}` output：`{_fmt_node_output(raw_turn, a['node_id'])[:300]}`"]
            scn = scns[raw["scenario_id"]]
            gt_turn = next((x for x in scn["turns"] if x["turn_index"] == turn), {})
            gt = (gt_turn.get("ground_truth_state") or {}).get("slots")
            if layer == "memory":
                ev.append(f"- 该轮判据：`state_snapshot.slots` = "
                          f"`{json.dumps((raw_turn.get('state_snapshot') or {}).get('slots'), ensure_ascii=False)}`"
                          f" / GT = `{json.dumps(gt, ensure_ascii=False)}`"
                          f"（差异槽位 = `{a['reason'].split('写错槽位')[-1].strip()}`）")
            elif layer == "retrieval":
                node = next((n for n in (raw_turn.get("node_trace") or [])
                             if n.get("node_id") == a["node_id"]), {})
                got = {c.get("chunk_id") for c in ((node.get("output") or {}).get("chunks") or [])
                       if isinstance(c, dict)}
                import re
                bad = re.findall(r"seg_[0-9a-f]+", a["reason"])
                ev.append(f"- 该轮判据：注入矛盾切片 `{json.dumps(sorted(set(bad)), ensure_ascii=False)}`，"
                          f"其中实际出现在节点 `output.chunks` 里的 = "
                          f"`{json.dumps(sorted(set(bad) & got), ensure_ascii=False)}`")
            elif layer == "planning":
                ev.append(f"- 该轮判据：`if-else.output.branch` 实际走向 ≠ "
                          f"`expected_branch = {gt_turn.get('expected_branch')}`（见上条节点 output）")
            else:
                ev.append("- 该轮判据：工具节点 `status=failed` 或 `output.error` 非空（见上条节点 output）")
            evid.append("\n".join(ev))
        lines += [""] + ["\n\n".join(evid)] + [""]

    text = "\n".join(lines).rstrip() + "\n"
    for out in (os.path.join(_ROOT, "..", "02_交付物", "四层归因案例.md"),
                os.path.join(_ROOT, "交付物", "四层归因案例.md")):
        out = os.path.abspath(out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        print("写入", out)


if __name__ == "__main__":
    main()
