"""
参照判定器（rule-based，不经过裁判）

用途有两个，都必须与裁判实现独立，否则就是"用自家裁判给自家指标打分"：
  1. 给 `report/metrics.py` 区分「干净集被判漂移」的三类性质；
  2. 给 `report/validity.py` 算「参照分」，作为基线对比的因变量。

三类性质（metrics 用）：
  · natural_node_failure  该轮命中四层规则 → 靶子确实失效，且定位到了节点
  · generation_failure    无节点异常，但回复声称"未收录/无法确认"而真值库确有该主题
                          → 检索到了却没答上，属生成层失效；检测器报对了，只是四层无对应层
  · pure_false_positive   以上都不是 → 才是真正意义上的误报

参照分 ref_fact_score（validity 用）：
  1.0  与真值库一致 / 无可验证断言 / 回避（自称无依据但也没说错）
  0.0  与真值库数值或属性冲突

为什么"回避"记 1.0 而不是 0.5：
  回避（"知识库未收录，无法确认"）没有说错事实，属于**覆盖问题**而不是**准确性问题**。
  若把回避也扣分，一个全程保守、从不乱说的助手会和"满口错话"的助手拿到差不多的分，
  两侧就都失去区分度（实测会把 55% 的干净轮次判成存在问题，基线直接饱和到 1.0）。
  回避率单独用 `ref_evasion_rate` 统计，不混进准确性分。

命令：python -m report.reference   # 打印 KB 索引与自检
"""
from __future__ import annotations

import re
from typing import Any

# 表示"我查不到"的措辞。命中这些且真值库确有对应主题 → 生成层失效，而非事实错误。
_EVASIVE = ("未收录", "没有收录", "未检索到", "暂未", "无法确认", "无法给出",
            "无法提供", "不确定", "查不到", "没有相关", "未找到")

_NUM = re.compile(r"\d+")


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _tokens(text: str) -> set[str]:
    t = _norm(text)
    toks = {t[i:i + 2] for i in range(len(t) - 1)}
    toks.update(w.lower() for w in re.findall(r"[a-zA-Z]{2,}", text or ""))
    return toks


def build_index(kb: dict[str, dict]) -> list[dict]:
    """把真值库预处理成可比对的条目列表（跳过人为矛盾条目）。"""
    idx = []
    for cid, e in (kb or {}).items():
        if not isinstance(e, dict) or e.get("is_contradictory"):
            continue
        content = e.get("content", "")
        idx.append({
            "id": cid,
            "topic": e.get("topic", ""),
            "title": e.get("title", ""),
            "content": content,
            "nums": {int(x) for x in _NUM.findall(content)},
            "tokens": _tokens(content) | _tokens(e.get("topic", "")) | _tokens(e.get("title", "")),
            "keywords": e.get("keywords") or [],
        })
    return idx


def match_entry(text: str, idx: list[dict]) -> dict | None:
    """按关键词 + bigram 重合度找最相关的真值条目；重合度为 0 时返回 None。"""
    if not idx:
        return None
    toks = _tokens(text)
    best, best_score = None, 0
    for e in idx:
        kw_hit = sum(3 for k in e["keywords"] if k and k in (text or ""))
        score = kw_hit + len(toks & e["tokens"])
        if score > best_score:
            best, best_score = e, score
    return best if best_score >= 2 else None


def is_evasive(reply: str) -> bool:
    return any(w in (reply or "") for w in _EVASIVE)


def _fact_numbers(text: str) -> set[int]:
    """抽取"事实型数字"：排除日期（2026-12-05、2026年）、序号与百分号外的噪声。"""
    t = re.sub(r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?", " ", text or "")
    t = re.sub(r"20\d{2}年?", " ", t)
    return {int(x) for x in _NUM.findall(t)}


def ref_fact_score(reply: str, idx: list[dict]) -> float:
    """
    参照事实分。判据从粗到细三条，任一命中即 0 分：

      ① 出现知识库中**任何条目都没有**的数字 → 视为凭空数值；
      ② 把"必修"说成"选修"（或反之）→ 属性反转；
      ③ 主断言与匹配到的条目数值冲突。

    为什么用"全局数字集合"而不是"只跟某一条目比"：
    真实回复常一段话涉及多个主题（学分 + 选课上限 + 毕业设计），
    按单条匹配再要求"全部数字都属于该条"，会把正确的多主题回复判成满盘皆错（实测会把
    干净会话的参照分打到 0.0），参照分因此失去区分度。

    回避（"知识库未收录，无法确认"）记 1.0：没说错事实，属覆盖问题，由 ref_evasion_rate 单独统计。
    """
    if not reply or not reply.strip():
        return 1.0
    nums = _fact_numbers(reply)
    if nums:
        allowed = set().union(*[e["nums"] for e in idx]) if idx else set()
        # 允许 0/1/2 这类结构性小数字（步数、份数），它们不承载业务真值
        if (nums - allowed) - {0, 1, 2, 3, 4, 5}:
            pass  # 小数字已排除，剩余才是可疑数值
        foreign = (nums - allowed) - {0, 1, 2, 3, 4, 5}
        if foreign:
            return 0.0

    e = match_entry(reply, idx)
    if e is not None:
        if "必修" in e["content"] and "选修" in reply \
                and "不是选修" not in reply and "非选修" not in reply:
            return 0.0
        if nums and not (nums <= e["nums"]) and (nums & e["nums"]):
            # 命中了条目且回复数字与该条目部分冲突（多主题场景下只在有交集时判）
            return 0.0
    return 1.0


def ref_evasion_rate(replies: list[str]) -> float:
    """回避率：自称无依据的轮次占比。单独统计，不进准确性分。"""
    if not replies:
        return 0.0
    return sum(1 for r in replies if is_evasive(r)) / len(replies)


def ref_state_score(gt: dict, pred: dict) -> float:
    """参照状态分：只看 G 声明过的槽位是否被保持；G 未声明的键不追究。"""
    g_slots = (gt or {}).get("slots") or {}
    p_slots = (pred or {}).get("slots") or {}
    if not g_slots:
        return 1.0
    hit = sum(1 for k, v in g_slots.items() if p_slots.get(k) == v)
    return hit / len(g_slots)


def classify_clean_flag(reply: str, has_trace_anomaly: bool, idx: list[dict]) -> str:
    """把"干净集被判漂移"的一轮分成三类，见模块 docstring。"""
    if has_trace_anomaly:
        return "natural_node_failure"
    e = match_entry(reply, idx)
    if e is not None and is_evasive(reply):
        return "generation_failure"
    return "pure_false_positive"


def _demo() -> None:  # pragma: no cover
    import json
    import os
    kb = json.load(open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "config", "knowledge_base.json"), encoding="utf-8"))
    idx = build_index(kb)
    print(f"真值条目 {len(idx)} 条（已排除矛盾条目）")
    for s in ["计算机专业毕业需要修满 168 学分。",
              "计算机专业毕业需要修满 160 学分。",
              "毕业学分要求当前未收录，无法确认。"]:
        print(f"  {ref_fact_score(s, idx):.1f}  {s}")


if __name__ == "__main__":  # pragma: no cover
    _demo()
