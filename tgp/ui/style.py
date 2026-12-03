"""三个界面共用的 ttk 样式构造。

这里同时提供**共用的深色主题色板**（``BG`` / ``PANEL`` / ``FG`` …）与
**构造逻辑**（``use_clam`` / ``segmented_buttons``）：三个界面原先各自写死色值、
观感不一致，现已收敛为一处。缩略图边长等几何仍由各界面自行决定。

要点（本项目踩过的坑）：clam 主题会自绘浅色 chrome，只设 ``background`` /
``foreground`` 压不住；下面这些样式都显式覆盖了 ``bordercolor`` /
``lightcolor`` / ``darkcolor``。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from tgp.ui_kit import FONT

# ---------------------------------------------------------------------------
# 深色主题色板（三个界面共用，统一观感、避免各处数值漂移）
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 统一视觉 token：3 档灰 + Telegram 蓝。
#
# 说明：这里刻意把原先的 BAR / RAIL / FIELD / BTN / SEP / MUTED / MAT 全部
# 收敛为别名——界面只允许出现「石墨黑 / 面板灰 / 卡片灰 / Telegram 蓝」四种
# 主色，减少灰阶层级后，层级靠留白与描边表达，而不是靠七八种灰。
# ---------------------------------------------------------------------------
BG = "#0f1014"            # 石墨黑：窗口底 / 图标栏 / 图片内衬
PANEL = "#15161b"         # 面板灰：顶栏 / 侧栏 / 操作条 / 状态栏
CARD = "#1b1c22"          # 卡片灰：缩略图卡 / 输入框 / 次级按钮
CARD_HOVER = "#23252c"    # 卡片悬停
CARD_SEL = "#173a52"      # 选中：Telegram 蓝的深色版
BORDER = "#2a2c35"        # 唯一描边色
FG = "#f2f3f5"            # 一级文字
SUB = "#9ba1ab"           # 二级文字（提示 / 说明统一用它）
ACCENT = "#2aabee"        # Telegram 蓝（唯一强调色）
ACCENT_HOVER = "#45b8f0"
ACCENT_DIM = "#1e5a75"    # 蓝色弱化版（禁用态）

# 兼容旧引用的别名（值全部指回上面的四主色，禁止再写独立色值）
BAR = PANEL
RAIL = BG
SEP = BORDER
FIELD = CARD
BTN = CARD_HOVER
MUTED = SUB
CARD_BORDER = BORDER
MAT = BG


def use_clam(st: ttk.Style) -> None:
    """切到 ``clam`` 主题（本项目所有自绘样式的基准；失败则沿用当前主题）。"""
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass


def segmented_buttons(
    st: ttk.Style,
    *,
    base_bg: str,
    base_fg: str,
    hover_bg: str,
    hover_fg: str,
    accent: str,
    accent_hover: str,
    padding: tuple[int, int],
) -> None:
    """配置语言切换用的分段按钮：``Seg.TButton``（未选）/ ``SegOn.TButton``（选中）。

    未选态为平底灰字、选中态为强调色实底白字——用于替代 clam 下无法配色的单选钮。
    """
    st.configure("Seg.TButton", font=(FONT, 9), padding=padding,
                 background=base_bg, foreground=base_fg,
                 borderwidth=0, relief="flat",
                 bordercolor=base_bg, lightcolor=base_bg, darkcolor=base_bg)
    st.map("Seg.TButton",
           background=[("active", hover_bg)], foreground=[("active", hover_fg)])
    st.configure("SegOn.TButton", font=(FONT, 9, "bold"), padding=padding,
                 background=accent, foreground="#ffffff",
                 borderwidth=0, relief="flat",
                 bordercolor=accent, lightcolor=accent, darkcolor=accent)
    st.map("SegOn.TButton", background=[("active", accent_hover)])


# ---------------------------------------------------------------------------
# 进度条（两个模式**共用一份定义**，避免样式名 / 配色漂移——UI-2）
#
# clam 主题的进度条也由自绘图片构成，只设 ``background`` 会在两端留下浅色 chrome；
# 因此连 ``bordercolor`` / ``lightcolor`` / ``darkcolor`` 一起覆盖，并给禁用态一档暗色。
# ---------------------------------------------------------------------------
PROGRESS_STYLE = "Slim.Horizontal.TProgressbar"


def register_progressbar(st: ttk.Style) -> str:
    """注册共用的细轨进度条样式，返回样式名（两个模式都引用**这一个**名字）。"""
    st.configure(PROGRESS_STYLE, background=ACCENT, troughcolor="#14141a",
                 borderwidth=0, thickness=6,
                 bordercolor="#14141a", lightcolor=ACCENT, darkcolor=ACCENT)
    st.map(PROGRESS_STYLE, background=[("disabled", "#2b2b33")])
    return PROGRESS_STYLE


# ---------------------------------------------------------------------------
# 两个模式**共用**的 ttk 样式（原先两个界面各自注册一份、逐字重复）。
#
# 差异项由各界面另行声明：滚动条配色（两模式不同）。
# ---------------------------------------------------------------------------
def register_common(st: ttk.Style) -> None:
    """注册两个挑选器共用的容器 / 文字色阶 / 按钮 / 输入框 / 复选样式。

    内容与原两处实现逐项相同（缓存侧零视觉变化）；``Sub.TLabel`` 是二级文字色阶，
    此前缓存模式引用了它却**未注册**，会静默回退成 ``TLabel`` 的一级文字色——
    统一注册后两模式的次级标签颜色随之对齐。
    """
    # 容器：内容区 / 面板 / 状态栏 / 分隔线，靠明度差分档
    st.configure("TFrame", background=BG)
    st.configure("Panel.TFrame", background=PANEL)
    st.configure("Bar.TFrame", background=BAR)
    st.configure("Sep.TFrame", background=SEP)
    # 文字三级色阶（不再出现多种杂灰）
    st.configure("TLabel", background=PANEL, foreground=FG, font=(FONT, 9))
    st.configure("Title.TLabel", background=PANEL, foreground=FG,
                 font=(FONT, 12, "bold"))
    st.configure("Section.TLabel", background=PANEL, foreground=FG,
                 font=(FONT, 11, "bold"))
    # 模式标识（标题旁的小胶囊）：强调色的暗底 + 亮字，低调但一眼可辨
    st.configure("Badge.TLabel", background=ACCENT_DIM, foreground="#dbe7ff",
                 font=(FONT, 8, "bold"), padding=(8, 2))
    # 两段式侧栏：窄图标栏 + 展开面板
    st.configure("Rail.TFrame", background=RAIL)
    # 侧栏内的分区 Tab（参考图那种下划线 Tab）
    st.configure("Tab.TLabel", background=PANEL, foreground=SUB, font=(FONT, 9))
    st.configure("TabOn.TLabel", background=PANEL, foreground=FG,
                 font=(FONT, 10, "bold"))
    st.configure("TabLine.TFrame", background=ACCENT)
    st.configure("TabLineOff.TFrame", background=PANEL)
    st.configure("Sub.TLabel", background=PANEL, foreground=SUB, font=(FONT, 9))
    st.configure("Hint.TLabel", background=PANEL, foreground=MUTED, font=(FONT, 8))
    st.configure("Status.TLabel", background=PANEL, foreground=SUB, font=(FONT, 8))
    st.configure("Count.TLabel", background=PANEL, foreground=ACCENT,
                 font=(FONT, 11, "bold"))
    st.configure("BarStatus.TLabel", background=BAR, foreground=SUB, font=(FONT, 8))
    # 网格区空状态提示（底为内容区 BG，故不随 PANEL）
    st.configure("Empty.TLabel", background=BG, foreground=SUB, font=(FONT, 11))
    st.configure("Empty.TFrame", background=BG)
    st.configure("EmptyTitle.TLabel", background=BG, foreground=FG,
                 font=(FONT, 12, "bold"))
    st.configure("EmptyDesc.TLabel", background=BG, foreground=SUB,
                 font=(FONT, 9))
    # 按钮：统一高度，压掉 clam 的立体边框
    st.configure("TButton", font=(FONT, 9), padding=(12, 6),
                 background=BTN, foreground=FG,
                 borderwidth=0, focusthickness=0, relief="flat",
                 bordercolor=BTN, lightcolor=BTN, darkcolor=BTN)
    st.map("TButton",
           background=[("pressed", "#30323b"), ("active", "#2a2c34"),
                       ("disabled", PANEL)],
           foreground=[("disabled", MUTED)],
           bordercolor=[("active", BTN)], lightcolor=[("active", BTN)],
           darkcolor=[("active", BTN)])
    # 图标按钮（侧栏折叠等）：更紧凑，悬停时浮出底色
    st.configure("Icon.TButton", font=(FONT, 12), padding=(9, 3),
                 background=PANEL, foreground=SUB,
                 borderwidth=0, relief="flat",
                 bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL)
    st.map("Icon.TButton",
           background=[("active", BTN), ("pressed", SEP)],
           foreground=[("active", FG)],
           bordercolor=[("active", BTN)], lightcolor=[("active", BTN)],
           darkcolor=[("active", BTN)])
    # 主按钮
    st.configure("Accent.TButton", font=(FONT, 10, "bold"), padding=(18, 6),
                 background=ACCENT, foreground="#ffffff",
                 borderwidth=0, relief="flat",
                 bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT)
    st.map("Accent.TButton",
           background=[("pressed", "#1f8fcb"), ("active", ACCENT_HOVER),
                       ("disabled", ACCENT_DIM)],
           foreground=[("disabled", "#93a7c4")],
           bordercolor=[("active", ACCENT_HOVER)],
           lightcolor=[("active", ACCENT_HOVER)],
           darkcolor=[("active", ACCENT_HOVER)])
    # 输入框 / 下拉框：显式压掉 clam 的浅色描边
    st.configure("TEntry", fieldbackground=FIELD, foreground=FG, insertcolor=FG,
                 borderwidth=1, padding=6, relief="flat",
                 bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)
    st.map("TEntry",
           fieldbackground=[("disabled", PANEL), ("focus", FIELD)],
           foreground=[("disabled", MUTED)],
           bordercolor=[("focus", ACCENT)],
           lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)])
    st.configure("TCombobox", fieldbackground=FIELD, background=FIELD,
                 foreground=FG, arrowcolor=SUB, borderwidth=1, padding=5,
                 relief="flat", bordercolor=BORDER,
                 lightcolor=BORDER, darkcolor=BORDER)
    st.map("TCombobox",
           fieldbackground=[("readonly", FIELD)],
           foreground=[("readonly", FG)],
           bordercolor=[("focus", ACCENT)],
           lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)])
    # 复选框（clam 的 indicator 用 upper/lowerbordercolor 才生效）
    st.configure("TCheckbutton", background=PANEL, foreground=FG,
                 font=(FONT, 9), focusthickness=0, focuscolor=PANEL,
                 indicatorbackground=FIELD, indicatorforeground=ACCENT,
                 upperbordercolor=BORDER, lowerbordercolor=BORDER,
                 indicatorsize=14)
    st.map("TCheckbutton",
           background=[("active", PANEL)],
           foreground=[("active", FG)],
           indicatorbackground=[("selected", ACCENT), ("!selected", FIELD)],
           indicatorforeground=[("selected", "#ffffff")],
           upperbordercolor=[("selected", ACCENT), ("!selected", BORDER)],
           lowerbordercolor=[("selected", ACCENT), ("!selected", BORDER)])


def combobox_listbox_colors(root: tk.Misc) -> None:
    """让下拉列表（Tk 的 Listbox）也跟随深色主题（``option_add`` 需要 root）。"""
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
