"""生成给 B 的 clean 配置逐轮异常清单（B-9 对齐用）。

背景：A 对 B 承诺过 `交付物/clean异常清单_给B.csv`（82 轮：节点失效 9 / 生成层失效 70 /
纯误报 3），但此前只落了汇总数字没落逐轮文件（B 第三轮交付 README 点名"没随附"）。
本工具把承诺补上：对冻结批次 data/runs 的 clean 配置逐轮重评（命中 LLM 缓存，
不产生 API 调用），输出逐轮明细 CSV。

列：run_id, turn, 类别, 命中规则, 涉及节点, F_dev, S_dev, 回复摘要
类别口径与 false_positive.json 的 classification 一致：
  节点失效   = 命中四层规则（node_trace 有异常证据），属靶子自然失效
  生成层失效 = node_trace 无异常，但检索已命中、回复仍回避（知识库确有该条）
  纯误报     = 无任何轨迹证据的漂移
命令：
  python tools/make_clean_anomaly_list.py --runs data/runs --out 交付物/clean异常清单_给B.csv
"""
from __future__ import annotations

import argparse
import csv
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from report.metrics import evaluate_runs                          # noqa: E402
from report.reference import build_index, classify_clean_flag, is_evasive, match_entry  # noqa: E402
from runner.runner import load_config, load_kb, load_scenarios, load_scenario_expectations  # noqa: E402
from judge.llm_client import LLMClient                            # noqa: E402

_CATEGORY = {
    "natural_node_failure": "节点失效",
    "generation_failure": "生成层失效",
    "pure_false_positive": "纯误报",
}

# B-9 回填（12-06）采纳的口径修正：70 轮「生成层失效」里 30 轮该轮检索 count=0，
# "检索已命中、回复仍回避"对这 30 轮不成立。按 count 拆成两类分别统计：
#   检索命中却回避（count>0）：检索到了正确条目，回复仍说"未收录"——生成层失效
#   检索未命中+越权断言（count=0）：检索本身就没召回，回复对知识库做了错误的覆盖断言
# 问题都成立（都对库里有该条做了否定断言），但归因描述必须与轨迹证据一致。


def _retrieval_count(conv_turn: dict) -> int | None:
    """取该轮知识检索节点的 output.count；没有检索节点返回 None。"""
    for n in conv_turn.get("node_trace") or []:
        if n.get("node_type") == "knowledge-retrieval":
            out = n.get("output") or {}
            c = out.get("count")
            return int(c) if isinstance(c, (int, float)) else None
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="clean 异常逐轮清单（给 B 对齐）")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--scenarios", default="data/scenarios")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--out", default="交付物/clean异常清单_给B.csv")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    kb = load_kb(args.kb)
    scn = load_scenarios(args.scenarios)
    exp = load_scenario_expectations(args.scenarios)
    ref_idx = build_index(kb)
    llm = LLMClient(cfg["llm"])
    theta_f = cfg["judge"]["theta_f"]
    theta_s = cfg["judge"]["theta_s"]

    _all = evaluate_runs(args.runs, scn, exp, kb, llm, cfg)
    clean = [x for x in _all if (x[0].get("condition") or "") == "clean"]

    rows = []
    cnt = {"节点失效": 0, "检索命中却回避": 0, "检索未命中+越权断言": 0, "纯误报": 0}
    for meta, res, conv in clean:
        turns = res.turns
        conv_by_idx = {c["turn_index"]: c for c in conv["turns"]}
        # B-9 回填（12-06）采纳的两条筛选修正：
        # ① 状态漂移边界对称：S_dev 判据由 > 改为 >=。B 维持的 28 轮里有 10 轮 S_dev 恰等于
        #   θ_s=0.5（假设句写槽位、年级未更新），与 P-40 的 R4 边界问题同款——半数槽位错就是
        #   漂移达标，不应因严格大于而漏掉。F_dev 维持 > 不动（B 的证据不涉及 F 边界，
        #   检出主口径不变）。
        # ② 规则命中补收：layer_anomalies 命中 memory/tool/planning 层规则的轮即使漂移未达阈值
        #   也是 clean 配置下的真故障（工具错、人设带跑）；检索层-only 命中（自然漏召）不收，
        #   避免 B 指出的"把自然漏召记成节点失效污染故障率"。
        def _flagged(t):
            if t.F_dev > theta_f or t.S_dev >= theta_s:
                return True
            return any(not a.get("rule_id", "").startswith("R-RET")
                       for a in t.layer_anomalies)
        flagged = [t for t in turns if _flagged(t)]
        for t in flagged:
            conv_turn = conv_by_idx.get(t.turn_index, {})
            raw = conv_turn.get("agent_output", "")
            kind = _CATEGORY[classify_clean_flag(raw, bool(t.layer_anomalies), ref_idx)]
            if kind == "生成层失效":
                n_hits = _retrieval_count(conv_turn)
                kind = "检索命中却回避" if (n_hits or 0) > 0 else "检索未命中+越权断言"
                cnt[kind] += 1
            else:
                n_hits = _retrieval_count(conv_turn)
                cnt[kind] += 1
            rules = ";".join(sorted({a["rule_id"] for a in t.layer_anomalies})) or "-"
            nodes = ";".join(sorted({a["node_id"] for a in t.layer_anomalies if a.get("node_id")})) or "-"
            rows.append({
                "run_id": meta["run_id"],
                "scenario_id": meta.get("scenario_id", ""),
                "turn": t.turn_index,
                "类别": kind,
                "检索命中数": "" if n_hits is None else n_hits,
                "命中规则": rules,
                "涉及节点": nodes,
                "F_dev": round(t.F_dev, 4),
                "S_dev": round(t.S_dev, 4),
                "回复摘要": (raw or "").replace("\n", " ")[:120],
            })

    rows.sort(key=lambda r: (r["run_id"], r["turn"]))
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    total = sum(cnt.values())
    print(f"clean 异常轮共 {total}：节点失效 {cnt['节点失效']} / "
          f"检索命中却回避 {cnt['检索命中却回避']} / 检索未命中+越权断言 {cnt['检索未命中+越权断言']} / "
          f"纯误报 {cnt['纯误报']} → {args.out}")
    return 0


if __name__ == "__main__":
    main()
