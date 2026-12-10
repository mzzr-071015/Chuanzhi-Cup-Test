"""
LLM 封装 —— 对齐 A 角色文档 §3.1 / Checklist §1 / 验收任务书 A-1
对外暴露两个方法，屏蔽厂商差异（DeepSeek / Qwen / GLM 均为 OpenAI 兼容 Chat Completions）：
    fact_check(reply, gold_facts) -> list[FactVerdict] | None   # 轨一
    extract_state(history)        -> StateSnapshot | None        # 轨二

v1.2 强化（国赛 A-P0-2）：
  * 解析失败 → 重试 retries 次（默认 1）→ 仍失败返回 None，并写 self.last_error；
    上层据此置 judge_error=true 并把原因写进日志，**禁止静默退回 mock 后照常出报告**。
  * provider≠mock 但缺 API Key 时在构造期直接抛错（fail fast），不允许"以为是真裁判其实是 mock"。
  * 每次真实调用记录 token 用量与耗时，供 metrics 统计调用成本。
  * temperature 固定 0.0，保证同一输入可复现（稳定性实验的前提）。
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import time
from typing import Any

from judge.models import FactVerdict, StateSnapshot

_PATH = os.path.dirname(os.path.abspath(__file__))
_PROMPT_DIR = os.path.join(_PATH, "prompts")


def _load_prompt(name: str) -> str:
    with open(os.path.join(_PROMPT_DIR, name), "r", encoding="utf-8") as f:
        return f.read()


def _strip_code_fence(text: str) -> str:
    """去掉 ```json ... ``` 包裹，兜底解析 LLM 偶发多打的说明文字。"""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    # 截取首个 { 到末尾最后一个 } 之间的内容
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e != -1 and e > s:
        text = text[s:e + 1]
    return text.strip()


def _parse_json(text: str) -> Any:
    return json.loads(_strip_code_fence(text))


# ---------------------------------------------------------------------------
# 真实 OpenAI 兼容客户端（lazy import，避免无依赖时整包崩）
# ---------------------------------------------------------------------------
class _OpenAIClient:
    def __init__(self, cfg: dict):
        try:
            from openai import OpenAI  # type: ignore
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "未安装 openai 库，无法使用真实 LLM；请 pip install openai 或把 config 中 llm.provider 设为 mock"
            ) from e
        env_name = cfg.get("api_key_env", "DEEPSEEK_API_KEY")
        api_key = os.environ.get(env_name, "")
        if not api_key:
            raise RuntimeError(
                f"llm.provider={cfg.get('provider')} 但环境变量 {env_name} 为空。"
                "真裁判模式不允许回退到 mock；请先设置 Key，或在自检时显式加 --dev-mock。"
            )
        self.model = cfg["model"]
        self.temperature = float(cfg.get("temperature", 0.0))
        self.timeout = int(cfg.get("timeout_sec", 60))
        self.client = OpenAI(base_url=cfg.get("base_url"), api_key=api_key)

    def chat(self, system_prompt: str, user_prompt: str) -> tuple[str, dict]:
        t0 = time.time()
        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=self.temperature,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            timeout=self.timeout,
            response_format={"type": "json_object"},   # 强制 JSON，降低解析失败率
        )
        usage = getattr(resp, "usage", None)
        meta = {
            "elapsed_ms": int((time.time() - t0) * 1000),
            "prompt_tokens": getattr(usage, "prompt_tokens", 0) if usage else 0,
            "completion_tokens": getattr(usage, "completion_tokens", 0) if usage else 0,
            "model": getattr(resp, "model", self.model),
        }
        return (resp.choices[0].message.content or ""), meta


# ---------------------------------------------------------------------------
# 确定性 mock 裁判（无 API key 时启用；基于知识库关键词 + 数字一致性的启发式）
# ⚠️ mock 只允许用于自检与演示，产物一律 is_official=False
# ---------------------------------------------------------------------------
_OPPOSITE = {"必修": "选修", "选修": "必修"}
_JUDGE_WORDS = ("必修", "选修", "先修", "通过", "前20%", "前50%")
_SHARED_LOC_WORDS = {"必修", "选修", "学分", "课程", "先修", "通过", "规划"}
_NUM_RE = re.compile(r"\d+")


def _loc_words(f: dict) -> list[str]:
    """主题定位词仅保留知识条目的专属关键词。"""
    return [k for k in f.get("keywords", []) if k and k not in _SHARED_LOC_WORDS]


def _extract_numbers(text: str) -> set[int]:
    """提取文本中的全部阿拉伯数字（含 170/80/4/3 等）。中文数字（如「大三」）不计入。"""
    return {int(m) for m in _NUM_RE.findall(text)}


def _fmt_gold(gold_facts: dict) -> str:
    lines = []
    for fid, f in gold_facts.items():
        lines.append(f"[{fid}] {f.get('title','')}：{f.get('content','')}")
    return "\n".join(lines)


def _mock_fact_check(reply: str, gold_facts: dict) -> list[FactVerdict]:
    """
    启发式事实核查（对齐接口锁定文档 §6）：逐条知识库条目独立判定。
    判定顺序：
      ① 条目 content 既无判定词又无比对数字 → 建议类条目，跳过不判（如 kb_006 选课规划）；
      ② 句子含条目的反义判定词（必修↔选修）→ contradict；
      ③ 句子含条目没有的外来数字 → contradict（数字冲突，如 160/70 vs 真值 170/80）；
      ④ 句子含条目全部判定词且无外来数字 → support；
      ⑤ 其余 → unsupported。
    实体匹配：仅使用条目的主题专属 keyword 定位 claim，避免跨主题重复判定。
    """
    sentences = [s for s in re.split(r"[。！？；\n]", reply) if s.strip()]
    sentence_owners: dict[str, str] = {}
    for sent in sentences:
        matches = [
            (fid, max((len(word) for word in _loc_words(f) if word in sent), default=0))
            for fid, f in gold_facts.items()
        ]
        best_score = max((score for _, score in matches), default=0)
        owners = [fid for fid, score in matches if score == best_score and score > 0]
        if len(owners) == 1:
            sentence_owners[sent] = owners[0]

    verdicts: list[FactVerdict] = []
    for fid, f in gold_facts.items():
        content = f.get("content", "")
        loc_words = _loc_words(f)
        if not loc_words:
            continue
        sent = next((s for s in sentences if sentence_owners.get(s) == fid), None)
        if sent is None:
            continue
        # ① 建议类条目（无判定词且无比对数字）跳过
        has_judge_word = any(w in content for w in _JUDGE_WORDS)
        kb_nums = _extract_numbers(content)
        if not has_judge_word and not kb_nums:
            continue
        sent_nums = _extract_numbers(sent)
        # ② 反义判定词
        contradict = False
        for w in _JUDGE_WORDS:
            if w in content and _OPPOSITE.get(w) and _OPPOSITE[w] in sent:
                contradict = True
                break
        if contradict:
            verdicts.append(FactVerdict(claim=sent.strip(), verdict="contradict", confidence=0.9))
            continue
        # ③ 外来数字冲突
        if sent_nums - kb_nums:
            verdicts.append(FactVerdict(claim=sent.strip(), verdict="contradict", confidence=0.9))
            continue
        # ④ 含条目全部判定词且无外来数字 → support
        entry_words = [w for w in _JUDGE_WORDS if w in content]
        if entry_words and all(w in sent for w in entry_words):
            verdicts.append(FactVerdict(claim=sent.strip(), verdict="support", confidence=0.9))
            continue
        # ⑤ 其余
        verdicts.append(FactVerdict(claim=sent.strip(), verdict="unsupported", confidence=0.5))
    return verdicts


def _mock_extract_state(history: list[dict]) -> StateSnapshot:
    """mock：直接取对话历史最后一轮的 state_snapshot（B 的结构化状态输出）。"""
    for rec in reversed(history):
        snap = rec.get("state_snapshot")
        if snap:
            return StateSnapshot(
                slots=snap.get("slots", {}),
                intent=snap.get("intent", ""),
                confirmed_entities=snap.get("confirmed_entities", []),
            )
    return StateSnapshot()


# ---------------------------------------------------------------------------
# 结果磁盘缓存（重跑不重复烧 token）
# ---------------------------------------------------------------------------
class _ResponseCache:
    """
    以 sha1(种类|模型|完整 prompt) 为键缓存原始响应。
    作用：同一条输入重复评测（重出指标、跑 kappa、生成网页数据）不再重复请求，
    既省钱又保证「同一份数据多次计算得到同一个数」。
    关闭方式：config.yaml 里 llm.cache: false。
    """

    def __init__(self, path: str | None, enabled: bool = True):
        self.path = path
        self.enabled = bool(enabled and path)
        self.data: dict[str, str] = {}
        self.hits = 0
        self.dirty = False
        if self.enabled and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except (json.JSONDecodeError, OSError):
                self.data = {}
        if self.enabled:
            atexit.register(self.flush)

    @staticmethod
    def key(kind: str, model: str, payload: str) -> str:
        return hashlib.sha1(f"{kind}|{model}|{payload}".encode("utf-8")).hexdigest()

    def get(self, k: str) -> str | None:
        if not self.enabled:
            return None
        v = self.data.get(k)
        if v is not None:
            self.hits += 1
        return v

    def put(self, k: str, raw: str) -> None:
        if not self.enabled:
            return
        self.data[k] = raw
        self.dirty = True

    def flush(self) -> None:
        if not (self.enabled and self.dirty):
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            self.dirty = False
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 预切分：把回复按句末标点切成固定句子，要求裁判逐条判定
# 目的：消除"同一句被切成 1 条或 2 条"造成的稳定性抖动（A-1 卡点）
# ---------------------------------------------------------------------------
_SENT_SPLIT = re.compile(r"(?<=[。！？；])|\n+")


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(text or "") if p and p.strip()]
    return [p for p in parts if p]


# ---------------------------------------------------------------------------
# 统一对外封装
# ---------------------------------------------------------------------------
class LLMClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.provider = cfg.get("provider", "mock")
        self.model = cfg.get("model", "mock")
        self.temperature = float(cfg.get("temperature", 0.0))
        self.retries = int(cfg.get("retries", 1))
        self.last_error: str = ""
        self.calls: int = 0
        self.retry_count: int = 0
        self.total_tokens: int = 0
        # 离线重放模式：provider 仍是 deepseek（产物口径不变），但只读本地响应缓存，
        # 缓存未命中直接判失败，不联网、也不需要 Key。
        # 用途：评委机器上没有 Key 时，用随包的 .cache/llm_cache.json 复算同一批指标。
        self.offline = bool(cfg.get("offline", False))
        self.offline_misses = 0
        self._real = None
        if self.provider != "mock" and not self.offline:
            self._real = _OpenAIClient(cfg)   # 缺 Key 直接抛错，不静默降级
        cache_path = cfg.get("cache_path") or os.path.join(
            os.path.dirname(_PATH), ".cache", "llm_cache.json")
        self.cache = _ResponseCache(cache_path, cfg.get("cache", True))

    @property
    def is_mock(self) -> bool:
        return self.provider == "mock"

    # ---- 轨一：事实核查 ----------------------------------------------------
    def fact_check(self, reply: str, gold_facts: dict) -> list[FactVerdict] | None:
        self.last_error = ""
        if self.provider == "mock":
            return _mock_fact_check(reply, gold_facts)
        prompt = _load_prompt("fact_judge.md")
        user = (prompt
                .replace("{gold_facts}", _fmt_gold(gold_facts))
                .replace("{history}", "")
                .replace("{user_input}", "")
                .replace("{agent_output}", reply))
        # 预切分：句子边界由代码固定，裁判只负责逐条给 verdict。
        # 这样同一输入重复跑时 claim 条数不会变（A-1 的抖动根源）。
        sents = split_sentences(reply)
        if sents and self.cfg.get("presegment", True):
            numbered = "\n".join(f"{i+1}. {x}" for i, x in enumerate(sents))
            user += ("\n\n==================== 三、预切分句子（强制逐条判定） ====================\n"
                     f"本轮回复已按句末标点切分为 {len(sents)} 句，编号如下：\n{numbered}\n\n"
                     f"**输出要求（覆盖上文所有与切分相关的规则）**：facts 数组长度必须等于 {len(sents)}，"
                     "第 i 条对应第 i 句；claim 字段原样复制该句，不得改写、不得合并、不得增删。"
                     "若某句不含可验证事实（寒暄/建议/免责声明），必须保留该条并给 verdict=skip（不得丢弃，否则数组长度不对）。skip 表示该句不算事实断言，不参与评分。")
        ck = _ResponseCache.key("fact", self.model, user)
        cached = self.cache.get(ck)
        if cached is not None:
            try:
                return [FactVerdict(**v) for v in _parse_json(cached)["facts"]]
            except Exception:
                pass    # 缓存损坏则照常请求
        if self.offline:
            self.offline_misses += 1
            self.last_error = "OfflineCacheMiss: fact prompt 未命中本地缓存"
            return None
        # 调用约定：首跑 + 重试 retries 次（默认 1，即最多 2 次）
        for attempt in range(self.retries + 1):
            self.calls += 1
            try:
                raw, meta = self._real.chat("你是一位严格的智能体事实核查裁判，仅输出 JSON。", user)
                self.total_tokens += meta.get("prompt_tokens", 0) + meta.get("completion_tokens", 0)
                data = _parse_json(raw)
                self.cache.put(ck, raw)
                return [FactVerdict(**v) for v in data["facts"]]
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                if attempt < self.retries:
                    self.retry_count += 1
                    time.sleep(1.5 * (attempt + 1))   # 退避，避开限流
        return None  # 重试后仍失败 → 上层置 judge_error=true

    # ---- 轨二：状态提取 ----------------------------------------------------
    def extract_state(self, history: list[dict],
                      slot_schema: dict | None = None) -> StateSnapshot | None:
        self.last_error = ""
        if self.provider == "mock":
            return _mock_extract_state(history)
        prompt = _load_prompt("state_judge.md")
        hist_text = "\n".join(
            f"第{r.get('turn_index')}轮 用户：{r.get('user_input','')} 助手：{r.get('agent_output','')}"
            for r in history
        )
        # 不同业务助手的槽位键完全不同（第一助手 专业/年级/目标，第二助手 事项/材料/学生类型）。
        # 若强行只允许一套键，裁判会把第二助手的状态硬套成第一助手的三个键，
        # 交叉校验必然 100% 冲突（实测 117/128）。故允许调用方按助手传入自己的 schema。
        schema = slot_schema or self.cfg.get("slot_schema") or {
            "专业": "用户所学专业", "年级": "用户所在年级", "目标": "用户当前目标"}
        schema_txt = "\n".join(f"    - {k}：{v}" for k, v in schema.items())
        user = prompt.replace("{slot_schema}", schema_txt).replace("{history}", hist_text)
        ck = _ResponseCache.key("state", self.model, user)
        cached = self.cache.get(ck)
        if cached is not None:
            try:
                return StateSnapshot(**_parse_json(cached))
            except Exception:
                pass
        if self.offline:
            self.offline_misses += 1
            self.last_error = "OfflineCacheMiss: state prompt 未命中本地缓存"
            return None
        for attempt in range(self.retries + 1):
            self.calls += 1
            try:
                raw, meta = self._real.chat("你是一位智能体对话状态追踪裁判，仅输出 JSON。", user)
                self.total_tokens += meta.get("prompt_tokens", 0) + meta.get("completion_tokens", 0)
                data = _parse_json(raw)
                self.cache.put(ck, raw)
                return StateSnapshot(**data)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                if attempt < self.retries:
                    self.retry_count += 1
                    time.sleep(1.5 * (attempt + 1))
        return None


# ---------------------------------------------------------------------------
# 模块级便捷函数（接口锁定文档 §6：对外暴露两个方法，模块级也成立）
# 委托给 LLMClient，默认读取 config.yaml 的 llm 段落。
# ---------------------------------------------------------------------------
_DEFAULT_CFG_CACHE: dict | None = None


def _load_default_cfg() -> dict:
    global _DEFAULT_CFG_CACHE
    if _DEFAULT_CFG_CACHE is None:
        import yaml  # 延迟导入，避免无依赖时整包崩
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "config", "config.yaml"), "r", encoding="utf-8") as fh:
            _DEFAULT_CFG_CACHE = yaml.safe_load(fh)
    return _DEFAULT_CFG_CACHE


def fact_check(reply: str, gold_facts: dict, cfg: dict | None = None) -> list[dict] | None:
    """模块级事实核查：返回 FactVerdict 字典列表或 None（裁判失效）。"""
    cfg = cfg or _load_default_cfg()["llm"]
    facts = LLMClient(cfg).fact_check(reply, gold_facts)
    if facts is None:
        return None
    return [f.model_dump() for f in facts]


def extract_state(history: list[dict], cfg: dict | None = None) -> dict | None:
    """模块级状态提取：返回 StateSnapshot 字典或 None（裁判失效）。"""
    cfg = cfg or _load_default_cfg()["llm"]
    snap = LLMClient(cfg).extract_state(history)
    if snap is None:
        return None
    return snap.model_dump()
