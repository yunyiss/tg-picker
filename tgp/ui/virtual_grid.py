"""共享的可见区虚拟化网格。

两个挑选器都需要「几百上千条媒体、只为可见区准备单元格、滚动时复用」的网格，
但单元格的承载方式不同：

- 缓存模式：一组 Canvas 图元直接画在共享画布上；
- API 模式：每个单元格是一个子 Canvas，用 ``place`` 摆到内层 Frame 上。

差异通过回调注入（``create_cell`` / ``place_cell`` / ``hide_cell``），而列数计算、
滚动区域、可见范围、命中映射与图元池复用在这里统一实现，避免两处各写一套、
改一处漏一处。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any


class VirtualThumbGrid:
    """按可见区复用单元格的虚拟化网格。

    参数
    ----
    card_w/card_h:
        卡片（可点击区域）尺寸。
    gap:
        相邻卡片之间的间隙；步距 = 卡片尺寸 + 间隙。
    pad:
        网格四周留白（同时决定首行/首列的起始位置）。
    create_cell:
        新建一个空单元格。
    place_cell:
        ``place_cell(cell, idx, col, row)`` 把第 ``idx`` 条画到指定格子。
    hide_cell:
        收起单元格（解除图像引用、隐藏图元等）；空闲单元格会被复用。
    get_slot/set_slot:
        读写单元格当前占用的条目下标（``None`` = 空闲）。
    on_region:
        滚动区域变化回调 ``(width, total_height)``，由模式各自配置画布/内层 Frame。
    cell_for:
        可选：给定下标返回已有的单元格（API 模式用它保留 ``it.cell``）。
    """

    def __init__(
        self,
        canvas,
        *,
        card_w: int,
        card_h: int,
        gap: int,
        pad: int,
        create_cell: Callable[[], Any],
        place_cell: Callable[[Any, int, int, int], None],
        hide_cell: Callable[[Any], None],
        get_slot: Callable[[Any], int | None],
        set_slot: Callable[[Any, int | None], None],
        on_region: Callable[[int, int], None] | None = None,
        cell_for: Callable[[int], Any] | None = None,
    ) -> None:
        self.canvas = canvas
        self.card_w = card_w
        self.card_h = card_h
        self.gap = gap
        self.step_w = card_w + gap
        self.step_h = card_h + gap
        self.pad = pad
        self.create_cell = create_cell
        self.place_cell = place_cell
        self.hide_cell = hide_cell
        self.get_slot = get_slot
        self.set_slot = set_slot
        self.on_region = on_region
        self.cell_for = cell_for

        self.pool: list[Any] = []
        self.cells_by_slot: dict[int, Any] = {}
        self.columns = 1
        self.x0 = pad

    # ---------- 池 ----------
    def columns_for(self, width: int) -> int:
        """给定画布宽度可放下的列数（至少 1 列，两侧各留 ``pad``）。"""
        usable = max(width - self.pad * 2, self.card_w)
        return max(1, int((usable + self.gap) // (self.card_w + self.gap)))

    def acquire(self) -> Any:
        """取一个空闲单元格；没有则新建。"""
        for cell in self.pool:
            if self.get_slot(cell) is None:
                return cell
        cell = self.create_cell()
        self.set_slot(cell, None)
        self.pool.append(cell)
        return cell

    def release(self, cell: Any) -> None:
        self.hide_cell(cell)
        self.set_slot(cell, None)

    def clear(self) -> None:
        """收起全部单元格并清空槽位映射（不销毁池子）。"""
        for cell in self.pool:
            self.release(cell)
        self.cells_by_slot.clear()

    def reset(self, *, destroy: bool = False) -> None:
        """清空网格；``destroy=True`` 时同时销毁单元格控件（API 模式重载用）。"""
        for cell in self.pool:
            self.hide_cell(cell)
            if destroy:
                fn = getattr(cell, "destroy", None)
                if fn is not None:
                    fn()
        self.pool.clear()
        self.cells_by_slot.clear()
        self.columns = 1

    # ---------- 渲染 ----------
    def refresh(self, count: int, *, width: int, height: int) -> None:
        """按当前滚动位置刷新可见区；复用已有单元格。

        列数按宽度算出后，把**剩余宽度均摊到列间隙**，让整行铺满画布——否则窗口
        拉宽时两侧会留下一条明显空白（旧实现把余量整体居中，看起来像没对齐）。
        条目不足一行时则保持基础间距并居中，避免两张卡片被拉到屏幕两端。
        """
        cols = self.columns_for(width)
        usable = max(width - self.pad * 2, self.card_w)
        if 0 < count < cols:
            cols = count
            self.step_w = self.card_w + self.gap
            row_w = cols * self.card_w + (cols - 1) * self.gap
            self.x0 = max(self.pad, (width - row_w) // 2)
        else:
            self.step_w = (self.card_w + (usable - cols * self.card_w) / (cols - 1)
                           if cols > 1 else self.card_w + self.gap)
            self.x0 = self.pad
        self.columns = cols

        rows = (count + cols - 1) // cols
        total_h = rows * self.step_h + self.pad * 2
        if self.on_region is not None:
            self.on_region(width, total_h)
        if count <= 0:
            self.clear()
            return

        top = self.canvas.canvasy(0)
        first_row = max(0, int((top - self.pad) // self.step_h) - 1)
        last_row = min(rows - 1, int((top + height - self.pad) // self.step_h) + 1)

        needed: dict[int, tuple[int, int]] = {}
        for row in range(first_row, last_row + 1):
            for col in range(cols):
                idx = row * cols + col
                if idx < count:
                    needed[idx] = (col, row)

        # 回收不再可见的单元格
        for slot in list(self.cells_by_slot):
            if slot not in needed:
                self.release(self.cells_by_slot.pop(slot))

        # 放置/更新可见单元格
        for idx, (col, row) in needed.items():
            cell = self.cells_by_slot.get(idx)
            if cell is None and self.cell_for is not None:
                cell = self.cell_for(idx)
            if cell is None:
                cell = self.acquire()
            self.cells_by_slot[idx] = cell
            self.set_slot(cell, idx)
            self.place_cell(cell, idx, col, row)

    # ---------- 命中 ----------
    def slot_at(self, x: int, y: int, count: int) -> int | None:
        """把画布坐标映射到条目下标；落在间隙或网格外返回 ``None``。"""
        if count <= 0:
            return None
        cx = self.canvas.canvasx(x)
        cy = self.canvas.canvasy(y)
        gx, gy = cx - self.x0, cy - self.pad
        if gx < 0 or gy < 0:
            return None
        col = int(gx // self.step_w)
        row = int(gy // self.step_h)
        if col < 0 or col >= self.columns:
            return None
        # 落在卡片之间的间隙里不算命中（含卡片右下边缘那条像素）
        if (gx % self.step_w) >= self.card_w or (gy % self.step_h) >= self.card_h:
            return None
        idx = row * self.columns + col
        return idx if 0 <= idx < count else None
