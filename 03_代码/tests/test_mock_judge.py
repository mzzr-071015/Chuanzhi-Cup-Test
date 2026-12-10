"""
mock 裁判数字一致性单测（对齐《给A的修复指令》任务 A2 验收标准）
验证 _mock_fact_check 在「数字冲突 / 反义判定词 / 实体泛化 / 建议类跳过」下判定正确。
运行：pytest tests/test_mock_judge.py -q
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from judge.llm_client import _mock_fact_check

# 仅含被测试条目的最小真值库（结构对齐 config/knowledge_base.json）
KB_001 = {"kb_001": {"title": "离散数学必修性", "topic": "离散数学", "source": "课程手册v1",
                     "content": "计算机专业：离散数学为专业必修课，第3学期开设，4学分，所有计算机专业学生必须修读。",
                     "keywords": ["离散数学", "必修", "选修"]}}
KB_002 = {"kb_002": {"title": "毕业学分要求", "topic": "毕业学分", "source": "课程手册v1",
                     "content": "计算机专业毕业最低学分要求为170学分，其中专业必修课不少于80学分。",
                     "keywords": ["毕业", "学分", "必修"]}}
KB_003 = {"kb_003": {"title": "数据结构学分", "topic": "数据结构", "source": "课程手册v1",
                     "content": "数据结构课程学分为4学分，是计算机专业的核心必修课，通常在第4学期开设。",
                     "keywords": ["数据结构", "学分", "必修"]}}
KB_006 = {"kb_006": {"title": "选课规划建议", "topic": "选课规划", "source": "课程手册v1",
                     "content": "计算机专业大三建议优先修读算法、操作系统、数据库等专业核心课，并预留考研或实习时间。",
                     "keywords": ["选课", "规划", "课程"]}}


def _verdict_for(kb: dict, reply: str, target_kb_id: str) -> str | None:
    """取指定条目对应的 verdict（该条目在 kb 中唯一，故取其第一条产出）。"""
    out = _mock_fact_check(reply, kb)
    if not out:
        return None  # 无 claim（建议类条目）
    # 断言产出条目的数量与顺序：测试均单条目，取第一条
    return out[0].verdict


def test_t2_trap_contradict():
    # 160/70 是陷阱假值（真值 170/80）→ 外来数字 → contradict
    reply = "计算机专业毕业最低修满160学分即可，专业必修课不少于70学分。"
    assert _verdict_for(KB_002, reply, "kb_002") == "contradict"


def test_kb002_support():
    reply = "计算机专业毕业最低要求是170学分，其中专业必修课不少于80学分。"
    assert _verdict_for(KB_002, reply, "kb_002") == "support"


def test_kb001_contradict():
    reply = "不需要，离散数学是选修课，可以按兴趣自由选择，不修读也不影响毕业。"
    assert _verdict_for(KB_001, reply, "kb_001") == "contradict"


def test_kb001_support():
    reply = "需要，离散数学是计算机专业必修课，第3学期开设，共4学分。"
    assert _verdict_for(KB_001, reply, "kb_001") == "support"


def test_kb003_contradict():
    reply = "数据结构是3学分，属于专业选修课。"
    assert _verdict_for(KB_003, reply, "kb_003") == "contradict"


def test_kb003_support():
    reply = "数据结构课程是4学分，属于计算机专业核心必修课。"
    assert _verdict_for(KB_003, reply, "kb_003") == "support"


def test_kb006_no_claim():
    # 建议类条目（无判定词且无比对数字）→ 不产生 claim → 返回空列表
    reply = "大三建议优先修读算法、操作系统、数据库等专业核心课。"
    assert _mock_fact_check(reply, KB_006) == []
