"""DPI 换算与窗口默认尺寸。

单独放在叶子模块里，避免 ``shell -> icons -> shell`` 这类循环依赖：
- ``shell`` / ``widgets`` / ``icons`` / ``launcher`` 都可以直接引用；
- 只依赖 Tk，不依赖任何界面模块。
"""
from __future__ import annotations

from tkinter import Misc


def dpi_factor(root: Misc) -> float:
    """把 Tk 的 ``scaling``（每磅像素数）换算成相对 96 DPI 的缩放倍率。"""
    try:
        scaling = float(root.tk.call("tk", "scaling"))
    except Exception:
        return 1.0
    return max(1.0, scaling / (96 / 72))


def scale(root: Misc, value: int) -> int:
    """按系统缩放把设计像素换算成实际像素。"""
    return int(round(value * dpi_factor(root)))


def apply_default_geometry(root: Misc, *, width: int = 1150, height: int = 900,
                           min_width: int = 1000, min_height: int = 700) -> None:
    """设置与 DPI 匹配的默认窗口尺寸，并保证不超出屏幕。"""
    s = dpi_factor(root)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w = min(int(width * s), sw - int(60 * s))
    h = min(int(height * s), sh - int(110 * s))
    root.geometry(f"{w}x{h}")          # type: ignore[attr-defined]
    root.minsize(min(int(min_width * s), w), min(int(min_height * s), h))  # type: ignore[attr-defined]
