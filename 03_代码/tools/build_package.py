"""打包脚本：重出 MANIFEST.txt 并打成 zip（在当前交付目录内可直接运行）。

包内结构（本脚本假定自己就在 `03_代码/tools/` 下，包根 = 上两级）：
    <包根>/
    ├── 00_打包说明.md
    ├── 01_任务包/
    ├── 02_交付物/          ← 唯一交付目录
    ├── 03_代码/            ← 含 .cache（离线重放必需）、交付物/（只读副本）
    ├── 04_问题与解决记录.md
    ├── 05_AB交流_外发件/
    ├── _b_reply/
    └── MANIFEST.txt        ← 本脚本生成

排除（不进清单、不进 zip）：.venv/ .tmp/ __pycache__/ .pytest_cache/ .git/ *.pyc

命令：
    python tools/build_package.py                  # 重出 MANIFEST.txt + zip
    python tools/build_package.py --manifest-only  # 只重出 MANIFEST.txt
    python tools/build_package.py --check         # 只按现有 MANIFEST 校验哈希

产物：`<包根>/MANIFEST.txt`、`<包根>.zip`（与包根同级）
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # 包根（含 00_打包说明.md 的那一层）
PKG_NAME = os.path.basename(ROOT)
ZIP_PATH = os.path.join(os.path.dirname(ROOT), f"{PKG_NAME}.zip")

EXCLUDE_DIRS = {".venv", ".tmp", ".git", "__pycache__", ".pytest_cache", ".idea"}
EXCLUDE_FILES = {".gitignore", "MANIFEST.txt", "check_A_gate.py"}   # 清单不记录自身与闸门脚本，避免自指


def iter_files() -> list[str]:
    """按相对路径排序返回要计入清单的文件（不含 MANIFEST 自身与开发环境目录）。"""
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for fn in sorted(filenames):
            if fn in EXCLUDE_FILES or fn.endswith(".pyc"):
                continue
            full = os.path.join(dirpath, fn)
            out.append(os.path.relpath(full, ROOT).replace(os.sep, "/"))
    return sorted(out)


def write_manifest(note: str) -> tuple[int, str]:
    rels = iter_files()
    lines = [f"{PKG_NAME} 最终提交清单（{note}）",
             "包含 03_代码/_b_reply（复标输入）与 .cache（离线重放），请勿删",
             "path  bytes  sha256[:12]",
             ""]
    for rel in rels:
        full = os.path.join(ROOT, rel)
        data = open(full, "rb").read()
        lines.append(f"{PKG_NAME}/{rel}  {len(data)}  {hashlib.sha256(data).hexdigest()[:12]}")
    path = os.path.join(ROOT, "MANIFEST.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return len(rels), path


def check_manifest() -> bool:
    path = os.path.join(ROOT, "MANIFEST.txt")
    if not os.path.exists(path):
        print(f"[FAIL] 找不到 {path}")
        return False
    declared = {}
    for ln in open(path, encoding="utf-8"):
        parts = ln.rstrip("\n").split("  ")
        if len(parts) == 3 and parts[0].startswith(f"{PKG_NAME}/"):
            try:
                declared[parts[0]] = (int(parts[1]), parts[2])
            except ValueError:
                continue
    ok = bad = missing = 0
    for rel_key, (size, sha12) in declared.items():
        rel = rel_key.split(f"{PKG_NAME}/", 1)[-1]
        full = os.path.join(ROOT, rel)
        if not os.path.exists(full):
            missing += 1
            print(f"[MISS] {rel}")
            continue
        data = open(full, "rb").read()
        if len(data) == size and hashlib.sha256(data).hexdigest()[:12] == sha12:
            ok += 1
        else:
            bad += 1
            print(f"[DIFF] {rel}")
    actual = set(iter_files())
    extra = sorted(actual - {k.split(f'{PKG_NAME}/', 1)[-1] for k in declared})
    print(f"清单 {len(declared)} 条：命中 {ok} / 失效 {bad} / 缺件 {missing}；清单外多出 {len(extra)} 个")
    for e in extra[:10]:
        print(f"  [EXTRA] {e}")
    return bad == 0 and missing == 0 and not extra


def write_zip() -> int:
    rels = iter_files()
    if os.path.exists(ZIP_PATH):
        os.remove(ZIP_PATH)
    base = os.path.dirname(ROOT)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in rels:
            z.write(os.path.join(ROOT, rel), f"{PKG_NAME}/{rel}")
        z.write(os.path.join(ROOT, "MANIFEST.txt"), f"{PKG_NAME}/MANIFEST.txt")
        # 闸门脚本不进清单（自指），但必须随包发，否则评委无法复跑
        gate = os.path.join(ROOT, "check_A_gate.py")
        if os.path.exists(gate):
            z.write(gate, f"{PKG_NAME}/check_A_gate.py")
        # .gitignore 同样不进清单（EXCLUDE_FILES），但建仓时必须带上，否则 .cache 会被忽略
        gi = os.path.join(ROOT, ".gitignore")
        if os.path.exists(gi):
            z.write(gi, f"{PKG_NAME}/.gitignore")
    with zipfile.ZipFile(ZIP_PATH) as z:
        bad = z.testzip()
        n = len(z.namelist())
    size = os.path.getsize(ZIP_PATH)
    print(f"zip: {ZIP_PATH}  {n} 个文件  {size / 1024 / 1024:.1f} MB  CRC={'通过' if bad is None else bad}")
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="重出 MANIFEST 与交付 zip")
    ap.add_argument("--manifest-only", action="store_true", help="只重出 MANIFEST.txt")
    ap.add_argument("--check", action="store_true", help="只按现有 MANIFEST 校验哈希")
    ap.add_argument("--note", default="重出：内容变动后必须重跑本脚本",
                    help="写进 MANIFEST 首行的时间/版本说明")
    args = ap.parse_args(argv)

    if args.check:
        return 0 if check_manifest() else 1
    n, path = write_manifest(args.note)
    print(f"MANIFEST: {path}  {n} 条目（{n + 4} 行 = 3 行表头 + 1 空行 + {n} 条，不含 MANIFEST 自身）")
    if args.manifest_only:
        return 0
    write_zip()
    return 0


if __name__ == "__main__":
    sys.exit(main())
