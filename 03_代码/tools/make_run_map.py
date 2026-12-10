"""生成 `05_AB交流_外发件/51份运行映射表.csv`：把 A 的 51 份运行记录对到 B 的原始运行记录。

为什么需要：A 包里的文件名（`scenario_memory_01_clean_r1.json`）是 A 契约改造后的产物，
B 的台账/原始记录用另一套命名（`scenario_memory_01__r1.json`）。两包一起打开时交集为 0，
评委无法对账。本表只做一件事：给出**一条能逐行核对的对位关系**。

对位依据（按可信度排序，两条都写进 CSV）：
  1. A 侧每份 run 的 `provenance_note.derived_from` —— A 改造时留下的原始文件名，最硬的证据；
  2. `app_version` 全等 —— 防止把「同名不同靶子版本」的两条记录硬凑成一条。

取不到工作流 id 时**不编**：`b_first_workflow_run_id` 留空，并在 `note` 里写明原因
（B 的运行记录只落了 `run_id`，Dify 后台的 workflow run id 需要 B 台账补）。

命令：
  python tools/make_run_map.py --b-runs <B包>/data/runs            # 用 B 原始运行记录对位（推荐）
  python tools/make_run_map.py --b <B包>/B_运行台账_51份.csv        # 用 B 台账 CSV 对位（列：file_name/condition/run_id）
  python tools/make_run_map.py --check                              # 只校验已生成的表
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.dirname(_ROOT)
COLUMNS = ["a_file", "a_run_id", "a_condition", "a_app_version",
           "b_file", "b_run_id", "b_first_workflow_run_id", "note"]
NO_WF = "B 运行记录只落 run_id，Dify 后台 workflow run id 需 B 台账补；未编造"


def _a_runs(runs_dir: str) -> list[dict]:
    """读 A 侧 51 份运行记录（只取对位需要的字段，不触发裁判）。"""
    out = []
    for p in sorted(glob.glob(os.path.join(runs_dir, "*", "*.json"))):
        d = json.load(open(p, encoding="utf-8"))
        note = d.get("provenance_note") or {}
        out.append({
            "a_file": os.path.basename(p),
            "a_run_id": d.get("run_id", ""),
            "a_condition": d.get("condition", ""),
            "a_app_version": d.get("app_version", ""),
            "derived_from": os.path.basename(note.get("derived_from", "") or ""),
        })
    return out


def _b_index_from_runs(b_runs: str) -> dict:
    """B 原始运行记录：{(file_name, app_version, condition): run_id}。

    B 的 3 份 fixed 记录 `config` 字段也写 `clean`（B 未单独登记 fixed 运行），
    因此另建一个只按 (file_name, app_version) 的索引兜底——版本号本身已能唯一确定靶子。
    """
    idx = {}
    for p in sorted(glob.glob(os.path.join(b_runs, "*", "*.json"))):
        d = json.load(open(p, encoding="utf-8"))
        cond = d.get("config") or os.path.basename(os.path.dirname(p))
        idx[(os.path.basename(p), d.get("app_version", ""), cond)] = d.get("run_id", "")
    return idx


def _b_index_by_version(b_runs: str) -> dict:
    """B 原始运行记录：{(file_name, app_version): (run_id, condition)}，忽略 config 标签。"""
    idx = {}
    for p in sorted(glob.glob(os.path.join(b_runs, "*", "*.json"))):
        d = json.load(open(p, encoding="utf-8"))
        cond = d.get("config") or os.path.basename(os.path.dirname(p))
        idx[(os.path.basename(p), d.get("app_version", ""))] = (d.get("run_id", ""), cond)
    return idx


def _b_index_from_ledger(path: str) -> dict:
    """B 台账 CSV：{(file_name, app_version, condition): (run_id, workflow_id, note)}。

    台账里 3 份 fixed 的 `condition` 写 `fixed(v3-copy)`（v4 起），靠 `a_side_file` 列可直接对到
    A 侧文件名、`a_side_note` 给出 B 的解释。旧版台账用 `duplicate_of` 标，两者都兼容。
    """
    idx = {}
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        fn = r.get("file_name") or r.get("文件名") or ""
        dup = (r.get("duplicate_of") or "").strip()
        cond = (r.get("condition") or "").strip()
        a_side = (r.get("a_side_file") or r.get("a_file_name") or "").strip()
        a_note = (r.get("a_side_note") or "").strip()
        if cond.startswith("fixed") or dup:
            cond = "fixed"
        idx[(fn, r.get("app_version", ""), cond)] = (
            r.get("run_id", ""), r.get("first_workflow_run_id") or r.get("workflow_run_id", ""),
            {"a_side": a_side, "note": a_note, "dup": dup})
    return idx


def build(a_runs: str, b_runs: str | None, b_ledger: str | None, out: str) -> list[dict]:
    rows = _a_runs(a_runs)
    by_ver = _b_index_by_version(b_runs) if b_runs else {}
    if b_ledger:
        idx = _b_index_from_ledger(b_ledger)
        def get(fn, ver, cond):
            hit = idx.get((fn, ver, cond))
            if hit:
                return hit[0], hit[1], hit[2]
            # 台账里同一 file_name 的 clean 行可能与 fixed 行同名，退一步按 (file, ver) 取任一行
            for (f2, v2, _c), v in idx.items():
                if f2 == fn and v2 == ver:
                    return v[0], v[1], v[2]
            return "", "", ""
    else:
        idx = _b_index_from_runs(b_runs)
        get = lambda fn, ver, cond: (idx.get((fn, ver, cond), ""), "", "")

    table = []
    for r in rows:
        b_file, b_run, b_wf, meta = "", "", "", {}
        note = ""
        if not r["derived_from"]:
            note = "A 侧 provenance_note.derived_from 缺失，无法对位"
        else:
            b_file = r["derived_from"]
            b_run, b_wf, meta = get(b_file, r["a_app_version"], r["a_condition"])
            if not b_run and (b_file, r["a_app_version"]) in by_ver:
                b_run, b_cond = by_ver[(b_file, r["a_app_version"])]
                note = (f"B 侧该记录的 config 标为 `{b_cond}`，与 A 侧 condition=`{r['a_condition']}` "
                        "标签不同；按 file_name + app_version 唯一匹配对位")
            if not b_run:
                # 同名但版本不同 → 记录事实，不硬凑
                alt = [k for k in idx if k[0] == b_file]
                if alt:
                    note = ("同名文件在 B 侧存在，但 app_version 不同（B: "
                            + "、".join(sorted({k[1] for k in alt})) + "），未对位")
                    b_file = ""
                else:
                    note = "B 侧未找到同名原始记录，未对位"
        if r["a_condition"] == "fixed":
            if isinstance(meta, dict) and meta.get("note"):
                extra = "B 台账：" + meta["note"]
                if meta.get("a_side") and meta["a_side"] != r["a_file"]:
                    extra += f"（B 台账 a_side_file={meta['a_side']}，与本行文件名不同，请核对）"
            elif isinstance(meta, dict) and meta.get("dup"):
                extra = (f"B 台账按 `duplicate_of={meta['dup']}` 标注：该 fixed 与 clean r1 是同一次执行"
                         "（文件 sha256 全等），不是独立 run")
            else:
                extra = ("A 侧 fixed 为 v3 期单缺陷修复运行（app_version=" + r["a_app_version"] + "）；"
                         "B 台账把 fixed 行标 duplicate_of→clean，本行按 B 原始记录的 app_version 对位，"
                         "不借用 clean 的 run_id")
            note = (note + "；" if note else "") + extra
        if not b_wf:
            note = (note + "；" if note else "") + NO_WF
        table.append({
            "a_file": r["a_file"], "a_run_id": r["a_run_id"], "a_condition": r["a_condition"],
            "a_app_version": r["a_app_version"], "b_file": b_file, "b_run_id": b_run,
            "b_first_workflow_run_id": b_wf, "note": note,
        })
    table.sort(key=lambda x: (x["a_condition"], x["a_file"]))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(table)
    return table


def check(path: str) -> bool:
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    mapped = sum(1 for x in rows if x["b_run_id"])
    explained = sum(1 for x in rows if not x["b_run_id"] and x["note"])
    print(f"rows {len(rows)} / mapped {mapped} / 未对位但有 note {explained}")
    ok = len(rows) == 51 and mapped + explained == 51 and mapped >= 48
    print("PASS" if ok else "FAIL")
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="A↔B 51 份运行映射表")
    ap.add_argument("--a", default="data/runs", help="A 侧运行记录目录")
    ap.add_argument("--b-runs", default=None, help="B 原始运行记录目录（含 clean/injected/fixed）")
    ap.add_argument("--b", default=None, help="B 台账 CSV（file_name/condition/run_id）")
    ap.add_argument("--out", default=os.path.join(PKG, "05_AB交流_外发件", "51份运行映射表.csv"))
    ap.add_argument("--check", action="store_true", help="只校验已生成的表")
    args = ap.parse_args(argv)

    if args.check:
        return 0 if check(args.out) else 1
    if not args.b_runs and not args.b:
        print("需要 --b-runs（B 原始运行记录目录）或 --b（B 台账 CSV）之一")
        return 2
    table = build(args.a, args.b_runs, args.b, args.out)
    print(f"写出 {len(table)} 行 → {args.out}")
    return 0 if check(args.out) else 1


if __name__ == "__main__":
    sys.exit(main())
