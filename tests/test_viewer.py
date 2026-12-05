"""查看器回归：可视状态纯逻辑 + 关键 GUI 交互。

纯逻辑用例不依赖显示器；GUI 用例标记 ``gui``，无显示器时自动跳过。
"""
from __future__ import annotations

import threading
import time

import pytest
from PIL import Image

from tgp import i18n
from tgp.ui.viewer import (
    ZOOM_MAX,
    LoadResult,
    MediaViewer,
    ViewerItem,
    ViewerState,
    clamp_offset,
    fitted_size,
)


def test_fitted_size_keeps_aspect_ratio() -> None:
    # 横向窗口：宽是约束边
    assert fitted_size(1000, 500, 4000, 1000) == (1000, 250)
    # 纵向窗口：高是约束边
    assert fitted_size(400, 800, 1000, 2000) == (400, 800)
    # 小图也会铺满窗口（源图很小时放大后必然偏软，但不会缩成一个小点）
    assert fitted_size(1000, 800, 400, 300) == (1000, 750)
    assert fitted_size(1000, 800, 40, 30) == (1000, 750)
    # 非法尺寸不抛错
    assert fitted_size(0, 0, 10, 10) == (0.0, 0.0)


def test_clamp_offset_limits_to_image_edge() -> None:
    # 图片比窗口小：只能居中
    assert clamp_offset(50, -50, 200, 100, 400, 300) == (0.0, 0.0)
    # 图片比窗口大：最大偏移是溢出部分的一半
    assert clamp_offset(999, -999, 600, 500, 400, 300) == (100.0, -100.0)
    assert clamp_offset(-999, 999, 600, 500, 400, 300) == (-100.0, 100.0)


def test_state_navigation_clamps_at_ends() -> None:
    st = ViewerState(3)
    assert st.index == 0
    assert st.prev() == 0            # 首条再往前仍是首条
    assert st.next() == 1
    assert st.next() == 2
    assert st.next() == 2            # 末条再往后仍是末条
    assert st.first() == 0
    assert st.last() == 2
    assert st.goto(99) == 2
    assert st.goto(-5) == 0


def test_state_empty_list_is_safe() -> None:
    st = ViewerState(0)
    assert st.index == 0
    assert st.next() == 0
    assert st.prev() == 0
    assert st.last() == 0


def test_state_zoom_and_pan() -> None:
    st = ViewerState(1)
    assert st.zoom == 1.0
    st.zoom_in()
    assert st.zoom > 1.0
    st.set_zoom(999)
    assert st.zoom == ZOOM_MAX
    st.set_zoom(0.1)
    assert st.zoom == 1.0
    assert (st.offset_x, st.offset_y) == (0.0, 0.0)

    # 放大后才允许平移；平移量受边界夹紧
    st.set_zoom(2.0)
    st.pan(1000, 1000, 400, 300, 400, 300)
    assert st.offset_x > 0 and st.offset_y > 0
    st.pan(-9999, -9999, 400, 300, 400, 300)
    assert st.offset_x < 0 and st.offset_y < 0


def test_state_switching_item_resets_view() -> None:
    st = ViewerState(3, index=0)
    st.set_zoom(3.0)
    st.pan(100, 100, 400, 300, 400, 300)
    st.next()
    assert st.zoom == 1.0
    assert (st.offset_x, st.offset_y) == (0.0, 0.0)


def _pump(root, predicate, timeout: float = 8.0) -> bool:
    """驱动 Tk 事件循环直到条件成立或超时。

    CI（尤其 Windows runner）上单次 update 可能被系统调度拖慢；默认给足 8 秒，
    避免把「机器慢」误判成产品回归。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _items(n: int = 3) -> list[ViewerItem]:
    return [ViewerItem(name=f"item{i}.jpg", kind="image", size=1000 * (i + 1),
                       mtime=1_700_000_000 + i, source="缓存")
            for i in range(n)]


@pytest.mark.gui
def test_viewer_navigates_saves_and_closes(tk_root) -> None:
    i18n.set_language("zh")
    calls: list[int] = []

    def loader(index: int) -> LoadResult:
        if index == 1:
            return LoadResult(error_key="viewer.load_failed")
        return LoadResult(image=Image.new("RGB", (40 + index * 10, 30), "red"))

    viewer = MediaViewer(tk_root, items=_items(), index=0, loader=loader,
                         on_save=calls.append)
    try:
        assert viewer.state.count == 3
        assert _pump(tk_root, lambda: viewer._image is not None)
        assert viewer.l_counter.cget("text") == "1 / 3"

        viewer._next()
        assert viewer.state.index == 1
        assert _pump(tk_root, lambda: viewer._error_key is not None)
        assert viewer._image is None
        assert viewer.l_counter.cget("text") == "2 / 3"

        viewer._save()
        assert calls == [1]

        viewer._next()
        assert _pump(tk_root, lambda: viewer._image is not None)
        assert viewer._error_key is None
        assert viewer.l_counter.cget("text") == "3 / 3"

        viewer._prev()
        assert viewer.state.index == 1
    finally:
        viewer.close()
    assert not viewer.winfo_exists()


@pytest.mark.gui
def test_viewer_discards_stale_load(tk_root) -> None:
    """快速切换时，旧条目的慢结果不得覆盖新条目。"""
    i18n.set_language("zh")

    def loader(index: int) -> LoadResult:
        if index == 0:
            time.sleep(0.25)          # 制造"慢结果"
            return LoadResult(image=Image.new("RGB", (11, 11), "red"))
        return LoadResult(image=Image.new("RGB", (22, 22), "blue"))

    viewer = MediaViewer(tk_root, items=_items(), index=0, loader=loader)
    try:
        viewer._next()                # 立刻切到第 2 条
        assert _pump(tk_root, lambda: viewer._image is not None)
        assert viewer.state.index == 1
        # 再等旧请求返回，仍应停留在第 2 条的 22×22
        time.sleep(0.35)
        tk_root.update()
        assert viewer.state.index == 1
        assert viewer._image is not None and viewer._image.size == (22, 22)
    finally:
        viewer.close()


@pytest.mark.gui
def test_viewer_loads_original_on_demand(tk_root) -> None:
    """在线模式：先显示缩略图，点「加载原图」才替换；失败保留缩略图并可重试。"""
    i18n.set_language("zh")
    calls: list[int] = []

    def loader(_index: int) -> LoadResult:
        return LoadResult(image=Image.new("RGB", (10, 10), "red"))

    def original(index: int) -> LoadResult:
        calls.append(index)
        if len(calls) == 1:
            return LoadResult(error_key="viewer.load_failed")
        return LoadResult(image=Image.new("RGB", (80, 60), "blue"))

    viewer = MediaViewer(tk_root, items=_items(1), index=0, loader=loader,
                         original_loader=original,
                         can_load_original=lambda _i: True)
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        assert viewer._image is not None and viewer._image.size == (10, 10)
        assert viewer.b_original.winfo_manager() == "pack"

        viewer._load_original()
        assert _pump(tk_root, lambda: viewer._note_key == "viewer.load_failed")
        assert viewer._image is not None and viewer._image.size == (10, 10), \
            "失败时应保留缩略图"
        assert viewer.b_original.winfo_manager() == "pack", "失败后应可重试"

        viewer._load_original()
        assert _pump(tk_root, lambda: viewer._image is not None
                     and viewer._image.size == (80, 60))
        assert calls == [0, 0]
        assert viewer.b_original.winfo_manager() == "", "原图已加载后应隐藏按钮"
    finally:
        viewer.close()


@pytest.mark.gui
def test_viewer_shows_prominent_loading_overlay(tk_root) -> None:
    """原图加载期间必须有醒目的居中提示，并显示已等待秒数。"""
    i18n.set_language("zh")
    release = threading.Event()

    def loader(_index: int) -> LoadResult:
        return LoadResult(image=Image.new("RGB", (10, 10), "red"))

    def original(_index: int) -> LoadResult:
        release.wait(5)
        return LoadResult(image=Image.new("RGB", (20, 20), "blue"))

    viewer = MediaViewer(tk_root, items=_items(1), index=0, loader=loader,
                         original_loader=original,
                         can_load_original=lambda _i: True)
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        viewer._load_original()
        assert viewer.canvas.find_withtag("loading"), "应立即出现加载提示"

        texts = [viewer.canvas.itemcget(item, "text")
                 for item in viewer.canvas.find_withtag("loading")
                 if viewer.canvas.type(item) == "text"]
        assert any("已等待" in text for text in texts), texts

        release.set()
        assert _pump(tk_root, lambda: viewer._image is not None
                     and viewer._image.size == (20, 20))
        assert not viewer.canvas.find_withtag("loading"), "加载结束后提示应消失"
    finally:
        release.set()
        viewer.close()


@pytest.mark.gui
def test_viewer_zoom_label_and_double_click(tk_root) -> None:
    i18n.set_language("zh")
    viewer = MediaViewer(
        tk_root, items=_items(1), index=0,
        loader=lambda _i: LoadResult(
            image=Image.new("RGB", (3000, 1500), "red")))
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        tk_root.update()
        assert viewer.l_zoom.cget("text").endswith("%")
        assert "Esc" in viewer.l_hint.cget("text")
        assert viewer.state.zoom == 1.0

        viewer._toggle_zoom()
        assert viewer.state.zoom > 1
        assert viewer.l_zoom.cget("text") == "100%"

        viewer._toggle_zoom()
        assert viewer.state.zoom == 1.0
    finally:
        viewer.close()


@pytest.mark.gui
def test_viewer_auto_upgrades_to_sharper_preview(tk_root) -> None:
    """首屏先给 160px 缩略图，随后自动换成更清晰的中等预览。"""
    i18n.set_language("zh")
    release = threading.Event()

    def loader(_i: int) -> LoadResult:
        return LoadResult(image=Image.new("RGB", (20, 20), "red"))

    def preview(_i: int) -> LoadResult:
        release.wait(5)
        return LoadResult(image=Image.new("RGB", (60, 40), "blue"))

    viewer = MediaViewer(
        tk_root, items=_items(1), index=0, loader=loader,
        preview_loader=preview,
        original_loader=lambda _i: LoadResult(
            image=Image.new("RGB", (80, 60), "green")),
        can_load_original=lambda _i: True)
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        assert viewer._image is not None and viewer._image.size == (20, 20)
        release.set()
        assert _pump(tk_root, lambda: viewer._image is not None
                     and viewer._image.size == (60, 40))
        # 预览不是原图：按钮仍应存在
        assert viewer.b_original.winfo_manager() == "pack"
    finally:
        release.set()
        viewer.close()


@pytest.mark.gui
def test_viewer_shows_save_notice(tk_root) -> None:
    i18n.set_language("zh")
    viewer = MediaViewer(
        tk_root, items=_items(1), index=0,
        loader=lambda _i: LoadResult(
            image=Image.new("RGB", (30, 30), "green")))
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        viewer.show_notice("viewer.saved", name="a.jpg")
        texts = [viewer.canvas.itemcget(item, "text")
                 for item in viewer.canvas.find_withtag("note")
                 if viewer.canvas.type(item) == "text"]
        assert any("已保存" in text for text in texts), texts
    finally:
        viewer.close()


@pytest.mark.gui
def test_viewer_skips_preview_when_loader_says_ready(tk_root) -> None:
    """命中缓存预览时（preview_done=True）不应再发一次预览请求。"""
    i18n.set_language("zh")
    calls: list[int] = []

    def loader(_i: int) -> LoadResult:
        return LoadResult(image=Image.new("RGB", (60, 40), "blue"),
                          preview_done=True)

    def preview(i: int) -> LoadResult:
        calls.append(i)
        return LoadResult(image=Image.new("RGB", (80, 60), "green"))

    viewer = MediaViewer(tk_root, items=_items(1), index=0, loader=loader,
                         preview_loader=preview)
    try:
        ok = _pump(tk_root, lambda: viewer._image is not None)
        assert ok, (viewer._alive, viewer._loading, viewer._error_key,
                    viewer._request_id, viewer._poll_job,
                    viewer._queue.qsize())
        time.sleep(0.2)
        tk_root.update()
        assert calls == []
    finally:
        viewer.close()


@pytest.mark.gui
def test_viewer_shows_download_progress(tk_root) -> None:
    """下载进度应显示在居中的加载框里（百分比 + 已下载/总量）。"""
    i18n.set_language("zh")
    holder: dict[str, MediaViewer] = {}
    release = threading.Event()

    def loader(_i: int) -> LoadResult:
        return LoadResult(image=Image.new("RGB", (20, 20), "red"))

    def original(_i: int) -> LoadResult:
        holder["viewer"].report_progress(5, 10)
        release.wait(5)
        return LoadResult(image=Image.new("RGB", (40, 30), "blue"))

    viewer = MediaViewer(tk_root, items=_items(1), index=0, loader=loader,
                         original_loader=original,
                         can_load_original=lambda _i: True)
    holder["viewer"] = viewer
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        viewer._load_original()
        assert _pump(tk_root, lambda: any(
            "50%" in viewer.canvas.itemcget(item, "text")
            for item in viewer.canvas.find_withtag("loading")
            if viewer.canvas.type(item) == "text"))
        release.set()
        assert _pump(tk_root, lambda: viewer._image is not None
                     and viewer._image.size == (40, 30))
    finally:
        release.set()
        viewer.close()


@pytest.mark.gui
def test_viewer_cancels_inflight_on_close(tk_root) -> None:
    calls: list[int] = []
    viewer = MediaViewer(
        tk_root, items=_items(2), index=0,
        loader=lambda _i: LoadResult(
            image=Image.new("RGB", (20, 20), "red")),
        cancel_original=lambda: calls.append(1))
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
    finally:
        viewer.close()
    assert calls == [1], "关闭查看器时应取消在途下载（且只取消一次）"


@pytest.mark.gui
def test_viewer_escape_and_language_refresh(tk_root) -> None:
    i18n.set_language("zh")

    def loader(_index: int) -> LoadResult:
        return LoadResult(image=Image.new("RGB", (30, 30), "green"))

    viewer = MediaViewer(tk_root, items=_items(), index=0, loader=loader)
    try:
        assert _pump(tk_root, lambda: viewer._image is not None)
        i18n.set_language("en")
        tk_root.update()
        assert viewer.b_save.cget("text") == "Save"
        assert viewer.title() == "Media viewer"
        # ESC 关闭；返回 break 阻止事件继续传播
        assert viewer._on_escape(None) == "break"
    finally:
        viewer.close()
    assert not viewer.winfo_exists()
