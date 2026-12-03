"""资源根解析：源码运行与 PyInstaller 冻结统一走这里。

历史问题：``_vendor`` / ``locales`` 曾靠各模块的 ``Path(__file__).parent``
定位，导致代码无法自由分层。现在只在这里回答两个问题：

- 程序目录在哪（数据目录/便携标记用）；
- 只读资源根在哪（``locales`` / ``_vendor`` 用）。
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否运行在 PyInstaller 冻结产物中。"""
    return bool(getattr(sys, "frozen", False))


def source_root() -> Path:
    """源码运行时的项目根目录（``tgp/`` 的上一级）。"""
    return Path(__file__).resolve().parents[1]


def program_dir() -> Path:
    """程序所在目录：源码=项目根；冻结=exe 所在目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return source_root()


def resource_root() -> Path:
    """只读资源根：源码=项目根；冻结=PyInstaller 资源目录。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", program_dir()))
    return source_root()


LOCALES_DIR = resource_root() / "locales"
VENDOR_DIR = resource_root() / "_vendor"
