"""
Streamlit 交互界面（对齐 A 文档 §7 / Checklist §3「Streamlit 封装」）
上传剧本/知识库/日志 → 运行 → 展示 FAS/SRR 曲线、JDI 累积曲线、污染链路有向图、归因摘要，支持导出报告。
运行：pip install streamlit && streamlit run app.py
"""
from __future__ import annotations

import json
import os
import tempfile

import yaml

import streamlit as st

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in __import__("sys").path:
    __import__("sys").path.insert(0, _ROOT)

from judge.llm_client import LLMClient                                   # noqa: E402
from judge.rule_engine import compute_FAS, compute_SRR, compute_JDI, jdi_level  # noqa: E402
from judge.fact_judge import judge_facts                                 # noqa: E402
from judge.state_judge import extract_snapshot                           # noqa: E402
from judge.models import EvalResult, TurnEval, StateSnapshot, FactVerdict  # noqa: E402
from report.attribution import detect_drift_events, build_edges, build_graph_and_rootcause  # noqa: E402
from report import visualize, attribution_report                         # noqa: E402


def _coerce_state(d):
    return StateSnapshot(slots=d.get("slots", {}) or {},
                         intent=d.get("intent", "") or "",
                         confirmed_entities=d.get("confirmed_entities", []) or [])


def run_pipeline(scenarios: dict, kb: dict, cfg: dict, conversations: list[dict]) -> list[EvalResult]:
    llm = LLMClient(cfg["llm"])
    j = cfg["judge"]
    results = []
    for conv in conversations:
        sid = conv.get("scenario_id", "")
        gt = scenarios.get(sid, {})
        if sid not in scenarios:
            raise ValueError(f"日志 scenario_id={sid} 未在剧本中找到 G_t，请先与 C 对齐剧本。")
        history = []
        turns = []
        for turn in conv["turns"]:
            history.append({"turn_index": turn["turn_index"],
                            "user_input": turn.get("user_input", ""),
                            "agent_output": turn.get("agent_output", ""),
                            "state_snapshot": turn.get("state_snapshot", {})})
            facts, ff = judge_facts(turn.get("agent_output", ""), kb, history, llm)
            fas = 0.0 if ff else compute_FAS(facts)
            E, sf = extract_snapshot(history, llm)
            g_raw = gt.get(turn["turn_index"])
            if g_raw is None:
                raise ValueError(
                    f"日志 scenario_id={sid} turn={turn['turn_index']} 缺少 G_t，请先与 C 对齐剧本。"
                )
            G = _coerce_state(g_raw)
            srr = compute_SRR(E, G)
            turns.append(TurnEval(conversation_id=conv["conversation_id"], scenario_id=sid,
                                  turn_index=turn["turn_index"], facts=facts, FAS=fas, E=E, G=G,
                                  SRR=srr, F_dev=1 - fas, S_dev=1 - srr,
                                  judge_failed=(ff or sf),
                                  retrieval_missing=(turn.get("retrieval_records") is None)))
        JDI, cum = compute_JDI(turns, j["weights"])
        events = detect_drift_events(turns, j["theta_f"], j["theta_s"])
        edges = build_edges(turns, events, j["theta_f"], j["theta_s"])
        chains = build_graph_and_rootcause(turns, edges, events, j["theta_f"], j["theta_s"])
        results.append(EvalResult(conversation_id=conv["conversation_id"], scenario_id=sid,
                                  turns=turns, JDI=JDI, JDI_cum=cum, chains=chains,
                                  jdi_level=jdi_level(JDI, j["jdi_levels"])))
    return results


def main():
    st.set_page_config(page_title="事实-状态联合漂移评测", layout="wide")
    st.title("🎯 双轨裁判 · 事实-状态联合漂移评测")
    st.caption("A 角色评测流水线 · 上传剧本/知识库/日志即可运行")

    col1, col2 = st.columns(2)
    with col1:
        kb_file = st.file_uploader("标准知识库 knowledge_base.json", type="json")
        cfg_file = st.file_uploader("配置 config.yaml", type=["yaml", "yml"])
    with col2:
        scn_file = st.file_uploader("剧本 scenarios/*.json（可多个）", type="json", accept_multiple_files=True)
        log_file = st.file_uploader("靶子日志 logs/*.json（可多个）", type="json", accept_multiple_files=True)

    if st.button("▶ 运行评测", type="primary"):
        if not (kb_file and log_file):
            st.warning("至少需要知识库与日志。")
            return
        kb = json.load(kb_file)
        cfg = yaml.safe_load(cfg_file.read().decode()) if cfg_file else yaml.safe_load(
            open(os.path.join(_ROOT, "config", "config.yaml"), encoding="utf-8").read())
        scenarios = {}
        for f in (scn_file or []):
            d = json.load(f)
            scenarios[d.get("scenario_id", "s")] = {t["turn_index"]: t.get("ground_truth_state")
                                                     for t in d.get("turns", [])}
        conversations = []
        for f in log_file:
            conversations.append(json.load(f))

        with st.spinner("双轨裁判运行中…"):
            results = run_pipeline(scenarios, kb, cfg, conversations)

        st.subheader("会话级结果")
        for r in results:
            st.markdown(f"**{r.conversation_id}** · JDI=`{r.JDI:.4f}` · 等级：**{r.jdi_level}** · 链路数={len(r.chains)}")
            tmp = tempfile.mkdtemp()
            visualize.plot_turn_metrics(r, tmp)
            visualize.plot_pollution_graph(r, tmp)
            st.image(os.path.join(tmp, f"{r.conversation_id}_metrics.png"))
            st.image(os.path.join(tmp, f"{r.conversation_id}_pollution.png"))
            if r.chains:
                for ch in r.chains:
                    st.write(f"↳ {ch.chain_id}（{ch.direction}）根因："
                             f"{'知识检索层缺陷' if ch.root_cause=='knowledge' else '状态管理层缺陷'}，"
                             f"起{ch.start_turn}→终{ch.end_turn}")
        md = attribution_report.render_report(results)
        st.download_button("⬇ 下载 Markdown 归因报告", md, "attribution_report.md", "text/markdown")


if __name__ == "__main__":
    main()
