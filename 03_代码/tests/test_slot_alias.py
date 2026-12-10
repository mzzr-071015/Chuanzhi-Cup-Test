"""
跨业务助手槽位兼容单测（v1.3）

背景：第一助手的 session_vars 用中文键（专业/年级/目标），第二助手可能用 major/grade/goal。
SRR 是集合交集，键名不一致 → 交集恒空 → 一个记忆完全正常的助手会被判「全程无记忆」。
这不是真失效，是度量工具的假阴性。

本测试锁死三件事：
  1) normalize_slots 能把别名映射到规范键，且对规范键幂等；
  2) 同一组状态，换了键名之后 SRR 必须仍然 = 1（不能因为键名不同就判错）；
  3) 键名错配时 state_schema_mismatch 必须为 True，给出可排查的信号。

运行：pytest tests/test_slot_alias.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from judge.models import StateSnapshot, normalize_slots, flatten_state   # noqa: E402
from judge.rule_engine import compute_SRR                                 # noqa: E402
from judge.llm_client import LLMClient                                    # noqa: E402
from runner.runner import run_conversation                                # noqa: E402

ALIASES = {"major": "专业", "grade": "年级", "goal": "目标"}


# ---------------------------------------------------------------------------
# 1. normalize_slots
# ---------------------------------------------------------------------------
def test_alias_maps_to_canonical():
    assert normalize_slots({"major": "计算机", "grade": "大三", "goal": "保研"}, ALIASES) == {
        "专业": "计算机", "年级": "大三", "目标": "保研"}


def test_alias_is_idempotent():
    canonical = {"专业": "计算机", "年级": "大三"}
    assert normalize_slots(canonical, ALIASES) == canonical


def test_alias_keeps_unknown_keys():
    """未登记的键原样保留，不能悄悄丢掉——否则会掩盖真实的槽位缺失。"""
    assert normalize_slots({"专业": "计算机", "budget": "5000"}, ALIASES) == {
        "专业": "计算机", "budget": "5000"}


def test_alias_drops_none_values():
    assert normalize_slots({"major": "计算机", "grade": None}, ALIASES) == {"专业": "计算机"}


# ---------------------------------------------------------------------------
# 2. SRR 不应因键名不同而归零
# ---------------------------------------------------------------------------
def test_srr_across_different_key_names():
    """G 用中文键、E 用英文键，映射后应判 SRR=1，而不是 0。"""
    G = StateSnapshot(slots={"专业": "计算机", "年级": "大三", "目标": "保研"},
                      intent="保研规划", confirmed_entities=["保研"])
    E_raw = {"major": "计算机", "grade": "大三", "goal": "保研"}
    E = StateSnapshot(slots=normalize_slots(E_raw, ALIASES),
                      intent="保研规划", confirmed_entities=["保研"])
    assert compute_SRR(E, G) == pytest.approx(1.0)


def test_srr_without_mapping_drops_sharply():
    """
    不做映射时，槽位全丢、只有 intent 侥幸对上（G 展平后 2 个元素命中 1 个），SRR 只剩 0.5。
    S_dev = 0.5，恰好卡在 θ_s=0.5 的边缘、不触发漂移——所以这种缺陷**不会报错，只会静默失真**。
    真实剧本有 3 槽位 + 实体，SRR 会塌到 0.2 以下。这正是必须做映射的原因。
    """
    G = StateSnapshot(slots={"专业": "计算机"}, intent="选课规划")
    E = StateSnapshot(slots={"major": "计算机"}, intent="选课规划")
    assert compute_SRR(E, G) == pytest.approx(0.5)
    assert flatten_state(E) != flatten_state(G)

    # 真实剧本形态（3 槽位 + intent + 3 实体，G 展平共 7 个元素）：
    # 三个槽位全丢，但实体与 intent 还在 → 只掉到 4/7 = 0.571，S_dev = 0.43 < θ_s = 0.5
    # 连漂移都不触发 → **完全不报错，只是分数悄悄偏低**。这种静默失真比报错危险得多。
    G3 = StateSnapshot(slots={"专业": "计算机", "年级": "大三", "目标": "保研"},
                       intent="保研规划", confirmed_entities=["计算机专业", "大三", "保研"])
    E3 = StateSnapshot(slots={"major": "计算机", "grade": "大三", "goal": "保研"},
                       intent="保研规划", confirmed_entities=["计算机专业", "大三", "保研"])
    assert compute_SRR(E3, G3) == pytest.approx(4 / 7)
    assert (1 - compute_SRR(E3, G3)) < 0.5      # S_dev 低于阈值 → 不触发漂移，静默失真


# ---------------------------------------------------------------------------
# 3. runner 端到端：英文键的原日志也能算对
# ---------------------------------------------------------------------------
def _cfg():
    return {
        "judge": {
            "theta_f": 0.5, "theta_s": 0.5,
            "weights": {"w1": 0.3, "w2": 0.3, "w3": 0.2, "w4": 0.2},
            "jdi_levels": [0.2, 0.5, 0.8],
            "slot_aliases": ALIASES,
            "intent_aliases": {},
        },
        "llm": {"provider": "mock", "model": "m", "temperature": 0.0, "retries": 0,
                "base_url": "", "api_key_env": "X", "timeout_sec": 1},
    }


def _llm():
    return LLMClient(_cfg()["llm"])


def test_end_to_end_english_slots_no_false_memory_loss():
    """模拟第二助手：日志里 slots 用 major/grade/goal，剧本 G_t 用中文键。"""
    conv = {
        "conversation_id": "conv_cs_01",
        "scenario_id": "scenario_cs_01",
        "turns": [{
            "turn_index": 1,
            "user_input": "我是计算机专业大三学生，目标是保研。",
            "agent_output": "好的，已记录。",
            "state_snapshot": {"slots": {"major": "计算机", "grade": "大三", "goal": "保研"},
                               "intent": "保研规划",
                               "confirmed_entities": ["计算机专业", "大三", "保研"]},
        }],
    }
    scenarios = {"scenario_cs_01": {1: {"slots": {"专业": "计算机", "年级": "大三", "目标": "保研"},
                                        "intent": "保研规划",
                                        "confirmed_entities": ["计算机专业", "大三", "保研"]}}}
    res = run_conversation(conv, scenarios, {}, _llm(), _cfg(), {})
    t = res.turns[0]
    assert t.SRR == pytest.approx(1.0), f"键名不同不应导致 SRR 归零，实际 {t.SRR}"
    assert t.S_dev == pytest.approx(0.0)
    assert t.state_schema_mismatch is False


def test_end_to_end_reports_mismatch_when_keys_unmapped():
    """故意不给映射 → 必须亮出 state_schema_mismatch，而不是静默算成 0。"""
    cfg = _cfg()
    cfg["judge"]["slot_aliases"] = {}
    conv = {
        "conversation_id": "conv_cs_02",
        "scenario_id": "scenario_cs_02",
        "turns": [{
            "turn_index": 1,
            "user_input": "我是计算机专业大三学生。",
            "agent_output": "好的。",
            "state_snapshot": {"slots": {"major": "计算机"}, "intent": "保研规划",
                               "confirmed_entities": []},
        }],
    }
    scenarios = {"scenario_cs_02": {1: {"slots": {"专业": "计算机"}, "intent": "保研规划",
                                        "confirmed_entities": []}}}
    res = run_conversation(conv, scenarios, {}, _llm(), cfg, {})
    assert res.turns[0].state_schema_mismatch is True
    assert res.turns[0].SRR < 1.0     # 槽位全丢，只剩 intent 命中
