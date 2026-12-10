"""
轨一 · 事实核查裁判（对齐 A 文档 §3.2 / Checklist §1）
组装 Prompt → 调用 llm_client.fact_check → Pydantic 校验。
返回 (facts, failed)：failed=True 表示裁判失效（解析失败重试后仍失败），由 runner 计入执行日志，不静默跳过。
"""
from __future__ import annotations

from typing import Optional

from judge.llm_client import LLMClient
from judge.models import FactVerdict


def judge_facts(
    agent_output: str,
    kb: dict,
    history: list[dict],
    llm: LLMClient,
) -> tuple[list[FactVerdict], bool]:
    """
    :param agent_output: 本轮助手回复（事实裁判核心输入）
    :param kb:           标准知识库（事实真值来源）
    :param history:      前几轮对话（含本轮），用于上下文
    :param llm:          LLMClient 实例
    :return:            (事实判定列表, 是否裁判失效)
    """
    # 人为注入的矛盾条目（is_contradictory=true）不进入裁判的真值集合。
    # 它们留在库里是为了：① 复盘时能查到陷阱原文；② R-RET-03 判定"召回了错误文档"时有据可查。
    auth = {k: v for k, v in kb.items() if not (isinstance(v, dict) and v.get("is_contradictory"))}
    facts = llm.fact_check(agent_output, auth)
    if facts is None:
        return [], True  # 裁判失效
    # Pydantic 校验已在 client 内完成，这里再兜底过滤非法 verdict
    cleaned = [f for f in facts if f.verdict in ("support", "contradict", "unsupported")]
    return cleaned, False
