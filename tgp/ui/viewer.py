"""两个挑选模式共用的媒体查看器（Toplevel）。

设计要点：

- **纯逻辑与界面分离**：:class:`ViewerState` 只管下标/缩放/平移，可在无显示器
  环境下直接测试；:class:`MediaViewer` 才依赖 Tk。
- **取图由调用方注入**：缓存模式用 tdata 解密，在线模式将来用 API 下载，查看器
  不关心来源，只消费 ``loader(index) -> LoadResult``。
- **渲染只处理可见区域**：放大后不把整张原图重新缩放成 PhotoImage，而是先按
  可视矩形裁剪再缩放，内存占用与窗口大小同阶，不会因为大图 + 高倍缩放爆内存。
- **后台加载 + 请求编号**：解密/下载都在工作线程，结果回主线程前用
  ``request_id`` 校验，快速左右切换时旧结果不会覆盖新条目。
"""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from PIL import Image, ImageTk

from tgp import i18n
from tgp.i18n import t
from tgp.ui.dpi import scale
from tgp.ui.style import ACCENT, FG, PANEL, SUB
from tgp.ui.widgets import PillButton
from tgp.ui_kit import FONT, human_size, rounded_pts

# 显示用上限：超过则退回缩略图并提示，避免把超大图完整解进内存。
MAX_VIEW_BYTES = 64 * 1024 * 1024        # 解密出的明文字节数上限
MAX_VIEW_PIXELS = 80_000_000             # 解码后的像素总数上限
POLL_MS = 30                             # 后台结果轮询间隔（毫秒）

ZOOM_MIN = 1.0
ZOOM_MAX = 64.0
ZOOM_STEP = 1.25


# ---------------------------------------------------------------------------
# 纯逻辑：可视状态
# ---------------------------------------------------------------------------
def fitted_size(view_w: float, view_h: float,
                img_w: float, img_h: float, zoom: float = 1.0
                ) -> tuple[float, float]:
    """把图片等比缩放到窗口内的显示尺寸（``zoom=1`` 即"适应窗口"）。

    适应窗口时等比放大或缩小到刚好放进窗口；小图（视频封面、小尺寸缓存图）
    也会铺开，源图本身很小时放大后必然偏软——底部会显示实际像素尺寸，
    可据此判断「糊」来自源图太小，而不是显示环节。
    """
    if view_w <= 0 or view_h <= 0 or img_w <= 0 or img_h <= 0:
        return 0.0, 0.0
    fit = min(view_w / img_w, view_h / img_h)
    return img_w * fit * zoom, img_h * fit * zoom


def clamp_offset(offset_x: float, offset_y: float,
                 disp_w: float, disp_h: float,
                 view_w: float, view_h: float) -> tuple[float, float]:
    """把平移量限制在"图片边缘不越过窗口中心"的范围内。

    图片小于窗口时两个方向的最大偏移都是 0（只能居中）；放大后允许把
    任一角落拖到窗口中心，但不会拖出空白背景之外太远。
    """
    max_x = max(0.0, (disp_w - view_w) / 2)
    max_y = max(0.0, (disp_h - view_h) / 2)
    return (max(-max_x, min(max_x, offset_x)),
            max(-max_y, min(max_y, offset_y)))


@dataclass
class ViewerState:
    """查看器的下标、缩放与平移状态（纯数据，不碰 Tk）。"""

    count: int
    index: int = 0
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0

    def __post_init__(self) -> None:
        self.count = max(0, int(self.count))
        self.index = self._clamp_index(self.index)

    def _clamp_index(self, index: int) -> int:
        if self.count <= 0:
            return 0
        return max(0, min(self.count - 1, int(index)))

    def goto(self, index: int, *, reset: bool = True) -> int:
        """跳到指定下标；切换条目时默认复位缩放与平移。"""
        new = self._clamp_index(index)
        if new != self.index and reset:
            self.reset_view()
        self.index = new
        return new

    def next(self) -> int:
        return self.goto(self.index + 1)

    def prev(self) -> int:
        return self.goto(self.index - 1)

    def first(self) -> int:
        return self.goto(0)

    def last(self) -> int:
        return self.goto(self.count - 1)

    def reset_view(self) -> None:
        self.zoom = ZOOM_MIN
        self.offset_x = 0.0
        self.offset_y = 0.0

    def set_zoom(self, zoom: float) -> float:
        self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, float(zoom)))
        if self.zoom <= ZOOM_MIN:
            self.offset_x = 0.0
            self.offset_y = 0.0
        return self.zoom

    def zoom_in(self) -> float:
        return self.set_zoom(self.zoom * ZOOM_STEP)

    def zoom_out(self) -> float:
        return self.set_zoom(self.zoom / ZOOM_STEP)

    def pan(self, dx: float, dy: float,
            view_w: float, view_h: float,
            img_w: float, img_h: float) -> None:
        """按窗口/图片尺寸平移并夹紧（尺寸由调用方按当前缩放算好）。"""
        disp_w, disp_h = fitted_size(view_w, view_h, img_w, img_h, self.zoom)
        self.offset_x, self.offset_y = clamp_offset(
            self.offset_x + dx, self.offset_y + dy, disp_w, disp_h, view_w, view_h)


@dataclass(frozen=True)
class ViewerItem:
    """查看器需要的条目字段（由各模式从自己的 MediaItem 映射而来）。"""

    name: str = ""
    kind: str = "image"       # image / video
    size: int = 0
    mtime: float = 0.0
    source: str = ""


@dataclass
class LoadResult:
    """一次取图的结果。

    ``image`` 为空且有 ``error_key`` 时显示错误；有图但带 ``note_key`` 时
    在图片下方叠一行提示（如"原图过大，仅显示缩略图"）。

    ``original`` 标记这张图是否为原图（而不是缩略图），用于决定
    「加载原图」按钮是否还需要显示。
    """

    image: Image.Image | None = None
    error_key: str | None = None
    error_kwargs: dict[str, Any] = field(default_factory=dict)
    note_key: str | None = None
    note_kwargs: dict[str, Any] = field(default_factory=dict)
    original: bool = False
    preview_done: bool = False


Loader = Callable[[int], LoadResult]


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
class MediaViewer(tk.Toplevel):
    """媒体查看器窗口。

    参数：
        items:           条目快照（打开期间不变，保证按下标取条目的语义稳定）；
        index:           初始下标；
        loader:          取图回调（在工作线程中调用，禁止触碰 Tk）；
        on_save:         保存回调（主线程调用，序参为当前下标）；
        preview_loader:  可选，打开后自动加载更清晰的预览（在线模式用）；
        original_loader: 可选，「按需加载原图」的回调（在线模式用）；
        can_load_original: 可选，判断某条目是否值得/允许加载原图；
        cancel_original: 可选，取消在途的原图/预览请求（关闭或切换条目时调用）。
    """

    def __init__(self, master: tk.Misc, *, items: Sequence[ViewerItem],
                 index: int = 0, loader: Loader,
                 on_save: Callable[[int], None] | None = None,
                 preview_loader: Loader | None = None,
                 original_loader: Loader | None = None,
                 can_load_original: Callable[[int], bool] | None = None,
                 cancel_original: Callable[[], None] | None = None) -> None:
        super().__init__(master, bg="#000000")
        self._items = list(items)
        self._loader = loader
        self._on_save = on_save
        self._preview_loader = preview_loader
        self._original_loader = original_loader
        self._can_load_original = can_load_original
        self._cancel_original = cancel_original
        self.state = ViewerState(len(self._items), index)

        self._alive = True
        self._fullscreen = False
        self._request_id = 0
        self._loading = False
        self._loading_original = False
        self._loading_started: float | None = None
        self._loading_job: str | None = None
        self._progress: tuple[int, int | None] | None = None
        self._progress_q: queue.Queue = queue.Queue()
        self._image_is_original = False
        self._preview_inflight: set[int] = set()
        self._preview_done: set[int] = set()
        self._notice_key: str | None = None
        self._notice_kwargs: dict[str, Any] = {}
        self._notice_job: str | None = None
        self._image: Image.Image | None = None
        self._note_key: str | None = None
        self._note_kwargs: dict[str, Any] = {}
        self._error_key: str | None = None
        self._error_kwargs: dict[str, Any] = {}
        self._photo: ImageTk.PhotoImage | None = None
        self._cache: OrderedDict[int, LoadResult] = OrderedDict()
        self._queue: queue.Queue = queue.Queue()
        self._poll_job: str | None = None
        self._render_job: str | None = None
        self._drag: tuple[int, int] | None = None
        self._drag_moved = False

        self.title(t("viewer.title"))
        self.transient(master.winfo_toplevel())
        self._center_on(master)
        self._build_ui()
        self._bind_keys()
        i18n.on_change(self._retranslate)

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._poll_job = self.after(POLL_MS, self._poll)
        self._show_index(self.state.index)
        # 窗口映射后把焦点交给画布，方向键/空格才不用先点一下窗口
        self.after(50, self._focus_canvas)

    # ---------- 界面 ----------
    def _center_on(self, master: tk.Misc) -> None:
        """按主窗口位置居中，并保证不超出屏幕。尺寸随 DPI 缩放。"""
        width = scale(self, 1100)
        height = scale(self, 800)
        try:
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            width = min(width, sw - scale(self, 80))
            height = min(height, sh - scale(self, 140))
            x = max(0, master.winfo_rootx() + (master.winfo_width() - width) // 2)
            y = max(0, master.winfo_rooty() + (master.winfo_height() - height) // 2)
        except tk.TclError:
            x = y = 0
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _build_ui(self) -> None:
        pad = scale(self, 10)
        top = tk.Frame(self, bg=PANEL)
        top.pack(side="top", fill="x")
        self.b_prev = PillButton(
            top, text="‹", variant="ghost", font_size=12, padx=12, pady=4,
            command=self._prev)
        self.b_prev.pack(side="left", padx=(pad, 4))
        self.b_next = PillButton(
            top, text="›", variant="ghost", font_size=12, padx=12, pady=4,
            command=self._next)
        self.b_next.pack(side="left", padx=(4, pad))

        self.l_counter = tk.Label(top, bg=PANEL, fg=SUB, font=(FONT, 10))
        self.l_counter.pack(side="left", padx=(pad, 0))

        self.b_close = PillButton(
            top, text=t("viewer.close"), variant="secondary", font_size=9,
            padx=14, pady=5, command=self.close)
        self.b_close.pack(side="right", padx=(4, pad))
        self.b_save = PillButton(
            top, text=t("viewer.save"), variant="primary", font_size=9,
            padx=16, pady=5, command=self._save)
        self.b_save.pack(side="right", padx=(4, 4))
        # 「加载原图」按需出现（在线模式）；缓存模式打开即已解密原图，不显示
        self.b_original = PillButton(
            top, text=t("viewer.load_original"), variant="secondary", font_size=9,
            padx=14, pady=5, command=self._load_original)

        self.canvas = tk.Canvas(self, bg="#000000", highlightthickness=0, bd=0)
        self.canvas.pack(side="top", fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._zoom(1))
        self.canvas.bind("<Button-5>", lambda e: self._zoom(-1))
        self.canvas.bind("<Double-Button-1>", self._toggle_zoom)

        bottom = tk.Frame(self, bg=PANEL)
        bottom.pack(side="bottom", fill="x")
        self.l_info = tk.Label(bottom, bg=PANEL, fg=SUB, font=(FONT, 9),
                               anchor="w")
        self.l_info.pack(side="left", fill="x", expand=True,
                         padx=pad, pady=scale(self, 6))
        self.l_zoom = tk.Label(bottom, text="", bg=PANEL, fg=SUB,
                               font=(FONT, 8), anchor="e")
        self.l_zoom.pack(side="right", padx=(8, 0))
        self.l_hint = tk.Label(bottom, text=t("viewer.shortcuts"), bg=PANEL,
                               fg=SUB, font=(FONT, 8), anchor="e")
        self.l_hint.pack(side="right", padx=(12, pad))

        self._update_labels()

    def _bind_keys(self) -> None:
        self.bind("<Escape>", self._on_escape)
        self.bind("<Left>", lambda e: self._step(-1))
        self.bind("<Right>", lambda e: self._step(1))
        self.bind("<Up>", lambda e: self._step(-1))
        self.bind("<Down>", lambda e: self._step(1))
        self.bind("<Home>", lambda e: self._jump(0))
        self.bind("<End>", lambda e: self._jump(self.state.count - 1))
        self.bind("<plus>", lambda e: self._zoom(1))
        self.bind("<equal>", lambda e: self._zoom(1))
        self.bind("<KP_Add>", lambda e: self._zoom(1))
        self.bind("<minus>", lambda e: self._zoom(-1))
        self.bind("<KP_Subtract>", lambda e: self._zoom(-1))
        self.bind("<Key-0>", lambda e: self._reset_zoom())
        self.bind("<F11>", self._toggle_fullscreen)
        self.bind("<Return>", self._on_save_key)
        self.bind("<KP_Enter>", self._on_save_key)
        self.bind("<Control-s>", self._on_save_key)

    # ---------- 导航 ----------
    def _step(self, delta: int) -> str:
        self._jump(self.state.index + delta)
        return "break"

    def _jump(self, index: int) -> str:
        self.state.goto(index)
        self._show_index(self.state.index)
        return "break"

    def _prev(self) -> None:
        self._step(-1)

    def _next(self) -> None:
        self._step(1)

    def _show_index(self, index: int) -> None:
        """切到某条目：优先用内存缓存，否则起后台请求。"""
        # 切走时取消上一条在途的原图/预览，避免白白占带宽
        if self._loading_original or self._preview_inflight:
            self._cancel_pending_original()
        self._request_id += 1
        self._loading_original = False
        self._loading_started = None
        self._progress = None
        self._stop_loading_tick()
        self._clear_notice_state()
        self._note_key = None
        self._note_kwargs = {}
        self._error_key = None
        self._error_kwargs = {}
        cached = self._cache.get(index)
        if cached is not None:
            self._cache.move_to_end(index)
            self._apply_result(cached)
        else:
            self._image = None
            self._image_is_original = False
            self._loading = True
            self._loading_started = time.monotonic()
            self._render()
            self._start_loading_tick()
            threading.Thread(
                target=self._load_worker,
                args=(self._request_id, index, self._loader), daemon=True).start()
        self._update_labels()
        self._update_load_button()

    def _load_worker(self, request_id: int, index: int,
                     task: Loader) -> None:
        try:
            result = task(index)
        except Exception:      # 取图失败不该让后台线程打印整段栈
            result = LoadResult(error_key="viewer.load_failed")
        self._queue.put((request_id, index, result, False))

    def _preview_worker(self, request_id: int, index: int) -> None:
        try:
            result = self._preview_loader(index)  # type: ignore[misc]
        except Exception:
            result = LoadResult()
        self._queue.put((request_id, index, result, True))

    def _poll(self) -> None:
        """主线程轮询后台结果；请求编号不一致的结果直接丢弃。"""
        if not self._alive:
            return
        self._drain_progress()
        try:
            while True:
                request_id, index, result, is_preview = self._queue.get_nowait()
                if is_preview:
                    self._preview_inflight.discard(index)
                    if (request_id != self._request_id
                            or index != self.state.index):
                        continue
                    self._preview_done.add(index)
                    if (result.image is not None
                            and not self._image_is_original
                            and not self._loading_original):
                        self._image = result.image
                        self._error_key = None
                        self._error_kwargs = {}
                        self._render()
                        self._update_labels()
                    continue
                if request_id != self._request_id or index != self.state.index:
                    continue
                if self._loading_original:
                    self._finish_original(index, result)
                    continue
                self._cache[index] = result
                self._cache.move_to_end(index)
                self._trim_cache()
                self._loading = False
                self._apply_result(result)
                self._update_labels()
                self._update_load_button()
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self._poll_job = self.after(POLL_MS, self._poll)

    def _maybe_request_preview(self, index: int) -> None:
        """首屏拿到缩略图后，自动补一张更清晰的中等预览（失败不打扰用户）。"""
        if (self._preview_loader is None or self._image_is_original
                or index in self._preview_done
                or index in self._preview_inflight):
            return
        self._preview_inflight.add(index)
        threading.Thread(
            target=self._preview_worker,
            args=(self._request_id, index), daemon=True).start()
        self._render()

    def _finish_original(self, index: int, result: LoadResult) -> None:
        """原图加载结束：成功替换画面，失败保留缩略图并给出可重试提示。"""
        self._loading_original = False
        self._loading = False
        self._loading_started = None
        self._progress = None
        self._stop_loading_tick()
        self._preview_done.add(index)
        self._preview_inflight.discard(index)
        if result.image is not None:
            result.original = True
            self._image = result.image
            self._image_is_original = True
            self._error_key = None
            self._error_kwargs = {}
            self._note_key = None
            self._note_kwargs = {}
            self.state.reset_view()
            self._cache[index] = result
            self._cache.move_to_end(index)
            self._trim_cache()
        else:
            # 已有缩略图时不要把图清掉：把失败原因叠在图下方，按钮留着重试
            self._error_key = None
            self._error_kwargs = {}
            self._note_key = (result.error_key or result.note_key
                              or "viewer.load_failed")
            self._note_kwargs = dict(result.error_kwargs or result.note_kwargs)
        self._render()
        self._update_labels()
        self._update_load_button()

    def _trim_cache(self) -> None:
        while len(self._cache) > 3:
            self._cache.popitem(last=False)

    def report_progress(self, current: int, total: int | None,
                        request_id: int | None = None) -> None:
        """下载线程安全地上报原图进度；主线程轮询后更新居中加载框。

        ``request_id`` 用于丢弃取消/切换后迟到的旧进度。
        """
        if not self._alive:
            return
        if request_id is not None and request_id != self._request_id:
            return
        self._progress_q.put((current, total))

    @property
    def request_id(self) -> int:
        """当前请求编号（供下载线程给进度打标记）。"""
        return self._request_id

    def _drain_progress(self) -> None:
        latest: tuple[int, int | None] | None = None
        while True:
            try:
                latest = self._progress_q.get_nowait()
            except queue.Empty:
                break
        if latest is not None and self._loading_original:
            self._progress = latest

    def _cancel_pending_original(self) -> None:
        if self._cancel_original is None:
            return
        try:
            self._cancel_original()
        except Exception:
            pass

    def _apply_result(self, result: LoadResult) -> None:
        self._image = result.image
        self._image_is_original = result.original
        self._loading = False
        self._loading_started = None
        self._stop_loading_tick()
        self._error_key = result.error_key
        self._error_kwargs = dict(result.error_kwargs)
        self._note_key = result.note_key
        self._note_kwargs = dict(result.note_kwargs)
        self._render()
        if not result.original and not result.preview_done:
            self._maybe_request_preview(self.state.index)

    # ---------- 缩放 / 平移 ----------
    def _zoom(self, direction: int) -> str:
        if direction > 0:
            self.state.zoom_in()
        else:
            self.state.zoom_out()
        self._render()
        return "break"

    def _reset_zoom(self) -> str:
        self.state.reset_view()
        self._render()
        return "break"

    def _toggle_zoom(self, _event: tk.Event | None = None) -> str:
        """双击画面：适应窗口 ↔ 100%（一图像像素对一屏幕像素）。"""
        if self._image is None:
            return "break"
        try:
            vw = max(1, self.canvas.winfo_width())
            vh = max(1, self.canvas.winfo_height())
        except tk.TclError:
            return "break"
        img_w, img_h = self._image.size
        fit = min(vw / img_w, vh / img_h) if img_w and img_h else 1.0
        if self.state.zoom <= 1.001 and 0 < fit < 1:
            # 100% 相对"适应窗口"的倍率是 1/fit；小图已经是放大态，保持适应
            self.state.set_zoom(min(1.0 / fit, ZOOM_MAX))
            self.state.offset_x = 0.0
            self.state.offset_y = 0.0
        else:
            self.state.reset_view()
        self._render()
        return "break"

    def _update_zoom_label(self, vw: int, vh: int) -> None:
        """显示当前显示比例（100% = 一个图像像素占一个屏幕像素）。"""
        text = ""
        if self._image is not None:
            img_w, img_h = self._image.size
            if img_w and img_h:
                disp_w, _disp_h = fitted_size(
                    vw, vh, img_w, img_h, self.state.zoom)
                text = t("viewer.zoom",
                         percent=max(1, round(disp_w / img_w * 100)))
        try:
            self.l_zoom.configure(text=text)
        except tk.TclError:
            pass

    def _on_wheel(self, event: tk.Event) -> str:
        self._zoom(1 if event.delta > 0 else -1)
        return "break"

    def _on_press(self, event: tk.Event) -> None:
        self.canvas.focus_set()
        self._drag = (event.x, event.y)
        self._drag_moved = False

    def _focus_canvas(self) -> None:
        if not self._alive:
            return
        try:
            self.canvas.focus_set()
        except tk.TclError:
            pass

    def _on_drag(self, event: tk.Event) -> None:
        if self._drag is None or self._image is None:
            return
        dx = event.x - self._drag[0]
        dy = event.y - self._drag[1]
        if dx or dy:
            self._drag_moved = True
        self._drag = (event.x, event.y)
        vw, vh = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.state.pan(dx, dy, vw, vh, *self._image.size)
        self._render()

    def _on_release(self, _event: tk.Event) -> None:
        moved = self._drag_moved
        self._drag = None
        self._drag_moved = False
        if moved:
            self._render()      # 拖动时用快速采样，松手后重画一次高质量版本

    # ---------- 渲染 ----------
    def _on_configure(self, _event: tk.Event) -> None:
        if self._render_job is None and self._alive:
            self._render_job = self.after(30, self._render)

    def _render(self) -> None:
        """按当前可视区域裁剪 + 缩放后贴到画布（内存只与窗口大小相关）。"""
        self._render_job = None
        if not self._alive:
            return
        try:
            vw = max(1, self.canvas.winfo_width())
            vh = max(1, self.canvas.winfo_height())
        except tk.TclError:
            return
        self.canvas.delete("image")
        self.canvas.delete("message")
        self.canvas.delete("note")
        self.canvas.delete("loading")
        self._photo = None

        if self._image is None:
            self._update_zoom_label(vw, vh)
            text, color = self._placeholder()
            if text:
                self.canvas.create_text(
                    vw // 2, vh // 2, text=text, fill=color,
                    width=max(120, vw - 80), justify="center",
                    font=(FONT, 11), tags="message")
            self._draw_loading_overlay(vw, vh)
            return

        self._update_zoom_label(vw, vh)

        img_w, img_h = self._image.size
        disp_w, disp_h = fitted_size(vw, vh, img_w, img_h, self.state.zoom)
        self.state.offset_x, self.state.offset_y = clamp_offset(
            self.state.offset_x, self.state.offset_y, disp_w, disp_h, vw, vh)
        left = (vw - disp_w) / 2 + self.state.offset_x
        top = (vh - disp_h) / 2 + self.state.offset_y

        # 与窗口相交的矩形（显示坐标）→ 对应源图矩形
        x0, y0 = max(0.0, left), max(0.0, top)
        x1 = min(float(vw), left + disp_w)
        y1 = min(float(vh), top + disp_h)
        if x1 <= x0 or y1 <= y0:
            return
        unit = disp_w / img_w if img_w else 1.0
        box = ((x0 - left) / unit, (y0 - top) / unit,
               (x1 - left) / unit, (y1 - top) / unit)
        target = (max(1, round(x1 - x0)), max(1, round(y1 - y0)))
        try:
            crop = self._image.crop(box)
            if crop.size != target:
                if self._drag is not None:
                    # 拖动中优先流畅，松手后再补一次高质量渲染
                    resample = Image.Resampling.BILINEAR
                elif target[0] < crop.width or target[1] < crop.height:
                    resample = Image.Resampling.LANCZOS
                else:
                    resample = Image.Resampling.BICUBIC
                crop = crop.resize(target, resample)
            self._photo = ImageTk.PhotoImage(crop)
        except Exception:
            self._error_key = "viewer.load_failed"
            self._error_kwargs = {}
            self._image = None
            self._render()
            return
        self.canvas.create_image(x0, y0, anchor="nw", image=self._photo,
                                 tags="image")

        if self._loading or self._loading_original:
            note = ""          # 由居中的加载框负责提示
        elif self.state.index in self._preview_inflight:
            note = t("viewer.loading_preview")
        elif self._notice_key:
            note = t(self._notice_key, **self._notice_kwargs)
        elif self._note_key and not self._error_key:
            note = t(self._note_key, **self._note_kwargs)
        else:
            note = ""
        if note:
            self._draw_note_banner(vw, vh, note)
        self._draw_loading_overlay(vw, vh)

    def _draw_note_banner(self, vw: int, vh: int, text: str) -> None:
        """把提示画成底部的深色横幅——单行小字太容易被忽略。"""
        box_w = min(scale(self, 620), max(240, vw - 60))
        box_h = scale(self, 52)
        cx = vw // 2
        cy = vh - scale(self, 16) - box_h // 2
        self.canvas.create_polygon(
            *rounded_pts(cx - box_w // 2, cy - box_h // 2,
                         cx + box_w // 2, cy + box_h // 2, scale(self, 8)),
            fill="#101114", outline=SUB, width=1, smooth=False, tags="note")
        self.canvas.create_text(
            cx, cy, text=text, fill=FG, font=(FONT, 10),
            width=box_w - scale(self, 24), justify="center", tags="note")

    def _draw_loading_overlay(self, vw: int, vh: int) -> None:
        """加载原图时在画面中央显示醒目的等待框（带已等待秒数）。

        之前的提示只是一行小字，用户很难注意到；这里放在视觉中心，
        并用每秒递增的秒数证明任务仍在进行，而不是界面卡死。
        """
        self.canvas.delete("loading")
        if not (self._loading or self._loading_original):
            return
        elapsed = (int(time.monotonic() - self._loading_started)
                   if self._loading_started else 0)
        main_key = ("viewer.loading_original" if self._loading_original
                    else "viewer.loading")
        sub = t("viewer.loading_elapsed", seconds=elapsed)
        if self._loading_original and self._progress:
            current, total = self._progress
            if total:
                percent = max(0, min(100, round(current / total * 100)))
                sub = t("viewer.loading_progress", percent=percent,
                        done=human_size(current), total=human_size(total))
        box_w = min(scale(self, 320), max(200, vw - 40))
        box_h = scale(self, 66)
        cx, cy = vw // 2, vh // 2
        self.canvas.create_polygon(
            *rounded_pts(cx - box_w // 2, cy - box_h // 2,
                         cx + box_w // 2, cy + box_h // 2, scale(self, 10)),
            fill="#101114", outline=ACCENT, width=2, smooth=False,
            tags="loading")
        self.canvas.create_text(
            cx, cy - scale(self, 9), text=t(main_key),
            fill=FG, font=(FONT, 11, "bold"), tags="loading")
        self.canvas.create_text(
            cx, cy + scale(self, 14), text=sub,
            fill=SUB, font=(FONT, 9), tags="loading")

    def _start_loading_tick(self) -> None:
        if self._loading_job is None and self._alive:
            self._loading_job = self.after(250, self._tick_loading)

    def _tick_loading(self) -> None:
        self._loading_job = None
        if not self._alive or not self._loading_original:
            return
        try:
            vw = max(1, self.canvas.winfo_width())
            vh = max(1, self.canvas.winfo_height())
        except tk.TclError:
            return
        self._draw_loading_overlay(vw, vh)
        self._loading_job = self.after(250, self._tick_loading)

    def _stop_loading_tick(self) -> None:
        if self._loading_job is not None:
            try:
                self.after_cancel(self._loading_job)
            except tk.TclError:
                pass
            self._loading_job = None
        try:
            self.canvas.delete("loading")
        except tk.TclError:
            pass

    def _placeholder(self) -> tuple[str, str]:
        """无图时的占位文案与颜色（错误优先于加载中）。"""
        if self._error_key:
            return t(self._error_key, **self._error_kwargs), "#ff8a80"
        if self._loading:
            return "", SUB          # 由居中的加载框统一提示
        item = self._current()
        if item is not None and item.kind == "video":
            return t("viewer.video_hint"), SUB
        return "", SUB

    # ---------- 文案 ----------
    def _current(self) -> ViewerItem | None:
        if 0 <= self.state.index < len(self._items):
            return self._items[self.state.index]
        return None

    def _update_labels(self) -> None:
        try:
            self.l_counter.configure(text=t(
                "viewer.counter", index=self.state.index + 1,
                total=self.state.count))
            item = self._current()
            if item is None:
                self.l_info.configure(text="")
                return
            when = (datetime.fromtimestamp(item.mtime).strftime("%Y-%m-%d %H:%M")
                    if item.mtime else "")
            info = t("viewer.info", date=when, size=human_size(item.size),
                     source=item.source or t("viewer.source_cache"))
            if self._image is not None:
                # 显示实际像素尺寸：一眼能看出是原图还是回退的缩略图
                info = f"{info}　·　{self._image.width}×{self._image.height}"
            self.l_info.configure(text=info)
        except tk.TclError:
            pass

    def _retranslate(self) -> None:
        """语言切换时刷新按钮、标题与占位文案。"""
        if not self._alive:
            return
        try:
            self.title(t("viewer.title"))
            self.b_save.configure(text=t("viewer.save"))
            self.b_close.configure(text=t("viewer.close"))
            self.b_original.configure(text=t("viewer.load_original"))
            self.l_hint.configure(text=t("viewer.shortcuts"))
        except tk.TclError:
            return
        self._update_labels()
        self._render()

    def show_notice(self, key: str, **kw: Any) -> None:
        """在查看器内显示一条临时提示（保存结果等），5 秒后自动消失。"""
        if not self._alive:
            return
        self._notice_key = key
        self._notice_kwargs = dict(kw)
        if self._notice_job is not None:
            try:
                self.after_cancel(self._notice_job)
            except tk.TclError:
                pass
        self._notice_job = self.after(5000, self._clear_notice)
        self._render()

    def _clear_notice(self) -> None:
        self._notice_job = None
        if not self._alive:
            return
        self._notice_key = None
        self._notice_kwargs = {}
        self._render()

    def _clear_notice_state(self) -> None:
        """切换条目时立即清掉旧提示，避免它跟着跑到下一条。"""
        if self._notice_job is not None:
            try:
                self.after_cancel(self._notice_job)
            except tk.TclError:
                pass
            self._notice_job = None
        self._notice_key = None
        self._notice_kwargs = {}

    # ---------- 保存 / 原图 / 关闭 ----------
    def _save(self) -> None:
        if self._on_save is not None and self.state.count > 0:
            self._on_save(self.state.index)

    def _on_save_key(self, _event: tk.Event) -> str:
        self._save()
        return "break"

    def _load_original(self) -> None:
        """按需加载当前条目的原图（在线模式）；失败后按钮保留，可再次重试。"""
        if self._original_loader is None or self._loading_original:
            return
        index = self.state.index
        if (self._can_load_original is not None
                and not self._can_load_original(index)):
            return
        self._drain_progress()      # 丢弃上一条取消后残留的进度
        self._request_id += 1
        self._loading_original = True
        self._loading = True
        self._loading_started = time.monotonic()
        self._progress = None
        self._error_key = None
        self._error_kwargs = {}
        self._note_key = None
        self._note_kwargs = {}
        self._update_load_button()
        self._render()
        self._start_loading_tick()
        threading.Thread(
            target=self._load_worker,
            args=(self._request_id, index, self._original_loader),
            daemon=True).start()

    def _update_load_button(self) -> None:
        """仅在「有条目、尚未加载原图、允许加载」时显示按钮。"""
        show = (
            self._original_loader is not None
            and not self._loading_original
            and not self._image_is_original
            and (self._can_load_original is None
                 or self._can_load_original(self.state.index))
        )
        try:
            packed = bool(self.b_original.winfo_manager())
            if show and not packed:
                self.b_original.pack(side="right", padx=(4, 4))
            elif not show and packed:
                self.b_original.pack_forget()
        except tk.TclError:
            pass

    def _on_escape(self, _event: tk.Event) -> str:
        if self._fullscreen:
            self._toggle_fullscreen()
        else:
            self.close()
        return "break"

    def _toggle_fullscreen(self, _event: tk.Event | None = None) -> str:
        self._fullscreen = not self._fullscreen
        try:
            self.attributes("-fullscreen", self._fullscreen)
        except tk.TclError:
            self._fullscreen = False
        return "break"

    def _cancel_jobs(self) -> None:
        for attr in ("_poll_job", "_render_job", "_loading_job", "_notice_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        if self._alive:
            self._cancel_pending_original()
        self._alive = False
        self._cancel_jobs()
        i18n.off_change(self._retranslate)

    def close(self) -> None:
        if not self._alive:
            return
        self._cancel_pending_original()
        self._alive = False
        self._cancel_jobs()
        i18n.off_change(self._retranslate)
        self._image = None
        self._photo = None
        self._cache.clear()
        try:
            self.destroy()
        except tk.TclError:
            pass
