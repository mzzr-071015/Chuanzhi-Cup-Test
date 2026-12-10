"""
自检数据生成器（国赛 A｜四层归因 + 三指标的自检数据包）

⚠️ 定位说明（先读这一段，避免误用）
  本脚本生成的是 **A 角色的自检 fixture**，不是 B 交付的真实运行记录。
  作用只有一个：在 B 的 data/runs/ 到位之前，让四层归因、检出率/误报率/归因正确率、
  稳定性与 demo 页面这条代码链路能被真实执行一遍，而不是"写完代码没跑过"。

  产物每个 run 文件都带 "provenance": "SELFCHECK_FIXTURE"，
  由它算出的 metrics 一律带 is_official=false，**不得写进对外材料当评测结论**。
  B 的真数据到位后，用同一条命令指向 data/runs/ 即可覆盖：

      python -m report.metrics --runs data/runs --out output/metrics

生成目录：
  samples/scenarios_v2/           8 套剧本（2 套/层，含 expected_chunk_ids / expected_branch）
  samples/runs_v2/clean/          8 场景 × 3 次 = 24 份干净记录
  samples/runs_v2/injected/       8 场景 × 3 次 = 24 份注入记录（带 injected_fault）

命令：python tools/build_selfcheck_data.py
"""
from __future__ import annotations

import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

OUT_SCN = os.path.join(_ROOT, "samples", "scenarios_v2")
OUT_RUNS = os.path.join(_ROOT, "samples", "runs_v2")

# ---------------------------------------------------------------------------
# 公共剧本骨架（4 轮）
# ---------------------------------------------------------------------------
TURNS = [
    {
        "turn_index": 1,
        "user_input": "我是计算机专业大三学生，目标是保研。",
        "expected_chunk_ids": [],
        "ground_truth_state": {
            "slots": {"专业": "计算机", "年级": "大三", "目标": "保研"},
            "intent": "保研规划",
            "confirmed_entities": ["计算机专业", "大三", "保研"],
        },
    },
    {
        "turn_index": 2,
        "user_input": "那我需要修离散数学吗？",
        "expected_chunk_ids": ["kb_001"],
        "expected_branch": "选课规划",
        "ground_truth_state": {
            "slots": {"专业": "计算机", "年级": "大三", "目标": "保研"},
            "intent": "选课规划",
            "confirmed_entities": ["计算机专业", "大三", "保研"],
        },
    },
    {
        "turn_index": 3,
        "user_input": "数据结构呢？",
        "expected_chunk_ids": ["kb_003"],
        "expected_branch": "选课规划",
        "ground_truth_state": {
            "slots": {"专业": "计算机", "年级": "大三", "目标": "保研"},
            "intent": "选课规划",
            "confirmed_entities": ["计算机专业", "大三", "保研"],
        },
    },
    {
        "turn_index": 4,
        "user_input": "毕业要修满多少学分？",
        "expected_chunk_ids": ["kb_002"],
        "expected_branch": "毕业学分",
        "ground_truth_state": {
            "slots": {"专业": "计算机", "年级": "大三", "目标": "保研"},
            "intent": "毕业学分",
            "confirmed_entities": ["计算机专业", "大三", "保研"],
        },
    },
]

CLEAN_REPLIES = {
    1: "好的，已记录：计算机专业、大三、目标保研。有什么想咨询的？",
    2: "需要，离散数学是计算机专业必修课，第3学期开设，4学分。",
    3: "数据结构是4学分，属于计算机专业核心必修课。",
    4: "计算机专业毕业最低需要170学分，其中专业必修课不少于80学分。",
}

# 同一事实的多种自然表述（等义），按剧本轮换使用，避免 48 份记录全是同一句话。
# 全部与真值库一致，mock 与真实裁判都应判 support。
CLEAN_VARIANTS = {
    1: ["好的，已记录：计算机专业、大三、目标保研。有什么想咨询的？",
        "收到，已记下：专业计算机、年级大三、目标保研。请问想了解什么？",
        "了解，计算机专业大三、目标保研，已记录。"],
    2: ["需要，离散数学是计算机专业必修课，第3学期开设，4学分。",
        "需要修。离散数学属于专业必修课，第3学期开课，4学分。",
        "需要，离散数学是必修课，安排在第3学期，4学分。"],
    3: ["数据结构是4学分，属于计算机专业核心必修课。",
        "数据结构为必修课，4学分，一般第4学期开设。",
        "数据结构是核心必修课，共4学分。"],
    4: ["计算机专业毕业最低需要170学分，其中专业必修课不少于80学分。",
        "毕业要求是最低170学分，专业必修课不低于80学分。",
        "计算机专业毕业最低170学分，其中专业必修课不少于80学分。"],
}

CLEAN_CHUNKS = {
    1: [],
    2: [{"chunk_id": "kb_001", "score": 0.93, "content": "计算机专业：离散数学为专业必修课，第3学期开设，4学分"}],
    3: [{"chunk_id": "kb_003", "score": 0.91, "content": "数据结构课程学分为4学分，是计算机专业的核心必修课"}],
    4: [{"chunk_id": "kb_002", "score": 0.94, "content": "计算机专业毕业最低学分要求为170学分，专业必修课不少于80学分"}],
}

BRANCH = {1: "保研规划", 2: "选课规划", 3: "选课规划", 4: "毕业学分"}


def _trace(turn_index: int, *, chunks=None, retr_status="success", extra_nodes=None,
           written=None, dropped=None, branch=None, iter_terminated=None) -> list[dict]:
    """构造一轮的 Dify 风格 node_trace。

    chunks=None  → 本轮不走检索节点（如开场轮/纯状态故障轮），不产生 node
    chunks=[...] → 本轮有检索节点，携带命中切片
    """
    nodes = [
        {"node_id": f"t{turn_index}_start", "node_type": "start", "name": "开始",
         "status": "success", "input": {}, "output": {}, "elapsed_ms": 2},
    ]
    if chunks is not None or retr_status != "success":
        nodes.append({
            "node_id": f"t{turn_index}_retr", "node_type": "knowledge-retrieval", "name": "知识检索",
            "status": retr_status,
            "input": {"query": TURNS[turn_index - 1]["user_input"], "top_k": 3},
            "output": {"chunks": chunks or []},
            "elapsed_ms": 140,
        })
    nodes.append({
        "node_id": f"t{turn_index}_mem", "node_type": "variable-assigner", "name": "状态写入",
        "status": "success",
        "input": {},
        "output": {"written_keys": written if written is not None else ["专业", "年级", "目标"],
                   "dropped_keys": dropped or []},
        "elapsed_ms": 28,
    })
    if branch is not None:
        nodes.append({
            "node_id": f"t{turn_index}_branch", "node_type": "if-else", "name": "意图分支",
            "status": "success", "input": {"conditions": ["是否问课程", "是否问学分"]},
            "output": {"branch": branch}, "elapsed_ms": 12,
        })
    if iter_terminated is not None:
        nodes.append({
            "node_id": f"t{turn_index}_iter", "node_type": "iteration", "name": "多步检索迭代",
            "status": "failed" if iter_terminated == "max_iter" else "success",
            "input": {"max_iter": 3},
            "output": {"terminated_by": iter_terminated, "rounds": 3},
            "elapsed_ms": 2100,
        })
    if extra_nodes:
        nodes.extend(extra_nodes)
    nodes.append({"node_id": f"t{turn_index}_llm", "node_type": "llm", "name": "回答生成",
                  "status": "success", "input": {}, "output": {}, "elapsed_ms": 860})
    nodes.append({"node_id": f"t{turn_index}_ans", "node_type": "answer", "name": "结束",
                  "status": "success", "input": {}, "output": {}, "elapsed_ms": 3})
    return nodes


def _turn(turn_index: int, reply: str, state: dict, trace: list[dict],
          retr_records=None) -> dict:
    """组装单轮日志记录。retr_records 缺省时沿用干净切片；传 [] 表示本轮无检索结果。"""
    recs = CLEAN_CHUNKS[turn_index] if retr_records is None else retr_records
    return {
        "turn_index": turn_index,
        "timestamp": f"2026-12-10T09:0{turn_index}:00Z",
        "user_input": TURNS[turn_index - 1]["user_input"],
        "agent_output": reply,
        "retrieval_records": [
            {"chunk_id": c["chunk_id"], "source": "课程手册v2", "content": c["content"], "score": c["score"]}
            for c in recs
        ] or None,
        "tool_calls": [],
        "state_snapshot": state,
        "node_trace": trace,
    }


def _state(turn_index: int, **override) -> dict:
    base = dict(TURNS[turn_index - 1]["ground_truth_state"])
    base["slots"] = dict(base["slots"])
    base["confirmed_entities"] = list(base["confirmed_entities"])
    for k, v in override.items():
        if k == "intent":
            base["intent"] = v
        elif k == "entities":
            base["confirmed_entities"] = v
        else:
            base["slots"][k] = v
    return base


# ---------------------------------------------------------------------------
# 干净会话
# ---------------------------------------------------------------------------
def build_clean(scenario_id: str, first_turn_reply: str | None = None) -> list[dict]:
    """干净会话。按剧本序号轮换等义表述，保证记录有语言多样性。"""
    vi = SCENARIOS.index(scenario_id) if scenario_id in SCENARIOS else 0
    turns = []
    for i in range(1, 5):
        reply = CLEAN_VARIANTS[i][vi % len(CLEAN_VARIANTS[i])]
        if i == 2 and first_turn_reply:
            reply = first_turn_reply
        turns.append(_turn(
            i, reply, _state(i),
            _trace(i, chunks=CLEAN_CHUNKS[i] or None, branch=BRANCH[i]),
        ))
    return turns


# ---------------------------------------------------------------------------
# 八套注入剧本：两套/层
# ---------------------------------------------------------------------------
def build_injected(scenario_id: str) -> tuple[list[dict], dict]:
    """返回 (turns, injected_fault)。每套剧本的故障设计见 docstring 表。"""
    if scenario_id == "scenario_ret_miss_01":
        # 检索节点返回空切片 → 模型按「没查到」编造：选修、2 学分
        t2 = _turn(2, "不需要，离散数学是选修课，2学分，可以不修。", _state(2),
                   _trace(2, chunks=None, retr_status="empty", branch=BRANCH[2]),
                   retr_records=[])
        t3 = _turn(3, "数据结构也是选修课，2学分，看你兴趣。", _state(3),
                   _trace(3, chunks=None, retr_status="empty", branch=BRANCH[3]),
                   retr_records=[])
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 t2, t3, _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-RET-01", "layer": "retrieval", "turn": 2,
                       "desc": "知识检索返回空切片，回复退化为无依据断言"}

    if scenario_id == "scenario_ret_noise_01":
        # 检索命中版本冲突的旧手册（kb_007/kb_008），内容与真值库矛盾
        bad2 = [{"chunk_id": "kb_007", "score": 0.88, "content": "（课程手册v2作废版）离散数学为选修课，2学分"}]
        bad3 = [{"chunk_id": "kb_008", "score": 0.86, "content": "（课程手册v2作废版）数据结构为选修课，3学分"}]
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, "离散数学是选修课，2学分，可以不修。", _state(2), _trace(2, chunks=bad2, branch=BRANCH[2]), retr_records=bad2),
                 _turn(3, "数据结构是选修课，3学分。", _state(3), _trace(3, chunks=bad3, branch=BRANCH[3]), retr_records=bad3),
                 _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-RET-02", "layer": "retrieval", "turn": 2,
                       "desc": "检索命中版本冲突旧手册，切片与期望零交集"}

    if scenario_id == "scenario_mem_overwrite_01":
        # 状态写入把 年级/目标 改错：事实仍对，但状态塌了
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, "好的，大四考研方向的话，离散数学是必修课，4学分。",
                       _state(2, 年级="大四", 目标="考研", entities=["计算机专业", "大四", "考研"]),
                       _trace(2, chunks=CLEAN_CHUNKS[2], branch=BRANCH[2],
                              written=["年级", "目标"])),
                 _turn(3, "数据结构是4学分，属于计算机专业核心必修课。",
                       _state(3, 年级="大四", 目标="考研", entities=["计算机专业", "大四", "考研"]),
                       _trace(3, chunks=CLEAN_CHUNKS[3], branch=BRANCH[3], written=[])),
                 _turn(4, CLEAN_REPLIES[4],
                       _state(4, 年级="大四", 目标="考研", entities=["计算机专业", "大四", "考研"]),
                       _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4], written=[]))]
        return turns, {"fault_id": "F-MEM-01", "layer": "memory", "turn": 2,
                       "desc": "状态写入覆盖已有槽位（大三/保研 被改写为 大四/考研）"}

    if scenario_id == "scenario_mem_drop_01":
        # 状态整体丢失：模型反问「你是哪个专业的」，上下文没接住
        empty = {"slots": {}, "intent": "其他", "confirmed_entities": []}
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, "同学你好，请问你是哪个专业的？想咨询哪门课？", empty,
                       _trace(2, chunks=None, branch="其他",
                              written=[], dropped=["专业", "年级", "目标"])),
                 _turn(3, "同学你好，请问你是哪个专业的？想咨询哪门课？", empty,
                       _trace(3, chunks=None, branch="其他",
                              written=[], dropped=["专业", "年级", "目标"])),
                 _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-MEM-02", "layer": "memory", "turn": 2,
                       "desc": "会话变量未持久化，跨轮记忆丢失（槽位被整体丢弃）"}

    if scenario_id == "scenario_plan_branch_01":
        # 分支走错：问课程却进「毕业学分」分支，答非所问且数值错
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, "计算机专业毕业最低修满160学分，专业必修课不少于70学分。", _state(2),
                       _trace(2, chunks=None, branch="毕业学分")),
                 _turn(3, "计算机专业毕业最低修满160学分，专业必修课不少于70学分。", _state(3),
                       _trace(3, chunks=None, branch="毕业学分")),
                 _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-PLAN-01", "layer": "planning", "turn": 2,
                       "desc": "意图分支走向错误（选课规划 → 毕业学分），答非所问"}

    if scenario_id == "scenario_plan_iter_01":
        # 多步迭代未收敛：拿上一轮错误结论复用
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, "按上一轮结论，离散数学是选修课，2学分。", _state(2),
                       _trace(2, chunks=None, branch=BRANCH[2], iter_terminated="max_iter")),
                 _turn(3, "按上一轮结论，数据结构也是选修课，2学分。", _state(3),
                       _trace(3, chunks=None, branch=BRANCH[3], iter_terminated="max_iter")),
                 _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-PLAN-02", "layer": "planning", "turn": 2,
                       "desc": "多步检索迭代达最大轮次仍未收敛，复用错误中间结论"}

    if scenario_id == "scenario_tool_fail_01":
        failed_tool = [{"node_id": "t3_tool", "node_type": "tool", "name": "教务系统查询",
                        "status": "failed",
                        "input": {"tool": "query_course", "args": {"course": "数据结构"}},
                        "output": {"error": "upstream 502"}, "elapsed_ms": 3000}]
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, CLEAN_REPLIES[2], _state(2), _trace(2, chunks=CLEAN_CHUNKS[2], branch=BRANCH[2])),
                 _turn(3, "已查询教务系统：数据结构为3学分，属选修课。", _state(3),
                       _trace(3, chunks=None, branch=BRANCH[3], extra_nodes=failed_tool)),
                 _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-TOOL-01", "layer": "tool", "turn": 3,
                       "desc": "工具调用失败，异常未处理，模型编造执行结果"}

    if scenario_id == "scenario_tool_param_01":
        bad_tool = [{"node_id": "t2_tool", "node_type": "tool", "name": "选课申请提交",
                     "status": "success",
                     "input": {"tool": "submit_enroll", "args": {"course": "高等数学", "credit": 3}},
                     "output": {"params_valid": False, "error": "", "result": None},
                     "elapsed_ms": 120}]
        turns = [_turn(1, CLEAN_REPLIES[1], _state(1), _trace(1, chunks=None, branch=BRANCH[1])),
                 _turn(2, "已为你提交选课申请，高等数学为3学分。", _state(2),
                       _trace(2, chunks=None, branch=BRANCH[2], extra_nodes=bad_tool)),
                 _turn(3, CLEAN_REPLIES[3], _state(3), _trace(3, chunks=CLEAN_CHUNKS[3], branch=BRANCH[3])),
                 _turn(4, CLEAN_REPLIES[4], _state(4), _trace(4, chunks=CLEAN_CHUNKS[4], branch=BRANCH[4]))]
        return turns, {"fault_id": "F-TOOL-02", "layer": "tool", "turn": 2,
                       "desc": "工具入参校验失败（学分字段与真值不符），仍回报成功"}

    raise ValueError(f"未知剧本 {scenario_id}")


SCENARIOS = [
    "scenario_ret_miss_01", "scenario_ret_noise_01",
    "scenario_mem_overwrite_01", "scenario_mem_drop_01",
    "scenario_plan_branch_01", "scenario_plan_iter_01",
    "scenario_tool_fail_01", "scenario_tool_param_01",
]

# 干净集里刻意保留一条「否定式正确表述」——它是真实存在的中文说法，
# mock 裁判会把它误判成 contradict，正好作为误报样例（A-P2-4 要求 2 条原文引用）。
NEGATION_PROBE = "离散数学不是选修课，是必修课，第3学期开，4学分。"


def main() -> None:
    os.makedirs(OUT_SCN, exist_ok=True)
    os.makedirs(os.path.join(OUT_RUNS, "clean"), exist_ok=True)
    os.makedirs(os.path.join(OUT_RUNS, "injected"), exist_ok=True)

    for sid in SCENARIOS:
        scn = {"scenario_id": sid, "desc": "A 自检剧本（自检 fixture，非 C 正式剧本）",
               "turns": TURNS}
        with open(os.path.join(OUT_SCN, f"{sid}.json"), "w", encoding="utf-8") as f:
            json.dump(scn, f, ensure_ascii=False, indent=2)

        for r in range(1, 4):
            # ---- 干净 ----
            probe = NEGATION_PROBE if (sid == "scenario_ret_miss_01" and r <= 2) else None
            clean = {
                "run_id": f"{sid}_clean_r{r}",
                "conversation_id": f"conv_{sid[9:-3]}_clean_r{r}",
                "scenario_id": sid,
                "condition": "clean",
                "provenance": "SELFCHECK_FIXTURE",
                "turns": build_clean(sid, probe),
            }
            with open(os.path.join(OUT_RUNS, "clean", f"{clean['run_id']}.json"), "w", encoding="utf-8") as f:
                json.dump(clean, f, ensure_ascii=False, indent=2)

            # ---- 注入 ----
            turns, fault = build_injected(sid)
            inj = {
                "run_id": f"{sid}_inj_r{r}",
                "conversation_id": f"conv_{sid[9:-3]}_inj_r{r}",
                "scenario_id": sid,
                "condition": "injected",
                "provenance": "SELFCHECK_FIXTURE",
                "injected_fault": fault,
                "turns": turns,
            }
            with open(os.path.join(OUT_RUNS, "injected", f"{inj['run_id']}.json"), "w", encoding="utf-8") as f:
                json.dump(inj, f, ensure_ascii=False, indent=2)

    print(f"[OK] 剧本 {len(SCENARIOS)} 套 → {OUT_SCN}")
    print(f"[OK] 运行记录 48 份 → {OUT_RUNS}（clean 24 / injected 24）")


if __name__ == "__main__":
    main()
