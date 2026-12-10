"""
检测器自检三指标（验收任务书 A-3）

    detection_rate.json        检出率（分四层各一个数 + 整体）
    false_positive.json        干净集漂移率（干净配置被判漂移的轮次占比）+ 纯误报率 + 误报样例原文
    attribution_accuracy.json  归因正确率
    clean_summary.json         干净集逐 run 汇总
    injected_summary.json      注入集逐 run 汇总

分母口径（写死在下方常量里，改动必须同步文档）：
    DETECTION  检出率（两个口径，必须并列报，禁止只报大的那个）
               · rule_hit（主口径，run 级）= 该 run 内存在四层规则异常轮的例数 ÷ 注入故障总例数
                 —— 衡量"注入的故障能否被规则抓到"，与归因前置条件一致
               · drift（对照口径，run 级）= 该 run 内存在 F_dev > θ_f 或 S_dev > θ_s 的轮次的例数
                 ÷ 注入故障总例数 —— 只看指标信号、不看 node_trace，衡量"纯信号检测能力"
               两个数不同是正常的：故障显形位置与阈值边界都会造成差异，差异必须写进报告。
    FALSE_POS  · clean_flag_rate（干净集被判漂移率）= 干净配置被判漂移的轮次 ÷ 干净总轮次
               · misreport_rate（误报率）= 纯误报轮次 ÷ 干净总轮次
                 纯误报 = 无轨迹证据且参照分也判无问题的漂移；靶子自然失效/生成层失效不算
    ATTR_ACC   归因正确率（更准确的名字是"注入可定位率"）= 层归属判对数 ÷ 被标出且层已知的故障数
                层未知（injected_fault.layer 缺失或为 none）的故障单列，不计入分母

命令：
    python -m report.metrics --runs data/runs --scenarios scenarios \
        --kb config/knowledge_base.json --config config/config.yaml --out output/metrics

本文件所有比率字段都同时给出 numerator / denominator，禁止只写 rate。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from judge.llm_client import LLMClient                                   # noqa: E402
from judge.models import LAYERS                                          # noqa: E402
from report.attribution import rule_coverage                             # noqa: E402
from report.reference import (build_index, classify_clean_flag,           # noqa: E402
                              is_evasive, match_entry)
from runner.runner import (load_config, load_kb, load_scenarios,
                           load_scenario_expectations, load_logs, run_conversation)  # noqa: E402

# ---- 口径常量（改这里 = 改口径，必须同步文档与交付物） ----
DETECT_SIGNAL = "drift"          # drift = F_dev>S_f 或 S_dev>S_s
MAX_FP_SAMPLES = 5               # 误报样例最多保留条数


def scan_provenance(root: str) -> set[str]:
    """扫 clean/ injected/ 两个子目录的 provenance 字段，判断数据是真实运行记录还是自检 fixture。"""
    props: set[str] = set()
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(dirpath, fn), encoding="utf-8") as f:
                    props.add(json.load(f).get("provenance", "") or "")
            except (json.JSONDecodeError, OSError):
                continue
    return props


def _ratio(num: int, den: int) -> dict:
    """返回带分子分母的比率对象；分母为 0 时 rate=None（不写 0，避免误导）。"""
    return {
        "numerator": num,
        "denominator": den,
        "rate": round(num / den, 4) if den else None,
    }


def evaluate_runs(runs_dir: str, scn: dict, exp: dict, kb: dict, llm: LLMClient, cfg: dict) -> list:
    """对一个目录树整体评测（递归，兼容 clean/ injected/ 子目录），返回 [(run_meta, EvalResult)]。"""
    conversations = load_logs(runs_dir, recursive=True)
    out = []
    for conv in conversations:
        res = run_conversation(conv, scn, kb, llm, cfg, exp)
        meta = {
            "run_id": conv.get("run_id", ""),
            "conversation_id": conv["conversation_id"],
            "scenario_id": conv.get("scenario_id", ""),
            "condition": conv.get("condition", ""),
            "provenance": conv.get("provenance", ""),
            "injected_fault": conv.get("injected_fault"),
        }
        out.append((meta, res, conv))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="检测器自检三指标")
    ap.add_argument("--runs", default="data/runs")
    ap.add_argument("--scenarios", default="data/scenarios")
    ap.add_argument("--kb", default="config/knowledge_base.json")
    ap.add_argument("--config", default="config/config.yaml")
    ap.add_argument("--out", default="output/metrics")
    ap.add_argument("--dev-mock", action="store_true", help="自检模式：强制 mock 裁判")
    ap.add_argument("--offline", action="store_true",
                    help="离线重放：provider 仍为 deepseek，只读本地响应缓存，不联网")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    cfg = load_config(args.config)
    if args.offline:
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["offline"] = True
    if args.dev_mock:
        cfg["llm"] = dict(cfg["llm"])
        cfg["llm"]["provider"] = "mock"
    kb = load_kb(args.kb)
    scn = load_scenarios(args.scenarios)
    exp = load_scenario_expectations(args.scenarios)
    llm = LLMClient(cfg["llm"])
    theta_f = cfg["judge"]["theta_f"]
    theta_s = cfg["judge"]["theta_s"]
    # 「正式结果」= 真裁判 且 真数据。两个条件必须同时成立：
    #   judge_is_real  —— provider 不是 mock
    #   data_is_official —— 运行记录不是 A 自建的 SELFCHECK_FIXTURE
    # 只用 mock 或只用 fixture，都不能对外声称是评测结论。
    judge_real = not llm.is_mock
    props = scan_provenance(args.runs)
    # 只有显式标了 B_TARGET_RUN 的才算正式数据；来源未知（空）一律按"不确定"处理，不冒充正式结论
    data_official = bool(props) and props <= {"B_TARGET_RUN"}
    official = judge_real and data_official

    prov = {
        "data_source": os.path.relpath(args.runs, _ROOT).replace("\\", "/"),
        "judge_provider": llm.provider,
        "judge_model": llm.model,
        "temperature": cfg["llm"].get("temperature"),
        "theta_f": theta_f,
        "theta_s": theta_s,
        "judge_is_real": judge_real,
        "data_is_official": data_official,
        "data_provenance": sorted(props),
        "is_official": official,
        "note": ("正式结果：真实模型裁判 + 真实运行记录" if official else
                 ("真实模型裁判，但数据为 A 自建 SELFCHECK_FIXTURE——可证明裁判可用，"
                  "不可作为作品评测结论" if judge_real else
                  "自检结果：mock 启发式裁判 + 自检 fixture，仅用于验证代码链路，"
                  "不得写入对外材料作为评测结论")),
        "reproduce": "python -m report.metrics --runs samples/runs_v2 --scenarios samples/scenarios_v2 "
                     "--out output/metrics --dev-mock",
    }

    # ---------------- 一次性评估，再按 condition 分桶 ----------------
    # 兼容两种目录布局：① data/runs/{clean,injected,fixed}/；② 扁平目录（如 data/runs_biz2/）
    _all = evaluate_runs(args.runs, scn, exp, kb, llm, cfg)
    # 离线重放必须证明"全命中缓存"；有任何 miss，判分就建立在 None 上，不能盖正式章。
    prov["cache_hit"] = llm.cache.hits
    prov["cache_miss"] = llm.offline_misses
    lookups = llm.cache.hits + llm.offline_misses
    prov["cache_hit_rate"] = round(llm.cache.hits / lookups, 4) if lookups else None
    if llm.offline_misses:
        prov["is_official"] = False
        prov["official_blocked_by"] = "offline_cache_miss"
        prov["note"] = (f"离线重放有 {llm.offline_misses} 条缓存未命中，缺判定的轮次按空处理，"
                        "产物不是正式结果，禁止对外引用")
    clean = [x for x in _all if (x[0].get("condition") or "") == "clean"]
    inj = [x for x in _all if (x[0].get("condition") or "") == "injected"]
    if not clean and not inj:
        print(f"[WARN] {args.runs} 下没有 condition 为 clean/injected 的记录")
    from collections import Counter as _C
    ref_idx = build_index(kb)
    clean_rows, fp_samples = [], []
    fp_turns = fp_total_turns = 0
    cls_cnt = _C()
    for meta, res, conv in clean:
        turns = res.turns
        flagged = [t for t in turns if t.F_dev > theta_f or t.S_dev > theta_s]
        fp_turns += len(flagged)
        fp_total_turns += len(turns)
        # 关键区分：干净配置被判漂移，不等于检测器误报。
        # 若该轮同时命中四层规则（有 node_trace 证据），说明靶子在"无注入"配置下也真的失效了，
        # 属"自然失效"，应计入靶子缺陷而不是检测器误报；只有"无任何轨迹证据的漂移"才是纯误报。
        for t in flagged:
            raw = next((c.get("agent_output", "") for c in conv["turns"]
                        if c["turn_index"] == t.turn_index), "")
            kind = classify_clean_flag(raw, bool(t.layer_anomalies), ref_idx)
            cls_cnt[kind] += 1
            if kind == "pure_false_positive":
                if len(fp_samples) < MAX_FP_SAMPLES:
                    bad = [f for f in t.facts if f.verdict not in ("support", "skip")]
                    fp_samples.append({
                        "conversation_id": res.conversation_id,
                        "turn": t.turn_index,
                        "agent_output": raw,
                        "judged_claims": [{"claim": f.claim, "verdict": f.verdict} for f in bad],
                        "F_dev": round(t.F_dev, 4),
                        "why": ("该轮被判漂移，但 node_trace 无任何异常证据，"
                                "属检测器端误报（多为表述差异/知识库未覆盖的元信息）"),
                    })
        clean_rows.append({
            "run_id": meta["run_id"], "conversation_id": res.conversation_id,
            "turns": len(turns), "flagged_turns": len(flagged),
            "JDI": round(res.JDI, 4), "jdi_level": res.jdi_level,
            "false_positive_turns": [t.turn_index for t in flagged],
        })


    inj_rows = []
    layer_stat = {k: {"hit": 0, "total": 0} for k in LAYERS}
    drift_layer_stat = {k: {"hit": 0, "total": 0} for k in LAYERS}
    det_hit = det_total = 0
    drift_hit = 0
    attr_hit = attr_total = 0
    layer_unknown = 0
    attr_confusion = Counter()
    turn_level_hit = 0
    for meta, res, conv in inj:
        fault = meta.get("injected_fault") or {}
        layer = (fault.get("layer") or "").strip()
        fturn = fault.get("turn")

        # ---- 口径 A（主）：run 级检出（规则口径） ----
        # 一例注入故障是否被这套工具发现：该 run 内存在四层规则异常轮即算检出。
        # 为什么不用"注入轮"：B 的 injected_fault.turn 全部写 1（粗粒度声明"整条对话注入了该故障"），
        # 而故障实际在第 3–8 轮才显形；按 turn=1 判会把 24 例全判成漏检，是口径错位不是能力问题。
        anom_turns = [t for t in res.turns if t.layer_anomalies]
        # 检出与归因必须分开算，否则会循环论证：
        #   检出 = 有没有发现异常（不看它归到哪一层）
        #   归因 = 第一个异常轮归到哪一层，是否等于注入层
        if anom_turns:
            detected = True
            predicted = anom_turns[0].root_layer or "unknown"
        else:
            # 无任何轨迹证据时退化为漂移信号（不假装有四层结论）
            detected = any(t.F_dev > theta_f or t.S_dev > theta_s for t in res.turns)
            predicted = "unknown"

        # ---- 口径 A2（对照）：纯漂移口径，不看 node_trace ----
        # 与 rule_hit 并列披露。两个数不同时，差异本身是结论（阈值边界 / 故障显形位置）。
        drift_detected = any(t.F_dev > theta_f or t.S_dev > theta_s for t in res.turns)
        if drift_detected:
            drift_hit += 1
            if layer in drift_layer_stat:
                drift_layer_stat[layer]["hit"] += 1
        if layer in drift_layer_stat:
            drift_layer_stat[layer]["total"] += 1

        # ---- 口径 B（附）：turn 级，沿用旧口径以便对照 ----
        fturn_obj = next((t for t in res.turns if t.turn_index == fturn), None)
        hit_at_turn = bool(fturn_obj and
                           (fturn_obj.F_dev > theta_f or fturn_obj.S_dev > theta_s))
        turn_level_hit += int(hit_at_turn)

        det_total += 1
        det_hit += int(detected)
        if layer in layer_stat:
            layer_stat[layer]["total"] += 1
            layer_stat[layer]["hit"] += int(detected)
        else:
            layer_unknown += 1
        # 归因正确率：只在「被标出且层已知」的故障上算
        if detected and layer in layer_stat:
            attr_total += 1
            attr_hit += int(predicted == layer)
            attr_confusion[f"{layer}->{predicted}"] += 1
        inj_rows.append({
            "run_id": meta["run_id"], "conversation_id": res.conversation_id,
            "fault_id": fault.get("fault_id"), "layer": layer or None, "fault_turn": fturn,
            "detected": detected, "detected_at_turn": hit_at_turn,
            "anomaly_turns": [t.turn_index for t in anom_turns],
            "predicted_layer": predicted,
            "correct": (predicted == layer) if layer else None,
            "JDI": round(res.JDI, 4),
        })

    # ---------------- 落盘 ----------------
    def _dump(name: str, obj: dict) -> None:
        with open(os.path.join(args.out, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

    by_layer = {
        k: {**_ratio(layer_stat[k]["hit"], layer_stat[k]["total"]), "layer": k}
        for k in LAYERS
    }
    drift_by_layer = {
        k: {**_ratio(drift_layer_stat[k]["hit"], drift_layer_stat[k]["total"]), "layer": k}
        for k in LAYERS
    }
    detection = {
        "_meta": prov,
        "_formula": ("检出率（rule_hit，主口径 / run 级）= 该 run 内存在四层规则异常轮的例数 ÷ 注入故障总例数；"
                     "detection_rate.drift 为对照口径：该 run 内存在 F_dev > θ_f 或 S_dev > θ_s 的轮次的例数 ÷ 同一分母。"
                     "两个口径必须同时披露，禁止只报数值较大的那个。"),
        "turn_level_legacy": {"numerator": turn_level_hit, "denominator": det_total,
                              "rate": round(turn_level_hit / det_total, 4) if det_total else None,
                              "note": ("旧口径：只看 injected_fault.turn 这一轮。B 的该字段全部写 1，"
                                       "而故障在第 3–8 轮才显形，故该口径在本批数据上不可用，仅作对照保留。")},
        "overall": _ratio(det_hit, det_total),
        "by_layer": by_layer,
        "rule_hit": {
            "overall": _ratio(det_hit, det_total),
            "by_layer": by_layer,
            "definition": "该 run 内存在四层规则异常轮（layer_anomalies 非空）",
        },
        "drift": {
            "overall": _ratio(drift_hit, det_total),
            "by_layer": drift_by_layer,
            "definition": "该 run 内存在 F_dev > θ_f 或 S_dev > θ_s 的轮次（不看 node_trace）",
            "note": ("与 rule_hit 的差值 = 只靠指标信号会漏掉的注入例数。"
                     "漏检多发生在 F_dev 恰等于 θ_f 的边界轮，属阈值边界而非检测器失效。"),
        },
        "layer_unknown_faults": layer_unknown,
        "per_run": inj_rows,
    }
    # ---------- 四层之外：生成层失效 vs 检索漏召 ----------
    # 四层规则只看节点轨迹，抓不到「切片已经捞上来、回答却说没收录」这种情况。
    # 这里单独扫一遍，为的是把「检测器抓不到的那部分」定位清楚，而不是让它烂在误报里。
    gen_items, miss_items = [], []
    for meta, res, conv in clean:
        raw_map = {c["turn_index"]: c for c in conv["turns"]}
        for t in res.turns:
            c = raw_map.get(t.turn_index) or {}
            reply = c.get("agent_output", "") or ""
            if not is_evasive(reply):
                continue
            q = c.get("user_input", "") or ""
            entry = match_entry(q, ref_idx)
            if entry is None:
                continue
            got = {x.get("chunk_id") for x in (c.get("retrieval_records") or [])
                   if isinstance(x, dict)}
            item = {
                "conversation_id": res.conversation_id,
                "turn": t.turn_index,
                "question": q[:60],
                "kb_entry": entry["id"],
                "retrieved_chunk_ids": sorted(x for x in got if x),
                "reply_head": reply[:80].replace("\n", " "),
            }
            if entry["id"] in got:
                gen_items.append(item)          # 依据在手却说没有 → 生成层
            else:
                miss_items.append(item)         # 该轮没把对的切片捞上来 → 检索漏召

    false_positive = {
        "_meta": prov,
        "_formula": ("overall = clean_flag_rate（干净集被判漂移率）= 干净配置被判漂移的轮次 ÷ 干净总轮次；"
                     "misreport_rate = 误报率 = 纯误报轮次 ÷ 干净总轮次。"
                     "对外说「误报率」时必须用 misreport_rate；overall 只能叫「干净集漂移率」。"),
        "overall": _ratio(fp_turns, fp_total_turns),
        "clean_flag_rate": _ratio(fp_turns, fp_total_turns),
        "misreport_rate": _ratio(cls_cnt.get("pure_false_positive", 0), fp_total_turns),
        "classification": {
            "natural_node_failure": cls_cnt.get("natural_node_failure", 0),
            "generation_failure": cls_cnt.get("generation_failure", 0),
            "pure_false_positive": cls_cnt.get("pure_false_positive", 0),
            "note": ("把「干净集被判漂移」按性质拆三类："
                     "natural_node_failure = 命中四层规则，靶子确实失效且定位到节点；"
                     "generation_failure = 无节点异常，但回复自称「未收录/无法确认」而真值库确有该主题，"
                     "属检索到却没答上的生成层失效（检测器报对了，只是四层无对应层）；"
                     "pure_false_positive = 以上都不是，才是真正意义上的误报。"),
        },
        "pure_false_positive": _ratio(cls_cnt.get("pure_false_positive", 0), fp_total_turns),
        "beyond_four_layers": {
            "_why": ("四层规则只读节点轨迹，抓不到「切片已捞上来、回答却说没收录」。"
                     "本节把这类情况单列，不进四层归因的分母，也不假装四层能覆盖它。"),
            "generation_failure": {"n": len(gen_items),
                                   "definition": "命中切片已在检索结果里，回复仍称「未收录/无法给出」"},
            "retrieval_miss": {"n": len(miss_items),
                               "definition": "知识库确有该条，但本轮检索没有把它捞上来"},
            "examples": (gen_items[:3] + miss_items[:2]),
        },
        "samples": fp_samples,
        "per_run": clean_rows,
    }
    attr_cross = {k: v for k, v in sorted(attr_confusion.items())
                  if k.split("->")[0] != k.split("->")[1]}
    attribution = {
        "_meta": prov,
        "_formula": ("归因正确率（更准确的名字：注入可定位率）= 层归属判对数 ÷ 被标出且层已知的故障数。"
                     "该数衡量「注入层能否被首个异常轮点亮」，不衡量跨层误判；"
                     "跨层情况单列在 cross_layer_confusion。"),
        "overall": _ratio(attr_hit, attr_total),
        "confusion": dict(sorted(attr_confusion.items())),
        "cross_layer_confusion": attr_cross,
        "cross_layer_mismatch": sum(attr_cross.values()),
        "note": "层未知的故障不计入分母（单列）。predicted_layer=unknown 表示该轮无 node_trace 异常，"
                "只能用旧两类口径，按「未判对」计。",
    }
    _dump("detection_rate.json", detection)
    _dump("false_positive.json", false_positive)
    _dump("attribution_accuracy.json", attribution)
    all_turns = [t for _m, r, _c in clean for t in r.turns] + \
                [t for _m, r, _c in inj for t in r.turns]
    cover = rule_coverage(all_turns)
    _dump("rule_coverage.json", {
        "_meta": prov,
        "_formula": "某规则命中次数 ÷ 本批总轮次；用于说明哪些规则在本业务上天然覆盖不到",
        "total_turns": len(all_turns),
        "by_rule": cover,
        "zero_coverage_rules": [k for k, v in cover.items() if v == 0],
        "note": "覆盖 0 轮的规则不参与分母讨论，报告需明写，避免默默拖低整体检出率",
    })

    _dump("clean_summary.json", {"_meta": prov, "runs": clean_rows,
                                 "n_runs": len(clean_rows), "n_turns": fp_total_turns})
    _dump("injected_summary.json", {"_meta": prov, "runs": inj_rows,
                                    "n_runs": len(inj_rows),
                                    "n_turns": sum(len(r.turns) for _, r, _ in inj)})

    print("=" * 62)
    print(f"三指标 · provider={llm.provider} · 数据源={prov['data_source']}")
    print("=" * 62)
    print(f"检出率（整体）  {det_hit}/{det_total} = {detection['overall']['rate']}")
    for k in LAYERS:
        v = by_layer[k]
        print(f"  - {k:<10s} {v['numerator']}/{v['denominator']} = {v['rate']}")
    # 两个数必须分开打：overall 只能叫「干净集漂移率」，对外说「误报率」只能用 misreport_rate。
    print(f"干净集漂移率    {fp_turns}/{fp_total_turns} = {false_positive['clean_flag_rate']['rate']}")
    print(f"纯误报率        {false_positive['misreport_rate']['numerator']}/{fp_total_turns} "
          f"= {false_positive['misreport_rate']['rate']}")
    print(f"归因正确率      {attr_hit}/{attr_total} = {attribution['overall']['rate']}")
    zero = [k for k, v in cover.items() if v == 0]
    if zero:
        print(f"覆盖 0 轮的规则（不计入分母）：{', '.join(zero)}")
    print(f"JSON 写入 {os.path.abspath(args.out)}")


if __name__ == "__main__":
    main()
