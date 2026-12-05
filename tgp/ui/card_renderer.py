"""共享的缩略图卡片渲染。

两个挑选器的卡片外观必须一致：圆角卡片底、图片方框内居中的缩略图、「视频」角标、
右上角选中对勾、底部日期/大小信息行。此前这些绘制逻辑各写一份，数值虽已收敛到
``ui_kit``，但状态切换与几何计算仍会两处漂移。本模块把「画一张卡片」收敛为一处，
两个模式只是把同一套 Canvas 图元画在不同的画布上：

- 缓存模式：图元直接画在共享的大画布上，坐标即绝对坐标；
- API 模式：图元画在每个单元格自己的子画布上，坐标从 (0, 0) 起。

图元句柄既可以是字典（缓存模式的单元格池），也可以是对象（API 模式的 MediaItem）：
字典用键名读写，对象用同名属性读写。
"""
from __future__ import annotations

import datetime
import tkinter as tk
from typing import Any

from tgp.i18n import t
from tgp.ui.style import (
    ACCENT,
    ACCENT_HOVER,
    BG,
    CARD,
    CARD_BORDER,
    CARD_HOVER,
    CARD_SEL,
    MAT,
    MUTED,
    SUB,
)
from tgp.ui_kit import (
    CARD_H,
    CARD_W,
    CORNER,
    FONT,
    IMG_BOX,
    TAG_BG,
    TAG_FG,
    TAG_FONT_SIZE,
    TAG_H,
    TAG_INSET,
    TAG_RADIUS,
    TAG_W,
    human_size,
    rounded_pts,
)

# 一张卡片包含的 Canvas 图元键（创建顺序即绘制层级）
CARD_ITEMS = (
    "card", "focus", "mat", "img", "img_txt", "tag", "tag_txt",
    "band", "info", "info_size", "check", "badge_ring", "badge", "badge_txt",
)

# 卡片内部纵向：上边距 + 图片方框，信息行贴底
BOX_TOP = 10
INFO_INSET = 10   # 信息行距卡片左右边缘的内缩
CHECK_R = 9       # 左上角勾选框半径
CHECK_OUTLINE = "#6b7280"   # 未选中圆圈描边
CHECK_HOVER = "#9aa2b1"     # 悬停时提亮


def info_parts(when: datetime.datetime, size: int | None) -> tuple[str, str]:
    """底部信息行的两段文案：日期与大小（左右分列，避免超宽）。

    卡片上只放 ``MM-DD``，完整时间在悬停状态栏里显示——这样左右两段始终有
    足够留白，不会在高 DPI 下挤成一团。
    """
    return f"{when:%m-%d}", human_size(size)


def _get(handle: Any, key: str) -> Any:
    return handle[key] if isinstance(handle, dict) else getattr(handle, key)


def _set(handle: Any, key: str, value: Any) -> None:
    if isinstance(handle, dict):
        handle[key] = value
    else:
        setattr(handle, key, value)


class CardRenderer:
    """在一个 Canvas 上绘制/更新一张或多张缩略图卡片。"""

    def __init__(self, canvas: tk.Canvas, *, width: int = CARD_W,
                 height: int = CARD_H) -> None:
        self.canvas = canvas
        self.width = width
        self.height = height

    # ---------- 图元生命周期 ----------
    def create(self, handle: Any) -> None:
        """（重新）创建一张卡片的全部图元，并把图元 id 绑到句柄上。"""
        c = self.canvas
        _set(handle, "card", c.create_polygon(
            0, 0, 0, 0, fill=CARD, outline=CARD_BORDER, width=1, smooth=False))
        # 键盘焦点描边：卡片内侧一圈虚线框，与选中态互不覆盖
        _set(handle, "focus", c.create_polygon(
            0, 0, 0, 0, fill="", outline=ACCENT_HOVER, width=2,
            dash=(4, 3), state="hidden", smooth=False))
        # 图片内衬：比缩略图略大的圆角深色块，letterbox 时也能形成干净的取景框
        _set(handle, "mat", c.create_polygon(
            0, 0, 0, 0, fill=MAT, outline="", smooth=False))
        _set(handle, "img", c.create_image(0, 0, anchor="center", state="hidden"))
        _set(handle, "img_txt", c.create_text(
            0, 0, anchor="center", text="", fill=SUB, font=(FONT, 9),
            state="hidden"))
        _set(handle, "tag", c.create_polygon(
            0, 0, 0, 0, fill=TAG_BG, outline="", state="hidden", smooth=False))
        _set(handle, "tag_txt", c.create_text(
            0, 0, anchor="center", text=t("cell.video_tag"), fill=TAG_FG,
            font=(FONT, TAG_FONT_SIZE), state="hidden"))
        # 底部信息带：悬停 / 选中时浮出的深色圆角条，日期与大小压在上面
        _set(handle, "band", c.create_polygon(
            0, 0, 0, 0, fill=MAT, outline="", state="hidden", smooth=False))
        # 左上角常显勾选框：未选中是描边空圈，选中由徽标接管
        _set(handle, "check", c.create_oval(
            0, 0, 0, 0, fill=BG, outline=CHECK_OUTLINE, width=2))
        _set(handle, "badge_ring", c.create_oval(
            0, 0, 0, 0, fill=BG, outline="", state="hidden"))
        _set(handle, "badge", c.create_oval(
            0, 0, 0, 0, fill=ACCENT, outline="", state="hidden"))
        _set(handle, "badge_txt", c.create_text(
            0, 0, anchor="center", text="✓", fill="#ffffff",
            font=(FONT, 11, "bold"), state="hidden"))
        _set(handle, "info", c.create_text(
            0, 0, anchor="nw", text="", fill=SUB, font=(FONT, 8)))
        _set(handle, "info_size", c.create_text(
            0, 0, anchor="ne", text="", fill=MUTED, font=(FONT, 8)))
        _set(handle, "photo", None)
        # 徽标坐标与卡片位置无关（API 画布原点即卡片左上角）；缓存模式在 apply
        # 时按绝对坐标重设，故这里先给一份合法的局部坐标，保证 set_card 可用。
        self._place_badge(handle, 0, 0)

    def rebuild(self, handle: Any) -> None:
        """删除并重建该卡片的图元（用于从失效图像引用中自愈）。"""
        for key in CARD_ITEMS:
            try:
                self.canvas.delete(_get(handle, key))
            except (tk.TclError, AttributeError):
                pass
        self.create(handle)

    def hide(self, handle: Any) -> None:
        """收起卡片：先解除图像引用，再隐藏全部图元。"""
        try:
            self.canvas.itemconfigure(_get(handle, "img"), image="", state="hidden")
            for key in CARD_ITEMS:
                if key != "img":
                    self.canvas.itemconfigure(_get(handle, key), state="hidden")
        except (tk.TclError, AttributeError):
            pass
        _set(handle, "photo", None)

    def destroy(self, handle: Any) -> None:
        """删除该卡片的全部图元（控件销毁前调用）。"""
        for key in CARD_ITEMS:
            try:
                self.canvas.delete(_get(handle, key))
            except (tk.TclError, AttributeError):
                pass

    # ---------- 安全配置 ----------
    def configure(self, handle: Any, key: str, **kw: Any) -> bool:
        try:
            self.canvas.itemconfigure(_get(handle, key), **kw)
            return True
        except (tk.TclError, AttributeError):
            return False

    # ---------- 状态 ----------
    def set_card(self, handle: Any, *, fill: str, outline: str,
                 badge: bool, band: bool = False, focus: bool = False) -> None:
        """只改卡片底色/描边、勾选框、信息带与焦点框（悬停、选中切换用）。

        ``band`` 为真时浮出底部信息带并把信息文字提亮；这只是一次
        ``itemconfigure``，不重新查缩略图缓存，因此悬停不会把已显示的图片盖掉。
        """
        try:
            c = self.canvas
            c.itemconfigure(_get(handle, "card"), fill=fill, outline=outline,
                            width=2 if badge else 1)
            c.itemconfigure(_get(handle, "focus"),
                            state="normal" if focus else "hidden")
            state = "normal" if badge else "hidden"
            for key in ("badge_ring", "badge", "badge_txt"):
                c.itemconfigure(_get(handle, key), state=state)
            # 选中时由徽标接管，未选中才显示空圈
            c.itemconfigure(_get(handle, "check"),
                            state="hidden" if badge else "normal",
                            outline=CHECK_HOVER if band else CHECK_OUTLINE)
            c.itemconfigure(_get(handle, "band"),
                            state="normal" if band else "hidden")
            c.itemconfigure(_get(handle, "info"), fill=SUB if band else MUTED)
            c.itemconfigure(_get(handle, "info_size"), fill=SUB if band else MUTED)
        except (tk.TclError, AttributeError):
            self.rebuild(handle)

    def set_focus(self, handle: Any, focused: bool) -> None:
        """只切换键盘焦点描边（屏内移动时不必整卡重绘）。"""
        self.configure(handle, "focus", state="normal" if focused else "hidden")

    def apply(self, handle: Any, x: int, y: int, *, selected: bool = False,
              hover: bool = False, focus: bool = False, photo: Any = None,
              kind: str = "image", info_date: str = "", info_size: str = "",
              placeholder_text: str | None = None) -> None:
        """把卡片完整画到 ``(x, y)``（卡片左上角）。

        - ``photo`` 为 ``None`` 时按 ``placeholder_text`` 显示占位文字（None=留空）；
        - ``kind == "video"`` 且有图时，在**实际图像**右下角贴「视频」角标；
        - 选中/悬停决定卡片底色与右上角对勾；
        - ``info_date`` / ``info_size`` 左右分列在卡片底部。
        """
        try:
            self._draw(handle, x, y, selected, hover, focus, photo, kind,
                       info_date, info_size, placeholder_text)
        except tk.TclError:
            self.rebuild(handle)
            self._draw(handle, x, y, selected, hover, focus, photo, kind,
                       info_date, info_size, placeholder_text)

    # ---------- 内部绘制 ----------
    def _draw(self, handle: Any, x: int, y: int, selected: bool, hover: bool,
              focus: bool, photo: Any, kind: str, info_date: str,
              info_size: str, placeholder_text: str | None) -> None:
        c = self.canvas
        w, h = self.width, self.height

        fill, outline = (CARD_SEL, ACCENT) if selected else (
            (CARD_HOVER, CARD_BORDER) if hover else (CARD, CARD_BORDER))
        c.itemconfigure(_get(handle, "card"), state="normal", fill=fill,
                        outline=outline, width=2 if selected else 1)
        # 内缩 1px：描边不会被卡片边缘裁掉
        c.coords(_get(handle, "card"),
                 *rounded_pts(x + 1, y + 1, x + w - 1, y + h - 1, CORNER))
        # 焦点描边再内缩一层，保证在 API 模式的 0,0 单元格里也不会被裁掉
        c.coords(_get(handle, "focus"),
                 *rounded_pts(x + 3, y + 3, x + w - 3, y + h - 3,
                              max(2, CORNER - 2)))
        c.itemconfigure(_get(handle, "focus"),
                        state="normal" if focus else "hidden")

        # 图片取景框：深色圆角内衬 + 居中缩略图（letterbox 也有干净的边框）
        box_x = x + (w - IMG_BOX) // 2
        box_y = y + BOX_TOP
        c.itemconfigure(_get(handle, "mat"), state="normal")
        c.coords(_get(handle, "mat"),
                 *rounded_pts(box_x, box_y, box_x + IMG_BOX, box_y + IMG_BOX,
                              max(4, CORNER - 4)))
        cx, cy = x + w // 2, box_y + IMG_BOX // 2
        if photo is not None:
            c.itemconfigure(_get(handle, "img"), state="normal", image=photo)
            c.coords(_get(handle, "img"), cx, cy)
            c.itemconfigure(_get(handle, "img_txt"), state="hidden")
            if kind == "video":
                self._place_tag(handle, cx, cy, photo.width(), photo.height())
            else:
                c.itemconfigure(_get(handle, "tag"), state="hidden")
                c.itemconfigure(_get(handle, "tag_txt"), state="hidden")
        else:
            c.itemconfigure(_get(handle, "img"), image="", state="hidden")
            c.itemconfigure(_get(handle, "tag"), state="hidden")
            c.itemconfigure(_get(handle, "tag_txt"), state="hidden")
            if placeholder_text:
                c.itemconfigure(_get(handle, "img_txt"),
                                text=placeholder_text, state="normal")
                c.coords(_get(handle, "img_txt"), cx, cy)
            else:
                c.itemconfigure(_get(handle, "img_txt"), state="hidden")

        # 底部信息带：悬停 / 选中时浮出；信息文字常显，只是随状态提亮
        show_info = selected or hover
        band_y = y + h - 30
        c.itemconfigure(_get(handle, "band"),
                        state="normal" if show_info else "hidden")
        c.coords(_get(handle, "band"),
                 *rounded_pts(x + 6, band_y, x + w - 6, y + h - 7, 8))

        self._place_badge(handle, x, y)
        badge_state = "normal" if selected else "hidden"
        for key in ("badge_ring", "badge", "badge_txt"):
            c.itemconfigure(_get(handle, key), state=badge_state)
        c.itemconfigure(_get(handle, "check"),
                        state="hidden" if selected else "normal",
                        outline=CHECK_HOVER if hover else CHECK_OUTLINE)

        # 底部信息行：日期在左、大小在右（左右分列，窄卡片也不会互相压字）
        info_y = y + h - 20
        info_fg = SUB if show_info else MUTED
        if info_date:
            c.itemconfigure(_get(handle, "info"), state="normal",
                            text=info_date, fill=info_fg)
            c.coords(_get(handle, "info"), x + INFO_INSET, info_y)
        else:
            c.itemconfigure(_get(handle, "info"), state="hidden")
        if info_size:
            c.itemconfigure(_get(handle, "info_size"), state="normal",
                            text=info_size, fill=info_fg)
            c.coords(_get(handle, "info_size"), x + w - INFO_INSET, info_y)
        else:
            c.itemconfigure(_get(handle, "info_size"), state="hidden")

        _set(handle, "photo", photo)

    def _place_badge(self, handle: Any, x: int, y: int) -> None:
        """左上角「底色外圈 + 强调色圆底 + 对勾」的坐标（与选中态无关）。

        与常显勾选框同圆心：选中时徽标正好盖住空圈，切换没有位移感。
        """
        r, ring = 11, 3
        cx = x + r + 7
        cy = y + r + 7
        c = self.canvas
        c.coords(_get(handle, "badge_ring"),
                 cx - r - ring, cy - r - ring, cx + r + ring, cy + r + ring)
        c.coords(_get(handle, "badge"), cx - r, cy - r, cx + r, cy + r)
        c.coords(_get(handle, "badge_txt"), cx, cy)
        c.coords(_get(handle, "check"),
                 cx - CHECK_R, cy - CHECK_R, cx + CHECK_R, cy + CHECK_R)

    def _place_tag(self, handle: Any, cx: int, cy: int,
                   img_w: int, img_h: int) -> None:
        """把「视频」角标贴到实际图像右下角（letterbox 时也不会悬空）。"""
        c = self.canvas
        left, top = cx - img_w // 2, cy - img_h // 2
        tx = left + img_w - TAG_W - TAG_INSET
        ty = top + img_h - TAG_H - TAG_INSET
        c.itemconfigure(_get(handle, "tag"), state="normal")
        c.coords(_get(handle, "tag"),
                 *rounded_pts(tx, ty, tx + TAG_W, ty + TAG_H, TAG_RADIUS))
        c.itemconfigure(_get(handle, "tag_txt"), state="normal")
        c.coords(_get(handle, "tag_txt"), tx + TAG_W // 2, ty + TAG_H // 2)
