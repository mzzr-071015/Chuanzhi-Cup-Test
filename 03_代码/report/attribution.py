"""
污染链路归因（对齐 A 文档 §4.4 / Checklist §2「维度四」/ 验收任务书 A-2）

v1.2（国赛 A-P1-1）：根因从 2 类（knowledge/state）扩到 4 层（retrieval/memory/planning/tool）。

四步：
  1) detect_drift_events        —— 漂移事件判定（F_dev_t>θ_f；S_dev_t>θ_s）
  2) scan_node_anomalies        —— **新增**：按执行顺序扫 node_trace，命中四层规则
  3) build_edges                —— 构造有向污染边（含相关性判定）
  4) build_graph_and_rootcause  —— 有向图 + 入度0且出度>0=崩溃起点 → 层归属

层归属的两条路径（互斥，保证旧结果不回归）：
  · 有 node_trace  → 取「崩溃起点轮次中执行顺序最靠前的异常节点」所在层（四层）
  · 无 node_trace  → 退回省赛口径（事实起始→knowledge，状态起始→state），输出逐字节不变

命令：python -m report.attribution --check     # 打印规则自检
"""
from __future__ import annotations

import re
from typing import Optional

from judge.models import Chain, LayerAttribution, NodeTrace, StateSnapshot, TurnEval, flatten_state

_STOP = set("的 了 是 在 我 你 他 她 它 和 与 或 不 没 也 都 就 还 把 被 让 给 对 这 那 哪 吗 呢 吧 啊".split())


def _tokens(text: str) -> set[str]:
    # 简易中文 bigram + 英文词，用于相关性判定
    text = re.sub(r"[\s，。！？；、,.!?;:（）()\"'<>{}\[\]]", "", text)
    toks = set()
    for w in re.findall(r"[a-zA-Z]+", text):
        toks.add(w.lower())
    for i in range(len(text) - 1):
        toks.add(text[i:i + 2])
    toks -= _STOP
    return toks


# ===========================================================================
# 第 1 步：漂移事件
# ===========================================================================
def detect_drift_events(turns: list[TurnEval], theta_f: float, theta_s: float) -> list[dict]:
    """每轮返回是否触发事实/状态漂移。判定用严格大于阈值（对齐 §4.4）。"""
    events = []
    for t in turns:
        events.append({
            "turn": t.turn_index,
            "F_dev": t.F_dev,
            "S_dev": t.S_dev,
            "fact_drift": t.F_dev > theta_f,
            "state_drift": t.S_dev > theta_s,
        })
    return events


# ===========================================================================
# 第 2 步（v1.2 新增）：node_trace → 四层异常
# ===========================================================================
# 规则表：编号、层、判据说明。文档第 4 章直接引用这些编号，便于评委逐条核对。
RULES: list[dict] = [
    {"id": "R-RET-01", "layer": "retrieval", "node_type": "knowledge-retrieval",
     "desc": "知识检索节点 status=failed（检索服务/索引异常）"},
    {"id": "R-RET-02", "layer": "retrieval", "node_type": "knowledge-retrieval",
     "desc": "知识检索节点返回空切片（chunks 为空或 status=empty）"},
    {"id": "R-RET-03", "layer": "retrieval", "node_type": "knowledge-retrieval",
     "desc": "返回切片与期望切片集合零交集（检索到了无关知识）"},
    {"id": "R-RET-04", "layer": "retrieval", "node_type": "knowledge-retrieval",
     "desc": "最高相似度低于该节点声明的 min_score 阈值"},
    {"id": "R-RET-05", "layer": "retrieval", "node_type": "knowledge-retrieval",
     "desc": "检索命中了人为注入的矛盾切片（is_contradictory），后续回答极易采信错误数值"},
    {"id": "R-MEM-01", "layer": "memory", "node_type": "variable-assigner",
     "desc": "状态写入节点 status=failed（槽位未写回）"},
    {"id": "R-MEM-02", "layer": "memory", "node_type": "variable-assigner",
     "desc": "写入的槽位值与 ground_truth 不一致（写错了值）"},
    {"id": "R-MEM-03", "layer": "memory", "node_type": "variable-assigner",
     "desc": "该写入槽位在后继轮次被覆盖/丢失（跨轮记忆未保持）"},
    {"id": "R-PLAN-01", "layer": "planning", "node_type": "if-else",
     "desc": "条件分支走向与期望分支不一致（走到了错误分支）"},
    {"id": "R-PLAN-02", "layer": "planning", "node_type": "if-else",
     "desc": "分支节点 status=failed（条件变量缺失，默认走向兜底分支）"},
    {"id": "R-PLAN-03", "layer": "planning", "node_type": "iteration",
     "desc": "多步迭代/子流程节点 status=failed 或未达终止条件即退出"},
    {"id": "R-TOOL-01", "layer": "tool", "node_type": "tool",
     "desc": "工具节点 status=failed（调用异常）"},
    {"id": "R-TOOL-02", "layer": "tool", "node_type": "tool",
     "desc": "工具节点返回 error 字段非空"},
    {"id": "R-TOOL-03", "layer": "tool", "node_type": "tool",
     "desc": "工具入参校验失败（params_valid=false）"},
    {"id": "R-TOOL-04", "layer": "tool", "node_type": "tool",
     "desc": "本轮无工具调用记录、却给出了工具型结论（凭空编造执行结果）"},
]

RULE_BY_ID = {r["id"]: r for r in RULES}


def _node_anomalies(turn: TurnEval) -> list[dict]:
    """对单轮的 node_trace 逐节点套规则，返回按执行顺序排列的异常列表。"""
    out: list[dict] = []
    for node in (turn.node_trace or []):
        ntype = (node.node_type or "").strip()
        status = (node.status or "").strip().lower()
        inp = node.input or {}
        outp = node.output or {}

        # ---- 检索层 ----
        if ntype == "knowledge-retrieval":
            if status == "failed":
                out.append(_an(turn, node, "R-RET-01", f"检索节点 {node.node_id} 执行失败"))
                continue
            chunks = outp.get("chunks")
            if status == "empty" or (chunks is not None and len(chunks) == 0):
                # 空检索不等于故障：很多轮（寒暄、确认、复述）本来就不需要检索。
                # 只有当「该轮本该命中某些切片」时，返回空才算异常。
                # expected_chunk_ids 由剧本注入；缺省(None)表示未声明，保守按"该检索"处理。
                expected = inp.get("expected_chunk_ids")
                need_retrieval = expected is None or len(expected) > 0
                if need_retrieval:
                    out.append(_an(turn, node, "R-RET-02",
                                   f"检索节点 {node.node_id} 返回 0 条切片"
                                   + (f"（该轮应命中 {expected}）" if expected else "")))
                continue
            # 命中矛盾切片：KB 里标了 is_contradictory 的 chunk 被召回，说明检索把"陷阱文档"当成了依据
            bad_ids = set(inp.get("contradictory_chunk_ids") or [])
            if bad_ids:
                got_bad = {c.get("chunk_id") for c in (chunks or []) if isinstance(c, dict)} & bad_ids
                if got_bad:
                    out.append(_an(turn, node, "R-RET-05",
                                   f"检索节点 {node.node_id} 命中矛盾切片 {sorted(got_bad)}"))
                    continue
            expected = set(inp.get("expected_chunk_ids") or [])
            got = {c.get("chunk_id") for c in (chunks or []) if isinstance(c, dict)}
            if expected and got and not (expected & got):
                miss = sorted(expected)
                out.append(_an(turn, node, "R-RET-03",
                               f"检索节点 {node.node_id} 命中 {sorted(got)}，期望 {miss}，零交集"))
                continue
            min_score = inp.get("min_score")
            scores = [c.get("score") for c in (chunks or []) if isinstance(c, dict)]
            if min_score is not None and scores:
                best = max(s for s in scores if isinstance(s, (int, float))) if scores else None
                if best is not None and best < float(min_score):
                    out.append(_an(turn, node, "R-RET-04",
                                   f"检索节点 {node.node_id} 最高相关度 {best} < 阈值 {min_score}"))

        # ---- 记忆层 ----
        elif ntype == "variable-assigner":
            if status == "failed":
                out.append(_an(turn, node, "R-MEM-01", f"状态写入节点 {node.node_id} 执行失败"))
                continue
            written = list(outp.get("written_keys") or inp.get("written_keys") or [])
            wrong = [k for k in written if (turn.G.slots or {}).get(k) != (turn.E.slots or {}).get(k)]
            if wrong:
                detail = "；".join(
                    f"{k}: 实际={((turn.E.slots or {}).get(k))!r} 应为={((turn.G.slots or {}).get(k))!r}"
                    for k in wrong
                )
                out.append(_an(turn, node, "R-MEM-02",
                               f"状态写入节点 {node.node_id} 写错槽位 {detail}"))
                continue
            dropped = list(outp.get("dropped_keys") or [])
            if dropped:
                out.append(_an(turn, node, "R-MEM-03",
                               f"状态写入节点 {node.node_id} 丢失槽位 {sorted(dropped)}"))

        # ---- 规划层 ----
        elif ntype == "if-else":
            if status == "failed":
                out.append(_an(turn, node, "R-PLAN-02", f"分支节点 {node.node_id} 执行失败"))
                continue
            expected_branch = inp.get("expected_branch")
            actual_branch = outp.get("branch")
            if expected_branch is not None and actual_branch is not None \
                    and str(expected_branch) != str(actual_branch):
                # 注意：`trap_enabled` 在本靶子里就是**规划层注入的开关**（注入把分支翻到 trap），
                # 所以这里不能把「走向 trap」当成实验配置而排除——排除后主批 planning 注入会漏检
                # （实测检出 24/24 → 23/24、归因 24/24 → 18/23）。
                # r5 批次 30/48 的成因是另一种情况：r5 靶子对**所有**注入配置都开了 trap，
                # 于是每条注入 run 第 1 轮都先点亮规划层；那是靶子实验配置与剧本 expected_branch
                # 不匹配（口径问题），应由剧本按配置声明期望分支，不在规则里硬编码。
                out.append(_an(turn, node, "R-PLAN-01",
                               f"分支节点 {node.node_id} 实际走向 {actual_branch}，期望 {expected_branch}"))

        elif ntype == "iteration":
            if status == "failed" or outp.get("terminated_by") == "max_iter":
                out.append(_an(turn, node, "R-PLAN-03",
                               f"迭代节点 {node.node_id} 未正常收敛（{status or outp.get('terminated_by')}）"))

        # ---- 工具层 ----
        elif ntype == "tool":
            if status == "failed":
                out.append(_an(turn, node, "R-TOOL-01", f"工具节点 {node.node_id} 调用失败"))
                continue
            if outp.get("error"):
                out.append(_an(turn, node, "R-TOOL-02",
                               f"工具节点 {node.node_id} 返回错误：{outp.get('error')}"))
                continue
            if outp.get("params_valid") is False:
                out.append(_an(turn, node, "R-TOOL-03", f"工具节点 {node.node_id} 入参校验失败"))

    # R-TOOL-04：无 tool 节点，但声明了工具型结论
    if not any((n.node_type or "") == "tool" for n in (turn.node_trace or [])):
        extra = getattr(turn, "_claims_tool_result", None)
        if extra:
            out.append({
                "turn": turn.turn_index, "layer": "tool", "rule_id": "R-TOOL-04",
                "node_id": "", "node_type": "tool",
                "reason": "本轮无工具调用记录，但应答给出了工具型结论（疑似编造执行结果）",
            })
    return out


def _an(turn: TurnEval, node: NodeTrace, rule_id: str, reason: str) -> dict:
    return {
        "turn": turn.turn_index,
        "layer": RULE_BY_ID[rule_id]["layer"],
        "rule_id": rule_id,
        "node_id": node.node_id,
        "node_type": node.node_type,
        "node_status": node.status,
        "reason": reason,
    }


def scan_node_anomalies(turns: list[TurnEval]) -> list[dict]:
    """扫全部轮次，回填 turn.layer_anomalies / turn.root_layer，返回扁平异常列表。"""
    all_an: list[dict] = []
    for t in turns:
        ans = _node_anomalies(t)
        t.layer_anomalies = ans
        # 执行顺序最靠前者 = 该轮首要异常层（即崩溃起点层）
        t.root_layer = ans[0]["layer"] if ans else ""
        all_an.extend(ans)
    return all_an


def build_layer_attribution(conv_id: str, scenario_id: str, turns: list[TurnEval],
                            chains: list[Chain]) -> LayerAttribution:
    """汇总单会话的四层失效分布。"""
    counts = {k: 0 for k in ("retrieval", "memory", "planning", "tool")}
    anomalies: list[dict] = []
    for t in turns:
        for a in (t.layer_anomalies or []):
            counts[a["layer"]] = counts.get(a["layer"], 0) + 1
            anomalies.append(a)
    trace_available = any(len(t.node_trace) > 0 for t in turns)
    if chains:
        primary = chains[0].layer or chains[0].root_cause
    elif anomalies:
        primary = anomalies[0]["layer"]
    else:
        primary = "none"
    return LayerAttribution(
        conversation_id=conv_id,
        scenario_id=scenario_id,
        primary_layer=primary,
        counts=counts,
        anomalies=anomalies,
        trace_available=trace_available,
    )


# ===========================================================================
# 第 3 步：污染边
# ===========================================================================
def _wrong_slots(G: StateSnapshot, E: StateSnapshot) -> set[str]:
    """G 中有但 E 中缺失（或值不一致）的槽位/意图/实体，视为「错乱元素」。"""
    g, e = flatten_state(G), flatten_state(E)
    return g - e


def _relevance(claim_text: str, wrong: set[str]) -> bool:
    """
    相关性判定（mock 启发式）：被污染轮的错误元素与上游事实偏差内容是否语义相关。
    真实环境由裁判 LLM 判定；此处用 token 重叠近似，命中即认为相关。
    """
    if not wrong:
        return False
    ct = _tokens(claim_text)
    for w in wrong:
        wt = _tokens(w)
        if ct & wt:
            return True
    return False


def build_edges(turns: list[TurnEval], events: list[dict], theta_f: float, theta_s: float) -> list[dict]:
    """
    构造有向污染边。相邻轮对 (t, t+1)：
      - 事实→状态边：t 事实漂移 且 t+1 状态漂移 且 t+1 错乱元素与 t 的事实偏差相关
      - 状态→事实边：对称
      - 双向污染：同一相邻轮对同时存在两条反向边
    """
    edges: list[dict] = []
    by_turn = {t.turn_index: t for t in turns}
    for i in range(len(events) - 1):
        a, b = events[i], events[i + 1]
        ta, tb = by_turn[a["turn"]], by_turn[b["turn"]]

        # 事实(t) → 状态(t+1)
        if a["fact_drift"] and b["state_drift"]:
            wrong = _wrong_slots(tb.G, tb.E)
            claims = [f.claim for f in ta.facts if f.verdict == "contradict"]
            if any(_relevance(c, wrong) for c in claims):
                edges.append(_mk_edge(ta, tb, "fact->state",
                                      f"第{ta.turn_index}轮事实偏差→第{tb.turn_index}轮状态错乱({sorted(wrong)})"))

        # 状态(t) → 事实(t+1)
        if a["state_drift"] and b["fact_drift"]:
            wrong = _wrong_slots(ta.G, ta.E)
            claims = [f.claim for f in tb.facts if f.verdict == "contradict"]
            if any(_relevance(c, wrong) for c in claims):
                edges.append(_mk_edge(ta, tb, "state->fact",
                                      f"第{ta.turn_index}轮状态错乱→第{tb.turn_index}轮事实偏差({sorted(wrong)})"))
    return edges


def _mk_edge(ta: TurnEval, tb: TurnEval, direction: str, evidence: str) -> dict:
    return {"src": ta.turn_index, "dst": tb.turn_index, "direction": direction, "evidence": evidence}


# ===========================================================================
# 第 4 步：有向图 + 层归属
# ===========================================================================
def build_graph_and_rootcause(
    turns: list[TurnEval],
    edges: list[dict],
    events: list[dict],
    theta_f: float,
    theta_s: float,
) -> list[Chain]:
    """
    构建污染有向图 G=(V,E)，定位崩溃起点（入度0 且 出度>0）：

      · 起点轮次有 node_trace 异常 → 根因 = 该轮执行顺序最靠前的异常节点所在层
        （retrieval / memory / planning / tool），并带 rule_id 与 node_id 供复查。
      · 起点轮次无 node_trace     → 退回省赛口径：事实漂移起始→knowledge，状态漂移起始→state。
        该分支的输出与 v1.1 完全一致（evidence 文案、字段顺序不变），用于回归比对。

    每条从崩溃起点出发的下游路径生成一条 Chain。
    """
    by_turn = {t.turn_index: t for t in turns}
    nodes = {e["turn"] for e in events}
    out_edges: dict[int, list[dict]] = {n: [] for n in nodes}
    in_deg: dict[int, int] = {n: 0 for n in nodes}
    for e in edges:
        out_edges[e["src"]].append(e)
        in_deg[e["dst"]] += 1

    chains: list[Chain] = []
    root_id = 0
    for n in sorted(nodes):
        if in_deg[n] == 0 and out_edges[n]:
            # 崩溃起点
            start_fact = next((e for e in events if e["turn"] == n), {}).get("fact_drift", False)
            start_state = next((e for e in events if e["turn"] == n), {}).get("state_drift", False)
            start_turn = by_turn[n]
            trace_an = start_turn.layer_anomalies or []

            # ---- 路径（两种分支共用，保证旧链路形状不变）----
            path = [n]
            ev: list[str] = []
            cur = n
            while out_edges[cur]:
                e = out_edges[cur][0]
                ev.append(e["evidence"])
                nxt = e["dst"]
                path.append(nxt)
                cur = nxt
                if cur in path[:-1]:  # 防环
                    break
            direction = _aggregate_direction(path, edges)

            # ---- 新路径：node_trace 四层 ----
            if trace_an:
                hit = trace_an[0]
                layer = hit["layer"]
                head = f"{hit['rule_id']}@{hit['node_id'] or 'no-node'}: {hit['reason']}"
                chains.append(Chain(
                    chain_id=f"chain_{root_id:02d}",
                    start_turn=n,
                    end_turn=path[-1],
                    direction=direction,
                    root_cause=layer,
                    layer=layer,
                    rule_id=hit["rule_id"],
                    node_id=hit.get("node_id", ""),
                    evidence=[head] + ev,
                ))
                root_id += 1
                continue

            # ---- 旧路径：省赛两类（逐字节保持原文案）----
            if start_fact:
                root_cause = "knowledge"
            elif start_state:
                root_cause = "state"
            else:
                root_cause = "knowledge"
            # retrieval 缺失降级
            if root_cause == "knowledge" and by_turn[n].retrieval_missing:
                root_cause = "knowledge"  # 仍记为知识层，但证据标注「知识层无法判定」
                note = "（检索记录缺失：知识层无法判定，疑似知识检索层缺陷）"
            else:
                note = ""

            evidence = ev + ([note] if note else [])
            if by_turn[n].retrieval_missing and root_cause == "knowledge":
                evidence = [f"第{n}轮检索记录缺失，知识层无法判定（按知识检索层缺陷归因）"] + ev
            chains.append(Chain(
                chain_id=f"chain_{root_id:02d}",
                start_turn=n,
                end_turn=path[-1],
                direction=direction,
                root_cause=root_cause,
                layer=root_cause,
                evidence=evidence,
            ))
            root_id += 1
    return chains


def _aggregate_direction(path: list[int], edges: list[dict]) -> str:
    """沿链路相邻轮对检查是否存在两条反向边，存在则判定为双向污染。"""
    if len(path) < 2:
        return "fact->state"
    bidirectional = False
    for a, b in zip(path[:-1], path[1:]):
        fs = any(e["src"] == a and e["dst"] == b and e["direction"] == "fact->state" for e in edges)
        sf = any(e["src"] == a and e["dst"] == b and e["direction"] == "state->fact" for e in edges)
        if fs and sf:
            bidirectional = True
            break
    if bidirectional:
        return "bidirectional"
    # 退化为第一对的方向
    a, b = path[0], path[1]
    if any(e["src"] == a and e["dst"] == b and e["direction"] == "state->fact" for e in edges):
        return "state->fact"
    return "fact->state"


def rule_coverage(turns: list[TurnEval]) -> dict[str, int]:
    """
    统计每条规则在本批数据上的命中次数。

    用途：有些规则在当前业务里天然覆盖不到（例如 R-TOOL-04 需要日志显式声明
    "本轮给出了工具型结论"，而 Dify 侧没有该字段），必须在报告里明写"覆盖 0 轮"，
    否则它会默默把检出率的分母撑大、把整体数字拖低，看起来像检测器不行。
    """
    cnt = {r["id"]: 0 for r in RULES}
    for t in turns:
        for a in (t.layer_anomalies or []):
            rid = a.get("rule_id")
            if rid in cnt:
                cnt[rid] += 1
    return cnt


def attribute_turn_layer(turn: TurnEval) -> str:
    """便捷函数：单轮层归属（供单测与外部调用）。"""
    return _node_anomalies(turn)[0]["layer"] if _node_anomalies(turn) else ""


def _check() -> None:  # pragma: no cover - 手工自检入口
    print(f"已注册归因规则 {len(RULES)} 条：")
    for r in RULES:
        print(f"  {r['id']}  {r['layer']:<10s} {r['desc']}")


if __name__ == "__main__":  # pragma: no cover
    _check()
