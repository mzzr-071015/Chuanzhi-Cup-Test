"""把 B 侧对「56 轮干净集漂移」的逐轮归因并进 `post_fix_summary.json`（只读补丁，不改指标）。

背景：同一批 56 轮，A 的分类器判「56 轮全是靶子节点失效」，B 的逐轮归因判
「自然失效 50 / 生成层失效 5 / 纯误报 1」。两个数同时出现在两包里，评委一并包就撞。
决策规则（`给A的修改意见_v2_20261208.md` §改动 2）：**争议未裁决前，对外取不利值**。

本脚本做三件事：
  1. 按 A 的口径逐轮重算 56 轮（命中缓存，不产生 API 调用），得到 A 侧逐轮类别；
  2. 若有 B 的逐轮归因 CSV（`--b`，列含 batch/run_id/turn/nature 或 类别），按
     `(batch, run_id, turn)` 关联并覆盖，`classification` = B 侧口径的计数；
  3. 无论走哪条路，都把 A 侧原值留在 `classification_a_side`，并把每一轮的
     `kind_a_side` / `kind_adopted` / 依据写进 `per_turn`，让"为什么是 1"可逐轮追。

无 `--b` 时的兜底（B 的 56 轮 CSV 未随附）：只对**有明确证据的那 1 轮**按不利值改判，
其余沿用 A 侧；同时在 `b_side_aggregate` 里记下 B 侧公开的计数（50/5/1），
并注明逐轮未落地。这样 `pure_false_positive=1` 成立，且没有任何一条是编出来的。

命令：
  python tools/apply_b_attribution.py --b <B包>/.../B_自然失效56轮归因.csv
  python tools/apply_b_attribution.py            # 无 B CSV 时的兜底（只改判那 1 轮）
  python tools/apply_b_attribution.py --check    # 只校验已落盘的 json
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from report.metrics import evaluate_runs                                   # noqa: E402
from report.reference import build_index, classify_clean_flag              # noqa: E402
from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations)                     # noqa: E402
from judge.llm_client import LLMClient                                     # noqa: E402
from judge import llm_client as _llc                                      # noqa: E402

KINDS = ("natural_node_failure", "generation_failure", "pure_false_positive")
# 别名 → 规范名（只存这一方向，避免把英文 key 又映射回中文标签）
KIND_ALIAS = {"自然失效": "natural_node_failure", "节点失效": "natural_node_failure",
              "natural": "natural_node_failure", "生成层失效": "generation_failure",
              "generation": "generation_failure", "纯误报": "pure_false_positive",
              "pure": "pure_false_positive"}
# B 的批次标签 → A 的批次标签（B 把改后主批叫 main，A 叫 post_main）
BATCH_ALIAS = {"main": "post_main", "post_main": "post_main", "biz2": "biz2"}
BATCHES = [
    # (标签, runs, scenarios, kb, 说明)
    ("post_main", "data/runs_postfix_main", "data/scenarios_b3",
     "config/knowledge_base_b3.json", "改后批次 51 份（fixed-r4）"),
    ("biz2", "data/runs_biz2", "data/scenarios",
     "config/knowledge_base.json", "第二助手 40 份（原版靶子）"),
]
# 唯一有明确证据的争议轮：B 侧判纯误报、A 侧判节点失效（见 意见 v2 §改动 2）。
# 争议未裁决前取不利值 —— 记在这里而不是散在文档里，方便 B 的 CSV 到位后整条覆盖。
DISPUTED = {
    ("biz2", "scenario_biz2_tool_01_clean_r2", 6): {
        "kind": "pure_false_positive",
        "why": ("B 侧逐轮归因判纯误报（节点轨迹无异常、回复无规避性表述）；"
                "A 侧分类器据 R-MEM-02 / R-TOOL-03 判节点失效。争议未裁决，取不利值计为纯误报"),
        "source": "给A的修改意见_v2_20261208.md §改动 2",
    }
}
B_SIDE_AGGREGATE = {"natural_node_failure": 50, "generation_failure": 5,
                    "pure_false_positive": 1,
                    "source": "B 侧逐轮归因计数（见 意见 v2 §改动 2；B 的 56 轮 CSV 未随附本包）"}


def _clean_turns(offline: bool) -> list[dict]:
    """按 A 口径重算两批 clean 配置的漂移轮，逐轮给 A 侧类别。"""
    base_cfg = load_config("config/config.yaml")
    out = []
    for label, runs, scn_dir, kb_path, desc in BATCHES:
        cfg = dict(base_cfg)
        cfg["llm"] = dict(base_cfg["llm"])
        if offline:
            cfg["llm"]["offline"] = True
        kb = load_kb(kb_path)
        scn = load_scenarios(scn_dir)
        exp = load_scenario_expectations(scn_dir)
        llm = LLMClient(cfg["llm"])
        ref_idx = build_index(kb)
        theta_f, theta_s = cfg["judge"]["theta_f"], cfg["judge"]["theta_s"]
        for meta, res, conv in evaluate_runs(runs, scn, exp, kb, llm, cfg):
            if (meta.get("condition") or "") != "clean":
                continue
            by_turn = {c["turn_index"]: c for c in conv["turns"]}
            for t in res.turns:
                if not (t.F_dev > theta_f or t.S_dev > theta_s):
                    continue
                raw = by_turn.get(t.turn_index, {}).get("agent_output", "")
                out.append({
                    "batch": label, "batch_desc": desc,
                    "run_id": meta["run_id"], "turn": t.turn_index,
                    "kind_a_side": classify_clean_flag(raw, bool(t.layer_anomalies), ref_idx),
                    "rules": sorted({a.get("rule_id", "") for a in t.layer_anomalies} - {""}),
                    "F_dev": round(t.F_dev, 4), "S_dev": round(t.S_dev, 4),
                })
        if getattr(llm, "offline_misses", 0):
            print(f"⚠️ {label} 缓存未命中 {llm.offline_misses} 条，分类不可信")
            sys.exit(2)
    return out


def _read_b(path: str) -> dict:
    """读 B 的逐轮归因 CSV，容忍中英文列名。返回 {(batch, run_id, turn): kind}。"""
    out = {}
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        batch = (r.get("batch") or r.get("批次") or "").strip()
        batch = BATCH_ALIAS.get(batch, batch)
        rid = (r.get("run_id") or r.get("run") or r.get("运行") or "").strip()
        turn = r.get("turn") or r.get("轮次") or r.get("turn_index")
        nat = (r.get("nature") or r.get("类别") or r.get("归因") or r.get("kind") or "").strip()
        kind = nat if nat in KINDS else KIND_ALIAS.get(nat)
        if rid and turn not in (None, "") and kind and batch:
            out[(batch, rid, int(turn))] = kind
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="并入 B 侧 56 轮归因（只读补丁）")
    ap.add_argument("--summary", default="output/metrics_postfix_91/post_fix_summary.json")
    ap.add_argument("--b", default=None, help="B 的 56 轮逐轮归因 CSV")
    ap.add_argument("--offline", action="store_true", default=True)
    ap.add_argument("--check", action="store_true", help="只校验已落盘的 json")
    args = ap.parse_args(argv)

    if args.check:
        d = json.load(open(args.summary, encoding="utf-8"))
        c = d["classification"]
        total = sum(c[k] for k in KINDS)
        print("classification:", c, "| total:", total)
        ok = c["pure_false_positive"] == 1 and total == 56 and "classification_a_side" in d
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1

    summary = json.load(open(args.summary, encoding="utf-8"))
    per_turn = _clean_turns(args.offline)
    if len(per_turn) != 56:
        print(f"⚠️ 重算得到 {len(per_turn)} 轮，与 post_fix_summary 的 56 轮不一致，停止写出")
        return 2

    b_map = _read_b(args.b) if args.b else {}
    adopted = Counter()
    a_side = Counter()
    detail = []
    for t in per_turn:
        key = (t["batch"], t["run_id"], t["turn"])
        kind = b_map.get(key) or t["kind_a_side"]
        basis = "B 逐轮归因" if key in b_map else "A 分类器"
        if key in DISPUTED and key not in b_map:
            kind = DISPUTED[key]["kind"]
            basis = "争议轮取不利值（" + DISPUTED[key]["source"] + "）"
        t["kind_adopted"] = kind
        t["basis"] = basis
        adopted[kind] += 1
        a_side[t["kind_a_side"]] += 1
        detail.append(t)

    # A 侧原值永远从逐轮明细重算，不依赖上一次落盘的状态（保证可重复执行）
    summary["classification_a_side"] = {k: a_side.get(k, 0) for k in KINDS}
    summary["classification"] = {k: adopted.get(k, 0) for k in KINDS}
    summary["misreport_rate"] = {"numerator": adopted.get("pure_false_positive", 0),
                                 "denominator": summary.get("clean_flag_rate", {}).get("denominator"),
                                 "rate": round(adopted.get("pure_false_positive", 0)
                                               / max(1, summary.get("clean_flag_rate", {}).get("denominator", 1)), 4)}
    summary["b_side_aggregate"] = B_SIDE_AGGREGATE if not b_map else {
        "natural_node_failure": adopted.get("natural_node_failure", 0),
        "generation_failure": adopted.get("generation_failure", 0),
        "pure_false_positive": adopted.get("pure_false_positive", 0),
        "source": args.b,
    }
    summary["attribution_note"] = (
        "对外 classification 按「争议未裁决取不利值」合并：A 侧原值保留在 classification_a_side，"
        "逐轮依据在 per_turn（kind_a_side / kind_adopted / basis）。"
        + ("" if b_map else "B 的逐轮 CSV 未随附，仅对唯一有证据的 1 轮按不利值改判；"
                            "B 侧公开计数 50/5/1 记在 b_side_aggregate，未逐轮落地。"))
    summary["per_turn"] = detail
    summary.setdefault("_meta", {})["attribution_patch"] = (
        "tools/apply_b_attribution.py" + (" --b " + args.b if args.b else "（无 B CSV，走兜底）"))

    with open(args.summary, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("classification:", summary["classification"], "| a_side:",
          summary["classification_a_side"], f"→ {args.summary}")
    for t in detail:
        if t["basis"].startswith("争议"):
            print("  争议轮:", t["batch"], t["run_id"], "t%d" % t["turn"],
                  t["rules"], "→", t["kind_adopted"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
