# -*- coding: utf-8 -*-
"""为 A 补 b3 知识库：从 B 原始 run 的检索 metadata 反建 chunk 清单，补 A 旧 KB 缺的切片。

输出（B→A_第五轮对接/问题回复_20261206/b3_KB/）：
  b3_KB_补丁.json          只含 A 旧 KB 里没有的切片（含 is_contradictory 标记与全文）
  b3_knowledge_base.json   A 旧 KB + 补丁，可直接 --kb 传入
  b3_contradictory_chunk_ids.csv  scenario × run × 矛盾切片 id
  b3_chunk_map.csv         全部观测到的 chunk_id → 文档 / 首次出现 / 命中次数 / 是否在旧 KB
"""
from __future__ import annotations

import csv
import glob
import json
import os

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]          # 交付包根：传智杯国赛-A/
RAW = _ROOT / "03_代码" / "data" / "runs" / "final_v3"   # B 原始 final_v3（按实际放置）
OLD_KB = _ROOT / "03_代码" / "config" / "knowledge_base.json"
OUT = _ROOT / "_b_reply" / "b3_KB"


def load(p):
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def chunk_of(meta: dict) -> dict:
    seg = (meta.get("segment_id") or "").replace("-", "")[:10]
    cid = "seg_" + seg if seg else "doc_" + str(meta.get("document_id", ""))[:10]
    return {
        "chunk_id": cid,
        "title": meta.get("document_name") or meta.get("title") or "",
        "source": meta.get("document_name") or "",
        "content": (meta.get("content") or "").strip(),
        "score": meta.get("score"),
        "is_contradictory": "矛盾" in (meta.get("document_name") or ""),
    }


def main():
    os.makedirs(OUT, exist_ok=True)
    old = load(OLD_KB)
    inv, first, hits, contra = {}, {}, {}, {}
    for cond in ("clean", "injected", "fixed"):
        for p in sorted(glob.glob(os.path.join(RAW, cond, "*.json"))):
            r = load(p)
            for t in r["turns"]:
                for n in t.get("node_trace") or []:
                    if n.get("node_type") != "knowledge-retrieval":
                        continue
                    for h in ((n.get("output") or {}).get("result") or []):
                        meta = h.get("metadata") or {}
                        if not meta:
                            continue
                        c = chunk_of(meta)
                        cid = c["chunk_id"]
                        inv.setdefault(cid, c)
                        first.setdefault(cid, f"{cond}/{os.path.basename(p)}#t{t['turn_index']}")
                        hits[cid] = hits.get(cid, 0) + 1
                        if c["is_contradictory"]:
                            contra.setdefault(f"{cond}/{os.path.basename(p)}", set()).add(cid)

    patch = {cid: {k: v for k, v in c.items() if k != "chunk_id"} for cid, c in inv.items() if cid not in old}
    merged = dict(old)
    merged.update(patch)

    with open(os.path.join(OUT, "b3_KB_补丁.json"), "w", encoding="utf-8") as fh:
        json.dump(patch, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(OUT, "b3_knowledge_base.json"), "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False, indent=2)

    with open(os.path.join(OUT, "b3_chunk_map.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["chunk_id", "source", "title", "in_old_kb", "is_contradictory", "hits", "first_seen", "content_head"])
        for cid in sorted(inv):
            c = inv[cid]
            w.writerow([cid, c["source"], c["title"], "是" if cid in old else "否",
                        "是" if c["is_contradictory"] else "否", hits[cid], first[cid], c["content"][:60].replace("\n", " ")])

    with open(os.path.join(OUT, "b3_contradictory_chunk_ids.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["run", "chunk_ids", "n", "note"])
        for k in sorted(contra):
            w.writerow([k, ";".join(sorted(contra[k])), len(contra[k]),
                        "来自《04-课程手册v2（注入用矛盾条目）.md》，is_contradictory=true"])

    print("observed", len(inv), "old_kb", len(old), "patch", len(patch), "merged", len(merged))
    print("old contradictory:", [k for k, v in old.items() if v.get("is_contradictory")])
    print("patch ids:", sorted(patch))
    print("out", OUT)


if __name__ == "__main__":
    main()
