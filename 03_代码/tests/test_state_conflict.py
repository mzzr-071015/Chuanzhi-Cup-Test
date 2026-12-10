"""state_conflict_between：交叉校验只比「两侧都拥有的维度」。

背景（实测）：Dify 的 session_vars 只有槽位、没有 confirmed_entities，
若用全集合比对 flatten_state(E) != flatten_state(E_judge)，
冲突率恒为 100%（447/447）——诊断位一旦全亮就等于失效。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from judge.models import StateSnapshot, state_conflict_between  # noqa: E402


def _s(slots=None, intent="", ents=None):
    return StateSnapshot(slots=slots or {}, intent=intent,
                         confirmed_entities=ents or [])


def test_same_slots_no_conflict():
    a = _s({"专业": "软件工程", "年级": "大二"})
    b = _s({"专业": "软件工程", "年级": "大二", "目标": "就业"}, "选课规划", ["软件工程"])
    assert state_conflict_between(a, b) is False


def test_judge_extra_entity_does_not_conflict():
    """裁判多读出的实体不算矛盾：工作流本来就没有实体这个维度。"""
    a = _s({"专业": "计算机"}, ents=[])
    b = _s({"专业": "计算机"}, ents=["计算机专业", "大三"])
    assert state_conflict_between(a, b) is False


def test_slot_value_mismatch_conflicts():
    """真正该抓的：工作流说软件工程，对话里明明是计算机。"""
    a = _s({"专业": "软件工程"})
    b = _s({"专业": "计算机"})
    assert state_conflict_between(a, b) is True


def test_slot_missing_on_judge_side_conflicts():
    """工作流声明了目标，裁判重建不出来 → 视为矛盾（可能凭空写入）。"""
    a = _s({"目标": "保研"})
    b = _s({})
    assert state_conflict_between(a, b) is True


def test_intent_ignored_when_missing():
    a = _s({"专业": "计算机"}, intent="")
    b = _s({"专业": "计算机"}, intent="毕业学分")
    assert state_conflict_between(a, b, intent_missing=True) is False
    assert state_conflict_between(a, b, intent_missing=False) is False  # flow 无 intent 也不比


def test_intent_mismatch_conflicts_when_both_present():
    a = _s({"专业": "计算机"}, intent="保研规划")
    b = _s({"专业": "计算机"}, intent="就业规划")
    assert state_conflict_between(a, b) is True


def test_flow_entities_are_compared_when_present():
    a = _s({"专业": "计算机"}, ents=["计算机专业"])
    b = _s({"专业": "计算机"}, ents=["软件工程"])
    assert state_conflict_between(a, b) is True


@pytest.mark.parametrize("n_slots", [1, 3, 6])
def test_no_conflict_is_stable_across_slot_counts(n_slots):
    slots = {f"k{i}": f"v{i}" for i in range(n_slots)}
    assert state_conflict_between(_s(slots), _s(slots, ents=["x", "y"])) is False
