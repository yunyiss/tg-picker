"""DPI 换算与窗口默认尺寸。

单独放在叶子模块里，避免 ``shell -> icons -> shell`` 这类循环依赖：
- ``shell`` / ``widgets`` / ``icons`` / ``launcher`` 都可以直接引用；
- 只依赖 Tk，不依赖任何界面模块。
"""
from __future__ import annotations

import tkinter.font as tkfont
from tkinter import Misc
from typing import Any

_FONT_CACHE: dict[tuple[object, str], tkfont.Font] = {}


def shared_font(master: Misc, spec: Any) -> tkfont.Font:
    """按 Tk 解释器 + 字体规格复用 ``Font`` 对象。

    踩坑：``tkinter.font.Font.__del__`` 会调用 Tk（删除命名字体）。如果在**工作线程**
    里发生垃圾回收（例如查看器线程里 ``Image.new`` 触发 GC），Tk 调用会因非主线程
    而卡死/报错（Windows + Python 3.11 实测）。这里把字体缓存起来，让它们活到
    进程结束，避免会话中途被回收。

    ``spec`` 可以是 ``(family, size, style)`` 或控件 ``cget("font")`` 的返回值。
    """
    key = (master.tk, repr(spec))
    font = _FONT_CACHE.get(key)
    if font is None:
        font = tkfont.Font(root=master, font=spec)
        _FONT_CACHE[key] = font
    return font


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


def apply_default_geometry(root: Misc, *, width: int = 1200, height: int = 900,
                           min_width: int = 1000, min_height: int = 700) -> None:
    """设置与 DPI 匹配的默认窗口尺寸，并保证不超出屏幕。"""
    s = dpi_factor(root)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w = min(int(width * s), sw - int(60 * s))
    h = min(int(height * s), sh - int(110 * s))
    root.geometry(f"{w}x{h}")          # type: ignore[attr-defined]
    root.minsize(min(int(min_width * s), w), min(int(min_height * s), h))  # type: ignore[attr-defined]
