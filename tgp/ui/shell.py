"""两个挑选器共用的「工作台」外壳。

版式（借鉴成熟桌面工具的两段式侧栏）：

    ┌──────────────────────────────────────────────────┐
    │ 标题 + 模式标识                         语言切换 │  header
    ├────┬──────────────────┬──────────────────────────┤
    │ 图 │  分区 Tab         │ 命令栏（搜索 / 日志…）   │  commandbar
    │ 标 │  ① 设置内容       ├──────────────────────────┤
    │ 栏 │                  │ 缩略图网格               │  grid_host
    │    │                  ├──────────────────────────┤
    │    │                  │ 日志抽屉（API，可折叠）  │  logbar
    │    │                  ├──────────────────────────┤
    │    │                  │ 操作条（保存 / 选择）    │  actionbar
    ├────┴──────────────────┴──────────────────────────┤
    │ 进度条                                  状态栏    │  statusbar
    └──────────────────────────────────────────────────┘

侧栏分两段：
- **图标栏**（``rail``）：永远可见，放各分区的图标与折叠按钮；收起后不会“消失”；
- **展开面板**（``panel``）：顶部分区 Tab + 下方内容，点 ``«`` 收起成图标栏。

约定：
- 外壳只负责**搭骨架**并把状态栏控件挂到 app 上（``l_status`` / ``pb``）；
- ``grid_host`` 不在这里 pack——由各模式在需要的位置（如日志抽屉之后）自行 pack；
- 分区内容由 app 通过 :meth:`AppShell.build_tabs` 注册，文案走 ``app._T``。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from tkinter import ttk

from tgp.i18n import t
from tgp.ui import style as ui_style
from tgp.ui.widgets import PillButton

RAIL_W = 56              # 图标栏宽度（设计像素）
SIDEBAR_W = 288          # 展开面板宽度（设计像素）


def dpi_factor(root) -> float:
    """把 Tk 的 ``scaling``（每磅像素数）换算成相对 96 DPI 的缩放倍率。

    高 DPI 下字体按倍率放大，而 Tk 的像素尺寸不会自动跟着变；若窗口与侧栏仍用
    固定像素，文字就会把输入框和按钮挤爆（实测 150% 缩放下主按钮只剩一个「保」字）。
    """
    try:
        scaling = float(root.tk.call("tk", "scaling"))
    except Exception:
        return 1.0
    return max(1.0, scaling / (96 / 72))


def scale(root, value: int) -> int:
    """按系统缩放把设计像素换算成实际像素。"""
    return int(round(value * dpi_factor(root)))


def apply_default_geometry(root, *, width: int = 1150, height: int = 900,
                           min_width: int = 1000, min_height: int = 680) -> None:
    """设置与 DPI 匹配的默认窗口尺寸，并保证不超出屏幕。"""
    s = dpi_factor(root)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w = min(int(width * s), sw - int(60 * s))
    h = min(int(height * s), sh - int(110 * s))
    root.geometry(f"{w}x{h}")
    root.minsize(min(int(min_width * s), w), min(int(min_height * s), h))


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
    main: ttk.Frame
    commandbar: ttk.Frame
    grid_host: ttk.Frame
    logbar: ttk.Frame
    actionbar: ttk.Frame
    statusbar: ttk.Frame

    # 运行期状态（在 build_shell / build_tabs 里填充）
    rail_buttons: list = field(default_factory=list)
    tab_labels: list = field(default_factory=list)
    tab_lines: list = field(default_factory=list)
    tab_frames: list = field(default_factory=list)
    current_tab: int = 0
    _sidebar_open: bool = True
    rail_w: int = 0
    panel_w: int = 0

    # ---------- 分区 Tab ----------
    def build_tabs(self, app, specs: list[tuple[str, object]]) -> None:
        """为展开面板创建 Tab 头与内容区；``specs`` 为 ``(文案键, 构建函数)``。"""
        strip = ttk.Frame(self.panel_header, style="Panel.TFrame")
        strip.pack(side="left")
        for i, (key, _builder) in enumerate(specs):
            cell = ttk.Frame(strip, style="Panel.TFrame")
            cell.pack(side="left", padx=(0, 20))
            label = app._T(ttk.Label(cell, style="Tab.TLabel", cursor="hand2"), key)
            label.pack()
            line = ttk.Frame(cell, style="TabLineOff.TFrame", height=2)
            line.pack(fill="x", pady=(6, 0))
            for widget in (cell, label, line):
                widget.bind("<Button-1>", lambda _e, idx=i: self.select_tab(idx))
            self.tab_labels.append(label)
            self.tab_lines.append(line)
            self.tab_frames.append(ttk.Frame(self.panel, style="Panel.TFrame"))

        for frame, (_key, builder) in zip(self.tab_frames, specs, strict=False):
            builder(frame)          # 构建函数自己往 frame 里 pack 内容
        self._select(0)

    def select_tab(self, index: int) -> None:
        """切换分区；若面板处于收起状态则一并展开。"""
        self._select(index)
        if not self._sidebar_open:
            self._show_panel()

    def _select(self, index: int) -> None:
        self.current_tab = index
        for i, (label, line) in enumerate(
                zip(self.tab_labels, self.tab_lines, strict=False)):
            active = i == index
            label.configure(style="TabOn.TLabel" if active else "Tab.TLabel")
            line.configure(style="TabLine.TFrame" if active else "TabLineOff.TFrame")
        for i, frame in enumerate(self.tab_frames):
            if i == index:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        self._sync_rail()

    # ---------- 图标栏 ----------
    def add_rail_item(self, glyph: str, tab_index: int) -> None:
        """在图标栏追加一个分区入口；点击展开面板并切到对应 Tab。"""
        btn = PillButton(
            self.rail, text=glyph, variant="rail", font_size=13, bold=False,
            padx=10, pady=8, command=lambda: self.open_sidebar(tab_index))
        btn.pack(pady=(0, 8))
        self.rail_buttons.append((btn, tab_index))
        self._sync_rail()

    def _sync_rail(self) -> None:
        """图标栏选中态：只有收起成图标栏时才有意义。"""
        for btn, idx in self.rail_buttons:
            active = (not self._sidebar_open) and idx == self.current_tab
            btn.set_variant("rail_on" if active else "rail")

    # ---------- 收起 / 展开 ----------
    def open_sidebar(self, tab: int | None = None) -> None:
        """展开面板（可选先切到某个分区）。"""
        if tab is not None:
            self._select(tab)
        self._show_panel()

    def toggle_sidebar(self) -> None:
        """在「窄图标栏」与「完整侧栏」之间切换（两者互斥，不会同时出现）。"""
        if self._sidebar_open:
            # 展开 → 收起：换成窄图标栏
            self.panel.pack_forget()
            self.rail_sep.pack(side="left", fill="y")
            self.rail.pack(side="left", fill="y")
            self.sidebar.configure(width=self.rail_w)
            self._sidebar_open = False
        else:
            # 收起 → 展开：完整侧栏，图标栏整条移除
            self._show_panel()
        self._sync_rail()

    def _show_panel(self) -> None:
        if not self._sidebar_open:
            self.rail.pack_forget()
            self.rail_sep.pack_forget()
            self.panel.pack(side="left", fill="both", expand=True)
            self.sidebar.configure(width=self.panel_w)
            self._sidebar_open = True
        self._sync_rail()


def build_shell(app, *, title_key: str, badge_key: str | None = None) -> AppShell:
    """搭出工作台骨架；``app`` 需提供 ``root`` 与 LangMixin 的 ``_T`` / ``_build_lang_switch``。"""
    root = app.root

    # 顶栏：短标题 + 模式标识，右侧语言切换（折叠按钮已移入图标栏）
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

    # 主体：左两段式侧栏 + 右工作区
    body = ttk.Frame(root, style="TFrame")
    body.pack(fill="both", expand=True, side="top")

    panel_w, rail_w = scale(root, SIDEBAR_W), scale(root, RAIL_W)
    # 展开状态只放完整面板；图标栏与它的分隔线仅在被收起时才 pack 进来。
    sidebar = ttk.Frame(body, style="Panel.TFrame", width=panel_w)
    sidebar.pack(side="left", fill="y")
    sidebar.pack_propagate(False)

    rail = ttk.Frame(sidebar, style="Rail.TFrame", width=rail_w,
                     padding=(8, 10, 6, 10))
    rail.pack_propagate(False)
    rail_sep = ttk.Frame(sidebar, style="Sep.TFrame", width=1)

    panel = ttk.Frame(sidebar, style="Panel.TFrame", padding=(18, 14, 16, 16))
    panel.pack(side="left", fill="both", expand=True)
    panel_header = ttk.Frame(panel, style="Panel.TFrame")
    panel_header.pack(fill="x", pady=(0, 12))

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

    logbar = ttk.Frame(main, style="Bar.TFrame", padding=(18, 6, 18, 6))

    grid_host = ttk.Frame(main, style="TFrame", padding=(18, 12, 12, 12))

    shell = AppShell(
        header=header, body=body, sidebar=sidebar, sidebar_sep=sidebar_sep,
        rail=rail, rail_sep=rail_sep, panel=panel, panel_header=panel_header,
        main=main, commandbar=commandbar, grid_host=grid_host, logbar=logbar,
        actionbar=actionbar, statusbar=statusbar,
        rail_w=rail_w, panel_w=panel_w,
    )
    # 收起态：图标栏顶部的 »（展开）
    shell.rail_toggle = PillButton(
        rail, text="»", variant="rail_on", font_size=14, bold=True,
        padx=9, pady=6, command=shell.toggle_sidebar)
    shell.rail_toggle.pack(pady=(0, 12))
    # 展开态：完整侧栏右上角的 «（收起）
    shell.panel_toggle = PillButton(
        panel_header, text="«", variant="rail_on", font_size=11,
        bold=True, padx=8, pady=5, command=shell.toggle_sidebar)
    shell.panel_toggle.pack(side="right")
    return shell
