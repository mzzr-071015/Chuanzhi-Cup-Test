"""
打包 A→B 交接包：把 B 需要从 A 这里拿到的东西压成 `A→B.zip`

与 `传智杯国赛-A.zip` 的区别：
  · 那个是**交给评委**的（成品 + 代码 + 说明）
  · 这个是**交给 B 的**（对接契约 + 模板 + 要 B 做的事）

包内结构：
    A→B/
    ├── 00_先看这个.md              导航：B 要做的三件事
    ├── 01_需要B提供给A的清单.md     8 类交付物 + 字段级要求 + 自查清单
    ├── 02_三个失效点与修复建议.md    AH-04：3 个缺陷的节点级改法
    ├── 03_接口契约_v1.3.md         字段 / node_trace / injected_fault / 槽位别名
    ├── 04_标注口径与judge对齐.md     AH-01：judge 版本 + 阈值 + 60 条标注规则
    ├── 05_四层归因规则速查.md       14 条规则一页纸
    └── 模板/                        run/scenario JSON 模板 + 标注表（B 填这份）

命令：python tools/build_handoff.py
产物：D:\\传智杯\\国赛\\A→B.zip
"""
from __future__ import annotations

import hashlib
import os
import shutil
import zipfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # …/国赛/枪
GUOSAI = os.path.dirname(_ROOT)                                      # …/国赛
SRC = os.path.join(GUOSAI, "交接_A到B")
PKG_NAME = "A→B"
STAGE = os.path.join(_ROOT, ".tmp", "pkg", PKG_NAME)
ZIP_PATH = os.path.join(GUOSAI, f"{PKG_NAME}.zip")

ORDER = [
    "00_先看这个.md",
    "01_需要B提供给A的清单.md",
    "02_三个失效点与修复建议.md",
    "03_接口契约_v1.3.md",
    "04_标注口径与judge对齐.md",
    "05_四层归因规则速查.md",
    "模板/run_clean_模板.json",
    "模板/run_injected_模板.json",
    "模板/scenario_模板.json",
    "06_真值库与配置/knowledge_base.json",
    "06_真值库与配置/config.yaml",
    "模板/标注表_待标.csv",
    "模板/标注_抽样说明.md",
]


def _kb(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def main() -> None:
    missing = [f for f in ORDER if not os.path.exists(os.path.join(SRC, f))]
    if missing:
        raise SystemExit(f"[ERROR] 交接目录缺文件：{missing}")

    if os.path.isdir(STAGE):
        shutil.rmtree(STAGE, ignore_errors=True)
    os.makedirs(STAGE, exist_ok=True)

    for rel in ORDER:
        dst = os.path.join(STAGE, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(SRC, rel), dst)

    if os.path.exists(ZIP_PATH):
        os.remove(ZIP_PATH)

    # 按 ORDER 顺序写入，解压后目录也按这个顺序排
    # MANIFEST：路径 + 字节数 + sha256 前 12 位（B 要求的 A-15）
    lines = [f"{PKG_NAME} 交接包清单", "=" * 60]
    for rel in ORDER:
        full = os.path.join(STAGE, rel)
        data = open(full, "rb").read()
        lines.append(f"{hashlib.sha256(data).hexdigest()[:12]}  {len(data):>8d}  {rel}")
    lines.append("=" * 60)
    lines.append(f"共 {len(ORDER)} 个条目；生成脚本 tools/build_handoff.py")
    with open(os.path.join(STAGE, "MANIFEST.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in ORDER + ["MANIFEST.txt"]:
            z.write(os.path.join(STAGE, rel), f"{PKG_NAME}/{rel.replace(os.sep, '/')}")

    with zipfile.ZipFile(ZIP_PATH) as z:
        bad = z.testzip()
        names = z.namelist()
    size = os.path.getsize(ZIP_PATH)
    with open(ZIP_PATH, "rb") as f:
        md5 = hashlib.md5(f.read()).hexdigest()

    print("=" * 62)
    print(f"交接包已生成：{ZIP_PATH}")
    print("=" * 62)
    print(f"  文件数   {len(names)}")
    print(f"  体积     {_kb(size)}")
    print(f"  CRC 校验 {'通过' if bad is None else '失败: ' + str(bad)}")
    print(f"  MD5      {md5}")
    print("  内容：")
    for n in names:
        rel = n.split("/", 1)[1]
        full = os.path.join(STAGE, rel)
        if os.path.exists(full):
            print(f"    {rel:<36s} {_kb(os.path.getsize(full))}")


if __name__ == "__main__":
    main()
