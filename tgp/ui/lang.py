"""语言切换的界面机制（两个 GUI 共用）。

缓存挑选器与在线挑选器的控件构建方式完全不同（前者是 Canvas 图元虚拟化，
后者是真实的 Frame 网格），但**文案例登记与重刷逻辑**曾经逐字重复了一遍。
这里用 :class:`LangMixin` 收敛公共部分，差异留给子类的两个钩子：

- :meth:`LangMixin._retranslate_dynamic` —— 语言切换时需要重算的**动态**文本
  （如"已选 N 个"、Canvas 角标、占据位符的单元格文字）；
- :meth:`LangMixin._idle_status` —— 空闲时状态栏显示的文案。

另外，两模式**逐字相同**的几处界面骨架方法——消息分发 :meth:`LangMixin._handle`、
分隔线 :meth:`LangMixin._divider`、空状态 :meth:`LangMixin._update_empty_hint`
——也收敛在这里，避免两份实现各自漂移。

另一条约定：状态栏内容以 ``(语言键, 参数)`` 记录并可**按新语言原样重放**，
这样停留在"保存中 3/10"这类动态文本上时切换语言也能正确刷新。
"""
from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import Any

from tgp import i18n
from tgp.core.filters import FilterError
from tgp.i18n import t
from tgp.ui.widgets import PillButton

# 筛选解析失败的原因码 → 文案键（两个 GUI 共用）。
FILTER_REASON_KEYS = {
    "syntax": "filter.err.syntax",
    "field": "filter.err.field",
    "size": "filter.err.size",
    "date": "filter.err.date",
    "kind": "filter.err.kind",
}


def filter_error_text(exc: FilterError) -> str:
    """把筛选解析异常翻译成当前语言的用户提示。"""
    reason = t(FILTER_REASON_KEYS.get(exc.code, "filter.err.syntax"))
    return t("filter.invalid", clause=exc.clause or "-", reason=reason)


class LangMixin:
    """给 Tk 应用混入双语支持。

    子类需要：

    1. ``self.root`` 已存在（窗口）；
    2. 构建界面**之前**调用 :meth:`_init_lang_support`；
    3. 构建界面**之后**调用 :meth:`_enable_lang_support`；
    4. 覆写 :meth:`_retranslate_dynamic`、:meth:`_idle_status`、:meth:`_window_title`。

    登记静态文案请用 :meth:`_T`；文本由运行时函数拥有的控件（计数标签、主按钮、
    状态栏等）**不要**登记，改在 :meth:`_retranslate_dynamic` 里重算，否则两边
    会互相覆盖。
    """

    # 子类的界面/运行态提供的属性；在此声明，供类型检查识别（不产生运行时副作用）
    root: tk.Tk
    busy: bool
    l_status: ttk.Label
    items: list
    l_empty: ttk.Label
    _empty_shown: bool

    # ---- 生命周期 ----
    def _init_lang_support(self) -> None:
        """初始化文案登记表（须在构建界面之前调用）。"""
        self._tr_widgets: list[tuple[Any, str, dict]] = []
        self._lang_btn: PillButton | None = None
        self._status_fn: Callable[[], str] | None = None

    def _enable_lang_support(self) -> None:
        """注册语言切换回调（须在构建界面之后调用）。"""
        i18n.on_change(self.retranslate)

    def _disable_lang_support(self) -> None:
        """注销语言切换回调（窗口关闭时调用，避免残留监听者）。"""
        i18n.off_change(self.retranslate)

    # ---- 子类钩子 ----
    def _retranslate_dynamic(self) -> None:
        """语言切换时重算动态文本。默认无操作。"""

    def _idle_status(self) -> str:
        """空闲时状态栏文案（默认通用"就绪"）。"""
        return t("common.ready")

    def _window_title(self) -> str:
        """窗口标题。"""
        return t("app.cache_title")

    # ---- 静态文案登记 ----
    def _T(self, widget, key: str, **kw):
        """给控件设置 i18n 文案并登记，切换语言时统一重刷；返回该控件。"""
        widget.configure(text=t(key, **kw))
        self._tr_widgets.append((widget, key, kw))
        return widget

    # ---- 语言切换按钮 ----
    def _build_lang_switch(self, parent) -> ttk.Frame:
        """在 ``parent`` 右侧创建一个语言切换按钮。

        只保留一个按钮，按钮上显示**另一种**语言的名称：中文界面显示 ``English``，
        英文界面显示 ``中文``，点一下即切换，比原先并排两个分段按钮更省地方。
        """
        box = ttk.Frame(parent, style=getattr(self, "_lang_box_style", "TFrame"))
        box.pack(side="right", padx=(0, 12))
        self._lang_btn = PillButton(
            box, variant="secondary", font_size=9, bold=False,
            padx=14, pady=6, command=self.on_lang_toggle)
        self._lang_btn.pack(side="left")
        self._sync_lang_buttons()
        return box

    def _sync_lang_buttons(self) -> None:
        """把按钮文案更新为「另一种语言」的名称。"""
        if self._lang_btn is None:
            return
        cur = i18n.get_language()
        langs = i18n.available()
        other = next((code for code in langs if code != cur), cur)
        self._lang_btn.configure(text=langs[other])

    def on_lang_toggle(self) -> None:
        """在已登记的语言之间切换（目前是中文 / English 两选一）。"""
        cur = i18n.get_language()
        langs = list(i18n.available())
        if len(langs) < 2:
            return
        idx = langs.index(cur) if cur in langs else -1
        self.on_lang_change(langs[(idx + 1) % len(langs)])

    def on_lang_change(self, code: str) -> None:
        """切换语言：触发全局刷新并记住偏好。"""
        if code == i18n.get_language():
            return
        i18n.set_language(code)
        i18n.save_language(code)

    # ---- 刷新 ----
    def retranslate(self) -> None:
        """语言切换后重刷窗口全部文案（静态登记 + 子类动态部分 + 状态栏 + 标题）。"""
        for widget, key, kw in self._tr_widgets:
            try:
                widget.configure(text=t(key, **kw))
            except tk.TclError:
                pass          # 控件已销毁（窗口正在关闭）
        self._retranslate_dynamic()
        self._render_status()
        try:
            self.root.title(self._window_title())
        except tk.TclError:
            pass
        self._sync_lang_buttons()

    # ---- 状态栏（可重放）----
    def set_status(self, key: str, **kw) -> None:
        """设置状态栏文案（记下 key+参数，切换语言时按新语言重放）。"""
        self._status_fn = (lambda k=key, a=dict(kw): t(k, **a))
        self.l_status.configure(text=self._status_fn())

    def _render_status(self) -> None:
        """按当前语言重放状态栏；无重放内容且空闲时回到空闲文案。"""
        if self._status_fn is not None:
            self.l_status.configure(text=self._status_fn())
        elif not self.busy:
            self.l_status.configure(text=self._idle_status())

    # ---- 两模式逐字相同的界面骨架方法（收敛到此处，避免两份实现漂移）----
    def _handle(self, msg: tuple) -> None:
        """按消息类型分发到 ``self._msg_<类型>``；未定义的类型直接忽略。

        消息由后台线程经 ``ui_q`` 投递，统一在这里（主线程）消费。
        """
        handler = getattr(self, f"_msg_{msg[0]}", None)
        if handler is not None:
            handler(msg)

    def _divider(self) -> None:
        """一条 1px 分隔线，用于划分区域。"""
        ttk.Frame(self.root, style="Sep.TFrame", height=1).pack(fill="x", side="top")

    def _update_empty_hint(self) -> None:
        """无内容时显示空状态提示，有内容时隐藏（两种模式同一交互）。"""
        show = not self.items
        if show == self._empty_shown:
            return
        if show:
            self.l_empty.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.l_empty.place_forget()
        self._empty_shown = show