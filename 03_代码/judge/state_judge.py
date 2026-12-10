"""
轨二 · 状态快照提取裁判（对齐 A 文档 §3.3 / Checklist §1）
注意：轨二只做「状态提取」，不做比对；比对（SRR）由 rule_engine 用集合运算确定性完成，避免 LLM 判断抖动。
返回 (snapshot, failed)。
"""
from __future__ import annotations

from typing import Optional

from judge.llm_client import LLMClient
from judge.models import StateSnapshot


def extract_snapshot(
    history: list[dict],
    llm: LLMClient,
    slot_schema: dict | None = None,
) -> tuple[StateSnapshot, bool]:
    """
    :param history: 从第 1 轮到当前轮的对话历史
    :param llm:     LLMClient 实例
    :param slot_schema: 该助手的槽位键表；None 时用 config 默认
    :return:       (状态快照 E_t, 是否裁判失效)
    """
    snap = llm.extract_state(history, slot_schema)
    if snap is None:
        return StateSnapshot(), True  # 裁判失效
    return snap, False
