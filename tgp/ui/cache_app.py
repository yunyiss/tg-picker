"""Telegram 缓存挑选器（cache-picker）

直接读取 Telegram Desktop 的 tdata 缓存，边看边挑边保存——不需要先批量导出。

**渲染方式（性能关键）**：
    不使用 Tk 子控件铺网格（几百个 Widget 滚动会掉帧、撕裂），而是用 Canvas
    原生图元 + 可视区虚拟化：只为屏幕上可见的那几行准备图元，滚动时复用、
    仅更新坐标与图像。因此滚轮快速滚动是平滑的，也不会出现像素块错乱。

    - 缩略图在后台线程从磁盘缓存载入，主线程分批转成 PhotoImage
    - 内存中的缩略图数量有上限，超出后淘汰不可见项，避免占用过大

安全边界：**只读 tdata**，绝不修改/删除其中任何文件；保存只写你指定的输出目录。
解密复用 tg-scoop（GarrettFynn/tg-scoop，MIT）。
"""
from __future__ import annotations

import concurrent.futures
import io
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from tgp import app_paths, i18n, ui_kit
from tgp.core import cache_source as cs
from tgp.core.cache_service import (
    EXPORT_DIR,
    INDEX_PATH,
    THUMB_DIR,
    VIDEO_TMP_DIR,
    cache_bytes,
    clean_cache,
    load_cache,
    load_config,
    save_config,
)
from tgp.core.cache_source import MediaItem, export_one, output_name, save_items
from tgp.core.dedupe import DedupeIndex
from tgp.core.filters import FilterError, parse_filter
from tgp.core.save_report import SaveReport
from tgp.i18n import t
from tgp.ui import firstrun
from tgp.ui import style as ui_style
from tgp.ui.card_renderer import CardRenderer, info_parts
from tgp.ui.dpi import scale
from tgp.ui.grid_focus import GridFocus, GridNavMixin
from tgp.ui.image_cache import ImageCache
from tgp.ui.lang import LangMixin, filter_error_text
from tgp.ui.log_drawer import LogDrawer
from tgp.ui.report_window import ReportWindow, report_log_lines
from tgp.ui.shell import SIDEBAR_CONTENT_W, apply_default_geometry, build_shell
from tgp.ui.style import (  # noqa: F401 - 一致性测试直接读取
    ACCENT,
    ACCENT_HOVER,
    BG,
    BTN,
    CARD,
    CARD_BORDER,
    CARD_HOVER,
    CARD_SEL,
    FG,
    FIELD,
    PANEL,
    SUB,
)
from tgp.ui.viewer import (
    MAX_VIEW_BYTES,
    MAX_VIEW_PIXELS,
    LoadResult,
    MediaViewer,
    ViewerItem,
)
from tgp.ui.virtual_grid import VirtualThumbGrid
from tgp.ui.widgets import EmptyState, PillButton
from tgp.ui_kit import (  # noqa: F401 - 一致性测试直接读取
    CARD_H,
    CARD_W,
    CORNER,  # noqa: F401 - 一致性测试直接读取
    FONT,
    GAP,
    IMG_BOX,
    LOG_NAME,
    TAG_BG,
    TAG_FG,
    TAG_FONT_SIZE,
    TAG_H,
    TAG_INSET,
    TAG_RADIUS,
    TAG_W,
    detect_hardware,
    gear_workers,
    human_size,
    recommended_workers,
    video_placeholder,
)

HERE = app_paths.program_dir()

# 日志：三个入口共用同一个 logger（输出落到数据目录的 logs/，见 ui_kit.enable_file_log）。
# 缩略图在后台线程按需生成，个别"体积过大"等异常必须在日志里留痕，否则用户无从排查。
_log = logging.getLogger(LOG_NAME)


def _app_title() -> str:
    """窗口标题（同时用作所有对话框的标题）。"""
    return t("app.cache_title")


# 排序：**内部键**与显示文案分离（显示文案随语言变化，逻辑只看键）。
# 早先直接把中文文案当键并写进 cache_config.json，故保留旧值迁移表。
SORT_KEYS = ("date_desc", "date_asc", "size_desc", "size_asc", "source")
_LEGACY_SORT = {
    "日期 新→旧": "date_desc",
    "日期 旧→新": "date_asc",
    "大小 大→小": "size_desc",
    "大小 小→大": "size_asc",
    "来源目录": "source",
}

# 导出内容（内部键，文案走 kind.*）：与显示文案分离，逻辑只看键。
KIND_VALUES = ("all", "image", "video")

# 输出类型（可单独勾选的**扫描格式**）：内部值即扩展名（含点），与
# ``cache_source.sniff()`` 的返回值一一对应；显示名去掉前导点。
# 与上游 tg-scoop 的 9 种 MediaType 一致（未勾选的格式在扫描时被早停跳过）。
FORMATS = (
    ".mp4", ".webm", ".avi", ".mkv", ".mov",     # 视频
    ".jpg", ".png", ".gif", ".webp",             # 图片
)

# 性能档位（内部键，文案走 gear.*）：控制后台缩略图工作线程数。
# 移植自上游 tg-scoop 的三档：保守=串行、均衡=推荐、极速=满核。
GEAR_KEYS = ("conservative", "balanced", "turbo")

# ---------------------------------------------------------------------------
# 视觉规范
#
# 层次：内容区(BG) → 面板(PANEL) → 卡片(CARD)，全部靠明度差分层。
#
# 教训（曾被视觉评审判定"乱"）：clam 主题会自绘浅色 chrome——输入框描边、
# 单选/复选指示器、滚动条箭头都是**图片**，只设 background/foreground 压不住。
# 因此：
#   - 输入框必须显式给 bordercolor/lightcolor/darkcolor
#   - 单选/复选在 clam 下没有可配色选项（indicator 由图片绘制），
#     一律改用**分段按钮**（Seg.TButton / SegOn.TButton）表达选中态
#   - 滚动条/进度条同样要补 lightcolor/darkcolor/bordercolor
# ---------------------------------------------------------------------------
# 色板（含卡片色 CARD / CARD_HOVER / CARD_SEL）全部来自 ui_style，两个 GUI 同一套。

# 字体见 ui_kit（两个挑选器共用）

# 网格几何：卡片尺寸 / 间隙 / 图片方框 / 圆角均**同源**自 ui_kit（与 API 模式共用
# 一套数值，杜绝两处漂移）；CELL_* 是含间隙的步距，与 CARD_* 分开，卡片之间才会露出 BG。
#
# 卡片内部纵向分配（CARD_H 必须容纳）；与 _place_cell 里的 box_y 偏移保持一致：
#   上边距 8 + 图片方框 IMG_BOX + 间隙 6 + 信息行 ~17 + 下边距 6
CELL_W, CELL_H = CARD_W + GAP, CARD_H + GAP
PAD = 10
MAX_THUMBS_IN_MEM = 600   # 内存中保留的缩略图上限
PHOTO_BATCH_PER_TICK = 6  # 每个 UI 周期最多转换几张（避免卡顿）
PUMP_MS = 40              # 消息队列轮询间隔（毫秒）
assert 8 + IMG_BOX + 6 + 17 + 6 <= CARD_H, "CARD_H 容不下图片与信息行"


# ---------------------------------------------------------------------------
# 读取缓存 / 清理 / 配置：已下沉到 cache_service（无 Tk 依赖）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# GUI —— Canvas 虚拟化网格
# ---------------------------------------------------------------------------
class CacheApp(LangMixin, GridNavMixin):
    """缓存挑选器主窗口（Canvas 图元虚拟化网格）。

    语言切换的通用机制继承自 :class:`ui_lang.LangMixin`，本类只补差异部分。
    """

    _lang_box_style = "Panel.TFrame"     # 语言按钮所在容器的 ttk 样式

    @property
    def cell_pool(self) -> list[dict]:
        """可见区图元池（由共享 VirtualThumbGrid 管理）。"""
        return self.grid.pool  # type: ignore[union-attr]

    @property
    def cells_by_slot(self) -> dict[int, dict]:
        """条目下标 → 当前占用它的单元格。"""
        return self.grid.cells_by_slot  # type: ignore[union-attr]

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.ui_q: queue.Queue = queue.Queue()
        self.pool: concurrent.futures.ThreadPoolExecutor | None = None

        # 硬件检测（提示性质，失败按未知处理）：决定性能档位的推荐值与标签文案
        self.hw = detect_hardware()
        self.hw_cores = self.hw.cores or 1
        self.hw_rec = recommended_workers(self.hw)

        self.all_items: list[MediaItem] = []
        self.items: list[MediaItem] = []
        self._query = None                 # 已解析的筛选表达式（None=不过滤）
        self.selected: set[str] = set()
        self.columns = 1
        self.last_click: int | None = None
        self.busy = False
        self.cancel = threading.Event()
        self.tdata: Path | None = None
        self.reader: cs.CacheReader | None = None

        # 缩略图
        self.thumb_mem: OrderedDict[int, ImageTk.PhotoImage] = OrderedDict()
        self.thumb_pending: set[int] = set()
        self.thumb_failed: set[int] = set()   # 载入失败的项，避免无限重试
        self.photo_queue: queue.Queue = queue.Queue()
        self.video_ph: ImageTk.PhotoImage | None = None
        self.thumbs_ready = 0

        # Canvas 图元池 / 网格索引统一由 VirtualThumbGrid 管理（见 _build_grid）
        self.renderer: CardRenderer | None = None
        self.grid: VirtualThumbGrid | None = None
        self.hover_slot: int | None = None
        self.focus = GridFocus()          # 键盘焦点（-1 = 尚未进入键盘导航）
        self._last_scrollregion: tuple | None = None

        # 忽略程序自身触发的滚动回调，避免递归刷新
        self._suppress = False
        self._refresh_job = None
        self._search_job = None
        self._pump_job = None
        self._exporting = False       # 单条导出的重入保护
        self._export_report = None    # 单条导出完成后的回调（查看器内反馈用）
        self._last_report_path: Path | None = None   # 最近一份保存报告（按需查看）
        self.viewer: MediaViewer | None = None   # 当前打开的查看器（同一时刻只留一个）
        self._viewer_images = ImageCache()       # 关闭查看器后仍保留最近几张原图

        # i18n：先定语言再建界面（首次绘制即用正确语言）；登记表先建、回调后注册。
        i18n.init()
        self._init_lang_support()

        root.title(_app_title())
        apply_default_geometry(root)
        root.configure(bg=BG)

        self._build_style()
        # 工作台外壳：顶栏 / 左侧栏 / 右侧命令栏 + 网格 + 操作条 / 状态栏
        self.shell = build_shell(
            self, title_key="app.short_title", badge_key="app.cache_badge")
        self.shell.build_sections(self, [
            ("cache.section.source", self._build_source),
            ("cache.section.view", self._build_view),
            ("cache.section.advanced", self._build_advanced),
        ])
        self._build_commandbar(self.shell.commandbar)
        self._build_bottombar(self.shell.actionbar)
        self._build_grid(self.shell.grid_host)
        self._load_config()
        self.update_count()          # 让计数/主按钮/视图概览在首次也在正确语言下

        self._enable_lang_support()

        self.root.bind("<Control-a>", lambda e: (self.on_select_all(), "break")[1])
        self.root.bind("<Escape>", lambda e: self.on_clear_sel())
        self._pump_job = self.root.after(60, self._pump)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # 刻意**不**自动读取缓存：解密/出缩略图是本工具最重的一步，
        # 交给用户点「读取缓存」触发（延迟提取，避免打开即全量扫描）。

    # ------------------------- 界面 -------------------------
    def _build_style(self) -> None:
        """统一的 ttk 样式：公共部分下沉到 ``ui_style``，这里只补本模式的差异项。

        关键点（踩过的坑）：clam 主题的输入框描边、滚动条、进度条都由**自绘图片**
        构成，只设 background/foreground 会留下浅色边缘（视觉上像贴了白胶带）。
        这些覆盖已随 ``ui_style.register_common`` / ``register_progressbar`` 一并下沉。
        """
        st = ttk.Style()
        ui_style.use_clam(st)
        ui_style.register_common(st)
        ui_style.register_progressbar(st)
        ui_style.combobox_listbox_colors(self.root)
        self._style_scrollbars(st)          # 滚动条配色两模式各不相同，各自声明
        # 分段按钮（替代 clam 无法配色的单选钮）：未选=平底，选中=蓝色实底
        ui_style.segmented_buttons(
            st, base_bg=BTN, base_fg=SUB, hover_bg="#383842", hover_fg=FG,
            accent=ACCENT, accent_hover=ACCENT_HOVER, padding=(16, 6))

    @staticmethod
    def _style_scrollbars(st: ttk.Style) -> None:
        """滚动条：轨道独立底色 + 深色滑块，压掉 clam 的亮箭头。"""
        st.configure("Vertical.TScrollbar", background="#3d3d47",
                     troughcolor="#15151a", borderwidth=0, arrowsize=12,
                     bordercolor="#15151a",
                     lightcolor="#3d3d47", darkcolor="#3d3d47",
                     arrowcolor=SUB, relief="flat")
        st.map("Vertical.TScrollbar",
               background=[("active", "#4d4d59"), ("pressed", ACCENT)],
               lightcolor=[("active", "#4d4d59")],
               darkcolor=[("active", "#4d4d59")],
               arrowcolor=[("active", FG)])

    # ---------- 顶部标题栏 ----------
    # _divider 已收敛到 ui_lang.LangMixin（两模式逐字相同）

    # ---------- i18n（差异部分；通用机制见 ui_lang.LangMixin）----------
    def _window_title(self) -> str:
        return t("app.cache_title")

    def _idle_status(self) -> str:
        return t("cache.status.default", n=self.thumbs_ready)

    def _retranslate_dynamic(self) -> None:
        """重算缓存挑选器特有的动态文案。

        通用部分（静态登记、状态栏重放、标题、语言按钮）由 LangMixin.retranslate
        统一处理，这里只补：排序/类型/档位下拉、Canvas 角标、计数/概览。
        """
        # 排序下拉：先写 values 再回显（readonly 下先 set 会被复位）
        self.cb_sort.configure(values=[t(f"sort.{k}") for k in SORT_KEYS])
        self.cb_sort.set(t(f"sort.{self.v_sort.get()}"))
        # 输出类型 / 性能档位下拉：同样先写 values 再回显（档位文案含线程数）
        self.cb_kind.configure(values=[t(f"kind.{k}") for k in KIND_VALUES])
        self.cb_kind.set(t(f"kind.{self.v_kind.get()}"))
        self.cb_gear.configure(values=self._gear_labels())
        self.cb_gear.set(self._gear_label(self.v_gear.get()))
        # 网格里的视频角标是 Canvas 图元，文案只在新建时设过，需显式重设
        for cell in self.cell_pool:
            if cell.get("tag_txt") is not None:
                self._canvas_cfg(cell, "tag_txt", text=t("cell.video_tag"))
        self._sync_more_button()           # 「更多设置 / 收起设置」
        self.log_drawer.sync_button()      # 日志抽屉按钮
        self.l_empty.set_text(
            title=t("cache.empty_title"), desc=t("cache.empty_desc"),
            action=t("cache.empty_action"))
        self.update_count()                # 计数 + 主按钮 + 视图概览

    # ---------- 数据源设置（侧边栏）----------
    def _build_source(self, parent) -> None:
        """数据源与扫描：最高频的主流程，放在侧栏最上方。"""
        wrap = ttk.Frame(parent, style="Panel.TFrame")
        wrap.pack(fill="x")
        self._T(ttk.Label(wrap, style="Sub.TLabel"),
                "cache.setup.tdata_label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        row = ttk.Frame(wrap, style="Panel.TFrame")
        row.pack(fill="x", pady=(0, scale(self.root, 14)))
        # 先给右侧按钮预留空间，再让输入框吃掉剩余宽度；反过来会把按钮挤没
        self._T(PillButton(row, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_browse),
                "common.browse").pack(side="right", padx=(scale(self.root, 8), 0))
        self.e_tdata = ttk.Entry(row)
        self.e_tdata.pack(side="left", fill="x", expand=True)

        self._T(ttk.Label(wrap, style="Sub.TLabel"),
                "cache.setup.passcode_label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        self.e_pass = ttk.Entry(wrap, show="*")
        self.e_pass.pack(fill="x", pady=(0, scale(self.root, 6)))
        self._T(ttk.Label(wrap, style="Hint.TLabel",
                          wraplength=scale(self.root, SIDEBAR_CONTENT_W),
                          justify="left"), "cache.setup.hint").pack(
            anchor="w", pady=(0, scale(self.root, 16)))

        self.b_scan = self._T(
            PillButton(wrap, variant="primary", command=self.on_load),
            "cache.setup.scan_btn")
        self.b_scan.pack(fill="x", pady=(0, scale(self.root, 8)))
        self.b_reload = self._T(
            PillButton(wrap, variant="secondary", font_size=9, padx=12, pady=5,
                       command=self.on_reload), "cache.setup.rescan_btn")
        self.b_reload.pack(fill="x")

    def _build_view(self, parent) -> None:
        """筛选与排序：扫描后高频使用，放在高级设置之前。"""
        wrap = ttk.Frame(parent, style="Panel.TFrame")
        wrap.pack(fill="x")
        self._T(ttk.Label(wrap, style="Sub.TLabel"),
                "cache.toolbar.export_label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        self.v_kind = tk.StringVar(value="all")
        self.cb_kind = ttk.Combobox(wrap, state="readonly",
                                    values=[t(f"kind.{k}") for k in KIND_VALUES])
        self.cb_kind.set(t("kind.all"))
        self.cb_kind.pack(fill="x", pady=(0, scale(self.root, 14)))
        self.cb_kind.bind("<<ComboboxSelected>>", lambda e: self.on_kind_change())

        self._T(ttk.Label(wrap, style="Sub.TLabel"),
                "cache.toolbar.sort_label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        self.v_sort = tk.StringVar(value="date_desc")
        self.cb_sort = ttk.Combobox(
            wrap, state="readonly",
            values=[t(f"sort.{k}") for k in SORT_KEYS],
        )
        self.cb_sort.set(t("sort.date_desc"))
        self.cb_sort.pack(fill="x")
        self.cb_sort.bind("<<ComboboxSelected>>", lambda e: self.on_sort_change())

    def _build_advanced(self, parent) -> None:
        """高级设置：低频项默认收起，避免挤占首屏。"""
        wrap = ttk.Frame(parent, style="Panel.TFrame")
        wrap.pack(fill="x")
        self._more_open = False
        self.b_more_settings = PillButton(
            wrap, variant="ghost", font_size=9, padx=0, pady=4,
            command=self._toggle_more)
        self.b_more_settings.pack(anchor="w")
        self.more_frame = ttk.Frame(wrap, style="Panel.TFrame")
        self._build_more_settings(self.more_frame)
        self._sync_more_button()

    def _build_more_settings(self, parent) -> None:
        """高级项：扫描格式、性能档位、保存命名/去重与维护。"""
        self._T(ttk.Label(parent, style="Sub.TLabel"),
                "cache.setup.formats_label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        fmt = ttk.Frame(parent, style="Panel.TFrame")
        fmt.pack(fill="x", pady=(0, scale(self.root, 16)))
        # 「全选」框：三态显示（全选 "1" / 半选 "" / 全不选 "0"），随各格式勾选实时同步。
        # ttk::checkbutton 在 Tk 8.6 不支持三态，故这一个用经典 tk.Checkbutton。
        self.v_all = tk.StringVar(value="1")
        self.cb_all = self._T(
            tk.Checkbutton(fmt, variable=self.v_all, onvalue="1", offvalue="0",
                           tristatevalue="", command=self.on_toggle_all,
                           bg=PANEL, fg=FG, activebackground=PANEL,
                           activeforeground=FG, selectcolor=FIELD,
                           font=(FONT, 9), highlightthickness=0, bd=0,
                           relief="flat"),
            "common.select_all")
        self.cb_all.grid(row=0, column=0, columnspan=3, sticky="w",
                         pady=(0, scale(self.root, 4)))
        self.v_formats: dict[str, tk.BooleanVar] = {}
        for i, ext in enumerate(FORMATS):
            var = tk.BooleanVar(value=True)
            ttk.Checkbutton(fmt, text=ext.lstrip("."), variable=var,
                            style="TCheckbutton").grid(
                row=1 + i // 3, column=i % 3, sticky="w",
                padx=(0, scale(self.root, 10)), pady=scale(self.root, 1))
            self.v_formats[ext] = var
            var.trace_add("write", self._sync_all_state)   # 单个变更 → 同步全选框

        self._T(ttk.Label(parent, style="Sub.TLabel"),
                "cache.toolbar.gear_label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        self.v_gear = tk.StringVar(value="balanced")
        self.cb_gear = ttk.Combobox(parent, state="readonly",
                                    values=self._gear_labels())
        self.cb_gear.set(self._gear_label("balanced"))
        self.cb_gear.pack(fill="x", pady=(0, scale(self.root, 16)))
        self.cb_gear.bind("<<ComboboxSelected>>", lambda e: self.on_gear_change())

        self.v_bydate = tk.BooleanVar(value=False)
        self.cb_bydate = self._T(
            ttk.Checkbutton(parent, variable=self.v_bydate,
                            style="TCheckbutton"),
            "cache.bottom.bydate")
        self.cb_bydate.pack(anchor="w", pady=(0, scale(self.root, 14)))

        self._T(ttk.Label(parent, style="Sub.TLabel"),
                "cache.naming.label").pack(
            anchor="w", pady=(0, scale(self.root, 6)))
        self.e_name_tpl = ttk.Entry(parent)
        self.e_name_tpl.pack(fill="x", pady=(0, scale(self.root, 4)))
        self._T(ttk.Label(parent, style="Hint.TLabel",
                          wraplength=scale(self.root, SIDEBAR_CONTENT_W),
                          justify="left"),
                "cache.naming.hint").pack(
            anchor="w", pady=(0, scale(self.root, 14)))

        self.v_dedupe = tk.BooleanVar(value=True)
        self.cb_dedupe = self._T(
            ttk.Checkbutton(parent, variable=self.v_dedupe,
                            style="TCheckbutton"),
            "dedupe.label")
        self.cb_dedupe.pack(anchor="w", pady=(0, scale(self.root, 16)))

        ttk.Frame(parent, style="Sep.TFrame", height=1).pack(
            fill="x", pady=(0, scale(self.root, 12)))
        self.b_clean = self._T(
            PillButton(parent, variant="secondary", font_size=9, padx=12, pady=5,
                       command=self.on_clean_cache), "cache.setup.clean_btn")
        self.b_clean.pack(fill="x")

    def _toggle_more(self) -> None:
        self._more_open = not self._more_open
        if self._more_open:
            self.more_frame.pack(fill="x", pady=(scale(self.root, 10), 0))
        else:
            self.more_frame.pack_forget()
        self._sync_more_button()

    def _sync_more_button(self) -> None:
        key = "cache.advanced.hide" if self._more_open else "cache.advanced.show"
        self.b_more_settings.configure(text=t(key))

    # ---------- 命令栏（搜索 + 视图概览）----------
    def _build_commandbar(self, parent) -> None:
        # 第 1 行：日志/报告（左）+ 视图概览（右）
        row = ttk.Frame(parent, style="Panel.TFrame")
        row.pack(fill="x")
        self.command_row = row
        self.log_drawer = LogDrawer(self, self.shell.logbar, row)
        self.b_report = self._T(
            PillButton(row, variant="secondary", font_size=9, padx=12, pady=5,
                       state="disabled", command=self.on_view_report),
            "report.view")
        self.b_report.pack(side="left", padx=(6, 0))
        # 视图概览从操作条移到命令栏，底部只留选择与保存
        self.l_overview = ttk.Label(row, text="", style="Status.TLabel", anchor="e")
        self.l_overview.pack(side="right")

        # 第 2 行：关键字搜索；清除按钮紧贴输入框右侧，不再漂到行尾
        srow = ttk.Frame(parent, style="Panel.TFrame")
        srow.pack(fill="x", pady=(6, 0))
        self._T(ttk.Label(srow, style="Sub.TLabel", width=10, anchor="w"),
                "cache.toolbar.search_label").pack(side="left")
        self._T(PillButton(srow, variant="ghost", font_size=9,
                           padx=10, pady=5, command=self.on_clear_search),
                "cache.toolbar.clear_search").pack(side="right")
        self.e_search = ttk.Entry(srow)
        self.e_search.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.e_search.bind("<KeyRelease>", self._on_search_key)

        # 第 3 行：筛选表达式（与上一行同一标签列宽，输入框左对齐）
        frow = ttk.Frame(parent, style="Panel.TFrame")
        frow.pack(fill="x", pady=(6, 0))
        self._T(ttk.Label(frow, style="Sub.TLabel", width=10, anchor="w"),
                "filter.label").pack(side="left")
        self.e_filter = ttk.Entry(frow)
        self.e_filter.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.e_filter.bind("<Return>", lambda e: self.on_filter_apply())
        self._T(PillButton(frow, variant="ghost", font_size=9, padx=10, pady=5,
                           command=self.on_filter_apply),
                "filter.apply").pack(side="right")
        self._T(ttk.Label(parent, style="Hint.TLabel",
                          wraplength=scale(self.root, 600), justify="left"),
                "filter.hint").pack(anchor="w", pady=(2, 0))

    # ---------- 性能档位 ----------
    def _gear_workers(self, key: str) -> int:
        """档位内部键 → 后台工作线程数（保守 1 / 均衡 推荐 / 极速 满核）。

        低配钳制（核数未知 → 1；内存 <4GB 时极速不跑满核）见 ``ui_kit.gear_workers``，
        避免低配置设备因线程设置过高出现运行异常。
        """
        return gear_workers(key, self.hw, self.hw_rec)

    def _gear_label(self, key: str) -> str:
        """档位内部键 → 当前语言下的下拉文案（含线程数）。"""
        return t(f"gear.{key}", n=self._gear_workers(key))

    def _gear_labels(self) -> list[str]:
        """三档的下拉文案列表，顺序与 GEAR_KEYS 一致。"""
        return [self._gear_label(k) for k in GEAR_KEYS]

    def on_gear_change(self) -> None:
        """性能档位下拉：记住选择，空闲时立即按新线程数重建工作线程池。"""
        idx = self.cb_gear.current()
        if 0 <= idx < len(GEAR_KEYS):
            self.v_gear.set(GEAR_KEYS[idx])
        save_config({"gear": self.v_gear.get()})
        if not self.busy:
            self._apply_gear()

    def _apply_gear(self) -> None:
        """按当前档位重建后台工作线程池（旧的整体关停，已排队的取消）。

        关键：被取消的排队任务**不会投递结果**，其下标会永久留在
        ``thumb_pending`` 里；而 ``_thumb_for`` 见到 ``idx in thumb_pending``
        就不再重新请求——这些格子会一直停在占位图/空白。因此在关停旧池后，
        统一释放旧池占用的待载下标，并按当前可见区在新池上重新请求
        （可见格子立即重发，不可见的等滚到时再发）。
        """
        old = self.pool
        self.pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._gear_workers(self.v_gear.get()))
        if old is not None:
            try:
                old.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            # 旧池的排队任务此刻已取消、运行中的也会自行投递结果；
            # 无论哪种，其下标都由下面的 refresh_view 在当前新池上重新认领。
            if self.thumb_pending:
                self.thumb_pending.clear()
                self.refresh_view()

    def on_sort_change(self) -> None:
        """下拉选择 → 映射回内部键（文案随语言变，逻辑只看键）。"""
        idx = self.cb_sort.current()
        if 0 <= idx < len(SORT_KEYS):
            self.v_sort.set(SORT_KEYS[idx])
        elif self.v_sort.get() not in SORT_KEYS:
            self.v_sort.set("date_desc")
        self.on_filter_change()

    def on_kind_change(self) -> None:
        """导出内容下拉：切换预览显示与导出的范围（数据已扫过时即时生效）。

        扫描范围由上方「输出类型」的格式勾选决定，与本下拉解耦。
        """
        idx = self.cb_kind.current()
        if 0 <= idx < len(KIND_VALUES):
            self.v_kind.set(KIND_VALUES[idx])
        self.on_filter_change()

    # ---------- 输出类型（扫描格式）----------
    def _sync_all_state(self, *_args) -> None:
        """按各格式的勾选情况，把「全选」框同步为 全选 / 半选 / 全不选。

        由每个格式的 BooleanVar 的 write 追踪调用，因此**实时生效**，无需重启任务。
        """
        values = [var.get() for var in self.v_formats.values()]
        if all(values):
            self.v_all.set("1")
        elif any(values):
            self.v_all.set("")       # 半选（部分勾选）
        else:
            self.v_all.set("0")

    def on_toggle_all(self) -> None:
        """点「全选」：一键勾选/取消勾选所有扫描类型。

        意图按**各格式当前是否已全选**决定（不依赖控件点击后被 Tk 改写的变量值），
        因此三态只是"显示"，点击始终是干脆的切换。
        """
        target = not all(var.get() for var in self.v_formats.values())
        for var in self.v_formats.values():
            var.set(target)
        self._sync_all_state()

    # ---------- 底部操作条 ----------
    def _build_bottombar(self, parent) -> None:
        wrap = ttk.Frame(parent, style="Panel.TFrame")
        wrap.pack(fill="x")

        # 第一行：保存目标（与 API 模式操作条第 1 行同一版式）
        r1 = ttk.Frame(wrap, style="Panel.TFrame")
        r1.pack(fill="x")
        self._T(ttk.Label(r1, style="Sub.TLabel", width=14),
                "cache.bottom.out_label").pack(side="left")
        # 右侧按钮先 pack，避免输入框 expand 时把它们挤窄
        self.b_open = self._T(
            PillButton(r1, variant="secondary", font_size=9,
                       padx=12, pady=5, command=self.on_open_dir),
            "common.open_dir")
        self.b_open.pack(side="right")
        self._T(PillButton(r1, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_pick_out),
                "common.browse").pack(side="right", padx=(0, 8))
        self.e_out = ttk.Entry(r1)
        self.e_out.pack(side="left", fill="x", expand=True, padx=(8, 8))

        # 第二行：计数 + 选择操作（左）｜按日期分文件夹 + 主按钮 + 取消（右）
        r2 = ttk.Frame(wrap, style="Panel.TFrame")
        r2.pack(fill="x", pady=(8, 0))
        # l_count / b_save 的文本由 update_count() 拥有，故用 t() 设初值但不登记
        self.l_count = ttk.Label(r2, text=t("common.count_none"),
                                 style="Count.TLabel")
        self.l_count.pack(side="left", padx=(0, 10))
        self._T(PillButton(r2, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_select_all),
                "common.select_all").pack(side="left", padx=(0, 6))
        self._T(PillButton(r2, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_invert),
                "common.invert").pack(side="left", padx=(0, 6))
        self._T(PillButton(r2, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_clear_sel),
                "common.clear_sel").pack(side="left")
        # 右侧：主按钮；取消按钮只在扫描/保存进行时临时出现
        self.b_cancel = self._T(
            PillButton(r2, variant="secondary", font_size=9, padx=12, pady=5,
                       state="disabled", command=self.on_cancel),
            "common.cancel")
        self.b_save = PillButton(r2, text=t("cache.bottom.save_none"),
                                 variant="primary", state="disabled",
                                 command=self.on_save)
        self.b_save.pack(side="right")

    def _build_grid(self, parent) -> None:
        parent.pack(fill="both", expand=True)
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0)
        vbar = ttk.Scrollbar(wrap, orient="vertical", command=self._on_scrollbar)
        self.canvas.configure(yscrollcommand=vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        vbar.pack(side="right", fill="y", padx=(6, 0))

        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Double-Button-1>", self._on_double_click)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._scroll_units(-3))
        self.canvas.bind("<Button-5>", lambda e: self._scroll_units(3))

        # 卡片绘制与虚拟化网格：与 API 模式共用同一份实现
        self.renderer = CardRenderer(self.canvas)
        self.grid = VirtualThumbGrid(
            self.canvas,
            card_w=CARD_W, card_h=CARD_H, gap=GAP, pad=PAD,
            create_cell=self._new_cell,
            place_cell=self._place_cell,
            hide_cell=self._hide_cell,
            get_slot=lambda cell: cell["slot"],
            set_slot=lambda cell, slot: cell.__setitem__("slot", slot),
            on_region=self._set_region,
        )

        # 空状态：图标 + 说明 + 真实主按钮（与 API 模式同一组件）
        self.l_empty = EmptyState(
            self.canvas, icon="grid",
            title=t("cache.empty_title"), desc=t("cache.empty_desc"),
            action=t("cache.empty_action"), command=self.on_load)
        self._empty_shown = False
        self._update_empty_hint()
        self.bind_grid_keys()

    def _show_progress(self, value: float | None = None) -> None:
        """显示进度条（并可选设值）。"""
        if not self._pb_visible:
            self.pb.pack(side="left", fill="x", expand=True, padx=(0, 10))
            self._pb_visible = True
        if value is not None:
            self.pb.configure(value=value)

    def _hide_progress(self) -> None:
        """隐藏进度条，回到干净的状态栏。"""
        if self._pb_visible:
            self.pb.pack_forget()
            self._pb_visible = False

    def _on_search_key(self, event) -> None:
        """搜索框输入防抖：停顿 300ms 再过滤，避免每个字符都重建网格。"""
        if event.keysym in ("Return", "Escape"):
            return
        if self._search_job is not None:
            self.root.after_cancel(self._search_job)
        self._search_job = self.root.after(300, self._apply_search)

    def _apply_search(self) -> None:
        self._search_job = None
        self.on_filter_change()

    def on_clear_search(self) -> None:
        self.e_search.delete(0, "end")
        self.on_filter_change()

    @staticmethod
    def _default_tdata() -> str:
        """探测 tdata 默认位置（跨平台，不硬编码盘符）。

        顺序：Telegram 官方默认路径 → 便携版常见位置（程序旁 / 各盘根）。
        找不到就返回空字符串，由用户手动选择。

        不依赖实例状态，故为静态方法——这样无 GUI 也能直接测试它。
        """
        cands: list[Path] = []
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA")
            if appdata:
                cands.append(Path(appdata) / "Telegram Desktop" / "tdata")
        elif sys.platform == "darwin":
            cands.append(Path.home() / "Library" / "Application Support"
                         / "Telegram Desktop" / "tdata")
        else:
            cands.append(Path.home() / ".local" / "share" / "TelegramDesktop" / "tdata")
        # 便携版：Telegram.exe 旁边的 tdata（可能在任何盘）
        for anchor in (HERE, HERE.parent):
            cands.append(anchor / "tdata")
        for drive in ("C:", "D:", "E:", "F:"):
            cands.append(Path(f"{drive}/Telegram/tdata"))
        for c in cands:
            try:
                if c.is_dir():
                    return str(c)
            except OSError:
                continue
        return ""

    @staticmethod
    def _migrate_sort(value: str) -> str:
        """旧配置里存的是中文排序文案；迁移为内部键（已是键则原样返回）。"""
        if value in SORT_KEYS:
            return value
        return _LEGACY_SORT.get(value, "date_desc")

    def _load_config(self) -> None:
        cfg = load_config()
        tdata = cfg.get("tdata") or ""
        if not tdata:
            tdata = self._default_tdata()
        self.e_tdata.delete(0, "end")
        self.e_tdata.insert(0, tdata)

        out = cfg.get("out_dir") or str(EXPORT_DIR)
        self.e_out.delete(0, "end")
        self.e_out.insert(0, out)
        if cfg.get("kind") in KIND_VALUES:
            self.v_kind.set(cfg["kind"])
        if cfg.get("sort"):
            self.v_sort.set(self._migrate_sort(str(cfg["sort"])))
        # 输出类型（扫描格式）：按保存的列表回填；缺失/为空则维持默认全勾
        saved_fmts = cfg.get("formats")
        if isinstance(saved_fmts, (list, tuple)):
            keep = [e for e in FORMATS if e in saved_fmts]
            if keep:
                for ext, var in self.v_formats.items():
                    var.set(ext in keep)
        # 性能档位：**启动时按硬件检测结果自动匹配**——无有效保存值时用推荐档
        # （均衡=推荐线程数）；保存值仍经 ui_kit.gear_workers 的低配钳制，
        # 避免低配设备因线程设置过高出现运行异常。
        if cfg.get("gear") in GEAR_KEYS:
            self.v_gear.set(cfg["gear"])
        # 下拉回显当前键对应的文案（语言切换时由 retranslate 重设）
        self.cb_kind.set(t(f"kind.{self.v_kind.get()}"))
        self.cb_sort.set(t(f"sort.{self.v_sort.get()}"))
        self.cb_gear.set(self._gear_label(self.v_gear.get()))
        self._apply_gear()           # 先建好工作线程池（此前为 None），供缩略图加载用
        if cfg.get("by_date") is not None:
            self.v_bydate.set(bool(cfg["by_date"]))
        tpl = cfg.get("name_template")
        if isinstance(tpl, str) and tpl:
            self.e_name_tpl.delete(0, "end")
            self.e_name_tpl.insert(0, tpl)
        saved_filter = cfg.get("filter")
        if isinstance(saved_filter, str) and saved_filter.strip():
            self.e_filter.delete(0, "end")
            self.e_filter.insert(0, saved_filter)
            try:
                self._query = parse_filter(saved_filter)
            except FilterError:
                self._query = None      # 旧配置损坏时静默忽略，界面仍可用
        if cfg.get("dedupe") is not None:
            self.v_dedupe.set(bool(cfg["dedupe"]))

    # ------------------------- 读取 -------------------------
    def on_browse(self) -> None:
        """选择 tdata 目录并回填到输入框。"""
        chosen = filedialog.askdirectory(initialdir=self.e_tdata.get() or str(HERE))
        if chosen:
            self.e_tdata.delete(0, "end")
            self.e_tdata.insert(0, chosen)

    def on_load(self) -> None:
        """开始扫描：**用户显式触发**，按勾选的「输出类型」限定格式后后台解密/索引。

        不再在打开时自动读取——全量解密与出缩略图是最重的一步，交由用户点击触发；
        只处理已勾选的格式（未勾选的格式嗅探后早停，不付出解密/缩略图开销）。
        """
        if self.busy:
            return
        raw = self.e_tdata.get().strip()
        tdata = Path(raw)
        if not raw or not tdata.is_dir():
            messagebox.showwarning(_app_title(), t("cache.dialog.no_tdata"))
            return
        selected = tuple(ext for ext, var in self.v_formats.items() if var.get())
        if not selected:
            messagebox.showwarning(_app_title(), t("cache.dialog.need_format"))
            return
        self.busy = True
        self.cancel.clear()
        self.set_busy(True)
        self._reset_grid_data()
        self._apply_gear()           # 档位若在忙碌时改过，这里生效
        passcode = self.e_pass.get()
        exts = None if len(selected) == len(FORMATS) else selected   # 全勾=不过滤
        workers = self._gear_workers(self.v_gear.get())   # 性能档位真正作用于扫描
        t0 = time.time()

        def work():
            try:
                entries, stats = load_cache(
                    tdata, passcode,
                    progress_cb=lambda i, tot: self.ui_q.put(("load_progress", i, tot)),
                    cancel_event=self.cancel,
                    exts=exts,
                    workers=workers,
                )
                self.ui_q.put(("load_done", tdata, entries, stats, passcode, time.time() - t0))
            except cs.PasscodeRequiredError as exc:
                # 只传语言键，由主线程渲染，避免工作线程在切换语言瞬间取到半新状态
                self.ui_q.put(("load_error", "cache.dialog.need_passcode_title", str(exc)))
            except cs.WrongPasscodeError as exc:
                self.ui_q.put(("load_error", "cache.dialog.wrong_passcode_title", str(exc)))
            except cs.UnsupportedPasscodeError as exc:
                self.ui_q.put(("load_error", "cache.dialog.unsupported_passcode_title",
                               str(exc)))
            except cs.CacheError as exc:
                self.ui_q.put(("load_error", "cache.dialog.load_failed_title", str(exc)))
            except Exception as exc:  # pragma: no cover
                self.ui_q.put(("load_error", "cache.dialog.load_failed_title",
                               f"{exc.__class__.__name__}: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    def on_reload(self) -> None:
        """丢弃索引并重新扫描。

        注意：必须先判 busy 再删索引——否则读取过程中点「重新扫描」会把索引
        删掉却因 on_load 提前返回而不重扫，索引凭空丢失。
        """
        if self.busy:
            return
        try:
            INDEX_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        self.on_load()

    def on_clean_cache(self) -> None:
        """清理本地缓存（缩略图 / 索引 / 抽帧临时文件），回收磁盘空间。

        只删这些**会自动重建**的产物，绝不碰 tdata、也不碰你保存出来的媒体。
        统计与删除都放到后台线程，避免缩略图很多或位于网络盘时卡住界面。
        """
        if self.busy:
            return
        self.busy = True
        self.set_busy(True, show_cancel=False)

        def measure() -> None:
            try:
                self.ui_q.put(("clean_size", cache_bytes()))
            except Exception as exc:
                self.ui_q.put(("clean_failed", f"{exc.__class__.__name__}: {exc}"))

        threading.Thread(target=measure, daemon=True).start()

    def _msg_clean_size(self, msg: tuple) -> None:
        """后台统计完成：确认后再启动删除。"""
        _, size = msg
        if size <= 0:
            self.busy = False
            self.set_busy(False)
            messagebox.showinfo(_app_title(), t("cache.dialog.clean_nothing"))
            return
        if not messagebox.askyesno(
            _app_title(), t("cache.dialog.confirm_clean", size=human_size(size))
        ):
            self.busy = False
            self.set_busy(False)
            return

        def work() -> None:
            try:
                self.ui_q.put(("clean_done", clean_cache(size)))
            except Exception as exc:
                self.ui_q.put(("clean_failed", f"{exc.__class__.__name__}: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    def _msg_clean_done(self, msg: tuple) -> None:
        """缓存删除完成：复位状态并刷新可见区。"""
        _, freed = msg
        self.busy = False
        self.set_busy(False)
        # 顺序很关键：先隐藏图元（解除 Canvas 对 Tk 图像的引用）再丢弃内存缩略图，
        # 反了会留下悬空引用，之后 itemconfigure 会持续报 image doesn't exist。
        self.grid.clear()  # type: ignore[union-attr]
        self.thumb_mem.clear()
        self._viewer_images.clear()
        self.thumb_pending.clear()
        self.thumb_failed.clear()
        self.thumbs_ready = 0
        self.refresh_view()          # 可见区按需重新生成缩略图
        self.set_status("cache.status.cleaned", size=human_size(freed))

    def _msg_clean_failed(self, msg: tuple) -> None:
        """缓存清理失败：复位状态并显示原因。"""
        _, detail = msg
        self.busy = False
        self.set_busy(False)
        messagebox.showerror(_app_title(), detail)

    def _reset_grid_data(self) -> None:
        """清空网格与缩略图内存（不删磁盘缓存）。"""
        self.all_items = []
        self.items = []
        self.selected.clear()
        self._viewer_images.clear()      # 重新扫描后旧原图缓存不再有意义
        self.thumb_mem.clear()
        self.thumb_pending.clear()
        self.thumb_failed.clear()
        self._clear_photo_queue()        # 在途结果属于旧列表，直接丢弃
        self.grid.clear()                # type: ignore[union-attr]
        self.thumbs_ready = 0
        self.hover_slot = None
        self.focus.clear()
        self.last_click = None            # 列表已被清空：旧下标不再有效
        self._last_scrollregion = None
        self.canvas.configure(scrollregion=(0, 0, 0, 0))
        self.canvas.yview_moveto(0)
        self.update_count()

    # ------------------------- 筛选 -------------------------
    def on_filter_apply(self) -> None:
        """解析并应用筛选表达式；非法表达式提示原因且保持原条件。"""
        text = self.e_filter.get().strip()
        try:
            query = parse_filter(text)
        except FilterError as exc:
            messagebox.showwarning(_app_title(), filter_error_text(exc))
            return
        self._query = query
        save_config({"filter": text})
        self.on_filter_change()

    def on_filter_change(self) -> None:
        """筛选/排序变化后重建视图：清空选中与缩略图缓存并回到顶部。"""
        self.apply_filter_sort()
        self.selected.clear()
        self.thumb_mem.clear()
        self.thumb_pending.clear()
        self.thumb_failed.clear()
        self._clear_photo_queue()        # 列表已换，在途结果按下标回传不再有效
        self.hover_slot = None
        self.focus.clear()
        self._last_scrollregion = None
        self.canvas.yview_moveto(0)
        self.refresh_view()
        self.update_count()

    def apply_filter_sort(self) -> None:
        """按类型、搜索词、排序**内部键**生成当前视图列表 self.items。

        排序只看 SORT_KEYS 里的键，与下拉框显示的语言文案无关。
        """
        kind = self.v_kind.get()
        if kind == "image":
            items = [it for it in self.all_items if it.kind == "image"]
        elif kind == "video":
            items = [it for it in self.all_items if it.kind == "video"]
        else:
            items = list(self.all_items)

        kw = self.e_search.get().strip().lower()
        if kw:
            items = [it for it in items if kw in it.name.lower() or kw in it.entry.rel.lower()]

        if self._query is not None:
            items = [
                it for it in items
                if self._query.matches(
                    size=it.size, when=datetime.fromtimestamp(it.mtime),
                    kind=it.kind, ext=it.entry.ext, name=it.name)
            ]

        sort = self.v_sort.get()
        if sort == "date_desc":
            items.sort(key=lambda x: x.mtime, reverse=True)
        elif sort == "date_asc":
            items.sort(key=lambda x: x.mtime)
        elif sort == "size_desc":
            items.sort(key=lambda x: x.size, reverse=True)
        elif sort == "size_asc":
            items.sort(key=lambda x: x.size)
        else:
            items.sort(key=lambda x: (x.entry.label, x.entry.rel))
        self.items = items
        # 列表一旦被换掉，``last_click`` 记的**旧下标**就不再代表同一条媒体（条数还可能
        # 变少）；这里一律作废，避免 Shift 连选按旧下标越界取 ``self.items[i]``
        # （``_on_click`` 另有上界钳制兜底）。
        self.last_click = None

    # ------------------------- 虚拟化渲染 -------------------------
    def _on_canvas_configure(self, event) -> None:
        self._schedule_refresh()

    def _on_scrollbar(self, *args) -> None:
        """滚动条拖动：yview 之后刷新可视区。"""
        self.canvas.yview(*args)
        self._schedule_refresh()

    def _on_wheel(self, event) -> None:
        delta = -1 * int(event.delta / 120) if event.delta else 0
        if delta:
            self._scroll_units(delta * 3)

    def _scroll_units(self, units: int) -> None:
        self.canvas.yview_scroll(units, "units")
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        """合并高频滚动事件，每个 UI 周期最多刷一次。"""
        if self._suppress:
            return
        if self._refresh_job is not None:
            return
        self._refresh_job = self.root.after(16, self._do_refresh)

    def _do_refresh(self) -> None:
        self._refresh_job = None
        self.refresh_view()

    def refresh_view(self) -> None:
        """按当前滚动位置渲染可视区（复用图元，按需载入缩略图）。

        列数/居中/可见范围/滚动区全部交给共享的 ``VirtualThumbGrid``；卡片之间保留
        GAP 间隙，滚动时露出内容区底色形成分格。
        """
        self._update_empty_hint()
        self.focus.sync(len(self.items))
        if not self.items:
            self.grid.clear()  # type: ignore[union-attr]
            return

        cw = max(self.canvas.winfo_width(), 200)
        ch = max(self.canvas.winfo_height(), 200)
        self.grid.refresh(len(self.items), width=cw, height=ch)  # type: ignore[union-attr]
        self.columns = self.grid.columns  # type: ignore[union-attr]

    def _set_region(self, width: int, total_h: int) -> None:
        """仅在尺寸真正变化时改 scrollregion（避免每帧触发 <Configure> 回调）。"""
        region = (0, 0, width, total_h)
        if region == self._last_scrollregion:
            return
        self._suppress = True
        try:
            self.canvas.configure(scrollregion=region)
        finally:
            self._suppress = False
        self._last_scrollregion = region

    def _new_cell(self) -> dict:
        """新建一个单元格（一组 Canvas 图元），供虚拟化网格复用。"""
        cell: dict = {"slot": None}
        self.renderer.create(cell)  # type: ignore[union-attr]
        return cell

    def _acquire_cell(self) -> dict:
        """取一个空闲单元格（兼容旧调用；池子由 VirtualThumbGrid 管理）。"""
        return self.grid.acquire()  # type: ignore[union-attr]

    def _canvas_cfg(self, cell: dict, key: str, **kw) -> bool:
        """安全地配置 Canvas 图元（图像引用失效时重建后重试）。"""
        if self.renderer.configure(cell, key, **kw):  # type: ignore[union-attr]
            return True
        self.renderer.rebuild(cell)  # type: ignore[union-attr]
        return self.renderer.configure(cell, key, **kw)  # type: ignore[union-attr]

    def _hide_cell(self, cell: dict) -> None:
        """收起单元格：解除图像引用并隐藏全部图元，供池子复用。"""
        self.renderer.hide(cell)  # type: ignore[union-attr]
        cell["slot"] = None

    def _place_cell(self, cell: dict, idx: int, col: int, row: int) -> None:
        """把第 idx 项画到 (col,row) 格；复用已有图元，只改坐标与图像。"""
        it = self.items[idx]
        x = self.grid.x0 + col * self.grid.step_w  # type: ignore[union-attr]
        y = self.grid.pad + row * self.grid.step_h  # type: ignore[union-attr]
        rel = str(it.entry.rel)
        is_sel = rel in self.selected
        is_hover = (self.hover_slot == idx) and not is_sel
        info_date, info_size = info_parts(
            datetime.fromtimestamp(it.mtime), it.size)
        self.renderer.apply(  # type: ignore[union-attr]
            cell, x, y,
            selected=is_sel,
            hover=is_hover,
            focus=(idx == self.focus.index),
            photo=self._thumb_for(idx, it),
            kind=it.kind,
            info_date=info_date,
            info_size=info_size,
        )
        cell["slot"] = idx

    # ------------------------- 缩略图 -------------------------
    def _thumb_for(self, idx: int, it: MediaItem) -> ImageTk.PhotoImage | None:
        """取缩略图 PhotoImage。

        图片与视频都走后台生成（视频用 ffmpeg 抽首帧）；尚未生成完成的
        返回占位图（视频）或 None（图片），后续刷新会自动替换为真实画面。
        """
        photo = self.thumb_mem.get(idx)
        if photo is not None:
            self.thumb_mem.move_to_end(idx)
            return photo

        if idx in self.thumb_failed:
            # 确实提不出图：视频显示占位图，图片留空
            return self._video_placeholder() if it.kind == "video" else None

        if idx not in self.thumb_pending:
            self._request_thumb(idx, it)
        # 生成中：视频先给占位图（有内容比空着好），图片留空
        return self._video_placeholder() if it.kind == "video" else None

    def _video_placeholder(self) -> ImageTk.PhotoImage | None:
        """视频的灰色占位图（生成中或提帧失败时使用），只生成一次并复用。"""
        if self.video_ph is None:
            self.video_ph = self._make_video_placeholder()
        return self.video_ph

    def _make_video_placeholder(self) -> ImageTk.PhotoImage | None:
        try:
            return ImageTk.PhotoImage(ui_kit.round_corners(video_placeholder()))
        except Exception as exc:
            _log.warning("视频占位图转 Tk 图像失败：%s", exc)
            return None

    def _request_thumb(self, idx: int, it: MediaItem) -> None:
        """后台线程：优先读磁盘缩略图缓存；缺失则解密媒体并生成。

        视频需要整体解密后交给 ffmpeg 抽帧（缓存分片可能不完整，
        抽帧失败会回退到占位图）。
        """
        self.thumb_pending.add(idx)
        tp = cs.entry_thumb_path(THUMB_DIR, it.entry.thumb_key) if it.entry.thumb_key else None
        reader = self.reader
        kind = it.kind
        cache_path = it.entry.cache_path
        # 身份键：结果回传时用它校验。下标只代表"条目在**当时**列表里的位置"，
        # 列表一旦被筛选/排序/重扫换掉，同一个下标可能已经是另一条媒体。
        rel = str(it.entry.rel)

        def work():
            try:
                img = None
                if tp is not None and tp.exists():
                    with Image.open(tp) as im:
                        im.load()
                        img = ui_kit.oriented(im).convert("RGB")
                elif reader is not None:
                    if kind == "image":
                        data = reader.decrypt(cache_path)
                        img = cs.make_thumb(data, kind)
                    else:
                        # 视频抽帧需落临时文件（MP4 的 moov 常在尾部，
                        # 管道输入无法 seek）。这里直接消费分块解密流，
                        # 不把整份视频明文读进内存（大视频可达数百 MB）。
                        img = cs.make_video_thumb_from_chunks(
                            reader.iter_decrypted(cache_path), temp_dir=VIDEO_TMP_DIR)
                    if img is not None and tp is not None:
                        try:
                            tp.parent.mkdir(parents=True, exist_ok=True)
                            img.save(tp, "JPEG", quality=85)
                        except OSError:
                            pass
                self.photo_queue.put((idx, rel, img, kind))
            except cs.MediaTooLargeError as exc:
                # 明文超过上限、无法整份解密：占位图照旧，但留一条日志说明原因
                _log.warning("生成缩略图跳过（明文过大）：%s：%s", rel, exc)
                self.photo_queue.put((idx, rel, None, kind))
            except Exception as exc:
                _log.warning("生成缩略图失败：%s（%s）", rel, exc)
                self.photo_queue.put((idx, rel, None, kind))

        self.pool.submit(work)

    def _clear_photo_queue(self) -> None:
        """丢弃在途的缩略图结果。

        列表被筛选/排序/重扫换掉之后，旧请求的结果已无意义（而且按下标回传，
        贴上去就是"串图"）。早丢弃可以少做几次 PIL→PhotoImage 的转换，
        也避免在途的图对象占着内存。
        """
        while True:
            try:
                self.photo_queue.get_nowait()
            except queue.Empty:
                return

    def _drain_photos(self) -> bool:
        """主线程把后台读到的 PIL 图转成 PhotoImage（每周期限量）。

        结果按下标回传，因此**必须用身份键复核**：下标相同不等于同一条媒体
        （筛选、排序、重扫都会换掉 `self.items`）。不一致就整条丢弃——既不写
        `thumb_mem`（否则错的图会被长期记住），也不动 `thumb_pending`（那是
        新请求的pending）。
        """
        changed = False
        for _ in range(PHOTO_BATCH_PER_TICK):
            try:
                queued = self.photo_queue.get_nowait()
            except queue.Empty:
                break
            idx, rel, img, kind = queued
            if idx >= len(self.items) or str(self.items[idx].entry.rel) != rel:
                continue
            self.thumb_pending.discard(idx)
            if img is None:
                # 提取失败：视频仍显示占位图，图片留空
                self.thumb_failed.add(idx)
                continue
            try:
                self.thumb_mem[idx] = ImageTk.PhotoImage(
                    ui_kit.round_corners(img))
                self.thumb_mem.move_to_end(idx)
                self.thumbs_ready += 1
                changed = True
            except Exception as exc:
                # 静默吞掉会让"缩略图全都不显示"彻底无从排查（打包缺
                # PIL._tkinter_finder 就是这么被漏掉的），所以这里必须留痕。
                _log.warning("缩略图转 Tk 图像失败：%s（%s）", self.items[idx].entry.rel, exc)
                self.thumb_failed.add(idx)
        if changed:
            self._evict_thumbs()
        return changed

    def _evict_thumbs(self) -> None:
        """超出上限时淘汰不可见缩略图，避免内存膨胀。"""
        if len(self.thumb_mem) <= MAX_THUMBS_IN_MEM:
            return
        visible = set(self.cells_by_slot.keys())
        for key in list(self.thumb_mem.keys()):
            if len(self.thumb_mem) <= MAX_THUMBS_IN_MEM:
                break
            if key not in visible:
                del self.thumb_mem[key]

    # ------------------------- 交互 -------------------------
    def _slot_at(self, x: int, y: int) -> int | None:
        """把画布坐标映射到项目下标；落在间隙或网格外返回 None。"""
        return self.grid.slot_at(x, y, len(self.items))  # type: ignore[union-attr]

    def _paint_card(self, idx: int) -> None:
        """只更新某格卡片的底色/描边与徽标（悬停/移出用，不碰缩略图）。"""
        cell = self.cells_by_slot.get(idx)
        if cell is None or idx >= len(self.items):
            return
        is_sel = str(self.items[idx].entry.rel) in self.selected
        is_hover = (self.hover_slot == idx) and not is_sel
        if is_sel:
            fill, outline = CARD_SEL, ACCENT
        elif is_hover:
            fill, outline = CARD_HOVER, CARD_BORDER
        else:
            fill, outline = CARD, CARD_BORDER
        self.renderer.set_card(  # type: ignore[union-attr]
            cell, fill=fill, outline=outline, badge=is_sel,
            band=is_sel or is_hover, focus=(idx == self.focus.index))

    def _on_click(self, event) -> None:
        # 点击网格即把键盘焦点交给画布：方向键/空格随后可直接使用
        self.canvas.focus_set()
        idx = self._slot_at(event.x, event.y)
        if idx is None:
            self.focus.clear()
            self.refresh_view()
            return
        self.focus.set(idx, len(self.items))
        it = self.items[idx]
        rel = str(it.entry.rel)
        shift = bool(event.state & 0x0001)
        if shift and self.last_click is not None:
            lo, hi = sorted((self.last_click, idx))
            hi = min(hi, len(self.items) - 1)     # 兜底：锚点下标可能大于当前条数
            turn_on = rel not in self.selected
            for i in range(lo, hi + 1):
                r = str(self.items[i].entry.rel)
                if turn_on:
                    self.selected.add(r)
                else:
                    self.selected.discard(r)
        else:
            if rel in self.selected:
                self.selected.discard(rel)
            else:
                self.selected.add(rel)
        self.last_click = idx
        self.update_count()
        self.refresh_view()

    def _on_double_click(self, event) -> None:
        idx = self._slot_at(event.x, event.y)
        if idx is None:
            return
        self._open_viewer(idx)

    def _open_viewer(self, idx: int) -> None:
        """双击打开查看器：先看大图确认，再在查看器里保存。

        ``items`` 取当前筛选结果的**快照**：查看器打开期间主网格若因筛选/重扫
        变化，也不会让查看器里的下标指向另一条媒体。
        """
        if not 0 <= idx < len(self.items):
            return
        # 同一时刻只保留一个查看器（重复双击不会叠窗）
        previous, self.viewer = self.viewer, None
        if previous is not None:
            previous.close()
        snapshot = list(self.items)
        viewer_items = [
            ViewerItem(name=output_name(it, self.e_name_tpl.get().strip()),
                       kind=it.kind, size=it.size,
                       mtime=it.mtime, source=t("viewer.source_cache"))
            for it in snapshot
        ]
        holder: dict[str, MediaViewer] = {}

        def on_save(i: int) -> None:
            target = holder.get("viewer")
            self.export_item(
                snapshot[i],
                on_done=lambda ok, detail: self._notify_viewer_save(
                    target, ok, detail))

        viewer = MediaViewer(
            self.root, items=viewer_items, index=idx,
            loader=lambda i: self._viewer_load(snapshot[i]),
            on_save=on_save,
        )
        holder["viewer"] = viewer
        self.viewer = viewer

    @staticmethod
    def _notify_viewer_save(viewer: MediaViewer | None, ok: bool,
                            detail: str) -> None:
        """把单条导出的结果送回查看器（窗口可能已经关闭，需静默忽略）。"""
        if viewer is None:
            return
        try:
            if not viewer.winfo_exists():
                return
        except tk.TclError:
            return
        if ok:
            viewer.show_notice("viewer.saved",
                               name=Path(detail).name if detail else "")
        else:
            viewer.show_notice("viewer.save_failed", detail=detail)

    def _viewer_load(self, it: MediaItem) -> LoadResult:
        """查看器取图（工作线程）：优先内存缓存，再磁盘缩略图，最后解密原图。"""
        thumb = self._viewer_thumb(it)
        if it.kind == "video":
            # 视频不做内联解码：封面 + 提示，需要时由用户保存后外部播放
            return LoadResult(image=thumb, note_key="viewer.video_hint")
        cached = self._viewer_images.get(it.entry.rel)
        if cached is not None:
            return LoadResult(image=cached[0], original=True)
        reader = self.reader
        if reader is None:
            return self._viewer_fallback(thumb, "viewer.load_failed")
        try:
            data = reader.decrypt(it.entry.cache_path)
        except Exception as exc:
            _log.warning("查看器解密失败：%s（%s）", it.entry.rel, exc)
            return self._viewer_fallback(thumb, "viewer.load_failed")
        if len(data) > MAX_VIEW_BYTES:
            return self._viewer_fallback(thumb, "viewer.original_too_large")
        try:
            with Image.open(io.BytesIO(data)) as im:
                if im.width * im.height > MAX_VIEW_PIXELS:
                    return self._viewer_fallback(thumb, "viewer.original_too_large")
                im.load()
                img = ui_kit.oriented(im).convert("RGB")
                self._viewer_images.put(it.entry.rel, img, True)
                return LoadResult(image=img, original=True)
        except Exception as exc:
            _log.warning("查看器解码失败：%s（%s）", it.entry.rel, exc)
            return self._viewer_fallback(thumb, "viewer.load_failed")

    @staticmethod
    def _viewer_thumb(it: MediaItem) -> Image.Image | None:
        """读取已生成的磁盘缩略图（不存在或损坏时返回 None）。"""
        if not it.entry.thumb_key:
            return None
        tp = cs.entry_thumb_path(THUMB_DIR, it.entry.thumb_key)
        try:
            with Image.open(tp) as im:
                im.load()
                return ui_kit.oriented(im).convert("RGB")
        except Exception:
            return None

    @staticmethod
    def _viewer_fallback(thumb: Image.Image | None, key: str) -> LoadResult:
        """取不到原图时的回退：有缩略图就叠提示，没有就显示错误文案。"""
        if thumb is not None:
            return LoadResult(image=thumb, note_key=key)
        return LoadResult(error_key=key)

    # ---------- 键盘导航（GridNavMixin 的钩子）----------
    def _grid_toggle_focused(self) -> None:
        """空格：切换焦点条目的选中态（与单击同一套规则）。"""
        idx = self.focus.index
        if not 0 <= idx < len(self.items):
            return
        rel = str(self.items[idx].entry.rel)
        if rel in self.selected:
            self.selected.discard(rel)
        else:
            self.selected.add(rel)
        self.last_click = idx
        self.update_count()
        self.refresh_view()

    def _grid_open_focused(self) -> None:
        """回车：打开焦点条目的查看器。"""
        self._open_viewer(self.focus.index)

    def _grid_save(self) -> None:
        """Ctrl+S：保存已选条目；没有选中时保持安静（主按钮此时也是禁用的）。"""
        if self.selected:
            self.on_save()

    def _grid_refresh(self) -> None:
        self.refresh_view()

    def _on_motion(self, event) -> None:
        idx = self._slot_at(event.x, event.y)
        if idx == self.hover_slot:
            return
        prev, self.hover_slot = self.hover_slot, idx
        # 只重绘受影响的两格的**卡片底色/徽标**；缩略图与信息行保持不动。
        # （悬停若走整卡重绘，会重新依赖缩略图缓存，缓存一时缺失就会把已显示的
        #   图片盖掉；纯样式更新既不会闪图，也避免每次鼠标移动都重排整卡。）
        for target in (prev, idx):
            if target is not None:
                self._paint_card(target)
        if idx is not None and idx < len(self.items):
            it = self.items[idx]
            self.set_status(
                "cache.status.hover",
                name=output_name(it, self.e_name_tpl.get().strip()),
                size=human_size(it.size),
                time=f"{datetime.fromtimestamp(it.mtime):%Y-%m-%d %H:%M}",
                label=it.entry.label,
            )
        else:
            self.set_status("cache.status.default", n=self.thumbs_ready)

    def _on_leave(self, event) -> None:
        if self.hover_slot is not None:
            prev = self.hover_slot
            self.hover_slot = None
            self._paint_card(prev)
        self.set_status("cache.status.default", n=self.thumbs_ready)

    def export_item(self, it: MediaItem, *,
                    on_done: Callable[[bool, str], None] | None = None) -> None:
        """询问确认后把这一条**导出**到「保存到」目录。

        刻意不调用系统默认程序打开文件：实测某些机器的 shell 环境会让
        ShellExecute 崩溃或长时间卡住（见 CHANGELOG）。导出完成后只在状态栏
        给出完整路径，自行到该目录查看即可。

        同一时刻只允许一个导出在跑（连点会造成重复解密与并发写盘）。
        ``on_done(ok, detail)`` 可选：导出结束（成功或失败）后回调，
        供查看器在自己的窗口里显示保存结果。
        """
        if self.busy or self._exporting:
            return
        out = self.e_out.get().strip()
        if not out:
            messagebox.showwarning(_app_title(), t("cache.dialog.no_out_dir"))
            return
        name_template = self.e_name_tpl.get().strip()
        name = output_name(it, name_template)
        dedupe = DedupeIndex.load_default() if self.v_dedupe.get() else None
        if dedupe is not None and dedupe.is_known("cache", it.entry.rel, it.size):
            if not messagebox.askyesno(
                _app_title(), t("dedupe.confirm_single", out=out, name=name)
            ):
                return
        elif not messagebox.askyesno(
            _app_title(), t("cache.dialog.confirm_export", out=out, name=name)
        ):
            return
        self._exporting = True
        self._export_report = on_done
        tdata = Path(self.e_tdata.get().strip())
        passcode = self.e_pass.get()
        self.set_status("cache.status.exporting", name=name)

        def work():
            dest = None
            err = None
            report = SaveReport("cache")
            started = time.monotonic()
            try:
                dest = export_one(it, Path(out), tdata, passcode, reader=self.reader,
                                  name_template=name_template)
                size = digest = None
                try:
                    size = dest.stat().st_size
                    digest = SaveReport.sha256_file(dest)
                except OSError:
                    pass
                if dedupe is not None:
                    dedupe.record("cache", it.entry.rel, it.size, digest, name,
                                  output_path=str(dest))
                    dedupe.save()
                report.add(
                    str(it.entry.rel), name, "ok",
                    output_path=str(dest), size=size, sha256=digest,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            except Exception as exc:
                err = f"{exc.__class__.__name__}: {exc}"
                report.add(
                    str(it.entry.rel), name, "failed", error=err,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            finally:
                self._exporting = False

            try:
                report_path = (report.write(Path(out))
                               if report.has_issues else None)
            except OSError:
                report_path = None
            self.ui_q.put(("export", str(dest) if dest else None, err,
                           str(report_path) if report_path is not None else None))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------- 选择 -------------------------
    def on_select_all(self) -> None:
        """选中当前筛选结果里的全部条目（不改变筛选条件）。"""
        for it in self.items:
            self.selected.add(str(it.entry.rel))
        self.update_count()
        self.refresh_view()

    def on_invert(self) -> None:
        """反选：当前筛选结果里已选的取消、未选的选中。"""
        for it in self.items:
            rel = str(it.entry.rel)
            if rel in self.selected:
                self.selected.discard(rel)
            else:
                self.selected.add(rel)
        self.update_count()
        self.refresh_view()

    def on_clear_sel(self) -> None:
        """清空全部选中项。"""
        self.selected.clear()
        self.update_count()
        self.refresh_view()

    def update_count(self) -> None:
        """更新"已选"计数：底栏计数 + 主按钮文案 + 顶栏概览。

        只统计当前筛选列表里可见的选中项，避免"看不到却被选中"造成的困惑。
        """
        by_rel = {str(it.entry.rel): it for it in self.items}
        total = 0
        n = 0
        for rel in self.selected:
            it = by_rel.get(rel)
            if it is not None:
                total += it.size
                n += 1
        if n:
            self.l_count.configure(
                text=t("common.count_selected", n=n, size=human_size(total)))
            self.b_save.configure(text=t("cache.bottom.save_n", n=n))
        else:
            self.l_count.configure(text=t("common.count_none"))
            self.b_save.configure(text=t("cache.bottom.save_none"))
        self.b_save.configure(
            state="normal" if (n and not self.busy) else "disabled")
        self._update_overview()

    def _update_overview(self) -> None:
        """操作条显示当前视图概览（当前筛选下 显示 / 总数）。空列表时留空。"""
        if not self.all_items:
            self.l_overview.configure(text="")
            return
        self.l_overview.configure(
            text=t("common.view_overview", kind=t(f"kind.{self.v_kind.get()}"),
                   shown=len(self.items), total=len(self.all_items))
        )

    # ------------------------- 保存 -------------------------
    def on_pick_out(self) -> None:
        """选择保存目标目录并回填到输入框。"""
        chosen = filedialog.askdirectory(initialdir=self.e_out.get() or str(HERE))
        if chosen:
            self.e_out.delete(0, "end")
            self.e_out.insert(0, chosen)

    def on_open_dir(self) -> None:
        """用系统文件管理器打开「保存到」目录（移植自上游的打开目录逻辑）。

        路径不存在时提示先选目录；启动外部程序失败（本机可能对 shell open 受限）
        时不弹错，回退为把**绝对路径写入剪贴板**并在状态栏提示，保证不崩、可用。
        """
        path = Path(self.e_out.get().strip() or str(EXPORT_DIR))
        if not path.is_dir():
            messagebox.showwarning(_app_title(), t("cache.dialog.no_out_dir"))
            return
        if ui_kit.open_folder(path):
            self.set_status("cache.status.opened_dir", path=path)
        else:
            self._copy_path_fallback(path)

    def _copy_path_fallback(self, path: Path) -> None:
        """打开目录失败时的兜底：把绝对路径写入剪贴板并提示。"""
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(path))
        except tk.TclError:
            pass
        self.set_status("cache.status.path_copied", path=path)

    def on_cancel(self) -> None:
        """请求取消当前的扫描 / 保存（复用已有 ``self.cancel`` 事件）。

        取消机制（``load_cache`` / ``save_items`` 的 ``cancel_event``）一直存在，
        此前只是没有界面入口；这里补上，与 API 模式的「取消」按钮对齐。
        """
        self.cancel.set()
        self.set_status("common.cancel_req")

    def on_save(self) -> None:
        """保存选中项：二次确认后在后台线程解密写出到输出目录。"""
        if self.busy or self._exporting:
            return
        if not self.selected:
            messagebox.showinfo(_app_title(), t("cache.dialog.nothing_selected"))
            return
        out = self.e_out.get().strip()
        if not out:
            messagebox.showwarning(_app_title(), t("cache.dialog.no_out_dir"))
            return
        by_rel = {str(it.entry.rel): it for it in self.all_items}
        items = [by_rel[r] for r in self.selected if r in by_rel]
        if not items:
            return
        total_size = sum(it.size for it in items)
        msg = t("cache.dialog.confirm_save", n=len(items), size=human_size(total_size),
                out=out,
                by_date=t("cache.dialog.confirm_save_bydate") if self.v_bydate.get() else "")
        # 超过 MAX_DECRYPT_BYTES 的条目无法整份解密、保存时必然失败——在确认框里**先说清**，
        # 免得用户把它当成"静默失败"去翻日志（LOG-1）。
        oversized = sum(1 for it in items if it.size > cs.MAX_DECRYPT_BYTES)
        if oversized:
            msg += "\n\n" + t("cache.dialog.too_large_warn", n=oversized,
                              size=human_size(cs.MAX_DECRYPT_BYTES))
        if not messagebox.askyesno(_app_title(), msg):
            return
        self._start_save(items)

    def _start_save(self, items: list[MediaItem]) -> None:
        """启动一次批量保存；on_save 与报告窗口的失败重试共用。"""
        if self.busy or self._exporting or not items:
            return
        out = self.e_out.get().strip()
        if not out:
            messagebox.showwarning(_app_title(), t("cache.dialog.no_out_dir"))
            return
        tdata = Path(self.e_tdata.get().strip())
        passcode = self.e_pass.get()
        by_date = bool(self.v_bydate.get())
        name_template = self.e_name_tpl.get().strip()
        dedupe = DedupeIndex.load_default() if self.v_dedupe.get() else None
        skip_known = False
        if dedupe is not None:
            known = sum(1 for it in items
                        if dedupe.is_known("cache", it.entry.rel, it.size))
            if known:
                skip_known = messagebox.askyesno(
                    _app_title(), t("dedupe.confirm", n=known, total=len(items)))
        self.busy = True
        self.set_busy(True)
        self._show_progress(0)
        self.cancel.clear()
        report = SaveReport("cache")

        def work():
            try:
                reader = self.reader or cs.get_reader(tdata, passcode)
                ok, fail = save_items(
                    items, Path(out), tdata, passcode, by_date=by_date,
                    progress_cb=lambda d, tot, n: self.ui_q.put(("save_progress", d, tot, n)),
                    cancel_event=self.cancel, reader=reader, report=report,
                    name_template=name_template, dedupe=dedupe,
                    skip_known=skip_known,
                )
                try:
                    report_path = (report.write(Path(out))
                                   if report.has_issues else None)
                except OSError:
                    report_path = None
                self.ui_q.put(("save_done", Path(out), ok, fail,
                               str(report_path) if report_path is not None else None,
                               report.skipped_count))
            except Exception as exc:  # pragma: no cover
                # 只报错即可：load_error 分支已复位 busy，再补一条 save_done
                # 会导致连弹两个对话框（且后者用成功文案）。
                self.ui_q.put(("load_error", "cache.dialog.save_failed_title",
                               f"{exc.__class__.__name__}: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------- 主循环 -------------------------
    def _pump(self) -> None:
        """定期排空消息队列并推进缩略图加载。

        单条消息处理失败绝不能中断轮询本身——否则 after 链断开，界面会永久假死、
        busy 卡住、队列持续堆积。
        """
        while True:
            try:
                msg = self.ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(msg)
            except Exception:
                traceback.print_exc()
        try:
            if self._drain_photos():
                self.refresh_view()
        except Exception:
            traceback.print_exc()
        self._pump_job = self.root.after(PUMP_MS, self._pump)

    def _msg_load_progress(self, msg: tuple) -> None:
        """索引进度：更新进度条与状态栏（文案按当前语言渲染，随语言切换重放）。"""
        _, i, total = msg
        self._show_progress((i / total * 100) if total else 0)
        self.set_status("cs.progress_parse", i=i, total=total)

    def _msg_load_done(self, msg: tuple) -> None:
        """缓存读取完成：装载条目、刷新视图与计数、记住 tdata 路径。"""
        _, tdata, entries, stats, passcode, elapsed = msg
        self.tdata = tdata
        self.busy = False
        self.set_busy(False)
        self._hide_progress()
        self.all_items = [MediaItem(entry=e) for e in entries]
        self.reader = cs.get_reader(tdata, passcode)
        self.apply_filter_sort()
        self.focus.clear()           # 新列表的旧下标没有意义
        self.refresh_view()
        self.update_count()          # 同步顶栏概览与计数
        # 读取完成后把键盘焦点交给网格：方向键/空格/回车无需先点一下
        self.canvas.focus_set()
        if stats.get("cancelled"):
            self.set_status("cache.status.load_cancelled", ok=stats["ok"])
            save_config({"tdata": str(tdata)})
            return
        if stats.get("entries_errors"):
            detail = "\n".join(stats["entries_errors"])
            self.set_status("cache.status.entries_error")
            messagebox.showwarning(
                _app_title(), t("cache.dialog.entries_error", detail=detail))
            save_config({"tdata": str(tdata)})
            return
        reused = stats["reused"]
        self.set_status(
            "cache.status.load_done",
            ok=stats["ok"],
            reused=t("cache.status.reused", n=reused) if reused else "",
            skipped=stats["skipped"], failed=stats["failed"],
            elapsed=f"{elapsed:.1f}",
        )
        save_config({"tdata": str(tdata)})
        if not entries:
            # 不再弹窗：网格区已有内联空态提示，这里只补"怎样让缓存里有内容"的指引
            self.set_status("cache.status.no_media")

    def _msg_load_error(self, msg: tuple) -> None:
        """读取/保存失败：弹错误框并复位忙碌态（标题走语言键）。"""
        _, title_key, detail = msg
        self.busy = False
        self.set_busy(False)
        self._hide_progress()
        messagebox.showerror(_app_title(), f"{t(title_key)}\n\n{detail}")
        self.set_status_error(title_key, detail)

    def _msg_export(self, msg: tuple) -> None:
        """单条导出结果：状态栏与日志抽屉反馈，失败弹错误框。"""
        _, path, err, *rest = msg
        report_path = rest[0] if rest else None
        report, self._export_report = self._export_report, None
        if err:
            messagebox.showerror(_app_title(), t("cache.dialog.export_failed", err=err))
            self.set_status("cache.status.export_failed")
        else:
            self.set_status("cache.status.export_done", path=path)
        self.log(self.l_status.cget("text"))
        if report_path:
            self._log_report(Path(report_path))
        if report is not None:
            try:
                report(not bool(err), str(path) if path else (err or ""))
            except Exception:
                pass

    def _msg_save_progress(self, msg: tuple) -> None:
        """保存进度：更新进度条与状态栏（状态栏显示当前文件名）。"""
        _, done, total, name = msg
        self._show_progress((done / total * 100) if total else 0)
        self.set_status("cache.status.saving", done=done, total=total, name=name)

    def _msg_save_done(self, msg: tuple) -> None:
        """保存完成：提示结果、记住选项，并打开本次保存报告。"""
        _, out, ok, fail, *rest = msg
        report_path = rest[0] if rest else None
        skipped = int(rest[1]) if len(rest) > 1 and rest[1] is not None else 0
        self.busy = False
        self.set_busy(False)
        self._hide_progress()
        # 有失败时提示去看日志文件（逐条原因写在里面）
        if skipped:
            key = "cache.status.save_done_skipped"
        elif fail:
            key = "cache.status.save_done_failed"
        else:
            key = "cache.status.save_done"
        self.set_status(key, ok=ok, fail=fail, skipped=skipped)
        self.log(self.l_status.cget("text"))
        save_config({"out_dir": str(out), "kind": self.v_kind.get(),
                     "sort": self.v_sort.get(), "by_date": bool(self.v_bydate.get()),
                     "name_template": self.e_name_tpl.get().strip(),
                     "dedupe": bool(self.v_dedupe.get()),
                     "formats": [e for e, v in self.v_formats.items() if v.get()]})
        if report_path:
            self._log_report(Path(report_path), open_drawer=True)

    def _log_report(self, path: Path, *, open_drawer: bool = False) -> None:
        """把报告写进日志抽屉；需要重试时再点「查看报告」打开窗口。"""
        self._last_report_path = path
        self.b_report.configure(state="normal")
        try:
            report = SaveReport.load(path)
        except Exception:
            self.log(t("report.saved", path=path))
            return
        for line in report_log_lines(report):
            self.log(line)
        self.log(t("report.saved", path=path))
        if open_drawer:
            self.log_drawer.set_open(True)

    def on_view_report(self) -> None:
        """按需打开最近一份保存报告（失败项可在这里重试）。"""
        if self._last_report_path is not None:
            self._show_report(self._last_report_path)

    def log(self, text: str) -> None:
        """向日志抽屉追加一行。"""
        self.log_drawer.log(text)

    def _show_report(self, path: Path) -> None:
        """打开报告窗口；读取失败时静默忽略（报告不是主流程必需）。"""
        try:
            report = SaveReport.load(path)
        except Exception:
            return
        previous = getattr(self, "_report_window", None)
        if previous is not None:
            try:
                previous.destroy()
            except tk.TclError:
                pass
        self._report_window = ReportWindow(
            self.root, report, on_retry=self._retry_save)

    def _retry_save(self, item_ids: list[str]) -> None:
        """从报告窗口重试失败项；按相对路径映射回当前列表。"""
        by_rel = {str(it.entry.rel): it for it in self.all_items}
        items = [by_rel[i] for i in item_ids if i in by_rel]
        if items:
            self._start_save(items)

    # ------------------------- 状态栏 -------------------------
    def set_status_error(self, key: str, detail: str) -> None:
        """错误状态：标题也是语言键，切换语言时一并重算。

        ``set_status`` / ``_render_status`` 由 LangMixin 提供。
        """
        self._status_fn = (lambda k=key, d=detail: t("cache.status.err", title=t(k), detail=d))
        self.l_status.configure(text=self._status_fn())

    def set_busy(self, busy: bool, *, show_cancel: bool = True) -> None:
        """切换忙碌态：禁用会引发重入的几个按钮。

        ``show_cancel=False`` 用于清理缓存这类不可取消的任务，避免出现误导性的取消按钮。
        """
        state = "disabled" if busy else "normal"
        self.b_save.configure(
            state="disabled" if (busy or not self.selected) else "normal")
        self.b_scan.configure(state=state)
        self.b_reload.configure(state=state)
        self.b_clean.configure(state=state)
        # 取消按钮只在任务进行时出现并可用；空闲时整颗按钮隐藏
        if busy and show_cancel:
            self.b_cancel.configure(state="normal")
            self.b_cancel.pack(side="right", padx=(0, 6))
        else:
            self.b_cancel.pack_forget()
            self.b_cancel.configure(state="disabled")

    def _on_close(self) -> None:
        """关闭窗口：停掉后台任务与所有 after 定时任务，避免销毁后回调报错。"""
        self.cancel.set()
        if self.viewer is not None:
            self.viewer.close()
            self.viewer = None
        self._disable_lang_support()
        for job in (self._pump_job, self._refresh_job, self._search_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        if self.pool is not None:
            try:
                self.pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        self.root.destroy()


def main() -> None:
    """入口：建窗口并进入 Tk 主循环。"""
    root = tk.Tk()
    firstrun.ensure_choice(root)          # 首次启动先确定数据目录
    ui_kit.enable_file_log(app_paths.data_dir() / "logs" / "cache_picker.log")
    CacheApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
