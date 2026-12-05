"""网格键盘焦点：纯逻辑 + 两个模式的 GUI 回归。"""
from __future__ import annotations

import datetime

import pytest
from PIL import Image

from tgp.ui.grid_focus import GridFocus, ensure_visible


# ---------------------------------------------------------------------------
# 纯逻辑
# ---------------------------------------------------------------------------
def test_focus_set_and_sync() -> None:
    focus = GridFocus()
    assert focus.index == -1
    assert focus.set(3, 5) == 3
    assert focus.set(99, 5) == 4
    assert focus.set(-2, 5) == 0
    assert focus.set(0, 0) == -1
    # 列表缩短时贴到新的末条；列表清空则失效
    assert focus.set(4, 10) == 4
    assert focus.sync(3) == 2
    assert focus.sync(0) == -1


def test_focus_move_and_page() -> None:
    focus = GridFocus(0)
    assert focus.move(1, 0, 10, 4) == 1
    assert focus.move(0, 1, 10, 4) == 5
    assert focus.move(0, -1, 10, 4) == 1
    # 左右按线性顺序跨行，到边界钳制
    assert focus.move(-1, 0, 10, 4) == 0
    assert focus.move(-1, 0, 10, 4) == 0
    assert focus.page(2, 10, 4) == 8
    assert focus.page(2, 10, 4) == 9
    assert focus.first(10) == 0
    assert focus.last(10) == 9


def test_focus_first_key_lands_on_first_item() -> None:
    focus = GridFocus()
    assert focus.ensure(5) == 0
    assert focus.ensure(0) == -1


class _FakeCanvas:
    """只实现 ensure_visible 用到的画布接口。"""

    def __init__(self, total: float, view: float, top: float) -> None:
        self.total = total
        self.view = view
        self.top = top
        self.fraction: float | None = None

    def cget(self, key: str) -> str:
        assert key == "scrollregion"
        return f"0 0 100 {self.total}"

    def winfo_height(self) -> float:
        return self.view

    def canvasy(self, _y: int) -> float:
        return self.top

    def yview_moveto(self, fraction: float) -> None:
        self.fraction = fraction
        self.top = fraction * self.total


def test_ensure_visible_scrolls_up_and_down() -> None:
    canvas = _FakeCanvas(total=1000, view=300, top=0)
    # 已在视口内：不动
    assert ensure_visible(canvas, 100, 160) is False
    assert canvas.fraction is None
    # 在视口下方：滚到刚好露出底边
    assert ensure_visible(canvas, 800, 160) is True
    assert canvas.fraction == pytest.approx(0.66)
    # 在视口上方：滚到该项顶部
    canvas = _FakeCanvas(total=1000, view=300, top=600)
    assert ensure_visible(canvas, 200, 160) is True
    assert canvas.fraction == pytest.approx(0.2)


def test_ensure_visible_without_region_is_safe() -> None:
    canvas = _FakeCanvas(total=0, view=300, top=0)
    assert ensure_visible(canvas, 100, 160) is False


# ---------------------------------------------------------------------------
# GUI：缓存模式
# ---------------------------------------------------------------------------
class _Key:
    def __init__(self, keysym: str) -> None:
        self.keysym = keysym


def _cache_items(tmp_path, n: int):
    from tgp.core.cache_source import CacheEntry, MediaItem

    return [
        MediaItem(entry=CacheEntry(
            cache_path=tmp_path / f"{i}.bin",
            rel=f"media/{i}.jpg", label="cache",
            mtime=1_700_000_000 + i, enc_size=100,
            kind="image", ext=".jpg", size=100 + i, thumb_key="",
        ))
        for i in range(n)
    ]


@pytest.mark.gui
def test_cache_grid_keyboard_navigation(tk_root, tmp_path, monkeypatch) -> None:
    from tgp.ui.cache_app import CacheApp

    tk_root.geometry("900x700")
    app = CacheApp(tk_root)
    try:
        items = _cache_items(tmp_path, 30)
        app.items = items
        app.all_items = items
        app.refresh_view()
        tk_root.update()
        monkeypatch.setattr(app, "_grid_nav_allowed", lambda: True)

        app._on_grid_key(_Key("Right"))
        assert app.focus.index == 0, "首次方向键应落在第一条"
        app._on_grid_key(_Key("Right"))
        assert app.focus.index == 1
        app._on_grid_key(_Key("Down"))
        assert app.focus.index == min(1 + app.columns, len(items) - 1)

        idx = app.focus.index
        app._on_grid_key(_Key("space"))
        assert str(app.items[idx].entry.rel) in app.selected

        opened: list[int] = []
        monkeypatch.setattr(app, "_open_viewer", opened.append)
        app._on_grid_key(_Key("Return"))
        assert opened == [idx]

        saved: list[int] = []
        monkeypatch.setattr(app, "on_save", lambda: saved.append(1))
        app._on_grid_save_key(_Key("s"))
        assert saved == [1]

        app._on_grid_key(_Key("End"))
        assert app.focus.index == len(items) - 1
        cell = app.cells_by_slot.get(app.focus.index)
        assert cell is not None, "焦点所在行应被滚进可视区"
        assert app.canvas.itemcget(cell["focus"], "state") == "normal"

        app._on_grid_key(_Key("Home"))
        assert app.focus.index == 0
    finally:
        app._on_close()


@pytest.mark.gui
def test_cache_viewer_reuses_decrypted_image(tk_root, tmp_path) -> None:
    """同一次运行里重新打开查看器时，应复用已解密过的原图。"""
    from tgp.ui.cache_app import CacheApp

    app = CacheApp(tk_root)
    try:
        item = _cache_items(tmp_path, 1)[0]
        img = Image.new("RGB", (50, 40), "blue")
        app._viewer_images.put(item.entry.rel, img, True)
        result = app._viewer_load(item)
        assert result.image is img
        assert result.original is True
    finally:
        app._on_close()


@pytest.mark.gui
def test_cache_grid_keys_ignored_in_search_entry(tk_root, tmp_path, monkeypatch) -> None:
    from tgp.ui.cache_app import CacheApp

    app = CacheApp(tk_root)
    try:
        app.items = _cache_items(tmp_path, 3)
        monkeypatch.setattr(app.root, "focus_get", lambda: app.e_search)
        app._on_grid_key(_Key("Right"))
        assert app.focus.index == -1, "焦点在输入框时不应抢方向键"
    finally:
        app._on_close()


# ---------------------------------------------------------------------------
# GUI：在线模式
# ---------------------------------------------------------------------------
class _FakeMsg:
    media = None


def _online_items(n: int):
    from tgp.ui import online_app as tp

    return [
        tp.MediaItem(msg_id=i + 1, date=datetime.datetime(2026, 10, 10),
                     kind="photo", size=1000, file_name=None,
                     mime="image/jpeg", msg=_FakeMsg())
        for i in range(n)
    ]


@pytest.mark.gui
def test_online_grid_keyboard_navigation(tk_root, monkeypatch) -> None:
    from tgp.ui import online_app as tp

    tk_root.geometry("900x700")
    app = tp.App(tk_root)
    try:
        app.items.extend(_online_items(30))
        app.columns = 0
        app.relayout()
        tk_root.update()
        monkeypatch.setattr(app, "_grid_nav_allowed", lambda: True)

        app._on_grid_key(_Key("Right"))
        assert app.focus.index == 0
        app._on_grid_key(_Key("Down"))
        assert app.focus.index == min(app.columns, len(app.items) - 1)

        item = app.items[app.focus.index]
        app._on_grid_key(_Key("space"))
        assert item.selected is True
        assert item.cell is not None
        assert item.cell.itemcget(item.focus, "state") == "normal"

        opened: list[object] = []
        monkeypatch.setattr(app, "_open_viewer", opened.append)
        app._on_grid_key(_Key("Return"))
        assert opened == [item]

        saved: list[int] = []
        monkeypatch.setattr(app, "on_download", lambda: saved.append(1))
        app._on_grid_save_key(_Key("s"))
        assert saved == [1]

        app._on_grid_key(_Key("End"))
        assert app.focus.index == len(app.items) - 1
    finally:
        app._on_close()
