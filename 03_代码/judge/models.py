"""
数据契约（对齐 A 角色文档 §2.4 / v1.0 §5.1 / interface_lock v1.2）
中间数据结构统一用 Pydantic 校验，保证下游 rule_engine / attribution / metrics 收到的字段形态稳定。

v1.2 变更（国赛 A-P1-1）：
  * 新增 NodeTrace：Dify 工作流节点的执行轨迹，是四层归因的唯一判定依据（不靠关键词）。
  * Chain.root_cause 从 2 类（knowledge/state）扩到 4 层
    （retrieval/memory/planning/tool），并保留旧的 2 类取值以兼容省赛结果。
  * 新增 LayerAttribution：单会话的四层失效分布，供归因报告与指标计算复用。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# 失效层枚举（v1.2）
# ---------------------------------------------------------------------------
# 新四层
LAYERS: tuple[str, ...] = ("retrieval", "memory", "planning", "tool")
# 旧两类（省赛遗留，仅用于回归比对，不再作为新数据的首选口径）
LEGACY_LAYERS: tuple[str, ...] = ("knowledge", "state")
ALL_LAYERS: tuple[str, ...] = LAYERS + LEGACY_LAYERS

LAYER_CN = {
    "retrieval": "检索层",
    "memory": "记忆层",
    "planning": "规划层",
    "tool": "工具层",
    "knowledge": "知识检索层（兼容旧版）",
    "state": "状态管理层（兼容旧版）",
    "none": "无失效层",
}

LayerName = Literal["retrieval", "memory", "planning", "tool", "knowledge", "state"]


class FactVerdict(BaseModel):
    """轨一原始输出：一条事实陈述的判定结果。"""
    claim: str
    verdict: Literal["support", "contradict", "unsupported", "skip"]
    confidence: float = Field(ge=0.0, le=1.0)


class StateSnapshot(BaseModel):
    """轨二状态快照三要素。"""
    slots: dict[str, str] = Field(default_factory=dict)
    intent: str = ""
    confirmed_entities: list[str] = Field(default_factory=list)

    @field_validator("slots", mode="before")
    @classmethod
    def _filter_none_slots(cls, v):
        """防御性兼容 B 日志：未采集到的槽位可能输出 null（接口锁定文档 §2 已约定省略键，
        但此处兜底过滤 None 值键，避免 Pydantic 校验崩溃并防止 null 污染 SRR 集合。
        若整个 slots 字段为 null（B 旧版 empty_state），归一为空字典。"""
        if v is None:
            return {}
        if isinstance(v, dict):
            return {k: val for k, val in v.items() if val is not None}
        return v


class NodeTrace(BaseModel):
    """
    工作流节点执行轨迹（v1.2 新增，接口锁定文档 §9）。

    一条 node_trace = 该轮 Dify 工作流中的一个节点执行记录，按执行顺序排列。
    四层归因只读这个结构，不读回复文本、不做关键词匹配。
    """
    node_id: str
    # start | knowledge-retrieval | variable-assigner | if-else | llm | tool | answer | code | iteration
    node_type: str
    name: str = ""
    # success | failed | empty | skipped
    status: str = "success"
    input: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: int = 0


class TurnEval(BaseModel):
    """单轮评测结果。"""
    conversation_id: str
    scenario_id: str
    turn_index: int
    facts: list[FactVerdict] = Field(default_factory=list)
    FAS: float = Field(ge=0.0, le=1.0)
    E: StateSnapshot = Field(default_factory=StateSnapshot)   # 实际提取快照
    G: StateSnapshot = Field(default_factory=StateSnapshot)   # 剧本基准状态
    SRR: float = Field(ge=0.0, le=1.0)
    F_dev: float = Field(ge=0.0, le=1.0)
    S_dev: float = Field(ge=0.0, le=1.0)
    judge_failed: bool = False               # 该轮裁判是否失效（解析失败重试后仍失败）
    judge_error_reason: str = ""             # 裁判失效原因（v1.2：单独统计用，不进正式指标）
    retrieval_missing: bool = False          # 该轮是否缺失 retrieval_records（归因降级）
    state_conflict: bool = False             # 被测声明的状态与裁判独立重建的结果不一致（疑似谎报）
    state_schema_mismatch: bool = False      # E/G 两侧槽位键完全不重合（疑似键名未映射，SRR 会假性归零）
    intent_missing: bool = False             # 该轮双方都没有 intent（Dify 侧未产出），不折算成错乱
    # ---- v1.2：四层归因的判定依据 ----
    node_trace: list[NodeTrace] = Field(default_factory=list)
    layer_anomalies: list[dict] = Field(default_factory=list)   # 由 report.attribution 回填
    root_layer: str = ""                     # 该轮首个异常节点所属层（"" = 无异常）


class Chain(BaseModel):
    """一条污染链路（有向），对齐 v1.0 §4.4；v1.2 增加 layer 字段。"""
    chain_id: str
    start_turn: int
    end_turn: int
    direction: Literal["fact->state", "state->fact", "bidirectional"]
    # v1.2 后新数据取四层之一；旧日志仍为 knowledge/state（字节级兼容）
    root_cause: LayerName
    layer: str = ""                          # 与 root_cause 同值，四层口径的显式字段
    evidence: list[str] = Field(default_factory=list)
    rule_id: str = ""                        # 命中的判定规则编号，便于复查（如 R-RET-01）
    node_id: str = ""                        # 首个异常节点 id


class LayerAttribution(BaseModel):
    """单会话的四层失效分布（A-2「每份对话给出层归属」）。"""
    conversation_id: str
    scenario_id: str
    primary_layer: str = "none"              # 主失效层；无链路时为 none
    counts: dict[str, int] = Field(default_factory=dict)          # 四层各自命中次数
    anomalies: list[dict] = Field(default_factory=list)           # 全部异常节点明细
    trace_available: bool = False            # 是否具备 node_trace（False → 只能用旧两类）


class EvalResult(BaseModel):
    """一个会话的链级评测结果。"""
    conversation_id: str
    scenario_id: str
    turns: list[TurnEval] = Field(default_factory=list)
    JDI: float = Field(ge=0.0, le=1.0)
    JDI_cum: list[float] = Field(default_factory=list)   # 累积漂移曲线（末位 = JDI）
    chains: list[Chain] = Field(default_factory=list)
    jdi_level: str = ""                                 # 稳定/轻微/明显/严重
    # ---- v1.2 ----
    layers: LayerAttribution | None = None
    judge_provider: str = ""                             # mock / deepseek / ...（禁止冒充真实模型）
    judge_model: str = ""
    data_provenance: str = ""                            # 运行记录来源（B_TARGET_RUN / SELFCHECK_FIXTURE）
    is_official: bool = False                            # 真裁判 且 真数据 才为 True


# ----------------------------------------------------------------------------
# 工具函数：槽位键名规范化 + 状态快照展开
# ----------------------------------------------------------------------------
def normalize_slots(slots: dict[str, str], aliases: dict[str, str] | None = None) -> dict[str, str]:
    """
    把各方助手的槽位键名映射到规范键（如 major→专业、grade→年级、goal→目标）。

    为什么必须做：SRR 是集合交集运算，键名不一致时交集恒为空集，
    一个记忆完全正常的外语键名助手会被判成「全程无记忆」——这是假阴性，不是真失效。
    映射是幂等的：规范键本身不在 aliases 里，映射后保持不变。
    """
    if not slots:
        return {}
    aliases = aliases or {}
    out: dict[str, str] = {}
    for k, v in slots.items():
        if v is None:
            continue
        out[aliases.get(k, k)] = v
    return out


def state_conflict_between(flow: "StateSnapshot", judge: "StateSnapshot",
                           intent_missing: bool = False) -> bool:
    """
    交叉校验：工作流声明的状态（flow）与裁判独立重建的状态（judge）是否矛盾。

    只比「两侧都声称拥有的维度」，不做全集合比对。原因：
      - Dify 的 session_vars 只有槽位，没有 confirmed_entities 这个概念；
        裁判却会从对话里读出实体。全集合比对时 flow 永远少一截，冲突率恒为 100%——
        这种诊断位一旦 100% 触发就等于失效（实测 447/447）。
      - intent 在 Dify 侧不可读（intent_missing），裁判补出来的 intent 不算矛盾。
    因此判定规则收敛为三条：
      ① flow 声明过的每个槽位，judge 必须有同名同值（缺值算矛盾）；
      ② 双方都有 intent 时才比 intent；
      ③ 只有 flow 自己报了实体，才比实体。
    judge 多出来的槽位不计矛盾——那属于「工作流没建这个变量」，是覆盖问题不是记错。
    """
    for k, v in (flow.slots or {}).items():
        if (judge.slots or {}).get(k) != v:
            return True
    if not intent_missing and flow.intent and judge.intent and flow.intent != judge.intent:
        return True
    if flow.confirmed_entities:
        if set(flow.confirmed_entities) != set(judge.confirmed_entities or []):
            return True
    return False


# ----------------------------------------------------------------------------
# 工具函数：把状态快照展开为扁平集合，供 compute_SRR 确定性比对
# ----------------------------------------------------------------------------
def flatten_state(s: StateSnapshot) -> set[str]:
    """
    将状态快照展开为扁平字符串集合：
      - 槽位键值对  -> "slot:<k>:<v>"
      - 意图        -> "intent:<intent>"
      - 已确认实体  -> "entity:<e>"
    与文档 §4.2 示例一致。
    """
    els: set[str] = set()
    for k, v in (s.slots or {}).items():
        if v is None:
            continue
        els.add(f"slot:{k}:{v}")
    if s.intent:
        els.add(f"intent:{s.intent}")
    for e in (s.confirmed_entities or []):
        els.add(f"entity:{e}")
    return els
