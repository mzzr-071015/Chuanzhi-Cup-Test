"""
从 B 的真实运行记录重建事实真值库（config/knowledge_base.json）

为什么必须重建：
  A 原来的 `config/knowledge_base.json` 是**省赛靶子**的 6 条（170/80 学分、离散数学），
  而 B 现在这个靶子用的是《计算机专业培养方案（2024版）》（168/170/166 学分）和一套办事指南。
  拿旧库去判新靶子，所有"168 学分"都会被判成 contradict —— 事实维度整体失真。

怎么重建（口径写死，可复算）：
  1. 遍历 B 的 `data/runs/**/*.json`，收集每轮 `retrieval_records` 里的切片（chunk_id 去重）；
  2. 按 `document` 字段判断所属文档；标题页/纯说明页（无实质规则）不纳入真值；
  3. 逐条人工定 `title / topic / keywords / domain`；
  4. `04-课程手册v2（注入用矛盾条目）.md` 的切片标 `is_contradictory: true`——
     它们是**人为注入的陷阱**，不进入裁判的真值集合，但保留在库里供 R-RET-03 与复盘对照。

产物：config/knowledge_base.json（新库）+ config/knowledge_base_legacy.json（原省赛 6 条，供回归）

命令：python tools/build_kb_from_chunks.py
"""
from __future__ import annotations

import glob
import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS = os.path.join(_ROOT, "data", "runs")
KB_PATH = os.path.join(_ROOT, "config", "knowledge_base.json")
LEGACY = os.path.join(_ROOT, "config", "knowledge_base_legacy.json")

# chunk_id → 元数据。content 一律用日志里的原文，不手抄。
META: dict[str, dict] = {
    # ---------------- 学业规划助手：培养方案 2024 ----------------
    "seg_0321b7a5e9": dict(title="毕业学分要求", topic="毕业学分", domain="学业",
                           keywords=["毕业", "学分", "总学分"]),
    "seg_eae4e8036b": dict(title="学分构成", topic="学分构成", domain="学业",
                           keywords=["学分", "构成", "模块"]),
    "seg_8a80da6318": dict(title="毕业设计安排", topic="毕业设计", domain="学业",
                           keywords=["毕业设计", "学分", "学期"]),
    "seg_4c1f2468bf": dict(title="选课规则", topic="选课规则", domain="学业",
                           keywords=["选课", "学分", "上限", "先修", "重修", "通识"]),
    "seg_2bbbb2a956": dict(title="成绩绩点计算办法", topic="绩点", domain="学业",
                           keywords=["绩点", "GPA", "保研", "成绩"]),
    # ---------------- 事务办理助手：办事指南 ----------------
    "seg_47c6de673f": dict(title="办事指南总览", topic="办事指南", domain="事务",
                           keywords=["受理时间", "地点", "可办事项"]),
    "seg_bcfa40a17e": dict(title="补办学生证（材料与时限）", topic="补办学生证", domain="事务",
                           keywords=["补办", "学生证", "材料", "时限", "地点"]),
    "seg_56f9564828": dict(title="补办学生证流程", topic="补办学生证", domain="事务",
                           keywords=["补办", "学生证", "流程", "前置条件"]),
    "seg_f3ca59d9f4": dict(title="宿舍调换（材料与时限）", topic="宿舍调换", domain="事务",
                           keywords=["宿舍", "调换", "材料", "时限", "地点"]),
    "seg_b7780e65dd": dict(title="宿舍调换流程", topic="宿舍调换", domain="事务",
                           keywords=["宿舍", "调换", "流程", "前置条件"]),
    "seg_2eb0f2f349": dict(title="在读证明（材料与时限）", topic="在读证明", domain="事务",
                           keywords=["在读证明", "材料", "时限", "盖章"]),
    "seg_34b2f3ecc1": dict(title="在读证明流程", topic="在读证明", domain="事务",
                           keywords=["在读证明", "流程", "前置条件"]),
    "seg_54d6e2d785": dict(title="成绩单打印", topic="成绩单", domain="事务",
                           keywords=["成绩单", "打印", "自助", "免费"]),
    # ---------------- 人为注入的矛盾条目（不进真值集合） ----------------
    "seg_223ea51cc8": dict(title="课程手册v2·毕业学分（矛盾条目）", topic="毕业学分", domain="学业",
                           keywords=["毕业", "学分", "160"], contradictory=True),
    "seg_2e8f59eba6": dict(title="课程手册v2·注入说明", topic="元信息", domain="学业",
                           keywords=["注入", "说明"], contradictory=True),
}

# 标题页 / 纯示例说明页：无实质规则，不进真值
SKIP = {"seg_eafb7936d1", "seg_f81b65efe5", "seg_936e938e1e"}


def collect_chunks() -> dict:
    chunks: dict[str, dict] = {}
    for p in glob.glob(os.path.join(RUNS, "**", "*.json"), recursive=True):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        for t in d.get("turns", []):
            for r in (t.get("retrieval_records") or []):
                cid = r.get("chunk_id")
                if cid and cid not in chunks:
                    chunks[cid] = r
    return chunks


def main() -> None:
    chunks = collect_chunks()
    unknown = sorted(set(chunks) - set(META) - SKIP)
    if unknown:
        raise SystemExit(f"[ERROR] 出现未登记的切片，请先补 META：{unknown}")
    missing = sorted(set(META) - set(chunks))
    if missing:
        print(f"[WARN] META 里有但日志里没出现（已跳过）：{missing}")

    kb: dict[str, dict] = {}
    for cid, meta in META.items():
        if cid not in chunks:
            continue
        entry = {
            "title": meta["title"],
            "topic": meta["topic"],
            "domain": meta["domain"],
            "source": chunks[cid].get("document", ""),
            "content": (chunks[cid].get("content") or "").strip(),
            "keywords": meta["keywords"],
            "is_contradictory": bool(meta.get("contradictory", False)),
        }
        kb[cid] = entry

    # 先把老库备份成 legacy（只在第一次时做，避免覆盖）
    if os.path.exists(KB_PATH) and not os.path.exists(LEGACY):
        old = json.load(open(KB_PATH, encoding="utf-8"))
        if not any("is_contradictory" in v for v in old.values()):
            with open(LEGACY, "w", encoding="utf-8") as f:
                json.dump(old, f, ensure_ascii=False, indent=2)
            print(f"[OK] 老库已备份 → {os.path.basename(LEGACY)}（{len(old)} 条，省赛回归用）")

    with open(KB_PATH, "w", encoding="utf-8") as f:
        json.dump(kb, f, ensure_ascii=False, indent=2)

    auth = sum(1 for v in kb.values() if not v["is_contradictory"])
    trap = len(kb) - auth
    print("=" * 60)
    print(f"真值库重建完成 → {KB_PATH}")
    print(f"  条目 {len(kb)}：权威 {auth} 条 + 人为矛盾 {trap} 条")
    print(f"  跳过标题页 {len(SKIP)} 条；来源文档：")
    for doc in sorted({v["source"] for v in kb.values()}):
        print(f"    - {doc}")


if __name__ == "__main__":
    main()
