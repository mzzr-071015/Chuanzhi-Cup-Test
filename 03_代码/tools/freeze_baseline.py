"""冻结当前批次的基线快照，供 B 改靶子后做前后对比。

背景：B 问「改完靶子重跑 91 份会不会让你手上的对比基线失效」。答案是会——
如果不在改之前把当前批次钉死，之后就无法证明"改前是什么样"。

做法：把 data/runs 下全部运行记录的 sha256 与当前三指标一起写进
data/meta/baseline_freeze.json。B 改完后，只要比对文件哈希就能确认
"对照组没被顺手动过"，再用同一套指标口径出"改后"的数。
"""
import hashlib
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS = os.path.join(ROOT, "data", "runs")
OUT = os.path.join(ROOT, "data", "meta", "baseline_freeze.json")


def sha12(p: str) -> str:
    return hashlib.sha256(open(p, "rb").read()).hexdigest()[:12]


def main() -> None:
    files = {}
    for dirpath, _dirs, names in os.walk(RUNS):
        for fn in sorted(names):
            if not fn.endswith(".json"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            files[rel] = {"sha256_12": sha12(full), "bytes": os.path.getsize(full)}

    metrics = {}
    mdir = os.path.join(ROOT, "output", "metrics")
    for name in ("detection_rate.json", "false_positive.json", "attribution_accuracy.json"):
        p = os.path.join(mdir, name)
        if os.path.exists(p):
            d = json.load(open(p, encoding="utf-8"))
            metrics[name.replace(".json", "")] = d.get("overall")

    payload = {
        "_purpose": ("B 改靶子前的对照基线。改后重跑时：① 用 sha256 确认本目录未被改动；"
                     "② 用同一套 metrics 口径出改后的数；③ 前后对比只比同一 scenario 的同一轮次"),
        "_frozen_at": "2026-12-05T20:05:00+08:00",
        "_scope": "data/runs（主批 clean 24 + injected 24 + fixed 3）",
        "n_files": len(files),
        "metrics_at_freeze": metrics,
        "files": files,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"冻结 {len(files)} 份运行记录 → {OUT}")
    for k, v in metrics.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
