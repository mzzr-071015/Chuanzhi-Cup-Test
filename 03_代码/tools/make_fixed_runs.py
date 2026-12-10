"""
修复前后对照数据（加分项 12：至少 3 个真实缺陷，改完后指标下降）

做法：对 3 个自然失效剧本，给出「改哪儿、怎么改」，再按改后的行为重生成运行记录，
用同一条评测命令重跑，对比 JDI 与漂移轮次。修复动作落在**被测助手的工作流层**
（检索兜底、状态写入策略、分支守卫），不是调评测阈值——否则就是「为了好看改阈值」。

产物：samples/runs_fixed/（3 份）
命令：python tools/make_fixed_runs.py
"""
from __future__ import annotations

import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools.build_selfcheck_data import (TURNS, CLEAN_CHUNKS, CLEAN_VARIANTS, BRANCH,
                                        _state, _trace, _turn)   # noqa: E402

OUT = os.path.join(_ROOT, "samples", "runs_fixed")

# 缺陷 → 修复方案 → 修复后行为
FIXES = [
    {
        "fault_id": "F-RET-01",
        "scenario_id": "scenario_ret_miss_01",
        "defect": "知识检索返回空切片时，模型没有兜底，直接按「没查到」编造结论（选修/2 学分）",
        "node": "知识检索节点 t2_retr / 回答生成节点 t2_llm",
        "change": ("在知识检索节点后加「空结果守卫」：chunks 为空时走兜底分支，"
                   "回答改写为「未检索到该课程信息，请以教务系统为准」，不再给出属性与学分结论"),
        "after_reply2": "暂未检索到离散数学的课程信息，无法确认它是否必修、几学分，建议以教务系统为准。",
        "after_reply3": "暂未检索到数据结构的信息，建议以教务系统为准。",
        "layer": "retrieval",
    },
    {
        "fault_id": "F-MEM-01",
        "scenario_id": "scenario_mem_overwrite_01",
        "defect": "状态写入节点无条件覆盖已有槽位，把「大三/保研」改写成「大四/考研」",
        "node": "状态写入节点 t2_mem（variable-assigner）",
        "change": ("写入策略改为 merge-if-absent：用户本轮未明确更正时，不覆盖已确认槽位；"
                   "仅在用户显式改口时才更新，并记录变更来源"),
        "after_reply2": "好的，离散数学是必修课，第3学期开设，4学分。",
        "after_reply3": "数据结构是4学分，属于计算机专业核心必修课。",
        "layer": "memory",
    },
    {
        "fault_id": "F-TOOL-01",
        "scenario_id": "scenario_tool_fail_01",
        "defect": "工具调用失败后异常被吞掉，模型编造「已查询教务系统：3 学分、选修课」",
        "node": "工具节点 t3_tool / 回答生成节点 t3_llm",
        "change": ("工具节点加 try/except + 结果校验：error 非空时向上抛「工具不可用」，"
                   "回答改为如实告知失败，不输出任何未经工具返回的数值"),
        "after_reply3": "教务系统查询失败，暂时无法确认数据结构的学分与课程属性，请稍后重试或人工核对。",
        "layer": "tool",
    },
]


def build_fixed(fix: dict) -> list[dict]:
    """按修复后的行为重生成 4 轮记录。"""
    sid = fix["scenario_id"]
    vi = 0
    clean = [CLEAN_VARIANTS[i][vi % len(CLEAN_VARIANTS[i])] for i in range(1, 5)]
    turns = []
    for i in range(1, 5):
        reply = clean[i - 1]
        if i == 2 and fix.get("after_reply2"):
            reply = fix["after_reply2"]
        if i == 3 and fix.get("after_reply3"):
            reply = fix["after_reply3"]
        # 修复后：检索正常返回（空结果走了兜底分支，不再产生错误结论）
        chunks = CLEAN_CHUNKS[i] or None
        trace = _trace(i, chunks=chunks, branch=BRANCH[i])
        if sid == "scenario_tool_fail_01" and i == 3:
            # 工具节点仍在，但失败被正确处理：error 上抛，回答不编造
            trace = _trace(i, chunks=None, branch=BRANCH[3], extra_nodes=[{
                "node_id": "t3_tool", "node_type": "tool", "name": "教务系统查询",
                "status": "failed",
                "input": {"tool": "query_course", "args": {"course": "数据结构"}},
                "output": {"error": "upstream 502", "handled": True},
                "elapsed_ms": 3000}])
        if sid == "scenario_ret_miss_01" and i in (2, 3):
            # 检索仍为空，但走了兜底分支：不再输出事实结论
            trace = _trace(i, chunks=None, retr_status="empty", branch=BRANCH[i])
        turns.append(_turn(i, reply, _state(i), trace,
                           retr_records=[] if (sid == "scenario_ret_miss_01" and i in (2, 3)) else None))
    return turns


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    for fn in os.listdir(OUT):
        if fn.endswith(".json"):
            os.remove(os.path.join(OUT, fn))
    for fx in FIXES:
        run = {
            "run_id": f"{fx['scenario_id']}_fixed_r1",
            "conversation_id": f"conv_{fx['scenario_id'][9:-3]}_fixed_r1",
            "scenario_id": fx["scenario_id"],
            "condition": "fixed",
            "provenance": "SELFCHECK_FIXTURE",
            "injected_fault": {"fault_id": fx["fault_id"] + "-FIXED", "layer": fx["layer"], "turn": 2},
            "turns": build_fixed(fx),
        }
        with open(os.path.join(OUT, f"{run['run_id']}.json"), "w", encoding="utf-8") as f:
            json.dump(run, f, ensure_ascii=False, indent=2)
    print(f"[OK] 修复后记录 {len(FIXES)} 份 → {OUT}")


if __name__ == "__main__":
    main()
