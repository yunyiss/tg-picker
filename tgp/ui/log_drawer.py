"""两模式共用的日志抽屉。

命令栏左侧放一个「显示日志」按钮，点开后从底部升起一个可拖拽高度的日志区；
保存报告、失败原因等都在这里展示，不再自动弹出独立窗口。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from tgp.i18n import t
from tgp.ui.dpi import scale, shared_font
from tgp.ui.style import BAR, FG, SUB
from tgp.ui.widgets import PillButton


class LogDrawer:
    """可拖拽的日志抽屉；按钮文案与开关状态由自己维护。"""

    def __init__(self, app, bar: ttk.Frame, button_row: tk.Misc) -> None:
        self.app = app
        self.root = app.root
        self.bar = bar
        self._open = False
        self._lines = 4
        self._drag_y: int | None = None
        self._drag_lines = self._lines
        self._hover = False

        self.button = PillButton(
            button_row, variant="secondary", font_size=9, padx=12, pady=5,
            command=self.toggle)
        self.button.pack(side="left")
        self._build()
        self.sync_button()

    # ---------- 构建 ----------
    def _build(self) -> None:
        # 收起时整条 bar 不 pack（不是只隐藏子控件），否则会留下黑边
        self._grip = tk.Canvas(
            self.bar, height=scale(self.root, 10), bg=BAR,
            highlightthickness=0, bd=0, cursor="sb_v_double_arrow")
        self._grip.bind("<Configure>", lambda _e: self._draw_grip())
        self._grip.bind("<Enter>", lambda _e: self._set_hover(True))
        self._grip.bind("<Leave>", lambda _e: self._set_hover(False))
        self._grip.bind("<Button-1>", self._drag_start)
        self._grip.bind("<B1-Motion>", self._drag_move)
        self._grip.bind("<ButtonRelease-1>", self._drag_end)

        self._body = ttk.Frame(self.bar, style="Bar.TFrame")
        self.txt = tk.Text(
            self._body, height=self._lines, bg=BAR, fg=SUB,
            insertbackground=FG, relief="flat", font=("Consolas", 9), wrap="none")
        scroll = ttk.Scrollbar(self._body, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=scroll.set, state="disabled")
        self.txt.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    # ---------- 内容 ----------
    def log(self, text: str) -> None:
        self.txt.configure(state="normal")
        self.txt.insert("end", text + "\n")
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def clear(self) -> None:
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.configure(state="disabled")

    # ---------- 开关 ----------
    @property
    def is_open(self) -> bool:
        return self._open

    def toggle(self) -> None:
        self.set_open(not self._open)

    def set_open(self, open_: bool) -> None:
        self._open = open_
        if open_:
            self._grip.pack(fill="x", padx=scale(self.root, 18),
                            pady=(scale(self.root, 4), 0))
            self._body.pack(fill="both", expand=True,
                            padx=scale(self.root, 18),
                            pady=(0, scale(self.root, 4)))
            self.txt.configure(height=self._lines)
            # 整条日志栏重新 pack 到操作条上方；只隐藏子控件会留下黑带
            self.bar.pack(side="bottom", fill="x")
        else:
            self._grip.pack_forget()
            self._body.pack_forget()
            self.bar.pack_forget()
        self.sync_button()

    def sync_button(self) -> None:
        key = "common.log_hide" if self._open else "common.log_show"
        self.button.configure(text=t(key))

    # ---------- 拖拽 ----------
    def _set_hover(self, hover: bool) -> None:
        self._hover = hover
        self._draw_grip()

    def _draw_grip(self) -> None:
        c = self._grip
        w, h = c.winfo_width(), c.winfo_height()
        if w <= 1 or h <= 1:
            return
        c.delete("all")
        half = scale(self.root, 22)
        color = FG if self._hover else SUB
        c.create_line(w // 2 - half, h // 2, w // 2 + half, h // 2,
                      fill=color, width=3, capstyle="round")

    def _line_px(self) -> int:
        font = shared_font(self.root, self.txt.cget("font"))
        return max(1, font.metrics("linespace"))

    def _max_lines(self) -> int:
        """最多拉到窗口高度的约 45%，避免把缩略图区挤没。"""
        return max(8, int(self.root.winfo_height() * 0.45) // self._line_px())

    def _drag_start(self, event) -> None:
        if not self._open:
            return
        self._drag_y = event.y_root
        self._drag_lines = int(self.txt.cget("height"))

    def _drag_move(self, event) -> None:
        if self._drag_y is None:
            return
        dy = self._drag_y - event.y_root          # 向上拖 = 变高
        lines = self._drag_lines + int(round(dy / self._line_px()))
        if lines <= 2:                            # 拖到底 → 直接收起
            self._drag_y = None
            self.set_open(False)
            return
        self._lines = min(lines, self._max_lines())
        self.txt.configure(height=self._lines)

    def _drag_end(self, _event) -> None:
        self._drag_y = None
