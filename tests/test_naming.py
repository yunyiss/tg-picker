"""命名模板纯逻辑测试（不依赖 tdata / 网络）。"""
from __future__ import annotations

from datetime import datetime

from tgp.core.naming import render_name, sanitize


def test_empty_template_keeps_default_name():
    got = render_name("", stem="tg_20260101_120000_abcd", when=None,
                      msg_id=1, kind="image", size=10, ext=".jpg")
    assert got == "tg_20260101_120000_abcd.jpg"


def test_template_renders_all_tokens():
    got = render_name("pic_{date}_{time}_{kind}_{size}_{msg_id}",
                      stem="orig", when=datetime(2026, 1, 2, 3, 4, 5),
                      msg_id=42, kind="image", size=1536, ext=".png")
    assert got == "pic_2026-01-02_030405_image_1.5KB_42.png"


def test_template_does_not_duplicate_extension():
    got = render_name("shot_{stem}.JPG", stem="a", when=datetime(2026, 1, 1),
                      msg_id=1, kind="image", size=1, ext=".jpg")
    assert got == "shot_a.JPG"


def test_invalid_chars_are_sanitized():
    got = render_name("a/b:{date}", stem="x", when=datetime(2026, 1, 1),
                      msg_id=1, kind="image", size=1, ext=".jpg")
    assert "/" not in got and ":" not in got
    assert got.endswith(".jpg")
    assert sanitize("CON") == "_CON"


def test_unknown_token_is_kept_literally():
    got = render_name("x_{unknown}", stem="a", when=datetime(2026, 1, 1),
                      msg_id=1, kind="image", size=1, ext=".jpg")
    assert got == "x_{unknown}.jpg"
