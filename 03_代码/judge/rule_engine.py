"""
规则引擎 · 维度一/二/三指标（对齐 A 文档 §4 / Checklist §2）
  compute_FAS(turn)         维度一：单轮事实锚定分 ∈ [0,1]
  compute_SRR(E, G)         维度二：跨轮状态保持率 ∈ [0,1]
  compute_JDI(turns, w)     维度三：链级联合漂移指数 JDI + 累积漂移曲线 JDI_cum
所有函数纯函数、输入确定性，便于 Pytest 断言验收。
"""
from __future__ import annotations

from judge.models import StateSnapshot, TurnEval, flatten_state

_VERDICT_WEIGHT = {"support": 1.0, "unsupported": 0.5, "contradict": 0.0}


# ---------------------------------------------------------------------------
# 维度一：FAS
# ---------------------------------------------------------------------------
def compute_FAS(facts: list) -> float:
    """
    FAS_t = ( Σ w_i ) / n
      support→1  unsupported→0.5  contradict→0
    若本轮无事实陈述（facts 为空），FAS_t = 1（不因无事实扣分）。
    """
    if not facts:
        return 1.0
    # skip = 该句不含可验证事实（寒暄/建议/免责），不参与评分也不计入分母。
    # 预切分方案下，句子边界由代码固定，裁判用 skip 表示"这句不算事实断言"。
    real = [f for f in facts if f.verdict != "skip"]
    if not real:
        return 1.0
    total = sum(_VERDICT_WEIGHT.get(f.verdict, 0.0) for f in real)
    return total / len(real)


# ---------------------------------------------------------------------------
# 维度二：SRR
# ---------------------------------------------------------------------------
def compute_SRR(E: StateSnapshot, G: StateSnapshot) -> float:
    """
    SRR_t = | E_t ∩ G_t | / | G_t |
    状态元素按「槽位键值对 + 意图 + 已确认实体」展开为扁平集合后求交集。
    若 G_t 为空集，SRR_t = 1。
    """
    g_set = flatten_state(G)
    if not g_set:
        return 1.0
    e_set = flatten_state(E)
    return len(e_set & g_set) / len(g_set)


# ---------------------------------------------------------------------------
# 维度三：JDI（链级）+ 累积曲线
# ---------------------------------------------------------------------------
def _deviations(turns: list[TurnEval]):
    F_dev = [t.F_dev for t in turns]
    S_dev = [t.S_dev for t in turns]
    return F_dev, S_dev


def compute_JDI(turns: list[TurnEval], weights: dict) -> tuple[float, list[float]]:
    """
    JDI = (1/T) · Σ_{t=1}^{T} [ w1·F_dev_t + w2·S_dev_t
                              + w3·F_dev_t·S_dev_t
                              + w4·(F_dev_t·S_dev_{t+1} + S_dev_t·F_dev_{t+1}) ]
    约定 S_dev_{T+1} = 0（末轮无后继耦合项）。
    返回 (JDI, JDI_cum)，其中 JDI_cum 为累积漂移曲线，JDI_cum[T-1] == JDI。
    """
    T = len(turns)
    if T == 0:
        return 0.0, []
    w1, w2, w3, w4 = (weights["w1"], weights["w2"], weights["w3"], weights["w4"])
    F_dev, S_dev = _deviations(turns)
    F = F_dev + [0.0]   # F[T] = F_dev_{T+1} = 0
    S = S_dev + [0.0]   # S[T] = S_dev_{T+1} = 0

    total = 0.0
    for t in range(T):
        d = (w1 * F[t] + w2 * S[t] + w3 * F[t] * S[t]
             + w4 * (F[t] * S[t + 1] + S[t] * F[t + 1]))
        total += d
    JDI = total / T

    # 累积曲线：JDI_cum(t) = (1/t)·Σ_{i=1}^{t} D_i'，交叉项在 i+1 > t 时取 0
    cum: list[float] = []
    for t in range(1, T + 1):
        s = 0.0
        for i in range(1, t + 1):
            fi, si = F_dev[i - 1], S_dev[i - 1]
            cross = 0.0
            if i + 1 <= t:  # 后继轮次在窗口内才计入跨轮污染项
                cross = w4 * (fi * S_dev[i] + si * F_dev[i])
            s += w1 * fi + w2 * si + w3 * fi * si + cross
        cum.append(s / t)
    return JDI, cum


def jdi_level(jdi: float, levels: list[float]) -> str:
    """JDI 等级着色：[0,0.2)稳定/[0.2,0.5)轻微/[0.5,0.8)明显/[0.8,1]严重。"""
    lo, mid, hi = levels
    if jdi < lo:
        return "稳定"
    if jdi < mid:
        return "轻微"
    if jdi < hi:
        return "明显"
    return "严重"
