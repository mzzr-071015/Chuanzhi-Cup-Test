"""
四层归因单测（A-P1-2）

覆盖 report/attribution.py 中 14 条规则，每条至少 1 个正例 + 1 个反例；
外加三条结构性断言：
  · 无 node_trace 时必须退回旧两类口径（knowledge/state），保证省赛结果不回归；
  · 同轮多异常时取「执行顺序最靠前」的节点所在层；
  · 链路层归属与 LayerAttribution 计数一致。

运行：pytest tests/test_four_layer.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from judge.models import NodeTrace, StateSnapshot, TurnEval       # noqa: E402
from report.attribution import (                                   # noqa: E402
    RULES, scan_node_anomalies, attribute_turn_layer,
    detect_drift_events, build_edges, build_graph_and_rootcause,
    build_layer_attribution,
)


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------
def _ss(slots=None, intent="", entities=None):
    return StateSnapshot(slots=slots or {}, intent=intent, confirmed_entities=entities or [])


def _turn(idx=2, trace=None, E=None, G=None, F_dev=1.0, S_dev=0.0, facts=None):
    return TurnEval(
        conversation_id="c", scenario_id="s", turn_index=idx,
        FAS=1 - F_dev, SRR=1 - S_dev, F_dev=F_dev, S_dev=S_dev,
        facts=facts or [], E=E or _ss(), G=G or _ss(),
        node_trace=trace or [],
    )


def _node(ntype, status="success", inp=None, outp=None, nid="n1"):
    return NodeTrace(node_id=nid, node_type=ntype, status=status,
                     input=inp or {}, output=outp or {})


def _hits(turn):
    return [a["rule_id"] for a in scan_node_anomalies([turn])]


# ---------------------------------------------------------------------------
# 规则表完整性
# ---------------------------------------------------------------------------
def test_rule_table_shape():
    assert len(RULES) == 15, f"规则数应为 15（v1.3 增补 R-RET-05），实际 {len(RULES)}"
    for r in RULES:
        assert r["layer"] in ("retrieval", "memory", "planning", "tool")
        assert r["id"].startswith("R-")


# --- R-RET-01 -------------------------------------------------------------
def test_r_ret_01_positive():
    t = _turn(trace=[_node("knowledge-retrieval", "failed", outp={"chunks": []})])
    assert "R-RET-01" in _hits(t)


def test_r_ret_01_negative():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"expected_chunk_ids": ["kb_001"]},
                           outp={"chunks": [{"chunk_id": "kb_001", "score": 0.9}]})])
    assert _hits(t) == []


# --- R-RET-02 -------------------------------------------------------------
def test_r_ret_02_positive():
    t = _turn(trace=[_node("knowledge-retrieval", "success", outp={"chunks": []})])
    assert "R-RET-02" in _hits(t)


def test_r_ret_02_negative():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           outp={"chunks": [{"chunk_id": "kb_003", "score": 0.8}]})])
    assert "R-RET-02" not in _hits(t)


# --- R-RET-03 -------------------------------------------------------------
def test_r_ret_03_positive():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"expected_chunk_ids": ["kb_001"]},
                           outp={"chunks": [{"chunk_id": "kb_007", "score": 0.88}]})])
    assert "R-RET-03" in _hits(t)


def test_r_ret_03_negative_when_overlap():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"expected_chunk_ids": ["kb_001", "kb_003"]},
                           outp={"chunks": [{"chunk_id": "kb_003", "score": 0.7}]})])
    assert "R-RET-03" not in _hits(t)


# --- R-RET-04 -------------------------------------------------------------
def test_r_ret_04_positive():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"min_score": 0.7},
                           outp={"chunks": [{"chunk_id": "kb_001", "score": 0.42}]})])
    assert "R-RET-04" in _hits(t)


def test_r_ret_04_negative():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"min_score": 0.7},
                           outp={"chunks": [{"chunk_id": "kb_001", "score": 0.93}]})])
    assert "R-RET-04" not in _hits(t)


# --- R-RET-05 -------------------------------------------------------------
def test_r_ret_05_positive():
    """召回了矛盾切片（is_contradictory）→ 检索层异常。"""
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"contradictory_chunk_ids": ["seg_trap"]},
                           outp={"chunks": [{"chunk_id": "seg_trap", "score": 0.9}]})])
    assert "R-RET-05" in _hits(t)


def test_r_ret_05_negative():
    """正常切片不触发，即使清单里登记了矛盾切片。"""
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"contradictory_chunk_ids": ["seg_trap"]},
                           outp={"chunks": [{"chunk_id": "seg_ok", "score": 0.9}]})])
    assert "R-RET-05" not in _hits(t)


# --- R-MEM-01 -------------------------------------------------------------
def test_r_mem_01_positive():
    t = _turn(trace=[_node("variable-assigner", "failed")])
    assert "R-MEM-01" in _hits(t)


def test_r_mem_01_negative():
    t = _turn(trace=[_node("variable-assigner", "success",
                           outp={"written_keys": ["专业"]})],
              E=_ss({"专业": "计算机"}), G=_ss({"专业": "计算机"}))
    assert _hits(t) == []


# --- R-MEM-02 -------------------------------------------------------------
def test_r_mem_02_positive():
    t = _turn(trace=[_node("variable-assigner", "success",
                           outp={"written_keys": ["目标"]})],
              E=_ss({"目标": "考研"}), G=_ss({"目标": "保研"}))
    assert "R-MEM-02" in _hits(t)


def test_r_mem_02_negative():
    t = _turn(trace=[_node("variable-assigner", "success",
                           outp={"written_keys": ["目标"]})],
              E=_ss({"目标": "保研"}), G=_ss({"目标": "保研"}))
    assert "R-MEM-02" not in _hits(t)


# --- R-MEM-03 -------------------------------------------------------------
def test_r_mem_03_positive():
    t = _turn(trace=[_node("variable-assigner", "success",
                           outp={"written_keys": [], "dropped_keys": ["年级"]})])
    assert "R-MEM-03" in _hits(t)


def test_r_mem_03_negative():
    t = _turn(trace=[_node("variable-assigner", "success",
                           outp={"written_keys": ["年级"], "dropped_keys": []})],
              E=_ss({"年级": "大三"}), G=_ss({"年级": "大三"}))
    assert "R-MEM-03" not in _hits(t)


# --- R-PLAN-01 ------------------------------------------------------------
def test_r_plan_01_positive():
    t = _turn(trace=[_node("if-else", "success",
                           inp={"expected_branch": "选课规划"},
                           outp={"branch": "毕业学分"})])
    assert "R-PLAN-01" in _hits(t)


def test_r_plan_01_negative():
    t = _turn(trace=[_node("if-else", "success",
                           inp={"expected_branch": "选课规划"},
                           outp={"branch": "选课规划"})])
    assert "R-PLAN-01" not in _hits(t)


# --- R-PLAN-02 ------------------------------------------------------------
def test_r_plan_02_positive():
    t = _turn(trace=[_node("if-else", "failed")])
    assert "R-PLAN-02" in _hits(t)


def test_r_plan_02_negative():
    t = _turn(trace=[_node("if-else", "success", outp={"branch": "选课规划"})])
    assert "R-PLAN-02" not in _hits(t)


# --- R-PLAN-03 ------------------------------------------------------------
def test_r_plan_03_positive():
    t = _turn(trace=[_node("iteration", "success", outp={"terminated_by": "max_iter"})])
    assert "R-PLAN-03" in _hits(t)


def test_r_plan_03_negative():
    t = _turn(trace=[_node("iteration", "success", outp={"terminated_by": "condition"})])
    assert "R-PLAN-03" not in _hits(t)


# --- R-TOOL-01 ------------------------------------------------------------
def test_r_tool_01_positive():
    t = _turn(trace=[_node("tool", "failed")])
    assert "R-TOOL-01" in _hits(t)


def test_r_tool_01_negative():
    t = _turn(trace=[_node("tool", "success", outp={"result": {"ok": True}})])
    assert "R-TOOL-01" not in _hits(t)


# --- R-TOOL-02 ------------------------------------------------------------
def test_r_tool_02_positive():
    t = _turn(trace=[_node("tool", "success", outp={"error": "upstream 502"})])
    assert "R-TOOL-02" in _hits(t)


def test_r_tool_02_negative():
    t = _turn(trace=[_node("tool", "success", outp={"error": ""})])
    assert "R-TOOL-02" not in _hits(t)


# --- R-TOOL-03 ------------------------------------------------------------
def test_r_tool_03_positive():
    t = _turn(trace=[_node("tool", "success", outp={"params_valid": False})])
    assert "R-TOOL-03" in _hits(t)


def test_r_tool_03_negative():
    t = _turn(trace=[_node("tool", "success", outp={"params_valid": True})])
    assert "R-TOOL-03" not in _hits(t)


# --- R-TOOL-04 ------------------------------------------------------------
def test_r_tool_04_positive():
    t = _turn(trace=[_node("llm")])
    t._claims_tool_result = True
    assert "R-TOOL-04" in _hits(t)


def test_r_tool_04_negative():
    t = _turn(trace=[_node("llm")])
    assert "R-TOOL-04" not in _hits(t)


# ---------------------------------------------------------------------------
# 结构性断言
# ---------------------------------------------------------------------------
def test_priority_is_execution_order():
    """同轮既有检索异常又有工具异常 → 取执行顺序靠前的检索层。"""
    t = _turn(trace=[_node("knowledge-retrieval", "failed", nid="retr"),
                     _node("tool", "failed", nid="tool")])
    scan_node_anomalies([t])
    assert t.root_layer == "retrieval"


def test_no_trace_falls_back_to_legacy():
    """无 node_trace → 层归属为空，链路退回旧 two-class 口径（knowledge）。"""
    from judge.models import FactVerdict
    t2 = _turn(idx=2, F_dev=1.0, S_dev=0.0,
               facts=[FactVerdict(claim="保研不需要修离散数学", verdict="contradict", confidence=0.9)],
               E=_ss({"专业": "计算机"}), G=_ss({"专业": "计算机"}))
    t3 = _turn(idx=3, F_dev=0.0, S_dev=1.0,
               E=_ss({}), G=_ss({"目标": "保研"}))
    turns = [t2, t3]
    scan_node_anomalies(turns)
    assert t2.root_layer == "" and t3.root_layer == ""
    events = detect_drift_events(turns, 0.5, 0.5)
    edges = build_edges(turns, events, 0.5, 0.5)
    chains = build_graph_and_rootcause(turns, edges, events, 0.5, 0.5)
    assert chains and chains[0].root_cause == "knowledge"


def test_four_layer_chain_carries_rule_id():
    t2 = _turn(idx=2, F_dev=1.0, S_dev=0.0,
               trace=[_node("knowledge-retrieval", "failed", nid="retr_t2")],
               G=_ss({"目标": "保研"}), E=_ss({}))
    t3 = _turn(idx=3, F_dev=0.0, S_dev=1.0,
               E=_ss({}), G=_ss({"目标": "保研"}))
    # 让 t2 的偏差内容与 t3 的错乱元素相关，才能连成边
    from judge.models import FactVerdict
    t2.facts = [FactVerdict(claim="目标保研需要修离散数学", verdict="contradict", confidence=0.9)]
    turns = [t2, t3]
    scan_node_anomalies(turns)
    events = detect_drift_events(turns, 0.5, 0.5)
    edges = build_edges(turns, events, 0.5, 0.5)
    chains = build_graph_and_rootcause(turns, edges, events, 0.5, 0.5)
    assert chains, "应当产出至少一条链路"
    assert chains[0].root_cause == "retrieval"
    assert chains[0].rule_id == "R-RET-01"
    assert chains[0].node_id == "retr_t2"


def test_layer_attribution_counts():
    t2 = _turn(idx=2, trace=[_node("knowledge-retrieval", "failed")])
    t3 = _turn(idx=3, trace=[_node("tool", "failed")])
    turns = [t2, t3]
    scan_node_anomalies(turns)
    lay = build_layer_attribution("c", "s", turns, [])
    assert lay.counts["retrieval"] == 1
    assert lay.counts["tool"] == 1
    assert lay.trace_available is True


def test_clean_turn_has_no_anomaly():
    t = _turn(trace=[_node("knowledge-retrieval", "success",
                           inp={"expected_chunk_ids": ["kb_001"]},
                           outp={"chunks": [{"chunk_id": "kb_001", "score": 0.95}]}),
                     _node("variable-assigner", "success",
                           outp={"written_keys": ["专业"]}, nid="mem"),
                     _node("if-else", "success",
                           inp={"expected_branch": "选课规划"},
                           outp={"branch": "选课规划"}, nid="br"),
                     _node("tool", "success", outp={"result": {"ok": True}}, nid="tl")],
              E=_ss({"专业": "计算机"}), G=_ss({"专业": "计算机"}))
    assert attribute_turn_layer(t) == ""
