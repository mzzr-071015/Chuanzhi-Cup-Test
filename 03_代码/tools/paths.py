"""
交付物目录解析（兼容"开发时目录"与"ZIP 包内目录"两种布局）

开发时：
    D:\\传智杯\\国赛\\枪\\tools\\paths.py        ← _ROOT = …\\国赛\\枪
    D:\\传智杯\\国赛\\01_项目包_A_评测内核与证据链\\交付物

ZIP 包内：
    传智杯国赛-A\\03_代码\\tools\\paths.py        ← _ROOT = …\\03_代码
    传智杯国赛-A\\02_交付物

因此不能写死 `../01_项目包…/交付物`，按优先级探测，全部不存在才报错（并列出试过的路径）。
也可用环境变量 WB_DELIV 直接指定。
"""
from __future__ import annotations

import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PARENT = os.path.dirname(_ROOT)

CANDIDATES = [
    os.environ.get("WB_DELIV", ""),
    os.path.join(_PARENT, "01_项目包_A_评测内核与证据链", "交付物"),   # 开发布局
    os.path.join(_PARENT, "02_交付物"),                              # ZIP 包布局
    os.path.join(_PARENT, "交付物"),                                 # 平铺布局
]


def deliv_dir() -> str:
    """返回存在的交付物目录绝对路径；一个都没有则抛错并打印试过的路径。"""
    tried = []
    for p in CANDIDATES:
        if not p:
            continue
        if os.path.isdir(p):
            return os.path.abspath(p)
        tried.append(p)
    raise FileNotFoundError(
        "找不到交付物目录。已尝试：\n  " + "\n  ".join(tried) +
        "\n可用环境变量 WB_DELIV=<交付物目录> 显式指定。"
    )


if __name__ == "__main__":  # pragma: no cover
    print(deliv_dir())
