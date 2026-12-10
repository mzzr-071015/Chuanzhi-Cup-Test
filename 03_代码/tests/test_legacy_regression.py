"""
省赛结果回归（验收任务书 §3.5：旧日志能跑出同结构报告，且 old two-class 结果不回归）

两级断言：
  1) 由旧 conv_*.json 重建 EvalResult 后重渲染，Markdown 与省赛快照**逐字节相同**；
  2) 用当前代码重跑 samples/ 那 4 套旧剧本，链路的 6 个核心字段
     (chain_id, start_turn, end_turn, direction, root_cause, evidence) 与快照完全一致。

只要第 2 条红了，就说明改四层归因时动了旧口径。

命令：pytest tests/test_legacy_regression.py -q
更新快照（仅在确认口径变化时）：python tests/test_legacy_regression.py --refresh
"""
from __future__ import annotations

import glob
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import pytest  # noqa: E402

from judge.models import EvalResult                      # noqa: E402
from report.attribution_report import render_report      # noqa: E402
from judge.llm_client import LLMClient                    # noqa: E402
from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations, load_logs, run_conversation)  # noqa: E402

GOLDEN = os.path.join(_ROOT, "tests", "golden")
LEGACY_OUT = os.path.join(GOLDEN, "legacy_out")
LEGACY_MD = os.path.join(GOLDEN, "attribution_report_legacy.md")

CORE = ("chain_id", "start_turn", "end_turn", "direction", "root_cause", "evidence")


def _load_old_results() -> list[EvalResult]:
    files = sorted(glob.glob(os.path.join(LEGACY_OUT, "conv_*.json")))
    assert files, "缺少省赛快照 tests/golden/legacy_out/"
    return [EvalResult(**json.load(open(p, encoding="utf-8"))) for p in files]


def test_report_byte_identical():
    md = render_report(_load_old_results())
    expected = open(LEGACY_MD, encoding="utf-8").read()
    assert md == expected, "旧日志的报告不再逐字节一致，检查 attribution_report.render_report"


def test_chains_core_fields_identical():
    cfg = load_config(os.path.join(_ROOT, "config", "config.yaml"))
    cfg["llm"] = dict(cfg["llm"])
    cfg["llm"]["provider"] = "mock"      # 省赛快照是 mock 裁判产出
    kb = load_kb(os.path.join(_ROOT, "config", "knowledge_base_legacy.json"))
    scn = load_scenarios(os.path.join(_ROOT, "samples", "scenarios_selfcheck"))
    exp = load_scenario_expectations(os.path.join(_ROOT, "samples", "scenarios_selfcheck"))
    llm = LLMClient(cfg["llm"])

    golden = {r.conversation_id: r for r in _load_old_results()}
    for conv in load_logs(os.path.join(_ROOT, "samples")):
        if conv.get("scenario_id") not in scn:
            continue          # 只跑省赛那 4 套旧剧本，忽略 samples/ 下的新自检子目录
        res = run_conversation(conv, scn, kb, llm, cfg, exp)
        g = golden.get(res.conversation_id)
        assert g is not None, f"快照缺少 {res.conversation_id}"
        now = [tuple(getattr(c, k) for k in CORE) for c in res.chains]
        old = [tuple(getattr(c, k) for k in CORE) for c in g.chains]
        assert now == old, f"{res.conversation_id} 链路回归：{now} != {old}"
        assert res.JDI == pytest.approx(g.JDI, abs=1e-9)


def test_no_trace_means_no_layer_section():
    """旧日志没有 node_trace，报告里不得出现「四层失效分布」小节。"""
    md = render_report(_load_old_results())
    assert "四层失效分布" not in md


# ---------------------------------------------------------------------------
def _refresh() -> None:  # pragma: no cover
    md = render_report(_load_old_results())
    open(LEGACY_MD, "w", encoding="utf-8").write(md)
    print(f"快照已更新：{LEGACY_MD}")


if __name__ == "__main__":  # pragma: no cover
    if "--refresh" in sys.argv:
        _refresh()
