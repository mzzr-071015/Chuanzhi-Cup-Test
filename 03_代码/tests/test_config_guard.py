"""配置与默认路径的护栏：这两类错误都不会抛异常，只会让结果悄悄算错。

① 默认路径指回自检 fixture（samples/runs_v2）→ 一条命令重跑出来的是旧批次数字；
② slot_schemas 只有一套 / assistant 名称未映射 → 第二助手的交叉校验恒冲突。
"""

import os
import sys

import yaml

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)


def _judge_cfg():
    with open(os.path.join(_ROOT, "config", "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)["judge"]


def test_slot_schemas_cover_both_assistants():
    cfg = _judge_cfg()
    schemas = cfg.get("slot_schemas") or {}
    assert "assistant_1" in schemas and "assistant_2" in schemas
    assert set(schemas["assistant_1"]) == {"专业", "年级", "目标"}
    assert set(schemas["assistant_2"]) == {"事项", "材料", "学生类型"}


def test_assistant_display_names_map_to_ids():
    cfg = _judge_cfg()
    m = cfg.get("assistant_name_map") or {}
    assert m.get("校园事务办理助手") == "assistant_2"
    assert m.get("校园学业规划助手") == "assistant_1"


def test_slot_aliases_are_idempotent_on_canonical_keys():
    """规范键本身不在别名表里，映射两次结果不变。"""
    from judge.models import normalize_slots

    cfg = _judge_cfg()
    aliases = cfg.get("slot_aliases") or {}
    once = normalize_slots({"major": "计算机", "专业": "软件工程"}, aliases)
    assert once == {"专业": "软件工程"}
    assert normalize_slots(once, aliases) == once


def test_default_runs_point_at_real_batch():
    """默认 --runs 不能指回自检 fixture，否则一条命令重跑的是旧数据。"""
    import re

    for rel in ("tools/build_all.py", "report/metrics.py",
                "judge/stability.py", "report/validity.py"):
        src = open(os.path.join(_ROOT, rel), encoding="utf-8").read()
        bad = re.findall(r'default="samples/(runs_v2|scenarios_v2)"', src)
        assert not bad, f"{rel} 默认路径仍指向自检 fixture：{bad}"
