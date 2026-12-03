"""统一线性图标（Canvas 自绘）。

不再混用 ``▦ / ☰ / ◉`` 这类字体符号：它们在不同系统 / 字体下粗细和字形都不同。
这里用同一条描边、同一套留白比例画出整套图标，颜色只取 Telegram 蓝。

用法：
    icon = make_icon(parent, "cache", bg=CARD)
    icon.grid(...)
"""
from __future__ import annotations

import tkinter as tk

from tgp.ui.shell import scale
from tgp.ui.style import ACCENT, CARD


def make_icon(master, name: str, *, size: int = 36, bg: str = CARD,
              color: str = ACCENT) -> tk.Canvas:
    """创建一个正方形图标画布；``size`` 为设计像素，按系统 DPI 换算。"""
    px = scale(master, size)
    canvas = tk.Canvas(master, width=px, height=px, bg=bg,
                       highlightthickness=0, bd=0)
    draw_icon(canvas, name, px, color=color, bg=bg)
    return canvas


def draw_icon(canvas: tk.Canvas, name: str, px: int, *,
              color: str = ACCENT, bg: str = CARD) -> None:
    """在 ``px × px`` 的画布上绘制一个线性图标。"""
    canvas.delete("all")
    s = float(px)
    w = max(2, round(s * 0.055))          # 统一线宽，随尺寸等比

    def line(*pts: float) -> None:
        canvas.create_line(*pts, fill=color, width=w,
                           capstyle="round", joinstyle="round")

    if name == "cache":
        # 下载到本地：托盘 + 下箭头
        line(s * 0.22, s * 0.56, s * 0.22, s * 0.78,
             s * 0.78, s * 0.78, s * 0.78, s * 0.56)
        line(s * 0.5, s * 0.22, s * 0.5, s * 0.56)
        line(s * 0.36, s * 0.44, s * 0.5, s * 0.58, s * 0.64, s * 0.44)
    elif name == "api":
        # 纸飞机：发送 / 在线
        canvas.create_polygon(
            s * 0.18, s * 0.46, s * 0.82, s * 0.20, s * 0.56, s * 0.82,
            s * 0.46, s * 0.58, s * 0.18, s * 0.46,
            fill="", outline=color, width=w, joinstyle="round")
        line(s * 0.46, s * 0.58, s * 0.82, s * 0.20)
    elif name == "folder":
        line(s * 0.20, s * 0.30, s * 0.40, s * 0.30, s * 0.46, s * 0.38,
             s * 0.80, s * 0.38, s * 0.80, s * 0.76, s * 0.20, s * 0.76,
             s * 0.20, s * 0.30)
    elif name == "user":
        r = s * 0.14
        canvas.create_oval(s * 0.5 - r, s * 0.22 - r, s * 0.5 + r, s * 0.22 + r,
                           outline=color, width=w)
        canvas.create_arc(s * 0.22, s * 0.48, s * 0.78, s * 1.0,
                          start=0, extent=180, style="arc",
                          outline=color, width=w)
    elif name == "grid":
        cell = s * 0.26
        gap = s * 0.18
        for x, y in ((gap, gap), (s - gap - cell, gap),
                     (gap, s - gap - cell), (s - gap - cell, s - gap - cell)):
            line(x, y, x + cell, y, x + cell, y + cell, x, y + cell, x, y)
    elif name == "sliders":
        for i, y in enumerate((s * 0.30, s * 0.50, s * 0.70)):
            line(s * 0.20, y, s * 0.80, y)
            x = s * (0.40 if i == 0 else 0.60 if i == 1 else 0.32)
            canvas.create_oval(x - s * 0.05, y - s * 0.05,
                               x + s * 0.05, y + s * 0.05,
                               fill=bg, outline=color, width=w)
    elif name == "list":
        for y in (s * 0.30, s * 0.50, s * 0.70):
            canvas.create_oval(s * 0.22, y - s * 0.04, s * 0.30, y + s * 0.04,
                               fill=color, outline="")
            line(s * 0.40, y, s * 0.80, y)
    else:                                  # 未知名称：画一个圆点，避免空白
        canvas.create_oval(s * 0.38, s * 0.38, s * 0.62, s * 0.62,
                           fill=color, outline="")
