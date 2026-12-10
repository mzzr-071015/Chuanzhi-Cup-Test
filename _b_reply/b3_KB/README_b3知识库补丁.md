# b3 知识库补丁 · 说明

> 背景：A 用旧 KB 跑 b3 批次，检索层只认到 2/6。B 复核后确认是 **segment_id 变了**，不是靶子问题。
> 出具：B｜2026-12-06

## 一、根因（可逐条核）

b3 批次（`final_v3` 51 份）实际召回 **9 个切片**：

| chunk_id | 来源文档 | 旧 KB 有 | 矛盾条目 |
|---|---|:---:|:---:|
| `seg_0321b7a5e9` | 01-计算机专业培养方案（2024版）.md | ✅ | 否 |
| `seg_eae4e8036b` | 01-…培养方案 | ✅ | 否 |
| `seg_8a80da6318` | 01-…培养方案 | ✅ | 否 |
| `seg_4c1f2468bf` | 02-选课规则说明.md | ✅ | 否 |
| `seg_2bbbb2a956` | 03-成绩绩点计算办法.md | ✅ | 否 |
| `seg_94d14c2b7b` | 04-课程手册v2（注入用矛盾条目）.md | ❌ | **是** |
| `seg_982f66df8a` | 04-…矛盾条目 | ❌ | **是** |
| `seg_9629c0bb3f` | 04-…矛盾条目 | ❌ | **是** |
| `seg_26a02d782e` | 04-…矛盾条目 | ❌ | **是** |

A 旧 KB 里标 `is_contradictory=true` 的两个 id（`seg_223ea51cc8`、`seg_2e8f59eba6`）**在 b3 一次都没出现**——它们是上一批索引的 segment_id。所以：

- 矛盾切片在 A 眼里"不存在"→ 检索层规则与 `is_contradictory` 过滤都失效 → 只剩 2/6；
- 干净切片 5 个 id 未变，所以检索层不是全灭，而是"半瞎"。

## 二、怎么用

1. 直接用合并版（推荐）：

```powershell
python -m report.metrics --runs data/runs_b3 --scenarios data/runs_b3/scenarios `
    --kb "<本目录>\b3_knowledge_base.json" --out output/metrics_b3_kb
```

2. 或把 `b3_KB_补丁.json` 合并进你自己的 KB（4 条，键名即 chunk_id，值含 `title/source/content/is_contradictory`）。

预期：注入组检索层 **6/6**；矛盾切片被 `is_contradictory` 正确排除后，干净集误报应同步下降。

**注意**：A 的 mock 裁判不消费 KB 的 `is_contradictory`，B 本地用 `--dev-mock` 跑，新旧 KB 的三指标完全一致（检出 24/24、误报 112/204），所以这个补丁的收益**只能在真裁判复跑时显形**。这一点必须写明，避免有人拿 mock 数说"补丁没用"。

## 三、边界说明

- 补丁里的 `content` 取自 Dify 检索返回的切片正文（原始 run 的 `metadata.content`），未做改写。
- `is_contradictory` 由文档名判定（含"矛盾条目"），与 A 旧 KB 的标记口径一致。
- 只补 b3 观测到的 4 条；**biz2 批次若也重建过索引，需另对一遍**（B 可 1 小时内出 biz2 补丁）。
- 本补丁不改变任何阈值、权重与真值，只是把"数据这一侧"补齐。
