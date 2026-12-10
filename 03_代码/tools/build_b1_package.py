"""打 B-1 标注开工包：只给 B 要的两份文件 + 一页说明 + MANIFEST。

B 的原话：「你只把第 1、2 件的文件给我，我就能把 B-1 收口」。
第 1 件 = knowledge_base.json（判对错的唯一依据）
第 2 件 = 填好 gt_state 的标注表_待标.csv（只填 B_label）
因此包里不放别的东西，避免 B 再问一遍"哪个文件是哪个"。

产物：D:/传智杯/国赛/AB交流/A→B_B1标注包.zip
"""
import hashlib
import os
import shutil
import zipfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUOSAI = os.path.abspath(os.path.join(_ROOT, ".."))
SRC_DIR = os.path.join(GUOSAI, "交接_A到B", "07_B1标注包")
DELIV = os.path.join(GUOSAI, "01_项目包_A_评测内核与证据链", "交付物")
ZIP_PATH = os.path.join(GUOSAI, "AB交流", "A→B_B1标注包.zip")
PKG = "A→B_B1标注包"

FILES = [
    ("knowledge_base.json", os.path.join(_ROOT, "config", "knowledge_base.json")),
    ("标注表_待标.csv", os.path.join(DELIV, "标注表_待标.csv")),
]


def main() -> None:
    os.makedirs(os.path.dirname(ZIP_PATH), exist_ok=True)
    os.makedirs(SRC_DIR, exist_ok=True)

    # 源文件归拢（README 已在 SRC_DIR，由人维护）
    for name, src in FILES:
        dst = os.path.join(SRC_DIR, name)
        shutil.copy2(src, dst)
        print(f"  归拢 {name:<22s} {os.path.getsize(dst):>7d} B")

    order = ["00_README.md"] + [n for n, _ in FILES]
    lines = [f"{PKG} 清单", "=" * 66]
    for rel in order:
        full = os.path.join(SRC_DIR, rel)
        data = open(full, "rb").read()
        lines.append(f"{hashlib.sha256(data).hexdigest()[:12]}  {len(data):>8d}  {rel}")
    lines += ["=" * 66, f"共 {len(order)} 个文件；生成脚本 tools/build_b1_package.py"]
    manifest = os.path.join(SRC_DIR, "MANIFEST.txt")
    with open(manifest, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in order + ["MANIFEST.txt"]:
            z.write(os.path.join(SRC_DIR, rel), f"{PKG}/{rel}")

    size = os.path.getsize(ZIP_PATH)
    print(f"\n{os.path.basename(ZIP_PATH)}  {size / 1024:.1f} KB")
    with zipfile.ZipFile(ZIP_PATH) as z:
        bad = z.testzip()
        print(f"  CRC {'通过' if bad is None else '失败: ' + str(bad)}｜条目 {len(z.namelist())}")
    print(f"  MD5 {hashlib.md5(open(ZIP_PATH, 'rb').read()).hexdigest()}")


if __name__ == "__main__":
    main()
