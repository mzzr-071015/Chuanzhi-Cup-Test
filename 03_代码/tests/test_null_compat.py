"""
null 槽位兼容单测（对齐《给A的修复指令》任务 A3 验收标准）
验证 B 日志中未采集槽位输出 null 时，StateSnapshot 不抛异常且 null 键被剔除；
flatten_state 跳过 None 值，避免污染 SRR 集合。
运行：pytest tests/test_null_compat.py -q
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from judge.models import StateSnapshot, flatten_state
from judge.rule_engine import compute_SRR


def test_null_slots_filtered():
    # B 日志初始槽位可能为 {"专业": null, "年级": null, "目标": "保研"}
    snap = StateSnapshot(slots={"专业": None, "年级": None, "目标": "保研"}, intent="保研规划")
    assert "专业" not in snap.slots
    assert "年级" not in snap.slots
    assert snap.slots == {"目标": "保研"}


def test_whole_field_none_safe():
    # 整个 slots 字段为 null（防御性）
    snap = StateSnapshot(slots=None, intent="其他")
    assert snap.slots == {}


def test_flatten_skips_none():
    snap = StateSnapshot(slots={"专业": "计算机", "年级": None}, intent="保研规划")
    flat = flatten_state(snap)
    assert "slot:年级:None" not in flat
    assert "slot:专业:计算机" in flat


def test_srr_with_null_compat():
    # G_t 用最小集标注，B 回传含 null 槽位，SRR 应正常计算不崩溃
    G = StateSnapshot(slots={"目标": "保研"}, confirmed_entities=["fact:离散数学:需修"])
    E = StateSnapshot(slots={"目标": "保研", "年级": None}, confirmed_entities=["fact:离散数学:需修"])
    srr = compute_SRR(E, G)
    assert 0.0 <= srr <= 1.0
    assert srr == 1.0  # null 槽位被忽略，有效元素全中
