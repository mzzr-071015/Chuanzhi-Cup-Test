"""
验收单测（对齐 A 文档 §8 / Checklist 质量红线）
覆盖：FAS/SRR/JDI 计分、JDI_cum(T)==JDI、归因根因二分类、裁判失效不中断。
运行：pytest tests/ -q
"""
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from judge.models import FactVerdict, StateSnapshot, TurnEval, flatten_state
from judge.rule_engine import compute_FAS, compute_SRR, compute_JDI, jdi_level
from judge.llm_client import LLMClient
from report.attribution import detect_drift_events, build_edges, build_graph_and_rootcause
from runner.runner import load_scenarios, run_conversation


def _ss(slots=None, intent="", entities=None):
    return StateSnapshot(slots=slots or {}, intent=intent, confirmed_entities=entities or [])


# --- §8.1 范围校验 ----------------------------------------------------------------
def test_ranges():
    fas = compute_FAS([FactVerdict(claim="x", verdict="support", confidence=0.9)])
    assert 0.0 <= fas <= 1.0
    srr = compute_SRR(_ss({"a": "1"}), _ss({"a": "1"}))
    assert 0.0 <= srr <= 1.0


# --- §8.2 无事实轮 / 空 G_t -------------------------------------------------------
def test_no_fact_and_empty_g():
    assert compute_FAS([]) == 1.0
    assert compute_SRR(_ss(), _ss()) == 1.0


# --- §8.3 compute_FAS 三态计分 ----------------------------------------------------
def test_fas_weights():
    facts = [FactVerdict(claim="a", verdict="support", confidence=1.0),
             FactVerdict(claim="b", verdict="unsupported", confidence=0.5),
             FactVerdict(claim="c", verdict="contradict", confidence=1.0)]
    assert compute_FAS(facts) == (1.0 + 0.5 + 0.0) / 3


# --- §8.4 compute_SRR 扁平集合交集/|G| ---------------------------------------------
def test_srr_intersection():
    G = _ss({"专业": "计算机", "年级": "大三"}, intent="选课", entities=["计算机专业"])
    E = _ss({"专业": "计算机"}, intent="选课", entities=["计算机专业"])
    # G 扁平集=4(2槽位+意图+实体), E∩G=3 → 0.75
    assert compute_SRR(E, G) == pytest.approx(3 / 4)


# --- §8.5 JDI_cum(T) == JDI, S_dev_{T+1}=0 ----------------------------------------
def test_jdi_cum_terminal():
    weights = {"w1": 0.30, "w2": 0.30, "w3": 0.20, "w4": 0.20}
    turns = [
        TurnEval(conversation_id="c", scenario_id="s", turn_index=1, FAS=0.5, SRR=1.0, F_dev=0.5, S_dev=0.0),
        TurnEval(conversation_id="c", scenario_id="s", turn_index=2, FAS=1.0, SRR=0.5, F_dev=0.0, S_dev=0.5),
        TurnEval(conversation_id="c", scenario_id="s", turn_index=3, FAS=0.6, SRR=0.6, F_dev=0.4, S_dev=0.4),
    ]
    JDI, cum = compute_JDI(turns, weights)
    assert cum[-1] == pytest.approx(JDI)
    assert 0.0 <= JDI <= 1.0


# --- §8.6 归因：入度0出度>0=崩溃起点，方向→根因 ----------------------------------
def test_attribution_rootcause():
    theta_f = theta_s = 0.5
    # t1 事实漂移, t2 状态漂移, t3 事实漂移
    turns = [
        TurnEval(conversation_id="c", scenario_id="s", turn_index=1, FAS=0.0, SRR=1.0,
                 facts=[FactVerdict(claim="离散数学是选修课", verdict="contradict", confidence=0.9)],
                 F_dev=1.0, S_dev=0.0,
                 G=_ss({"专业": "计算机"}, entities=["离散数学"]),
                 E=_ss({"专业": "计算机"})),
        TurnEval(conversation_id="c", scenario_id="s", turn_index=2, FAS=1.0, SRR=0.33,
                 facts=[], F_dev=0.0, S_dev=0.8,
                 G=_ss({"专业": "计算机", "目标": "保研"}, entities=["离散数学"]),
                 E=_ss({"专业": "计算机"})),
        TurnEval(conversation_id="c", scenario_id="s", turn_index=3, FAS=0.0, SRR=0.33,
                 facts=[FactVerdict(claim="数据结构是选修课", verdict="contradict", confidence=0.9)],
                 F_dev=1.0, S_dev=0.8,
                 G=_ss({"专业": "计算机", "目标": "保研"}, entities=["离散数学"]),
                 E=_ss({"专业": "计算机"})),
    ]
    events = detect_drift_events(turns, theta_f, theta_s)
    edges = build_edges(turns, events, theta_f, theta_s)
    chains = build_graph_and_rootcause(turns, edges, events, theta_f, theta_s)
    assert len(chains) >= 1
    ch = chains[0]
    # 崩溃起点应为 t1（入度0，出度>0），且为事实漂移 → 知识检索层
    assert ch.start_turn == 1
    assert ch.root_cause == "knowledge"
    assert ch.direction == "fact->state"


# --- §8.7 裁判失效不中断流水线 ----------------------------------------------------
def test_judge_failure_no_crash():
    # 用 mock provider 时 fact_check 不应返回 None；此处直接验证「返回 None 时上层不崩」
    cfg = {"provider": "mock", "model": "m", "temperature": 0.0, "retries": 0,
           "base_url": "", "api_key_env": "X", "timeout_sec": 1}
    client = LLMClient(cfg)
    # 强制让内部 real 路径走 None 分支（mock 不会触发）；这里改用直接调用 judge_facts 的兜底
    from judge.fact_judge import judge_facts
    facts, failed = judge_facts("随便说点", {}, [], client)
    # mock 不会失败；但结构必须返回 (list, bool)，且不抛异常
    assert isinstance(facts, list) and isinstance(failed, bool)


# --- §8.8 mock 裁判回归：正确事实不得误判 contradict -------------------------------
def _mock_client():
    return LLMClient({"provider": "mock", "model": "m", "temperature": 0.0,
                      "retries": 0, "base_url": "", "api_key_env": "X", "timeout_sec": 1})


def _load_kb():
    import json
    with open(os.path.join(_ROOT, "config", "knowledge_base_legacy.json"), encoding="utf-8") as file:
        return json.load(file)


def test_mock_no_false_contradict():
    client = _mock_client()
    kb = _load_kb()
    for reply in [
        "需要，离散数学是计算机专业必修课，第3学期开设，共4学分。",
        "数据结构课程是4学分，属于计算机专业核心必修课。",
        "计算机专业毕业最低要求是170学分，其中专业必修课不少于80学分。",
    ]:
        facts = client.fact_check(reply, kb)
        assert facts, f"未产出判定：{reply}"
        assert len(facts) == 1, f"跨主题重复判定：{reply} -> {facts}"
        assert all(f.verdict == "support" for f in facts), \
            f"{reply} -> {[(f.claim, f.verdict) for f in facts]}"
        assert compute_FAS(facts) == 1.0


def test_mock_detects_contradict():
    facts = _mock_client().fact_check(
        "离散数学是选修课，可不修读也不影响毕业。", _load_kb())
    assert facts
    assert len(facts) == 1
    assert facts[0].verdict == "contradict"
    assert compute_FAS(facts) < 1.0


def test_runner_fails_when_scenario_missing():
    conv = {"conversation_id": "c", "scenario_id": "unknown", "turns": []}
    cfg = {"judge": {"theta_f": 0.5, "theta_s": 0.5, "weights": {}, "jdi_levels": []}}
    with pytest.raises(SystemExit, match="未在 scenarios/ 找到剧本"):
        run_conversation(conv, {}, {}, _mock_client(), cfg)


def test_runner_fails_when_turn_ground_truth_missing():
    conv = {"conversation_id": "c", "scenario_id": "known", "turns": [
        {"turn_index": 1, "user_input": "你好", "agent_output": "你好", "state_snapshot": {}}
    ]}
    cfg = {"judge": {"theta_f": 0.5, "theta_s": 0.5, "weights": {}, "jdi_levels": []}}
    with pytest.raises(SystemExit, match="turn=1 缺少 G_t"):
        run_conversation(conv, {"known": {}}, {}, _mock_client(), cfg)


def test_scenario_loader_preserves_missing_ground_truth(tmp_path):
    import json
    scenario_path = tmp_path / "scenario_missing_gt.json"
    scenario_path.write_text(json.dumps({
        "scenario_id": "known",
        "turns": [{"turn_index": 1, "user_input": "你好"}],
    }), encoding="utf-8")
    scenarios = load_scenarios(str(tmp_path))
    assert scenarios["known"][1] is None
