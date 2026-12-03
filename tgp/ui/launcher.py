"""统一启动入口（模式选择）。

把原先两个**独立入口**——在线挑选器（`tgp/ui/online_app.py`，API 模式）与缓存
挑选器（`tgp/ui/cache_app.py`，本地缓存模式）——合并为一个启动器：双击启动
后先展示模式选择界面，用户选定后再进入该模式的完整功能流程。

首次启动（尚未选过数据存放位置时）**在同一个窗口内**先让用户选数据位置
（便携 / 用户目录），选完后同窗口变回正常的模式选择（见 :mod:`tgp.app_paths`）。

设计目标（媒体挑选工作台的第一屏）：
- 两张模式卡片 = 图标 + 标题 + 模式标签 + 说明 + 明确的主按钮；
- 首屏只回答一个问题：「我该从哪进去」，数据目录降级为页脚辅助信息。

实现要点（为什么能这样合并）
    两种模式的应用类都接受一个**既有的 ``tk.Tk`` 根窗口**并在其中构建界面，
    因此这里复用同一个根窗口：先画出模式选择界面，选择后销毁这些控件，再把
    选中的模式构建进同一根窗口。这样避免了同进程出现多个 Tk 解释器，也
    **完全不改动**任何一个模式的既有逻辑。

    两个模式模块都**延迟导入**：只用本地缓存模式时不会拉起 telethon，只用
    API 模式时不会拉起 tdata 解密链，与原有两个入口的依赖边界保持一致。
"""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from tgp import app_paths, i18n, ui_kit
from tgp.i18n import t
from tgp.ui import style as ui_style
from tgp.ui.icons import make_icon
from tgp.ui.lang import LangMixin
from tgp.ui.shell import apply_default_geometry, scale
from tgp.ui.style import ACCENT, BG, CARD, CARD_HOVER, FG, SUB
from tgp.ui.widgets import PillButton
from tgp.ui_kit import FONT


class Launcher(LangMixin):
    """模式选择窗口：一个根窗口，首次先选数据位置，选定模式后装载对应应用。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.app = None            # 选定后装载的模式应用实例（未选定时为 None）
        self.busy = False          # LangMixin._render_status 需要该属性
        i18n.init()
        self._init_lang_support()

        root.title(t("app.launcher_title"))
        apply_default_geometry(root, width=900, height=520,
                               min_width=780, min_height=500)
        root.configure(bg=BG)

        self._build_style()
        self._build_header()       # 标题 + 语言切换
        self._build_footer()       # 状态提示 + 数据位置提示
        self.body = ttk.Frame(self.root, padding=(28, 10, 28, 0))
        self.body.pack(fill="both", expand=True)
        self._populate_body()      # 首次=选择数据位置；已选过=选择启动模式

        self._enable_lang_support()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- i18n（差异部分；通用机制见 LangMixin）----------
    def _window_title(self) -> str:
        return t("app.launcher_title")

    def _idle_status(self) -> str:
        return t("launch.hint")

    def _retranslate_dynamic(self) -> None:
        """重算数据位置提示（含路径参数，切换语言时需重刷）。"""
        self._refresh_data_hint()

    # ---------- 样式 ----------
    def _build_style(self) -> None:
        """启动页样式：与工作区共用同一套 token（BG / PANEL / CARD / 蓝）。"""
        st = ttk.Style()
        ui_style.use_clam(st)
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=FG, font=(FONT, 9))
        st.configure("Title.TLabel", background=BG, foreground=FG,
                     font=(FONT, 16, "bold"))
        st.configure("Headline.TLabel", background=BG, foreground=FG,
                     font=(FONT, 12, "bold"))
        st.configure("Sub.TLabel", background=BG, foreground=SUB, font=(FONT, 10))
        st.configure("Hint.TLabel", background=BG, foreground=SUB, font=(FONT, 8))
        # 卡片：整块可点，悬停时底色与文字一起变化
        st.configure("Card.TFrame", background=CARD)
        st.configure("CardHover.TFrame", background=CARD_HOVER)
        st.configure("CardTitle.TLabel", background=CARD, foreground=FG,
                     font=(FONT, 13, "bold"))
        st.configure("CardHoverTitle.TLabel", background=CARD_HOVER,
                     foreground=FG, font=(FONT, 13, "bold"))
        st.configure("CardTag.TLabel", background=CARD, foreground=ACCENT,
                     font=(FONT, 8, "bold"))
        st.configure("CardHoverTag.TLabel", background=CARD_HOVER,
                     foreground=ACCENT, font=(FONT, 8, "bold"))
        st.configure("CardDesc.TLabel", background=CARD, foreground=SUB,
                     font=(FONT, 9))
        st.configure("CardHoverDesc.TLabel", background=CARD_HOVER,
                     foreground=SUB, font=(FONT, 9))
        st.configure("CardHint.TLabel", background=CARD, foreground=SUB,
                     font=(FONT, 8))
        st.configure("CardHoverHint.TLabel", background=CARD_HOVER,
                     foreground=SUB, font=(FONT, 8))

    # ---------- 界面骨架 ----------
    def _build_header(self) -> None:
        bar = ttk.Frame(self.root, style="TFrame", padding=(28, 18, 28, 6))
        bar.pack(fill="x")
        self._build_lang_switch(bar)          # 语言切换置顶右侧
        self._T(ttk.Label(bar, style="Title.TLabel"),
                "app.launcher_title").pack(side="left")

    def _build_footer(self) -> None:
        bar = ttk.Frame(self.root, style="TFrame", padding=(28, 0, 28, 16))
        bar.pack(fill="x", side="bottom")
        # 保留状态控件供 LangMixin 使用，但不在页脚重复展示同一句说明
        self.l_status = ttk.Label(bar, style="Hint.TLabel", text=self._idle_status())
        # 数据（缓存/配置）位置提示：辅助信息，放在最右侧的小字
        self.l_data = ttk.Label(bar, style="Hint.TLabel")
        self.l_data.pack(side="right")
        self._refresh_data_hint()

    def _refresh_data_hint(self) -> None:
        self.l_data.configure(text=t("launch.data_dir", path=str(app_paths.data_dir())))

    def _populate_body(self) -> None:
        """按当前状态填充窗口中部：先选数据位置，或直接选启动模式。"""
        for w in self.body.winfo_children():
            w.destroy()
        if app_paths.needs_choice():
            self._build_choice_panel()
        else:
            app_paths.ensure_resolved()
            self._build_mode_panel()

    # ---------- 中部：选择数据位置（首次启动）----------
    def _build_choice_panel(self) -> None:
        self._T(ttk.Label(self.body, style="Headline.TLabel"),
                "firstrun.title").pack(anchor="w")
        self._T(ttk.Label(self.body, style="Hint.TLabel",
                          wraplength=scale(self.root, 640), justify="left"),
                "firstrun.intro").pack(anchor="w", pady=(6, 0))

        row = self._centered_row()
        self._card(row, 0, icon="folder",
                   title_key="firstrun.portable_title",
                   desc_key="firstrun.portable_desc",
                   button_key="firstrun.enter",
                   command=lambda: self._choose_location(app_paths.PORTABLE))
        self._card(row, 1, icon="user",
                   title_key="firstrun.userdir_title",
                   desc_key="firstrun.userdir_desc",
                   button_key="firstrun.enter",
                   command=lambda: self._choose_location(app_paths.USERDIR))

    def _choose_location(self, mode: str) -> None:
        """选好数据位置：落盘、按新位置重定向日志，并在同窗口变回模式选择。"""
        app_paths.set_mode(mode, persist=True)
        ui_kit.enable_file_log(app_paths.data_dir() / "logs" / "tg_picker.log")
        self._refresh_data_hint()
        self._populate_body()          # 现在 needs_choice 为假 → 模式选择面板

    # ---------- 中部：选择启动模式 ----------
    def _build_mode_panel(self) -> None:
        self._T(ttk.Label(self.body, style="Headline.TLabel"),
                "launch.heading").pack(anchor="w")
        self._T(ttk.Label(self.body, style="Hint.TLabel",
                          wraplength=scale(self.root, 640), justify="left"),
                "launch.hint").pack(anchor="w", pady=(6, 0))

        row = self._centered_row()

        # 左：无需登录的本地缓存（最短路径）；右：需要 API 凭据的在线模式
        self._card(row, 0, icon="cache",
                   title_key="launch.mode.cache_title",
                   tag_key="launch.mode.cache_tag",
                   desc_key="launch.mode.cache_desc",
                   features_key="launch.mode.cache_features",
                   button_key="launch.mode.cache_btn",
                   command=lambda: self.choose("cache"))
        self._card(row, 1, icon="api",
                   title_key="launch.mode.api_title",
                   tag_key="launch.mode.api_tag",
                   desc_key="launch.mode.api_desc",
                   features_key="launch.mode.api_features",
                   button_key="launch.mode.api_btn",
                   command=lambda: self.choose("api"))

    def _centered_row(self) -> ttk.Frame:
        """两列卡片行：固定高度并垂直居中，避免窗口拉高后卡片被拉成一块空白。"""
        wrap = ttk.Frame(self.body, style="TFrame")
        wrap.pack(fill="both", expand=True, pady=(16, 0))
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)
        wrap.rowconfigure(2, weight=1)
        row = ttk.Frame(wrap, style="TFrame")
        row.grid(row=1, column=0, sticky="ew")
        row.columnconfigure(0, weight=1, uniform="mode")
        row.columnconfigure(1, weight=1, uniform="mode")
        return row

    def _card(self, parent, col: int, *, icon: str, title_key: str,
              desc_key: str, button_key: str, command,
              tag_key: str | None = None, features_key: str | None = None) -> None:
        """一张整体可点的模式卡片：图标 + 标题 + 标签 + 说明 + 主按钮。"""
        pad_x, pad_top = scale(self.root, 24), scale(self.root, 22)
        # 底部留白比顶部大：按钮不再贴着卡片下边缘，卡片整体也更修长
        pad_bottom = scale(self.root, 32)
        card = ttk.Frame(parent, style="Card.TFrame",
                         padding=(pad_x, pad_top, pad_x, pad_bottom),
                         height=scale(self.root, 285))
        card.grid(row=0, column=col, sticky="nsew",
                  padx=(0, 10) if col == 0 else (10, 0))
        card.grid_propagate(False)              # 高度固定，窗口拉高时不被拉成空白
        card.columnconfigure(0, weight=1)
        card.rowconfigure(5, weight=1)          # 说明与按钮之间的弹性留白
        # 说明统一预留两行高度：否则左侧说明两行、右侧一行，下面的特性行会错位，
        # 两张卡片看起来就不对称了。
        line = tkfont.Font(root=self.root, font=(FONT, 9)).metrics("linespace")
        card.rowconfigure(3, minsize=line * 2 + 6)

        icon_cv = make_icon(card, icon, size=38, bg=CARD)
        icon_cv.grid(row=0, column=0, sticky="w")

        title = self._T(ttk.Label(card, style="CardTitle.TLabel"), title_key)
        title.grid(row=1, column=0, sticky="w", pady=(14, 2))

        tag = None
        if tag_key is not None:
            tag = self._T(ttk.Label(card, style="CardTag.TLabel"), tag_key)
            tag.grid(row=2, column=0, sticky="w", pady=(0, 8))

        desc = self._T(ttk.Label(card, style="CardDesc.TLabel",
                                 wraplength=scale(self.root, 300), justify="left"),
                       desc_key)
        desc.grid(row=3, column=0, sticky="nw")

        features = None
        if features_key is not None:
            features = self._T(ttk.Label(card, style="CardHint.TLabel",
                                         wraplength=scale(self.root, 320),
                                         justify="left"), features_key)
            features.grid(row=4, column=0, sticky="nw", pady=(8, 0))

        button = self._T(
            PillButton(card, variant="primary", font_size=10, command=command),
            button_key)
        button.grid(row=6, column=0, sticky="we", pady=(18, 0))

        parts = {"card": card, "icon": icon_cv, "title": title, "desc": desc}
        if tag is not None:
            parts["tag"] = tag
        if features is not None:
            parts["features"] = features

        clickable = [card, icon_cv, title, desc]
        clickable += [tag] if tag else []
        clickable += [features] if features else []
        for widget in clickable:
            widget.bind("<Button-1>", lambda _e, cmd=command: cmd())
            try:
                widget.configure(cursor="hand2")
            except tk.TclError:
                pass
        # 悬停时整卡提亮；按钮自己也有 Enter/Leave，故用 add="+" 追加
        for widget in clickable + [button]:
            widget.bind("<Enter>", lambda _e, p=parts: self._hover(p, True), add="+")
            widget.bind("<Leave>", lambda _e, p=parts: self._hover(p, False), add="+")

    def _hover(self, parts: dict, on: bool) -> None:
        """切换整张卡片的悬停配色（底色 + 标题 / 标签 / 说明 + 图标底色）。"""
        suffix = "Hover" if on else ""
        parts["card"].configure(style=f"Card{suffix}.TFrame")
        parts["icon"].configure(bg=CARD_HOVER if on else CARD)
        parts["title"].configure(style=f"Card{suffix}Title.TLabel")
        parts["desc"].configure(style=f"Card{suffix}Desc.TLabel")
        if "tag" in parts:
            parts["tag"].configure(style=f"Card{suffix}Tag.TLabel")
        if "features" in parts:
            parts["features"].configure(style=f"Card{suffix}Hint.TLabel")

    # ---------- 选择模式 ----------
    def choose(self, mode: str) -> None:
        """销毁模式选择界面，把选定的模式构建进**同一根窗口**。

        ``mode`` 取 ``"api"``（在线挑选器）或 ``"cache"``（缓存挑选器）。
        """
        self._disable_lang_support()          # 选择界面即将销毁，先注销其刷新回调
        for child in self.root.winfo_children():
            child.destroy()
        for seq in ("<Control-a>", "<Escape>"):
            try:
                self.root.unbind(seq)
            except tk.TclError:
                pass

        if mode == "cache":
            from tgp.ui import cache_app
            self.app = cache_app.CacheApp(self.root)
        else:
            from tgp.ui import online_app
            self.app = online_app.App(self.root)

    def _on_close(self) -> None:
        """关闭窗口（尚未选择模式时）。"""
        self._disable_lang_support()
        self.root.destroy()


def main() -> None:
    """入口：建窗口并进入 Tk 主循环。

    数据位置若已选过则直接解析；没选过则由 :class:`Launcher` 在窗口内先询问。
    """
    root = tk.Tk()
    app_paths.ensure_resolved()
    ui_kit.enable_file_log(app_paths.data_dir() / "logs" / "tg_picker.log")
    Launcher(root)
    root.mainloop()


if __name__ == "__main__":
    main()
