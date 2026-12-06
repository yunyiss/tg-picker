"""两个挑选器共用的「工作台」外壳。

版式（单页可滚动侧栏）：

    ┌──────────────────────────────────────────────────┐
    │ 标题 + 模式标识                         语言切换 │  header
    ├──────────────────┬───────────────────────────────┤
    │ 侧栏（可滚动）   │ 命令栏（搜索 / 筛选 / 日志）   │  commandbar
    │  数据源          ├───────────────────────────────┤
    │  筛选与排序      │ 缩略图网格                    │  grid_host
    │  保存设置        ├───────────────────────────────┤
    │                  │ 日志抽屉（API，可折叠）       │  logbar
    │                  ├───────────────────────────────┤
    │                  │ 操作条（保存 / 选择）         │  actionbar
    ├──────────────────┴───────────────────────────────┤
    │ 进度条                                  状态栏    │  statusbar
    └──────────────────────────────────────────────────┘

侧栏不再分页：所有分组按任务顺序排在同一个滚动面板里，窗口再矮也能滚到底。
右上角 ``«`` 收起成窄条，窄条只有一个 ``»`` 展开按钮。

约定：
- 外壳只负责**搭骨架**并把状态栏控件挂到 app 上（``l_status`` / ``pb``）；
- ``grid_host`` 不在这里 pack——由各模式在需要的位置（如日志抽屉之后）自行 pack；
- 分组内容由 app 通过 :meth:`AppShell.build_sections` 注册，文案走 ``app._T``。
"""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass, field
from tkinter import ttk

from tgp.i18n import t
from tgp.ui import style as ui_style
from tgp.ui.dpi import apply_default_geometry, dpi_factor, scale  # noqa: F401 - 兼容旧导入
from tgp.ui.style import PANEL
from tgp.ui.widgets import PillButton

RAIL_W = 56              # 收起后的窄条宽度（设计像素）
SIDEBAR_W = 308          # 展开面板宽度（设计像素）
SIDEBAR_CONTENT_W = 258  # 去掉左右内边距与滚动条后的内容宽度（设计像素）
WHEEL_UNITS = 3          # 侧栏滚轮一次滚动多少行


@dataclass
class AppShell:
    """外壳各区域的容器，供模式往里填充内容。"""

    header: ttk.Frame
    body: ttk.Frame
    sidebar: ttk.Frame
    sidebar_sep: ttk.Frame
    rail: ttk.Frame
    rail_sep: ttk.Frame
    panel: ttk.Frame
    panel_header: ttk.Frame
    panel_canvas: tk.Canvas
    panel_inner: ttk.Frame
    panel_scrollbar: ttk.Scrollbar
    main: ttk.Frame
    commandbar: ttk.Frame
    grid_host: ttk.Frame
    logbar: ttk.Frame
    actionbar: ttk.Frame
    statusbar: ttk.Frame

    # 运行期状态（在 build_shell / build_sections 里填充）
    section_labels: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)
    section_order: list = field(default_factory=list)
    section_labels_map: dict = field(default_factory=dict)
    section_spacers: dict = field(default_factory=dict)
    section_visible: dict = field(default_factory=dict)
    _sidebar_open: bool = True
    rail_w: int = 0
    panel_w: int = 0
    _inner_window: int = 0

    # ---------- 分组 ----------
    def build_sections(self, app, specs: list[tuple[str, object]]) -> None:
        """在滚动面板里按顺序创建分组；``specs`` 为 ``(标题键, 构建函数)``。"""
        gap = scale(self.panel_inner, 18)
        for i, (key, builder) in enumerate(specs):
            spacer = None
            if i:
                spacer = ttk.Frame(self.panel_inner, style="Panel.TFrame",
                                   height=gap)
                spacer.pack(fill="x")
            label = app._T(ttk.Label(self.panel_inner, style="Section.TLabel"), key)
            label.pack(anchor="w", pady=(0, scale(self.panel_inner, 8)))
            frame = ttk.Frame(self.panel_inner, style="Panel.TFrame")
            frame.pack(fill="x")
            builder(frame)          # 构建函数自己往 frame 里 pack 内容
            self.section_labels.append(label)
            self.sections[key] = frame
            self.section_order.append(key)
            self.section_labels_map[key] = label
            self.section_spacers[key] = spacer
            self.section_visible[key] = True
        self._refresh_scrollregion()
        self._bind_wheel(self.panel_inner)

    def set_section_visible(self, key: str, visible: bool) -> None:
        """显示/隐藏一个分组（标题、内容与前面间距一起处理）。"""
        if key not in self.sections:
            return
        if self.section_visible.get(key, True) == visible:
            return
        self.section_visible[key] = visible
        self._layout_sections()

    def _layout_sections(self) -> None:
        """按注册顺序重新 pack 可见分组，保证显隐后顺序不变。"""
        first = True
        for key in self.section_order:
            spacer = self.section_spacers[key]
            label = self.section_labels_map[key]
            frame = self.sections[key]
            for widget in (spacer, label, frame):
                if widget is not None:
                    widget.pack_forget()
            if not self.section_visible.get(key, True):
                continue
            if not first and spacer is not None:
                spacer.pack(fill="x")
            label.pack(anchor="w", pady=(0, scale(self.panel_inner, 8)))
            frame.pack(fill="x")
            first = False
        self._refresh_scrollregion()

    def scroll_to(self, key: str) -> None:
        """滚动到某个分组；侧栏收起或分组隐藏时不做处理。"""
        frame = self.sections.get(key)
        if frame is None or not self.section_visible.get(key, True):
            return
        if not self._sidebar_open:
            self._show_panel()
        self.panel_inner.update_idletasks()
        total = max(self.panel_inner.winfo_height(), 1)
        self.panel_canvas.yview_moveto(
            min(max(frame.winfo_y() / total, 0.0), 1.0))

    def _refresh_scrollregion(self, _event=None) -> None:
        bbox = self.panel_canvas.bbox("all")
        if not bbox:
            return
        # 内容比可视区矮时，把滚动区补到视口高度：否则 Tk 会把较小的
        # scrollregion 居中显示，顶部留出一段空白，看起来像“还能往上滑”。
        height = max(bbox[3], self.panel_canvas.winfo_height())
        self.panel_canvas.configure(scrollregion=(0, 0, bbox[2], height))

    def _on_canvas_resize(self, event) -> None:
        if self._inner_window:
            self.panel_canvas.itemconfigure(self._inner_window, width=event.width)
        self._refresh_scrollregion()

    def _wheel(self, event):
        delta = -1 * int(event.delta / 120) if event.delta else 0
        if delta:
            self.panel_canvas.yview_scroll(delta * WHEEL_UNITS, "units")
        return "break"

    def _wheel_units(self, units: int):
        self.panel_canvas.yview_scroll(units * WHEEL_UNITS, "units")
        return "break"

    def _bind_wheel(self, widget) -> None:
        """给滚动区内的所有控件挂滚轮：悬停在哪都能滚动侧栏。"""
        widget.bind("<MouseWheel>", self._wheel, add="+")
        widget.bind("<Button-4>", lambda _e: self._wheel_units(-1), add="+")
        widget.bind("<Button-5>", lambda _e: self._wheel_units(1), add="+")
        for child in widget.winfo_children():
            self._bind_wheel(child)

    # ---------- 收起 / 展开 ----------
    def toggle_sidebar(self) -> None:
        """在「窄条」与「完整侧栏」之间切换（两者互斥，不会同时出现）。"""
        if self._sidebar_open:
            # 展开 → 收起：换成窄条
            self.panel.pack_forget()
            self.rail_sep.pack(side="left", fill="y")
            self.rail.pack(side="left", fill="y")
            self.sidebar.configure(width=self.rail_w)
            self._sidebar_open = False
        else:
            # 收起 → 展开：完整侧栏，窄条整条移除
            self._show_panel()

    def _show_panel(self) -> None:
        if not self._sidebar_open:
            self.rail.pack_forget()
            self.rail_sep.pack_forget()
            self.panel.pack(side="left", fill="both", expand=True)
            self.sidebar.configure(width=self.panel_w)
            self._sidebar_open = True


def build_shell(app, *, title_key: str, badge_key: str | None = None) -> AppShell:
    """搭出工作台骨架；``app`` 需提供 ``root`` 与 LangMixin 的 ``_T`` / ``_build_lang_switch``。"""
    root = app.root

    # 顶栏：短标题 + 模式标识，右侧语言切换（折叠按钮已移入侧栏）
    header = ttk.Frame(root, style="Panel.TFrame", padding=(18, 8, 18, 8))
    header.pack(fill="x", side="top")
    brand = ttk.Frame(header, style="Panel.TFrame")
    brand.pack(side="left")
    app._T(ttk.Label(brand, style="Title.TLabel"), title_key).pack(side="left")
    if badge_key is not None:
        app._T(ttk.Label(brand, style="Badge.TLabel"), badge_key).pack(
            side="left", padx=(8, 0), pady=(2, 0))
    app._build_lang_switch(header)
    ttk.Frame(root, style="Sep.TFrame", height=1).pack(fill="x", side="top")

    # 状态栏：进度条在左（按需显示）、状态在右
    statusbar = ttk.Frame(root, style="Bar.TFrame", padding=(18, 7, 18, 9))
    statusbar.pack(fill="x", side="bottom")
    app.l_status = ttk.Label(statusbar, text=t("common.ready"),
                             style="BarStatus.TLabel")
    app.l_status.pack(side="right")
    app.pb = ttk.Progressbar(statusbar, mode="determinate", maximum=100,
                             style=ui_style.PROGRESS_STYLE)
    app._pb_visible = False

    # 主体：左侧单页侧栏 + 右工作区
    body = ttk.Frame(root, style="TFrame")
    body.pack(fill="both", expand=True, side="top")

    panel_w, rail_w = scale(root, SIDEBAR_W), scale(root, RAIL_W)
    # 展开状态只放完整面板；窄条与它的分隔线仅在被收起时才 pack 进来。
    sidebar = ttk.Frame(body, style="Panel.TFrame", width=panel_w)
    sidebar.pack(side="left", fill="y")
    sidebar.pack_propagate(False)

    rail = ttk.Frame(sidebar, style="Rail.TFrame", width=rail_w,
                     padding=(8, 10, 6, 10))
    rail.pack_propagate(False)
    rail_sep = ttk.Frame(sidebar, style="Sep.TFrame", width=1)

    panel = ttk.Frame(
        sidebar, style="Panel.TFrame",
        padding=(scale(root, 20), scale(root, 18),
                 scale(root, 10), scale(root, 18)))
    panel.pack(side="left", fill="both", expand=True)
    panel_header = ttk.Frame(panel, style="Panel.TFrame")
    panel_header.pack(fill="x", pady=(0, 4))

    # 滚动区：Canvas + 内部 Frame；内容再长也能滚到底
    scroll_host = ttk.Frame(panel, style="Panel.TFrame")
    scroll_host.pack(fill="both", expand=True)
    panel_canvas = tk.Canvas(scroll_host, bg=PANEL, highlightthickness=0, bd=0)
    panel_scrollbar = ttk.Scrollbar(
        scroll_host, orient="vertical", command=panel_canvas.yview,
        style="Vertical.TScrollbar", takefocus=0)
    panel_canvas.configure(yscrollcommand=panel_scrollbar.set)
    panel_scrollbar.pack(side="right", fill="y", padx=(6, 0))
    panel_canvas.pack(side="left", fill="both", expand=True)
    panel_inner = ttk.Frame(panel_canvas, style="Panel.TFrame")
    inner_window = panel_canvas.create_window((0, 0), window=panel_inner,
                                              anchor="nw")

    sidebar_sep = ttk.Frame(body, style="Sep.TFrame", width=1)
    sidebar_sep.pack(side="left", fill="y")

    main = ttk.Frame(body, style="TFrame")
    main.pack(side="left", fill="both", expand=True)

    commandbar = ttk.Frame(main, style="Panel.TFrame", padding=(18, 10, 18, 10))
    commandbar.pack(fill="x", side="top")
    ttk.Frame(main, style="Sep.TFrame", height=1).pack(fill="x", side="top")

    actionbar = ttk.Frame(main, style="Panel.TFrame", padding=(18, 10, 18, 12))
    actionbar.pack(fill="x", side="bottom")
    ttk.Frame(main, style="Sep.TFrame", height=1).pack(fill="x", side="bottom")

    # 日志栏自身不留内边距：收起时高度必须为 0，否则会留下一条黑边
    logbar = ttk.Frame(main, style="Bar.TFrame", padding=0)

    grid_host = ttk.Frame(main, style="TFrame", padding=(18, 12, 12, 12))

    shell = AppShell(
        header=header, body=body, sidebar=sidebar, sidebar_sep=sidebar_sep,
        rail=rail, rail_sep=rail_sep, panel=panel, panel_header=panel_header,
        panel_canvas=panel_canvas, panel_inner=panel_inner,
        panel_scrollbar=panel_scrollbar,
        main=main, commandbar=commandbar, grid_host=grid_host, logbar=logbar,
        actionbar=actionbar, statusbar=statusbar,
        rail_w=rail_w, panel_w=panel_w, _inner_window=inner_window,
    )
    panel_inner.bind("<Configure>", shell._refresh_scrollregion)
    panel_canvas.bind("<Configure>", shell._on_canvas_resize)

    # 收起态：窄条顶部的 »（展开）
    shell.rail_toggle = PillButton(
        rail, text="»", variant="rail_on", font_size=14, bold=True,
        padx=9, pady=6, command=shell.toggle_sidebar)
    shell.rail_toggle.pack(pady=(0, 12))
    # 展开态：侧栏右上角的 «（收起）
    shell.panel_toggle = PillButton(
        panel_header, text="«", variant="rail_on", font_size=11,
        bold=True, padx=8, pady=5, command=shell.toggle_sidebar)
    shell.panel_toggle.pack(side="right")
    return shell
