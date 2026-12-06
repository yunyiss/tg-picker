"""两模式 UI 结构一致性自检（构建真实窗口后逐项比对）。

对应用户"两模式全流程走查、确认所有可统一的细节均已对齐"的要求：除模式特有的
条目外，操作条版式、进度/状态位置、分区标题、空状态提示在两模式下必须完全一致。
"""
from __future__ import annotations

import datetime
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace

import pytest

from tgp import i18n, ui_kit
from tgp.core import cache_source as cs
from tgp.core.save_report import SaveReport
from tgp.ui import cache_app as cp
from tgp.ui import online_app as tp
from tgp.ui import style as ui_style
from tgp.ui.widgets import PillButton

TEXTUAL_CLASSES = ("TButton", "TLabel", "TCheckbutton", "Checkbutton")


class _FakeMsg:
    """假消息对象：仅用于构造一条 MediaItem。"""

    media = None


def _side(widget) -> str:
    """控件在其父容器里的 pack 方向；未使用 pack 时返回空串。"""
    return str(widget.pack_info()["side"]) if widget.winfo_manager() == "pack" else ""


def _texts(frame, side: str) -> list[str]:
    """取该容器里指定 pack 方向、且 text 非空的子控件文案（创建顺序）。

    空文本控件（如空闲时留空的视图概览标签）不计入——否则会干扰"左侧控件顺序"断言。
    """
    out: list[str] = []
    for w in frame.winfo_children():
        if _side(w) != side:
            continue
        if w.winfo_class() not in TEXTUAL_CLASSES and not isinstance(w, PillButton):
            continue
        try:
            text = str(w.cget("text"))
        except tk.TclError:
            continue
        if text:
            out.append(text)
    return out


def _buttons(frame, side: str) -> list:
    """取该容器里指定方向的按钮（含自绘圆角按钮）。"""
    return [w for w in frame.winfo_children()
            if (w.winfo_class() == "TButton" or isinstance(w, PillButton))
            and _side(w) == side]


@pytest.fixture()
def two_apps(tk_root):
    """并排建两个模式窗口（各自独立顶层窗口），退出时统一关闭。"""
    i18n.set_language("zh")                 # 断言文案前固定语言
    other = tk.Toplevel(tk_root.master)
    cache_app = cp.CacheApp(tk_root)
    online_app = tp.App(other)
    yield cache_app, online_app
    for app in (cache_app, online_app):
        try:
            app._on_close()
        except tk.TclError:
            pass


@pytest.mark.gui
def test_action_bar_layout_matches_between_modes(two_apps):
    """操作条版式一致：第 1 行=保存到；第 2 行=选择操作（左）+ 主按钮/取消（右）。"""
    cache_app, online_app = two_apps
    cache_app.root.update()          # 先完成布局，下面的按钮坐标断言才有意义
    c_row1, c_row2 = cache_app.e_out.master, cache_app.b_save.master
    o_row1, o_row2 = online_app.e_out.master, online_app.b_dl.master

    # 第 1 行：右侧依次为浏览 / 打开目录（先 pack 右侧按钮，避免被输入框挤窄）
    expect_row1 = [i18n.t("common.browse"), i18n.t("common.open_dir")]
    for row in (c_row1, o_row1):
        right = sorted(_buttons(row, "right"), key=lambda w: w.winfo_x())
        assert [str(w.cget("text")) for w in right] == expect_row1

    # 第 2 行左侧：计数 + 全选 / 反选 / 清除选择（两模式同序）
    expect_sel = [i18n.t("common.count_none"), i18n.t("common.select_all"),
                  i18n.t("common.invert"), i18n.t("common.clear_sel")]
    assert _texts(c_row2, "left") == expect_sel
    assert _texts(o_row2, "left") == expect_sel

    # 视图概览：两模式都移到命令栏，不再和选择按钮挤在操作条
    for app in (cache_app, online_app):
        assert str(app.l_overview.cget("style")) == "Status.TLabel"
        assert app.l_overview.master is app.command_row, "概览应位于命令栏"

    # 空闲时取消按钮完全隐藏，右侧只有主按钮
    for app, row in ((cache_app, c_row2), (online_app, o_row2)):
        assert app.b_cancel.winfo_manager() == "", "空闲时取消按钮不应占位"
        right = _buttons(row, "right")
        assert len(right) == 1 and right[0].variant == "primary"

    # 忙碌时才出现取消按钮，且位于主按钮右侧
    cache_app.set_busy(True)
    online_app.set_busy(True)
    cache_app.root.update()
    for row in (c_row2, o_row2):
        right = sorted(_buttons(row, "right"), key=lambda w: w.winfo_x())
        assert str(right[0].cget("text")) == i18n.t("common.cancel"), "取消应在主按钮左侧"
        assert right[-1].variant == "primary", "主按钮应位于最右"
    cache_app.set_busy(False)
    online_app.set_busy(False)


@pytest.mark.gui
def test_sidebar_switches_between_rail_and_full_panel(tk_root):
    """单页侧栏：展开=完整面板，收起=窄条，两者互斥不叠加。"""
    i18n.set_language("zh")
    app = cp.CacheApp(tk_root)
    shell = app.shell
    assert shell.panel.winfo_manager() == "pack", "默认应展开完整侧栏"
    assert shell.rail.winfo_manager() == "", "展开时不应再显示窄条"
    assert shell.panel_canvas.winfo_manager() == "pack", "侧栏内容应放在可滚动画布中"

    shell.toggle_sidebar()
    tk_root.update()
    assert shell.panel.winfo_manager() == "", "收起后只应保留窄条"
    assert shell.rail.winfo_manager() == "pack", "收起时应显示窄条"

    shell.toggle_sidebar()
    tk_root.update()
    assert shell.panel.winfo_manager() == "pack", "再次点击应能重新展开"
    assert shell.rail.winfo_manager() == "", "展开后窄条必须整条移除"
    app._on_close()


@pytest.mark.gui
def test_progress_and_status_positions_match(two_apps):
    """进度条在左、状态在右，且两者同属一个状态栏容器。"""
    cache_app, online_app = two_apps
    cache_app._show_progress()               # 缓存模式进度条按需出现
    try:
        for app in (cache_app, online_app):
            assert app.pb.master is app.l_status.master, "进度条与状态应同一容器"
            assert _side(app.l_status) == "right"
            assert _side(app.pb) == "left"
    finally:
        cache_app._hide_progress()


def test_card_palette_is_shared():
    """两模式的卡片色板必须来自同一处——这是选中态视觉一致的前提。"""
    assert cp.CARD == tp.CARD == ui_style.CARD
    assert cp.CARD_HOVER == tp.CARD_HOVER == ui_style.CARD_HOVER
    assert cp.CARD_SEL == tp.CARD_SEL == ui_style.CARD_SEL
    assert cp.CORNER == tp.CORNER, "两模式卡片圆角半径应一致"


def test_card_geometry_is_shared():
    """两模式的卡片几何必须**同源**（尺寸 / 间隙 / 图片方框 / 缩略图 / 圆角）。

    此前 API 模式自持一套尺寸（卡片 168x205、缩略图 150、无图片方框），与缓存模式
    （164x196、140、144 方框）不一致，观感上 API 卡片偏大、缩略图偏挤。现统一由
    ui_kit 提供，本用例防止任何一侧再写回本地字面量造成漂移。
    """
    assert (cp.CARD_W, cp.CARD_H) == (tp.CARD_W, tp.CARD_H) \
        == (ui_kit.CARD_W, ui_kit.CARD_H)
    assert cp.IMG_BOX == tp.IMG_BOX == ui_kit.IMG_BOX
    # THUMB（缩略图边长上限）：缓存模式的缩略图由 cache_source 生成（THUMB 直接取自
    # ui_kit），其 GUI 侧只经共享占位图间接使用；API 侧仍直接引用。
    assert tp.THUMB == ui_kit.THUMB
    assert cp.GAP == tp.GAP == ui_kit.GAP
    # API 的单元格画布即卡片本身；缓存模式的步距 = 卡片 + 间隙，两者步距一致
    assert (tp.CELL_W, tp.CELL_H) == (cp.CARD_W, cp.CARD_H)
    assert (cp.CELL_W, cp.CELL_H) == (cp.CARD_W + cp.GAP, cp.CARD_H + cp.GAP)


@pytest.mark.gui
def test_progressbar_style_is_shared(two_apps):
    """UI-2：两模式进度条引用**同一个**样式名（配色定义也同源，避免一处改一处漏）。"""
    cache_app, online_app = two_apps
    assert cache_app.pb.cget("style") == online_app.pb.cget("style") == \
        ui_style.PROGRESS_STYLE


@pytest.mark.gui
def test_secondary_label_style_is_shared(two_apps):
    """2-2：次级标签样式 ``Sub.TLabel`` 已统一注册、解析为二级文字色。

    回归：缓存模式的筛选栏标签引用了**未注册**的 ``Sub.TLabel``，会静默回退成
    ``TLabel`` 的一级文字色（偏亮），与 API 模式不一致。
    """
    cache_app, _online_app = two_apps
    st = ttk.Style()
    assert st.lookup("Sub.TLabel", "foreground") == ui_style.SUB
    # 缓存筛选栏确实在使用这个次级样式（修复前它未被注册 → 回退成一级色）
    used = [str(w.cget("style")) for w in cache_app.e_search.master.winfo_children()
            if str(w.winfo_class()) == "TLabel"]
    assert "Sub.TLabel" in used, used


@pytest.mark.gui
def test_selected_count_label_matches(two_apps):
    """「已选 N 个」计数：两模式同款样式、同位置，且选中后同步更新。"""
    cache_app, online_app = two_apps
    for app in (cache_app, online_app):
        assert str(app.l_count.cget("style")) == "Count.TLabel"
        assert str(app.l_count.cget("text")) == i18n.t("common.count_none")
    assert online_app.l_count.master is online_app.b_dl.master, "计数应与主按钮同一行"

    it = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10), kind="photo",
                      size=2048, file_name=None, mime="image/jpeg", msg=_FakeMsg())
    online_app.items.append(it)
    online_app.add_item_cell(it)
    assert online_app.l_count.cget("text") == i18n.t("common.count_none")
    assert it.cell.itemcget(it.badge, "state") == "hidden", "未选中不应显示徽标"
    assert it.cell.winfo_reqwidth() == tp.CELL_W, "单元格画布应保持固定尺寸"
    online_app.set_selected(it, True)
    online_app.update_count()
    assert str(online_app.l_count.cget("text")) == i18n.t(
        "common.count_selected", n=1, size=tp.human_size(2048))
    # 选中态视觉与缓存模式同一套：圆角卡片 + 强调色描边 + 淡蓝底 + 右上角圆形对勾徽标
    assert it.cell.itemcget(it.card, "outline") == ui_style.ACCENT
    assert it.cell.itemcget(it.card, "fill") == ui_style.CARD_SEL
    assert it.cell.itemcget(it.badge, "state") == "normal"
    assert it.cell.itemcget(it.badge_txt, "text") == "✓"
    # 卡片底是圆角多边形（不是直角矩形），与缓存模式同半径
    assert len(it.cell.coords(it.card)) > 8, "卡片底应为圆角多边形而非矩形"


@pytest.mark.gui
def test_api_thumb_items_switch(tk_root):
    """缩略图到位 / 取不到时，Canvas 图元正确切换（替换原先的 Label 逻辑）。"""
    from PIL import Image

    i18n.set_language("zh")
    app = tp.App(tk_root)
    it = tp.MediaItem(msg_id=7, date=datetime.datetime(2026, 10, 10), kind="photo",
                      size=100, file_name=None, mime="image/jpeg", msg=_FakeMsg())
    app.items.append(it)
    app.add_item_cell(it)
    app.by_id[it.msg_id] = it

    app._msg_thumb(("thumb", it.msg_id, Image.new("RGB", (60, 40), "red")))
    assert it.cell.itemcget(it.img, "state") == "normal"
    assert it.cell.itemcget(it.img_txt, "state") == "hidden"
    assert it.photo is not None, "必须持有 PhotoImage 引用"

    app._msg_thumb(("thumb", it.msg_id, None))
    assert it.thumb_failed is True
    assert it.cell.itemcget(it.img, "state") == "hidden"
    assert it.cell.itemcget(it.img_txt, "state") == "normal"
    assert it.cell.itemcget(it.img_txt, "text") == i18n.t("cell.no_preview")
    app._on_close()


@pytest.mark.gui
def test_api_video_cell_has_tag_and_placeholder(tk_root):
    """UI-1：API 视频单元格有与缓存**同一套**的「视频」角标与灰色占位图。

    此前 API 的 ``add_item_cell`` 既不画角标，取不到封面时也只显示「无预览」文字，
    与缓存模式的视频观感不一致；修复后两者共用同一份几何/配色与占位图。
    """
    from PIL import Image

    i18n.set_language("zh")
    app = tp.App(tk_root)
    it = tp.MediaItem(msg_id=8, date=datetime.datetime(2026, 10, 10), kind="video",
                      size=100, file_name=None, mime="video/mp4", msg=_FakeMsg())
    app.items.append(it)
    app.by_id[it.msg_id] = it
    app.add_item_cell(it)

    # 角标几何/配色与占位图实现均**同源**自 ui_kit（两模式只能同时变）
    assert (tp.TAG_W, tp.TAG_H, tp.TAG_RADIUS) == \
        (cp.TAG_W, cp.TAG_H, cp.TAG_RADIUS) == \
        (ui_kit.TAG_W, ui_kit.TAG_H, ui_kit.TAG_RADIUS)
    assert tp.TAG_BG == cp.TAG_BG == ui_kit.TAG_BG
    assert tp.TAG_FG == cp.TAG_FG == ui_kit.TAG_FG
    assert tp.video_placeholder is ui_kit.video_placeholder

    # 视频创建后即显示占位图 + 角标（既不是「…」也不是「无预览」）
    assert it.cell.itemcget(it.img, "state") == "normal"
    assert it.cell.itemcget(it.img_txt, "state") == "hidden"
    assert it.cell.itemcget(it.tag, "state") == "normal"
    assert it.cell.itemcget(it.tag_txt, "state") == "normal"
    assert it.cell.itemcget(it.tag_txt, "text") == i18n.t("cell.video_tag")
    assert app._video_placeholder().width() == ui_kit.THUMB, "占位图应为共用实现"

    # 拿到真实封面：替换为封面，角标仍在
    app._msg_thumb(("thumb", it.msg_id, Image.new("RGB", (60, 40), "red")))
    assert it.cell.itemcget(it.img, "state") == "normal"
    assert it.cell.itemcget(it.tag, "state") == "normal"

    # 封面取不到：回退占位图 + 角标（而非「无预览」）
    app._msg_thumb(("thumb", it.msg_id, None))
    assert it.thumb_failed is True
    assert it.cell.itemcget(it.img, "state") == "normal", "视频取不到封面应回退占位图"
    assert it.cell.itemcget(it.img_txt, "state") == "hidden"
    assert it.cell.itemcget(it.tag, "state") == "normal"
    app._on_close()


@pytest.mark.gui
def test_sidebar_scrolls_to_bottom_when_window_is_short(tk_root):
    """窗口变矮时侧栏内容不能被截断：内容高于可视区，且能滚到底。"""
    i18n.set_language("zh")
    app = cp.CacheApp(tk_root)
    try:
        app._toggle_more()                    # 展开高级项，确保内容足够长
        tk_root.minsize(1, 1)
        tk_root.geometry("1000x560")
        tk_root.update()
        shell = app.shell
        shell.panel_canvas.update_idletasks()
        bbox = shell.panel_canvas.bbox("all")
        assert bbox is not None
        assert bbox[3] > shell.panel_canvas.winfo_height(), "内容应高于可视区"
        shell.panel_canvas.yview_moveto(1.0)
        assert shell.panel_canvas.yview()[1] > 0.99, "应能滚动到最底部"
    finally:
        app._on_close()


@pytest.mark.gui
def test_sidebar_content_stays_at_top_when_it_fits(tk_root):
    """内容比视口矮时不能出现顶部空白，也不能再向上滑动。"""
    i18n.set_language("zh")
    app = cp.CacheApp(tk_root)
    try:
        tk_root.minsize(1, 1)
        tk_root.geometry("1000x900")
        tk_root.update()
        shell = app.shell
        shell.panel_canvas.update_idletasks()
        first = shell.section_labels[0]
        offset = first.winfo_rooty() - shell.panel_canvas.winfo_rooty()
        assert offset < 40, f"首个分组应贴近顶部，实际偏移 {offset}"
        shell.panel_canvas.yview_moveto(0.5)
        assert shell.panel_canvas.yview()[0] == 0.0, "内容放得下时不应能向上/向下滚动"
    finally:
        app._on_close()


@pytest.mark.gui
def test_sidebar_sections_match(two_apps):
    """两模式都用单页分组侧栏，且分组顺序一致。"""
    cache_app, online_app = two_apps
    expected = {
        cache_app: ("cache.section.source", "cache.section.view",
                    "cache.section.advanced"),
        online_app: ("online.section.account", "online.section.load",
                     "online.section.save"),
    }
    for app, keys in expected.items():
        labels = [str(w.cget("text")) for w in app.shell.section_labels]
        assert labels == [i18n.t(key) for key in keys], labels
        assert len(app.shell.sections) == len(keys)
        assert str(app.shell.section_labels[0].cget("style")) == "Section.TLabel"


@pytest.mark.gui
def test_report_is_shown_in_log_drawer(two_apps, tmp_path):
    """保存报告写进日志抽屉，不再自动弹独立窗口；按钮按需打开。"""
    cache_app, online_app = two_apps
    for index, app in enumerate((cache_app, online_app)):
        report = SaveReport("cache" if index == 0 else "api")
        report.add("x", "failed.jpg", "failed", error="boom")
        path = report.write(tmp_path / f"r{index}")
        assert path is not None
        app._log_report(path, open_drawer=True)
        tk_root = app.root
        tk_root.update()
        assert app.log_drawer.is_open, "有问题的报告应自动展开日志抽屉"
        assert str(app.b_report.cget("state")) == "normal"
        text = app.log_drawer.txt.get("1.0", "end")
        assert "failed.jpg" in text and "boom" in text


@pytest.mark.gui
def test_sidebar_widgets_fit_content_width(two_apps):
    """侧栏控件不得横向溢出：输入框/下拉/提示都要落在内容区内。"""
    cache_app, online_app = two_apps
    for app in (cache_app, online_app):
        app.root.minsize(1, 1)
        app.root.geometry("1000x700")    # 接近最小窗口，检查响应式宽度
        app._toggle_more()               # 展开高级项，连同隐藏内容一起检查
        if "online.section.load" in app.shell.sections:
            app.shell.set_section_visible("online.section.load", True)
        app.root.update()

    for app in (cache_app, online_app):
        canvas = app.shell.panel_canvas
        left = canvas.winfo_rootx()
        limit = left + canvas.winfo_width()

        def walk(widget, *, limit=limit, app=app):
            for child in widget.winfo_children():
                if child.winfo_manager() and child.winfo_ismapped():
                    right = child.winfo_rootx() + child.winfo_width()
                    assert right <= limit + 2, (
                        f"{app.__class__.__name__} 侧栏控件溢出：{child} "
                        f"right={right} limit={limit}")
                walk(child)

        walk(app.shell.panel_inner)


@pytest.mark.gui
def test_empty_state_matches(two_apps):
    """空状态：两模式都是带图标/说明/主按钮的组件，并有真实动作。"""
    cache_app, online_app = two_apps
    for app in (cache_app, online_app):
        assert str(app.l_empty.cget("style")) == "Empty.TFrame"
        assert app.l_empty.winfo_manager() == "place", "无内容时应显示空态"
        assert app.l_empty.action_button.cget("text"), "空状态必须有主按钮"
    assert cache_app.l_empty.action_button.cget("text") == i18n.t("cache.empty_action")
    assert online_app.l_empty.action_button.cget("text") == i18n.t(
        "online.empty_action_login")
    cache_app.items.append(object())
    cache_app._update_empty_hint()
    assert cache_app.l_empty.winfo_manager() == "", "有内容后应隐藏空态"
    cache_app.items.pop()
    cache_app._update_empty_hint()
    assert cache_app.l_empty.winfo_manager() == "place"


@pytest.mark.gui
def test_more_settings_collapsed_by_default(two_apps):
    """高级项默认收起：点击「展开选项 / 更多设置」后才展开。"""
    cache_app, online_app = two_apps
    expected = {
        cache_app: "cache.advanced.show",
        online_app: "common.more_settings",
    }
    expanded = {
        cache_app: "cache.advanced.hide",
        online_app: "common.less_settings",
    }
    for app, key in expected.items():
        assert app.more_frame.winfo_manager() == "", "高级项默认应收起"
        assert app.b_more_settings.cget("text") == i18n.t(key)
        app.b_more_settings.invoke()
    cache_app.root.update()
    for app in (cache_app, online_app):
        assert app.more_frame.winfo_manager() == "pack", "点击后应展开"
        assert app.b_more_settings.cget("text") == i18n.t(expanded[app])


@pytest.mark.gui
def test_online_shift_click_selects_range(tk_root):
    """Shift+单击按当前顺序连选，语义与缓存模式一致。"""
    i18n.set_language("zh")
    app = tp.App(tk_root)
    items = []
    for i in range(3):
        it = tp.MediaItem(msg_id=100 + i, date=datetime.datetime(2026, 10, 10),
                          kind="photo", size=1000, file_name=None,
                          mime="image/jpeg", msg=_FakeMsg())
        app.items.append(it)
        app.add_item_cell(it)
        items.append(it)
    click = SimpleNamespace(state=0)
    shift_click = SimpleNamespace(state=0x0001)

    app.on_cell_click(click, items[0])                    # 单击 → 选中第 1 条
    assert items[0].selected and not items[1].selected
    app.on_cell_click(shift_click, items[2])              # Shift 连选 → 0..2 全选
    assert all(it.selected for it in items)
    app.on_cell_click(shift_click, items[1])              # Shift 点已选项 → 该段取消
    assert items[0].selected and not items[1].selected and not items[2].selected
    app._on_close()


@pytest.mark.gui
def test_cache_cancel_button_state_and_event(tk_root):
    """缓存模式取消按钮：空闲禁用、运行期可用，点击置位取消事件并给出反馈。"""
    i18n.set_language("zh")
    app = cp.CacheApp(tk_root)
    assert str(app.b_cancel.cget("state")) == "disabled"
    assert app.b_cancel.winfo_manager() == "", "空闲时取消按钮应隐藏"
    app.set_busy(True)
    assert str(app.b_cancel.cget("state")) == "normal"
    assert app.b_cancel.winfo_manager() == "pack", "运行期取消按钮应出现"
    app.on_cancel()
    assert app.cancel.is_set(), "点击取消应置位取消事件"
    assert app.l_status.cget("text") == i18n.t("common.cancel_req")
    app.set_busy(False)
    assert str(app.b_cancel.cget("state")) == "disabled"
    assert app.b_cancel.winfo_manager() == "", "结束后取消按钮应再次隐藏"
    app._on_close()


@pytest.mark.gui
def test_save_disabled_without_selection_and_bydate_in_more(two_apps):
    """无选择时主按钮禁用；「按日期分文件夹」收进更多设置。"""
    cache_app, online_app = two_apps
    assert str(cache_app.b_save.cget("state")) == "disabled"
    assert str(online_app.b_dl.cget("state")) == "disabled"
    assert cache_app.cb_bydate.master is cache_app.more_frame

    cache_app.items = [SimpleNamespace(
        entry=SimpleNamespace(rel="a.jpg"), size=120)]
    cache_app.selected = {"a.jpg"}
    cache_app.update_count()
    assert str(cache_app.b_save.cget("state")) == "normal"

    item = SimpleNamespace(selected=False, size=120)
    online_app.items = [item]
    online_app.update_count()
    assert str(online_app.b_dl.cget("state")) == "disabled"
    item.selected = True
    online_app.update_count()
    assert str(online_app.b_dl.cget("state")) == "normal"


@pytest.mark.gui
def test_online_grid_centered_with_spacer_columns(tk_root, monkeypatch):
    """API 网格靠两侧对称 spacer 列居中（与缓存模式一致），不留右侧大块空位。

    仅修正列数只解决"溢出"，取整余量还会全堆在右边；这里断言两侧各有一个 weight=1
    的空列，且列数变小后旧的右侧 spacer 权重被清零（否则会撑歪单元格间距）。
    """
    i18n.set_language("zh")
    app = tp.App(tk_root)
    try:
        app.columns = 0
        monkeypatch.setattr(app.canvas, "winfo_width", lambda: 1200)
        app.relayout()
        wide = app.columns
        assert wide >= 1
        assert int(app.inner.grid_columnconfigure(0)["weight"]) == 1, "左侧应有 spacer 列"
        assert int(app.inner.grid_columnconfigure(wide + 1)["weight"]) == 1, "右侧应有 spacer 列"

        monkeypatch.setattr(app.canvas, "winfo_width", lambda: 700)
        app.relayout()
        narrow = app.columns
        assert narrow < wide, "画布变窄后列数应减少"
        assert int(app.inner.grid_columnconfigure(wide + 1)["weight"]) == 0, \
            "旧的右侧 spacer 权重应被清零"
        assert int(app.inner.grid_columnconfigure(narrow + 1)["weight"]) == 1
    finally:
        app._on_close()


def _cache_item(rel: str) -> cp.MediaItem:
    """构造一条最小的缓存媒体（只为校验"下标→身份"用，不碰磁盘）。"""
    return cp.MediaItem(entry=cs.CacheEntry(
        cache_path=Path("dummy"), rel=rel, label="cache", mtime=1_700_000_000.0,
        enc_size=100, kind="image", ext=".jpg", size=100, thumb_key=rel))


@pytest.mark.gui
def test_cache_shift_click_after_list_shrinks_does_not_crash(tk_root):
    """回归（N6）：列表变短后 ``last_click`` 仍指向旧下标时，Shift 连选不得越界。

    ``last_click`` 记的是"条目在**当时**列表里的下标"，而筛选 / 排序 / 重扫都会换掉
    ``self.items``（条数还可能变少）。旧实现直接 ``range(lo, hi+1)`` 取
    ``self.items[i]``，越界会抛 ``IndexError``（修复前本用例可稳定复现）。
    """
    i18n.set_language("zh")
    app = cp.CacheApp(tk_root)
    app.items = [_cache_item(f"r{i}") for i in range(5)]
    app.all_items = list(app.items)
    app.columns = 5
    app._grid_x0 = 10
    app.last_click = 999                       # 遗留自更长的列表
    app._on_click(SimpleNamespace(x=10, y=30, state=0x0001))    # 修复前：IndexError
    assert all(str(it.entry.rel) in app.selected for it in app.items), "应选中所点条目"

    app.on_filter_change()                     # 换列表（筛选 / 排序）
    assert app.last_click is None, "列表重建后 last_click 应失效"
    app._on_close()


@pytest.mark.gui
def test_online_shift_click_after_reload_does_not_crash(tk_root, monkeypatch):
    """回归（N6）：API 模式重新加载（旧下标作废）后，Shift 连选不得越界。"""
    i18n.set_language("zh")
    app = tp.App(tk_root)
    items = [tp.MediaItem(msg_id=i, date=datetime.datetime(2026, 10, 10), kind="photo",
                          size=1, file_name=None, mime="image/jpeg", msg=_FakeMsg())
             for i in range(5)]
    for it in items:
        app.add_item_cell(it)
    app.items = list(items)
    app.last_click = 999                       # 遗留自上一批（条数更多）
    app.on_cell_click(SimpleNamespace(state=0x0001), items[0])   # 修复前：IndexError
    assert items[0].selected

    monkeypatch.setattr(app, "_do_load", lambda more: None)
    app.on_load()                              # 重新加载：旧下标必须作废
    assert app.last_click is None, "重新加载后 last_click 应失效"
    app._on_close()


@pytest.mark.gui
def test_both_modes_bind_linux_mouse_wheel(two_apps):
    """回归：X11（Linux）的滚轮是 Button-4/5，**不是** <MouseWheel>。

    此前只有缓存模式绑了这两个；API 模式只绑 <MouseWheel> → Linux 下指针停在缩略图
    网格或卡片上**完全滚不动**，只能拖滚动条（实测于 Linux 打包版）。
    """
    cache_app, online_app = two_apps
    for name, canvas in (("缓存", cache_app.canvas), ("API", online_app.canvas)):
        assert canvas.bind("<Button-4>"), f"{name}模式画布未绑 Button-4（Linux 上滚）"
        assert canvas.bind("<Button-5>"), f"{name}模式画布未绑 Button-5（Linux 下滚）"

    # API 的卡片是独立子控件：指针进入卡片会让画布解绑 bind_all，故卡片必须自己绑
    it = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10), kind="photo",
                      size=2048, file_name=None, mime="image/jpeg", msg=_FakeMsg())
    online_app.add_item_cell(it)
    assert it.cell.bind("<Button-4>"), "API 卡片未绑 Button-4"
    assert it.cell.bind("<Button-5>"), "API 卡片未绑 Button-5"
