"""自绘的小控件。

Tk 的 ``ttk.Button`` 在 clam 主题下只能是直角矩形——想做圆角胶囊按钮，只能自己
在 Canvas 上画。这里提供 :class:`PillButton`：圆角底 + 悬停/按下/禁用三态 + 文字
自适应宽度，接口刻意与 ``ttk.Button`` 的常用子集对齐（``text`` / ``state`` /
``configure`` / ``cget``），这样现有调用点与测试几乎不用改。

注意：它是 ``tk.Canvas`` 子类，``winfo_class()`` 不是 ``TButton``；涉及控件类型
断言的测试需要同时识别 :class:`PillButton`。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from tgp.ui.dpi import scale, shared_font
from tgp.ui.icons import draw_icon, make_icon
from tgp.ui.style import (
    ACCENT,
    ACCENT_DIM,
    ACCENT_HOVER,
    BG,
    BTN,
    FG,
    MUTED,
    PANEL,
    RAIL,
    SEP,
    SUB,
)
from tgp.ui_kit import FONT, rounded_pts


class PillButton(tk.Canvas):
    """圆角胶囊按钮。

    ``variant``：

    - ``"primary"``：强调色实底白字（主操作）；
    - ``"secondary"``：深灰底、亮字（次级操作）；
    - ``"ghost"``：与面板同底，悬停才浮出底色（语言切换等轻量操作）。
    """

    _PALETTES = {
        "primary": dict(bg=ACCENT, hover=ACCENT_HOVER, pressed="#1f8fcb",
                        fg="#ffffff", disabled_bg=ACCENT_DIM,
                        disabled_fg="#93a7c4", border=ACCENT_HOVER),
        "secondary": dict(bg=BTN, hover="#2a2c34", pressed="#30323b",
                          fg=FG, disabled_bg=PANEL, disabled_fg=MUTED,
                          border=SEP),
        "ghost": dict(bg=PANEL, hover=BTN, pressed="#2a2c34",
                      fg=FG, disabled_bg=PANEL, disabled_fg=MUTED,
                      border=SEP),
        # 图标栏：与栏底色同底，选中时浮出浅色块（参考图的两段式侧栏）
        "rail": dict(bg=RAIL, hover="#1b1d24", pressed="#24262e",
                     fg=SUB, disabled_bg=RAIL, disabled_fg=MUTED,
                     border=RAIL),
        "rail_on": dict(bg="#2b2d36", hover="#33353f", pressed="#3a3c47",
                        fg=FG, disabled_bg=RAIL, disabled_fg=MUTED,
                        border=SEP),
    }

    def __init__(self, master, *, text: str = "", command=None,
                 variant: str = "primary", font_size: int = 10,
                 bold: bool = True, padx: int = 16, pady: int = 6,
                 width: int | None = None, state: str = "normal",
                 **kw) -> None:
        palette = self._PALETTES.get(variant, self._PALETTES["primary"])
        self._palette = palette
        self.variant = variant
        self._text = str(text)
        self._state = str(state)
        self._command = command
        self._hover = False
        self._pressed = False
        self._font = shared_font(
            master, (FONT, font_size, "bold" if bold else "normal"))
        # 内边距按**物理像素**计——字体已经随系统 DPI 放大，再乘缩放倍率会把
        # 按钮撑得比同一行的输入框高出一截，整体比例失衡。
        self._padx = padx
        self._pady = pady
        self._shape = 0
        self._label = 0

        h = self._font.metrics("linespace") + self._pady * 2
        w = width if width is not None else (
            self._font.measure(self._text) + self._padx * 2)
        super().__init__(master, width=w, height=h, bg=palette["bg"],
                         highlightthickness=0, bd=0, takefocus=1, **kw)
        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Return>", self._on_key_invoke)
        self.bind("<space>", self._on_key_invoke)
        self._redraw()

    # ---------- ttk.Button 常用接口 ----------
    def configure(self, cnf=None, **kw):  # noqa: D401 - 覆盖 tkinter 签名
        if "text" in kw:
            self._text = str(kw.pop("text"))
            self._sync_width()
        if "state" in kw:
            self._state = str(kw.pop("state"))
            self._sync_cursor()
        if cnf or kw:
            super().configure(cnf, **kw)
        self._redraw()
        return None

    config = configure

    def cget(self, key):
        if key == "text":
            return self._text
        if key == "state":
            return self._state
        return super().cget(key)

    def invoke(self) -> None:
        """模拟点击（键盘 Enter / 空格也走这里）。"""
        if self._state != "disabled" and self._command is not None:
            self._command()

    def _on_key_invoke(self, _event) -> str:
        """键盘触发按钮；返回 break，避免同一按键继续冒泡到 Toplevel 的绑定。"""
        self.invoke()
        return "break"

    def set_variant(self, variant: str) -> None:
        """切换配色（图标栏的选中 / 未选中态用）。"""
        self._palette = self._PALETTES.get(variant, self._palette)
        self.variant = variant
        self._redraw()

    # ---------- 内部 ----------
    def _palette_for_state(self) -> tuple[str, str, str]:
        p = self._palette
        if self._state == "disabled":
            return p["disabled_bg"], p["disabled_fg"], p["disabled_bg"]
        if self._pressed:
            return p["pressed"], p["fg"], p["border"]
        if self._hover:
            return p["hover"], p["fg"], p["border"]
        return p["bg"], p["fg"], p["border"]

    def _sync_width(self) -> None:
        self.configure(width=self._font.measure(self._text) + self._padx * 2)

    def _sync_cursor(self) -> None:
        self.configure(cursor="hand2" if self._state != "disabled" else "")

    def _on_enter(self, _event) -> None:
        self._hover = True
        self._redraw()

    def _on_leave(self, _event) -> None:
        self._hover = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _event) -> None:
        if self._state == "disabled":
            return
        self._pressed = True
        self.focus_set()
        self._redraw()

    def _on_release(self, event) -> None:
        if self._state == "disabled" or not self._pressed:
            return
        self._pressed = False
        self._redraw()
        if 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self.invoke()

    def _redraw(self) -> None:
        w = max(self.winfo_width(), 1)
        h = max(self.winfo_height(), 1)
        fill, fg, border = self._palette_for_state()
        super().configure(
            bg=fill, cursor="hand2" if self._state != "disabled" else "")
        radius = max(2, h // 2)
        if self._shape:
            self.delete(self._shape)
        self._shape = self.create_polygon(
            *rounded_pts(0, 0, w, h, radius), fill=fill, outline=border,
            width=1, smooth=False)
        if self._label:
            self.delete(self._label)
        self._label = self.create_text(
            w // 2, h // 2, text=self._text, fill=fg, font=self._font,
            anchor="center")


class RailButton(tk.Canvas):
    """图标栏里的单个线性图标按钮。

    与 ``PillButton`` 的区别：这里不画文字，而是用 ``icons.draw_icon`` 画同一套
    描边图标；选中 / 悬停只改变底色与图标颜色。
    """

    def __init__(self, master, *, icon: str, command, size: int = 34) -> None:
        self._px = scale(master, size)
        super().__init__(master, width=self._px, height=self._px, bg=RAIL,
                         highlightthickness=0, bd=0, takefocus=1)
        self._icon = icon
        self._command = command
        self._active = False
        self._hover = False
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", lambda _e: self.invoke())
        self.bind("<Return>", lambda _e: self.invoke())
        self.bind("<space>", lambda _e: self.invoke())
        self._redraw()

    def invoke(self) -> None:
        if self._command is not None:
            self._command()

    def set_active(self, active: bool) -> None:
        self._active = active
        self._redraw()

    def _set_hover(self, hover: bool) -> None:
        self._hover = hover
        self._redraw()

    def _redraw(self) -> None:
        bg = "#2b2d36" if self._active else ("#1b1d24" if self._hover else RAIL)
        super().configure(bg=bg, cursor="hand2")
        self.delete("all")
        radius = max(4, self._px // 4)
        self.create_polygon(
            *rounded_pts(0, 0, self._px, self._px, radius),
            fill=bg, outline=SEP if self._active else "", width=1,
            smooth=False)
        draw_icon(self, self._icon, self._px,
                  color=FG if self._active else SUB, bg=bg)


class EmptyState(ttk.Frame):
    """网格为空时居中的引导组件：图标 + 标题 + 说明 + 真实主按钮。"""

    def __init__(self, master, *, icon: str, title: str, desc: str,
                 action: str, command, wraplength: int = 320) -> None:
        super().__init__(master, style="Empty.TFrame")
        make_icon(self, icon, size=38, bg=BG, color=SUB).pack(pady=(0, 12))
        self.title_label = ttk.Label(self, text=title, style="EmptyTitle.TLabel")
        self.title_label.pack()
        self.desc_label = ttk.Label(
            self, text=desc, style="EmptyDesc.TLabel",
            wraplength=scale(self, wraplength), justify="center")
        self.desc_label.pack(pady=(8, 0))
        self.action_button = PillButton(
            self, text=action, variant="primary", font_size=10,
            command=command)
        self.action_button.pack(pady=(18, 0))

    def set_text(self, *, title: str | None = None, desc: str | None = None,
                 action: str | None = None) -> None:
        if title is not None:
            self.title_label.configure(text=title)
        if desc is not None:
            self.desc_label.configure(text=desc)
        if action is not None:
            self.action_button.configure(text=action)
