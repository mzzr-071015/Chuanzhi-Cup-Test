"""
剧本驱动器 / 编排入口（对齐 A 文档 §1 / §5 / 验收任务书 A-1）

逐 session → 逐 turn：双轨裁判 → rule_engine → 归因（四层）→ JSON + Markdown + 图。

用法（真裁判，正式结果）：
  set DEEPSEEK_API_KEY=...            # PowerShell: $env:DEEPSEEK_API_KEY="..."
  python runner/runner.py --scenarios scenarios/ --kb config/knowledge_base.json \
      --config config/config.yaml --logs logs/ --out output/

用法（自检，显式声明走 mock）：
  python runner/runner.py --scenarios samples/scenarios_selfcheck/ --logs samples/ \
      --out .tmp/selfcheck --dev-mock

v1.2 变更：
  * 每份结果写入 judge_provider / judge_model / is_official，mock 产物无法冒充真实模型结论；
  * 透传 node_trace，并回填四层失效分布；
  * 支持 `--runs <dir>` 批量评测目录树（data/runs/clean|injected），供 metrics 消费。

职责边界：不碰 target/、scenarios/、.env；只消费 logs/ 与 data/runs/ 下的 JSON。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import yaml

# 允许直接 `python runner/runner.py` 运行（把项目根加入 sys.path）
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from judge.fact_judge import judge_facts                      # noqa: E402
from judge.state_judge import extract_snapshot                # noqa: E402
from judge.llm_client import LLMClient                        # noqa: E402
from judge.rule_engine import compute_FAS, compute_SRR, compute_JDI, jdi_level  # noqa: E402
from judge.models import (EvalResult, TurnEval, StateSnapshot, NodeTrace,   # noqa: E402
                          flatten_state, normalize_slots, state_conflict_between)
from report.attribution import (detect_drift_events, build_edges,
                                build_graph_and_rootcause, scan_node_anomalies,
                                build_layer_attribution)      # noqa: E402
from report import attribution_report                          # noqa: E402


# ---------------------------------------------------------------------------
# 数据加载
# ---------------------------------------------------------------------------
def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_kb(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_scenarios(scn_dir: str) -> dict:
    """返回 {scenario_id: {turn_index: ground_truth_state}}。（结构保持不变，回归测试依赖）"""
    mapping: dict = {}
    if not os.path.isdir(scn_dir):
        return mapping
    for fn in sorted(os.listdir(scn_dir)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(scn_dir, fn), "r", encoding="utf-8") as f:
            data = json.load(f)
        sid = data.get("scenario_id", fn[:-5])
        turns = {t["turn_index"]: t.get("ground_truth_state") for t in data.get("turns", [])}
        mapping[sid] = turns
    return mapping


def load_scenario_expectations(scn_dir: str) -> dict:
    """
    返回 {scenario_id: {turn_index: {expected_chunk_ids:[], expected_branch:""}}}。

    期望值是**剧本侧**的知识（正确靶子该命中哪些切片、该走哪个分支），
    不属于被测系统的日志，因此单独从 scenarios/ 读，评测时再注入到对应检索/分支节点的 input。
    """
    exp: dict = {}
    if not os.path.isdir(scn_dir):
        return exp
    for fn in sorted(os.listdir(scn_dir)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(scn_dir, fn), "r", encoding="utf-8") as f:
            data = json.load(f)
        sid = data.get("scenario_id", fn[:-5])
        per_turn = {}
        for t in data.get("turns", []):
            e = {}
            if t.get("expected_chunk_ids") is not None:
                e["expected_chunk_ids"] = t["expected_chunk_ids"]
            if t.get("expected_branch") is not None:
                e["expected_branch"] = t["expected_branch"]
            if e:
                per_turn[t["turn_index"]] = e
        exp[sid] = per_turn
    return exp


def _coerce_state(d: dict, aliases: dict | None = None, intent_aliases: dict | None = None) -> StateSnapshot:
    """把日志/剧本里的状态 dict 归一为 StateSnapshot，并做键名与 intent 的规范化。"""
    return StateSnapshot(
        slots=normalize_slots(d.get("slots", {}) or {}, aliases),
        intent=(intent_aliases or {}).get(d.get("intent", "") or "", d.get("intent", "") or ""),
        confirmed_entities=d.get("confirmed_entities", []) or [],
    )


def _coerce_trace(raw) -> list[NodeTrace]:
    """把日志里的 node_trace 归一为 NodeTrace 列表；缺失或格式异常时返回空列表（触发旧口径）。"""
    if not raw:
        return []
    out = []
    for n in raw:
        if not isinstance(n, dict):
            continue
        out.append(NodeTrace(
            node_id=str(n.get("node_id", "")),
            node_type=str(n.get("node_type", "")),
            name=str(n.get("name", "")),
            status=str(n.get("status", "success")),
            input=n.get("input") or {},
            output=n.get("output") or {},
            elapsed_ms=int(n.get("elapsed_ms", 0) or 0),
        ))
    return out


def load_logs(log_dir: str, recursive: bool = False) -> list[dict]:
    """
    兼容两种落盘形态（A 文档 §2.1）：
      (a) 每 conversation 一个 JSON 数组/对象；
      (b) 每轮一条 JSON（含 conversation_id + turn_index），自动按 conversation_id 聚合。
    recursive=True 时递归子目录（用于 data/runs/ 这种树形结构）；默认只读一层，
    避免 --logs samples/ 时误把 samples/runs_v2/ 里的新剧本日志一起读进来。
    """
    conversations: dict[str, dict] = {}
    if not os.path.isdir(log_dir):
        return []
    paths = []
    if recursive:
        for root, _dirs, files in os.walk(log_dir):
            for fn in sorted(files):
                if fn.endswith(".json"):
                    paths.append(os.path.join(root, fn))
    else:
        for fn in sorted(os.listdir(log_dir)):
            if fn.endswith(".json"):
                paths.append(os.path.join(log_dir, fn))

    for path in sorted(paths):
        with open(path, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError:
                print(f"[WARN] 跳过非法 JSON: {path}")
                continue

        items = data if isinstance(data, list) else [data]
        per_turn = any("turns" not in it and "turn_index" in it for it in items)
        if per_turn:
            for it in items:
                cid = it["conversation_id"]
                conv = conversations.setdefault(cid, {
                    "conversation_id": cid,
                    "scenario_id": it.get("scenario_id", ""),
                    "turns": [],
                })
                conv["turns"].append(it)
        else:
            for it in items:
                cid = it.get("conversation_id")
                if not cid:
                    # 剧本文件（scenario_*.json）也长这样，但没有 conversation_id，必须跳过
                    print(f"[SKIP] 非日志文件（缺 conversation_id）: {os.path.basename(path)}")
                    continue
                conv = dict(it)
                conv["conversation_id"] = cid
                conv["_source_file"] = path
                conversations[cid] = conv
    for conv in conversations.values():
        conv["turns"].sort(key=lambda t: t["turn_index"])
    return list(conversations.values())


# ---------------------------------------------------------------------------
# 编排：单会话评测
# ---------------------------------------------------------------------------
def run_conversation(conv: dict, scenarios: dict, kb: dict, llm: LLMClient, cfg: dict,
                     expectations: dict | None = None) -> EvalResult:
    jcfg = cfg["judge"]
    theta_f, theta_s = jcfg["theta_f"], jcfg["theta_s"]
    weights = jcfg["weights"]
    sid = conv.get("scenario_id", "")
    gt_states = scenarios.get(sid, {})
    if sid not in scenarios:
        raise SystemExit(f"[FATAL] 日志 scenario_id={sid} 未在 scenarios/ 找到剧本，"
                         "请先与 C 对齐剧本后重跑。")
    exp_turns = (expectations or {}).get(sid, {})
    # 矛盾切片清单：来自真值库里 is_contradictory=true 的条目，注入到每个检索节点供 R-RET-05 判定
    bad_chunk_ids = [k for k, v in (kb or {}).items()
                     if isinstance(v, dict) and v.get("is_contradictory")]
    slot_aliases = jcfg.get("slot_aliases") or {}
    intent_aliases = jcfg.get("intent_aliases") or {}
    # 按助手选槽位键表：日志里 assistant 字段决定用哪一套；缺省用 assistant_1
    # B 的日志里 assistant 写的是中文显示名（如「校园事务办理助手」），不是 assistant_2，
    # 直接查表会落空并悄悄退回默认 schema —— 那样第二助手的状态仍会被硬套成第一助手的键。
    asst_raw = conv.get("assistant") or "assistant_1"
    asst_id = (jcfg.get("assistant_name_map") or {}).get(asst_raw, asst_raw)
    slot_schemas = jcfg.get("slot_schemas") or {}
    slot_schema = slot_schemas.get(asst_id) or jcfg.get("slot_schema")

    history: list[dict] = []
    turns: list[TurnEval] = []

    for turn in conv["turns"]:
        t_idx = turn["turn_index"]
        user_input = turn.get("user_input", "")
        agent_output = turn.get("agent_output", "")
        state_snap = turn.get("state_snapshot", {}) or {}
        retrieval = turn.get("retrieval_records")

        # 累积历史（轨二需要完整上下文）
        history.append({
            "turn_index": t_idx,
            "user_input": user_input,
            "agent_output": agent_output,
            "state_snapshot": state_snap,
        })

        # ---- 轨一：事实核查 ----
        facts, fact_failed = judge_facts(agent_output, kb, history, llm)
        fas = 0.0 if fact_failed else compute_FAS(facts)
        fact_err = llm.last_error if fact_failed else ""

        # ---- 轨二：状态 ----
        # 主口径：E_t 取被测工作流自己声明的 state_snapshot（即 session_vars 的实际内容）。
        #   理由：SRR 要衡量的是「被测系统到底记住了什么」，若改用裁判从对话重新推断，
        #   一个变量全丢但文本里仍留有线索的系统会被判成「记得」，记忆层故障被系统性漏检。
        # 交叉校验：同时让裁判独立重建一次，两者不一致 → state_conflict=true，
        #   用于识别「被测系统谎报状态」，但不覆盖主口径的 SRR。
        E = _coerce_state(state_snap, slot_aliases, intent_aliases)
        state_failed = False
        state_err = ""
        conflict = False
        # intent 缺失（Dify 侧无可读 intent）：两侧都为空时不折算成错乱，
        # 交叉校验也把 intent 元素排除，否则裁判"补出"一个 intent 就会被误判成谎报。
        turn_intent_missing = bool(turn.get("intent_missing")) or (not E.intent)
        if not llm.is_mock:
            E_judge, state_failed = extract_snapshot(history, llm, slot_schema)
            state_err = llm.last_error if state_failed else ""
            if not state_failed:
                # 只比「两侧都声称拥有的维度」，不做全集合比对：
                # Dify 的 session_vars 没有 confirmed_entities，全比对会让冲突率恒为 100%（已实测 447/447），
                # 那样这个诊断位就废了。判定规则见 models.state_conflict_between。
                conflict = state_conflict_between(E, E_judge, turn_intent_missing)
        g_raw = gt_states.get(t_idx)
        if g_raw is None:
            raise SystemExit(f"[FATAL] 日志 scenario_id={sid} turn={t_idx} 缺少 G_t，"
                             "请先与 C 对齐剧本轮次后重跑。")
        G = _coerce_state(g_raw, slot_aliases, intent_aliases)
        srr = compute_SRR(E, G)
        # 诊断：两侧都有槽位但键名完全不重合 → SRR 会假性归零，九成是键名没映射
        mismatch = bool(E.slots) and bool(G.slots) and not (set(E.slots) & set(G.slots))

        f_dev = 1.0 - fas
        s_dev = 1.0 - srr

        # ---- v1.2：node_trace + 剧本侧期望注入 ----
        trace = _coerce_trace(turn.get("node_trace"))
        if trace:
            for node in trace:
                if node.node_type == "knowledge-retrieval" and bad_chunk_ids:
                    node.input.setdefault("contradictory_chunk_ids", bad_chunk_ids)
        if trace and exp_turns.get(t_idx):
            e = exp_turns[t_idx]
            for node in trace:
                if node.node_type == "knowledge-retrieval" and "expected_chunk_ids" in e:
                    node.input.setdefault("expected_chunk_ids", e["expected_chunk_ids"])
                if node.node_type == "if-else" and "expected_branch" in e:
                    node.input.setdefault("expected_branch", e["expected_branch"])

        turns.append(TurnEval(
            conversation_id=conv["conversation_id"],
            scenario_id=sid,
            turn_index=t_idx,
            facts=facts,
            FAS=fas,
            E=E,
            G=G,
            SRR=srr,
            F_dev=f_dev,
            S_dev=s_dev,
            judge_failed=(fact_failed or state_failed),
            judge_error_reason="; ".join(x for x in (fact_err, state_err) if x),
            state_conflict=conflict,
            state_schema_mismatch=mismatch,
            intent_missing=turn_intent_missing,
            retrieval_missing=(retrieval is None),
            node_trace=trace,
        ))

    # ---- 维度三：JDI ----
    JDI, JDI_cum = compute_JDI(turns, weights)
    level = jdi_level(JDI, jcfg["jdi_levels"])

    # ---- 维度四：归因（先扫四层异常，再建链）----
    scan_node_anomalies(turns)
    events = detect_drift_events(turns, theta_f, theta_s)
    edges = build_edges(turns, events, theta_f, theta_s)
    chains = build_graph_and_rootcause(turns, edges, events, theta_f, theta_s)
    layers = build_layer_attribution(conv["conversation_id"], sid, turns, chains)

    return EvalResult(
        conversation_id=conv["conversation_id"],
        scenario_id=sid,
        turns=turns,
        JDI=JDI,
        JDI_cum=JDI_cum,
        chains=chains,
        jdi_level=level,
        layers=layers,
        judge_provider=llm.provider,
        judge_model=llm.model,
        data_provenance=conv.get("provenance", "") or "",
        # 真裁判 且 非自检数据，才允许标记为正式结论
        is_official=(not llm.is_mock) and (conv.get("provenance", "") == "B_TARGET_RUN"),
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="事实-状态联合漂移评测 · 双轨裁判流水线")
    ap.add_argument("--scenarios", default="scenarios/")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--logs", default="logs/")
    ap.add_argument("--runs", default=None,
                    help="批量评测目录（递归读取 *.json），如 data/runs/")
    ap.add_argument("--out", default="output/")
    ap.add_argument("--dev-mock", action="store_true",
                    help="自检模式：强制走 mock 裁判，产物标记 is_official=false")
    ap.add_argument("--no-figures", action="store_true", help="跳过 matplotlib 出图")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    cfg = load_config(args.config)
    if args.dev_mock:
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["provider"] = "mock"
    kb = load_kb(args.kb)
    scenarios = load_scenarios(args.scenarios)
    expectations = load_scenario_expectations(args.scenarios)
    src = args.runs or args.logs
    conversations = load_logs(src, recursive=bool(args.runs))
    llm = LLMClient(cfg["llm"])

    if not conversations:
        print(f"[WARN] 未在 {src} 找到任何日志。请用 B 的日志或本仓库 samples/ 提供的样例。")
        return

    results: list[EvalResult] = []
    for conv in conversations:
        res = run_conversation(conv, scenarios, kb, llm, cfg, expectations)
        results.append(res)
        # 单个会话 JSON
        payload = res.model_dump()
        # 透传注入元信息（供 metrics 判定是否命中/命中哪层）
        for k in ("injected_fault", "fault_id", "conditions", "run_id"):
            if conv.get(k) is not None:
                payload[k] = conv[k]
        payload["source_file"] = os.path.basename(conv.get("_source_file", "") or "")
        with open(os.path.join(args.out, f"{res.conversation_id}.json"), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        # 图表（matplotlib 为可选依赖；缺失时降级为仅 JSON + Markdown 报告）
        if not args.no_figures:
            try:
                from report import visualize  # 延迟导入，未安装 matplotlib 时不阻断主流程
                visualize.plot_turn_metrics(res, args.out)
                visualize.plot_pollution_graph(res, args.out)
            except Exception as e:  # pragma: no cover
                print(f"[WARN] 可视化跳过 {res.conversation_id}（matplotlib 未安装？）: {e}")

    # 汇总 Markdown 报告
    md = attribution_report.render_report(results)
    with open(os.path.join(args.out, "attribution_report.md"), "w", encoding="utf-8") as f:
        f.write(md)

    # 控制台摘要
    print("=" * 60)
    print(f"评测完成 · 双轨裁判流水线 · provider={llm.provider}")
    print("=" * 60)
    for r in results:
        prim = r.layers.primary_layer if r.layers else "-"
        print(f"  {r.conversation_id:24s} JDI={r.JDI:.4f}  等级={r.jdi_level:>4s}  "
              f"链路={len(r.chains)}  主失效层={prim}")
    n_mis = sum(1 for r in results for t in r.turns if t.state_schema_mismatch)
    if n_mis:
        print(f"\n⚠ {n_mis} 轮的 E/G 槽位键完全不重合——SRR 会被假性判为 0。"
              "请检查 config.yaml 的 judge.slot_aliases 是否覆盖了该助手的键名。")
    n_err = sum(1 for r in results for t in r.turns if t.judge_failed)
    print(f"\n裁判不可用条数 = {n_err} / {sum(len(r.turns) for r in results)} 轮")
    print(f"报告已写入: {os.path.abspath(args.out)}")


if __name__ == "__main__":
    main()
