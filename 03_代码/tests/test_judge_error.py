"""
裁判失效处理单测（A-P0-2）

要求（任务卡原文）：
  解析失败 → 重试 1 次 → 仍失败 → judge_error: true + 错误原因入日志；
  汇总时单独报「裁判不可用条数」；不影响整批。

本测试用假客户端注入坏输出，验证三件事：
  1) 重试 1 次（共 2 次调用）；
  2) 返回 None 且 last_error 有内容；
  3) 单轮失败不中断整批——同一批次里其它会话照常出结果。

运行：pytest tests/test_judge_error.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

# 真实客户端构造要求环境变量里有 Key（fail-fast 设计），这里给个假的即可，
# 因为下面的测试会把 _real 换成桩，不会真的发请求。
os.environ.setdefault("STUB_API_KEY", "test-key-not-used")

from judge.llm_client import LLMClient                     # noqa: E402
from judge.fact_judge import judge_facts                    # noqa: E402
from judge.state_judge import extract_snapshot               # noqa: E402


class _BadReal:
    """模拟真实 LLM 返回无法解析的内容。"""

    def __init__(self, payload: str = "抱歉，我无法回答。", raise_exc: bool = False):
        self.payload = payload
        self.raise_exc = raise_exc
        self.calls = 0

    def chat(self, system_prompt, user_prompt):
        self.calls += 1
        if self.raise_exc:
            raise RuntimeError("upstream 502")
        return self.payload, {}


def _client(payload="抱歉，我无法回答。", raise_exc=False, retries=1):
    c = LLMClient({"provider": "deepseek", "model": "stub", "temperature": 0.0,
                   "retries": retries, "base_url": "", "api_key_env": "STUB_API_KEY", "timeout_sec": 1})
    bad = _BadReal(payload, raise_exc)
    c._real = bad
    return c, bad


def test_retry_once_then_fail():
    c, bad = _client()
    facts = c.fact_check("离散数学是必修课。", {"kb_001": {"content": "必修", "keywords": ["离散数学"]}})
    assert facts is None, "解析失败两次后应返回 None"
    assert bad.calls == 2, f"应重试 1 次（共 2 次调用），实际 {bad.calls}"
    assert c.last_error, "必须留下错误原因，不能静默"
    assert "JSON" in c.last_error or "Error" in c.last_error


def test_zero_retries_single_call():
    c, bad = _client(retries=0)
    assert c.fact_check("x", {}) is None
    assert bad.calls == 1


def test_exception_path_captured():
    c, bad = _client(raise_exc=True)
    assert c.extract_state([{"turn_index": 1, "user_input": "u", "agent_output": "a"}]) is None
    assert "upstream 502" in c.last_error


def test_judge_facts_reports_failure():
    c, _ = _client()
    facts, failed = judge_facts("离散数学是必修课。", {}, [], c)
    assert facts == [] and failed is True


def test_state_judge_reports_failure():
    c, _ = _client()
    snap, failed = extract_snapshot([{"turn_index": 1, "user_input": "u", "agent_output": "a"}], c)
    assert failed is True and snap.slots == {}


def test_failure_does_not_break_batch(tmp_path):
    """一只坏输入不得拖垮整批：其它会话照常产出结果。"""
    from runner.runner import load_scenarios, run_conversation

    scn = load_scenarios(os.path.join(_ROOT, "samples", "scenarios_selfcheck"))
    cfg = {"judge": {"theta_f": 0.5, "theta_s": 0.5,
                     "weights": {"w1": 0.3, "w2": 0.3, "w3": 0.2, "w4": 0.2},
                     "jdi_levels": [0.2, 0.5, 0.8]}}

    # 前两轮让裁判失败，第三轮恢复正常
    class _Flaky:
        def __init__(self):
            self.calls = 0

        def chat(self, s, u):
            self.calls += 1
            if self.calls <= 4:
                return "抱歉，无法解析。", {}
            return '{"facts": [{"claim": "离散数学是必修课", "verdict": "support", "confidence": 0.9}]}', {}

    c = LLMClient({"provider": "deepseek", "model": "stub", "temperature": 0.0,
                   "retries": 1, "base_url": "", "api_key_env": "STUB_API_KEY", "timeout_sec": 1})
    c._real = _Flaky()

    conv = {
        "conversation_id": "conv_normal_01",
        "scenario_id": "scenario_normal_01",
        "turns": [
            {"turn_index": 1, "user_input": "我是计算机专业大三学生，目标是保研。",
             "agent_output": "好的。", "state_snapshot": {"slots": {"专业": "计算机"},
                                                          "intent": "保研规划", "confirmed_entities": []}},
            {"turn_index": 2, "user_input": "那我需要修离散数学吗？",
             "agent_output": "需要，离散数学是必修课。",
             "state_snapshot": {"slots": {"专业": "计算机"}, "intent": "选课规划",
                                "confirmed_entities": []}},
        ],
    }
    res = run_conversation(conv, scn, {}, c, cfg)
    assert len(res.turns) == 2, "单轮裁判失败不应丢轮次"
    assert res.turns[0].judge_failed is True, "首轮应被标为裁判失效"
    assert res.turns[0].judge_error_reason, "失效原因必须落盘"
    assert res.turns[1].judge_failed is False, "恢复后不应继续标失效"
