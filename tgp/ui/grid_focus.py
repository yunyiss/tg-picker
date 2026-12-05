"""两个挑选器共用的网格键盘焦点模型与导航。

只依赖 Tk 的几何查询，不持有任何界面对象：

- :class:`GridFocus` 负责下标移动、翻页与边界钳制（可无显示器测试）；
- :func:`ensure_visible` 把目标行滚进可视区；
- :class:`GridNavMixin` 把按键表与响应逻辑收敛到一处，两个模式只实现
  「切换选中 / 打开 / 保存 / 重排」四个钩子，避免两份键盘实现各自漂移。
"""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass

from tgp.ui.virtual_grid import VirtualThumbGrid


@dataclass
class GridFocus:
    """网格焦点下标（``-1`` 表示尚未进入键盘导航）。"""

    index: int = -1

    def clear(self) -> None:
        self.index = -1

    def sync(self, count: int) -> int:
        """列表变化后修正焦点：条目清空则失效，越界则贴到最后一条。"""
        if count <= 0:
            self.index = -1
        elif self.index >= count:
            self.index = count - 1
        return self.index

    def set(self, index: int, count: int) -> int:
        """设置焦点并钳制到有效范围。"""
        if count <= 0:
            self.index = -1
        else:
            self.index = max(0, min(count - 1, int(index)))
        return self.index

    def ensure(self, count: int) -> int:
        """键盘导航开始前准备焦点：没有焦点时落在第一条。"""
        if self.index < 0 and count > 0:
            self.index = 0
        return self.sync(count)

    def move(self, dx: int, dy: int, count: int, columns: int) -> int:
        """按行列移动（``dy`` 优先）；左右越界时按线性顺序跨行。"""
        if count <= 0:
            self.index = -1
            return self.index
        base = self.index if self.index >= 0 else 0
        step = dy * max(1, int(columns)) if dy else dx
        return self.set(base + step, count)

    def page(self, rows: int, count: int, columns: int) -> int:
        return self.move(0, int(rows), count, columns)

    def first(self, count: int) -> int:
        return self.set(0, count)

    def last(self, count: int) -> int:
        return self.set(count - 1, count)


def ensure_visible(canvas: tk.Canvas, y: float, height: float) -> bool:
    """把 ``[y, y+height]`` 这一行滚进可视区；返回是否发生了滚动。

    读的是画布显式设置的 ``scrollregion``（虚拟化网格只创建可见图元，
    不能用 ``bbox("all")`` 反推总高度）。
    """
    try:
        parts = str(canvas.cget("scrollregion")).split()
        total = float(parts[3]) if len(parts) == 4 else 0.0
        view_h = float(canvas.winfo_height())
        top = float(canvas.canvasy(0))
    except (tk.TclError, ValueError):
        return False
    if total <= 0 or view_h <= 0:
        return False
    if y < top:
        canvas.yview_moveto(max(0.0, y / total))
        return True
    if y + height > top + view_h:
        canvas.yview_moveto(min(1.0, (y + height - view_h) / total))
        return True
    return False


# 没有方向键之外动作的按键在这里统一分发
_ARROWS = ("Left", "Right", "Up", "Down")


class GridNavMixin:
    """给两个挑选器混入网格键盘导航。

    子类需提供 ``root`` / ``canvas`` / ``grid`` / ``items`` / ``columns`` 与
    ``focus``（:class:`GridFocus`），并实现四个钩子：
    ``_grid_toggle_focused`` / ``_grid_open_focused`` / ``_grid_save`` /
    ``_grid_refresh``。可选覆写 ``_grid_repaint_focus``。
    """

    root: tk.Tk
    canvas: tk.Canvas
    grid: VirtualThumbGrid
    items: list
    columns: int
    focus: GridFocus

    # ---------- 绑定 ----------
    def bind_grid_keys(self) -> None:
        """把导航键挂到主窗口：焦点在子控件上时也会冒泡到顶层。"""
        for seq in ("<Left>", "<Right>", "<Up>", "<Down>", "<Prior>", "<Next>",
                    "<Home>", "<End>", "<space>", "<Return>", "<KP_Enter>"):
            self.root.bind(seq, self._on_grid_key, add="+")
        self.root.bind("<Control-s>", self._on_grid_save_key, add="+")

    def _grid_nav_allowed(self) -> bool:
        """只在网格/窗口本身获得焦点时响应，避免和输入框、按钮抢按键。

        查看器等其它 Toplevel 的焦点属于另一条窗口，天然不会命中这里。
        """
        try:
            widget = self.root.focus_get()
        except (KeyError, tk.TclError):
            return False
        return widget is self.root or widget is self.canvas

    # ---------- 按键 ----------
    def _on_grid_key(self, event: tk.Event) -> str | None:
        if not self._grid_nav_allowed():
            return None
        count = len(self.items)
        if count <= 0:
            return None
        key = event.keysym
        old = self.focus.index
        if key in _ARROWS or key in ("Prior", "Next"):
            self._grid_move_key(key, count)
            self._grid_focus_moved(old)
        elif key in ("Home", "End"):
            if key == "Home":
                self.focus.first(count)
            else:
                self.focus.last(count)
            self._grid_focus_moved(old)
        elif key == "space":
            if old < 0:
                self.focus.ensure(count)
                self._grid_focus_moved(old)
            self._grid_toggle_focused()
        elif key == "Return":
            if old < 0:
                self.focus.ensure(count)
                self._grid_focus_moved(old)
            self._grid_open_focused()
        else:
            return None
        return "break"

    def _grid_move_key(self, key: str, count: int) -> None:
        """方向键 / 翻页键的位移（首次按键只落焦，不多走一步）。"""
        if self.focus.index < 0:
            self.focus.ensure(count)
            return
        if key in ("Prior", "Next"):
            rows = self._grid_page_rows()
            self.focus.page(-rows if key == "Prior" else rows,
                            count, self.columns)
        elif key == "Left":
            self.focus.move(-1, 0, count, self.columns)
        elif key == "Right":
            self.focus.move(1, 0, count, self.columns)
        elif key == "Up":
            self.focus.move(0, -1, count, self.columns)
        else:
            self.focus.move(0, 1, count, self.columns)

    def _on_grid_save_key(self, event: tk.Event) -> str | None:
        if not self._grid_nav_allowed():
            return None
        self._grid_save()
        return "break"

    # ---------- 滚动 / 重绘 ----------
    def _grid_page_rows(self) -> int:
        """翻页步长：可视区能放下的行数（至少 1 行）。"""
        step = max(1, int(getattr(self.grid, "step_h", 1)))
        return max(1, int(self.canvas.winfo_height() // step) - 1)

    def _grid_scroll_to_focus(self) -> None:
        idx = self.focus.index
        if idx < 0:
            return
        row = idx // max(1, self.columns)
        y = self.grid.pad + row * self.grid.step_h
        ensure_visible(self.canvas, y - self.grid.pad, self.grid.card_h)

    def _grid_focus_moved(self, old: int) -> None:
        self._grid_scroll_to_focus()
        self._grid_refresh()
        self._grid_repaint_focus(old, self.focus.index)

    # ---------- 子类钩子 ----------
    def _grid_toggle_focused(self) -> None:
        raise NotImplementedError

    def _grid_open_focused(self) -> None:
        raise NotImplementedError

    def _grid_save(self) -> None:
        raise NotImplementedError

    def _grid_refresh(self) -> None:
        raise NotImplementedError

    def _grid_repaint_focus(self, old: int, new: int) -> None:
        """焦点在屏内移动时补刷描边；默认由整表刷新一并完成。"""
