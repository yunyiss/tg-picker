"""TG 图片挑选下载器（tg-picker）

在图形界面里浏览某个群/频道的媒体缩略图，喜欢哪个就勾哪个，只下载选中的原图
——不用整个群聊全下，也不改动任何 Telegram 客户端数据。

原理：用你自己的 Telegram 账号走官方 API（Telethon），按需下载消息里的媒体。
受限保存（Restrict Saving Content / 禁止保存）的聊天同样可以下载：Telegram
服务器只对"转发"做硬拒绝，对"保存"只是请求客户端自律（协议原文 should），
所以走 API 读取并下载是可行的——这也是各类"受限内容保存机器人"的共同原理，
区别是本脚本完全跑在你自己电脑上，凭据不出本机。

首次使用需要在 https://my.telegram.org 申请 api_id / api_hash（免费）。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from tgp import app_paths, i18n, ui_kit
from tgp.core.dedupe import DedupeIndex
from tgp.core.filters import FilterError, parse_filter
from tgp.core.online_core import (
    VIEWER_MAX_BYTES,
    VIEWER_PREVIEW_TIMEOUT,
    WHOLE_FILE_MAX_BYTES,
    MediaItem,
    OriginalTimeoutError,
    OriginalTooLargeError,
    Prompter,
    Worker,
    ext_for,
    harden_session_file,
    item_name,
    load_config,
    mask_proxy,
    parse_proxy,
    resolve_proxy_text,
    save_config,
)
from tgp.core.save_report import SaveReport
from tgp.i18n import t
from tgp.ui import firstrun
from tgp.ui import style as ui_style
from tgp.ui.card_renderer import CardRenderer, info_parts
from tgp.ui.dpi import scale, shared_font
from tgp.ui.grid_focus import GridFocus, GridNavMixin
from tgp.ui.image_cache import ImageCache
from tgp.ui.lang import LangMixin, filter_error_text
from tgp.ui.report_window import ReportWindow
from tgp.ui.shell import apply_default_geometry, build_shell
from tgp.ui.style import (
    ACCENT,
    ACCENT_HOVER,
    BAR,
    BG,
    BTN,
    CARD,
    CARD_BORDER,
    CARD_HOVER,
    CARD_SEL,
    FG,
    SUB,
)
from tgp.ui.viewer import LoadResult, MediaViewer, ViewerItem
from tgp.ui.virtual_grid import VirtualThumbGrid
from tgp.ui.widgets import EmptyState, PillButton
from tgp.ui_kit import (  # noqa: F401 - CORNER/IMG_BOX/TAG_* 由一致性测试直接读取
    CARD_H,
    CARD_W,
    CORNER,
    GAP,
    IMG_BOX,
    TAG_BG,
    TAG_FG,
    TAG_FONT_SIZE,
    TAG_H,
    TAG_INSET,
    TAG_RADIUS,
    TAG_W,
    THUMB,
    human_size,
    video_placeholder,
)

__all__ = ["App", "MediaItem", "Prompter", "THUMB", "Worker", "WHOLE_FILE_MAX_BYTES"]

DEFAULT_OUT = app_paths.export_dir()   # 与缓存模式共用同一个默认导出目录

# 网格几何与缓存模式**同源**（CARD_W/H、GAP、IMG_BOX、THUMB、CORNER 均来自 ui_kit）。
# 每个单元格就是一张卡片画布；卡片之间的间隙由 CELL_PAD 合成 GAP。
CELL_W, CELL_H = CARD_W, CARD_H   # 单元格画布 = 卡片尺寸
CELL_PAD = GAP // 2               # 卡片之间的半间距
PUMP_MS = 80                      # 消息队列轮询间隔（毫秒）
MAX_ITEMS = 3000                  # 单次会话最多保留的媒体条目，避免反复加载导致内存无界增长


def _app_title() -> str:
    """窗口标题（同时用作所有对话框的标题）。"""
    return t("app.online_title")


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
class App(LangMixin, GridNavMixin):
    """在线挑选器主窗口（Frame 网格 + Canvas 滚动）。

    语言切换的通用机制继承自 :class:`ui_lang.LangMixin`，本类只补差异部分。
    """

    _lang_box_style = "Panel.TFrame"     # 语言按钮所在容器的 ttk 样式（面板底）

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.ui_q: queue.Queue = queue.Queue()
        self.worker = Worker(self.ui_q)
        self.items: list[MediaItem] = []
        self.all_items: list[MediaItem] = []
        self.by_id: dict[int, MediaItem] = {}
        self._query = None            # 已解析的筛选表达式（None=不过滤）
        self.logged_in = False
        self.busy = False
        self.next_offset = 0
        self.exhausted = False
        self.columns = 0
        self.focus = GridFocus()      # 键盘焦点（-1 = 尚未进入键盘导航）
        self.viewer: MediaViewer | None = None   # 当前打开的查看器
        self._viewer_images = ImageCache()        # 关闭查看器后仍保留最近几张原图
        self._viewer_future: concurrent.futures.Future | None = None
        self._viewer_preview_future: concurrent.futures.Future | None = None
        self._spacer_col = 0          # 上一次的右侧 spacer 列号（见 relayout）
        self._thumb_done = 0
        self._thumb_total = 0
        self._thumb_pending_ids: set[int] = set()
        self._resize_job = None
        self._pump_job = None
        self.who = ""                 # 已登录显示名（供语言切换时重建标签）
        self.video_ph: ImageTk.PhotoImage | None = None   # 视频占位图（缓存一次复用）
        self._prompt_spec = None      # 待填写的提示（语言键+参数），切换语言时重渲染
        self.last_click: int | None = None   # 上次单击的条目下标（供 Shift 连选）

        # i18n：先定语言再建界面（首次绘制即用正确语言）；登记表先建、回调后注册。
        i18n.init()
        self._init_lang_support()

        root.title(_app_title())
        apply_default_geometry(root)
        root.configure(bg=BG)

        self._build_style()
        # 工作台外壳：登录 / 加载进左侧栏，日志是可折叠抽屉
        self.shell = build_shell(
            self, title_key="app.short_title", badge_key="app.online_badge")
        self.shell.build_sections(self, [
            ("online.section.account", self._build_login),
            ("online.section.load", self._build_chat),
            ("online.section.save", self._build_save_settings),
        ])
        self._build_commandbar(self.shell.commandbar)
        self._build_actions(self.shell.actionbar)
        self._build_log(self.shell)
        self._build_grid(self.shell.grid_host)
        self._load_config_into_form()
        harden_session_file()               # 旧版本遗留的松权限会话文件，启动时一并收紧

        self._enable_lang_support()

        self._pump_job = self.root.after(80, self._pump)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- 样式与布局 ----------
    def _build_style(self) -> None:
        """ttk 样式：公共部分下沉到 ``ui_style``，这里只补本模式的差异项。

        与缓存挑选器**同一套**深色主题（面板 / 文字三级色阶 / 扁平控件）；clam 的
        输入框描边、复选框指示块、进度条都由自绘图片构成，覆盖逻辑随
        ``ui_style.register_common`` / ``register_progressbar`` 一并下沉，避免两处漂移。
        """
        st = ttk.Style()
        ui_style.use_clam(st)
        ui_style.register_common(st)
        ui_style.register_progressbar(st)
        ui_style.combobox_listbox_colors(self.root)
        self._style_scrollbars(st)          # 滚动条配色两模式各不相同，各自声明
        # 分段按钮：语言切换用（与缓存挑选器一致的表达方式）
        ui_style.segmented_buttons(
            st, base_bg=BTN, base_fg=SUB, hover_bg="#383842", hover_fg=FG,
            accent=ACCENT, accent_hover=ACCENT_HOVER, padding=(16, 6))

    @staticmethod
    def _style_scrollbars(st: ttk.Style) -> None:
        """滚动条：细轨 + 深槽（本模式配色）。"""
        st.configure("Vertical.TScrollbar", background=BTN, troughcolor=BG,
                     bordercolor=BG, arrowcolor=SUB, borderwidth=0,
                     lightcolor=BTN, darkcolor=BTN)
        st.map("Vertical.TScrollbar",
               background=[("active", "#383842"), ("pressed", "#3a3a44")])

    # ---------- i18n（差异部分；通用机制见 ui_lang.LangMixin）----------
    def _window_title(self) -> str:
        return t("app.online_title")

    def _idle_status(self) -> str:
        return t("common.ready")

    def _retranslate_dynamic(self) -> None:
        """重算在线挑选器特有的动态文案。

        通用部分（静态登记、状态栏重放、标题、语言按钮）由
        LangMixin.retranslate 统一处理，这里只补：主按钮计数、登录状态、
        待填写的验证码/密码提示、取不到缩略图的格子占位。
        """
        self.update_count()                       # 「已选 N 个」+「保存选中（n）」
        self._sync_log_button()                    # 日志抽屉按钮
        self._sync_more_button()                   # 「更多设置 / 收起设置」
        self._sync_empty_state()                   # 空状态标题与动作
        self.l_login.configure(text=self._login_text())
        self._render_prompt()                      # 待填写的验证码/密码提示
        for it in self.items:                      # 单元格的「视频」角标 / "无预览"占位
            if it.cell is None:
                continue
            renderer = CardRenderer(it.cell)
            if it.kind == "video":
                renderer.configure(it, "tag_txt", text=t("cell.video_tag"))
            elif it.thumb_failed:
                renderer.configure(it, "img_txt", text=t("cell.no_preview"))

    def _login_text(self) -> str:
        """登录状态标签：未登录 / 已登录：<名字>。"""
        if not self.logged_in:
            return t("online.login.not_logged")
        return t("online.logged_in", who=self.who or t("online.current_account"))

    def _render_prompt(self) -> None:
        """按当前语言重渲染待填写的提示（若该行正在显示）。"""
        if self._prompt_spec is None:
            return
        key, kw = self._prompt_spec
        self.l_prompt.configure(text=t(key, **kw))

    def _build_login(self, parent) -> None:
        """登录 / 代理表单：收进左侧栏，字段纵向排列（标签在上、输入框占满一行）。

        凭据与登录按钮同在一个子栅格（``e_api_id.master is b_login.master``），
        代理单独一行——代理提示文案较长，若与凭据共列会把输入框挤窄。
        """
        f = ttk.Frame(parent, style="Panel.TFrame")
        f.pack(fill="x")
        self._login_frame = f            # 验证码行要插在它下面
        self._T(ttk.Label(f, style="Hint.TLabel", wraplength=250,
                          justify="left"), "online.login.hint").pack(
            anchor="w", pady=(0, 10))

        # 凭据区：标签在左、输入框在右并占满剩余宽度
        creds = ttk.Frame(f, style="Panel.TFrame")
        creds.pack(fill="x")
        creds.columnconfigure(1, weight=1)
        self._T(ttk.Label(creds, style="Sub.TLabel"),
                "online.login.api_id").grid(row=0, column=0, sticky="w", pady=3)
        self.e_api_id = ttk.Entry(creds)
        self.e_api_id.grid(row=0, column=1, sticky="we", padx=(8, 0), pady=3)
        self._T(ttk.Label(creds, style="Sub.TLabel"),
                "online.login.api_hash").grid(row=1, column=0, sticky="w", pady=3)
        self.e_api_hash = ttk.Entry(creds)
        self.e_api_hash.grid(row=1, column=1, sticky="we", padx=(8, 0), pady=3)
        self._T(ttk.Label(creds, style="Sub.TLabel"),
                "online.login.phone").grid(row=2, column=0, sticky="w", pady=3)
        self.e_phone = ttk.Entry(creds)
        self.e_phone.grid(row=2, column=1, sticky="we", padx=(8, 0), pady=3)

        # 登录按钮与登录状态：同一行（与手机号同属凭据栅格）
        self.b_login = self._T(
            PillButton(creds, variant="secondary", font_size=9,
                       command=self.on_login),
            "online.login.btn")
        self.b_login.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.l_login = ttk.Label(creds, text=self._login_text(), style="Status.TLabel")
        self.l_login.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=(8, 0))

        # 代理属于高级项，收进「更多设置」，不占登录首屏
        self._more_open = False
        self.b_more_settings = PillButton(
            f, variant="ghost", font_size=9, padx=10, pady=5,
            command=self._toggle_more)
        self.b_more_settings.pack(anchor="w", pady=(12, 0))
        self.more_frame = ttk.Frame(f, style="Panel.TFrame")
        self._T(ttk.Label(self.more_frame, style="Sub.TLabel"),
                "online.login.proxy").pack(anchor="w")
        self.e_proxy = ttk.Entry(self.more_frame, width=26)
        self.e_proxy.pack(fill="x", pady=(4, 4))
        self._T(ttk.Label(self.more_frame, style="Hint.TLabel", wraplength=250,
                          justify="left"),
                "online.login.proxy_hint").pack(anchor="w")
        self._sync_more_button()

        # 验证码/密码输入行（默认隐藏，收到后台请求时显示）
        self.pf = ttk.Frame(parent, style="Panel.TFrame")
        self._T(ttk.Label(self.pf, style="Sub.TLabel"),
                "online.login.code_label").grid(row=0, column=0, sticky="w")
        self.e_prompt = ttk.Entry(self.pf, width=24, show="")
        self.e_prompt.grid(row=0, column=1, sticky="we", padx=(4, 8))
        self._T(PillButton(self.pf, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_prompt_submit),
                "common.submit").grid(row=0, column=2)
        self.l_prompt = ttk.Label(self.pf, text="", style="Status.TLabel")
        self.l_prompt.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.pf.columnconfigure(1, weight=1)
        self.e_prompt.bind("<Return>", lambda e: self.on_prompt_submit())
        self.prompt_kind = None

    def _toggle_more(self) -> None:
        self._more_open = not self._more_open
        if self._more_open:
            self.more_frame.pack(fill="x", pady=(8, 0))
        else:
            self.more_frame.pack_forget()
        self._sync_more_button()

    def _sync_more_button(self) -> None:
        key = "common.less_settings" if self._more_open else "common.more_settings"
        self.b_more_settings.configure(text=t(key))

    def _build_save_settings(self, parent) -> None:
        """保存设置：命名模板与去重开关（与账号、加载分组分开）。"""
        f = ttk.Frame(parent, style="Panel.TFrame")
        f.pack(fill="x")
        self._T(ttk.Label(f, style="Sub.TLabel"),
                "cache.naming.label").pack(anchor="w")
        self.e_name_tpl = ttk.Entry(f, width=26)
        self.e_name_tpl.pack(fill="x", pady=(4, 2))
        self._T(ttk.Label(f, style="Hint.TLabel", wraplength=250,
                          justify="left"),
                "cache.naming.hint").pack(anchor="w")
        self.v_dedupe = tk.BooleanVar(value=True)
        self.cb_dedupe = self._T(
            ttk.Checkbutton(f, variable=self.v_dedupe, style="TCheckbutton"),
            "dedupe.label")
        self.cb_dedupe.pack(anchor="w", pady=(8, 0))

    def _build_chat(self, parent) -> None:
        """群 / 频道与加载选项：同样纵向排布在侧栏。"""
        f = ttk.Frame(parent, style="Panel.TFrame")
        f.pack(fill="x")
        self._T(ttk.Label(f, style="Sub.TLabel"),
                "online.chat.chat_label").pack(anchor="w")
        self.e_chat = ttk.Entry(f)
        self.e_chat.pack(fill="x", pady=(4, 2))
        self._T(ttk.Label(f, style="Hint.TLabel", wraplength=250,
                          justify="left"), "online.chat.chat_hint").pack(anchor="w")

        row = ttk.Frame(f, style="Panel.TFrame")
        row.pack(fill="x", pady=(8, 0))
        self._T(ttk.Label(row, style="Sub.TLabel"),
                "online.chat.count_label").pack(side="left")
        self.cb_count = ttk.Combobox(row, width=6, state="readonly",
                                     values=("30", "60", "100", "200", "500"))
        self.cb_count.set("60")
        self.cb_count.pack(side="left", padx=(8, 0))

        self._T(ttk.Label(f, style="Sub.TLabel"),
                "online.chat.kind_label").pack(anchor="w", pady=(10, 2))
        kinds = ttk.Frame(f, style="Panel.TFrame")
        kinds.pack(fill="x")
        self.v_photo = tk.BooleanVar(value=True)
        self.v_video = tk.BooleanVar(value=False)
        self.v_file = tk.BooleanVar(value=False)
        self._T(ttk.Checkbutton(kinds, variable=self.v_photo),
                "kind.image").pack(side="left", padx=(0, 10))
        self._T(ttk.Checkbutton(kinds, variable=self.v_video),
                "kind.video").pack(side="left", padx=(0, 10))
        self._T(ttk.Checkbutton(kinds, variable=self.v_file),
                "kind.file").pack(side="left")

        self.b_load = self._T(
            PillButton(f, variant="primary", command=self.on_load),
            "online.chat.load_btn")
        self.b_load.pack(fill="x", pady=(12, 6))
        self.b_more = self._T(
            PillButton(f, variant="secondary", font_size=9, padx=12, pady=5,
                       state="disabled", command=self.on_load_more),
            "online.chat.more_btn")
        self.b_more.pack(fill="x")

    def _build_grid(self, parent) -> None:
        parent.pack(fill="both", expand=True)
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0)
        vbar = ttk.Scrollbar(wrap, orient="vertical", command=self._on_scrollbar)
        self.canvas.configure(yscrollcommand=vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        vbar.pack(side="right", fill="y", padx=(6, 0))
        self.inner = tk.Frame(self.canvas, bg=BG)
        # 高度由 relayout 按总行数显式设置；不再让 grid 的子控件反推，
        # 否则只渲染可见行时滚动区域会被压缩。
        self.inner.grid_propagate(False)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._view_job = None
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<Button-1>", self._on_canvas_click)
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._on_wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))
        # X11（Linux）的滚轮事件是 Button-4/5，**不是** <MouseWheel>；画布（网格空白区）
        # 也要绑一份，否则 Linux 下指针停在网格上完全滚不动（只能拖滚动条）。
        self.canvas.bind("<Button-4>", lambda e: self._scroll_units(-1))
        self.canvas.bind("<Button-5>", lambda e: self._scroll_units(1))

        # 虚拟化网格：列数/可见范围/单元格池与缓存模式共用同一份实现
        self.grid = VirtualThumbGrid(
            self.canvas,
            card_w=CARD_W, card_h=CARD_H, gap=GAP, pad=CELL_PAD,
            create_cell=self._new_cell,
            place_cell=self._place_cell,
            hide_cell=self._hide_cell,
            get_slot=lambda cell: getattr(cell, "slot", None),
            set_slot=lambda cell, slot: setattr(cell, "slot", slot),
            on_region=self._set_region,
            cell_for=self._cell_for,
        )

        # 空状态：图标 + 说明 + 真实主按钮（登录前 / 登录后文案不同）
        self.l_empty = EmptyState(
            self.canvas, icon="user",
            title=t("online.empty_title"), desc="", action="",
            command=self._empty_action)
        self._sync_empty_state()
        self._empty_shown = False
        self._update_empty_hint()
        self.bind_grid_keys()

    def _empty_action(self) -> None:
        """空状态主按钮：未登录滚动到「账号」，已登录滚动到「加载」。"""
        self.shell.scroll_to(
            "online.section.load" if self.logged_in else "online.section.account")

    def _sync_empty_state(self) -> None:
        if self.logged_in:
            desc, action = t("online.empty_desc_ready"), t("online.empty_action_load")
        else:
            desc, action = t("online.empty_desc_guest"), t("online.empty_action_login")
        self.l_empty.set_text(title=t("online.empty_title"), desc=desc, action=action)

    def _build_commandbar(self, parent) -> None:
        """命令栏：日志开关 + 视图概览 + 操作提示。"""
        row = ttk.Frame(parent, style="Panel.TFrame")
        row.pack(fill="x")
        self.command_row = row
        self._log_open = False
        self.b_log = PillButton(row, variant="secondary", font_size=9,
                                padx=12, pady=5, command=self._toggle_log)
        self.b_log.pack(side="left")
        self._sync_log_button()
        self._T(ttk.Label(row, style="Hint.TLabel"),
                "online.grid_hint").pack(side="right")
        self.l_overview = ttk.Label(row, text="", style="Status.TLabel", anchor="e")
        self.l_overview.pack(side="right", padx=(12, 12))

        # 筛选表达式：只作用于**已加载**的条目，不触发重新扫描
        frow = ttk.Frame(parent, style="Panel.TFrame")
        frow.pack(fill="x", pady=(4, 0))
        self._T(ttk.Label(frow, style="Sub.TLabel"),
                "filter.label").pack(side="left")
        self.e_filter = ttk.Entry(frow)
        self.e_filter.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.e_filter.bind("<Return>", lambda e: self.on_filter_apply())
        self._T(PillButton(frow, variant="ghost", font_size=9, padx=10, pady=5,
                           command=self.on_filter_apply),
                "filter.apply").pack(side="right")
        self._T(ttk.Label(parent, style="Hint.TLabel", wraplength=600,
                          justify="left"),
                "filter.hint").pack(anchor="w", pady=(2, 0))

    def _toggle_log(self) -> None:
        """展开 / 收起日志抽屉。"""
        self._set_log_open(not self._log_open)

    def _set_log_open(self, open_: bool) -> None:
        """整条日志栏一起隐藏/显示：收起时不留下任何黑边或滚动条残影。"""
        self._log_open = open_
        if open_:
            pad_x = scale(self.root, 18)
            self._log_grip.pack(fill="x", padx=pad_x, pady=(scale(self.root, 4), 0))
            self._log_body.pack(fill="both", expand=True, padx=pad_x,
                                pady=(0, scale(self.root, 4)))
            self.txt.configure(height=self._log_lines)
            # 整条日志栏重新 pack 到操作条上方；只隐藏子控件时 ttk.Frame 会保留
            # 上一次的高度，导致收起后仍留一条黑带。
            self.shell.logbar.pack(side="bottom", fill="x")
        else:
            self._log_grip.pack_forget()
            self._log_body.pack_forget()
            self.shell.logbar.pack_forget()
        self._sync_log_button()

    def _sync_log_button(self) -> None:
        """日志按钮文案随展开状态与语言变化。"""
        key = "online.log.hide" if self._log_open else "online.log.show"
        self.b_log.configure(text=t(key))

    def _build_actions(self, parent) -> None:
        """底部操作区：两行版式，与缓存模式完全一致。

        第 1 行 = 保存到 + 输入框 + 浏览 + 打开目录；
        第 2 行 = 全选/反选/清除选择（左）+ 主按钮/取消（右）。
        """
        f = ttk.Frame(parent, style="Panel.TFrame")
        f.pack(fill="x")

        # 第 1 行：保存目标
        r1 = ttk.Frame(f, style="Panel.TFrame")
        r1.pack(fill="x")
        self._T(ttk.Label(r1, style="Sub.TLabel"),
                "online.actions.out_label").pack(side="left")
        # 右侧按钮先 pack，避免输入框 expand 时把它们挤窄
        self._T(PillButton(r1, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_open_dir),
                "common.open_dir").pack(side="right")
        self._T(PillButton(r1, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.on_pick_dir),
                "common.browse").pack(side="right", padx=(0, 8))
        self.e_out = ttk.Entry(r1, width=58)
        self.e_out.insert(0, str(DEFAULT_OUT))
        self.e_out.pack(side="left", fill="x", expand=True, padx=(8, 8))

        # 第 2 行：计数 + 选择操作（左）+ 主按钮 / 取消（右）
        r2 = ttk.Frame(f, style="Panel.TFrame")
        r2.pack(fill="x", pady=(8, 0))
        # l_count / b_dl 的文本由 update_count() 拥有，故用 t() 设初值但不登记
        self.l_count = ttk.Label(r2, text=t("common.count_none"),
                                 style="Count.TLabel")
        self.l_count.pack(side="left", padx=(0, 10))
        self._T(PillButton(r2, variant="secondary", font_size=9,
                           padx=12, pady=5, command=lambda: self.set_all(True)),
                "common.select_all").pack(side="left", padx=(0, 6))
        self._T(PillButton(r2, variant="secondary", font_size=9,
                           padx=12, pady=5, command=self.invert_all),
                "common.invert").pack(side="left", padx=(0, 6))
        self._T(PillButton(r2, variant="secondary", font_size=9,
                           padx=12, pady=5, command=lambda: self.set_all(False)),
                "common.clear_sel").pack(side="left")
        # 取消按钮只在下载/加载进行时临时出现
        self.b_cancel = self._T(
            PillButton(r2, variant="secondary", font_size=9, padx=12, pady=5,
                       state="disabled", command=self.on_cancel),
            "common.cancel")
        # b_dl 的文本由 update_count() 拥有，故用 t() 设初值但不登记
        self.b_dl = PillButton(r2, text=t("online.download_btn", n=0),
                               variant="primary", state="disabled",
                               command=self.on_download)
        self.b_dl.pack(side="right")

        # 进度条常显（在状态栏左侧）；缓存模式则按需显示
        self.pb.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self._pb_visible = True

    def _build_log(self, shell) -> None:
        """可拖拽的日志抽屉：默认完全收起，展开后可拖高/拖回收起。"""
        self._log_lines = 4          # 记住上次展开的行数
        self._log_drag_y: int | None = None
        self._log_drag_lines = self._log_lines
        self._grip_hover = False

        # 收起时不 pack logbar（不是只隐藏子控件），否则会留下一条黑带。
        # 顶部的拖拽把手
        self._log_grip = tk.Canvas(
            shell.logbar, height=scale(self.root, 10), bg=BAR,
            highlightthickness=0, bd=0, cursor="sb_v_double_arrow")
        self._log_grip.bind("<Configure>", lambda _e: self._draw_log_grip())
        self._log_grip.bind("<Enter>", lambda _e: self._set_grip_hover(True))
        self._log_grip.bind("<Leave>", lambda _e: self._set_grip_hover(False))
        self._log_grip.bind("<Button-1>", self._log_drag_start)
        self._log_grip.bind("<B1-Motion>", self._log_drag_move)
        self._log_grip.bind("<ButtonRelease-1>", self._log_drag_end)

        self._log_body = ttk.Frame(shell.logbar, style="Bar.TFrame")
        # 日志区默认 4 行，可滚动；拖拽把手可把它拉高
        self.txt = tk.Text(self._log_body, height=self._log_lines, bg=BAR, fg=SUB,
                           insertbackground=FG, relief="flat",
                           font=("Consolas", 9), wrap="none")
        sb = ttk.Scrollbar(self._log_body, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set, state="disabled")
        self.txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._sync_log_button()

    def _set_grip_hover(self, hover: bool) -> None:
        self._grip_hover = hover
        self._draw_log_grip()

    def _draw_log_grip(self) -> None:
        c = self._log_grip
        w, h = c.winfo_width(), c.winfo_height()
        if w <= 1 or h <= 1:
            return
        c.delete("all")
        half = scale(self.root, 22)
        color = FG if self._grip_hover else SUB
        c.create_line(w // 2 - half, h // 2, w // 2 + half, h // 2,
                      fill=color, width=3, capstyle="round")

    def _log_line_px(self) -> int:
        font = shared_font(self.root, self.txt.cget("font"))
        return max(1, font.metrics("linespace"))

    def _log_max_lines(self) -> int:
        """最多拉到窗口高度的约 45%，避免把缩略图区挤没。"""
        return max(8, int(self.root.winfo_height() * 0.45) // self._log_line_px())

    def _log_drag_start(self, event) -> None:
        if not self._log_open:
            return
        self._log_drag_y = event.y_root
        self._log_drag_lines = int(self.txt.cget("height"))

    def _log_drag_move(self, event) -> None:
        if self._log_drag_y is None:
            return
        dy = self._log_drag_y - event.y_root          # 向上拖 = 变高
        lines = self._log_drag_lines + int(round(dy / self._log_line_px()))
        if lines <= 2:                                # 拖到底 → 直接收起
            self._log_drag_y = None
            self._set_log_open(False)
            return
        self._log_lines = min(lines, self._log_max_lines())
        self.txt.configure(height=self._log_lines)

    def _log_drag_end(self, _event) -> None:
        self._log_drag_y = None

    # ---------- 事件 ----------
    def _load_config_into_form(self) -> None:
        """把上次的凭据回填到登录表单（首次为空）。"""
        cfg = load_config()
        if cfg.get("api_id"):
            self.e_api_id.insert(0, str(cfg["api_id"]))
        if cfg.get("api_hash"):
            self.e_api_hash.insert(0, cfg["api_hash"])
        if cfg.get("phone"):
            self.e_phone.insert(0, cfg["phone"])
        proxy = resolve_proxy_text()
        if proxy:
            self.e_proxy.insert(0, proxy)
        tpl = cfg.get("name_template")
        if isinstance(tpl, str) and tpl:
            self.e_name_tpl.insert(0, tpl)
        saved_filter = cfg.get("filter")
        if isinstance(saved_filter, str) and saved_filter.strip():
            self.e_filter.insert(0, saved_filter)
            try:
                self._query = parse_filter(saved_filter)
            except FilterError:
                self._query = None
        if cfg.get("dedupe") is not None:
            self.v_dedupe.set(bool(cfg["dedupe"]))

    def on_login(self) -> None:
        """校验凭据格式后提交登录任务（首次会走验证码流程）。"""
        if self.busy:
            return
        try:
            api_id = int(self.e_api_id.get().strip())
        except ValueError:
            messagebox.showwarning(_app_title(), t("online.dialog.api_id_num"))
            return
        api_hash = self.e_api_hash.get().strip()
        phone = self.e_phone.get().strip()
        if not api_hash or not phone:
            messagebox.showwarning(_app_title(), t("online.dialog.need_hash_phone"))
            return
        proxy_text = self.e_proxy.get().strip()
        proxy = parse_proxy(proxy_text)
        if proxy_text and proxy is None:
            messagebox.showwarning(_app_title(), t("online.dialog.bad_proxy"))
            return
        save_config({"proxy": proxy_text})       # 记住代理设置，下次启动回填
        if proxy:
            # 掩码后再记：带 user:pass 的代理串不该落进日志文件
            self.log(t("online.log.proxy_set", proxy=mask_proxy(proxy_text)))
        self.set_busy(True)
        self.worker.submit(self.worker.login(api_id, api_hash, phone, proxy=proxy),
                           label=t("online.task.login"))

    def on_prompt_submit(self) -> None:
        """把验证码/密码回填给等待中的后台协程，并收起输入行。"""
        if self.prompt_kind is None:
            return
        value = self.e_prompt.get()
        self.e_prompt.delete(0, "end")
        self.pf.pack_forget()
        self.prompt_kind = None
        self._prompt_spec = None
        self.worker.prompter.provide(value)

    def on_load(self) -> None:
        """清空当前结果并从头加载一批媒体。"""
        if self.busy:
            return
        self._reset_cells()
        self.items.clear()
        self.all_items.clear()
        self.by_id.clear()
        self.last_click = None            # 旧下标失效，避免 Shift 连选越界
        self.next_offset = 0
        self.b_more.configure(state="disabled")
        self.update_count()
        self._do_load(more=False)

    def on_load_more(self) -> None:
        """继续加载更早的媒体（沿用当前筛选条件与分页游标）。"""
        if self.busy:
            return
        if not self.all_items:
            self._do_load(more=False)
            return
        self._do_load(more=True)

    def on_filter_apply(self) -> None:
        """解析并应用筛选表达式；非法表达式提示原因且保持原条件。"""
        if self.busy:
            return
        text = self.e_filter.get().strip()
        try:
            query = parse_filter(text)
        except FilterError as exc:
            messagebox.showwarning(_app_title(), filter_error_text(exc))
            return
        self._query = query
        save_config({"filter": text})
        self._reset_cells()
        self._rebuild_items()
        self.columns = 0
        self.relayout()
        self.update_count()
        self._update_overview()
        self._update_empty_hint()
        self.canvas.yview_moveto(0)

    def _rebuild_items(self) -> None:
        """按当前筛选条件从全部已加载条目重建可见列表。"""
        if self._query is None:
            self.items = list(self.all_items)
            return
        self.items = [
            it for it in self.all_items
            if self._query.matches(
                size=it.size, when=it.date, kind=it.kind,
                ext=ext_for(it), name=item_name(it))
        ]

    def _do_load(self, more: bool) -> None:
        """收集筛选条件并提交加载任务；``more=True`` 时从上次游标继续。"""
        if self.busy:
            return
        chat = self.e_chat.get().strip()
        if not chat:
            messagebox.showwarning(_app_title(), t("online.dialog.need_chat"))
            return
        kinds = set()
        if self.v_photo.get():
            kinds.add("photo")
        if self.v_video.get():
            kinds.add("video")
        if self.v_file.get():
            kinds.add("file")
        if not kinds:
            messagebox.showwarning(_app_title(), t("online.dialog.need_kind"))
            return
        try:
            target = int(self.cb_count.get())
        except ValueError:
            target = 60
        offset = self.next_offset if more else 0
        self.set_busy(True)
        self.worker.submit(
            self.worker.load_media(chat, target, kinds, offset), label=t("online.task.load")
        )

    def on_download(self) -> None:
        """下载全部已选中的媒体到输出目录（选中项不受当前筛选影响）。"""
        if self.busy:
            return
        pool = self.all_items or self.items
        sel = [it for it in pool if it.selected]
        if not sel:
            messagebox.showinfo(_app_title(), t("online.dialog.nothing_selected"))
            return
        self._start_download(sel)

    def _start_download(self, items: list[MediaItem]) -> None:
        """启动一次批量下载；on_download 与报告窗口的失败重试共用。"""
        if self.busy or not items:
            return
        out = self.e_out.get().strip() or str(DEFAULT_OUT)
        name_template = self.e_name_tpl.get().strip()
        dedupe = DedupeIndex.load_default() if self.v_dedupe.get() else None
        skip_known = False
        if dedupe is not None:
            known = sum(1 for it in items
                        if dedupe.is_known("api", it.msg_id, it.size))
            if known:
                skip_known = messagebox.askyesno(
                    _app_title(), t("dedupe.confirm", n=known, total=len(items)))
        save_config({"name_template": name_template,
                     "dedupe": bool(self.v_dedupe.get())})
        self.set_busy(True)
        self.worker.submit(
            self.worker.download_items(
                items, Path(out), name_template=name_template,
                dedupe=dedupe, skip_known=skip_known),
            label=t("online.task.download"))

    def on_cancel(self) -> None:
        """请求取消当前任务。若正卡在等待验证码/密码，同时唤醒后台协程。"""
        self.worker.cancel.set()
        self.worker.prompter.provide(None)
        self.log(t("common.cancel_req"))

    def on_pick_dir(self) -> None:
        """选择下载输出目录并回填到输入框。"""
        chosen = filedialog.askdirectory(initialdir=self.e_out.get() or str(DEFAULT_OUT))
        if chosen:
            self.e_out.delete(0, "end")
            self.e_out.insert(0, chosen)

    def on_open_dir(self) -> None:
        """用系统文件管理器打开「保存到」目录（失败则把路径复制到剪贴板）。"""
        path = Path(self.e_out.get().strip() or str(DEFAULT_OUT))
        if not path.is_dir():
            messagebox.showwarning(_app_title(), t("online.dialog.no_out_dir"))
            return
        if ui_kit.open_folder(path):
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(path))
        except tk.TclError:
            pass
        self.log(t("online.log.path_copied", path=path))

    # ---------- 缩略图网格 ----------
    def add_item_cell(self, it: MediaItem) -> None:
        """为一条媒体准备单元格（兼容旧调用；可见区管理在 relayout）。"""
        if it.cell is not None:
            return
        cell = self.grid.acquire()
        cell.media_item = it
        cell._drawn_for = it
        it.cell = cell
        self._draw_cell(it)

    def _new_cell(self) -> tk.Canvas:
        """新建一个空单元格，并绑定与具体条目无关的事件。"""
        cell = tk.Canvas(self.inner, width=CELL_W, height=CELL_H, bg=BG,
                         highlightthickness=0, bd=0)
        cell.media_item = None
        cell._drawn_for = None
        cell.slot = None
        cell.bind("<Button-1>", lambda e, c=cell: self._cell_click(c, e))
        cell.bind("<Double-Button-1>", lambda e, c=cell: self._cell_double(c))
        cell.bind("<Enter>", lambda e, c=cell: self._cell_hover(c, True))
        cell.bind("<Leave>", lambda e, c=cell: self._cell_hover(c, False))
        cell.bind("<MouseWheel>", self._on_wheel)
        cell.bind("<Button-4>", lambda e: self._scroll_units(-1))
        cell.bind("<Button-5>", lambda e: self._scroll_units(1))
        return cell

    def _place_cell(self, cell: tk.Canvas, idx: int, col: int, row: int) -> None:
        """把第 idx 条的单元格摆到网格 (col,row) 并确保内容已绘制。"""
        it = self.items[idx]
        cell.media_item = it
        it.cell = cell
        cell.place(x=self.grid.x0 + col * self.grid.step_w,
                   y=self.grid.pad + row * self.grid.step_h,
                   width=CELL_W, height=CELL_H)
        if getattr(cell, "_drawn_for", None) is not it:
            cell._drawn_for = it
            self._draw_cell(it)

    def _hide_cell(self, cell: tk.Canvas) -> None:
        """把不可见条目的单元格收回池中，控件数量只与可见区有关。"""
        cell.place_forget()
        it = getattr(cell, "media_item", None)
        if it is not None:
            it.cell = None
            self._clear_item_refs(it)
        cell.media_item = None
        cell._drawn_for = None

    def _set_region(self, width: int, total_h: int) -> None:
        """配置内层 Frame 高度与画布滚动区域（高度由行数显式决定）。"""
        self.inner.configure(height=max(total_h, 1))
        self.canvas.configure(scrollregion=(0, 0, width, total_h))

    def _cell_for(self, idx: int) -> tk.Canvas | None:
        """已为该条目创建过单元格时直接复用（``add_item_cell`` 的兼容路径）。"""
        return self.items[idx].cell if idx < len(self.items) else None

    @staticmethod
    def _clear_item_refs(it: MediaItem) -> None:
        """解除条目对单元格图元的引用（单元格会被复用给别的条目）。"""
        it.card = it.img = it.img_txt = it.tag = it.tag_txt = None
        it.info = it.info_size = it.band = it.check = None
        it.badge_ring = it.badge = it.badge_txt = it.focus = None
        it.photo = None
        it._hover = False

    def _cell_click(self, cell: tk.Canvas, event) -> None:
        it = getattr(cell, "media_item", None)
        if it is not None:
            self.canvas.focus_set()      # 键盘焦点交回主网格画布
            self.on_cell_click(event, it)

    def _on_canvas_click(self, _event) -> None:
        """点击网格空白处：把键盘焦点交给画布，方向键可直接使用。"""
        self.canvas.focus_set()

    def _cell_double(self, cell: tk.Canvas) -> None:
        it = getattr(cell, "media_item", None)
        if it is not None:
            self._open_viewer(it)

    def _cell_hover(self, cell: tk.Canvas, on: bool) -> None:
        it = getattr(cell, "media_item", None)
        if it is not None:
            self.hover_item(it, on)

    def _reset_cells(self) -> None:
        """清空单元格池（重新加载/关闭时用），避免残留旧条目引用。"""
        self.grid.reset(destroy=True)
        self._viewer_images.clear()      # 换了聊天/重新加载，旧原图缓存不再有意义
        self._thumb_pending_ids.clear()
        self._thumb_total = 0
        self._thumb_done = 0
        for it in list(self.all_items) + list(self.items):
            it.cell = None
            self._clear_item_refs(it)
        self.columns = 0
        self.focus.clear()
        self._spacer_col = 0
        self.inner.configure(height=1)
        self.canvas.configure(scrollregion=(0, 0, 0, 0))

    def _draw_cell(self, it: MediaItem) -> None:
        """把一条媒体画到自己的单元格上（卡片 + 缩略图 + 信息 + 徽标）。"""
        cell = it.cell
        if cell is None:
            return
        cell.delete("all")
        CardRenderer(cell).create(it)
        self._render_item_media(it)

    def _render_item_media(self, it: MediaItem) -> None:
        """按当前缩略图状态渲染图片/占位图/「无预览」。"""
        cell = it.cell
        if cell is None:
            return
        renderer = CardRenderer(cell)
        if it.thumb_failed:
            if it.kind == "video":
                self._apply_item(it, renderer, photo=self._video_placeholder())
            else:
                self._apply_item(it, renderer, placeholder=t("cell.no_preview"))
            return
        if it.thumb is not None:
            if it.photo is None:
                try:
                    it.photo = ImageTk.PhotoImage(
                        ui_kit.round_corners(it.thumb))
                except Exception:
                    it.thumb_failed = True
                    self._apply_item(it, renderer,
                                     placeholder=t("cell.no_preview"))
                    return
            self._apply_item(it, renderer, photo=it.photo)
            return
        if it.kind == "video":
            self._apply_item(it, renderer, photo=self._video_placeholder())
        else:
            self._apply_item(it, renderer, placeholder=t("cell.loading"))

    def _apply_item(self, it: MediaItem, renderer: CardRenderer, *,
                    photo: object = None,
                    placeholder: str | None = None) -> None:
        info_date, info_size = info_parts(it.date, it.size)
        renderer.apply(
            it, 0, 0,
            selected=it.selected,
            hover=bool(getattr(it, "_hover", False)),
            focus=self._is_focused(it),
            photo=photo,
            kind=it.kind,
            info_date=info_date,
            info_size=info_size,
            placeholder_text=placeholder,
        )

    def _video_placeholder(self) -> ImageTk.PhotoImage | None:
        """视频的灰色占位图（封面/首帧取不到或尚在加载时使用），只生成一次并复用。"""
        if self.video_ph is None:
            try:
                self.video_ph = ImageTk.PhotoImage(
                    ui_kit.round_corners(video_placeholder()))
            except Exception:
                return None
        return self.video_ph

    def _is_focused(self, it: MediaItem) -> bool:
        """该条目是否为当前键盘焦点（列表可能已换，故按对象身份判断）。"""
        idx = self.focus.index
        return 0 <= idx < len(self.items) and self.items[idx] is it

    def _paint_cell(self, it: MediaItem, fill: str, outline: str, *,
                    badge: bool = False, band: bool = False,
                    focus: bool = False) -> None:
        """给卡片底统一上色并切换徽标 / 信息带 / 焦点框（悬停 / 选中 / 常态共用）。"""
        if it.cell is None:
            return
        CardRenderer(it.cell).set_card(it, fill=fill, outline=outline,
                                       badge=badge, band=band, focus=focus)

    def hover_item(self, it: MediaItem, on: bool) -> None:
        """鼠标进出单元格时切换底色（已选中项保持选中底色）。"""
        if it.selected or it.cell is None:
            return
        it._hover = on
        edge = CARD_HOVER if on else CARD
        self._paint_cell(it, edge, CARD_BORDER, band=on,
                         focus=self._is_focused(it))

    def set_selected(self, it: MediaItem, value: bool) -> None:
        """设置单条选中态并刷新其外观（单击 / 连选 / 全选 / 反选共用）。

        与缓存模式**同一套视觉**：圆角卡片铺淡蓝底 + 强调色描边 + 右上角圆形对勾
        徽标；缩略图本身保持中性底，不用亮色铺满整卡把画面压掉。
        """
        if it.selected == value:
            return
        it.selected = value
        if it.cell is None:
            return
        self._paint_cell(it, CARD_SEL if value else CARD,
                         ACCENT if value else CARD_BORDER, badge=value, band=value,
                         focus=self._is_focused(it))

    def toggle_item(self, it: MediaItem) -> None:
        """单击切换该媒体的选中态并刷新计数。"""
        self.set_selected(it, not it.selected)
        self.update_count()

    def on_cell_click(self, event, it: MediaItem) -> None:
        """单元格单击：Shift+单击按当前顺序**连选**（与缓存模式同一套交互）。

        与缓存模式一致：以被点条目的"当前是否已选"决定整段是选中还是取消，
        再更新"上次单击位置"供下一次 Shift 连选使用。
        """
        idx = self.items.index(it)
        self.focus.set(idx, len(self.items))
        if event.state & 0x0001 and self.last_click is not None:
            lo, hi = sorted((self.last_click, idx))
            hi = min(hi, len(self.items) - 1)     # 兜底：锚点下标可能大于当前条数
            turn_on = not it.selected
            for i in range(lo, hi + 1):
                self.set_selected(self.items[i], turn_on)
            self.update_count()
        else:
            self.toggle_item(it)
        self.last_click = idx

    def preview_item(self, it: MediaItem) -> None:
        """保存单条：**先确认**再下载该原件（避免误触直接落盘）。

        查看器里的「保存」也复用这里，保证两种入口的确认与下载行为一致。
        """
        if self.busy:
            return
        out = self.e_out.get().strip() or str(DEFAULT_OUT)
        name_template = self.e_name_tpl.get().strip()
        dedupe = DedupeIndex.load_default() if self.v_dedupe.get() else None
        save_config({"name_template": name_template,
                     "dedupe": bool(self.v_dedupe.get())})
        if not messagebox.askyesno(
            _app_title(), t("online.dialog.confirm_save", out=out,
                            name=item_name(it, name_template))
        ):
            return
        self.set_busy(True)
        self.worker.submit(
            self.worker.download_single(it, Path(out), name_template=name_template,
                                        dedupe=dedupe),
            label=t("online.task.preview"))

    # ---------- 查看器 ----------
    def _open_viewer(self, it: MediaItem) -> None:
        """双击 / 回车：打开查看器；原图默认不下载，由用户点「加载原图」触发。"""
        snapshot = list(self.items)
        idx = next((i for i, x in enumerate(snapshot) if x is it), -1)
        if idx < 0:
            return
        previous, self.viewer = self.viewer, None
        if previous is not None:
            previous.close()
        viewer_items = [
            ViewerItem(
                name=item_name(x, self.e_name_tpl.get().strip()),
                kind="video" if x.kind == "video" else "image",
                size=x.size or 0,
                mtime=x.date.timestamp() if x.date else 0.0,
                source=t("viewer.source_api"),
            )
            for x in snapshot
        ]
        holder: dict[str, MediaViewer] = {}

        def original(i: int) -> LoadResult:
            return self._viewer_original(snapshot[i], holder.get("viewer"))

        viewer = MediaViewer(
            self.root, items=viewer_items, index=idx,
            loader=lambda i: self._viewer_thumb(snapshot[i]),
            on_save=lambda i: self.preview_item(snapshot[i]),
            preview_loader=lambda i: self._viewer_preview(snapshot[i]),
            original_loader=original,
            can_load_original=lambda i: self._viewer_can_load(snapshot[i]),
            cancel_original=self._cancel_viewer_loads,
        )
        holder["viewer"] = viewer
        self.viewer = viewer

    def _viewer_thumb(self, it: MediaItem) -> LoadResult:
        """查看器首屏：优先用本次运行已加载过的原图/预览，避免重复下载。"""
        cached = self._viewer_images.get(it.msg_id)
        if cached is not None:
            image, original = cached
            note = None
            if (not original and it.size is not None
                    and it.size > VIEWER_MAX_BYTES):
                note = "viewer.original_too_large"
            return LoadResult(image=image, original=original,
                              preview_done=not original, note_key=note)
        if it.kind == "video":
            return LoadResult(image=it.thumb, note_key="viewer.video_hint")
        note = None
        if it.size is not None and it.size > VIEWER_MAX_BYTES:
            note = "viewer.original_too_large"
        if it.thumb is None:
            return LoadResult(error_key=note or "cell.no_preview")
        return LoadResult(image=it.thumb, note_key=note)

    def _viewer_preview(self, it: MediaItem) -> LoadResult:
        """中等预览：失败时静默返回空结果，界面继续显示原缩略图。"""
        if it.kind != "photo":
            return LoadResult()
        future: concurrent.futures.Future | None = None
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.worker.fetch_preview(it), self.worker.loop)
            self._viewer_preview_future = future
            img = future.result(timeout=VIEWER_PREVIEW_TIMEOUT + 5)
        except Exception:
            return LoadResult()
        finally:
            if future is not None and self._viewer_preview_future is future:
                self._viewer_preview_future = None
        if img is None:
            return LoadResult()
        self._viewer_images.put(it.msg_id, img, False)
        return LoadResult(image=img)

    @staticmethod
    def _viewer_can_load(it: MediaItem) -> bool:
        """图片且体积未超限才提供「加载原图」（未知体积允许尝试，下载后再校验）。"""
        return it.kind == "photo" and (
            it.size is None or it.size <= VIEWER_MAX_BYTES)

    def _viewer_original(self, it: MediaItem,
                         viewer: MediaViewer | None = None) -> LoadResult:
        """按需加载原图（查看器工作线程）：在后台事件循环里等 Telethon 下载完。"""
        if it.kind != "photo":
            return LoadResult(error_key="viewer.load_failed")

        def progress(current: int, total: int | None) -> None:
            if viewer is not None:
                viewer.report_progress(current, total, request_id)

        request_id = viewer.request_id if viewer is not None else None
        future: concurrent.futures.Future | None = None
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.worker.fetch_original(it, progress), self.worker.loop)
            self._viewer_future = future
            img = future.result()
        except OriginalTooLargeError:
            return LoadResult(error_key="viewer.original_too_large")
        except OriginalTimeoutError:
            return LoadResult(error_key="viewer.load_timeout")
        except Exception:
            return LoadResult(error_key="viewer.load_failed")
        finally:
            if future is not None and self._viewer_future is future:
                self._viewer_future = None
        if img is None:
            return LoadResult(error_key="viewer.load_failed")
        self._viewer_images.put(it.msg_id, img, True)
        return LoadResult(image=img, original=True)

    def _cancel_viewer_loads(self) -> None:
        """取消查看器在途的原图/预览下载（关闭或切换条目时调用）。"""
        for attr in ("_viewer_future", "_viewer_preview_future"):
            future = getattr(self, attr, None)
            setattr(self, attr, None)
            if future is None or future.done():
                continue
            try:
                future.cancel()
            except Exception:
                pass

    def set_all(self, value: bool) -> None:
        """全选或清空选择（对应"全选" / "清除选择"按钮）。"""
        for it in self.items:
            self.set_selected(it, value)
        self.update_count()

    def invert_all(self) -> None:
        """反选：对当前已加载的条目取反（与缓存模式一致）。"""
        for it in self.items:
            self.set_selected(it, not it.selected)
        self.update_count()

    def update_count(self) -> None:
        """刷新「已选」计数标签与主按钮文案（选择变化与语言切换时都会重算）。

        与缓存模式同一套措辞（共用键 common.count_none / count_selected）。
        """
        picked = [it for it in (self.all_items or self.items) if it.selected]
        n = len(picked)
        if n:
            size = sum(it.size or 0 for it in picked)
            self.l_count.configure(
                text=t("common.count_selected", n=n, size=human_size(size)))
        else:
            self.l_count.configure(text=t("common.count_none"))
        self.b_dl.configure(text=t("online.download_btn", n=n))
        self.b_dl.configure(
            state="normal" if (n and not self.busy) else "disabled")
        self._update_overview()

    def _update_overview(self) -> None:
        """操作条显示当前视图概览（筛选后的条数 / 已加载总数）。"""
        if not self.all_items:
            self.l_overview.configure(text="")
            return
        self.l_overview.configure(
            text=t("common.view_overview", kind=t("kind.all"),
                   shown=len(self.items), total=len(self.all_items)))

    def relayout(self) -> None:
        """按画布宽度重排列数，并只为可见区创建/复用单元格。

        卡片用 place 定位；列数/居中/可见范围/单元格池由共享的
        ``VirtualThumbGrid`` 统一计算。两侧 spacer 列仍保留（一致性测试依赖）。
        """
        width = max(self.canvas.winfo_width(), 320)
        cols = self.grid.columns_for(width)
        if cols != self.columns:
            if self._spacer_col:
                self.inner.columnconfigure(self._spacer_col, weight=0)
            self.columns = cols
            self._spacer_col = cols + 1
            self.inner.columnconfigure(0, weight=1)                    # 左 spacer
            self.inner.columnconfigure(self._spacer_col, weight=1)     # 右 spacer

        self.grid.refresh(len(self.items), width=width,
                          height=max(self.canvas.winfo_height(), 400))
        self.columns = self.grid.columns
        self.focus.sync(len(self.items))

    def _on_canvas_resize(self, event) -> None:
        self.canvas.itemconfigure(self.win, width=event.width)
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(120, self.relayout)

    def _on_scrollbar(self, *args) -> None:
        """滚动条拖动：先滚动，再按新的可视区复用单元格。"""
        self.canvas.yview(*args)
        self._schedule_view_refresh()

    def _schedule_view_refresh(self) -> None:
        """合并高频滚动事件，每个 UI 周期最多重排一次可见区。"""
        if self._view_job is not None:
            return
        self._view_job = self.root.after(16, self._view_refresh)

    def _view_refresh(self) -> None:
        self._view_job = None
        self.relayout()

    def _on_wheel(self, event) -> None:
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        self._schedule_view_refresh()

    def _scroll_units(self, units: int) -> None:
        """按「单位」滚动网格：X11 的 Button-4/5 走这里，步长与 <MouseWheel> 保持一致。"""
        self.canvas.yview_scroll(units, "units")
        self._schedule_view_refresh()

    # ---------- 键盘导航（GridNavMixin 的钩子）----------
    def _grid_toggle_focused(self) -> None:
        """空格：切换焦点条目的选中态。"""
        idx = self.focus.index
        if 0 <= idx < len(self.items):
            self.toggle_item(self.items[idx])

    def _grid_open_focused(self) -> None:
        """回车：打开焦点条目的查看器（与双击同一行为）。"""
        idx = self.focus.index
        if 0 <= idx < len(self.items):
            self._open_viewer(self.items[idx])

    def _grid_save(self) -> None:
        """Ctrl+S：下载已选条目；没有选中时保持安静。"""
        if self.busy:
            return
        if any(it.selected for it in (self.all_items or self.items)):
            self.on_download()

    def _grid_refresh(self) -> None:
        self.relayout()

    def _grid_repaint_focus(self, old: int, new: int) -> None:
        """relayout 不会重画已在屏的同一张卡片，这里补刷焦点描边。"""
        for idx in (old, new):
            if 0 <= idx < len(self.items):
                it = self.items[idx]
                if it.cell is not None:
                    CardRenderer(it.cell).set_focus(it, idx == self.focus.index)

    # ---------- 队列轮询 ----------
    def _pump(self) -> None:
        """定期排空消息队列。

        单条消息处理失败绝不能中断轮询本身——否则 after 链断开，界面会永久假死。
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
        self._pump_job = self.root.after(PUMP_MS, self._pump)

    def _msg_log(self, msg: tuple) -> None:
        """后台日志：原样追加到日志框。"""
        self.log(msg[1])

    def _msg_prompt(self, msg: tuple) -> None:
        """后台索要验证码/密码：显示输入行并聚焦。"""
        _, pkind, key, kw = msg
        self.prompt_kind = pkind
        self._prompt_spec = (key, kw)          # 供切换语言时重渲染
        self.shell.scroll_to("online.section.account")   # 验证码/密码在「账号」分组
        self.l_prompt.configure(text=t(key, **kw))
        self.e_prompt.configure(show="*" if pkind == "password" else "")
        self.pf.pack(fill="x", after=self._login_frame)
        self.e_prompt.focus_set()

    def _msg_logged_in(self, msg: tuple) -> None:
        """登录成功：记住显示名、刷新登录状态标签，并收一次会话文件权限。"""
        self.logged_in = True
        self.who = msg[1] or ""
        self.l_login.configure(text=self._login_text())
        self._sync_empty_state()               # 空状态改成「去加载」
        harden_session_file()

    def _msg_busy(self, msg: tuple) -> None:
        """忙碌态变更：统一由 set_busy 处理按钮可用性。"""
        self.set_busy(bool(msg[1]))

    def _msg_media_loaded(self, msg: tuple) -> None:
        """新一批媒体：建格子、重排、更新分页游标与进度基准。"""
        _, items, cursor, exhausted = msg
        items = list(items)
        room = MAX_ITEMS - len(self.all_items)
        if room <= 0:
            items = []
            exhausted = True
        elif len(items) > room:
            items = items[:room]
            exhausted = True
        self.next_offset = cursor or 0
        self.exhausted = bool(exhausted)
        for it in items:
            self.all_items.append(it)
            self.by_id[it.msg_id] = it
        self._rebuild_items()
        self.columns = 0
        self.relayout()
        self._update_overview()          # 新一批到位后刷新缩略图数量概览
        self._thumb_pending_ids = {it.msg_id for it in items}
        self._thumb_total = len(items)
        self._thumb_done = 0
        self.b_more.configure(state="disabled" if self.exhausted else "normal")
        self._update_empty_hint()
        if items:
            self.set_status("online.status.loaded", n=len(items))
            # 加载完成后把键盘焦点交给网格，方向键/空格/回车可直接使用
            self.canvas.focus_set()

    def _msg_thumb(self, msg: tuple) -> None:
        """单张缩略图到位（或确认取不到）：替换格子内容并推进进度。"""
        _, mid, img = msg
        it = self.by_id.get(mid)
        is_current = mid in self._thumb_pending_ids
        if is_current:
            self._thumb_pending_ids.discard(mid)
            self._thumb_done += 1
        if it is not None and it.cell is not None:
            if img is None:
                it.thumb_failed = True
                self._render_item_media(it)
            else:
                it.thumb = img
                it.photo = ImageTk.PhotoImage(img)
                self._render_item_media(it)
        elif it is not None:
            # 不可见条目：只记状态，等滚到可见区、创建单元格时再渲染。
            if img is None:
                it.thumb_failed = True
            else:
                it.thumb = img
                it.photo = None
        if is_current and self._thumb_total:
            self.set_status("online.status.thumbs",
                            done=self._thumb_done, total=self._thumb_total)
            if self._thumb_done >= self._thumb_total:
                self.set_status("online.status.ready_hint")

    def _msg_progress(self, msg: tuple) -> None:
        """下载进度：更新进度条与状态栏。"""
        _, done, total, name = msg
        self.pb.configure(value=(done / total * 100) if total else 0)
        self.set_status("online.status.downloading", done=done, total=total, name=name)

    def _msg_download_done(self, msg: tuple) -> None:
        """下载完成：提示结果并打开本次保存报告。"""
        _, _out, ok, fail, *rest = msg
        report_path = rest[0] if rest else None
        skipped = int(rest[1]) if len(rest) > 1 and rest[1] is not None else 0
        self.pb.configure(value=100)
        key = "online.status.done_skipped" if skipped else "online.status.done"
        self.set_status(key, ok=ok, fail=fail, skipped=skipped)
        if report_path:
            self._show_report(Path(report_path))

    def _show_report(self, path: Path) -> None:
        """打开报告窗口；读取失败时静默忽略。"""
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
            self.root, report, on_retry=self._retry_download)

    def _retry_download(self, item_ids: list[str]) -> None:
        """从报告窗口重试失败项；按 msg_id 映射回当前列表。"""
        by_id = {str(it.msg_id): it for it in (self.all_items or self.items)}
        items = [by_id[i] for i in item_ids if i in by_id]
        if items:
            self._start_download(items)

    def _msg_single_done(self, msg: tuple) -> None:
        """单条保存结果：查看器还开着时，直接在查看器内提示成功/失败。"""
        _, _msg_id, path, err, *rest = msg
        report_path = rest[0] if rest else None
        if report_path:
            self.log(t("report.saved", path=report_path))
        viewer = self.viewer
        if viewer is None:
            return
        try:
            if not viewer.winfo_exists():
                return
        except tk.TclError:
            return
        if err:
            viewer.show_notice("viewer.save_failed", detail=err)
        else:
            viewer.show_notice("viewer.saved",
                               name=Path(path).name if path else "")

    # ---------- 小工具 ----------
    def log(self, text: str) -> None:
        """向日志框追加一行并滚到底部（日志框常态只读）。"""
        self.txt.configure(state="normal")
        self.txt.insert("end", text + "\n")
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def set_busy(self, busy: bool) -> None:
        """切换忙碌态：统一控制按钮可用性、取消按钮与进度条。"""
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.b_login.configure(state=state)
        self.b_load.configure(state=state)
        has_sel = any(it.selected for it in (self.all_items or self.items))
        self.b_dl.configure(
            state="disabled" if (busy or not has_sel) else "normal")
        more_state = ("disabled" if (busy or self.exhausted or not self.all_items)
                      else "normal")
        self.b_more.configure(state=more_state)
        if busy:
            self.b_cancel.configure(state="normal")
            self.b_cancel.pack(side="right", padx=(0, 6))
        else:
            self.b_cancel.pack_forget()
            self.b_cancel.configure(state="disabled")
        if not busy:
            self.pb.configure(value=0)

    def _on_close(self) -> None:
        """关闭窗口：取消后台任务、收尾 Telegram 连接与事件循环，再销毁窗口。"""
        self._cancel_viewer_loads()
        if self.viewer is not None:
            self.viewer.close()
            self.viewer = None
        self._viewer_images.clear()
        try:
            self.worker.cancel.set()
            self.worker.prompter.provide(None)
        except Exception:
            pass
        self.worker.shutdown()               # 断开连接 + 停掉后台事件循环（不阻塞界面）
        self._disable_lang_support()
        for job in (self._pump_job, self._resize_job, self._view_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self.root.destroy()


def main() -> None:
    """入口：建窗口并进入 Tk 主循环。"""
    root = tk.Tk()
    firstrun.ensure_choice(root)          # 首次启动先确定数据目录
    ui_kit.enable_file_log(app_paths.data_dir() / "logs" / "tg_picker.log")
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
